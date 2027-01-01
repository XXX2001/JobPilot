"""Schemas that check the writing model's answers."""

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class LetterEdit(BaseModel):
    edited_paragraph: str
    company_name: str


class CVReplacement(BaseModel):
    # A model that is not held to the list answers with the heading of the CV itself.
    section: Literal["Profile", "Skills", "Additional Information"]
    original_text: str              # verbatim substring that must exist in the CV
    replacement_text: str           # the new text to substitute in
    reason: str                     # human-readable explanation
    job_requirement_matched: str    # which job requirement this addresses
    confidence: float = Field(ge=0, le=1)  # only apply if >= 0.7

    @field_validator("section", mode="before")
    @classmethod
    def known_section(cls, v: object) -> object:
        """Map the CV's own heading ("Technical Skills", "Profil") to one of the three names."""
        if not isinstance(v, str) or v in ("Profile", "Skills", "Additional Information"):
            return v
        name = v.casefold()
        if re.search(r"skill|comp[eé]tence|kenntnis|f[aä]higkeit|habilidad|competenc", name):
            return "Skills"
        if re.search(r"profil|summary|about|objecti|r[eé]sum[eé]|pr[eé]sentation|perfil", name):
            return "Profile"
        return "Additional Information"


class CVModifierOutput(BaseModel):
    replacements: list[CVReplacement] = []

    def top_three(self) -> list[CVReplacement]:
        """The surest ones first, and none below 0.7."""
        applicable = [r for r in self.replacements if r.confidence >= 0.7]
        return sorted(applicable, key=lambda r: r.confidence, reverse=True)[:3]
