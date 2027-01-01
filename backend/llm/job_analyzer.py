"""Reads a posting beside the CV: what it asks for, and what of it the CV holds."""

from __future__ import annotations

from backend.llm import usage
from backend.llm.base import LLMClient
from backend.llm.cv_modifier import body_of
from backend.llm.job_context import JobContext
from backend.llm.prompts import JOB_ANALYZER_PROMPT
from backend.models.schemas import JobDetails
from backend.security.sanitizer import sanitize_for_prompt

#: A whole posting and a whole CV of usual length. Cut shorter, the analysis missed the
#: requirements at the end of a posting and the skills at the end of a CV.
DESCRIPTION_CHARS = 8000
CV_CHARS = 12000


class JobAnalyzer:
    def __init__(self, client: LLMClient) -> None:
        self._client = client

    async def analyze(self, job: JobDetails, cv_content: str) -> JobContext:
        prompt = JOB_ANALYZER_PROMPT.format(
            job_title=sanitize_for_prompt(job.title, 300, "title"),
            company=sanitize_for_prompt(job.company, 200, "company"),
            job_description=sanitize_for_prompt(job.description, DESCRIPTION_CHARS, "description"),
            cv_content=sanitize_for_prompt(body_of(cv_content), CV_CHARS, "cv"),
        )
        with usage.purpose("job context"):
            return await self._client.generate_json(prompt, JobContext)
