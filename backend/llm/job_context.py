"""JobContext — structured output of the job analysis LLM call."""
from __future__ import annotations

from pydantic import BaseModel


class JobContext(BaseModel):
    required_skills: list[str]
    nice_to_have_skills: list[str]
    keywords: list[str]
    candidate_matches: list[str]   # skills already on CV that match job
    candidate_gaps: list[str]      # required skills NOT on CV
    do_not_touch: list[str]        # locked fields (always include dates, grades, etc.)
    top_changes_hint: list[str]    # LLM's suggested edit targets (max 3)

    def to_markdown(self, job_title: str, company: str) -> str:
        """The part of the CV edit prompt about the job."""

        def listed(items: list[str], empty: str) -> str:
            return "\n".join(f"- {item}" for item in items) or f"- ({empty})"

        hints = [f"{n}. {hint}" for n, hint in enumerate(self.top_changes_hint[:3], 1)]
        return f"""# Job Context: {job_title} at {company}

## Required Skills (candidate HAS these)
{listed(self.candidate_matches, "none identified")}

## Required Skills (candidate LACKS — motivation framing only)
{listed(self.candidate_gaps, "none — candidate matches all requirements")}

## Nice-to-Have Skills
{listed(self.nice_to_have_skills, "none listed")}

## Keywords to Weave In
{listed(self.keywords, "none identified")}

## Top Suggested Changes (max 3)
{chr(10).join(hints) or "- (none suggested)"}

## DO NOT TOUCH (these fields must remain identical)
{listed(self.do_not_touch, "none specified — use default list")}
"""
