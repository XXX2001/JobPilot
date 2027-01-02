"""A phone field beside a dialling code: the number is right only under its own country.

The widget is rebuilt without its library: a button that shows the code, a dialog with a search
field and a list of countries, and a field that keeps digits only. The numbers are invented.
"""

import json

import pytest

from backend.applier.harness import controls, phone
from backend.applier.harness.form_model import Fact
from backend.applier.harness.snapshot import observe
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


def workday(country="fr", *, entries=COUNTRIES, chosen=None, option_in_pill=True):
    """Workday's country-phone-code multiselect, as captured live on a Workday form.

    The field is a search ``<input>`` (``enterkeyhint=search``, placeholder "Search", no role
    and no accessible name that speaks of a phone or a country). The chosen country stands in a
    ``<ul role=listbox aria-label="items selected">`` beside it and in an ``aria-hidden``
    ``promptAriaInstruction``, and the list of countries opens lazily when the box gets the
    focus. The national number and the extension are fields of their own in the same group.

    Live (ALS, LFB): the selected pill is ``<li role="presentation" data-automation-id=
    "menuItem">`` holding an inner ``[role=option]`` whose text is the country; ``picker()``
    reads the dial code from that descendant. ``option_in_pill=False`` drops the inner
    ``[role=option]`` to pin that dependency. ``chosen`` shows a value that is no country.
    """
    name, code = next((n, c) for iso, n, c in COUNTRIES if iso == country)
    shown = chosen if chosen is not None else f"{name} (+{code})"
    pill = (f'<div role="option" aria-selected="true" data-automation-label="{shown}"'
            f">{shown}</div>" if option_in_pill else
            f'<div data-automation-id="menuItem-label">{shown}</div>')
    options = "".join(
        f'<li role="option" id="promptOption-{iso}" aria-selected="false" '
        f'data-automation-id="promptOption" data-automation-label="{label} (+{dial})">'
        # Each row holds a radio button of its own, also on the live page (2027-01-02).
        f'<input type="radio" data-automation-id="radioBtn" tabindex="-1">'
        f"<div>{label} (+{dial})</div></li>"
        for iso, label, dial in entries)
    opts_js = options.replace("\\", "\\\\").replace("'", "\\'")
    return f"""
<div data-automation-id="multiSelectContainer" data-uxi-widget-type="multiselect" id="cc">
  <div data-automation-id="multiselectInputContainer">
    <div data-automation-hiddensearch="false">
      <input enterkeyhint="search" placeholder="Search" aria-invalid="false"
             aria-describedby="ccinstr" aria-disabled="false" aria-required="true"
             autocomplete="off" tabindex="0" data-uxi-widget-type="selectinput"
             id="phoneNumber--countryPhoneCode" value=""
             onfocus="open_dd()" onclick="open_dd()">
      <div data-automation-id="promptSelectionLabel"></div>
      <div id="ccinstr" aria-hidden="true" data-automation-id="promptAriaInstruction"
           >1 item selected, {shown}</div>
    </div>
    <div><ul role="listbox" data-automation-id="selectedItemList" aria-label="items selected">
      <li role="presentation" data-automation-id="menuItem"
          data-uxi-widget-type="selectinputlistitem" id="sel">{pill}<button type="button"
          tabindex="-1" aria-label="Delete {shown}"><svg aria-hidden="true" width="12"
          height="12"></svg></button></li></ul></div>
  </div>
</div>
<input type="tel" aria-label="Phone" id="phoneNumber--phoneNumber" autocomplete="tel">
<input name="extension" aria-label="Extension" id="phoneNumber--extension">
<script>
  function open_dd() {{
    if (document.getElementById('dd')) return;
    const dd = document.createElement('ul');
    dd.id = 'dd'; dd.setAttribute('role', 'listbox');
    dd.setAttribute('aria-label', 'Country Phone Code');
    dd.style.cssText = 'max-height:120px;overflow:auto;position:absolute;background:#fff';
    dd.innerHTML = '{opts_js}';
    dd.addEventListener('click', ev => {{
      const li = ev.target.closest('li'); if (!li) return;
      pick(li.getAttribute('data-automation-label'));
    }});
    document.getElementById('cc').appendChild(dd);
  }}
  function pick(text) {{
    document.getElementById('sel').firstElementChild.textContent = text;
    document.getElementById('sel').querySelector('button')
        .setAttribute('aria-label', 'Delete ' + text);
    document.getElementById('ccinstr').textContent = '1 item selected, ' + text;
    const dd = document.getElementById('dd'); if (dd) dd.remove();
  }}
</script>"""


async def wd_state(tab):
    """The national number, and the country the Workday box shows as chosen."""
    return await tab.evaluate("""() => [document.querySelector('input[type=tel]').value,
        document.getElementById('ccinstr').textContent]""")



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


