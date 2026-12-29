"""A phone field beside a dialling code: the number is right only under its own country.

The widget is rebuilt without its library: a button that shows the code, a dialog with a search
field and a list of countries, and a field that keeps digits only. The numbers are invented.
"""

import json

import pytest

from backend.applier.harness import agent, phone
from backend.applier.harness.form_model import Fact
from tests.test_harness_facts import (  # noqa: F401
    SEND,
    ScriptedModel,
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
DIGITS = "this.value = this.value.replace(/\\D/g, ``)"
# A plain field that keeps digits only, as the field of the widget does.
TEL = f'<input type="tel" aria-label="Phone" required oninput="{DIGITS}">'
PICK = """const o = event.target.closest(`li`), b = this.closest(`.iti`).querySelector(`button`);
 b.title = o.firstChild.textContent; b.setAttribute(`aria-expanded`, `false`);
 b.setAttribute(`aria-label`, `Change country, selected ${b.title} (+${o.dataset.dialCode})`);
 const c = b.querySelector(`.iti__selected-dial-code`); if (c) c.textContent = `+` +
 o.dataset.dialCode; this.parentElement.hidden = true"""


def widget(country="fr", *, digits_only=True, code_as_text=True, entries=COUNTRIES, pick=PICK):
    """The phone field of intl-tel-input with a separate dialling code."""
    name, code = next((name, code) for iso, name, code in COUNTRIES if iso == country)
    listed = "".join(
        f'<li role="option" id="iti-0__item-{iso}" data-dial-code="{dial}" '
        f'data-country-code="{iso}"><span>{label}</span> <span>+{dial}</span></li>'
        for iso, label, dial in entries)
    shown = f'<div class="iti__selected-dial-code">+{code}</div>' if code_as_text else ""
    return f"""<div class="iti"><div class="iti__country-container">
<button type="button" class="iti__selected-country" aria-haspopup="dialog" aria-expanded="false"
 aria-label="Change country, selected {name} (+{code})" aria-controls="iti-0__dropdown-content"
 title="{name}" onclick="const d = this.nextElementSibling; d.hidden = !d.hidden;
 this.setAttribute(`aria-expanded`, String(!d.hidden))"><div style="width:20px;height:14px">
</div>{shown}</button>
<div id="iti-0__dropdown-content" role="dialog" aria-modal="true" hidden>
<input type="search" role="combobox" aria-label="Search" aria-controls="iti-0__country-listbox">
<ul id="iti-0__country-listbox" role="listbox" style="max-height:60px;overflow:auto"
 onclick="{pick}">{listed}</ul></div></div>
<input type="tel" aria-label="Phone" name="candidate[phone]" placeholder="1 99 00 12 34"
 autocomplete="tel" required oninput="{DIGITS if digits_only else ''}"></div>"""


async def state(tab):
    return await tab.evaluate("""() => [document.querySelector('input[type=tel]').value,
        document.querySelector('.iti button').getAttribute('aria-label'),
        document.querySelector('[role=dialog]').hidden]""")


def told(result):
    return " / ".join([*result.report.missing, *result.report.not_read_back])


# ── The widget ──────────────────────────────────────────────────────────────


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


#: Entries that never stand still for the browser. A wait for a still element never ends on
#: them, as it never ended on a real form whose window stood behind another one (2026-12-29).
RESTLESS = """<style>@keyframes restless { from { transform: translateX(0) }
 to { transform: translateX(1px) } }
 .iti li { animation: restless 40ms linear infinite alternate }</style>"""


async def test_a_list_that_never_stands_still_is_pressed_all_the_same(page):  # noqa: F811
    await content(page, RESTLESS + widget("fr") + SEND)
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
    assert "the page shows the country code +33 beside this field" in told(result)
    assert f"the stored number is {GREEK}" in told(result)
    (question,) = result.open_questions
    assert "the country code +33" in question["note"]


#: The page puts its own country back when the number goes in, as a widget does that reads
#: the country from the digits.
BACK_AT_INPUT = (PICK + "; document.querySelector(`input[type=tel]`).addEventListener(`input`, "
                 "() => { c.textContent = `+33` }, {once: true})")


class Patient(ScriptedModel):
    """Types the phone number as long as the page offers its field, as a model goes on after
    a step that the page made stale. A fixed list of steps ends where the page was slower."""

    left = 4

    async def complete_json(self, text, *args, **kwargs):
        seen = json.loads(text.split("<page_data>", 1)[1].split("</page_data>", 1)[0])
        offered = any(e["label"] == "Phone" and "TYPE_TEXT" in e.get("operations", ())
                      for e in seen["elements"])
        self.steps, self.left = iter(TYPE if offered and self.left else ()), self.left - 1
        return await super().complete_json(text, *args, **kwargs)


@pytest.mark.parametrize("pick, typed", [
    ("this.parentElement.hidden = true", ""),  # the list closes and the country stays
    # The page puts its own country back at once: the choice is not made a second time.
    (PICK + "; setTimeout(() => { c.textContent = `+33` }, 0)", ""),
    (BACK_AT_INPUT, "6005550199"),  # the number went in under its code, and stands under +33
])
async def test_a_choice_that_the_page_does_not_keep_is_the_owners(page, pick, typed):  # noqa: F811
    """Whenever the page takes the choice back, the field is the owner's and he reads why.

    The page's change hangs on an event of the page, not on a delay: with a delay the result
    depended on which of the two was faster, the page or the test machine (it failed in CI).
    """
    await content(page, widget("fr", pick=pick) + SEND)
    result = await run(page, models=[Patient()], facts=FACTS)
    assert (await state(page))[0] == typed
    assert not result.report.ready and result.interrupted == ["Phone"]
    assert "the country code +33" in told(result)


@pytest.mark.parametrize("stored, iso, typed", [
    ("+1 202 555 0143", "us", "2025550143"), ("+1 613 555 0143", "ca", "6135550143"),
])
async def test_countries_that_share_a_code_are_told_apart(page, stored, iso, typed):  # noqa: F811
    await content(page, widget("fr") + SEND)
    result = await run(page, [*TYPE, *TYPE], facts=[Fact("phone", "Phone", stored)])
    number, label, _ = await state(page)
    assert number == typed and ("United States" if iso == "us" else "Canada") in label
    assert result.report.ready, result.report


async def test_an_entry_that_names_another_country_is_not_chosen(page):  # noqa: F811
    """One entry carries the code of the number, and it is Canada's: no proof of the country."""
    entries = [entry for entry in COUNTRIES if entry[0] != "us"]
    await content(page, widget("fr", entries=entries) + SEND)
    result = await run(page, TYPE, facts=[Fact("phone", "Phone", "+1 202 555 0143")])
    assert (await state(page))[0] == "" and result.interrupted == ["Phone"]


async def test_a_number_the_page_put_under_another_country_is_never_ready(page):  # noqa: F811
    """What happened on the real form: the page kept the digits and showed its own country."""
    await content(page, widget("fr", code_as_text=False) + SEND)
    result = await run(page, TYPE, facts=FACTS)
    assert (await state(page))[0] == "306005550199"
    assert not result.report.ready and result.interrupted == ["Phone"]
    assert "the country code +33" in told(result)


async def test_a_country_that_the_widget_sets_a_moment_later_is_waited_for(page):  # noqa: F811
    """The code is in the label of the button only, and follows the number that is typed."""
    late = ("setTimeout(() => document.querySelector(`.iti button`).setAttribute(`aria-label`, "
            "`Change country, selected Greece (+30)`), 150)")
    await content(page, widget("fr", code_as_text=False, digits_only=False).replace(
        'oninput=""', f'oninput="{late}"') + SEND)
    result = await run(page, TYPE, facts=FACTS)
    assert (await state(page))[0] == GREEK
    assert result.report.ready, result.report


async def test_a_country_that_changes_after_filling_is_seen_by_the_ready_check(page):  # noqa: F811
    leaves = "document.querySelector(`.iti__selected-dial-code`).textContent = `+33`"
    await content(page, widget("gr").replace("oninput=", f'onblur="{leaves}" oninput=')
                  + "<label>First name <input></label>" + SEND)
    result = await run(page, [*TYPE, ("TYPE_TEXT", "First name", "first")], facts=FACTS)
    assert (await state(page))[0] == "6005550199"
    assert not result.report.ready
    (changed,) = result.report.not_read_back
    assert changed.startswith("Phone (the page shows the country code +33 beside this field")


async def test_a_field_that_the_page_draws_again_is_judged_under_its_new_code(page):  # noqa: F811
    again = ("const w = document.querySelector(`.iti`), v = this.value; w.outerHTML = "
             "w.outerHTML.replaceAll(`+30`, `+33`); document.querySelector(`[type=tel]`).value = v")
    await content(page, widget("gr").replace("oninput=", f'onblur="{again}" oninput=')
                  + "<label>First name <input></label>" + SEND)
    result = await run(page, [*TYPE, ("TYPE_TEXT", "First name", "first")], facts=FACTS)
    assert (await state(page))[0] == "6005550199"
    assert not result.report.ready and "the country code +33" in told(result)


async def test_a_code_that_changes_as_the_step_is_left_keeps_the_step(page):  # noqa: F811
    """The field loses the focus when "Next" is pressed: the code is read again before that."""
    leaves = "document.querySelector(`.iti__selected-dial-code`).textContent = `+33`"
    await content(page, "<p>Step 1 of 2</p><div id=one>" + widget("gr").replace(
        "oninput=", f'onblur="{leaves}" oninput=') + "<button type=button onclick=\"window.next = "
        "(window.next || 0) + 1\">Next</button></div>")
    result = await run(page, [*TYPE, ("CLICK", "Next", "none")], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("window.next || 0") == 0
    assert result.interrupted == ["Phone"] and result.stop == "submit_point"
    assert "the country code +33" in result.open_questions[0]["note"]


# ── Other ways a page shows the code ────────────────────────────────────────

FAR = "<div><div><div><div><div>%s</div></div></div></div></div>"
SHADOW = ("<div><button type=button>+33</button><span id=h></span></div><script>"
          "h.attachShadow({mode: 'open'}).innerHTML = `%s`</script>" % TEL.replace("``", "''"))


@pytest.mark.parametrize("html", [
    f"<div><span>+33</span>{TEL}</div>", f"<div><span>(+33)</span>{TEL}</div>",
    f"<div><span>FR +33</span>{TEL}</div>", f"<div>+33 {TEL}</div>",
    f"<div><div class=prefix>+33<i></i></div>{TEL}</div>",
    f"<div><span>\uff0b33</span>{TEL}</div>",  # a full-width "+"
    f"<div><button type=button>+33</button>{TEL}</div>",
    f"<div><button type=button>+1876</button>{TEL}</div>",
    f"<div><span>+30 21</span>{TEL}</div>",  # with the digits of an area: the code of no country
    f"<div><button type=button>+1-876</button>{TEL}</div>",
    f"<div><button type=button>+44 1481</button>{TEL}</div>",
    f"<div><button type=button>+33</button>{FAR % TEL}</div>",
    f'<div><input readonly value="+33" aria-label="Code">{TEL}</div>',
    f'<div><div title="France (+33)" style="width:20px;height:14px"></div>{TEL}</div>',
    f'<div><img alt="+33" width=20 height=14>{TEL}</div>',
    f'<div><label>+33</label>{TEL}</div>',
    # A picker that is a text field, and a row with a field for the extension.
    f'<div><div class=sel><div>+33</div><input role=combobox aria-label="Country code"></div>'
    f"{TEL}</div>",
    '<div><select aria-label="Country code"><option>+33</option><option>+49</option></select>'
    f'{TEL}<input aria-label="Extension"></div>',
    f"<div><span>+33</span><span>+49</span>{TEL}</div>",  # two codes: nothing says which counts
    SHADOW,
    # No code is read here, and the digits without their "+" are still not the number.
    TEL, f"<div><span>FR (33)</span>{TEL}</div>",
    f"<div><button type=button>0033</button>{TEL}</div>",
    f'<style>#p::before{{content:"+33"}}</style><div id=p>{TEL}</div>',
])
async def test_however_the_code_is_shown_the_digits_of_another_country_are_not_ready(
        page, html):  # noqa: F811
    await content(page, html + SEND)
    result = await run(page, TYPE, facts=FACTS)
    assert not result.report.ready and result.interrupted == ["Phone"], result.report
    assert f"the stored number is {GREEK}" in told(result)


@pytest.mark.parametrize("html, stored, typed", [
    (f"<div><span>+30</span>{TEL}</div>", GREEK, "6005550199"),
    (f"<div><span>(+30)</span>{TEL}</div>", GREEK, "6005550199"),
    (f"<div><button type=button>+30</button>{FAR % TEL}</div>", GREEK, "6005550199"),
    (f'<div><input readonly value="+30" aria-label="Code">{TEL}</div>', GREEK, "6005550199"),
])
async def test_after_the_code_of_its_country_the_rest_of_the_number_is_typed(
        page, html, stored, typed):  # noqa: F811
    await content(page, html + SEND)
    result = await run(page, TYPE, facts=[Fact("phone", "Phone", stored)])
    assert await page.locator("input[type=tel]").input_value() == typed
    assert result.report.ready, result.report


async def test_a_list_of_codes_is_set_to_the_country_of_the_number(page):  # noqa: F811
    codes = "".join(f'<option value="{iso}">{name} (+{code})</option>'
                    for iso, name, code in COUNTRIES)
    await content(page, f'<div><select aria-label="Country code">{codes}</select>'.replace(
        '<option value="fr"', '<option selected value="fr"') + TEL + "</div>" + SEND)
    result = await run(page, [*TYPE, *TYPE], facts=FACTS)
    assert await page.locator("select").input_value() == "gr"
    assert await page.locator("input[type=tel]").input_value() == "6005550199"
    assert result.report.ready and result.site_filled == [], result.report


@pytest.mark.parametrize("control", [
    '<button type=button onclick="window.sent++">Verify +33</button>',  # opens no list
    '<button aria-haspopup=listbox formnovalidate>+33</button>',  # sends the form
    '<div role=button onclick="window.sent++">Call me at +33</div>',
    '<a href="#/call" role=button aria-haspopup=listbox onclick="window.sent++">+33</a>',
    '<button type=button aria-haspopup=listbox disabled>+33</button>',
])
async def test_a_control_that_is_no_list_of_countries_is_never_pressed(page, control):  # noqa: F811
    await content(page, f"<div>{control}{TEL}</div>" + SEND)
    result = await run(page, TYPE, facts=FACTS)  # "run" checks that nothing was sent
    assert await page.locator("input[type=tel]").input_value() == ""
    assert result.interrupted == ["Phone"] and "the country code +33" in told(result)


async def test_a_list_that_stays_open_is_not_closed_with_the_form_around_it(page):  # noqa: F811
    entries = [entry for entry in COUNTRIES if entry[0] != "gr"]
    await page.set_content(
        '<script>window.sent=0</script><dialog id=d><form onsubmit="sent++;return false">'
        + widget("fr", entries=entries).replace("this.setAttribute(`aria-expanded`", "void (`")
        + SEND + "</form></dialog><script>d.showModal()</script>")
    result = await run(page, TYPE, facts=FACTS)
    assert await page.evaluate("d.open") and result.interrupted == ["Phone"]


# ── Numbers and fields without a code ───────────────────────────────────────


@pytest.mark.parametrize("html, stored", [
    (widget("fr"), "01 99 00 12 34"), (widget("us"), "01 99 00 12 34"),
    (f"<div><span>+33</span>{TEL}</div>", "0199001234"),
])
async def test_a_number_without_its_country_is_not_typed_beside_a_code(page, html, stored):  # noqa: F811
    await content(page, html + SEND)
    result = await run(page, TYPE, facts=[Fact("phone", "Phone", stored)])
    assert await page.locator("input[type=tel]").input_value() == ""
    assert not result.report.ready and result.interrupted == ["Phone"]
    assert "has no country code" in told(result)


async def test_a_code_that_appears_beside_a_number_without_country_is_seen_later(page):  # noqa: F811
    appears = "this.insertAdjacentHTML(`beforebegin`, `<span>+33</span>`)"
    await content(page, "<div>" + TEL.replace("oninput=", f'onblur="{appears}" oninput=')
                  + "</div><label>First name <input></label>" + SEND)
    result = await run(page, [*TYPE, ("TYPE_TEXT", "First name", "first")],
                       facts=[*FACTS[1:], Fact("phone", "Phone", "01 99 00 12 34")])
    assert not result.report.ready and "has no country code" in told(result)


async def test_a_date_beside_a_code_is_no_phone_number(page):  # noqa: F811
    await content(page, '<div><span>+33</span><input aria-label="Phone"></div>' + SEND)
    result = await run(page, TYPE, facts=[Fact("phone", "Phone", "2026-12-29")])
    assert await page.locator("input").input_value() == "2026-12-29" and result.report.ready


@pytest.mark.parametrize("field, stored", [
    ('<input type="tel" aria-label="Phone" required>', GREEK),
    ('<label>Phone <input required></label>', GREEK),
    ('<div><span>Phone</span><input type="tel" aria-label="Phone" placeholder="+33 1 99 00 12 34">'
     "</div>", GREEK),
    # A number on a button is no dialling code.
    ('<div><button type=button>+33 1 99 00 12 34</button><input type="tel" aria-label="Phone">'
     "</div>", "+33 1 99 00 12 35"),
    ('<input type="tel" aria-label="Phone" required>', "01 99 00 12 34"),
    (TEL, "01 99 00 12 34"),
])
async def test_a_plain_phone_field_takes_the_whole_number_as_before(page, field, stored):  # noqa: F811
    await content(page, field + SEND)
    result = await run(page, TYPE, facts=[Fact("phone", "Phone", stored)])
    shown = await page.locator("input").last.input_value()
    assert shown in (stored, stored.replace(" ", ""))
    assert result.report.ready, result.report


@pytest.mark.parametrize("code, shown, seen, right", [
    ("33", "306005550199", True, False), ("30", "600 555 0199", True, True),
    ("30", "6005550199", True, True), ("30", "6005550199", False, True),
    ("30", "306005550199", True, False), ("30", "306005550199", False, False),
    # The whole number only where the code is not written out before the field.
    ("30", GREEK, False, True), ("30", "0030 600 555 0199", False, True),
    ("30", GREEK, True, False), ("30", "+306005550199", True, False),
    ("33", GREEK, False, False), ("30", "0 0 30 600 555 0199", False, False),
    ("30", "600 555 0198", True, False), ("", "6005550199", True, False),
    ("30", "", True, False), ("30", "600 555 0199 ext 2", True, False),
    ("3", "06005550199", True, False), ("306", "005550199", True, False),
])
def test_the_number_is_right_only_under_its_own_code(code, shown, seen, right):
    assert phone.under_code(code, shown, GREEK, seen) is right


def test_a_national_form_with_its_zero_is_the_same_number():
    assert phone.under_code("33", "01 99 00 12 34", "+33 1 99 00 12 34")
    assert phone.under_code("33", "199001234", "+33199001234")
    assert phone.under_code("33", "199001234", "+33 (0)1 99 00 12 34")
    assert not phone.under_code("33", "0199001234", "+33 1 99 00 12 35")
    assert not phone.under_code("1876", "5550143", "+1 876 555 0143")  # no country's code
    assert phone.under_code("33", "0199001234", "01 99 00 12 34") is None  # no country stored


def test_what_the_owner_reads_names_the_code_and_the_number():
    assert agent.check_this_field("Phone", phone.wrong_country("33", GREEK)) == (
        'the field "Phone" (the page shows the country code +33 beside this field, and the '
        f"stored number is {GREEK}: choose the country of the number and check the field)")
    assert "several country codes" in phone.wrong_country("", GREEK)
    assert "has no country code" in phone.no_country("33", "01 99 00 12 34")
