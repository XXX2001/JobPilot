"""Rules of the form driver for what any site may do: nothing here names one.

Each page is a small copy of what stopped a real form; no site is contacted.
"""

from contextlib import suppress

import pytest

from backend.applier.harness import agent
from backend.applier.harness.form_model import Fact
from backend.applier.harness.outcome import HarnessBlocked
from tests.test_harness_facts import (  # noqa: F401
    browser,
    page,
    pytestmark,
    run,
    short_handoffs,
)

NAME = "<label>First name<input required value=Robin></label>"
SEND = "<button>Send application</button>"
FACTS = [Fact("first", "First name", "Robin")]


@pytest.fixture
def cv(tmp_path):
    path = tmp_path / "robin-cv.pdf"
    path.write_bytes(b"%PDF-1.4")
    return path


def redrawing(said, *, name="resume", label="'CV'"):
    """A page that draws its file input anew for every file that it gets."""
    return f"""<form onsubmit="return false">{NAME}<div id=box></div><p id=said></p>{SEND}</form>
<script>window.sent = 0; window.files = 0;
function draw() {{
  box.innerHTML = '<label>' + {label} + '<input type=file name="{name}"></label>';
  box.querySelector('input').onchange = () => {{
    window.files++; said.textContent = {said}; setTimeout(draw, 20); }};
}}
draw();</script>"""


@pytest.mark.parametrize("said, times, ready", [
    ("'robin-cv.pdf'", 1, True),
    ("''", 2, False),  # the page shows nothing: once more, and then a person sees it
    ("'This file type is not allowed: robin-cv.pdf'", 1, False),
])
async def test_an_input_that_is_drawn_anew_gets_its_file_once(page, cv, said, times, ready):  # noqa: F811
    await page.set_content(redrawing(said))
    result = await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files") == times
    assert result.report.ready is ready, result.report


async def test_an_input_with_another_name_after_the_file_is_still_the_same(page, cv):  # noqa: F811
    label = "(files ? 'Replace robin-cv.pdf no. ' + files : 'CV')"
    await page.set_content(redrawing("''", label=label))
    result = await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files") == 1
    assert result.report.ready, result.report


async def test_two_inputs_for_a_cv_both_get_it(page, cv):  # noqa: F811
    await page.set_content(f"""<script>window.sent = 0</script><form>{NAME}
        <div><label>Fill from your CV<input type=file name=parse></label></div>
        <div><label>CV<input type=file name=resume required></label></div>{SEND}</form>""")
    await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("[...document.querySelectorAll('[type=file]')].map(e => e.files.length)") == [1, 1]


def by_library(said="name", boxes=("CV",), *, keep_label=False):
    """An upload box of a common library: its hidden input is thrown away for a new one after each
    file, at the end of the page and without the name that the first one had (live 2027-01-01)."""
    drawn = "".join(f"<div id=box{i}><p>{label} (PDF)</p><div class=preview></div></div>"
                    for i, label in enumerate(boxes))
    return f"""<form onsubmit="return false">{NAME}{drawn}{SEND}</form>
<script>window.sent = 0; window.files = [];
const labels = {list(boxes)!r};
function input(i, first) {{
  const e = document.createElement('input'); e.type = 'file'; e.accept = '.pdf,.docx';
  if (first || {str(keep_label).lower()}) e.setAttribute('aria-label', labels[i]);
  (first ? document.getElementById('box' + i) : document.body).append(e);
  e.onchange = () => {{
    const name = e.files[0].name; files.push(i); e.remove(); input(i, false);
    setTimeout(() => {{ document.querySelector('#box' + i + ' .preview').textContent = {said}; }}, 300);
  }};
}}
labels.forEach((_, i) => input(i, true));</script>"""


@pytest.mark.parametrize("keep_label", [True, False])
@pytest.mark.parametrize("said, times, ready", [("name", 1, True), ("''", 2, False)])
async def test_an_upload_library_gets_the_file_once(page, cv, keep_label, said, times, ready):  # noqa: F811
    await page.set_content(by_library(said, keep_label=keep_label))
    result = await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files.length") == times
    assert result.report.cv is ready and result.report.ready is ready, result.report


async def test_two_boxes_of_an_upload_library_get_one_file_each(page, cv):  # noqa: F811
    await page.set_content(by_library(boxes=("CV", "CV in English"), keep_label=True))
    await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files.sort()") == [0, 1]


async def test_a_page_that_loads_again_after_each_file_gets_a_few_at_most(page, cv):  # noqa: F811
    """A new document each time: nothing of the input before is left to compare with."""
    loads = []

    async def answer(route):
        loads.append(route.request.url)
        await route.fulfill(content_type="text/html", body=f"""<script>window.sent = 0</script>
            <form>{NAME}<label>CV<input type=file onchange="location.href='/form?' + Math.random()">
            </label>{SEND}</form>""")

    await page.route("https://form.example/**", answer)
    await page.goto("https://form.example/form")
    await run(page, [], facts=FACTS, documents={"cv": cv})
    assert 2 <= len(loads) <= agent._SAME_FILE_MAX + 1


