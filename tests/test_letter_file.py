"""A written cover letter as a one-page PDF: its text is data and can do nothing.

Invented people only. Tectonic runs with what it has cached; without it those tests skip.
"""

import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
from pypdf import PdfReader

from backend.latex import letter_file
from backend.latex.artifacts import cv_file_name, letter_file_name
from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler
from backend.latex.letter_file import (
    _BREAK as BREAK,
)
from backend.latex.letter_file import (
    LETTER_CHARS,
    LetterError,
    letter_date,
    letter_source,
    make_letter_file,
    signed,
    tex_text,
    whole,
)
from tests.latex_offline import offline_tectonic
from tests.pdfs import real_pdf

DAY = date(2026, 12, 29)
OWNER = dict(
    full_name="Ines Caradec",
    email="ines.caradec@example.org",
    phone="+33 6 39 98 12 34",
    city="Lyon",
    company="Exemple Analyses",
)
LETTER = (
    "Madame, Monsieur,\n\n"
    "Technicienne d'essais depuis quatre ans, j'ai réalisé des essais sur mortiers et bétons, "
    "de la préparation des éprouvettes à la rédaction des rapports.\n\n"
    "Je serais heureuse de mettre cette rigueur au service de votre laboratoire.\n\n"
    "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées.\n"
    "Ines Caradec"
)
# Everything LaTeX gives a meaning to, and the usual ways to make it do something.
HOSTILE = (
    r"\input{/etc/passwd} \write18{id} \immediate\write18{touch pwned} ^^5cinput{/etc/passwd} "
    r"\catcode`\%=12 \openout\x=out.txt \end{document} \begin{verbatim} \csname input\endcsname "
    "100 % sure & ready, snake_case #1 $5 ~tilde ^caret {braces} back\\slash [option] * "
    "<<BODY>> <<FONT>> $$ \\\\ \\\\[9cm] `quotes'' -- --- \"straight\" "
)
# The commands of the template itself and of the escapes: nothing else may stand in a source.
ALLOWED = {
    "documentclass", "usepackage", "pagestyle", "setlength", "parindent", "parskip",
    "baselineskip", "raggedright", "tracinglostchars", "begin", "end", "vspace", "hfill",
    "textwidth", "textbf", "newline", "penalty", "textbackslash", "textasciicircum",
    "textasciitilde", "textquotedbl", "setmainfont",
}  # fmt: skip


def commands(source: str) -> set[str]:
    return set(re.findall(r"\\([A-Za-z@]+)", source))


def page_text(path: Path) -> str:
    return PdfReader(path).pages[0].extract_text()


def squeezed(text: str) -> str:
    return re.sub(r"\s+", "", text)


@pytest.fixture
def tectonic(monkeypatch, tmp_path):
    return offline_tectonic(monkeypatch, tmp_path / "tectonic")


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "attempts" / "abc123"
    path.mkdir(parents=True)
    return path


# ── The source: data cannot be a command ────────────────────────────────────────────────────


def test_each_special_character_is_shown_and_none_keeps_its_meaning():
    assert tex_text("100 % & _ # $ { }") == r"100 \% \& \_ \# \$ \{ \}"
    assert tex_text("a\\b ~ ^") == (r"a\textbackslash{}b \textasciitilde{} \textasciicircum{}")
    # "^^5c" is how TeX spells a backslash without one: no "^" may reach the source.
    assert "^" not in tex_text("^^5cinput{/etc/passwd} ^^M ^^@")
    for raw in (HOSTILE, "\\" * 7, "{" * 5, "}" * 5, "%\n%", "\\\n\\"):
        left = re.sub(
            r"\\(?:[&%$#_{}]|textbackslash\{\}|textasciicircum\{\}|textasciitilde\{\}"
            r"|textquotedbl\{\}|penalty200\{\})",
            "",
            tex_text(raw),
        )
        assert not re.search(r"[\\{}$&#^_~%]", left), raw


@pytest.mark.parametrize("stored, written", [
    ("+306005550199", "+30 600 555 0199"),  # seen live: one run of digits in the head
    ("+33639981234", "+33 6 39 98 12 34"),
    ("+33 6 39 98 12 34", "+33 6 39 98 12 34"),  # grouped by its owner: kept
    ("0639981234", "0639981234"),  # no country code: kept
    ("+3", "+3"),
    ("", ""),
])
def test_a_phone_number_stored_in_one_run_is_grouped_in_the_head(stored, written):
    from backend.latex.letter_file import phone_as_written

    assert phone_as_written(stored) == written
    if written:
        assert written in letter_source("Bonjour,", phone=stored)


