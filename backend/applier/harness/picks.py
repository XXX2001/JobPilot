# pyright: strict, reportPrivateUsage=false
"""Choose an entry in a list opened by a search box or button.

Some systems draw a question as a text field that searches a list: the list opens elsewhere in
the page, holds a part of its entries at a time, and what is typed is no answer. The page reader
tells such a box and what it shows as chosen (`cache.picker` in ``snapshot.js``). An answer counts
only when the box shows exactly that entry.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

import phonenumbers
from phonenumbers import geocoder
from playwright.async_api import ElementHandle, Frame, Page
from playwright.async_api import Error as PlaywrightError

from . import pace
from .execute import StalePage, enter_text, note_work, press
from .snapshot import match_option

_LIST_WAIT_S = 1.5  # for the list to open, and for the box to show what was chosen
_SERVER_WAIT_S = 6  # after a press, for entries that come from the server (live 2027-01-02)
_LOOK_S = 0.1
_FILTER_WAIT_S = 0.6  # for a list to react to typed text
_MOST_LOOKS = 150  # parts of a long list

_OPEN = "e => window.__jobpilotHarness?.openList?.(e) || null"
_SCROLLER = r"""list => { const moves = e => e.scrollHeight > e.clientHeight + 2 &&
    /auto|scroll/.test(getComputedStyle(e).overflowY);
    for (const e of [list, ...list.querySelectorAll('*')]) if (moves(e)) return e;
    for (let e = list.parentElement; e && !e.matches('body,html,form,dialog'); e = e.parentElement)
        if (moves(e)) return e;
    return null; }"""
# Each entry with its place in the whole list, so that the same entry is counted once while
# the list draws other parts.
_ROWS = r"""([list, box]) => { const clean = s => (s || '').replace(/\s+/g, ' ').trim();
    const top = box ? box.getBoundingClientRect().top - box.scrollTop : list.getBoundingClientRect().top;
    return {end: !box || box.scrollTop + box.clientHeight >= box.scrollHeight - 2,
        rows: window.__jobpilotHarness.rows(list).map(r => [clean(r.innerText),
            Math.round(r.getBoundingClientRect().top - top)])}; }"""
_ROW = r"""([list, box, text, at]) => { const clean = s => (s || '').replace(/\s+/g, ' ').trim();
    const top = box ? box.getBoundingClientRect().top - box.scrollTop : list.getBoundingClientRect().top;
    const same = window.__jobpilotHarness.rows(list).filter(r => clean(r.innerText) === text &&
        Math.abs(r.getBoundingClientRect().top - top - at) <= 4);
    return same.length === 1 ? same[0] : null; }"""


@dataclass
class Pick:
    """What came of it: the entry that the box shows as chosen, or a list that stays open."""

    chosen: str = ""
    opened: bool = False
#: Gets the texts of all entries and returns the place of one, or None.
type Choose = Callable[[Sequence[str]], int | None]


async def node_handle(frame: Frame, node: int) -> ElementHandle | None:
    return (await frame.evaluate_handle(
        "node => window.__jobpilotHarness?.nodes.get(node) || null", node)).as_element()


async def chosen(control: ElementHandle) -> list[str]:
    """The entries that the box shows as chosen."""
    return await control.evaluate(
        """e => !e.isConnected ? [] : e.matches('button[aria-haspopup=listbox]') ?
            [e.innerText.trim()] : window.__jobpilotHarness?.picker?.(e)?.chosen || []""")


async def _opened(control: ElementHandle, wait: float = _LIST_WAIT_S) -> ElementHandle | None:
    """The open list of the box once it holds entries that stand still, else None."""
    last = None
    for _ in range(max(1, round(wait / _LOOK_S))):
        found = (await control.evaluate_handle(_OPEN)).as_element()
        rows = (await found.evaluate("l => window.__jobpilotHarness.rows(l).map(r=>r.innerText)")
                if found else None)
        if rows and rows == last:
            return found
        last = rows
        await asyncio.sleep(_LOOK_S)
    return None


async def _entries(
    page: Page, frame: Frame, found: ElementHandle,
) -> tuple[list[tuple[str, int]], ElementHandle | None] | None:
    """Every entry of the list, a part at a time; None when its end was not reached."""
    box = (await found.evaluate_handle(_SCROLLER)).as_element()
    if box:
        await box.evaluate("e => e.scrollTo({top: 0, behavior: 'instant'})")
        await asyncio.sleep(_LOOK_S)
    entries: list[tuple[str, int]] = []
    ended = False
    for _ in range(_MOST_LOOKS):
        read = await frame.evaluate(_ROWS, [found, box])
        entries += [
            (text, at) for text, at in read["rows"]
            if text and not any(text == t and abs(at - a) <= 4 for t, a in entries)]
        if read["end"]:
            if ended or box is None:
                return entries, box
            # A list can fetch more when its end comes into view.
            ended = True
            await asyncio.sleep(3 * _LOOK_S)
            continue
        ended = False
        assert box is not None  # without one the list has no further part
        await box.evaluate(
            "e => e.scrollBy({top: Math.max(20, 0.8 * e.clientHeight), behavior: 'instant'})")
        await pace.pause(page, 0.09)
        await asyncio.sleep(_LOOK_S / 2)
    return None


@dataclass
class ButtonList:
    """One level of an open list, including entries outside the viewport."""

    owner: ElementHandle
    popup: ElementHandle
    entries: list[tuple[str, int]]
    box: ElementHandle | None

    async def choose(self, page: Page, frame: Frame, value: str) -> bool:
        place = match_option([text for text, _ in self.entries], value)
        if place is None:
            return False
        entry = self.entries[place]
        if self.box:
            await self.box.evaluate(
                "(e, at) => e.scrollTo({top: at - e.clientHeight / 2, behavior: 'instant'})",
                entry[1])
            await asyncio.sleep(_LOOK_S)
        if not await self.owner.evaluate(
                "(e,l) => window.__jobpilotHarness.openList(e)===l", self.popup):
            raise StalePage("The list changed before the choice")
        return await _press_entry(page, frame, self.popup, self.box, entry)


async def button_list(page: Page, frame: Frame, owner: ElementHandle) -> ButtonList | None:
    is_button = await owner.evaluate("e => e.matches('button')")
    found = await _opened(owner, _SERVER_WAIT_S if is_button else _LIST_WAIT_S)
    if found is None or await found.evaluate("l => l.getAttribute('aria-multiselectable')==='true'"):
        return None
    read = await _entries(page, frame, found)
    return ButtonList(owner, found, *read) if read else None


async def _toggle(page: Page, control: ElementHandle) -> None:
    icon = (await control.evaluate_handle("e => window.__jobpilotHarness.promptIcon(e)")).as_element()
    if icon:
        await press(page, icon, prompt_for=control)
    else:
        await press(page, control)


async def pick(page: Page, frame: Frame, control: ElementHandle, select: Choose, *, text: str | None = None) -> Pick:
    """Open the list of the search box *control* and choose the one entry that *select* names.

    *select* gets the texts of all entries and returns the place of one, or None. *text* is
    typed when a press on the box alone opens no list; no key is pressed. The answer counts
    only when the box then shows this entry and no other as chosen.
    """
    await control.evaluate("e => window.__jobpilotHarness.touched.add(e)")
    await note_work(page, control)
    found = await _opened(control, _LOOK_S * 2)
    if found is None:
        try:
            await _toggle(page, control)
        except StalePage:
            # Only the input obscured by its own selection. Focus can open the
            # list by itself, otherwise send the click to that input alone.
            if frame.parent_frame or not await control.evaluate("""e => {
                const c=window.__jobpilotHarness;
                if (!e.isConnected || !c?.underSelection(e)) return false;
                e.focus();
                if (e.matches(':focus') && !c.openList(e) && c.underSelection(e)) e.click();
                return true;
            }"""):
                raise
        found = await _opened(control, _SERVER_WAIT_S)
    if found is None and text:
        await enter_text(page, control, text)
        found = await _opened(control)
    if found is None:
        if text:
            await _clear(control)
        return Pick()
    read = await _entries(page, frame, found)
    if read is None:
        return Pick(opened=True)
    entries, box = read
    place = select([entry for entry, _ in entries])
    if place is None and text:
        # Many lists show a few entries at first and find the others by what is typed.
        shown = [entry for entry, _ in entries]
        await enter_text(page, control, text)
        await asyncio.sleep(_FILTER_WAIT_S)
        again = await _opened(control)
        read = await _entries(page, frame, again) if again else None
        if read and [entry for entry, _ in read[0]] != shown and (
                select([entry for entry, _ in read[0]]) is not None
                or any(text.casefold() in entry.casefold() for entry, _ in read[0])):
            found, (entries, box) = again, read
            place = select([entry for entry, _ in entries])
        else:
            await _clear(control)
            return Pick(opened=await _opened(control) is not None)
    if box:
        # Back to the entry, or to the start for whoever chooses next.
        await box.evaluate(
            "(e, at) => e.scrollTo({top: at - e.clientHeight / 2, behavior: 'instant'})",
            entries[place][1] if place is not None else 0)
        await asyncio.sleep(_LOOK_S)
    if place is None or found is None:
        return Pick(opened=True)
    if not await control.evaluate("(e,l) => window.__jobpilotHarness.openList(e)===l", found):
        raise StalePage("The list changed before the choice")
    if not await _press_entry(page, frame, found, box, entries[place]):
        return Pick(opened=True)
    return Pick(await taken(control, [entries[place][0]]))


async def _clear(control: ElementHandle) -> None:
    """Take typed text out again: it is no answer."""
    try:
        await control.fill("", timeout=1000)
    except PlaywrightError:
        pass  # It stays: the ready check does not take it for an answer.


async def _press_entry(page: Page, frame: Frame, found: ElementHandle, box: ElementHandle | None,
                       wanted: tuple[str, int]) -> bool:
    """Press one entry. A scroll makes a long list draw its entries anew: look for it again.

    An entry that is a button which sends the form is not pressed: the click guard judges it.
    """
    entry: ElementHandle | None = None
    for last in (False, True):
        for settled in (False, True):
            entry = (await frame.evaluate_handle(_ROW, [found, box, *wanted])).as_element()
            if entry is None or await entry.evaluate(
                    """e => !e.isConnected || window.__jobpilotHarness.entrySubmits(e) ||
                        !!e.closest('a[href],:disabled,[aria-disabled=true]') ||
                        !!e.querySelector('a[href],button,textarea,select,label,[role=button],[role=link]') ||
                        (e.querySelector('input') && !(e.matches('[role=option]') &&
                            e.querySelectorAll('input').length===1 &&
                            e.querySelector('input:is([type=radio],[type=checkbox]):not(:disabled,[aria-disabled=true],'
                                + '[name],[form],[onclick],[onchange],[oninput])')))"""):
                return False
            if not settled:
                await entry.evaluate(
                    "e => e.scrollIntoView({block: 'center', behavior: 'instant'})")
                await asyncio.sleep(_LOOK_S)
        assert entry is not None
        try:
            await press(page, entry)
            return True
        except StalePage:  # Raised before the click: nothing was pressed.
            if last:
                raise
    return False


async def taken(control: ElementHandle, names: Collection[str],
                wait: float = _LIST_WAIT_S) -> str:
    """The one entry that the box shows as chosen, when it is one of *names*; else ""."""
    for _ in range(round(wait / _LOOK_S)):
        shown = await chosen(control)
        if len(shown) == 1 and any(same(shown[0], name) for name in names if name):
            return shown[0]
        await asyncio.sleep(_LOOK_S)
    return ""


async def is_open(control: ElementHandle) -> bool:
    return await _opened(control, 3 * _LOOK_S) is not None


async def close(page: Page, control: ElementHandle) -> None:
    """Close a list that stays open. Never by a key inside a dialog: it would close the form."""
    try:
        # Toggle only the same open, non-submitting button. The popup may
        # cover it, in which case Escape is still available outside dialogs.
        if await control.evaluate("""e => (e.matches('button[type=button][aria-expanded=true]') ||
                window.__jobpilotHarness?.promptIcon(e)) &&
                window.__jobpilotHarness?.openList?.(e) && !window.__jobpilotHarness.entrySubmits(e)"""):
            try:
                await _toggle(page, control)
                await asyncio.sleep(_LOOK_S)
            except StalePage:
                pass
        if await control.evaluate(
                "e => !!window.__jobpilotHarness?.openList?.(e) && "
                "!e.closest('dialog,[role=dialog],[role=alertdialog],[aria-modal=true]')"):
            await page.keyboard.press("Escape")
    except (PlaywrightError, StalePage):
        pass


def same(one: str, other: str) -> bool:
    return match_option([one], other) == 0


def none_of_them(entries: Sequence[str]) -> None:
    """Chooses nothing: what the list offers is only read."""


def entry_of(value: str) -> Choose:
    """Chooses the one entry that equals a stored value."""
    return lambda entries: match_option(list(entries), value)


# How lists write a country, where it is not the name that the phone library gives.
_ALSO = {
    "US": ("United States of America", "USA"), "GB": ("Great Britain", "UK"),
    "RU": ("Russian Federation",), "NO": ("Norge",), "FI": ("Suomi",),
}
_CODE = re.compile(r"(?<![\w+])\+ ?(\d{1,3})(?![\s-]?\d)")


def country_of(number: phonenumbers.PhoneNumber) -> Choose:
    """Chooses the one entry that shows the dialling code and the country of *number*."""
    region = phonenumbers.region_code_for_number(number) or ""
    names = [region, *_ALSO.get(region, ()), *filter(None, (
        geocoder.country_name_for_number(number, language)
        for language in ("en", "fr", "de", "es", "it", "pt", "nl", "el")))]
    alone = len(phonenumbers.COUNTRY_CODE_TO_REGION_CODE.get(number.country_code or 0, ())) == 1

    def select(entries: Sequence[str]) -> int | None:
        coded = [i for i, entry in enumerate(entries)
                 if _CODE.findall(entry) == [str(number.country_code)]]
        named = [i for i in coded if any(
            same(re.sub(r"[()\[\]]", " ", _CODE.sub(" ", entries[i])).strip(" :-–,"), name)
            for name in names)]
        # Countries can share a code: then only the name tells which one it is.
        bare = [i for i in coded if not re.search(r"\w", _CODE.sub("", entries[i]))]
        found = named or (bare if alone else [])
        return found[0] if region and len(found) == 1 else None

    return select


__all__ = ["ButtonList", "button_list", "Pick", "chosen", "close", "country_of", "entry_of", "is_open", "node_handle", "pick",
           "same", "taken"]
