"""What held the first real form that autopilot filled, and what must still hold a form.

The page is rebuilt here with invented data: share buttons under a heading, a pay range beside an
icon, a banner drawn by the style sheet, and a phone widget that sets its country by itself.
"""

import pytest

from backend.applier.harness import runner
from backend.applier.harness import unattended as u
from backend.applier.harness.form_model import Fact
from backend.applier.harness.snapshot import observe
from tests.test_autopilot_send import FILL, NAME, STEPS, auto, form  # noqa: F401
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
from tests.test_phone_code import COUNTRIES as COUNTRIES_BY_CODE
from tests.test_phone_code import GREEK
from tests.test_phone_code import widget as code_widget

pytestmark = pytest.mark.asyncio(loop_scope="module")

GIF = "data:image/gif;base64,R0lGODlhAQABAAAAACw="
ICON = '<svg width=16 height=16><path d="M0 0h16v16z"/></svg>'
PHONE = "+49 30 23125 123"
FACTS = [Fact("phone", "Phone", PHONE)]

WIDE = "width:512px;height:381px"
DRAWN = f"background-image:url({GIF})"
BANNER = f'<div style="{WIDE};{DRAWN}"></div>'
SHARE = "<div><p>Partager sur<!-- --> :</p><div>" + "".join(
    f'<button type=button aria-label="{name}"><span>{ICON}</span></button>'
    for name in ("Share on X", "Share on Facebook", "Share on LinkedIn", "Share by email")
) + "</div></div><h1>Technicienne d'analyses – contrôle des eaux F/H</h1>"
PAY = f"<ul><li><span>{ICON}</span><p>25000€<!-- -->-<!-- --> 35000€</p></li></ul>"
LETTER = ('<textarea aria-label="Message" placeholder="Ajouter une lettre de motivation et toutes '
          'les informations que vous souhaitez partager"></textarea>')
COUNTRIES = dict(ZZ="International", DE="Germany", FR="France", GR="Greece")
BY_NUMBER = "this.value.startsWith(`+49`) ? `DE` : `ZZ`"


def widget(chosen=BY_NUMBER, *, name="Phone number country", options=COUNTRIES, more="",
           attributes=""):
    """The phone field of react-phone-number-input: an unseen list over a flag, set by typing."""
    listed = "".join(
        f'<option value="{value}">{label}</option>' for value, label in options.items())
    return (
        '<div class="PhoneInput"><div class="PhoneInputCountry">'
        f'<select aria-label="{name}" style="position:absolute;opacity:0;width:34px;height:40px">'
        f'{listed}</select><div aria-hidden="true" style="width:34px;height:40px"></div></div>'
        f'<input type="tel" aria-label="Phone" {attributes} oninput="this.parentElement'
        f'.querySelector(`select`).value = {chosen}">{more}</div>')


def real(*parts, banner=BANNER, head=SHARE + PAY):
    return f"<header><div></div>{banner}</header><section>{head}</section>" + form(NAME, *parts)


TYPE_PHONE = [*FILL, ("TYPE_TEXT", "Phone", "answer_1")]


# ── The whole page, through the queue ─────────────────────────────────────────


async def test_the_real_page_is_sent(auto):  # noqa: F811
    application, request = await auto.run(
        real(widget(), LETTER), TYPE_PHONE, facts=[("Phone", PHONE)])
    assert auto.clicks == 1, request.reason
    assert application.status == "applied"


@pytest.mark.parametrize("html, reason", [
    # The country is not that of the number.
    (real(widget("`GR`")), "check what the page filled in: Phone number country"),
    # The list says something else than a country of the phone.
    (real(widget(name="Country of the newsletter")), "check what the page filled in"),
    # More than the two of them in the box.
    (real(widget(more="<button type=button>Call me</button>")), "check what the page filled in"),
    # A banner where the form stands, or one that is a link.
    (form(NAME, BANNER, widget()), "a picture on the page has no text description"),
    (real(widget(), banner=f'<a href="/terms">{BANNER}</a>'), "a picture on the page has no text"),
    (real(widget(), banner=f'<img width=512 height=381 src="{GIF}">'), "a picture on the page"),
    # A share that gives something away, an amount alone, and a fee as a range.
    (real(widget(), head="<p>Share on:</p><p>the sites of our partners</p>"),
     "read this on the page"),
    (real(widget(), head=f"<ul><li>{ICON}<p>25000€</p></li></ul>"), "read this on the page"),
    (real(widget(), head=f"<ul><li>{ICON}<p>25€ - 35€</p></li></ul>"), "read this on the page"),
    (real(widget(), LETTER.replace("partager", "partager avec nos partenaires")),
     "read this on the page"),
])
async def test_what_looks_like_it_still_goes_to_the_owner(auto, html, reason):  # noqa: F811
    application, request = await auto.run(html, TYPE_PHONE, facts=[("Phone", PHONE)])
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert reason in request.reason


