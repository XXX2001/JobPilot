"""Writes edited sections back into LaTeX sources."""

from __future__ import annotations

import logging
import re

from backend.latex.escaping import escape_latex as _escape_latex

logger = logging.getLogger(__name__)


class LaTeXInjector:
    """Marker-based text replacement for the letter-pipeline.

    The CV pipeline is marker-free (see ``backend.latex.applicator.CVApplicator``);
    only the letter pipeline still uses JOBPILOT markers. The historical
    ``inject_summary_edit`` / ``inject_experience_edits`` methods were
    removed in the 2026-05-24 dead-code purge — they relied on
    ``CVSummaryEdit`` / ``CVExperienceEdit`` types that were never
    defined.
    """

    def _replace_marker_content(self, tex: str, marker: str, new_content: str) -> str:
        """Replace content between JOBPILOT:MARKER:START and END."""
        pattern = re.compile(
            rf"(% --- JOBPILOT:{marker}:START ---\n).*?(\n% --- JOBPILOT:{marker}:END ---)",
            re.DOTALL,
        )
        result, count = pattern.subn(lambda m: m[1] + new_content + m[2], tex)
        if count == 0:
            raise ValueError(f"Marker JOBPILOT:{marker} not found in LaTeX content")
        return result

    def inject_letter_edit(
        self, original_tex: str, new_paragraph: str | None, company_name: str
    ) -> str:
        """Replace company placeholders and optionally the letter paragraph.

        A None paragraph leaves the existing text and markers untouched.

        ``new_paragraph`` must already be LaTeX-safe by the time it reaches
        here — :meth:`backend.llm.cv_editor.CVEditor.edit_letter` escapes
        freshly-generated text but passes the original section content
        through verbatim on its no-new-commands fallback path, where
        re-escaping would corrupt any LaTeX escapes already present in the
        user's template.
        """
        tex = original_tex
        if new_paragraph is not None:
            tex = self._replace_marker_content(tex, "LETTER:PARA", new_paragraph)
        tex = tex.replace("{company_name}", _escape_latex(company_name))
        return tex
