"""Input at a person's pace: what is typed, where it goes, and how long it may take."""

import time

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from backend.applier.harness import pace
from backend.applier.harness.execute import InputInterrupted, act
from backend.applier.harness.snapshot import StalePage, observe
from backend.config import settings

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser, monkeypatch):
    monkeypatch.setattr(settings, "INPUT_PACE", 0.05)
    page = await browser.new_page(viewport={"width": 1000, "height": 700})
    yield page
    await page.close()


async def fill(page, label, text):
    snap = await observe(page)
    action = next(a for a in snap["actions"] if a["kind"] == "fill" and a["label"] == label)
    await act(page, snap, action, text)


async def click(page, label):
    snap = await observe(page)
    await act(page, snap, next(
        a for a in snap["actions"] if a["kind"] == "click" and a["label"] == label))


FORM = """<form onsubmit="window.sent=true;return false">
<label>City <input id="a"></label><label>Other <input id="b"></label>
<label>Why <textarea id="t"></textarea></label><button>Send</button></form>"""


async def value(page, selector="#a"):
    return await page.locator(selector).input_value()


async def test_a_short_text_replaces_the_old_one_sign_by_sign_without_any_key(page):
    await page.set_content(FORM + """<script>window.keys=0;window.inputs=0;a.value='Lyon';
        addEventListener('keydown', () => keys++, true);
        a.addEventListener('input', () => inputs++)</script>""")
    await fill(page, "City", "Orléans 45")
    assert await value(page) == "Orléans 45"
    assert await page.evaluate("[keys, inputs]") == [0, 10]


ACTIVE = """<form onsubmit="window.sent++;return false"><label>Address <input id="a"></label>
<label>Country <select id="s"><option>Choose</option><option>France</option><option>Peru</option>
<option>Denmark</option><option>1 other</option></select></label>
<label><input type="checkbox" id="c"> Marketing</label><label>Other <input id="o"></label>
<button id="b">Send</button></form><script>window.sent=0; window.stray=0;
for (const e of [s, c, o, b]) e.addEventListener('keydown', () => stray++);
let armed=false; a.addEventListener('input', () => { if (armed) return; armed=true;
  setTimeout(() => %s.focus(), %d); });</script>"""


@pytest.mark.parametrize("target", ["s", "c", "o", "b"])
@pytest.mark.parametrize("delay", [0, 3, 11, 40])
async def test_a_control_that_takes_the_focus_is_never_changed(page, target, delay):
    text = "12 rue de la Paix 75002 Paris"
    await page.set_content(ACTIVE % (target, delay))
    with pytest.raises(InputInterrupted, match='"Address"'):
        await fill(page, "Address", text)
    entered = await value(page)
    assert text.startswith(entered) and entered != text
    assert await page.evaluate("[sent, stray, c.checked, s.value, o.value]") == [
        0, 0, False, "Choose", ""]


async def test_a_focus_lost_before_the_first_sign_is_observed_again(page):
    await page.set_content(FORM + """<script>a.value='Lyon';
        a.addEventListener('focus', () => b.focus())</script>""")
    with pytest.raises(StalePage):
        await fill(page, "City", "Orléans")
    assert await value(page) == "Lyon" and await value(page, "#b") == ""


async def test_a_field_whose_text_the_page_changes_stops_the_input(page):
    await page.set_content(FORM + """<script>let n=0; a.addEventListener('input', () => {
        if (++n === 3) a.value='Paris, France'; })</script>""")
    with pytest.raises(InputInterrupted):
        await fill(page, "City", "Orléans")
    assert await value(page) == "Paris, France"


@pytest.mark.parametrize("pace", [0, 0.05])
@pytest.mark.parametrize("rule, text, at_once, by_letter", [
    ("'+33 ' + v", "0612345678", "+33 0612345678", "+33 0"),  # a country code in front
    ("v + ' (FR)'", "Lyon", "Lyon (FR)", "L (FR)"),  # words behind
    ("'https://' + v", "Lyon", "https://Lyon", "https://L"),  # words in front
])
async def test_text_the_page_adds_is_judged_alike_at_once_and_letter_by_letter(
        page, monkeypatch, pace, rule, text, at_once, by_letter):
    """The last piece is checked like the others: one piece at pace 0, one letter each above."""
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    await page.set_content(FORM + """<script>let n = 0; a.addEventListener('input', () => {
        const v = a.value; if (!n++) a.value = %s; })</script>""" % rule)
    with pytest.raises(InputInterrupted) as stopped:
        await fill(page, "City", text)
    assert not stopped.value.focus_taken
    assert await value(page) == (by_letter if pace else at_once)