async def test_a_number_without_its_country_proves_no_country(auto):  # noqa: F811
    _, request = await auto.run(
        real(widget("`DE`")), TYPE_PHONE, facts=[("Phone", "030 23125 123")])
    assert auto.clicks == 0
    assert "check what the page filled in: Phone number country" in request.reason


@pytest.mark.parametrize("chosen, sent", [(BY_NUMBER, 1), ("`GR`", 0)])
async def test_the_country_of_a_step_that_is_gone_is_judged_as_last_seen(auto, chosen, sent):  # noqa: F811
    steps = [*TYPE_PHONE, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_2")]
    html = STEPS.replace("<button type=button", widget(chosen) + "<button type=button")
    _, request = await auto.run(
        html, steps, facts=[("Phone", PHONE), ("Notice period", "2 months")])
    assert auto.clicks == sent, request.reason
    if not sent:
        assert "check what the page filled in: Phone number country" in request.reason


# ── A phone field beside a dialling code ──────────────────────────────────────


@pytest.mark.parametrize("country, presses", [("gr", 1), ("fr", 2)])
async def test_a_number_under_its_own_code_is_sent(auto, country, presses):  # noqa: F811
    """Under another country, JobPilot first chooses the country of the number in the list."""
    application, request = await auto.run(
        form(NAME, code_widget(country)), [*FILL, *TYPE_PHONE[1:] * presses],
        facts=[("Phone", GREEK)])
    assert auto.clicks == 1 and application.status == "applied", request.reason


async def test_a_number_under_another_code_is_never_sent(auto):  # noqa: F811
    listed = [entry for entry in COUNTRIES_BY_CODE if entry[0] != "gr"]
    application, request = await auto.run(
        form(NAME, code_widget("fr", entries=listed)), TYPE_PHONE, facts=[("Phone", GREEK)])
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert "the page shows the country code +33 beside this field" in request.reason
    assert f"the stored number is {GREEK}" in request.reason


async def test_a_code_that_changes_before_the_click_stops_the_send(auto, monkeypatch):  # noqa: F811
    left = runner._left_to_owner

    async def changed(*args):
        reasons = await left(*args)
        await auto.tab.page.evaluate(
            "document.querySelector('.iti__selected-dial-code').textContent = '+33'")
        return reasons

    monkeypatch.setattr(runner, "_left_to_owner", changed)
    application, request = await auto.run(
        form(NAME, code_widget("gr")), TYPE_PHONE, facts=[("Phone", GREEK)])
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert 'Check the field "Phone": the page shows the country code +33' in request.reason


# ── The page reader alone ─────────────────────────────────────────────────────


async def read(tab, html, typed=PHONE, facts=FACTS):  # noqa: F811
    """The page as it is read after JobPilot typed a number into its phone field."""
    await tab.page.set_content(html)
    await observe(tab.page)
    if typed:
        await tab.page.evaluate("""value => {
            const field = document.querySelector('input[type=tel]');
            window.__jobpilotHarness.touched.add(field);
            field.value = value;
            field.dispatchEvent(new Event('input', {bubbles: true}));
        }""", typed)
    return await u.read_page(tab.page, facts)


def held(found):
    return [*found.unlisted, *u.unproven_countries(found.countries)]


async def test_the_country_of_the_number_jobpilot_typed_is_no_value_of_the_site(tab):  # noqa: F811
    found = await read(tab, real(widget(), LETTER))
    assert held(found) == [] and found.pictures == []
    assert list(found.countries.values()) == [("Phone number country", True)]
    # Without the stored number nothing proves it.
    assert held(await read(tab, real(widget()), facts=())) == ["Phone number country"]


@pytest.mark.parametrize("html, typed", [
    (widget("`GR`"), PHONE),  # another country than the number's
    (widget("`ZZ`"), PHONE),  # no country
    (widget(), ""),  # nobody typed the number
    (widget("`DE`"), "+49 30 23125 124"),  # another number than the stored one
    (widget("`DE`"), "030 23125 124"),
    (widget("`DE`"), PHONE + " ext. 9"),
    (widget(name="Newsletter country"), PHONE),
    (widget(name="Country of residence"), PHONE),
    (widget(name="Preferred language"), PHONE),
    (widget(name="I agree to be called in"), PHONE),
    (widget(name=""), PHONE),  # a list without a name
    # Other lists beside a phone field.
    (widget("`mobile`", name="Phone type", options=dict(home="Home", mobile="Mobile")), PHONE),
    (widget("`yes`", name="Phone", options=dict(no="No", yes="Call me about offers")), PHONE),
    (widget("`49`", options={"1": "United States", "49": "Germany"}), PHONE),  # a row number
    (widget("`DEU`", options=dict(DEU="Germany")), PHONE),
    (widget("`+33`", options={"+33": "France (+33)", "+49": "Germany (+49)"}), PHONE),
    (widget("`7`", options={"7": "Germany (+49) or Austria (+43)"}), PHONE),
    (widget("`DE`", options=dict(DE="Germany, and send me the newsletter")), PHONE),
    (widget("`DE`", options=dict(DE="Austria (+43)")), PHONE),
    # More than a list and a phone field in the box.
    (widget(more="<input aria-label=Extension>"), PHONE),
    (widget(more="<button type=button>Verify</button>"), PHONE),
    (widget(more="<label><input type=checkbox checked> Call me</label>"), PHONE),
    (widget(more="<input type=tel aria-label='Second phone'>"), PHONE),
    (widget(more="<select aria-label=Type><option>Mobile</option></select>"), PHONE),
    (widget(more="<div role=checkbox aria-checked=true>WhatsApp</div>"), PHONE),
    # A phone field that nobody can type in, and a list with several values.
    (widget(attributes="readonly"), PHONE),
    (widget(attributes="disabled"), PHONE),
    (widget().replace("<select ", "<select multiple "), PHONE),
    # The list is not in the box of the phone field.
    ("<div><div><div><div>" + widget().replace(
        '<input type="tel"', '</div></div></div></div><input type="tel"'), PHONE),
    ("<label>Phone <input type=tel></label><label style='position:absolute;left:-9999px'>"
     "Country <select><option value=DE selected>Germany</option></select></label>", PHONE),
])
async def test_any_other_list_by_a_phone_field_is_a_value_of_the_site(tab, html, typed):  # noqa: F811
    assert held(await read(tab, form(NAME, html), typed))


@pytest.mark.parametrize("html, typed, stored", [
    (widget(), PHONE, PHONE),
    (widget(), "+493023125123", PHONE), (widget(), PHONE, "+493023125123"),
    (widget(), PHONE, "0049 30 23125 123"),
    (widget("`DE`"), "030 23125 123", PHONE),  # the widget shows the number as it is dialled there
    (widget("`de`", options=dict(de="Deutschland")), PHONE, PHONE),
    (widget(name="Pays"), PHONE, PHONE), (widget(name="Land der Telefonnummer"), PHONE, PHONE),
    (widget(name="Indicatif du pays"), PHONE, PHONE),
    (widget("`+49`", options={"+33": "France (+33)", "+49": "Germany (+49)"}), PHONE, PHONE),
    (widget("`7`", options={"3": "France (+33)", "7": "Germany (+49)"}), PHONE, PHONE),
    (widget("`US`", options=dict(US="United States", CA="Canada")), "+1 202 555 0143",
     "+1 202-555-0143"),
])
async def test_the_ways_a_widget_shows_the_country(tab, html, typed, stored):  # noqa: F811
    found = await read(tab, form(NAME, html), typed, [Fact("phone", "Phone", stored)])
    assert held(found) == [] and len(found.countries) == 1


async def test_a_number_of_canada_does_not_prove_the_united_states(tab):  # noqa: F811
    html = form(NAME, widget("`US`", options=dict(US="United States", CA="Canada")))
    assert held(await read(tab, html, "+1 613 555 0143", [Fact("phone", "Phone", "+16135550143")]))


@pytest.mark.parametrize("banner", [
    BANNER,
    f'<div style="{WIDE};content:url({GIF})"></div>',
    f'<style>#b::before{{content:"";display:block;{WIDE};{DRAWN}}}</style><div id=b></div>',
    f'<section><div><div style="{WIDE};{DRAWN}"><span></span></div></div></section>',
])
async def test_a_banner_of_the_style_sheet_above_the_form_is_decoration(tab, banner):  # noqa: F811
    found = await read(tab, f"<header>{banner}</header>" + form(NAME), "")
    assert found.pictures == []


AFTER = f'<style>#m::after{{content:"";display:block;{WIDE};{DRAWN}}}</style>'


@pytest.mark.parametrize("html", [
    # Where the form stands, or after its first field.
    form(BANNER, NAME), form(NAME, BANNER), form(NAME) + BANNER, form(NAME, more=BANNER),
    f"<fieldset><legend>Application</legend>{BANNER}</fieldset>" + form(NAME),
    f"<div role=dialog>{BANNER}</div>" + form(NAME),
    f"<dialog open>{BANNER}</dialog>" + form(NAME),
    f"<div role=form>{BANNER}</div>" + form(NAME),
    f"<label>Search <input type=search></label>{BANNER}" + form(NAME),
    f"<select aria-label=Language><option>English</option></select>{BANNER}" + form(NAME),
    f"<div contenteditable aria-label=Note></div>{BANNER}" + form(NAME),
    f"<div role=textbox aria-label=Note></div>{BANNER}" + form(NAME),
    f"<input style='opacity:0' aria-label=Trap>{BANNER}" + form(NAME),
    f'<iframe srcdoc="<input>"></iframe>{BANNER}' + form(NAME),
    f"{AFTER}<main id=m>{form(NAME)}</main>",  # drawn after the form that its box holds
    BANNER,  # no field at all: nothing says that a form follows
    BANNER + "<p>Thank you for applying!</p>",
    # Something to press, or the words of a field.
    f'<a href="/terms">{BANNER}</a>' + form(NAME),
    f"<button type=button>{BANNER}</button>" + form(NAME),
    f"<div role=button tabindex=0>{BANNER}</div>" + form(NAME),
    f"<div role=link>{BANNER}</div>" + form(NAME),
    f"<label for=first>{BANNER}</label>" + form(NAME.replace("<input ", "<input id=first ")),
    f"<details open><summary>{BANNER}</summary></details>" + form(NAME),
    f'<div onclick="location.hash=`terms`">{BANNER}</div>' + form(NAME),
    f"<div tabindex=0>{BANNER}</div>" + form(NAME),
    # A box that floats over the page.
    f'<div style="position:fixed;top:0;left:0">{BANNER}</div>' + form(NAME),
    f'<div style="position:sticky;top:0">{BANNER}</div>' + form(NAME),
    BANNER.replace("width", "position:fixed;bottom:0;width", 1) + form(NAME),
    BANNER.replace("width", "position:absolute;top:300px;width", 1) + form(NAME),
    # A picture of the page itself, not of its style sheet.
    f'<img width=512 height=381 src="{GIF}">' + form(NAME),
    f'<img alt="" width=512 height=381 src="{GIF}">' + form(NAME),
    "<canvas width=512 height=381></canvas>" + form(NAME),
    "<svg width=512 height=381><rect width=512 height=381 /></svg>" + form(NAME),
    f'<video width=512 height=381 poster="{GIF}"></video>' + form(NAME),
    f'<div role=img style="{WIDE};{DRAWN}"></div>' + form(NAME),
    f'<div id=h></div><script>h.attachShadow({{mode:"open"}}).innerHTML=`{BANNER}`</script>'
    + form(NAME),
])
async def test_any_other_picture_without_a_description_holds(tab, html):  # noqa: F811
    assert (await read(tab, html, "")).pictures


# ── The words ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text", [
    "Share on X", "Share on Facebook", "Share on LinkedIn", "Share by email", "Share via WhatsApp",
    "Share this job on LinkedIn", "Partager sur Facebook", "Partager par e-mail",
    "Partager cette offre sur LinkedIn", "Partager par courriel", "Auf LinkedIn teilen",
    "Per E-Mail teilen", "Teilen auf Xing", "Diese Stelle auf Facebook teilen",
    "Share by e\u2011mail",
    # The heading over the buttons, which runs into the next line.
    "Partager sur :\nTechnicienne d'analyses – contrôle des eaux F/H",
    "Share on:\nLaboratory technician, water analysis", "Teilen auf:\nLabortechniker (m/w/d)",
    "Partager sur :\n\nFacebook", "Share via:",
    # What the applicant chooses to tell the reader of the form.
    "Ajouter une lettre de motivation et toutes les informations que vous souhaitez partager",
    "Add a cover letter or anything else you want to share.",
    "Tell us about any other information you would like to share with us.",
    "Fügen Sie ein Anschreiben oder andere Informationen hinzu, die Sie teilen möchten.",
    "Tout ce que vous voulez partager avec nous",
    # A pay range that stands alone.
    "25000€- 35000€", "25 000 € – 35 000 €", "€25,000 - €35,000", "25k€ - 35k€", "25-35 K€",
    "45.000 € – 55.000 € brutto pro Jahr", "£30,000 to £40,000 per year",
    "2 000 € - 2 500 € brut / mois", "De 25 000 à 35 000 €", "25000 EUR - 35000 EUR",
    "$90,000.00 - $110,000.00", "25000€ - 35000€\npar an", "CHF 80'000 - 95'000",
    "Zwischen 45.000 und 55.000 Euro",
])
def test_these_words_bind_nobody(text):
    assert u.accepted_by_sending([text]) == [] and u.conditions([text]) == []