async def test_a_plain_button_with_a_code_opens_the_list_of_the_page(page):  # noqa: F811
    """Seen 2027-01-01: "+33 keyboard_arrow_down", no word of a list, and the list in a layer."""
    entries = "".join(f'<div role=option data-iso={iso}>{label} +{dial}</div>'
                      for iso, label, dial in COUNTRIES)
    await content(page, (
        "<div><button type=button id=code onclick='layer.hidden=false'><span>+33</span>"
        "<i>keyboard_arrow_down</i></button><input type=tel aria-label=Phone required></div>"
        + SEND + f"<div id=layer hidden onclick=\"code.firstChild.textContent = '+' + "
        f"event.target.textContent.split('+')[1]; layer.hidden = true\">{entries}</div>"))
    await run(page, [*TYPE, *TYPE], facts=FACTS)
    assert await page.locator("#code span").inner_text() == "+30"
    assert await page.locator("input[type=tel]").input_value() == "6005550199"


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


# ── Workday's country-phone-code combobox ───────────────────────


async def test_workday_under_another_country_the_right_one_is_chosen_first(page):  # noqa: F811
    """The box names the field only "Search", yet the number's country is chosen all the same."""
    await content(page, workday("fr") + SEND)
    result = await run(page, [*TYPE, *TYPE], facts=FACTS)
    assert await wd_state(page) == ["6005550199", "1 item selected, Greece (+30)"]
    assert result.report.ready, result.report


async def test_workday_under_its_own_country_the_number_is_typed_as_dialled(page):  # noqa: F811
    await content(page, workday("gr") + SEND)
    result = await run(page, TYPE, facts=FACTS)
    assert await wd_state(page) == ["6005550199", "1 item selected, Greece (+30)"]
    assert result.report.ready, result.report


async def test_workday_country_that_cannot_be_chosen_holds_the_field(page):  # noqa: F811
    """No Greek entry to choose: the number is never typed under +33, and the field holds."""
    entries = [entry for entry in COUNTRIES if entry[0] != "gr"]
    await content(page, workday("fr", entries=entries) + SEND)
    result = await run(page, TYPE, facts=FACTS)
    number, shown = await wd_state(page)
    assert number == "" and shown == "1 item selected, France (+33)"
    assert not result.report.ready and result.interrupted == ["Phone"]
    assert "the page shows the country code +33 beside this field" in told(result)
    assert f"the stored number is {GREEK}" in told(result)


async def _phone_node(page):  # noqa: F811
    await observe(page)
    return await page.evaluate(
        "() => { for (const [id, e] of window.__jobpilotHarness.nodes) "
        "if (e.id === 'phoneNumber--phoneNumber') return id; }")


@pytest.mark.parametrize("chosen", ["Full-time", "Remote +5", "+3 months", "+5 years"])
async def test_workday_search_box_with_no_dial_code_is_no_country_box(page, chosen):  # noqa: F811
    """A Workday-shaped multiselect whose chosen value is no dialling code (a plain search box,
    or a stray "+N" such as "Remote +5") is not read as a country picker beside a phone number,
    so a field that filled before the fix is never misread into a spurious hold."""
    await content(page, workday("fr", chosen=chosen) + SEND)
    assert await phone.code_beside(page.main_frame, await _phone_node(page)) is None


async def test_workday_pill_needs_the_inner_role_option_to_be_read(page):  # noqa: F811
    """The dial code is read from the ``[role=option]`` inside the live selected pill
    (``<li role=presentation>``). Present, the code is seen; absent, detection is a no-op."""
    await content(page, workday("fr") + SEND)
    assert await phone.code_beside(page.main_frame, await _phone_node(page)) == ("33", True)
    await content(page, workday("fr", option_in_pill=False) + SEND)
    assert await phone.code_beside(page.main_frame, await _phone_node(page)) is None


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
    assert controls.check_this_field("Phone", phone.wrong_country("33", GREEK)) == (
        'the field "Phone" (the page shows the country code +33 beside this field, and the '
        f"stored number is {GREEK}: choose the country of the number and check the field)")
    assert "several country codes" in phone.wrong_country("", GREEK)
    assert "has no country code" in phone.no_country("33", "01 99 00 12 34")


@pytest.mark.parametrize("country", ["fr", "gr"])
async def test_selected_country_over_the_input_is_read_without_pressing_delete(page, country):
    # Reuse the previously captured markup. Only the overlap is simulated.
    await content(page, workday(country) + SEND)
    await page.add_style_tag(content="""
        #cc {position:relative;height:45px}
        #cc input, #sel {position:absolute;left:0;top:0;width:220px;height:30px}
        #sel {display:flex;background:white}
        #sel button {flex:1}
        #dd {top:38px}
    """)
    await page.evaluate("""() => {
        window.removals=0;
        document.querySelector('#sel').onclick=()=>removals++;
    }""")
    result = await run(page, models=[Patient()], facts=FACTS, unattended=True)
    assert await page.evaluate("removals") == 0
    assert await wd_state(page) == ["6005550199", "1 item selected, Greece (+30)"]
    assert result.report.ready, result.report


async def test_an_unrelated_cover_is_not_bypassed_to_open_a_phone_list(page):
    await content(page, workday() + SEND)
    await page.add_style_tag(content="""
        #cc {position:relative}
        #cc:after {content:"";position:absolute;inset:0;background:white}
    """)
    result = await run(page, TYPE, facts=FACTS)
    assert await page.locator("#dd").count() == 0
    assert (await wd_state(page))[0] == "" and not result.report.ready