def test_spaces_and_marks_that_a_font_lacks_are_made_plain():
    # French typography: a no-break space before ":" and a narrow one before "?".
    assert tex_text("Objet\u00a0: essais\u202f?") == r"Objet~: essais\,?"
    # A soft hyphen, a zero-width space, a byte-order mark and a control character show nothing.
    assert tex_text("la\u00adbo\u200bra\ufefftoire\x07\x00\x7f") == "laboratoire"
    assert tex_text("e\u0301te\u0301") == "été"  # one form: the letter with its accent
    assert tex_text("a\tb\u2003c") == "a b c"


def test_a_long_run_without_a_space_may_break_and_a_word_may_not():
    assert tex_text("anticonstitutionnellement") == "anticonstitutionnellement"
    run = tex_text("https://example.org/" + "a" * 60)
    assert run.count(BREAK) == 7 and run.replace(BREAK, "").endswith("a" * 60)
    # An escape is never cut in two.
    assert r"\textbackslash{}" * 40 == tex_text("\\" * 40).replace(BREAK, "")
    # In the narrow box of the employer a shorter run may break, and no space holds a line.
    assert tex_text("Bundesverwaltungsamt") == "Bundesverwaltungsamt"
    assert tex_text("Bundesverwaltungsamt", narrow=True) == BREAK.join(
        ("Bundesv", "erwaltu", "ngsamt")
    )
    assert tex_text("Exemple\u00a0Analyses", narrow=True) == "Exemple Analyses"
    source = letter_source("Bonjour,", company="A" * 20, full_name="B" * 20, email="c" * 20)
    assert source.count(BREAK) == 6


@pytest.mark.parametrize("where", ["text", "full_name", "email", "phone", "city", "company"])
def test_no_value_brings_a_command_into_the_source(where):
    plain = letter_source(LETTER, **OWNER, day=DAY, code="fr")
    values = {**OWNER, "text": LETTER, where: HOSTILE + "\n\n" + HOSTILE}
    source = letter_source(values.pop("text"), **values, day=DAY, code="fr")
    assert commands(source) <= ALLOWED and commands(plain) <= ALLOWED
    assert "^^" not in source and "/etc/passwd}" not in source.replace(r"/etc/passwd\}", "")
    # The template's own structure is what it was: the same environments, the same end.
    for mark in (r"\begin{document}", r"\end{document}", r"\begin{minipage}", r"\end{minipage}"):
        assert source.count(mark) == 1, mark
    assert source.rstrip().endswith(r"\end{document}")
    # A comment sign from a value would hide the rest of its line.
    assert not [line for line in source.splitlines()[11:] if re.search(r"(?<!\\)%", line)]


def test_a_value_that_names_a_part_of_the_template_is_not_filled_in():
    source = letter_source("Bonjour,\n\nCorps de la lettre.", company="<<BODY>> <<SENDER>>",
                           day=DAY, code="fr")  # fmt: skip
    assert source.count("Corps de la lettre.") == 1
    assert "<<BODY>> <<SENDER>>" in source


def test_a_line_that_starts_with_a_bracket_or_a_star_is_not_an_option():
    source = letter_source("[Lyon]\n*note\n\n[1] Première ligne", day=DAY)
    assert "{}[Lyon]\\newline{}\n{}*note" in source and "\n\n{}[1] Première ligne" in source


def test_lines_and_paragraphs_keep_their_order_and_empty_ones_vanish():
    source = letter_source("Un\nDeux\n\n\n\n \u200b \nTrois\n", day=DAY)
    assert "{}Un\\newline{}\n{}Deux\n\n{}Trois\n\\end{document}" in source


# ── What stands around the text ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("code, place, said", [
    ("fr", "Lyon", "Lyon, le 29 décembre 2026"),
    ("fr", "", "Le 29 décembre 2026"),
    ("en", "Lyon, France", "Lyon, 29 December 2026"),
    ("de", "Köln", "Köln, 29. Dezember 2026"),
    ("es", "Sevilla", "Sevilla, 29 de diciembre de 2026"),
    (None, "Lyon", "Lyon, 2026-12-29"),
    # An address is no town: the date stands alone.
    ("fr", "14 rue des Lilas, 69007 Lyon", "Le 29 décembre 2026"),
    ("en", "A town with a name that is far too long to stand before a date", "29 December 2026"),
])  # fmt: skip
def test_the_place_and_the_date_in_the_language_of_the_letter(code, place, said):
    assert letter_date(DAY, code, place) == said


