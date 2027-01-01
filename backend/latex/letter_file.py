# pyright: basic
"""A cover letter that JobPilot wrote, typeset to a one-page PDF.

Some forms ask for the letter as a file. The text comes from the form's writing model; this
module lays it out with a template of its own, so that no letter template of the owner is
needed. Every value that goes into the LaTeX source is data: the model's text, the owner's
name and contact details, and the employer's name. Each one is escaped character by
character, so none of them can hold a command.

Tectonic gives no protection of its own here. It never runs a program (``\\write18`` is off
unless ``-Z shell-escape`` is given), but a command that reached the source could read or
write any file the process can, with or without ``--untrusted``. The escaping is the guard.
"""

from __future__ import annotations

import logging
import re
import shutil
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import phonenumbers

from backend.latex.artifacts import ArtifactError, letter_file_name, pdf_sha256, pin_for_attempt
from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler, LaTeXCompileTimeout
from backend.latex.escaping import escape_latex
from backend.llm import language

logger = logging.getLogger(__name__)

#: The longest text of a letter file. A cover letter has 250 to 350 words, which is 1,500 to
#: 2,200 characters in French. Measured with this template, under the sender, the employer and
#: the date: one A4 page holds about 3,200 characters in five paragraphs at 11 points in the
#: default font, and 2,800 in the wider fallback font. 2,400 leaves a quarter of the page for
#: short lines and more paragraphs. A longer text is not cut: it gives no file, and so does a
#: text that still needs a second page.
LETTER_CHARS = 2400
#: What the writer is asked for. The margin up to `LETTER_CHARS` is the one a typed text has.
LETTER_ASKED = 2000
#: Font sizes tried in turn, in points: the second one only when the first gives two pages.
SIZES = (11, 10)
#: A run of this many characters without a space may break anywhere: an address, a long word.
_LONG_WORD = 30
_PIECE = 10
#: The same in the narrow box of the employer and in the sender block.
_LONG_NAME = 14
_NAME_PIECE = 7
#: Where such a run may break. A space is the cheaper place, so a word that fits stays whole.
_BREAK = "\\penalty200{}"
#: A last line that is longer than this and has no end mark is a text that was cut off.
_CUT_LINE = 80
_ENDS = '.!?…:;,»”’")]'

#: Fonts with Greek and Cyrillic letters, by file, for a text that the default font (Latin
#: Modern, part of every Tectonic installation) cannot show. Those found are tried in turn.
WIDE_FONTS = (
    ("/usr/share/fonts/truetype/dejavu/", "DejaVuSerif", ".ttf", "*-Bold"),
    ("/usr/share/fonts/truetype/freefont/", "FreeSerif", ".ttf", "*Bold"),
    ("/usr/share/fonts/opentype/freefont/", "FreeSerif", ".otf", "*Bold"),
    (
        "/usr/share/fonts/truetype/liberation/",
        "LiberationSerif-Regular",
        ".ttf",
        "LiberationSerif-Bold",
    ),
    ("/System/Library/Fonts/Supplemental/", "Times New Roman", ".ttf", "* Bold"),
    ("C:/Windows/Fonts/", "times", ".ttf", "timesbd"),
)

_MONTHS = {
    "en": "January February March April May June July August September October November December",
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember",
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre "
    "diciembre",
    "it": "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre "
    "dicembre",
    "nl": "januari februari maart april mei juni juli augustus september oktober november december",
    "pt": "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro "
    "dezembro",
}

# Spaces that a font may not hold, and marks that show nothing.
_SPACES = {"\u00a0": "~", "\u202f": "\\,", "\u2009": "\\,", "\u2007": "~", "\u2011": "-"}
_PLAIN_SPACE = re.compile(r"[\t\u1680\u2000-\u2006\u2008\u200a\u205f\u3000]")
# TeX's fonts turn a straight double quote into a closing one, also where it opens.
_QUOTE = {'"': "\\textquotedbl{}"}
# Everything an escaped piece may hold: plain characters and the escapes of `escape_latex`.
_SAFE = re.compile(
    r"(?:[^\\{}$&#^_~%]|\\[&%$#_{}]|\\textbackslash\{\}|\\textasciicircum\{\}|"
    r"\\textasciitilde\{\}|\\textquotedbl\{\})*"
)

