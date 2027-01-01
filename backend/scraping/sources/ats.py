"""The public job boards of four application systems: a whole board, or one posting of it."""

from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import Any, ClassVar
from urllib.parse import quote, unquote

import httpx
from pydantic import Field, StrictBool

from backend.matching.scorer import PROVISIONAL_MIN_CHARS
from backend.models.schemas import RawJob
from backend.scraping.html_text import html_to_markdown
from backend.scraping.sources.base import (
    ADAPTERS,
    Config,
    EpochMs,
    Ident,
    Item,
    Link,
    PollResult,
    Posted,
    Short,
    SourceError,
    Title,
    classify_response,
    description,
    read_jobs,
    send_logged_out,
)
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url

_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


@dataclass(frozen=True)
class Detail:
    is_open: bool | None  # None: the page does not say
    text: str
    apply_url: str | None


CLOSED = Detail(False, "", None)


def _paragraphs(*parts: str) -> str:
    return "\n\n".join(part for part in parts if part)


class _Named(Item):
    name: Short = ""


class _Labelled(Item):
    label: str = ""


class _Posting(Item, ABC):
    """One posting. ``PROOF``: an answer with none of these fields is no posting."""

    PROOF: ClassVar[frozenset[str]]
    id: Ident = ""
    apply_url: Link = ""

    @abstractmethod
    def job(self, slug: str) -> RawJob:
        """*slug*: the board's name in its address, for a board that names no company."""

    @abstractmethod
    def facts(self) -> dict[str, str]: ...

    @abstractmethod
    def body(self) -> str: ...

    def detail(self) -> Detail:
        if not self.model_fields_set & self.PROOF:
            raise ValueError("expected posting")
        body = self.body()
        facts = "\n".join(f"{label}: {fact}" for label, fact in self.facts().items() if fact)
        enough = len(body) >= PROVISIONAL_MIN_CHARS
        text = description(_paragraphs(facts, body)) if enough else ""
        return Detail(True, text, self.apply_url or None)


class _Greenhouse(_Posting):
    PROOF = frozenset({"content"})
    title: Title = ""
    company_name: Short = ""
    location: _Named = _Named()
    apply_url: Link = Field(default="", alias="absolute_url")
    first_published: Posted = None
    content: str = ""  # HTML, escaped once more

    def body(self) -> str:
        return html_to_markdown(html.unescape(self.content)).strip()

    def facts(self) -> dict[str, str]:
        return {"Location": self.location.name}

    def job(self, slug: str) -> RawJob:
        return RawJob(
            external_id=self.id, title=self.title, company=self.company_name or slug,
            location=self.location.name, description=description(self.body()),
            url=self.apply_url, apply_url=self.apply_url, posted_at=self.first_published,
            source_name="greenhouse",
        )


class _Ashby(_Posting):
    PROOF = frozenset({"id"})
    title: Title = ""
    location: Short = ""
    employment_type: str = Field(default="", alias="employmentType")
    text: str = Field(default="", alias="descriptionPlain")
    job_url: Link = Field(default="", alias="jobUrl")
    apply_url: Link = Field(default="", alias="applyUrl")
    published: Posted = Field(default=None, alias="publishedAt")

    def body(self) -> str:
        return self.text

    def facts(self) -> dict[str, str]:
        return {"Location": self.location, "Contract": self.employment_type}

    def job(self, slug: str) -> RawJob:
        return RawJob(
            external_id=self.id, title=self.title, company=slug, location=self.location,
            description=description(self.text), url=self.job_url,
            apply_url=self.apply_url or self.job_url, posted_at=self.published,
            source_name="ashby",
        )


class _Place(Item):
    full: Short = Field(default="", alias="fullLocation")


class _Field(Item):
    label: str = Field(default="", alias="fieldLabel")
    value: str = Field(default="", alias="valueLabel")


class _Section(Item):
    title: str = ""
    text: str = ""


class _Sections(Item):
    companyDescription: _Section = _Section()
    jobDescription: _Section = _Section()
    qualifications: _Section = _Section()
    additionalInformation: _Section = _Section()


class _JobAd(Item):
    sections: _Sections = _Sections()