async def test_a_later_step_that_asks_again_gets_the_file_again(page, cv):  # noqa: F811
    await page.set_content(f"""<form onsubmit="return false"><div id=at></div></form><script>
        window.sent = 0; window.files = 0; let step = 0;
        function show() {{ step++; at.innerHTML = '<p>Step ' + step + ' of 3</p>' + (step < 3 ? '' : `{NAME}`) +
          '<label>CV<input type=file name=cv onchange="window.files++"></label>' + (step < 3 ?
          '<button type=button onclick=show()>Next</button>' : `{SEND}`); }} show();</script>""")
    result = await run(page, [("CLICK", "Next", "none")], facts=FACTS, documents={"cv": cv})
    step, files = await page.evaluate("[step, files]")
    assert step == files >= 2, result


def over(page_html, *buttons, said="We use cookies for audience measurement."):
    """A notice fixed over the page, with what each of its buttons does."""
    drawn = "".join(f'<button type=button onclick="window.pressed.push(this.innerText);{does}">{name}</button>'
                    for name, does in buttons)
    return (f"""<script>window.sent = 0; window.pressed = []</script>{page_html}<div id=notice
        style="position:fixed;inset:0;background:white"><p>{said}</p>{drawn}</div>""")


FORM = f"<form onsubmit='return false'>{NAME}{SEND}</form>"
GONE = "notice.remove()"


@pytest.mark.parametrize("refusal", [
    "Je refuse", "Continuer sans accepter", "Reject all", "I decline", "Ich lehne ab"])
async def test_a_notice_over_the_page_is_refused_whatever_its_words(page, refusal):  # noqa: F811
    await page.set_content(over(FORM, (refusal, GONE), ("Accept all", GONE)))
    result = await run(page, [("CLICK", refusal, "none")], facts=FACTS)
    assert await page.evaluate("pressed") == [refusal]
    assert result.report.ready and not result.open_questions


@pytest.mark.parametrize("name, said", [
    ("Refuse and accept the terms", "We use cookies."),
    ("Accept all", "We use cookies."),
    ("Decline", "Withdraw your application for this job?"),
])
async def test_other_buttons_of_a_notice_with_a_choice_are_not_pressed(page, name, said):  # noqa: F811
    await page.set_content(over(
        FORM, (name, GONE), ("Manage cookies", ""), ("Allow all", GONE), said=said))
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", name, "none")], facts=FACTS)
    assert await page.evaluate("pressed") == []


async def test_the_switches_of_a_cookie_notice_are_no_questions(page):  # noqa: F811
    await page.set_content(over(FORM, ("Reject all", GONE), ("Accept all", GONE)).replace(
        "</p>", "</p><label><input type=checkbox checked>Partners</label>", 1))
    result = await run(page, [("CLICK", "Reject all", "none")], facts=FACTS)
    assert result.report.ready and not result.open_questions, result.open_questions


WAYS = """<script>window.sent = 0; window.got = []</script><h1>Step 1 of 3</h1>
<form method=post><label>User name<input name=u></label><label>Password
<input type=password autocomplete=current-password></label><button>Sign in</button></form>
<form method=post action=/ways><a href="#" role=button onclick="cv.click();return false">From my device</a>
<input id=cv type=file accept=".pdf,.docx" style="display:none" onchange="got.push(files[0].name)"></form>
<a role=button href="#" onclick="got.push('linkedin')">Upload your CV from LinkedIn</a>
<a role=button href="/register">Apply manually</a>"""


async def ways(page):  # noqa: F811
    async def answer(route):
        await route.fulfill(content_type="text/html", body=WAYS if route.request.url.endswith("/ways")
                            else f"<script>window.sent = 0; window.got = []</script>{FORM}")
    await page.route("https://form.example/**", answer)
    await page.goto("https://form.example/ways")


async def test_a_page_of_ways_takes_the_cv_from_the_device(page, cv):  # noqa: F811
    await ways(page)
    with suppress(HarnessBlocked):
        await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("got") == ["robin-cv.pdf"]


async def test_a_page_of_ways_without_a_cv_is_filled_by_hand(page):  # noqa: F811
    await ways(page)
    result = await run(page, [("CLICK", "Apply manually", "none")], facts=FACTS)
    assert page.url.endswith("/register") and result.report.ready, result


async def test_the_way_of_a_partner_is_never_taken(page):  # noqa: F811
    await ways(page)
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", "Upload your CV from LinkedIn", "none")], facts=FACTS)
    assert await page.evaluate("got") == []
