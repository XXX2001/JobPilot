# pyright: basic
"""Read the RSS or Atom feed with which a site answers a search: one plain request, no page.

The fields of a feed are a standard, so there is nothing to learn. A feed is used only when the
results page itself names it (``named``) and when it brings the newest jobs first: a feed that
is cut off at the old end would hide every new job.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from itertools import pairwise
from urllib.parse import urljoin

import httpx
from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] - lxml has no stubs

from backend.matching.scorer import job_countries
from backend.models.schemas import RawJob
from backend.scraping import blocks, budget, plain_browser, public_net, site_map
from backend.scraping.boards import _tree
from backend.scraping.html_text import html_to_markdown
from backend.scraping.json_utils import ITEM_ERRORS, parse_posted_date, skip_item
from backend.scraping.scrapling_fetcher import SiteBlocked
from backend.scraping.sources.base import description
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url

_TYPES = ("application/rss+xml", "application/atom+xml")
_MAX_BYTES = 5_000_000
WITHIN_S = 20.0  # for the whole answer
_WITH_POSTCODE = re.compile(r", ?[A-Z]{2,3}, ?\d[\w -]*$")
_LAST_BRACKET = re.compile(r"\s*\(([^()]*)\)\s*$")


def named(page: str, url: str) -> str:
    """The address of the first feed that this page names in its head, on the same host, or ""."""
    tree = _tree(page)
    for link in tree.xpath("//link[@rel='alternate'][@href]") if tree is not None else ():
        address = sanitize_url(urljoin(url, link.get("href")))
        if link.get("type", "").strip().lower() in _TYPES and (
                address and site_map.host_of(address) == site_map.host_of(url)):
            return address
    return ""


async def _get(url: str) -> tuple[httpx.Response, bytes]:
    """One plain request without cookies, to the address that was checked, and no more of the
    answer than a feed needs: an endless one is cut off."""
    parts = httpx.URL(url)
    async with asyncio.timeout(WITHIN_S), httpx.AsyncHTTPTransport() as transport:
        request = httpx.Request(
            "GET", parts.copy_with(host=await public_net.public_address(parts.host)),
            headers={"Host": parts.netloc.decode("ascii"), "Accept-Encoding": "identity",
                     "User-Agent": f"python-httpx/{httpx.__version__}"},
            extensions={"sni_hostname": parts.host, "timeout": httpx.Timeout(10).as_dict()})
        answer, body = await transport.handle_async_request(request), bytearray()
        try:
            if answer.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("packed")  # of an unknown size
            async for piece in answer.stream:  # pyright: ignore[reportGeneralTypeIssues]
                body += piece
                if len(body) > _MAX_BYTES:
                    raise ValueError("too long")
        finally:
            await answer.aclose()
    return answer, bytes(body)


async def fetch(url: str, ticket: budget.Ticket | None = None) -> str:
    """The feed, inside the budget of its site. ``ticket``: of a visit under way, which settles
    it. Raises ``SiteBlocked`` when the site refuses."""
    grant = ticket or await budget.reserve(url)
    try:
        answer, body = await _get(url)
    except (OSError, TimeoutError, ValueError, httpx.HTTPError) as exc:
        if ticket is None:
            await budget.settle(grant, refused=False, note="no answer", answered=False)
        raise plain_browser.NoAnswer(f"no feed ({str(exc) or type(exc).__name__})") from None
    text = body.decode(answer.charset_encoding or "utf-8", "replace")
    page = _tree(text) if "<html" in text[:1000].lower() else None  # instead of the feed
    title = (page.findtext(".//title") or "") if page is not None else ""
    if why := blocks.of(url, title, answer.status_code):
        await budget.settle(
            grant, refused=True, note=why,
            retry_after=budget.retry_after_seconds(answer.headers))
        raise SiteBlocked(f"the site showed {why}")
    if ticket is None:
        await budget.settle(grant, refused=False, note="read")
    if answer.status_code != 200 or page is not None:
        raise plain_browser.NoAnswer(f"no feed (HTTP {answer.status_code})")
    return text


@dataclass(frozen=True)
class _Item:
    title: str
    link: str
    posted: str
    text: str


def _items(xml: str) -> Iterator[_Item]:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    tree = etree.fromstring(xml.strip().encode(), parser)
    if tree is None or etree.QName(tree).localname.lower() not in ("rss", "feed", "rdf"):
        raise ValueError("it is no feed")
    for item in tree.iter("{*}item", "{*}entry"):
        said: dict[str, str] = {}
        for child in item:
            if not isinstance(child.tag, str):
                continue
            name = etree.QName(child).localname
            # Atom gives the link as an attribute, and can name several.
            value = child.get("href", "") if name == "link" and child.get("href") else (
                "".join(child.itertext()))
            if child.get("rel", "alternate") == "alternate" and value.strip():
                said.setdefault(name, value.strip())
        yield _Item(
            said.get("title", ""), said.get("link", ""),
            said.get("pubDate") or said.get("published") or said.get("date")
            or said.get("updated", ""),
            said.get("encoded") or said.get("content") or said.get("description")
            or said.get("summary", ""))


def _date(text: str) -> object:
    try:
        return parsedate_to_datetime(text).isoformat()  # RSS
    except (TypeError, ValueError):
        return text


async def read(xml: str, url: str, source_name: str, company: str) -> list[RawJob]:
    """The jobs of the feed, each once, read beside the main loop. Only items on the host of the
    feed: others are news. Raises ``ValueError`` when it is no feed, or when none of its items is
    a job of the site."""
    return await asyncio.to_thread(_read, xml, url, source_name, company)


def _read(xml: str, url: str, source_name: str, company: str) -> list[RawJob]:
    jobs: dict[str, RawJob] = {}
    items = list(_items(xml))
    for item in items:
        address = sanitize_url(urljoin(url, item.link))
        ident = site_map.ident_of(address)
        if not ident or not item.title or site_map.host_of(address) != site_map.host_of(url):
            continue
        title, place = item.title, ""
        # "Technician (Lyon, FR, 69000)": of the brackets, only one that is a place.
        if (found := _LAST_BRACKET.search(title)) and (
                _WITH_POSTCODE.search(found[1]) or job_countries(found[1], "")):
            title, place = title[:found.start()], found[1]
        try:
            jobs.setdefault(ident, RawJob(
                external_id=f"{source_name}-{ident}",
                title=sanitize_for_prompt(title, 300, "title"),
                company=company,
                location=sanitize_for_prompt(place, 200, "location"),
                description=description(html_to_markdown(item.text)) if item.text else "",
                url=address,
                apply_url=address,
                posted_at=parse_posted_date(_date(item.posted)),
                source_name=source_name,
            ))
        except ITEM_ERRORS as exc:
            skip_item(source_name, exc)
    if items and not jobs:
        raise ValueError("no item of the feed is a job of this site")
    return list(jobs.values())


def newest_first(jobs: list[RawJob]) -> bool:
    dates = [job.posted_at for job in jobs if job.posted_at]
    return len(dates) >= 2 and all(new >= old for new, old in pairwise(dates))