class _SmartRecruiters(_Posting):
    """The list of a board has no texts: a job is scored by its title until its page is read."""

    PROOF = frozenset({"active", "ad", "id"})
    active: StrictBool | None = None
    title: Title = Field(default="", alias="name")
    company: _Named = _Named()
    location: _Place = _Place()
    released: Posted = Field(default=None, alias="releasedDate")
    contract: _Labelled = Field(default=_Labelled(), alias="typeOfEmployment")
    level: _Labelled = Field(default=_Labelled(), alias="experienceLevel")
    fields: list[_Field] = Field(default=[], alias="customField")
    ad: _JobAd = Field(default=_JobAd(), alias="jobAd")
    apply_url: Link = Field(default="", alias="applyUrl")

    def body(self) -> str:
        texts = [getattr(self.ad.sections, name) for name in _Sections.model_fields]
        read = [(section.title, html_to_markdown(section.text)) for section in texts]
        return _paragraphs(*(_paragraphs(title, text) for title, text in read if text)).strip()

    def facts(self) -> dict[str, str]:
        own = {field.label: field.value for field in self.fields[:10] if field.label}
        return {"Location": self.location.full, "Contract": self.contract.label,
                "Level": self.level.label} | own

    def detail(self) -> Detail:
        return CLOSED if self.active is False else replace(super().detail(), is_open=self.active)

    def job(self, slug: str) -> RawJob:
        url = sanitize_url(
            f"https://jobs.smartrecruiters.com/{quote(slug, safe='')}/{self.id}")
        return RawJob(
            external_id=self.id, title=self.title, company=self.company.name or slug,
            location=self.location.full, url=url, apply_url=url, posted_at=self.released,
            source_name="smartrecruiters",
        )


class _Categories(Item):
    location: str = ""
    commitment: str = ""
    all_locations: list[str] = Field(default=[], alias="allLocations")


class _List(Item):
    text: str = ""
    content: str = ""


class _Pay(Item):
    min: int | float | None = None
    max: int | float | None = None
    currency: str = ""
    interval: str = ""

    def text(self) -> str:
        amounts = "-".join(str(amount) for amount in (self.min, self.max) if amount is not None)
        return f"{amounts} {self.currency} {self.interval}".strip() if amounts else ""

    def yearly(self, amount: float | None) -> int | None:
        if amount is None or not self.interval.startswith("per-year"):
            return None
        return int(amount)


class _Lever(_Posting):
    PROOF = frozenset({"id", "plain", "lists"})
    title: Title = Field(default="", alias="text")
    categories: _Categories = _Categories()
    country: str = ""
    created: EpochMs = Field(default=None, alias="createdAt")
    plain: str = Field(default="", alias="descriptionPlain")
    lists: list[_List] = []
    pay: _Pay = Field(default=_Pay(), alias="salaryRange")
    pay_text: str = Field(default="", alias="salaryDescriptionPlain")
    more: str = Field(default="", alias="additionalPlain")
    hosted_url: Link = Field(default="", alias="hostedUrl")
    apply_url: Link = Field(default="", alias="applyUrl")

    def places(self) -> list[str]:
        """Primary location first: only the text before the first comma identifies a job."""
        places = [self.categories.location, *self.categories.all_locations]
        return list(dict.fromkeys(place for place in places if place))

    def body(self) -> str:
        sections = [part for section in self.lists
                    for part in (section.text, html_to_markdown(section.content).strip())]
        return _paragraphs(self.plain, *sections, self.pay_text, self.more)

    def facts(self) -> dict[str, str]:
        return {"Location": ", ".join(self.places()), "Contract": self.categories.commitment}

    def job(self, slug: str) -> RawJob:
        places = self.places()
        return RawJob(
            external_id=self.id, title=self.title, company=slug,
            location=sanitize_for_prompt(", ".join(places), 200, "location"),
            # The country is that of the primary location: with several, it would hide a job
            # that is also open in the owner's country.
            country=self.country if len(places) < 2 else "",
            salary_text=sanitize_for_prompt(self.pay.text(), 100, "salary"),
            salary_min=self.pay.yearly(self.pay.min), salary_max=self.pay.yearly(self.pay.max),
            description=description(self.body()), url=self.hosted_url,
            apply_url=self.apply_url or self.hosted_url, posted_at=self.created,
            source_name="lever",
        )


@dataclass(frozen=True)
class _Board:
    posting: type[_Posting]
    page: re.Pattern[str]  # the address of a posting: the board's name, then its number
    api: str  # {eu}: for a board of the European region
    one: str = ""  # added to *api* for one posting; empty: the board is read, and it is found there
    key: str = ""  # where the answer holds its list
    query: str = ""
    cap: int = 0  # the board says how many it has, and shows no more than this