_TEMPLATE = r"""\documentclass[<<SIZE>>pt,a4paper]{article}
\usepackage[a4paper,top=2.2cm,bottom=2cm,left=2.5cm,right=2.5cm]{geometry}
<<FONT>>
\pagestyle{empty}
\setlength{\parindent}{0pt}
\setlength{\parskip}{0.75\baselineskip}
\raggedright
% A letter with a hole in it is worse than no letter: a character the font lacks is an error.
\tracinglostchars=3
\begin{document}
<<SENDER>>

\vspace{1.2\baselineskip}
\hfill\begin{minipage}[t]{0.45\textwidth}\raggedright
<<RECIPIENT>>
\end{minipage}

\vspace{1.2\baselineskip}
<<BODY>>
\end{document}
"""


#: Every value is escaped, so what stops a compile is a character that the font lacks. Tectonic
#: does not say so in its message, and the reason must not claim more than is known.
NOT_COMPILED = "the letter did not compile (often a character no font here shows)"


class LetterError(Exception):
    """No letter file was made. The message goes to the owner and holds no part of the text."""


@dataclass(frozen=True)
class LetterFile:
    path: Path
    text: str  # as it stands in the file, signed
    language: str | None


def _clean(text: str) -> str:
    """The text in one Unicode form, without characters that show nothing."""
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = text.replace("\u2028", "\n").replace("\u2029", "\n\n")
    text = _PLAIN_SPACE.sub(" ", text)
    return "".join(
        char
        for char in text
        if char == "\n"
        or char in _SPACES
        or unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Co", "Cn"}
    )


def tex_text(value: str, *, narrow: bool = False) -> str:
    """One line of data as LaTeX source that shows it and can do nothing else.

    A long run without a space may break anywhere, so that it stays on the page; with *narrow*
    a shorter run already may, and a space that must not break is an ordinary one. The usual
    typography of TeX still applies to what is shown: "--" is a dash, "<<" a guillemet, and a
    straight apostrophe a curly one.
    """
    value = _clean(value).replace("\n", " ")
    if narrow:
        value = re.sub("[\u00a0\u202f\u2007\u2009]", " ", value)
    long, piece = (_LONG_NAME, _NAME_PIECE) if narrow else (_LONG_WORD, _PIECE)
    words = []
    for word in value.split(" "):
        step = piece if len(word) > long else max(len(word), 1)
        pieces = [_escaped(word[at : at + step]) for at in range(0, len(word), step)]
        words.append(_BREAK.join(pieces))
    return " ".join(word for word in words if word)


def _escaped(piece: str) -> str:
    done = []
    for char in piece:
        escaped = _QUOTE.get(char) or escape_latex(char)
        if not _SAFE.fullmatch(escaped):  # never expected: every character is covered
            raise LetterError("the letter could not be made safe to typeset")
        done.append(_SPACES.get(char, escaped))
    return "".join(done)


def _lines(lines: list[str], *, narrow: bool = False) -> str:
    """Lines under each other. The braces keep a first "[" or "*" from being read as an option."""
    shown = [line for line in (tex_text(line, narrow=narrow) for line in lines) if line]
    return "\\newline{}\n".join("{}" + line for line in shown)


def _body(text: str) -> str:
    blocks = re.split(r"\n[ \t]*\n+", _clean(text).strip())
    return "\n\n".join(block for block in (_lines(b.split("\n")) for b in blocks) if block)


