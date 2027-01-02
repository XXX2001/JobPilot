"""Execute only observed DOM targets through async Playwright.

Adapted from browser-use/jev-ultrafast, jev_ultrafast/browser.py (MIT License).
https://github.com/browser-use/jev-ultrafast
"""

from __future__ import annotations

import asyncio
import weakref
from pathlib import Path

from playwright.async_api import ElementHandle, Frame, Page
from playwright.async_api import Error as PlaywrightError

from . import pace
from .page_types import Action, Control, Scroll, Snapshot, Target, Upload, as_click
from .snapshot import StalePage, fresh

_FOCUSED = """e => e.isConnected && !['password','hidden','file'].includes(e.type) &&
    !e.readOnly && !e.disabled && e.getRootNode().activeElement===e"""


_NUMBER_FOCUSED = """() => {
    let e=document.activeElement;
    while (e?.shadowRoot?.activeElement) e=e.shadowRoot.activeElement;
    return e?.tagName==='INPUT' && e.type==='number';
}"""


class ChoiceRefused(StalePage):
    """A choice was clicked once and did not change in time; it may still change later."""


async def _element(snap: Snapshot, target: Target) -> ElementHandle:
    frame = snap["_frame_refs"][target["frame"]]
    handle = await frame.evaluate_handle(
        "node => window.__jobpilotHarness?.nodes.get(node) || null", target["node"]
    )
    element = handle.as_element()
    if element is None:
        await handle.dispose()
        raise StalePage("Target no longer exists. Observe again.")
    return element


async def _focused(element: ElementHandle):
    """Whether the next key goes to this field, also when it stands in a frame."""
    if not await element.evaluate(_FOCUSED):
        return False
    frame = await element.owner_frame()
    while frame is not None and frame.parent_frame is not None:
        # The frame's own document keeps its active element when the focus leaves the frame.
        host = await frame.frame_element()
        try:
            if not await host.evaluate("e => e.getRootNode().activeElement===e"):
                return False
        finally:
            await host.dispose()
        frame = frame.parent_frame
    return True


# Checks the focus and inserts in one step of the page, so nothing can take the focus between.
# No key is pressed: a button, a box or a list ignores inserted text, and here it cannot even
# reach another field. A page may set its own separators, case and length limit, nothing else.
_INSERT = """async (e, [before, piece, first, national]) => {
    const input = 'value' in e, root = e.getRootNode();
    const plain = s => s.replace(/\\s+/g, ' ').trim();
    const marks = s => s.replace(/[^\\p{L}\\p{N}]/gu, '').toLocaleLowerCase();
    const limit = e.maxLength >= 0 ? e.maxLength : Infinity;
    const holds = text => {
        if (e.type === 'number' && !e.value) return true;  // The browser refuses it: read later.
        const shown = input ? e.value : e.innerText;
        const full = shown.length >= limit;
        if (national && window.__jobpilotHarness.phoneHost(e) && marks(shown) === national)
            return true;  // The caller verifies the component's country and full number too.
        return [plain, marks].some(f => f(shown) === f(text.slice(0, limit)) ||
            full && f(shown) && f(text).startsWith(f(shown)));
    };
    if (!e.isConnected || ['password','hidden','file'].includes(e.type) || e.readOnly ||
        e.matches(':disabled')) return 'gone';
    if (!first && !holds(before)) return 'changed';
    if (!first && input && e.value.length >= limit) return 'full';
    if (first && root.activeElement === e) {
        if (input) e.select(); else getSelection().selectAllChildren(e);
        await new Promise(resolve => setTimeout(resolve));  // Editors read the selection later.
    }
    if (!e.isConnected) return 'gone';
    if (root.activeElement !== e) return 'focus';
    if (!e.ownerDocument.execCommand('insertText', false, piece) &&
        !(input && e.value.length >= limit)) return 'refused';
    await new Promise(resolve => setTimeout(resolve));
    // A page that draws the field again left this one behind: its text is not the page's.
    return e.isConnected && holds(before + piece) ? 'ok' : 'replaced';
}"""


class InputInterrupted(PlaywrightError):
    """The page interfered while a field was filled: it may hold a part of its text."""

    focus_taken = False  # Another control took the focus; it may stand in front of the field.