@pytest.mark.parametrize("text", [
    # Sharing that gives something away.
    "Share your data with our partners", "Share on: the sites of our partners",
    "Partager sur : nos sites partenaires", "Share on Facebook and receive our offers",
    "Your application is shared on LinkedIn", "We share your CV on LinkedIn",
    "Share by email with recruiters", "Share on all job boards", "Share with Facebook",
    "Share my profile on LinkedIn with recruiters", "Partager avec nos partenaires",
    "Partager mon CV sur LinkedIn", "Vos données sont partagées sur Facebook",
    "Teilen Sie Ihre Daten mit Dritten", "Ihre Daten werden auf LinkedIn geteilt",
    "Share on:\nFacebook. Your data is shared with advertisers.",
    "Partager sur :\nFacebook et recevoir nos offres", "Share: my data with everyone",
    "Share on\nour talent community", "I agree to share on LinkedIn", "Share on X: you agree",
    "Share by SMS", "Share on Facebook to enter the prize draw for 500 €",
    "Auf Facebook teilen und Newsletter erhalten", "Teilen auf: allen Partnerseiten",
    # The sharing is not the applicant's own, or goes further than the reader of the form.
    "Les informations que vous souhaitez partager avec nos partenaires",
    "Any information you wish to share with recruiters",
    "Any information you wish to share with the Example group companies",
    "The information you agree to share", "The information we wish to share",
    "Information you want to share is published on your profile",
    "Informationen, die wir teilen möchten", "Information you share is sold",
    "Alle Informationen, die Sie mit unseren Partnern teilen möchten",
    "Tick here if you wish to share", "You wish to share your profile with employers",
    "Les informations que vous acceptez de partager",
    "Information you want to share\nwith third parties",
    # An amount that is no pay range alone.
    "25000€", "Fee: 25€ - 35€", "25€ - 35€", "250 € – 350 €", "9 € – 19 € per month",
    "25000€ - 35000€ deposit", "Frais : 2000€ - 3000€", "35000€ - 25000€",
    "25000€ - 35000€ - 45000€", "2000€ - 3000€\nfrais d'inscription", "12 € - 15 € / hour",
    "25000€ - 35000€ to pay", "Application fee 25000€ - 35000€", "25000€ + 35000€",
    "25000€ - 35000€ per application", "0€ - 35000€", "1000€ - 900000€",
    "25000€ - 35000 points", "999 € - 1 500 €", "25,5 € - 35,5 €", "Kosten: 1.000 € – 2.000 €",
    "25000€ - 35000€ je Bewerbung", "1000€ - 2000€ de frais", "2.500 € - 3.500 € Kaution",
])
def test_these_words_still_hold_the_form(text):
    assert u.accepted_by_sending([text])
    assert u.conditions([text])


