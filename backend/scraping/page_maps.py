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

_TOKEN = re.compile(
    r"\s*(?:(?P<text>'[^']*'|\"[^\"]*\"|\d+(?:\.\d+)?)|(?P<call>[a-z-]+)\s*\((?!\s*::)"
    r"|(?P<axis>[a-z-]+)\s*::|(?P<name>[A-Za-z_][\w.-]*)|(?P<sign>//|/|\.\.|!=|<=|>=|[][()@.,|*=<>+-]))")
_CALLS = frozenset({
    "concat", "contains", "count", "last", "node", "normalize-space", "not", "position",
    "starts-with", "string", "string-length", "substring-after", "substring-before", "text",
    "translate"})
_AXES = frozenset({
    "ancestor", "ancestor-or-self", "child", "following-sibling", "parent", "preceding-sibling",
    "self"})
MAX_LOOKS = 5  # searches of a whole subtree ("//") or along the siblings, outside the conditions


def _check_steps(value: str, *, inside: bool) -> None:
    """Refuse an XPath that can take long. What is in square brackets is tried for every element:
    there, one look into the element itself, and in brackets inside brackets, no look at all.
    *inside*: no path from the root of the page either, because it runs for every card."""
    looks = [0]  # by depth of the brackets
    at, operand = 0, False  # operand: a value or a step ended just before
    while at < len(value.rstrip()):
        token = _TOKEN.match(value, at)
        if token is None:
            raise ValueError("XPath uses a sign that is not allowed")
        at, kind, text = token.end(), token.lastgroup, (token[token.lastgroup or 0] or "").strip()
        depth = len(looks) - 1
        if kind == "call" and text not in _CALLS or kind == "axis" and text not in _AXES:
            raise ValueError(f"XPath uses {text!r}, which is not allowed")
        if text in ("/", "//") and kind == "sign" and not operand and (depth or inside):
            raise ValueError("XPath starts again at the root of the page")
        if kind == "sign" and text == "//" or kind == "axis" and text not in ("child", "self"):
            looks[-1] += 1
            if looks[-1] > (MAX_LOOKS, 1, 0)[min(depth, 2)]:
                raise ValueError("XPath looks through the page too often")
        if text == "[" and kind == "sign":
            looks.append(0)
        elif text == "]" and kind == "sign" and depth:
            looks.pop()
        # After a value or a step, a name or "*" is an operator: "and", "div".
        operand = (not operand if kind == "name" or text == "*" else
                   kind == "text" or text in ("]", ")", ".", ".."))


def _xpath(value: str, *, inside: bool = False) -> str:
    if len(value) > 300:
        raise ValueError("XPath is longer than 300 characters")
    _check_steps(value, inside=inside)
    try:
        etree.XPath(value)
    except (etree.XPathError, ValueError) as exc:
        raise ValueError(f"XPath does not compile: {value!r}") from exc
    return value


def _inside(value: str) -> str:
    if not value.startswith("."):
        raise ValueError("XPath must start with '.'")
    return _xpath(value, inside=True)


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