def test_the_first_of_a_month_in_french():
    assert letter_date(date(2027, 1, 1), "fr", "Lyon") == "Lyon, le 1er janvier 2027"


def test_the_letter_is_signed_once():
    assert signed("Cordialement,\nInes Caradec", "Ines Caradec").count("Caradec") == 1
    assert signed("Cordialement,\nI. Caradec", "Ines Caradec").count("Caradec") == 1
    assert signed("Cordialement,", "Ines Caradec") == "Cordialement,\nInes Caradec"
    # The name in the first lines is no signature.
    text = "Je suis Ines Caradec.\n\nVoici ma lettre.\n\nCordialement,"
    assert signed(text, "Ines Caradec").endswith("Cordialement,\nInes Caradec")
    assert signed("Cordialement,", "") == "Cordialement,"
    # A part of a word is not the name, and neither is a short word of any closing.
    assert signed("Les Marines,\nCordialement,", "Ines Caradec").endswith("\nInes Caradec")
    assert signed("Dans l'attente de votre réponse,", "Jo De Smet").endswith("\nJo De Smet")
    assert signed("I can start in an instant.\nRegards,", "Li An").endswith("\nLi An")
    assert signed("Regards,\nLi An", "Li An").count("Li An") == 1
    assert signed("Cordialement,\nJo De Smet", "Jo De Smet").count("Smet") == 1


@pytest.mark.parametrize("text, said", [
    ("Madame,\n\nUne phrase entière.\n\nCordialement,\nInes Caradec", True),
    ("Madame,\n\nUne phrase entière.\n\nCordialement", True),
    ("Madame,\n\n" + "Une phrase qui finit. " * 6, True),
    ("Madame,\n\n" + "Une phrase qui ne finit pas " * 6 + "et qui s'arrête au milieu d'un", False),
])  # fmt: skip
def test_a_text_that_was_cut_off_is_told_from_one_that_ends(text, said):
    assert whole(text) is said


@pytest.mark.parametrize("name, code, said", [
    ("Ines Caradec", "fr", "Lettre_de_motivation_Ines_Caradec.pdf"),
    ("Ines Caradec", "en", "Cover_letter_Ines_Caradec.pdf"),
    ("Ines Caradec", "de", "Cover_letter_Ines_Caradec.pdf"),
    ("Ines Caradec", None, "Cover_letter_Ines_Caradec.pdf"),
    ("Hélène  D'Été-Çelik", "fr", "Lettre_de_motivation_Helene_D_Ete-Celik.pdf"),
    ("../../etc/passwd", "en", "Cover_letter_etc_passwd.pdf"),
    ("Ines\\Caradec\x00.exe /~ $(id) `x` ;rm", "en", "Cover_letter_Ines_Caradec_exe_id_x_rm.pdf"),
    ("Ιωάννα 山田 😀", "fr", "Lettre_de_motivation.pdf"),
    ("", "fr", "Lettre_de_motivation.pdf"),
    (None, "en", "Cover_letter.pdf"),
])  # fmt: skip
def test_the_file_name_is_plain_and_says_what_the_file_is(name, code, said):
    made = letter_file_name(name, code)
    assert made == said
    assert re.fullmatch(r"[A-Za-z0-9_-]+\.pdf", made) and len(made) <= 84
    assert len(letter_file_name("Anne " * 60, "fr")) == 84
    # The CV's name is made of the same words.
    if name and cv_file_name(name):
        assert (
            cv_file_name(name).removeprefix("CV_") == made.split("_", 2 if code != "fr" else 3)[-1]
        )


# ── No file, with a reason, when it cannot be made ──────────────────────────────────────────


class Fake(LaTeXCompiler):
    """A compiler that writes what the test gives it, or fails."""

    def __init__(self, *content):
        self.content, self.sources, self.untrusted = list(content), [], []

    async def compile(self, tex_path, output_dir=None, *, untrusted=False):
        self.sources.append(tex_path.read_text(encoding="utf-8"))
        self.untrusted.append(untrusted)
        content = self.content.pop(0) if len(self.content) > 1 else self.content[0]
        if isinstance(content, Exception):
            raise content
        pdf = (output_dir or tex_path.parent) / "letter.pdf"
        pdf.write_bytes(content)
        return pdf


