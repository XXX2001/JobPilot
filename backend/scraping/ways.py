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

from backend.matching.scorer import job_countries
from backend.models.job import JobSource
from backend.scraping import known_sites
from backend.scraping.known_sites import Query
from backend.scraping.page_maps import Frozen

KEYWORD, PLACE = "{keyword}", "{place}"


class _Way(Frozen):
    address: str  # of one search, as a template of ``known_sites.Search``
    only: str = ""  # the place that the address holds for good: no other place is searched

    def at(self, query: Query) -> str:
        """The address of this search; without a place, that of a search everywhere."""
        address = self.address if query.place else self.address.replace(PLACE, "")
        return known_sites.Search(address).address(query)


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


# Of one visit, or of one page of the results: a later search must not repeat them.
_OF_ONE_VISIT = re.compile(
    r"(php|j|asp)?_?sess(ion)?_?id|sid|cid|\w*(csrf|xsrf|token|nonce)\w*|utm_\w+|gclid|fbclid"
    r"|msclkid|mc_[ce]id|_gl|_ga|page|page_?(no|num|number)|pg|offset|start_?row|timestamp|_",
    re.IGNORECASE)
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
_OF_A_PLACE = frozenset({
    "address", "city", "commune", "country", "departement", "department", "geo", "geolocation",
    "lat", "latitude", "lieu", "lng", "loc", "location", "locations", "lon", "long", "longitude",
    "ort", "pays", "place", "places", "region", "standort", "ville", "zip", "zipcode"})
_SESSION_IN_PATH = re.compile(r";jsessionid=[^/?#]*", re.IGNORECASE)


def template(address: str, query: Query, typed_at: str | None = None) -> str:
    """*address*, with the words of *query* that it holds replaced by their names, where they
    stand as whole words: in the values of its query and, after a search that was typed on the
    page *typed_at*, in the parts of its path that this page did not have. ``/robotics/careers``
    is no search for robotics."""
    parts = urlsplit(address)
    own = set(urlsplit(typed_at).path.split("/")) if typed_at is not None else None
    route, mark, values = parts.fragment.partition("?")
    if not route.startswith(("/", "!/")):  # only a place on the page
        route = mark = values = ""
    elif typed_at is not None:
        own = (own or set()) | set(urlsplit(typed_at).fragment.partition("?")[0].split("/"))
    path = _path(_SESSION_IN_PATH.sub("", parts.path), query, own)
    return (
        f"{parts.scheme}://{parts.netloc}{path}" + _values("?", parts.query, query)
        + ("#" + _path(route, query, own) + _values(mark, values, query) if route else ""))


def _place_in(address: str) -> list[str]:
    """What is left in the template of an address and belongs to one place: by the name of the
    value ("countryCode=FR", "lat=48.8"), or because it names a country or a large city."""
    parts = urlsplit(address)
    found: list[str] = []
    for text in (parts.query, parts.fragment.partition("?")[2]):
        for pair in text.split("&"):
            name, _, value = pair.partition("=")
            name, value = unquote_plus(name), unquote_plus(value)
            words = {word.lower() for word in _WORD.findall(name)}
            named = words & _OF_A_PLACE or "country" in name.lower() or name.lower().startswith(
                ("location", "place"))
            left = value.replace(KEYWORD, " ").replace(PLACE, " ")
            if value and (named and left == value or _names_place(left)):
                found.append(f"{name}={value}")
    for path in (parts.path, parts.fragment.partition("?")[0]):
        found += [name for part in path.split("/")
                  if KEYWORD not in part and _names_place(name := unquote(part))]
    return found


def _names_place(text: str) -> bool:
    # Short words are left out: "fr" in a path is a language, "at:" in a search is no country.
    words = re.findall(r"[^\W\d_]{4,}", text)
    return bool(words) and bool(job_countries(" ".join(words).lower(), ""))


def learn(address: str, query: Query, typed_at: str | None = None) -> tuple[str, str]:
    """The template of the address of a search, and the place that it is limited to, or "". When
    something of one place stays in it, the template would be wrong for every other place: then
    the place of the search stays in it too."""
    found = template(address, query, typed_at)
    if PLACE in found and _place_in(found):
        found = template(address, Query(query.keyword), typed_at)
    return found, ", ".join(_place_in(found))


def _path(path: str, query: Query, own: set[str] | None) -> str:
    return "/".join(
        _plain(part) if own is None or part in own
        else _named(part, unquote(part), query, _quote_part)
        for part in path.split("/"))


def _values(mark: str, text: str, query: Query) -> str:
    values: list[str] = []
    for pair in text.split("&") if text else []:
        name, equals, value = pair.partition("=")
        if not _OF_ONE_VISIT.fullmatch(unquote_plus(name)):
            values.append(
                _plain(name) + equals + _named(value, unquote_plus(value), query, quote_plus))
    return mark + "&".join(values) if values else ""


def _quote_part(text: str) -> str:
    return quote(text, safe="")


def _named(raw: str, text: str, query: Query, encode: Callable[[str], str]) -> str:
    """One value can hold both words: ``(welder) AND place:(France)``."""
    names = {word.casefold(): name for name, word in (
        (PLACE, query.place.strip()), (KEYWORD, query.keyword.strip())) if word}
    longest_first = sorted(names, key=len, reverse=True)
    pattern = rf"(?<!\w)({'|'.join(map(re.escape, longest_first))})(?!\w)"
    parts = re.split(pattern, text, flags=re.IGNORECASE) if names else [text]
    if len(parts) == 1:
        return _plain(raw)
    return "".join(
        names[part.casefold()] if index % 2 else encode(part) for index, part in enumerate(parts))


def _plain(raw: str) -> str:
    """Without the signs that mean something in a template."""
    return "".join(quote(sign, safe="") if sign in "{}[]" else sign for sign in raw)
