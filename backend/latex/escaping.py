"""Escape prose and fit edits to the LaTeX structure of their source span."""
from __future__ import annotations

import re
from collections import Counter

_ESCAPES = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
    "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
    "^": r"\textasciicircum{}", "~": r"\textasciitilde{}",
}
_SAFE_SYMBOLS = frozenset("%&#_${}'`\"^~=.-,/ @")
_ENVIRONMENT = frozenset({r"\begin", r"\end", r"\item"})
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


def fit_latex_edit(
    replacement: str, span: str, placeholders: tuple[str, ...] = (),
) -> str | None:
    """Escape new prose punctuation, rejecting changes to existing LaTeX structure.

    Placeholders are opaque literals. Existing comments, structural control
    symbols, braces and punctuation constrain what can safely replace the span.
    """
    literal = "|".join(re.escape(p) for p in sorted(set(placeholders), key=len, reverse=True) if p)
    pattern = (rf"(?P<placeholder>{literal})|" if literal else "") + _TOKEN_PATTERN
    lexer = re.compile(pattern, re.DOTALL)

    def scan(text: str, keep_comments: bool) -> list[tuple[str, str]]:
        parts = []
        accent_ends = set()
        position = 0
        while position < len(text):
            match = lexer.match(text, position)
            assert match is not None and match.lastgroup is not None
            kind, value = match.lastgroup, match.group()
            if kind == "char" and value == "%" and keep_comments:
                # Comments end at the physical newline, regardless of apparent syntax inside.
                end = text.find("\n", position)
                end = len(text) if end < 0 else end + 1
                parts.append(("comment", text[position:end]))
                position = end
                continue
            if kind == "accent":
                # Keep accent braces intact while checking punctuation in their argument.
                accent_ends.add(match.end() - 1)
                parts.append(("fixed", value[:3]))
                position += 3
                continue
            if position in accent_ends:
                kind = "fixed"
            parts.append((kind, value))
            position = match.end()
        return parts

    original = scan(span, True)
    comments = [value for kind, value in original if kind == "comment"]
    edited = scan(replacement, bool(comments))
    if comments != [value for kind, value in edited if kind == "comment"]:
        return None
    if any(kind == "trailing" for kind, _ in edited):
        return None
    old_commands = [value for kind, value in original if kind == "command"]
    new_commands = [value for kind, value in edited if kind == "command"]
    if not set(new_commands) <= set(old_commands):
        return None
    # Dropping \textbf is harmless; dropping one half of an environment is not.
    old_environment = [c for c in old_commands if c in _ENVIRONMENT]
    if old_environment != [c for c in new_commands if c in _ENVIRONMENT]:
        return None

    def structural_controls(parts):
        return [v for kind, v in parts if kind == "symbol" and v[1] not in _SAFE_SYMBOLS]

    if structural_controls(original) != structural_controls(edited):
        return None
    old_counts = Counter(value for kind, value in original if kind == "char")
    new_counts = Counter(value for kind, value in edited if kind == "char")
    # Plain prose may replace formatted text; only its table cells must still match.
    plain = not new_commands and not any(new_counts[char] for char in "#_$^{}")
    for char in "&" if plain else "&#_$^":
        if old_counts[char] and old_counts[char] != new_counts[char]:
            return None
    old_braces = [value for kind, value in original if kind == "char" and value in "{}"]
    new_braces = [value for kind, value in edited if kind == "char" and value in "{}"]
    if old_braces and old_braces != new_braces and not (
        _balanced(old_braces) and _balanced(new_braces)
    ):
        return None
    if old_counts["~"] and new_counts["~"] > old_counts["~"]:
        return None

    escape = {char for char in "%&#_$^~" if not old_counts[char]}
    if not old_braces:
        escape.update("{}")

    def tie(index: int) -> bool:
        """``5~years`` is a LaTeX non-breaking space; ``~40`` and ``10~15`` are prose."""
        if edited[index][1] != "~" or not 0 < index < len(edited) - 1:
            return False
        before, after = edited[index - 1][1][-1], edited[index + 1][1][0]
        return before.isalnum() and after.isalnum() and not (before.isdigit() and after.isdigit())

    return "".join(
        escape_latex(value) if kind == "char" and value in escape and not tie(index) else value
        for index, (kind, value) in enumerate(edited)
    )