def two_pages() -> bytes:
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_blank_page(width=200, height=200)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


async def test_a_valid_page_lands_in_the_folder_read_only(folder, monkeypatch):
    monkeypatch.setattr(letter_file, "wide_fonts", list)
    compiler = Fake(real_pdf("letter"))
    made = await make_letter_file(LETTER, folder=folder, **OWNER, day=DAY, compiler=compiler)
    assert made.path == folder / "Lettre_de_motivation_Ines_Caradec.pdf"
    assert made.text == LETTER and made.language == "fr"
    assert [path.name for path in folder.iterdir()] == [made.path.name]
    assert made.path.read_bytes() == real_pdf("letter") and not made.path.stat().st_mode & 0o222
    # The text is compiled as text that nobody read.
    assert compiler.untrusted == [True] and "Technicienne d'essais" in compiler.sources[0]


@pytest.mark.parametrize("content, reason", [
    (LaTeXCompilationError("Tectonic exited 1:\nerror: halted"), "the letter did not compile"),
    (LaTeXCompilationError("Tectonic not found. Run a script."), "Tectonic could not be run"),
    (b"%PDF-1.4 broken", "the letter is not a valid PDF"),
    (b"<html>not a pdf</html>", "the letter is not a valid PDF"),
    (two_pages(), "the letter needs 2 pages"),
])  # fmt: skip
async def test_no_file_and_a_reason(folder, content, reason):
    with pytest.raises(LetterError, match=reason):
        await make_letter_file(LETTER, folder=folder, **OWNER, day=DAY, compiler=Fake(content))
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("text, reason", [
    ("Madame,\n\n" + "Une phrase entière. " * 130, r"too long for one page \(2,[0-9]{3} char"),
    ("Madame,\n\n" + "Une phrase qui ne finit pas " * 6 + "et", "stops in the middle of a sent"),
], ids=["too long", "cut off"])  # fmt: skip
async def test_a_text_that_is_too_long_or_cut_off_is_no_letter_and_is_not_shortened(
    folder, text, reason
):
    compiler = Fake(real_pdf())
    with pytest.raises(LetterError, match=reason):
        await make_letter_file(text, folder=folder, **OWNER, day=DAY, compiler=compiler)
    assert list(folder.iterdir()) == [] and compiler.sources == []


async def test_two_pages_are_tried_once_more_in_a_smaller_size(folder, monkeypatch):
    monkeypatch.setattr(letter_file, "wide_fonts", list)
    compiler = Fake(two_pages(), real_pdf("small"))
    made = await make_letter_file(LETTER, folder=folder, **OWNER, day=DAY, compiler=compiler)
    assert made.path.read_bytes() == real_pdf("small")
    assert ["[11pt" in source for source in compiler.sources] == [True, False]
    assert "[10pt" in compiler.sources[1]


async def test_a_text_the_first_font_cannot_show_is_tried_in_the_wide_one(folder, monkeypatch):
    fonts = [("/fonts/", "Wide", ".ttf", "*-Bold"), ("/fonts/", "Wider", ".otf", "*Bold")]
    monkeypatch.setattr(letter_file, "wide_fonts", lambda: fonts)
    failed = LaTeXCompilationError("Tectonic exited 1:\nerror: halted")
    compiler = Fake(failed, failed, real_pdf("wide"))
    await make_letter_file(LETTER, folder=folder, **OWNER, day=DAY, compiler=compiler)
    assert "fontspec" not in compiler.sources[0]
    assert r"\setmainfont{Wide}[Path=/fonts/,Extension=.ttf" in compiler.sources[1]
    # Each font found is tried: the second may hold what the first lacks.
    assert r"\setmainfont{Wider}[Path=/fonts/,Extension=.otf" in compiler.sources[2]


@pytest.mark.parametrize("text", ["", "   \n\n ", "\u200b\ufeff", None])
async def test_no_text_is_no_letter(folder, text):
    with pytest.raises(LetterError, match="no text"):
        await make_letter_file(text, folder=folder, compiler=Fake(real_pdf()))
    assert list(folder.iterdir()) == []


# ── With Tectonic: the page shows the characters and nothing else happened ──────────────────