async def test_no_delay_when_switched_off(page, monkeypatch):
    monkeypatch.setattr(settings, "INPUT_PACE", 0)
    await page.set_content(FORM + """<script>window.inputs=0;
        a.addEventListener('input', () => inputs++)</script>""")
    await fill(page, "City", "Orléans")
    assert await page.evaluate("inputs") == 1


async def test_line_breaks_and_tabs_are_never_pressed(page):
    await page.set_content(FORM)
    await fill(page, "City", "Paris\n\tLyon\n")
    assert "Paris" in await value(page) and "Lyon" in await value(page)
    await fill(page, "Why", "One\n\nTwo\n")
    assert await value(page, "#t") == "One\n\nTwo\n"
    long = "I build machines.\n\n" * 20 + "\n"
    await fill(page, "Why", long)
    assert await value(page, "#t") == long
    assert not await page.evaluate("window.sent") and await value(page, "#b") == ""


@pytest.mark.parametrize("text", ["a\nb\n", "\na", "x " * 200 + "\n\n", "a" * 500, "é\r\nb", " a "])
async def test_pieces_keep_the_text_and_hold_no_lone_line_break(page, text):
    found = pace.pieces(page, text)
    assert "".join(found) == text
    assert all(piece.strip("\r\n") for piece in found)
    assert len(found) <= pace.KEY_BY_KEY_CHARS


async def test_a_focus_taken_by_the_page_never_sends_text_to_another_field(page):
    # Jumps to the next field after two characters, as date and code fields do.
    await page.set_content(FORM + """<script>a.maxLength=2;
        a.addEventListener('input', () => { if (a.value.length >= 2) b.focus(); })</script>""")
    with pytest.raises(InputInterrupted):
        await fill(page, "City", "12/2026")
    assert await value(page) == "12" and await value(page, "#b") == ""


async def test_a_field_replaced_while_typing_stops_the_input(page):
    await page.set_content(FORM + """<script>a.addEventListener('input', () => {
        const n=a.cloneNode(); n.value=''; a.replaceWith(n); n.focus(); })</script>""")
    with pytest.raises(InputInterrupted):
        await fill(page, "City", "Orléans")
    assert await value(page, "#b") == ""


async def test_focus_that_leaves_a_frame_is_seen(page):
    await page.set_content("""<label>Outside <input id="out"></label>
        <iframe srcdoc="<label>Inside <input id=in oninput='parent.out.focus()'></label>"
        style="width:500px;height:200px"></iframe>""")
    await page.frames[1].wait_for_selector("#in")
    with pytest.raises(InputInterrupted):
        await fill(page, "Inside", "Orléans")
    assert await value(page, "#out") == ""


async def test_a_text_of_exactly_the_length_that_moves_on_is_complete(page):
    await page.set_content(FORM + """<script>a.maxLength=6;
        a.addEventListener('input', () => { if (a.value.length >= 6) b.focus(); })</script>""")
    await fill(page, "City", "482913")
    assert await value(page) == "482913" and await value(page, "#b") == ""


async def test_number_and_rich_text_fields(page):
    await page.set_content("""<label>Years <input id="n" type="number" step="any"></label>
        <div id="r" role="textbox" contenteditable aria-label="Letter"><p>old</p></div>""")
    await fill(page, "Years", "-3.5")
    assert await value(page, "#n") == "-3.5"
    await fill(page, "Letter", "Dear all,\n\nHello  you.")
    assert (await page.locator("#r").inner_text()).split() == ["Dear", "all,", "Hello", "you."]


