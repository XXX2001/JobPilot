"""Asks the writing model for at most three replacements in a CV."""

from __future__ import annotations

import logging

from backend.latex.edit_checks import plain_text
from backend.llm import language, usage
from backend.llm.base import LLMClient
from backend.llm.job_context import JobContext
from backend.llm.prompts import CV_MODIFIER_FROM_ASSESSMENT, CV_MODIFIER_SKILL
from backend.llm.validators import CVModifierOutput
from backend.matching.fit_engine import FitAssessment
from backend.models.schemas import JobDetails
from backend.security.sanitizer import sanitize_for_prompt

logger = logging.getLogger(__name__)

CV_CHARS = 50_000


def body_of(cv_tex: str) -> str:
    """From \\begin{document} on. The model never edits what comes before, which is 30-50% of
    the tokens of a usual CV. What it quotes still stands in the whole file."""
    return cv_tex[max(cv_tex.lower().find(r"\begin{document}"), 0) :]


def language_rule(cv_tex: str) -> str:
    """One line that names the CV's language, when its common words tell it. It goes with the
    applicant's context, so that the fixed part of the prompt stays the same."""
    found = language.detect(plain_text(body_of(cv_tex)))
    if found is None:
        return ""
    return (f"\nLanguage of the CV: {language.NAMES[found]}. Every replacement_text is in "
            f"{language.NAMES[found]}, also when the job posting is in another language.")


class CVModifier:
    def __init__(self, client: LLMClient) -> None:
        self._client = client

    async def modify(
        self, job: JobDetails, cv_tex: str, context: JobContext, additional_context: str = ""
    ) -> CVModifierOutput:
        """Edits for what the model read in the posting."""
        needs = context.to_markdown(job.title, job.company)
        return await self._ask(
            CV_MODIFIER_SKILL, cv_tex, additional_context,
            job_context_md=sanitize_for_prompt(needs, 10_000, "job_context"),
        )

    async def modify_from_assessment(
        self, cv_tex: str, assessment: FitAssessment, additional_context: str = ""
    ) -> CVModifierOutput:
        """Edits for the gaps that code found. A gap is a name of our list of skills, never
        text of the posting."""
        gaps = [f'{number}. "{gap.skill}" (criticality: {gap.criticality:.1f})'
                for number, gap in enumerate(assessment.critical_gaps[:5], 1)]
        covered = [f"- {skill}" for skill in assessment.covered_skills]
        return await self._ask(
            CV_MODIFIER_FROM_ASSESSMENT, cv_tex, additional_context,
            gaps_section="\n".join(gaps) or "No critical gaps identified.",
            covered_section="\n".join(covered) or "- (none identified)",
        )

    async def _ask(
        self, template: str, cv_tex: str, additional: str, **parts: str
    ) -> CVModifierOutput:
        body = body_of(cv_tex)
        if len(body) > CV_CHARS:
            logger.warning("The CV has %d characters: only %d are sent", len(body), CV_CHARS)
        facts = sanitize_for_prompt(additional or "None provided.", 2000, "additional_context")
        prompt = template.format(
            cv_tex=body[:CV_CHARS], additional_context=facts + language_rule(cv_tex), **parts
        )
        with usage.purpose("cv edit"):
            found = await self._client.generate_json(prompt, CVModifierOutput)
        return CVModifierOutput(replacements=found.top_three())