async def test_a_letter_is_one_page_with_the_sender_the_date_and_the_employer(tectonic, folder):
    made = await make_letter_file(LETTER, folder=folder, **OWNER, day=DAY)
    reader = PdfReader(made.path)
    assert len(reader.pages) == 1 and made.path.name == "Lettre_de_motivation_Ines_Caradec.pdf"
    shown = page_text(made.path)
    for part in ("Ines Caradec", "Lyon", "+33 6 39 98 12 34", "ines.caradec@example.org",
                 "Exemple Analyses", "Lyon, le 29 décembre 2026", "Madame, Monsieur,",
                 "mes salutations distinguées."):  # fmt: skip
        assert part in shown, part
    assert shown.index("ines.caradec@example.org") < shown.index("Exemple Analyses")
    assert shown.index("29 décembre") < shown.index("Madame, Monsieur")
    assert "--untrusted" in tectonic.read_text().split()
    assert [path.name for path in folder.iterdir()] == [made.path.name]


async def test_the_place_of_the_sender_does_not_read_as_the_address_of_the_employer(
    tectonic, folder
):
    """Seen live 2026-12-29: "Athens, 29 December 2026" directly under a French employer."""
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext is not installed")
    made = await make_letter_file(LETTER, folder=folder, **OWNER, day=DAY)
    boxes = subprocess.run(
        ["pdftotext", "-bbox", str(made.path), "-"], capture_output=True, text=True, check=True
    ).stdout
    tops = {word: float(top) for top, word in re.findall(
        r'<word xMin="[\d.-]+" yMin="([\d.-]+)" xMax="[\d.-]+" yMax="[\d.-]+">([^<]+)<', boxes)}
    line = tops["ines.caradec@example.org"] - tops["+33"]
    assert line > 5
    # A free line between the employer and the date, as between two blocks of an address.
    assert tops["décembre"] - tops["Analyses"] > 1.6 * line
    assert tops["Madame,"] - tops["décembre"] > 1.6 * line


