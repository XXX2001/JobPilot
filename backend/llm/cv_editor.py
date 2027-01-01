"""Writes the marked paragraph of the owner's letter template for one job."""

from __future__ import annotations

import logging

from backend.latex.escaping import fit_latex_edit
from backend.llm import usage
from backend.llm.base import LLMClient
from backend.llm.prompts import MOTIVATION_LETTER_PROMPT
from backend.llm.validators import LetterEdit
from backend.models.schemas import JobDetails
from backend.security.sanitizer import sanitize_for_prompt

logger = logging.getLogger(__name__)

#: A whole posting of usual length: cut at 500, the letter never saw the requirements.
DESCRIPTION_CHARS = 6000


class CVEditor:
    def __init__(self, client: LLMClient) -> None:
        self._client = client

    async def edit_letter(self, job: JobDetails, paragraph: str) -> LetterEdit:
        """The paragraph as LaTeX. Its own text when the edit does not fit its LaTeX."""
        prompt = MOTIVATION_LETTER_PROMPT.format(
            job_title=sanitize_for_prompt(job.title, 300, "title"),
            company=sanitize_for_prompt(job.company, 200, "company"),
            job_description_excerpt=sanitize_for_prompt(
                job.description, DESCRIPTION_CHARS, "description"
            ),
            letter_content=(
                "...\n% --- JOBPILOT:LETTER:PARA:START ---\n"
                f"{paragraph}\n% --- JOBPILOT:LETTER:PARA:END ---\n..."
            ),
        )
        with usage.purpose("letter edit"):
            edit = await self._client.generate_json(prompt, LetterEdit)
        # The model was shown LaTeX: escapes and commands that the paragraph has stay, and only
        # new prose is escaped. {company_name} is filled in later.
        fitted = fit_latex_edit(
            edit.edited_paragraph, paragraph, placeholders=("{company_name}",)
        )
        if not fitted:
            logger.warning("The letter edit does not fit the LaTeX paragraph: it stays as it is")
            return LetterEdit(edited_paragraph=paragraph, company_name=job.company)
        return LetterEdit(
            edited_paragraph=fitted, company_name=edit.company_name or job.company
        )
