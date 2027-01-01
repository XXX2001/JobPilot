"""Rules of the form driver for what any site may do: nothing here names one.

Each page is a small copy of what stopped a real form; no site is contacted.
"""

import pytest

from backend.applier.harness import agent
from backend.applier.harness.form_model import Fact
from tests.test_harness_facts import (  # noqa: F401
    browser,
    choice,
    page,
    pytestmark,
    run,
    short_handoffs,
)

NAME = "<label>First name<input required value=Robin></label>"
SEND = "<button>Send application</button>"
FACTS = [Fact("first", "First name", "Robin")]


@pytest.fixture(autouse=True)
def impatient(monkeypatch):
    monkeypatch.setattr(agent, "_UPLOAD_SHOWN_S", 1.5)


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


@pytest.mark.parametrize("keep_label", [True, False])
async def test_two_boxes_of_an_upload_library_get_one_file_each(page, cv, keep_label):  # noqa: F811
    await page.set_content(by_library(boxes=("CV", "CV in English"), keep_label=keep_label))
    await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files.sort()") == [0, 1]


@pytest.mark.parametrize("address, lists, uploads", [
    ("'/form?' + Math.random()", True, 1), ("'/form/' + Math.random()", True, 1),
    ("'/form/' + Math.random()", False, 2)])
async def test_a_page_that_loads_again_after_each_file(page, cv, address, lists, uploads):  # noqa: F811
    """A new document each time: nothing of the input before is left to compare with."""
    loads = []

    async def answer(route):
        listed = "<p>robin-cv.pdf</p>" if lists and loads else ""
        loads.append(route.request.url)
        await route.fulfill(content_type="text/html", body=f"""<script>window.sent = 0</script>
            <form>{NAME}<label>CV<input type=file onchange="location.href={address}">
            </label>{listed}{SEND}</form>""")

    await page.route("https://form.example/**", answer)
    await page.goto("https://form.example/form")
    await run(page, [], facts=FACTS, documents={"cv": cv})
    assert len(loads) == uploads + 1


@pytest.mark.parametrize("named", [True, False])
async def test_a_later_step_that_asks_again_gets_the_file_again(page, cv, named):  # noqa: F811
    """Also when the page still names the file of the first step somewhere else."""
    await page.set_content(f"""<form onsubmit="return false"><div id=at></div></form>
        <aside id=sum></aside><script>
        window.sent = 0; window.files = []; let step = 0;
        function show() {{ step++; at.innerHTML = '<p>Step ' + (step < 2 ? 1 : 3) + ' of 3</p>' + `{NAME}` +
          '<div><label>CV<input type=file name=cv></label></div>' + (step < 2 ?
          '<button type=button onclick=show()>Next</button>' : `{SEND}`);
          at.querySelector('[type=file]').onchange = e => {{ files.push(step);
            sum.textContent = {"'Files so far: ' + e.target.files[0].name" if named else "''"}; }};
        }} show();</script>""")
    result = await run(page, [("CLICK", "Next", "none")], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files") == [1, 2] and result.report.ready, result


@pytest.mark.parametrize("names", [("cv", "cv"), ("cv", "resume")])
async def test_the_second_field_is_no_copy_of_the_first_that_is_gone(page, cv, names):  # noqa: F811
    """The site takes the first field away after its file and shows the name there."""
    drawn = "".join(f"<section><h3>Part {i}: CV</h3><div><input type=file name={name}></div>"
                    "<p></p></section>" for i, name in enumerate(names))
    await page.set_content(f"""<form onsubmit="return false">{NAME}{drawn}{SEND}</form><script>
        window.sent = 0; window.files = [];
        document.querySelectorAll('section').forEach((s, i) => {{
          const e = s.querySelector('input'); e.onchange = () => {{ files.push(i);
            s.querySelector('p').textContent = e.files[0].name; e.remove(); }} }});</script>""")
    await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files") == [0, 1]


async def test_five_real_fields_each_get_the_file(page, cv):  # noqa: F811
    fields = "".join(f"<div><label>CV, part {i}<input type=file required></label></div>"
                     for i in range(5))
    await page.set_content(f"<script>window.sent = 0</script><form>{NAME}{fields}{SEND}</form>")
    result = await run(page, [], facts=FACTS, documents={"cv": cv})
    assert result.report.ready, result.report


@pytest.mark.parametrize("before, said, times, ready", [
    ("Last: robin-cv.pdf", "'Last: robin-cv.pdf'", 2, False),  # an old file proves nothing
    ("Current file: robin-cv.pdf (2024)", "'Current file: robin-cv.pdf (today)'", 1, True),
    ("", "'Uploading robin-cv.pdf'", 2, False),
    ("", "'robin-cv.pdf 100%'", 1, True),
    ("", "'ROBIN-CV.PDF'", 1, True),
    ("", "'robin-c\u2026'", 1, True),
    ("", "'robin-c\u2026 is too large'", 1, False),
    ("", "'Robin: no file yet'", 2, False),
])
async def test_only_a_new_name_shows_that_the_file_arrived(  # noqa: F811
        page, cv, before, said, times, ready):
    await page.set_content(redrawing(said).replace("<p id=said>", f"<p id=said>{before}"))
    result = await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files") == times
    assert result.report.ready is ready, result.report


async def test_a_press_on_the_same_step_asks_for_nothing_again(page, cv):  # noqa: F811
    """Each choice draws the input anew, and its name counts the files."""
    await page.set_content(f"""<form onsubmit="return false"><ul id=list></ul><div id=box></div>{NAME}
        {choice("Work permit?", "a")}{choice("Remote?", "b")}{SEND}</form><script>
        window.sent = 0; window.files = 0;
        function draw() {{ box.innerHTML = '<label>CV (' + files + ' of 20 files)<input type=file></label>';
          box.querySelector('input').onchange = e => {{ files++;
            list.innerHTML += '<li>' + e.target.files[0].name + '</li>'; setTimeout(draw, 20); }}; }}
        draw(); document.querySelectorAll('[type=radio]').forEach(r => r.onchange = draw);</script>""")
    result = await run(
        page, [("CLICK", "Yes", "a", "Work permit?"), ("CLICK", "Yes", "b", "Remote?")],
        facts=[*FACTS, Fact("a", "Work permit", "Yes"), Fact("b", "Remote", "Yes")],
        documents={"cv": cv})
    assert await page.evaluate("files") == 1 and result.report.ready, result.report


async def test_two_fields_drawn_anew_together_get_one_file_each(page, cv):  # noqa: F811
    await page.set_content(f"""<form onsubmit="return false">{NAME}<div id=box></div><ul id=list></ul>
        {SEND}</form><script>window.sent = 0; window.files = [];
        function draw() {{ box.innerHTML = ['CV', 'CV in English'].map(name =>
            '<div><label>' + name + '<input type=file></label></div>').join('');
          box.querySelectorAll('input').forEach((e, i) => e.onchange = () => {{ files.push(i);
            list.innerHTML += '<li>' + e.files[0].name + '</li>'; setTimeout(draw, 20); }}); }}
        draw();</script>""")
    await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("files") == [0, 1]
