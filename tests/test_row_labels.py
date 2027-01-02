"""A label that is tied to no field names the one field of its row (live 2027-01-02)."""

from __future__ import annotations

import pytest

from backend.applier.harness.controls import document_for
from backend.applier.harness.snapshot import observe
from tests.test_harness_facts import browser, content, page  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")

ROW = '<div class="row"><label>{label} <span>*</span></label><div>{field}</div></div>'
FILE = ('<div><input type="file"><span>No file selected</span><span>Choose File</span></div>'
        "<p>Allowed file types: pdf docx</p><label for=gone class=error></label>")


async def names(page):  # noqa: F811
    snap = await observe(page)
    return [a["label"] for a in snap["actions"] if a["kind"] in {"fill", "select"}], snap["uploads"]


async def test_the_label_of_a_row_names_its_field_and_its_upload(page):  # noqa: F811
    await content(page, "<form>" + ROW.format(label="First name", field='<input placeholder="John">')
                  + ROW.format(label="Resume", field=FILE)
                  + ROW.format(label="Country", field="<select><option>France</select>") + "</form>")
    fields, (upload,) = await names(page)
    assert fields[0] == "First name *" and all(name.startswith("Country *") for name in fields[1:])
    assert upload["label"] == "Resume *" and document_for(upload, {"cv": "a", "letter": "b"}) == "cv"


@pytest.mark.parametrize("html", [
    # Two fields in the row, two labels, a label behind the field, one that belongs elsewhere.
    '<div><label>Name</label><div><input placeholder="John"><input placeholder="Smith"></div></div>',
    '<div><label>Name</label><label>Nickname</label><div><input placeholder="John"></div></div>',
    '<div><div><input placeholder="John"></div><label>Name</label></div>',
    '<div><label for="other">Name</label><div><input placeholder="John"></div></div>',
    '<div><label style="display:none">Name</label><div><input placeholder="John"></div></div>',
])
async def test_an_unclear_label_names_nothing(page, html):  # noqa: F811
    await content(page, f"<form>{html}</form>")
    assert (await names(page))[0][0] == "John"


async def test_a_name_of_its_own_comes_first(page):  # noqa: F811
    await content(page, "<form>" + ROW.format(
        label="Contact", field='<input aria-label="Phone" placeholder="John">') + "</form>")
    assert (await names(page))[0] == ["Phone"]


async def test_markup_in_a_name_hides_neither_the_words_nor_the_star(page):  # noqa: F811
    await content(page, """<form><input aria-label='Salary ?<a style="color: #B74743;">*</a>'>
        <input aria-label="Age <18 or >65"></form>""")
    first, second = [a for a in (await observe(page))["actions"] if a["kind"] == "fill"]
    assert (first["label"], first["required"]) == ("Salary ? *", True)
    assert second["label"] == "Age <18 or >65"