def _place(location: str) -> str:
    """The town to write before the date: the first part of a short location without a number."""
    town = " ".join((location or "").split(",")[0].split())
    return town if town and len(town) <= 30 and not re.search(r"\d", town) else ""


def letter_date(day: date, code: str | None, place: str = "") -> str:
    """The place and the date as a letter in this language writes them."""
    months = _MONTHS.get(code or "")
    if months is None:
        said = day.isoformat()
    else:
        month = months.split()[day.month - 1]
        said = {
            "fr": f"le {'1er' if day.day == 1 else day.day} {month} {day.year}",
            "de": f"{day.day}. {month} {day.year}",
            "es": f"{day.day} de {month} de {day.year}",
            "pt": f"{day.day} de {month} de {day.year}",
        }.get(code or "", f"{day.day} {month} {day.year}")
    place = _place(place)
    if not place:
        return said[:1].upper() + said[1:]
    return f"{place}, {said}"


def signed(text: str, full_name: str) -> str:
    """The text, ending with the applicant's name when the writer left it out."""
    text, name = text.strip(), " ".join((full_name or "").split())
    if not name:
        return text
    last = " ".join(text.split("\n")[-2:]).casefold()
    ends = set(re.findall(r"[^\W\d_]+", last))
    # The first or the last name as a whole word. "de" and "an" are in any closing, and so is
    # "Marines" for a first name "Ines": a short part counts only with the whole name.
    parts = [part.casefold() for part in re.findall(r"[^\W\d_]+", name)]
    told = [part for part in (parts[:1] + parts[-1:]) if len(part) > 2]
    if any(part in ends for part in told) or (not told and name.casefold() in last):
        return text
    return f"{text}\n{name}"


def whole(text: str) -> bool:
    """Whether the text ends where its writer meant: not in the middle of a long line."""
    last = text.strip().split("\n")[-1].strip()
    return len(last) <= _CUT_LINE or last[-1] in _ENDS


def _font(font: tuple[str, str, str, str] | None) -> str:
    if font is None:
        return "% Latin Modern, the font of the format."
    folder, regular, extension, bold = font
    return (
        "\\usepackage{fontspec}\n"
        f"\\setmainfont{{{regular}}}[Path={folder},Extension={extension},"
        f"UprightFont=*,BoldFont={bold}]"
    )


def wide_fonts() -> list[tuple[str, str, str, str]]:
    """The fonts of this machine that hold Greek and Cyrillic letters."""
    found = []
    for folder, regular, extension, bold in WIDE_FONTS:
        files = [Path(folder) / f"{name.replace('*', regular)}{extension}" for name in ("*", bold)]
        if all(path.is_file() for path in files):
            found.append((folder, regular, extension, bold))
    return found


def phone_as_written(phone: str) -> str:
    """A number stored in one run with its country code, grouped as its country writes it.

    "+306005550199" reads badly in the head of a letter. A number that its owner grouped, or
    one without a country code, stays as it is.
    """
    text = phone.strip()
    if not re.fullmatch(r"\+\d{8,15}", text):
        return text
    try:
        number = phonenumbers.parse(text, None)
    except phonenumbers.NumberParseException:
        return text
    if not phonenumbers.is_possible_number(number):
        return text
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.INTERNATIONAL)


def letter_source(
    text: str,
    *,
    full_name: str = "",
    email: str = "",
    phone: str = "",
    city: str = "",
    company: str = "",
    day: date | None = None,
    code: str | None = None,
    size: int = SIZES[0],
    font: tuple[str, str, str, str] | None = None,
) -> str:
    """The LaTeX source of the letter. Every argument but *size* and *font* is data."""
    name = tex_text(full_name, narrow=True)
    sender = [
        f"\\textbf{{{name}}}" if name else "",
        *(tex_text(line, narrow=True) for line in (city, phone_as_written(phone), email)),
    ]
    parts = {
        "SIZE": str(int(size)),
        "FONT": _font(font),
        "SENDER": "\\newline{}\n".join("{}" + line for line in sender if line),
        # A free line between the two: the place is the sender's, not the employer's address.
        "RECIPIENT": "\n\n\\vspace{\\baselineskip}\n".join(
            block for block in (
                _lines([company], narrow=True),
                _lines([letter_date(day or date.today(), code, city)], narrow=True),
            ) if block
        ),
        "BODY": _body(text),
    }
    # In one pass over the template: a value that holds "<<BODY>>" stays what it is.
    return re.sub(r"<<([A-Z]+)>>", lambda found: parts[found.group(1)], _TEMPLATE)


