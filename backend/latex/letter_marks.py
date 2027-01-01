"""The part of a letter template that the writing model may change, between two comments."""

from __future__ import annotations

import re

from backend.latex.escaping import escape_latex

_PARAGRAPH = re.compile(
    r"(% --- JOBPILOT:LETTER:PARA:START ---\n)(.*?)(\n% --- JOBPILOT:LETTER:PARA:END ---)", re.DOTALL
)
_MARK = re.compile(r"% --- JOBPILOT:(\w+(?::\w+)*):(START|END) ---")


def paragraph_of(tex: str) -> str | None:
    found = _PARAGRAPH.search(tex)
    return (found[2].strip() or None) if found else None


def filled(tex: str, paragraph: str | None, company: str) -> str:
    """The letter with the company's name, and with *paragraph* (already LaTeX) when given."""
    if paragraph is not None:
        tex = _PARAGRAPH.sub(lambda found: found[1] + paragraph + found[3], tex)
    return tex.replace("{company_name}", escape_latex(company))


def check(tex: str) -> tuple[bool, list[str]]:
    """Whether the template holds a marked part, and which marks miss their other half."""
    marks: dict[str, set[str]] = {"START": set(), "END": set()}
    for name, side in _MARK.findall(tex):
        marks[side].add(name)
    return bool(marks["START"] & marks["END"]), [
        *(f"Marker START without END: JOBPILOT:{name}" for name in sorted(marks["START"] - marks["END"])),
        *(f"Marker END without START: JOBPILOT:{name}" for name in sorted(marks["END"] - marks["START"])),
    ]