@pytest.mark.parametrize("name, value, label, shown, stored, proven", [
    ("Phone number country", "DE", "Germany", PHONE, PHONE, True),
    ("phoneCountry", "DE", "Germany", PHONE, PHONE, True),
    ("phone_country_code", "+49", "+49", "030 23125 123", PHONE, True),
    ("Phone number country", "DE", "Germany", PHONE, "030 23125 123", False),
    ("Phone number country", "DE", "Germany", "", PHONE, False),
    ("Phone number country", "", "", PHONE, PHONE, False),
    ("Phone number country", "DE", "Germany", PHONE + " or +33 1 99 00 12 34", PHONE, False),
    ("Phone number country", "DE", "Germany " * 20, PHONE, PHONE, False),
    ("Phone number country", "AT", "Austria (+49)", PHONE, PHONE, False),
    ("Phone number country", "x", "+49 or +43", PHONE, PHONE, False),
    ("Phone number country", "DE", "Germany", PHONE, "not a number", False),
    ("Phone number country", "DE", "Germany", PHONE, "+49", False),
    ("a hidden field", "DE", "Germany", PHONE, PHONE, False),
    ("Marketing country", "DE", "Germany", PHONE, PHONE, False),
])
def test_the_country_is_proven_by_the_stored_number_only(name, value, label, shown, stored, proven):
    fact = Fact("phone", "Phone", stored)
    assert u.country_of_phone(name, value, label, shown, [fact]) is proven
    assert not u.country_of_phone(name, value, label, shown, [])
