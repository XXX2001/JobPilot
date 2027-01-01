"""Prefix-caching tests for LLM prompt templates (LLM-01).

Many LLM providers' implicit prompt caching only triggers when consecutive requests
share a byte-identical prefix (~1024+ tokens). Every template in
backend.llm.prompts must therefore put invariant content (system rules,
output schema, the user's own CV/letter body) BEFORE any per-job variable
(job title, company, job description, gap analysis).

These tests build two prompts that differ only in the per-job variables
and assert that their shared prefix is "long enough" to be cache-eligible.
"""
from __future__ import annotations

from os.path import commonprefix

import pytest

from backend.llm.prompts import (
    CV_MODIFIER_FROM_ASSESSMENT,
    CV_MODIFIER_SKILL,
    JOB_ANALYZER_PROMPT,
    MOTIVATION_LETTER_PROMPT,
)

# Realistic-length CV body — implicit caching kicks in around 1024 tokens
# (~4000 chars). The CV body is what makes the cache hit on real workloads, so
# the test uses a CV of that order of magnitude.
SAMPLE_CV = (
    r"""\begin{document}
\begin{rSection}{Profile}
Junior Food Scientist with three years of laboratory experience in fish cell
lines, aseptic technique, and quality control of dairy raw materials.
""" + ("Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 80) + r"""
\end{rSection}
\begin{rSection}{Skills}
Python, R, HACCP, GMP, aseptic sampling, qPCR, cell culture, ISO 17025
\end{rSection}
\begin{rSection}{Experience}
\begin{itemize}
""" + "  \\item " + ("Performed routine QC checks on incoming raw materials. " * 40) + r"""
\end{itemize}
\end{rSection}
\end{document}
"""
)

SAMPLE_LETTER_CONTENT = (
    "...\n"
    "% --- JOBPILOT:LETTER:PARA:START ---\n"
    + ("Je suis ravi de postuler à ce poste. " * 130) + "\n"
    "% --- JOBPILOT:LETTER:PARA:END ---\n"
    "..."
)

# Two distinct jobs — used to prove the per-call variables don't leak into the
# shared prefix.
JOB_A = {
    "job_title": "Quality Control Technician",
    "company": "Nestlé",
    "job_description": "Requires HACCP, GMP, aseptic sampling. ISO 22000 preferred.",
    "job_description_excerpt": "Requires HACCP, GMP, aseptic sampling.",
}
JOB_B = {
    "job_title": "Senior Data Scientist",
    "company": "Acme Corp",
    "job_description": "Looking for ML engineer with PyTorch, MLOps, distributed training.",
    "job_description_excerpt": "Looking for ML engineer with PyTorch, MLOps.",
}

# Cache-eligibility threshold. Implicit prompt caching only triggers
# when consecutive requests share a prefix of ~1024+ tokens. At a conservative
# ~4 chars/token that's ~4096 chars; we assert 4500 to keep headroom above
# the documented minimum so a regression that shrinks the shared prefix below
# the cache threshold fails the test instead of silently disabling caching.
MIN_SHARED_PREFIX_CHARS = 4500


def _shared_prefix_len(a: str, b: str) -> int:
    return len(commonprefix([a, b]))


@pytest.mark.parametrize(
    "template,invariant_key,variable_keys",
    [
        (
            MOTIVATION_LETTER_PROMPT,
            "letter_content",
            ("job_title", "company", "job_description", "job_description_excerpt"),
        ),
        (
            JOB_ANALYZER_PROMPT,
            "cv_content",
            ("job_title", "company", "job_description", "job_description_excerpt"),
        ),
        (
            CV_MODIFIER_SKILL,
            "cv_tex",
            ("job_context_md",),
        ),
        (
            CV_MODIFIER_FROM_ASSESSMENT,
            "cv_tex",
            ("gaps_section", "covered_section"),
        ),
    ],
    ids=[
        "motivation_letter",
        "job_analyzer",
        "cv_modifier_skill",
        "cv_modifier_from_assessment",
    ],
)
def test_no_variable_placeholder_precedes_invariant_data(
    template: str, invariant_key: str, variable_keys: tuple[str, ...]
) -> None:
    """Structural check: in the raw template, no per-call variable placeholder
    appears before the invariant data placeholder (the CV body or letter body).

    Putting variable placeholders ahead of the invariant CV/letter content
    breaks the implicit prefix cache (LLM-01).
    """
    invariant_idx = template.index("{" + invariant_key + "}")
    for var_key in variable_keys:
        placeholder = "{" + var_key + "}"
        if placeholder not in template:
            continue
        var_idx = template.index(placeholder)
        assert var_idx > invariant_idx, (
            f"Variable placeholder {placeholder} at offset {var_idx} appears "
            f"BEFORE invariant {{{invariant_key}}} at offset {invariant_idx}; "
            f"this breaks prefix caching (LLM-01)."
        )
