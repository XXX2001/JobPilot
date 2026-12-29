"""CVModifier — whole-CV LLM call that returns surgical replacements."""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from backend.llm import usage
from backend.llm.job_context import JobContext

if TYPE_CHECKING:
    from backend.matching.fit_engine import FitAssessment
from backend.llm.prompts import CV_MODIFIER_SKILL
from backend.llm.validators import CVModifierOutput
from backend.models.schemas import JobDetails
from backend.security.sanitizer import sanitize_for_prompt

logger = logging.getLogger(__name__)

# Regex to find \begin{document} — everything before it is preamble (packages,
# macros, font config) that the AI never modifies. Stripping it saves ~30-50%
# of input tokens on typical CVs.
_BEGIN_DOC_RE = re.compile(r"\\begin\{document\}", re.IGNORECASE)


def _strip_preamble(cv_tex: str) -> str:
    """Return only the document body (from \\begin{document} onward).

    The AI only edits content sections (Profile, Skills, etc.), never the
    preamble. Sending the preamble wastes tokens and can confuse the model.
    The returned text still starts with \\begin{document} so any original_text
    the AI produces will still be found in the full CV source.
    """
    m = _BEGIN_DOC_RE.search(cv_tex)
    if m:
        return cv_tex[m.start():]
    # No \begin{document} found — send the whole thing (unusual but safe)
    return cv_tex


def language_rule(cv_tex: str) -> str:
    """One line that names the CV's language, when its common words tell it."""
    from backend.latex.edit_checks import plain_text
    from backend.llm import language

    found = language.detect(plain_text(_strip_preamble(cv_tex)))
    if found is None:
        return ""
    # It goes with the applicant's context: the fixed part of the prompt stays the same.
    return (f"\nLanguage of the CV: {language.NAMES[found]}. Every replacement_text is in "
            f"{language.NAMES[found]}, also when the job posting is in another language.")


class CVModifier:
    """Single LLM call: full CV text + JobContext → CVModifierOutput (≤3 replacements)."""

    def __init__(self, client=None) -> None:
        from backend.llm.factory import make_llm_client
        self._client = client or make_llm_client()

    async def modify(
        self,
        job: JobDetails,
        cv_tex: str,
        context: JobContext,
        additional_context: str = "",
    ) -> CVModifierOutput:
        body = _strip_preamble(cv_tex)
        if len(body) > 50_000:
            logger.warning("CV body exceeds 50KB (%d chars), truncating", len(body))
            body = body[:50_000]
        context_md = sanitize_for_prompt(
            context.to_markdown(job.title, job.company), 10_000, "job_context"
        )
        clean_additional = sanitize_for_prompt(
            additional_context or "None provided.", 2000, "additional_context"
        )
        prompt = CV_MODIFIER_SKILL.format(
            job_context_md=context_md,
            cv_tex=body,
            additional_context=clean_additional + language_rule(cv_tex),
        )
        with usage.purpose("cv edit"):
            raw = await self._client.generate_json(prompt, CVModifierOutput)
        # Enforce ≤3 cap and confidence threshold at the class boundary
        return CVModifierOutput(replacements=raw.top_three())

    async def modify_from_assessment(
        self,
        job: JobDetails,  # noqa: ARG002 — kept for API consistency with modify()
        cv_tex: str,
        assessment: FitAssessment,
        additional_context: str = "",
    ) -> CVModifierOutput:
        """Targeted CV modification using FitAssessment gap analysis."""
        from backend.llm.prompts import CV_MODIFIER_FROM_ASSESSMENT

        body = _strip_preamble(cv_tex)
        if len(body) > 50_000:
            logger.warning("CV body exceeds 50KB (%d chars), truncating", len(body))
            body = body[:50_000]

        # Build gaps section. A gap is a canonical gazetteer name, never posting text.
        gaps_lines = [
            f"{i}. \"{gap.skill}\" (criticality: {gap.criticality:.1f})"
            for i, gap in enumerate(assessment.critical_gaps[:5], 1)
        ]
        gaps_section = "\n".join(gaps_lines) if gaps_lines else "No critical gaps identified."

        # Build covered section
        covered_section = "\n".join(
            f"- {s}" for s in assessment.covered_skills
        ) if assessment.covered_skills else "- (none identified)"

        prompt = CV_MODIFIER_FROM_ASSESSMENT.format(
            gaps_section=gaps_section,
            covered_section=covered_section,
            cv_tex=body,
            additional_context=sanitize_for_prompt(
                additional_context or "None provided.", 2000, "additional_context"
            ) + language_rule(cv_tex),
        )

        with usage.purpose("cv edit"):
            raw = await self._client.generate_json(prompt, CVModifierOutput)
        return CVModifierOutput(replacements=raw.top_three())
