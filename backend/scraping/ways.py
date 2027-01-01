"""The way into a site that the owner added: what its first visit learnt, or how that ended.

Kept in ``JobSource.config["visit"]``. How the pages are read is kept beside it, per host
(``site_map.py``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlsplit

from pydantic import Field, TypeAdapter, ValidationError

from backend.models.job import JobSource
from backend.scraping import known_sites
from backend.scraping.known_sites import Query
from backend.scraping.page_maps import Frozen

KEYWORD, PLACE = "{keyword}", "{place}"


class _Way(Frozen):
    address: str  # of one search, as a template of ``known_sites.Search``

    def at(self, query: Query) -> str:
        return known_sites.Search(self.address).address(query)


class Feed(_Way):
    """The site answers a search with an RSS or Atom feed: one plain request, no page."""

    kind: Literal["feed"] = "feed"


class Pages(_Way):
    """The results page, opened in a browser without a sign-in and read with the site's map."""

    kind: Literal["pages"] = "pages"


Way = Feed | Pages


class Learnt(Frozen):
    kind: Literal["learnt"] = "learnt"
    way: Annotated[Way, Field(discriminator="kind")]
    at: datetime  # naive UTC


class Asks(Frozen):
    """The jobs are at another host, which the owner has to confirm once."""

    kind: Literal["asks"] = "asks"
    address: str


class NotLearnt(Frozen):
    kind: Literal["not_learnt"] = "not_learnt"
    why: str


Visit = Learnt | Asks | NotLearnt
_VISIT: TypeAdapter[Visit] = TypeAdapter(Annotated[Visit, Field(discriminator="kind")])


def visit_of(config: dict[str, Any] | None) -> Visit | None:
    """How the first visit ended; None before it, and where JobPilot no longer knows the form."""
    try:
        return _VISIT.validate_python((config or {}).get("visit"))
    except ValidationError:
        return None


def way_of(source: JobSource) -> Way | None:
    visit = visit_of(source.config)
    return visit.way if isinstance(visit, Learnt) else None


def name_of(source: JobSource) -> str:
    return str((source.config or {}).get("display_name") or source.name)


def template(address: str, query: Query) -> str:
    """*address*, with the words of *query* that it holds replaced by their names: in the values
    of its query and in the parts of its path, where they stand as whole words."""
    parts = urlsplit(address)
    path = "/".join(
        _named(part, unquote(part), query, _quote_part)
        for part in parts.path.split("/"))
    values: list[str] = []
    for pair in parts.query.split("&") if parts.query else []:
        name, equals, value = pair.partition("=")
        values.append(_plain(name) + equals + _named(value, unquote_plus(value), query, quote_plus))
    return f"{parts.scheme}://{parts.netloc}{path}" + ("?" + "&".join(values) if values else "")


def _quote_part(text: str) -> str:
    return quote(text, safe="")


def _named(raw: str, text: str, query: Query, encode: Callable[[str], str]) -> str:
    for name, word in ((KEYWORD, query.keyword), (PLACE, query.place)):
        found = word and re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE)
        if found:
            return encode(text[:found.start()]) + name + encode(text[found.end():])
    return _plain(raw)


def _plain(raw: str) -> str:
    """Without the signs that mean something in a template."""
    return "".join(quote(sign, safe="") if sign in "{}[]" else sign for sign in raw)
