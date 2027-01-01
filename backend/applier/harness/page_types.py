# pyright: strict
"""What the page reader (`snapshot.js`) says of a page.

What can be done on it is one union, told apart by ``kind``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal, NamedTuple, NotRequired, TypedDict, cast

from playwright.async_api import Frame

type Box = list[float]  # left, top, width and height, in pixels of a screenshot


# An element in one document: a number is given out again after a navigation.
type Identity = tuple[Frame, object, int]


class Point(TypedDict):
    x: float
    y: float


class Rect(Point):
    w: float
    h: float


class Clip(TypedDict):
    left: float
    top: float
    right: float
    bottom: float


class Viewport(Point):
    """Where a frame stands in the top page."""

    sx: float
    sy: float
    clip: tuple[float, float, float, float]


class Link(TypedDict):
    text: str
    href: str
    said: list[str]  # its other names and descriptions


class Target(TypedDict):
    """One element, named by its frame and its number there."""

    node: int
    frame: int


class Field(Target):
    """A field that is named and not offered: covered, left out, or beyond the visible part."""

    label: str
    required: NotRequired[bool]
    role: NotRequired[str]
    kind: NotRequired[str]
    full_label: NotRequired[str]
    question: NotRequired[str]
    full_question: NotRequired[str]
    nearby: NotRequired[str]
    value: NotRequired[str]
    invalid: NotRequired[bool]


class Layer(TypedDict):
    """A box over the page in which nothing can be typed."""

    text: str
    names: list[str]  # of its buttons and links


class _Element(Target):
    """What every control says. The keys that only some have depend on its role."""

    id: str
    role: str
    label: str
    full_label: str
    submits: bool
    submit_type: bool
    required: bool
    invalid: bool
    prefilled: bool
    value: str
    rect: Rect
    point: NotRequired[Point]
    clip: NotRequired[Clip]
    box: NotRequired[Box | None]
    form_box: NotRequired[bool]
    around: NotRequired[bool]  # of the site: its header, sign-in box, job search or footer
    layer: NotRequired[Layer]
    picker: NotRequired[bool]  # a search box of a list
    typed: NotRequired[str]
    owner: NotRequired[int]
    question: NotRequired[str]
    full_question: NotRequired[str]
    multiline: NotRequired[bool]
    surround: NotRequired[str]
    surround_fields: NotRequired[bool]
    surround_links: NotRequired[str]
    opens_page: NotRequired[bool]
    link_to: NotRequired[str]
    group: NotRequired[int]
    group_size: NotRequired[int]
    links: NotRequired[list[Link]]
    nearby: NotRequired[str]
    full_nearby: NotRequired[str]
    checked: NotRequired[str]
    selected: NotRequired[str]
    expanded: NotRequired[str]
    full_text: NotRequired[str]


class Fill(_Element):
    kind: Literal["fill"]


class Click(_Element):
    kind: Literal["click"]


class Select(_Element):
    """One option of a native list."""

    kind: Literal["select"]
    option_label: str
    current_value: str
    options_total: int


class Scroll(TypedDict):
    kind: Literal["scroll"]
    id: str
    label: str
    frame: int
    delta: int
    rank: int
    node: NotRequired[int]
    points: NotRequired[list[Point]]


class Wait(TypedDict):
    kind: Literal["wait"]
    id: str
    label: str
    frame: int


type Control = Fill | Click | Select
type Action = Control | Scroll | Wait


class Upload(Target):
    """A file input. Most are hidden behind a button."""

    kind: Literal["upload"]
    id: str
    label: str
    own: str  # its own accessible name, without the words of the box around it
    name: str
    input_id: str
    accept: str
    filled: bool
    submits: bool


class UploadTarget(TypedDict, total=False):
    """What stands around a file input: see `UPLOAD_TARGET`."""

    label: str
    full_label: str
    name: str
    input_id: str
    accept: str
    submits: bool
    required: bool
    nearby_text: str
    around: list[str]


class PageButton(TypedDict):
    """A button as the ready check reads it, also out of view."""

    node: int
    label: str
    text: str
    link: bool
    sends: bool
    below: bool  # under the last field
    disabled: bool
    expands: bool
    aside: bool


class PageState(TypedDict):
    """What the ready check reads of a whole frame besides its fields."""

    buttons: list[PageButton]
    unlisted: list[str]
    unopened: list[str]
    signatures: list[str]
    loading: bool
    alerts: list[str]
    files: list[str]


class Refused(TypedDict):
    """A field that the page marks as wrong."""

    node: int
    name: str
    error: str


class MoreOptions(TypedDict):
    offered: list[Select]
    others: list[str]


class FrameState(TypedDict):
    """One frame, as its own script reads it. ``frame`` is filled in when frames are merged."""

    url: str
    title: str
    w: float
    h: float
    text: str
    text_cut: bool
    actions: list[Action]
    uploads: list[Upload]
    covered: list[Field]
    omitted: list[Field]
    beyond: list[Field]
    private: list[Rect]
    more_options: dict[str, MoreOptions]
    narrowed: bool
    page_key: list[object]
    guards: dict[str, object]
    marker: list[object]
    scroll: dict[str, object]
    submitted: bool
    presses: int


class Snapshot(TypedDict):
    """A page with its frames, in the order of ``page.frames``; None is an unreadable frame."""

    url: str
    title: str
    text: str
    text_cut: bool
    actions: list[Action]
    uploads: list[Upload]
    covered: list[Field]
    omitted: list[Field]
    beyond: list[Field]
    private_boxes: list[Box]
    fingerprint: str
    frames: list[FrameState | None]
    _frame_refs: list[Frame]


class PastStep(TypedDict):
    """A step of this run, as the next question to the model tells it."""

    action: str
    kind: str
    text: str | None
    page_changed: bool | None  # None until the next look measures it
    skipped: bool
    click_id: Identity | None  # a press on an "Open <field>" control


#: What the ready check reads: whatever asks for a value or a file.
type Reading = Control | Field | Upload
#: The question that a control belongs to: a frame, its document, and a control or a group there.
type Key = tuple[Frame, object, object]


def identity_of(snap: Snapshot, target: Target) -> Identity:
    """The same element at a later look, and never another one after a navigation."""
    return (snap["_frame_refs"][target["frame"]],
            frame_state(snap, target["frame"])["page_key"][0], target["node"])


class UploadSlot(NamedTuple):
    """What a file input is for. A page that redraws the input keeps the slot."""

    frame: Frame
    document: object
    name: str
    own: str
    accept: str
    place: int  # among inputs that are equal in all of this


def slot_of(snap: Snapshot, upload: Upload) -> UploadSlot:
    def key(other: Upload):
        return other["frame"], other["name"], other["own"], other["accept"]

    frame, document, _ = identity_of(snap, upload)
    equals = [other["node"] for other in snap["uploads"] if key(other) == key(upload)]
    return UploadSlot(frame, document, *key(upload)[1:], equals.index(upload["node"]))


def frame_state(snap: Snapshot, index: int) -> FrameState:
    """The frame of something that was read there, so that it was readable."""
    state = snap["frames"][index]
    assert state is not None
    return state


def as_click(action: Control) -> Click:
    """The same control, to be pressed."""
    return cast(Click, {**action, "kind": "click"})


def with_actions(snap: Snapshot, actions: Iterable[Action]) -> Snapshot:
    return cast(Snapshot, {**snap, "actions": list(actions)})


def controls(snap: Snapshot) -> list[Control]:
    """What can be pressed, filled in or chosen: everything but scrolling and waiting."""
    return [a for a in snap["actions"] if a["kind"] != "scroll" and a["kind"] != "wait"]