def _interrupted(label: str, focus_taken: bool):
    interrupted = InputInterrupted(
        f"The page interfered while JobPilot filled the field \"{label}\". "
        "Nothing more was typed: check this field")
    interrupted.focus_taken = focus_taken
    return interrupted


async def enter_text(page: Page, element: ElementHandle, text: str, label: str = "",
                     *, national_digits: str = "") -> bool:
    """Replace the text of the focused field, piece by piece, and stop at the first deviation.

    The last piece is checked like the others, so a text that goes in at once and a text that
    goes in letter by letter are judged alike. What the page does later is for the caller.

    True when the whole text is in and the focus has left the field since: at once, that is
    all that shows of something that took the focus in the middle of the text. A field that
    passes the focus on by itself does the same, so the caller looks what stands in front.
    """
    done = ""
    # A phone widget can consume the dial code before the next character arrives.
    for piece in [text] if national_digits else pace.pieces(page, text):
        state = "focus" if not await _focused(element) else await element.evaluate(
            _INSERT, [done, piece, not done, national_digits])
        if state == "full":
            break  # Nothing is left to enter here; the caller compares what the field holds.
        if state != "ok":
            if not done and state in {"focus", "gone"}:
                raise StalePage("Field changed before typing. Observe again.")
            raise _interrupted(label, state == "focus")
        done += piece
        await pace.between_pieces(page, piece)
    try:
        return bool(done) and not await _focused(element)
    except PlaywrightError:
        return False  # The page went on to another document: there is no field to judge.


async def kept_in_front(snap: Snapshot, action: Control, wait: float = 0.5) -> bool:
    """Whether something covers a field and stays there: then only the owner can go on."""
    for pause in (0, wait):
        await asyncio.sleep(pause)
        try:
            element = await _element(snap, action)
        except StalePage:
            return False  # Another page: there is no field to stand in front of.
        try:
            if not await element.evaluate("""e => {
                if (!e.isConnected || e.matches(':disabled')) return false;
                e.scrollIntoView({block: 'center', behavior: 'instant'});
                return !!window.__jobpilotHarness?.usable(e);
            }"""):
                return False  # The field itself went away.
            await _point(element, "click")
            return False
        except StalePage:
            pass  # Covered now; a notice that goes away by itself is not in front.
        finally:
            await element.dispose()
    return True


async def _reach(page: Page, snap: Snapshot, element: ElementHandle, action: Control):
    """Move the mouse to the target and check again that it is still what was decided."""
    x, y = await _point(element, action["kind"], action["value"])
    if not pace.paced(page):
        return x, y
    await pace.move_mouse(page, x, y)
    # The mouse can open a menu or change the target on its way.
    if not await fresh(page, snap, as_click(action)):
        raise StalePage("Target changed under the mouse. Observe again.")
    return await _point(element, action["kind"], action["value"])


async def press(page: Page, element: ElementHandle, *, prompt_for: ElementHandle | None = None) -> None:
    """One press on an element that code found itself, the way every step presses.

    The element is brought into view at once and pressed where a hit test finds it. Nothing
    here waits for the page to draw a frame: a window that stands behind another one draws
    none, and such a wait never ended on a real form (2026-12-29).
    """
    await element.evaluate(
        "e => e.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'})")
    x, y = await _point(element, "click", prompt_for=prompt_for)
    if pace.paced(page):
        await pace.move_mouse(page, x, y)
        x, y = await _point(element, "click", prompt_for=prompt_for)
    await page.mouse.click(x, y, delay=pace.press_ms(page))


