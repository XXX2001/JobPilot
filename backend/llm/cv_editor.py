"""CVEditor — uses the configured LLM client + prompts to produce surgical LaTeX edits (T13)."""

from __future__ import annotations

import logging
from typing import Optional

from backend.llm import usage
from backend.latex.escaping import fit_latex_edit
from backend.latex.parser import LaTeXSections
from backend.llm.base import LLMClient, LLMJSONError
from backend.llm.prompts import MOTIVATION_LETTER_PROMPT
from backend.llm.validators import LetterEdit
from backend.models.schemas import JobDetails
from backend.security.sanitizer import sanitize_for_prompt

logger = logging.getLogger(__name__)


class CVEditor:
    """High-level editor that orchestrates LLM prompts for CV tailoring."""

    # A whole posting of usual length: cut at 500, the letter never saw the requirements.
    MAX_DESCRIPTION_CHARS = 6000

    def __init__(self, client: "LLMClient | None" = None) -> None:
        from backend.llm.factory import make_llm_client
        self._client = client or make_llm_client()

    def _excerpt(self, text: str) -> str:
        """Truncate job description to MAX_DESCRIPTION_CHARS."""
        if len(text) <= self.MAX_DESCRIPTION_CHARS:
            return text
        return text[: self.MAX_DESCRIPTION_CHARS] + "…"

    async def edit_letter(
        self,
        job: JobDetails,
        sections: LaTeXSections,
    ) -> Optional[LetterEdit]:
        """Return LetterEdit for the customizable paragraph, or None if absent."""
        if not sections.letter_paragraph:
            logger.debug("No letter paragraph section; skipping letter edit.")
            return None

        # Reconstruct a minimal letter view showing the customizable section
        letter_content = (
            "...\n"
            "% --- JOBPILOT:LETTER:PARA:START ---\n"
            f"{sections.letter_paragraph}\n"
            "% --- JOBPILOT:LETTER:PARA:END ---\n"
            "..."
        )

        prompt = MOTIVATION_LETTER_PROMPT.format(
            job_title=sanitize_for_prompt(job.title, 300, "title"),
            company=sanitize_for_prompt(job.company, 200, "company"),
            job_description_excerpt=sanitize_for_prompt(
                self._excerpt(job.description), self.MAX_DESCRIPTION_CHARS + 1, "description"
            ),
            letter_content=letter_content,
        )

        try:
            with usage.purpose("letter edit"):
                edit = await self._client.generate_json(prompt, LetterEdit)
        except LLMJSONError as exc:
            logger.warning("LLM JSON error for letter edit: %s", exc)
            raise

        # The model was shown LaTeX, so keep escapes and commands already in the
        # paragraph and escape only new prose. {company_name} is filled in later.
        paragraph = fit_latex_edit(
            edit.edited_paragraph, sections.letter_paragraph, placeholders=("{company_name}",)
        )
        if paragraph is None:
            logger.warning("Letter edit does not fit the LaTeX paragraph — using original.")
            return LetterEdit(
                edited_paragraph=sections.letter_paragraph, company_name=job.company
            )
        return LetterEdit(edited_paragraph=paragraph, company_name=edit.company_name)