async def test_masks_maxlength_and_suggestions(page):
    await page.set_content(FORM + """<ul id="list" role="listbox"></ul><script>
        a.addEventListener('input', () => {
          a.value=a.value.replace(/\\D/g,'').slice(0,10).replace(/(..)(?=.)/g,'$1 '); });
        b.maxLength=5; b.setAttribute('role','combobox');
        b.addEventListener('input', () => {
          list.innerHTML='<li role="option">'+b.value+' (France)</li>'; });</script>""")
    await fill(page, "City", "0123456789")
    assert await value(page) == "01 23 45 67 89"
    await fill(page, "Other", "Orléans")
    assert await value(page, "#b") == "Orléa"
    assert await page.locator("#list li").inner_text() == "Orléa (France)"


async def test_a_target_that_changes_under_the_mouse_is_not_clicked(page):
    await page.set_content("""<button id="x" onclick="window.clicked=true"
        onmouseover="this.textContent='Send now'">Add</button>""")
    with pytest.raises(StalePage):
        await click(page, "Add")
    assert not await page.evaluate("window.clicked")


async def test_the_mouse_moves_in_steps_before_the_click(page):
    await page.set_content("""<button style="position:absolute;left:20px;top:20px"
        onclick="window.clicked=true">Add</button><script>window.moves=0;
        addEventListener('mousemove', () => moves++)</script>""")
    await click(page, "Add")
    assert await page.evaluate("clicked") and await page.evaluate("moves") >= 3


async def test_scrolling_is_in_moderate_steps_and_goes_as_far(page):
    await page.set_content("""<div style="height:4000px">text</div><script>window.wheels=[];
        addEventListener('wheel', e => wheels.push(e.deltaY), {passive:true})</script>""")
    snap = await observe(page)
    action = next(a for a in snap["actions"] if a["kind"] == "scroll" and a["delta"] > 0)
    assert await act(page, snap, action)
    wheels = await page.evaluate("wheels")
    assert len(wheels) > 1 and max(wheels) <= pace.SCROLL_PX
    assert abs(sum(wheels) - action["delta"]) < 2
    assert abs(await page.evaluate("scrollY") - action["delta"]) < 3


async def test_scrolling_stops_when_another_list_comes_under_the_mouse(page):
    await page.set_content("""<div style="height:300px"></div>
        <div id="list" style="height:900px;overflow:auto"><div style="height:9000px">x</div></div>
        <div style="height:3000px"></div>""")
    snap = await observe(page)
    action = next(a for a in snap["actions"] if a["kind"] == "scroll" and a["delta"] > 0
                  and a.get("node") is None)
    assert await act(page, snap, action)
    assert await page.evaluate("scrollY") > 0


async def test_reading_time_follows_the_new_words_and_is_counted_once(page, monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(settings, "INPUT_PACE", 1)
    monkeypatch.setattr(pace.asyncio, "sleep", sleep)
    await pace.read(page, "x" * 90)
    await pace.read(page, "x" * 90 + "\n" + "y" * 45)
    await pace.read(page, "z" * 9000)
    assert slept == [1, 0.5, pace.READ_MOST_S]


async def test_delays_of_one_tab_are_bounded(page, monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(settings, "INPUT_PACE", 3)
    monkeypatch.setattr(settings, "FORM_WORK_SECONDS", 900)
    monkeypatch.setattr(pace.asyncio, "sleep", sleep)
    for _ in range(5000):
        await pace.pause(page, 1)
    assert sum(slept) < 900 * pace.BUDGET_SHARE + 8
    assert not pace.paced(page) and pace.pieces(page, "abc") == ["abc"]


async def test_typing_time_of_long_texts_is_short(page, monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(settings, "INPUT_PACE", 1)
    monkeypatch.setattr(pace.asyncio, "sleep", sleep)
    for text in ("a" * pace.KEY_BY_KEY_CHARS, "motivation letter " * 66):
        slept.clear()
        for piece in pace.pieces(page, text):
            await pace.between_pieces(page, piece)
        assert 2 < sum(slept) < 15


async def test_pace_from_the_real_clock(page, monkeypatch):
    monkeypatch.setattr(settings, "INPUT_PACE", 1)
    await page.set_content(FORM)
    started = time.monotonic()
    await fill(page, "City", "Orléans")
    assert 0.5 < time.monotonic() - started < 8
