# pyright: basic
"""The types of a site map: what fixed code follows to read a page of one site.

A model writes most maps, and both its answer and the page are written by others: a map that
could make the code read for long, or open another address, does not validate.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] - lxml has no stubs
from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _xpath(value: str) -> str:
    if len(value) > 300:
        raise ValueError("XPath is longer than 300 characters")
    lowered = value.lower()
    if "document(" in lowered or "ancestor::*/" in lowered or "id(" in lowered:
        raise ValueError("XPath uses a forbidden construct")
    try:
        etree.XPath(value)
    except (etree.XPathError, ValueError) as exc:
        raise ValueError(f"XPath does not compile: {value!r}") from exc
    return value


def _inside(value: str) -> str:
    if not value.startswith("."):
        raise ValueError("XPath must start with '.'")
    return _xpath(value)


#: The only form of an id pattern: fixed text, one group of one kind of character, fixed text.
#: It cannot backtrack for long, whatever a model writes.
_FIXED = r"(?:[A-Za-z0-9_:/=&;%,\- ]|\\[.\-/?+_:=&])*"
_ID_FORM = re.compile(
    r"\^?" + _FIXED + r"\((?:\\[dw]|\[(?:[A-Za-z0-9_\-]|\\[dw\-])+\])(?:\+|\{\d+(?:,\d*)?\})\)"
    + _FIXED + r"\$?"
)


def _id_pattern(value: str) -> str:
    if len(value) > 120:
        raise ValueError("id pattern is longer than 120 characters")
    try:
        compiled = re.compile(value)
    except re.error as exc:
        raise ValueError(f"id pattern does not compile: {value!r}") from exc
    if compiled.groups != 1 or not _ID_FORM.fullmatch(value):
        raise ValueError("id pattern is not fixed text around one simple group")
    return value


def _address(value: str) -> str:
    if not value.startswith("https://"):
        raise ValueError("address must start with 'https://'")
    if value.count("{}") != 1:
        raise ValueError("address must contain '{}' exactly once")
    host = re.split("[/?#]", value.removeprefix("https://"))[0]
    if not host or "{}" in host:
        raise ValueError("address must not put '{}' in the host")
    return value


XPath = Annotated[str, AfterValidator(_xpath)]
Inside = Annotated[str, AfterValidator(_inside)]  # relative to the card
Shown = Annotated[str, AfterValidator(lambda value: _inside(value) if value else value)]


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Linked(Frozen):
    """The card's own link opens the job, and its path tells the jobs apart."""

    kind: Literal["link"] = "link"
    link: Inside  # the href


class Numbered(Frozen):
    """The card carries the number of the job, and every job opens at the same address."""

    kind: Literal["number"] = "number"
    id: Annotated[str, AfterValidator(_id_pattern)]  # searched in the attributes of the card
    address: Annotated[str, AfterValidator(_address)]  # with {} for the number


class CardMap(Frozen):
    """How to read every job card of a results page. Empty: the cards do not show it."""

    card: XPath
    title: Inside
    company: Shown = ""
    place: Shown = ""
    posted: Shown = ""
    job: Annotated[Linked | Numbered, Field(discriminator="kind")]


class PostingMap(Frozen):
    """Where the description stands on the page of one job: all that it selects, in order."""

    text: XPath