_REGIONS = {"global": "", "eu": ".eu"}
ATS_BOARDS: dict[str, _Board] = {
    "greenhouse": _Board(
        _Greenhouse, re.compile(r"(?i:https://(?:job-)?boards\.greenhouse\.io)/([^/]+)/jobs/([0-9]+)/?"),
        "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", "/{id}", "jobs", "?content=true",
    ),
    "ashby": _Board(
        _Ashby, re.compile(rf"(?i:https://jobs\.ashbyhq\.com)/([^/]+)/({_UUID})(?:/.*)?"),
        "https://api.ashbyhq.com/posting-api/job-board/{slug}", key="jobs",
    ),
    "smartrecruiters": _Board(
        _SmartRecruiters,
        re.compile(r"(?i:https://jobs\.smartrecruiters\.com)/([^/]+)/([0-9]+)(?:-[^/]*)?/?"),
        "https://api.smartrecruiters.com/v1/companies/{slug}/postings", "/{id}", "content",
        "?limit=100", cap=100,
    ),
    "lever": _Board(
        _Lever, re.compile(rf"(?i:https://jobs(?P<eu>\.eu)?\.lever\.co)/([^/]+)/({_UUID})(?:/.*)?"),
        "https://api{eu}.lever.co/v0/postings/{slug}", "/{id}?mode=json", query="?mode=json",
    ),
}


def posting_ref(job_url: str | None) -> tuple[dict[str, str], str] | None:
    """The source and the number of a posting, for the exact address of one only."""
    if not job_url or re.search(r"[\s\\]", job_url):
        return None
    page = re.split("[?#]", job_url, maxsplit=1)[0]
    for name, board in ATS_BOARDS.items():
        if found := board.page.fullmatch(page):
            slug, ident = found.groups()[-2:]
            cfg = {"adapter": name, "slug": unquote(slug)}
            if name == "lever":
                cfg["region"] = "eu" if found["eu"] else "global"
            return cfg, ident
    return None


def _address(board: _Board, cfg: Config, tail: str) -> str:
    region = _REGIONS.get(cfg.get("region") or "global")
    if region is None:
        raise SourceError("transient", "unknown region")
    return board.api.format(eu=region, slug=quote(str(cfg["slug"]), safe="")) + tail


def _listed(board: _Board, body: Any) -> list[Any]:
    try:
        items = body[board.key] if board.key else body
    except (KeyError, TypeError) as exc:
        raise SourceError("transient", f"unexpected body: {type(exc).__name__}") from exc
    if not isinstance(items, list):
        raise SourceError("transient", "unexpected body: no list of postings")
    return items


def _json(response: httpx.Response) -> Any:
    classify_response(response)
    try:
        return response.json()
    except ValueError as exc:
        raise SourceError("transient", "unexpected body: no JSON") from exc


async def _poll(
    name: str, client: httpx.AsyncClient, cfg: Config, etag: str | None,
    last_scraped_at: datetime | None,
) -> PollResult:
    """One conditional GET returns the whole board."""
    board = ATS_BOARDS[name]
    # The ETag goes back verbatim, W/ prefix included: the strong form gets a 200.
    response = await send_logged_out(
        client, "GET", _address(board, cfg, board.query),
        headers={"If-None-Match": etag} if etag else {},
    )
    if response.status_code == 304:
        return PollResult(not_modified=True, etag=etag)
    body = _json(response)
    items = _listed(board, body)
    company = sanitize_for_prompt(str(cfg["slug"]), 200, "company")
    total = body.get("totalFound") if board.cap else None
    return PollResult(
        jobs=read_jobs(name, items,
                       lambda item: board.posting.model_validate(item).job(company)),
        etag=response.headers.get("etag"),
        truncated=isinstance(total, int) and total > board.cap,
    )


async def fetch_detail(client: httpx.AsyncClient, cfg: Config, external_id: str) -> Detail:
    """One posting. A refusal or malformed answer is uncertainty, never evidence of closure."""
    board = ATS_BOARDS.get(cfg.get("adapter", ""))
    if board is None:
        raise SourceError("transient", "unknown detail adapter")
    tail = board.one.format(id=quote(external_id, safe=""))
    response = await send_logged_out(client, "GET", _address(board, cfg, tail))
    if response.status_code in (404, 410):
        if "html" in response.headers.get("content-type", "").lower():
            raise SourceError("transient", "HTML instead of posting")
        if not board.one:  # Only the board was asked for: its name is wrong or has changed.
            raise SourceError("transient", "board not found")
        return CLOSED
    item = _json(response)
    try:
        if not board.one:
            numbered = {str(entry["id"] or ""): entry for entry in _listed(board, item)}
            if "" in numbered:  # It could be the one looked for: no proof of closure.
                raise ValueError("a posting without a number")
            if external_id not in numbered:
                return CLOSED
            item = numbered[external_id]
        return board.posting.model_validate(item).detail()
    except (ValueError, KeyError, TypeError) as exc:
        raise SourceError("transient", "unexpected posting shape") from exc


ADAPTERS.update({name: partial(_poll, name) for name in ATS_BOARDS})
