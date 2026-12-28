"""Centralized sanitization module for all LLM-facing code."""
from __future__ import annotations

import ipaddress
import logging
import re
from urllib.parse import urlparse

from backend.defaults import (
    MAX_LEN_APPLY_URL,
)

logger = logging.getLogger(__name__)

_INJECTION_PATTERNS = [
    re.compile(r"\bignore\b.{0,80}\binstructions\b", re.IGNORECASE),
    re.compile(r"\bdisregard\b.{0,80}\b(?:above|previous)\b", re.IGNORECASE),
    re.compile(r"\byou are now\b", re.IGNORECASE),
    re.compile(r"^\s*new (role|instructions|task)\s*:", re.IGNORECASE),
    re.compile(r"^\s*(system|assistant)\s*:", re.IGNORECASE),
    re.compile(r"^\s*(IMPORTANT|CRITICAL):"),
]
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_INVISIBLE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad"
    r"\U000e0000-\U000e007f]"
)
_EXCESSIVE_WHITESPACE_RE = re.compile(r"[ \t]{3,}")
_PROMPT_SYNTAX_RE = re.compile(
    r"<\|[^|<>\n]{1,40}\|>|(?:<|&lt;)[\s\\/]*untrusted[\s\\_-]*data",
    re.IGNORECASE,
)
_SEPARATOR_RE = re.compile(r"^\s*(?:-{3,}|={3,})\s*$")


def sanitize_for_prompt(text: str, max_len: int, field_name: str = "") -> str:
    """Keep job content while neutralising syntax used to frame model prompts.

    Remove controls and invisible characters, collapse excessive whitespace,
    and replace model tokens and untrusted-data tag prefixes with ``[...]``.
    Drop separator-only lines; keep other lines, logging one warning with the
    field, suspicious-line count and first 100 characters of the first match.
    Truncate last so removed characters do not consume the length budget.
    """
    if not isinstance(text, str):
        text = str(text)
    text = _CONTROL_CHAR_RE.sub("", text)
    text = _INVISIBLE_RE.sub("", text)
    text = _EXCESSIVE_WHITESPACE_RE.sub(" ", text)
    text = _PROMPT_SYNTAX_RE.sub("[...]", text)

    lines = [line for line in text.splitlines() if not _SEPARATOR_RE.fullmatch(line)]
    suspicious = [line for line in lines if any(p.search(line) for p in _INJECTION_PATTERNS)]
    if suspicious:
        logger.warning(
            "Suspicious prompt instructions in field=%r: %d suspicious lines; first=%r",
            field_name, len(suspicious), suspicious[0][:100],
        )
    return "\n".join(lines)[:max(0, max_len)]


def wrap_untrusted(text: str, label: str) -> str:
    """Wrap *text* in XML-style structural delimiters to isolate untrusted data."""
    return f'<untrusted_data label="{label}">\n{text}\n</untrusted_data>'


def sanitize_url(url: str, max_len: int = MAX_LEN_APPLY_URL) -> str:
    """Validate and sanitize a URL.

    Returns the sanitized URL string, or an empty string if invalid.
    - Only http:// and https:// schemes are permitted.
    - Newlines and control characters are stripped.
    - Truncated to *max_len* (returns empty string if too long).
    """
    if not isinstance(url, str):
        return ""
    # Strip newlines and control chars
    url = _CONTROL_CHAR_RE.sub("", url).replace("\n", "").replace("\r", "")
    url = url.strip()
    if len(url) > max_len:
        logger.warning("URL truncated from %d to %d chars", len(url), max_len)
        return ""
    if not url.startswith(("http://", "https://")):
        if url:
            logger.warning("Rejected URL with invalid scheme: %r", url[:100])
        return ""
    # SSRF guard: a job/apply URL should never point at the local machine or
    # the private LAN. If the host is a literal private/loopback/link-local IP,
    # reject it so a crafted listing can't make the browser/enrich path probe
    # internal services or cloud-metadata endpoints. (DNS names are left to the
    # network layer — this blocks the cheap, direct-IP exfil vector.)
    host = urlparse(url).hostname or ""
    name = host.rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        logger.warning("Rejected URL pointing at non-public host: %r", url[:100])
        return ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    ):
        logger.warning("Rejected URL pointing at non-public host: %r", url[:100])
        return ""
    return url