def _pages(path: Path) -> int:
    from pypdf import PdfReader

    return len(PdfReader(path).pages)


async def make_letter_file(
    text: str,
    *,
    folder: Path,
    full_name: str = "",
    email: str = "",
    phone: str = "",
    city: str = "",
    company: str = "",
    day: date | None = None,
    compiler: LaTeXCompiler | None = None,
) -> LetterFile:
    """Typeset *text* to a one-page PDF in *folder*, named for the employer to read.

    Raises `LetterError` when there is no text, when it is longer than `LETTER_CHARS` or was
    cut off, when it does not compile (also when it holds a character that no font here can
    show), when it needs more than one page, or when the result is not a valid PDF. Then
    *folder* holds nothing of it. The text is never shortened: a cut letter has no closing.
    """
    text = _clean(text or "").strip()
    if not text:
        raise LetterError("no text was written")
    if len(text) > LETTER_CHARS:
        raise LetterError(f"the text is too long for one page ({len(text):,} characters)")
    if not whole(text):
        raise LetterError("the text stops in the middle of a sentence")
    text = signed(text, full_name)
    code = language.detect(text)
    parts = dict(
        full_name=full_name,
        email=email,
        phone=phone,
        city=city,
        company=company,
        day=day,
        code=code,
    )
    build = folder / f".letter-{uuid.uuid4().hex[:8]}"
    build.mkdir(parents=True)
    try:
        pdf, digest = await _typeset(text, build, compiler or LaTeXCompiler(), parts)
        try:
            path = pin_for_attempt(
                pdf,
                digest,
                folder.parent.parent,
                name=letter_file_name(full_name, code),
                folder=folder,
            )
        except (ArtifactError, OSError) as exc:
            raise LetterError("the letter could not be saved") from exc
        return LetterFile(path, text, code)
    finally:
        shutil.rmtree(build, ignore_errors=True)


async def _typeset(
    text: str, build: Path, compiler: LaTeXCompiler, parts: dict
) -> tuple[Path, str]:
    """Compile until one page comes out: the PDF and its hash.

    The default font first, in each size. A wide font only when the one before does not
    compile, which is what a character it lacks does.
    """
    source, reason = build / "letter.tex", NOT_COMPILED
    for font in (None, *wide_fonts()):
        for size in SIZES:
            (build / "letter.pdf").unlink(missing_ok=True)
            source.write_text(letter_source(text, size=size, font=font, **parts), encoding="utf-8")
            try:
                pdf = await compiler.compile(source, build, untrusted=True)
            except LaTeXCompileTimeout as exc:
                raise LetterError("the letter took too long to compile") from exc
            except LaTeXCompilationError as exc:
                logger.warning("The letter did not compile: %s", type(exc).__name__)
                if not str(exc).startswith("Tectonic exited"):
                    raise LetterError("Tectonic could not be run") from exc
                reason = NOT_COMPILED
                break  # Another size changes nothing: another font may.
            digest = pdf_sha256(pdf)
            if digest is None:
                raise LetterError("the letter is not a valid PDF")
            if (pages := _pages(pdf)) == 1:
                return pdf, digest
            reason = f"the letter needs {pages} pages"
        else:
            break  # Too long in the smallest size: a wider font does not help.
    raise LetterError(reason)
