"""A phone field beside a dialling code: the number is right only under its own country.

The widget is rebuilt without its library: a button that shows the code, a dialog with a search
field and a list of countries, and a field that keeps digits only. The numbers are invented.
"""

import pytest

from backend.applier.harness import phone
from backend.applier.harness.form_model import Fact
from tests.test_harness_facts import (  # noqa: F401
    SEND,
    browser,
    content,
    page,
    run,
    short_handoffs,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")

GREEK = "+30 600 555 0199"
FACTS = [Fact("phone", "Phone", GREEK), Fact("first", "First name", "Ines")]
COUNTRIES = [
    ("af", "Afghanistan", "93"), ("at", "Austria", "43"), ("be", "Belgium", "32"),
    ("ca", "Canada", "1"), ("dk", "Denmark", "45"), ("fi", "Finland", "358"),
    ("fr", "France", "33"), ("de", "Germany", "49"), ("gr", "Greece", "30"),
    ("it", "Italy", "39"), ("es", "Spain", "34"), ("us", "United States", "1"),
]
TYPE = [("TYPE_TEXT", "Phone", "phone")]


def widget(country="fr", *, digits_only=True, code_as_text=True, entries=COUNTRIES):
    """The phone field of intl-tel-input with a separate dialling code."""
    name, code = next((name, code) for iso, name, code in COUNTRIES if iso == country)
    listed = "".join(
        f'<li role="option" id="iti-0__item-{iso}" data-dial-code="{dial}" '
        f'data-country-code="{iso}"><span>{label}</span> <span>+{dial}</span></li>'
        for iso, label, dial in entries)
    shown = f'<div class="iti__selected-dial-code">+{code}</div>' if code_as_text else ""
    keep = "this.value = this.value.replace(/\\D/g, ``)" if digits_only else ""
    return f"""<div class="iti"><div class="iti__country-container">
<button type="button" class="iti__selected-country" aria-haspopup="dialog" aria-expanded="false"
 aria-label="Change country, selected {name} (+{code})" aria-controls="iti-0__dropdown-content"
 title="{name}" onclick="const d = this.nextElementSibling; d.hidden = !d.hidden;
 this.setAttribute(`aria-expanded`, String(!d.hidden))"><div style="width:20px;height:14px">
</div>{shown}</button>
<div id="iti-0__dropdown-content" role="dialog" aria-modal="true" hidden>
<input type="search" role="combobox" aria-label="Search" aria-controls="iti-0__country-listbox">
<ul id="iti-0__country-listbox" role="listbox" style="max-height:60px;overflow:auto"
 onclick="const o = event.target.closest(`li`), b = this.closest(`.iti`).querySelector(`button`);
 b.title = o.firstChild.textContent; b.setAttribute(`aria-expanded`, `false`);
 b.setAttribute(`aria-label`, `Change country, selected ${{b.title}} (+${{o.dataset.dialCode}})`);
 const c = b.querySelector(`.iti__selected-dial-code`); if (c) c.textContent = `+` +
 o.dataset.dialCode; this.parentElement.hidden = true">{listed}</ul></div></div>
<input type="tel" aria-label="Phone" name="candidate[phone]" placeholder="6 12 34 56 78"
 autocomplete="tel" required oninput="{keep}"></div>"""


async def state(tab):
    return await tab.evaluate("""() => [document.querySelector('input[type=tel]').value,
        document.querySelector('.iti button').getAttribute('aria-label'),
        document.querySelector('[role=dialog]').hidden]""")


async def test_under_its_own_country_the_number_is_typed_as_it_is_dialled_there(page):  # noqa: F811
    await content(page, widget("gr") + SEND)
    result = await run(page, TYPE, facts=FACTS)
    assert (await state(page))[0] == "6005550199"
    assert result.report.ready, result.report
    assert result.typed and [entry["value"] for entry in result.typed.values()] == [GREEK]


async def test_under_another_country_the_right_one_is_chosen_first(page):  # noqa: F811
    await content(page, widget("fr") + SEND)
    result = await run(page, [*TYPE, *TYPE], facts=FACTS)
    assert await state(page) == ["6005550199", "Change country, selected Greece (+30)", True]
    assert result.report.ready, result.report


async def test_a_country_that_cannot_be_chosen_leaves_the_field_to_the_owner(page):  # noqa: F811
    entries = [entry for entry in COUNTRIES if entry[0] != "gr"]
    await content(page, widget("fr", entries=entries) + SEND)
    result = await run(page, TYPE, facts=FACTS)
    number, label, closed = await state(page)
    assert number == "" and "France (+33)" in label and closed
    assert not result.report.ready and result.interrupted == ["Phone"]
    missing = " / ".join(result.report.missing)
    assert "the page shows the country code +33 beside this field" in missing
    assert f"the stored number is {GREEK}" in missing
    (question,) = result.open_questions
    assert "the country code +33" in question["note"]


@pytest.mark.parametrize("stored, iso, typed", [
    ("+1 202 555 0143", "us", "2025550143"), ("+1 613 555 0143", "ca", "6135550143"),
])
async def test_countries_that_share_a_code_are_told_apart(page, stored, iso, typed):  # noqa: F811
    await content(page, widget("fr") + SEND)
    result = await run(page, [*TYPE, *TYPE], facts=[Fact("phone", "Phone", stored)])
    number, label, _ = await state(page)
    assert number == typed and ("United States" if iso == "us" else "Canada") in label
    assert result.report.ready, result.report


async def test_a_number_the_page_put_under_another_country_is_never_ready(page):  # noqa: F811
    """What happened on the real form: the page kept the digits and showed its own country."""
    await content(page, widget("fr", code_as_text=False) + SEND)
    result = await run(page, TYPE, facts=FACTS)
    assert (await state(page))[0] == "306005550199"
    assert not result.report.ready and result.interrupted == ["Phone"]
    assert any("the country code +33" in missing for missing in result.report.missing)


async def test_a_country_that_changes_after_filling_is_seen_by_the_ready_check(page):  # noqa: F811
    leaves = "document.querySelector(`.iti__selected-dial-code`).textContent = `+33`"
    await content(page, widget("gr").replace("oninput=", f'onblur="{leaves}" oninput=')
                  + "<label>First name <input></label>" + SEND)
    result = await run(page, [*TYPE, ("TYPE_TEXT", "First name", "first")], facts=FACTS)
    assert (await state(page))[0] == "6005550199"
    assert not result.report.ready
    (changed,) = result.report.not_read_back
    assert changed.startswith("Phone (the page shows the country code +33 beside this field")


@pytest.mark.parametrize("field", [
    '<input type="tel" aria-label="Phone" required>',
    '<label>Phone <input required></label>',
    '<div><span>Phone</span><input type="tel" aria-label="Phone" placeholder="+33 6 12 34 56 78">'
    "</div>",
])
async def test_a_plain_phone_field_takes_the_whole_number_as_before(page, field):  # noqa: F811
    await content(page, field + SEND)
    result = await run(page, TYPE, facts=FACTS)
    assert await page.locator("input").first.input_value() == GREEK
    assert result.report.ready, result.report


@pytest.mark.parametrize("code, shown, right", [
    ("33", "306005550199", False), ("30", "600 555 0199", True), ("30", "6005550199", True),
    ("30", "306005550199", False), ("30", GREEK, True), ("30", "0030 600 555 0199", True),
    ("33", GREEK, False), ("30", "600 555 0198", False), ("", "6005550199", False),
    ("30", "", False), ("30", "600 555 0199 ext 2", False), ("3", "06005550199", False),
])
def test_the_number_is_right_only_under_its_own_code(code, shown, right):
    assert phone.under_code(code, shown, GREEK) is right


def test_a_national_form_with_its_zero_is_the_same_number():
    assert phone.under_code("33", "01 99 00 12 34", "+33 1 99 00 12 34")
    assert phone.under_code("33", "199001234", "+33199001234")
    assert not phone.under_code("33", "0199001234", "+33 1 99 00 12 35")
    assert phone.under_code("33", "0199001234", "01 99 00 12 34") is None  # no country stored
