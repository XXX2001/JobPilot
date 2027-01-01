"""Escape prose and fit edits to the LaTeX structure of their source span."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator

_ESCAPES = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
    "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
    "^": r"\textasciicircum{}", "~": r"\textasciitilde{}",
}
_SAFE_SYMBOLS = frozenset("%&#_${}'`\"^~=.-,/ @")
_ENVIRONMENT = frozenset({r"\begin", r"\end", r"\item"})
_LINE = re.compile(r"[^\n]*\n?")
_TOKEN_PATTERN = (
    r"(?P<accent>\\['`\"^~=.]\{[^{}]*\})|(?P<command>\\[a-zA-Z]+\*?)|"
    r"(?P<symbol>\\.)|(?P<trailing>\\$)|(?P<char>.)"
)


def _balanced(braces: list[str]) -> bool:
    depth = 0
    for brace in braces:
        depth += 1 if brace == "{" else -1
        if depth < 0:
            return False
    return depth == 0


def escape_latex(value: str) -> str:
    """Escape each original character once, leaving generated escapes intact."""
    return "".join(_ESCAPES.get(char, char) for char in value)


class _Source:
    """LaTeX source as tokens: what an edit may not change is counted by kind."""

    def __init__(self, text: str, lexer: re.Pattern[str], *, comments: bool) -> None:
        self.parts = list(_tokens(text, lexer, comments))
        self.counts = Counter(self.all("char"))
        self.commands = self.all("command")
        self.braces = [char for char in self.all("char") if char in "{}"]
        #: What must stay as it is. Dropping a bold command is harmless; dropping one half of an
        #: environment is not.
        self.structure = (
            self.all("comment"),
            [command for command in self.commands if command in _ENVIRONMENT],
            [value for value in self.all("symbol") if value[1] not in _SAFE_SYMBOLS],
        )

    def all(self, kind: str) -> list[str]:
        return [value for found, value in self.parts if found == kind]

    def is_tie(self, index: int) -> bool:
        """``5~years`` is a LaTeX non-breaking space; ``~40`` and ``10~15`` are prose."""
        if self.parts[index][1] != "~" or not 0 < index < len(self.parts) - 1:
            return False
        before, after = self.parts[index - 1][1][-1], self.parts[index + 1][1][0]
        return before.isalnum() and after.isalnum() and not (before.isdigit() and after.isdigit())


def _tokens(text: str, lexer: re.Pattern[str], comments: bool) -> Iterator[tuple[str, str]]:
    accent_ends: set[int] = set()
    position = 0
    while match := lexer.match(text, position):
        kind, value = str(match.lastgroup), match.group()
        if comments and kind == "char" and value == "%":
            # Comments end at the physical newline, regardless of apparent syntax inside.
            line = _LINE.match(text, position)
            kind, value = "comment", line[0] if line else value
        elif kind == "accent":
            # Keep accent braces intact while checking punctuation in their argument.
            accent_ends.add(match.end() - 1)
            kind, value = "fixed", value[:3]
        elif position in accent_ends:
            kind = "fixed"
        yield kind, value
        position += len(value)


def _keeps(old: _Source, new: _Source) -> bool:
    """Whether the new text leaves the LaTeX structure of the old one as it was."""
    # Plain prose may replace formatted text; only its table cells must still match.
    plain = not new.commands and not any(new.counts[char] for char in "#_$^{}")
    return (
        old.structure == new.structure
        and not new.all("trailing")
        and set(new.commands) <= set(old.commands)
        and all(old.counts[char] in (0, new.counts[char]) for char in ("&" if plain else "&#_$^"))
        and (not old.braces or old.braces == new.braces
             or _balanced(old.braces) and _balanced(new.braces))
        and (not old.counts["~"] or new.counts["~"] <= old.counts["~"])
    )


def fit_latex_edit(
    replacement: str, span: str, placeholders: tuple[str, ...] = (),
) -> str | None:
    """Escape new prose punctuation, rejecting changes to existing LaTeX structure.

    Placeholders are opaque literals. Existing comments, structural control
    symbols, braces and punctuation constrain what can safely replace the span.
    """
    literal = "|".join(re.escape(p) for p in sorted(set(placeholders), key=len, reverse=True) if p)
    lexer = re.compile(
        (rf"(?P<placeholder>{literal})|" if literal else "") + _TOKEN_PATTERN, re.DOTALL)
    old = _Source(span, lexer, comments=True)
    new = _Source(replacement, lexer, comments=bool(old.all("comment")))
    if not _keeps(old, new):
        return None
    escape = {char for char in "%&#_$^~" if not old.counts[char]}
    if not old.braces:
        escape.update("{}")
    return "".join(
        escape_latex(value)
        if kind == "char" and value in escape and not new.is_tie(index) else value
        for index, (kind, value) in enumerate(new.parts)
    )