async def _point(element: ElementHandle, kind: str, value: str = "", *,
                 prompt_for: ElementHandle | None = None) -> tuple[float, float]:
    point = await element.evaluate(
        """(e, action) => {
          const c=window.__jobpilotHarness;
          if (!e.isConnected || ['password','hidden','file'].includes(e.type) ||
              e.matches(':disabled') || (action.owner ? c?.promptIcon(action.owner)!==e : !c?.usable(e)) ||
              c.closest(e,'[aria-disabled="true"],[inert]')) return null;
          if (action.kind==='fill' && (e.readOnly || e.getAttribute('aria-readonly')==='true'))
            return null;
          if (action.kind==='select' && (e.tagName!=='SELECT' || ![...e.options].some(o=>
              o.value===action.value && !o.disabled && !o.closest('optgroup[disabled]'))))
            return null;
          const point=c.clickPoint(e), r=c.anchor(e).getBoundingClientRect();
          return point && {...point,cx:r.x+r.width/2,cy:r.y+r.height/2};
        }""",
        {"kind": kind, "value": value, "owner": prompt_for},
    )
    if not point:
        raise StalePage("Target changed or is covered. Observe again.")
    frame = await element.owner_frame()
    if frame is None:
        raise StalePage("Target changed or is covered. Observe again.")
    if frame.parent_frame is None:
        return point["x"], point["y"]
    # Offsets and scale describe a plain frame. A rotated or mirrored one moves points elsewhere:
    # Playwright's own box still gives the true centre, other points cannot be trusted.
    anchor = await element.evaluate_handle("e => window.__jobpilotHarness.anchor(e)")
    try:
        shown = anchor.as_element()
        box = shown and await shown.bounding_box()
    finally:
        await anchor.dispose()
    if not box:
        raise StalePage("Target changed or is covered. Observe again.")
    true_x, true_y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    if abs(point["x"] - point["cx"]) < 1 and abs(point["y"] - point["cy"]) < 1:
        return await _page_point(frame, true_x, true_y)
    x0, y0 = await _to_page(frame, point["cx"], point["cy"])
    if abs(x0 - true_x) > 2 or abs(y0 - true_y) > 2:
        raise StalePage("The frame is transformed. Observe again.")
    return await _page_point(frame, point["x"], point["y"], local=True)


async def _to_page(frame: Frame, x: float, y: float):
    if frame.parent_frame is None:
        return x, y
    host = await frame.frame_element()
    try:
        box = await host.bounding_box()
        metrics = await host.evaluate(
            """e => [e.clientLeft+parseFloat(getComputedStyle(e).paddingLeft),
                e.clientTop+parseFloat(getComputedStyle(e).paddingTop),
                e.offsetWidth,e.offsetHeight]"""
        )
    finally:
        await host.dispose()
    if not box or not metrics[2] or not metrics[3]:
        raise StalePage("Frame no longer exists. Observe again.")
    return (
        box["x"] + (metrics[0] + x) * box["width"] / metrics[2],
        box["y"] + (metrics[1] + y) * box["height"] / metrics[3],
    )


async def _page_point(frame: Frame, x: float, y: float, *, local: bool = False):
    if local:
        x, y = await _to_page(frame, x, y)
    # bounding_box uses main-frame coordinates. Check every enclosing iframe too.
    while frame.parent_frame is not None:
        host = await frame.frame_element()
        try:
            host_box = await host.bounding_box()
            if not host_box or not await host.evaluate(
                """(e, point) => {
                  const r=e.getBoundingClientRect(), c=window.__jobpilotHarness;
                  const x=r.x+(point.x-point.box.x)*r.width/point.box.width;
                  const y=r.y+(point.y-point.box.y)*r.height/point.box.height;
                  const clip=c?.ancestorClip(e);
                  return c?.visible(e) && x>=clip.left && x<clip.right &&
                    y>=clip.top && y<clip.bottom && c.hitTest(e,x,y);
                }""",
                {"x": x, "y": y, "box": host_box},
            ):
                raise StalePage("Frame changed or is covered. Observe again.")
        finally:
            await host.dispose()
        frame = frame.parent_frame
    return x, y