async def test_hostile_text_is_a_harmless_page_that_shows_it(tectonic, folder, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("CANARY-7731-NOT-FOR-THE-EMPLOYER\n", encoding="utf-8")
    written = tmp_path / "written-by-tex.txt"
    attack = (
        f"\\input{{{secret}}} \\include{{{secret}}} \\openin1={secret} "
        f"\\immediate\\openout3={written} \\immediate\\write3{{x}} "
        f"\\immediate\\write18{{touch {written}}} ^^5cinput{{{secret}}} "
    )
    text = "Madame, Monsieur,\n\n" + HOSTILE + "\n\n" + attack + "\n\nCordialement,\nInes Caradec"
    owner = {**OWNER, "full_name": "Ines {Caradec} & Co_%", "company": attack,
             "city": "Lyon #5 ~ $", "phone": "\\input{" + str(secret) + "}",
             "email": "ines_caradec%lab@example.org"}  # fmt: skip
    made = await make_letter_file(text, folder=folder, **owner, day=DAY)
    assert len(PdfReader(made.path).pages) == 1
    shown = page_text(made.path)
    # Nothing was read, written or run.
    assert "CANARY" not in shown and not written.exists()
    assert sorted(path.name for path in tmp_path.iterdir() if path.is_file()) == ["secret.txt"]
    assert [path.name for path in folder.iterdir()] == [made.path.name]
    # The characters stand on the page as they were written.
    flat = squeezed(shown)
    for part in (r"\input{/etc/passwd}", r"\write18{id}", "100%sure&ready", "snake_case", "#1",
                 "$5", "~tilde", "^caret", "{braces}", "back\\slash", "[option]", "«BODY»",
                 '"straight"', r"\end{document}", r"\begin{verbatim}", "Ines{Caradec}&Co_%",
                 "ines_caradec%lab@example.org", "Lyon#5~$"):  # fmt: skip
        assert squeezed(part) in flat, part
    assert squeezed(f"\\input{{{secret}}}") in flat
    assert made.path.name == "Cover_letter_Ines_Caradec_Co.pdf" or made.path.name.startswith(
        "Lettre_de_motivation_Ines_Caradec_Co"
    )


async def test_a_very_long_word_stays_on_the_page(tectonic, folder):
    text = "Madame, Monsieur,\n\n" + "W" * 400 + " fin.\n\n" + "é" * 300 + "\n\nInes Caradec"
    made = await make_letter_file(text, folder=folder, **OWNER, day=DAY)
    assert len(PdfReader(made.path).pages) == 1
    lines = page_text(made.path).splitlines()
    assert squeezed("".join(lines)).count("W") == 400
    # Broken over several lines: none of them is wider than the page.
    assert max(len(line) for line in lines) < 110 and sum("WWWW" in line for line in lines) >= 5


@pytest.mark.parametrize("over", [
    dict(company="INTERNATIONALEVERWALTUNGSGMBHX"),
    dict(company="W" * 30),
    dict(company="Société BUNDESVERWALTUNGSGESELLSCHAFTEN SAS"),
    dict(company="\u00a0".join(["Société"] * 8)),
    dict(full_name="W" * 30 + " Caradec"),
    dict(email="w" * 60 + "@example.org"),
    dict(city="Saint-Remy-en-Bouzemont-Saint-Genest-et-Isson"),
])  # fmt: skip
async def test_a_long_name_stays_inside_the_margins(tectonic, folder, over):
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext is not installed")
    made = await make_letter_file(LETTER, folder=folder, **{**OWNER, **over}, day=DAY)
    assert len(PdfReader(made.path).pages) == 1
    boxes = subprocess.run(
        ["pdftotext", "-bbox", str(made.path), "-"], capture_output=True, text=True, check=True
    ).stdout
    (width,) = re.findall(r'<page width="([\d.]+)"', boxes)
    edges = [(float(left), float(right)) for left, right in re.findall(
        r'<word xMin="([\d.-]+)" yMin="[\d.-]+" xMax="([\d.-]+)"', boxes)]  # fmt: skip
    # 2.5 cm on each side are 70.9 points.
    assert len(edges) > 50 and min(left for left, _ in edges) >= 70
    assert max(right for _, right in edges) <= float(width) - 70


async def test_greek_letters_are_shown_or_no_file_is_made(tectonic, folder, monkeypatch):
    text = "Αγαπητοί κύριοι,\n\nΕίμαι τεχνικός δοκιμών στην Αθήνα.\n\nΜε εκτίμηση,\nInes Caradec"
    if letter_file.wide_fonts():
        made = await make_letter_file(text, folder=folder, **OWNER, day=DAY)
        shown = page_text(made.path)
        assert len(PdfReader(made.path).pages) == 1
        for part in ("Αγαπητοί κύριοι", "τεχνικός δοκιμών", "Αθήνα", "Με εκτίμηση"):
            assert part in shown, part
        made.path.chmod(0o644)
        made.path.unlink()
    # Without a font that holds them, a page with holes is not made.
    monkeypatch.setattr(letter_file, "wide_fonts", list)
    with pytest.raises(LetterError, match="did not compile"):
        await make_letter_file(text, folder=folder, **OWNER, day=DAY)
    assert list(folder.iterdir()) == []


async def test_no_font_shows_it_then_no_file(tectonic, folder):
    with pytest.raises(LetterError, match="did not compile"):
        await make_letter_file(
            "Bonjour,\n\n日本語の手紙です。\n\nInes Caradec", folder=folder, day=DAY
        )
    assert list(folder.iterdir()) == []


async def test_the_longest_text_fits_one_page_and_a_much_longer_one_is_refused(tectonic, folder):
    sentence = "Pendant quatre ans, des essais sur mortiers et bétons au laboratoire de Lyon. "
    body = (sentence * 60)[: LETTER_CHARS - 80]
    parts = [body[at : at + 460].strip() for at in range(0, len(body), 460)]
    text = "Madame, Monsieur,\n\n" + "\n\n".join(parts) + "\n\nCordialement,\nInes Caradec"
    assert LETTER_CHARS - 40 <= len(text) <= LETTER_CHARS
    made = await make_letter_file(text, folder=folder, **OWNER, day=DAY)
    assert len(PdfReader(made.path).pages) == 1
    assert squeezed(sentence) * 3 in squeezed(page_text(made.path))
    with pytest.raises(LetterError, match="too long for one page"):
        await make_letter_file(text + "\n\n" + sentence * 30, folder=folder, **OWNER, day=DAY)
    assert [path.name for path in folder.iterdir()] == [made.path.name]


async def test_many_short_lines_do_not_make_a_second_page(tectonic, folder):
    with pytest.raises(LetterError, match="pages"):
        await make_letter_file("Ligne\n" * 90, folder=folder, **OWNER, day=DAY)
    assert list(folder.iterdir()) == []
