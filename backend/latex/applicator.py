"""CVApplicator — validates and applies CVReplacement items to a LaTeX string."""
from __future__ import annotations

import logging
import re
import unicodedata

from backend.latex.escaping import fit_latex_edit
from backend.llm.validators import CVReplacement

logger = logging.getLogger(__name__)

_COMMENT_TOKEN_RE = re.compile(r"\\.|%", re.DOTALL)


def _in_comment(text: str, position: int) -> bool:
    line_start = text.rfind("\n", 0, position) + 1
    # Consuming control symbols together handles odd/even backslash parity.
    return any(m.group() == "%" for m in _COMMENT_TOKEN_RE.finditer(text, line_start, position))


# Headings (and the EXPERIENCE marker) whose text no edit may touch: facts about the past.
_HEADING_RE = re.compile(
    r"\\(?:section|cvsection)\*?\s*\{((?:[^{}]|\{[^{}]*\})*)\}"
    r"|\\begin\{rSection\}\s*\{((?:[^{}]|\{[^{}]*\})*)\}"
)
_PROTECTED_RE = re.compile(
    r"\b(experiences?|employment|work history|education|formations?|certifications?)\b"
)
_MARKER_RE = re.compile(r"JOBPILOT:EXPERIENCE:(START|END)")


def _protected(text: str, position: int) -> bool:
    """Is *position* under an Experience, Education or Certifications heading?"""
    marker = None
    for marker in _MARKER_RE.finditer(text, 0, position):
        pass
    if marker is not None and marker.group(1) == "START":
        return True
    title = ""
    for match in _HEADING_RE.finditer(text, 0, position):
        if not _in_comment(text, match.start()):
            title = match.group(1) or match.group(2) or ""
    plain = unicodedata.normalize("NFKD", re.sub(r"\\['`^\"]|[{}]", "", title))
    plain = "".join(c for c in plain if not unicodedata.combining(c)).casefold()
    return bool(_PROTECTED_RE.search(plain))


def _locate(haystack: str, needle: str) -> tuple[int, int] | None:
    """Find a visible span, preferring exact to whitespace-tolerant matches.

    Search the body first, then the preamble, where some templates define their
    text in macros. Ignore comments and text after the document's end. Returning
    positions lets callers replace the actual source span without changing an
    identical phrase elsewhere.
    """
    if not needle.strip():
        return None
    start, end = 0, len(haystack)
    for match in re.finditer(re.escape(r"\begin{document}"), haystack):
        if not _in_comment(haystack, match.start()):
            start = match.end()
            break
    for match in re.compile(re.escape(r"\end{document}")).finditer(haystack, start):
        if not _in_comment(haystack, match.start()):
            end = match.start()
            break
    patterns = [re.escape(needle), r"\s+".join(re.escape(tok) for tok in needle.split())]
    for first, last in ((start, end), (0, start)):
        for pattern in patterns:
            for match in re.compile(pattern).finditer(haystack, first, last):
                if not (
                    _in_comment(haystack, match.start())
                    or _protected(haystack, match.start())
                    or _protected(haystack, match.end())
                ):
                    return match.span()
    return None


class CVApplicator:
    """Apply confident edits to visible document spans while preserving LaTeX.

    Try at most three candidates in descending confidence order. Locate each
    source span exactly or with flexible whitespace, then escape new prose
    punctuation and reject incompatible structure. Applied copies record the
    actual source and inserted text so downstream diffs match the file.
    """

    MAX_REPLACEMENTS = 3

    def apply(
        self,
        cv_tex: str,
        replacements: list[CVReplacement],
    ) -> tuple[str, list[CVReplacement]]:
        """Apply validated replacements to cv_tex.

        Returns:
            (modified_tex, applied_replacements) — modified_tex equals cv_tex if nothing applied.
        """
        # Sort by confidence descending, cap at MAX_REPLACEMENTS
        candidates = sorted(replacements, key=lambda r: r.confidence, reverse=True)
        candidates = candidates[: self.MAX_REPLACEMENTS]

        result = cv_tex
        applied: list[CVReplacement] = []

        for r in candidates:
            if not r.is_applicable():
                logger.debug(
                    "Skipping replacement (confidence=%.2f < 0.7): %r",
                    r.confidence, r.original_text[:50],
                )
                continue

            location = _locate(result, r.original_text)
            if location is None:
                logger.warning(
                    "original_text not found in CV — skipping: %r", r.original_text[:80]
                )
                continue

            start, end = location
            span = result[start:end]
            replacement = fit_latex_edit(r.replacement_text, span)
            if replacement is None:
                logger.warning(
                    "Replacement cannot safely fit the LaTeX source span — skipping: %r",
                    r.replacement_text[:80],
                )
                continue

            result = result[:start] + replacement + result[end:]
            applied.append(r.model_copy(update={
                "original_text": span, "replacement_text": replacement,
            }))
            logger.info(
                "Applied replacement section=%s confidence=%.2f: %s",
                r.section, r.confidence, r.reason,
            )

        return result, applied