async def _scroll(page: Page, frame: Frame, action: Scroll):
    node = action.get("node")
    state = await frame.evaluate(
        """node => {
          const c=window.__jobpilotHarness;
          const e=node==null ? document.scrollingElement : c?.nodes.get(node);
          if (!e?.isConnected) return null;
          return {top:e.scrollTop,points:c.scrollPoints(node==null ? null : e)};
        }""", node,
    )
    if state is None:
        raise StalePage("Scroll target no longer exists. Observe again.")
    deadline = asyncio.get_running_loop().time() + 1

    async def settled():
        position = await frame.evaluate(
            """({node,top,timeout}) => new Promise(resolve => {
              const e=node==null ? document.scrollingElement :
                window.__jobpilotHarness?.nodes.get(node);
              let last=top, stable=0, moved=false, stopped=false;
              const finish=()=>{
                if (stopped) return;
                stopped=true; clearTimeout(timer);
                resolve(e?.isConnected ? e.scrollTop : null);
              };
              const timer=setTimeout(finish,timeout), start=performance.now();
              const poll=()=>{
                if (stopped) return;
                if (!e?.isConnected) return finish();
                const current=e.scrollTop;
                moved ||= current!==top;
                stable=current===last ? stable+1 : 0;
                last=current;
                if ((moved && stable>=3) || (!moved && performance.now()-start>=500)) finish();
                else requestAnimationFrame(poll);
              };
              requestAnimationFrame(poll);
            })""",
            {"node": node, "top": state["top"],
             "timeout": max(0, (deadline - asyncio.get_running_loop().time()) * 1000)},
        )
        if position is None:
            raise StalePage("Scroll target no longer exists. Observe again.")
        return position != state["top"]

    # Chrome changes a focused number field when the wheel turns over it.
    points = state["points"]
    for candidate in page.frames:
        try:
            if await candidate.evaluate(_NUMBER_FOCUSED):
                points = []
                break
        except PlaywrightError:
            continue  # A frame that is loading holds no answer yet.
    for point in points:
        try:
            x, y = await _page_point(frame, point["x"], point["y"], local=True)
        except StalePage:
            continue
        await pace.move_mouse(page, x, y)
        await page.mouse.move(x, y)
        for number, part in enumerate(pace.scroll_parts(page, action["delta"])):
            if number and point not in await frame.evaluate(
                """node => {
                  const c=window.__jobpilotHarness, e=node==null ? null : c?.nodes.get(node);
                  return c && (node==null || e?.isConnected) ? c.scrollPoints(e) : [];
                }""", node,
            ):
                break  # Another list is under the mouse now.
            await page.mouse.wheel(0, part)
            await pace.pause(page, 0.09)
        deadline = asyncio.get_running_loop().time() + 1
        if await settled():
            return True
        break
    exists = await frame.evaluate(
        """({node,delta}) => {
          const e=node==null ? document.scrollingElement :
            window.__jobpilotHarness?.nodes.get(node);
          if (!e?.isConnected) return false;
          e.scrollBy({top:delta,behavior:'instant'});
          return true;
        }""", {"node": node, "delta": action["delta"]},
    )
    if not exists:
        raise StalePage("Scroll target no longer exists. Observe again.")
    return await settled()


async def _settle(page: Page, frame: Frame, action: Action | Upload, old_url: str, old_frame_url: str):
    try:
        await frame.evaluate(
            """action => new Promise(resolve => {
              const field=window.__jobpilotHarness?.nodes.get(action.node);
              const autocomplete=action.kind==='fill' && field?.getAttribute('role')==='combobox';
              let frames=0, stopped=false;
              const finish=()=>{stopped=true;resolve()};
              setTimeout(finish,autocomplete ? 200 : 50);
              const ready=()=>{
                if (stopped) return;
                const owned=field?.getAttribute('aria-controls')||field?.getAttribute('aria-owns');
                const ids=(owned||'').split(/\\s+/).filter(Boolean);
                const root=field?.getRootNode()||document;
                const roots=ids.length ? ids.map(id=>root.getElementById(id)).filter(Boolean)
                  : [root];
                const options=roots.flatMap(root=>[...root.querySelectorAll('[role="option"]')]);
                if (++frames>=2 && (!autocomplete || options.some(e=>{
                  const r=e.getBoundingClientRect();
                  return r.width && r.height && r.bottom>0 && r.top<innerHeight &&
                    e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
                }))) finish();
                else requestAnimationFrame(ready);
              };
              requestAnimationFrame(ready);
            })""",
            action,
        )
    except PlaywrightError:
        # Navigation may destroy the old execution context after a successful input.
        pass
    if page.url != old_url:
        await page.wait_for_load_state("domcontentloaded")
    elif not frame.is_detached() and frame.url != old_frame_url:
        await frame.wait_for_load_state("domcontentloaded")


# The tabs on which JobPilot filled or chose something that stood in no modal dialog. Such a
# page is the form itself, whatever dialog it opens later: the send check reads all of it, also
# after the page drew its fields again or went on to another document.
_WORKED_OUTSIDE: weakref.WeakSet[Page] = weakref.WeakSet()
_OUTSIDE = """([e, any]) => {
    const field = 'input:not([type=button]):not([type=submit]):not([type=reset])' +
        ':not([type=image]),textarea,select,[contenteditable],[role=checkbox],[role=switch],' +
        '[role=radio],[role=textbox],[role=combobox],[role=listbox],label';
    if (!e.isConnected || !any && !e.closest(field)) return false;
    for (let p = e; p; p = p.parentNode || p.host)
        if (p.nodeType === 1 && p.matches('dialog:modal')) return false;
    return true;
}"""


