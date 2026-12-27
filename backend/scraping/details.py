"""Read public posting evidence without borrowing the owner's site credentials."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

import httpx

from backend.matching.scorer import PROVISIONAL_MIN_CHARS
from backend.scraping.html_text import html_to_markdown
from backend.scraping.sources.base import SourceError, classify_response, send_logged_out
from backend.scraping.sources.lever import URLS
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url

DETAIL_ADAPTERS = frozenset({"smartrecruiters", "greenhouse", "ashby", "lever"})
_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


@dataclass(frozen=True)
class Detail:
    is_open: bool | None
    text: str
    apply_url: str | None


def posting_ref(job_url: str | None) -> tuple[dict, str] | None:
    """Only exact hosted posting URLs identify a public detail endpoint."""
    if not job_url or re.search(r"[\s\\]", job_url):
        return None
    try:
        parsed = urlsplit(job_url)
        if (parsed.scheme != "https" or parsed.username is not None
                or parsed.password is not None or ":" in parsed.netloc):
            return None
        host = parsed.hostname
    except ValueError:
        return None
    region = None
    if host == "jobs.smartrecruiters.com":
        adapter, pattern = "smartrecruiters", r"/([^/]+)/([0-9]+)(?:-[^/]*)?/?"
    elif host in {"boards.greenhouse.io", "job-boards.greenhouse.io"}:
        adapter, pattern = "greenhouse", r"/([^/]+)/jobs/([0-9]+)/?"
    elif host == "jobs.ashbyhq.com":
        adapter, pattern = "ashby", rf"/([^/]+)/({_UUID})(?:/.*)?"
    elif host in {"jobs.lever.co", "jobs.eu.lever.co"}:
        adapter, pattern = "lever", rf"/([^/]+)/({_UUID})(?:/.*)?"
        region = "eu" if host == "jobs.eu.lever.co" else "global"
    else:
        return None
    match = re.fullmatch(pattern, parsed.path)
    if match is None:
        return None
    cfg = {"adapter": adapter, "slug": unquote(match[1])}
    if region:
        cfg["region"] = region
    return cfg, match[2]


def _object(value: object) -> dict:
    """A null optional field is an absent one."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


def _text(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("expected text")
    return value.strip()


def _list(value: object) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("expected list")
    return value


def _detail(adapter: str, item: dict) -> Detail:
    facts: list[str] = []

    def fact(label: str, value: object) -> None:
        if text := _text(value):
            facts.append(f"{label}: {text}")

    if adapter == "smartrecruiters":
        active = item.get("active")
        if active is not None and not isinstance(active, bool):
            raise ValueError("expected active boolean")
        if active is False:
            return Detail(False, "", None)
        if not any(key in item for key in ("active", "jobAd", "id")):
            raise ValueError("expected posting")
        fact("Location", _object(item.get("location", {})).get("fullLocation"))
        fact("Contract", _object(item.get("typeOfEmployment", {})).get("label"))
        fact("Level", _object(item.get("experienceLevel", {})).get("label"))
        for field in _list(item.get("customField", []))[:10]:
            field = _object(field)
            if label := _text(field.get("fieldLabel")):
                fact(label, field.get("valueLabel"))
        sections = _object(_object(item.get("jobAd", {})).get("sections", {}))
        parts = []
        for key in ("companyDescription", "jobDescription", "qualifications",
                    "additionalInformation"):
            section = _object(sections.get(key, {}))
            text = html_to_markdown(_text(section.get("text")))
            if text:
                parts.append("\n\n".join(filter(None, [_text(section.get("title")), text])))
        body, link, is_open = "\n\n".join(parts), item.get("applyUrl"), active
    elif adapter == "greenhouse":
        if "content" not in item:
            raise ValueError("expected posting content")
        fact("Location", _object(item.get("location", {})).get("name"))
        body = html_to_markdown(html.unescape(_text(item.get("content"))))
        link, is_open = item.get("absolute_url"), True
    elif adapter == "ashby":
        fact("Location", item.get("location"))
        fact("Contract", item.get("employmentType"))
        body, link, is_open = _text(item.get("descriptionPlain")), item.get("applyUrl"), True
    else:
        if not any(key in item for key in ("id", "descriptionPlain", "lists")):
            raise ValueError("expected posting")
        categories = _object(item.get("categories", {}))
        places = [categories.get("location"), *_list(categories.get("allLocations", []))]
        fact("Location", ", ".join(dict.fromkeys(_text(p) for p in places if p)))
        fact("Contract", categories.get("commitment"))
        parts = [_text(item.get("descriptionPlain"))]
        for section in _list(item.get("lists", [])):
            section = _object(section)
            parts += [_text(section.get("text")), html_to_markdown(_text(section.get("content")))]
        parts += [_text(item.get("salaryDescriptionPlain")), _text(item.get("additionalPlain"))]
        body, link, is_open = "\n\n".join(filter(None, parts)), item.get("applyUrl"), True
    body = body.strip()
    text = "\n\n".join(filter(None, ["\n".join(facts), body]))
    text = (sanitize_for_prompt(text, 20000, "description")
            if len(body) >= PROVISIONAL_MIN_CHARS else "")
    return Detail(is_open, text, sanitize_url(_text(link)) or None)


async def fetch_detail(client: httpx.AsyncClient, cfg: dict, external_id: str) -> Detail:
    """A refusal or malformed board is uncertainty, never evidence of closure."""
    adapter = cfg.get("adapter")
    slug, ident = quote(str(cfg.get("slug") or ""), safe=""), quote(external_id, safe="")
    if adapter == "smartrecruiters":
        url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{ident}"
    elif adapter == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{ident}"
    elif adapter == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    elif adapter == "lever" and (cfg.get("region") or "global") in URLS:
        url = URLS[cfg.get("region") or "global"].format(slug=slug)
        url = url.replace("?mode=json", f"/{ident}?mode=json")
    else:
        raise SourceError("transient", "unknown detail adapter or region")
    response = await send_logged_out(client, "GET", url)
    if response.status_code in (404, 410):
        if "html" in response.headers.get("content-type", "").lower():
            raise SourceError("transient", "HTML instead of posting")
        if adapter == "ashby":
            # Only the board was asked for: its name is wrong or has changed.
            raise SourceError("transient", "board not found")
        return Detail(False, "", None)
    classify_response(response)
    try:
        item = _object(response.json())
        if adapter == "ashby":
            jobs = item["jobs"]
            # An entry without an ID could be the one looked for: not proof of closure.
            if not isinstance(jobs, list) or not all(
                isinstance(entry, dict) and entry.get("id") for entry in jobs
            ):
                raise ValueError("unreadable board")
            found = next((entry for entry in jobs if str(entry["id"]) == external_id), None)
            return _detail(adapter, found) if found else Detail(False, "", None)
        return _detail(adapter, item)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SourceError("transient", "unexpected posting shape") from exc