async def note_work(page: Page, element: ElementHandle, answer: bool = False) -> None:
    """Remember a tab on which a field outside every modal dialog is filled or chosen.

    *answer*: the press of this element answers a question or uploads a file, whatever the
    element is (a button "Yes", a button that opens the file chooser).
    """
    if await element.evaluate("(e, any) => (" + _OUTSIDE + ")([e, any])", answer):
        _WORKED_OUTSIDE.add(page)


def worked_outside(page: Page) -> bool:
    """Whether JobPilot filled or chose something on this tab outside a modal dialog."""
    return page in _WORKED_OUTSIDE


async def act(
    page: Page, snap: Snapshot, action: Action, text: str | None = None, *, answer: bool = False,
    national_digits: str = "",
) -> bool | None:
    if action not in snap["actions"]:
        raise StalePage("Page changed since this decision. Observe again.")
    if action["kind"] != "wait":
        await pace.read(page, snap.get("text", ""))
    if not await fresh(page, snap, action):
        raise StalePage("Page changed since this decision. Observe again.")
    if action["kind"] == "fill" and text is None:
        raise ValueError("Fill requires text")
    frame = snap["_frame_refs"][action["frame"]]
    old_url, old_frame_url = page.url, frame.url
    if action["kind"] == "wait":
        await asyncio.sleep(0.1)
    elif action["kind"] == "scroll":
        return await _scroll(page, frame, action)
    else:
        element = await _element(snap, action)
        try:
            x, y = await _reach(page, snap, element, action)
            await note_work(page, element, answer)
            before = await element.evaluate("""e => {
                window.__jobpilotHarness.touched.add(e);
                return {type:e.tagName==='INPUT' ? e.type : '',checked:e.checked};
            }""")
            if action["kind"] == "select":
                await element.select_option(value=action["value"], timeout=1000)
            else:
                await page.mouse.click(x, y, delay=pace.press_ms(page))
                if action["kind"] == "fill" and text is not None and await enter_text(
                        page, element, text, action.get("label", ""), national_digits=national_digits
                ) and await kept_in_front(
                        snap, action):
                    # Something took the focus and stands over the field: the owner's turn,
                    # as when it comes in the middle of a text that goes in letter by letter.
                    raise _interrupted(action.get("label", ""), True)
            await _settle(page, frame, action, old_url, old_frame_url)
            if action["kind"] == "click" and before["type"] in {"radio", "checkbox"}:
                try:
                    # A page script may set the state a little later than the click.
                    unchanged = await element.evaluate(
                        """async (e, before) => {
                            const same=()=>e.isConnected && e.ownerDocument===document &&
                              (before.type==='radio' ? !e.checked : e.checked===before.checked);
                            for (const end=performance.now()+500; same() && performance.now()<end;)
                              await new Promise(resolve=>setTimeout(resolve,20));
                            return same();
                        }""",
                        before,
                    )
                except PlaywrightError:
                    unchanged = False  # The click navigated: the old document is gone.
                if unchanged:
                    # One click only: the next observation leaves this choice to the owner.
                    await element.evaluate("e => window.__jobpilotHarness.refused.add(e)")
                    raise ChoiceRefused("The choice did not change. Observe again.")
        finally:
            await element.dispose()
        return None
    await _settle(page, frame, action, old_url, old_frame_url)


async def attach(page: Page, snap: Snapshot, upload: Upload, path: Path) -> None:
    if upload not in snap["uploads"] or not await fresh(page, snap, upload):
        raise StalePage("Upload changed since observation. Observe again.")
    element = await _element(snap, upload)
    frame = snap["_frame_refs"][upload["frame"]]
    old_url, old_frame_url = page.url, frame.url
    try:
        valid = await element.evaluate("e => e.isConnected && e.type==='file' && !e.disabled")
        if not valid:
            raise StalePage("Upload is no longer available. Observe again.")
        await note_work(page, element)
        await element.set_input_files(path, timeout=1000)
    finally:
        await element.dispose()
    await _settle(page, frame, upload, old_url, old_frame_url)
