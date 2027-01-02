"""One-click profile widgets. Reconstructed from the public atsfill SmartRecruiters
adapter notes and the failure trace. All events and values here are local.
"""

import pytest

from backend.applier import answers
from backend.applier.harness import pace, phone
from backend.applier.harness.form_model import Fact
from backend.applier.harness.snapshot import observe
from tests.test_autopilot_send import FILL, NAME, auto, form  # noqa: F401
from tests.test_harness_facts import SEND, browser, content, page, run, short_handoffs  # noqa: F401
from tests.test_harness_runner import offline, tab  # noqa: F401
from tests.test_phone_code import FACTS, GREEK

pytestmark = pytest.mark.asyncio(loop_scope="module")

PHONE = r"""
<spl-phone-field value='{"country":"FR"}'>
  <spl-select><span>+33</span>
    <spl-select-option><span>+33</span></spl-select-option>
    <spl-select-option><span>+30</span></spl-select-option>
  </spl-select>
  <spl-input></spl-input>
</spl-phone-field>
<script>
const host = document.querySelector('spl-phone-field');
const root = host.querySelector('spl-input').attachShadow({mode:'open'});
root.innerHTML = '<input required type="tel" aria-label="Numéro de téléphone">';
const tel = root.querySelector('input');
tel.oninput = () => {
    const number = tel.value.replace(/\s/g,'');
    if (!number.startsWith('+30')) { tel.value = ''; return; }
    tel.value = number.slice(3);
    host.querySelector('span').textContent = '+30';
    host.setAttribute('value',JSON.stringify({country:'GR',value:tel.value,internationalFormat:number}));
};
</script>
"""
TYPE = [("TYPE_TEXT", "Numéro de téléphone", "phone")]


async def test_phone_consumes_the_prefix_and_keeps_the_international_number(page, monkeypatch):
    await content(page, PHONE + SEND)
    monkeypatch.setattr(pace, "pieces", lambda page, text: list(text))
    result = await run(page, TYPE, facts=FACTS, unattended=True)
    assert result.report.ready, result.report
    assert await page.locator("input").input_value() == "6005550199"
    node = next(a["node"] for a in (await observe(page))["actions"] if a["kind"] == "fill")
    assert not await phone.wrong_under(page.main_frame, node, GREEK, "6005550199")
    await page.evaluate("""host.setAttribute('value', '{}')""")
    assert await phone.wrong_under(page.main_frame, node, GREEK, "6005550199")


@pytest.mark.parametrize("change", [
    "country:'FR'", "internationalFormat:'+336005550199'", "value:'6005550198'",
])
async def test_phone_requires_all_three_values_to_agree(page, change):
    await content(page, PHONE.replace("internationalFormat:number", "internationalFormat:number," + change) + SEND)
    result = await run(page, TYPE, facts=FACTS, unattended=True)
    assert not result.report.ready
    assert "Numéro de téléphone" in result.interrupted

CITY = """
<spl-autocomplete label="Ville"><input aria-label="Ville" role="combobox" required>
<div role=listbox></div></spl-autocomplete>
<script>
const city=document.querySelector('spl-autocomplete input'), menu=city.nextElementSibling;
city.oninput=()=>{
    menu.replaceChildren();
    for(const place of ['Paris, Texas, United States','Paris, Île-de-France, France','Other']){
        if(city.value !== 'Paris') continue;
        const row=document.createElement('spl-select-option');
        row.style.display='block';
        row.innerText=place;
        row.onclick=()=>{city.value=window.picked=place;menu.replaceChildren()};
        menu.append(row);
    }
};
city.onblur=()=>{if(!window.picked) city.value=''};
</script>
"""
LOCATION = Fact("profile_location", "location", "Paris, France")
CITY_STEP = [("TYPE_TEXT", "Ville", LOCATION.id)]


@pytest.mark.parametrize("shadow", [False, True])
async def test_city_uses_a_suggestion_in_the_profile_country_and_reads_it_back(page, shadow):
    html = CITY
    if shadow:
        html = html.replace("const city=document.querySelector('spl-autocomplete input')", """
            const host=document.querySelector('spl-autocomplete');
            host.attachShadow({mode:'open'}).append(...host.childNodes);
            const city=host.shadowRoot.querySelector('input')""")
    await content(page, html + SEND)
    result = await run(page, CITY_STEP, facts=[LOCATION], unattended=True)
    assert result.report.ready, result.report
    assert await page.evaluate("window.picked") == "Paris, Île-de-France, France"
    assert next(iter(result.typed.values()))["value"] == await page.locator("input").input_value()


@pytest.mark.parametrize("place", ["Paris, Sud, France", "Paris, Île-de-France, France"])
async def test_two_matching_cities_are_not_resolved_by_order(page, place):
    await content(page, CITY.replace("Paris, Texas, United States", place) + SEND)
    result = await run(page, CITY_STEP, facts=[LOCATION], unattended=True)
    assert not result.report.ready
    assert not await page.evaluate("window.picked")

BANNER = """<div id=banner role=dialog style="position:fixed;inset:0;background:white">
<p>By clicking “Accept All Cookies”, you agree to the storing of cookies on your device
to enhance site navigation and analyze site usage.</p>
<button onclick="window.other=true">Cookies Settings</button>
<button onclick="banner.remove()">Reject All</button>
<button onclick="window.other=true">Accept All Cookies</button></div>"""


@pytest.mark.parametrize("button", ["Reject All", "Cookies Settings"])
async def test_cookie_refusal_uncovers_required_names(page, button):
    await content(page, '<label>Prénom<input required></label>' + SEND)
    await page.evaluate("(html)=>document.body.insertAdjacentHTML('beforeend',html)", BANNER)
    assert (await observe(page))["covered"]
    result = await run(page, [("CLICK", button, "none"), ("TYPE_TEXT", "Prénom", "first")],
                       facts=FACTS, unattended=True)
    assert not await page.evaluate("window.other")
    assert result.report.ready, result.report


def notice(body, extra="", attributes=""):
    return f"""<div><p id=terms>{body}</p>
        <label><input id=accept type=checkbox required {attributes}>J’accepte *</label>{extra}</div>"""


POLICY = '<a href="https://example.org/privacy">Politique de confidentialité</a>'


@pytest.mark.parametrize("markup,allowed", [
    (notice(POLICY), True),
    (notice(POLICY).replace('<label><input', '<input').replace('>J’accepte', '><label for=accept>J’accepte'), True),
    (notice(POLICY.replace("/privacy", "/talent-pool")), False),
    (notice(POLICY.replace("/privacy", "/payment")), False),
    (notice(POLICY).replace('id=terms', 'aria-label="Newsletter" id=terms'), False),
    ("<style>#terms::after {content:'25 €'}</style>" + notice(POLICY), False),
    (notice("Conditions générales d’utilisation", attributes='aria-describedby="terms"'), True),
    (notice(POLICY, "<p>Je souhaite recevoir des offres</p>"), False),
    (notice(POLICY + " et les frais de dossier"), False),
    (notice(POLICY, "<span>25 €</span>"), False),
    (notice(POLICY.replace("<a ", '<a title="Newsletter" ')), False),
    (notice(POLICY, attributes='aria-describedby="missing"'), False),
    (notice("Rejoindre le vivier de talents"), False),
    (notice(""), False),
    (notice(POLICY, attributes='aria-describedby="terms missing"'), False),
    (notice(POLICY.replace('href=', 'aria-label="Talent pool" href=')), False),
    (notice(POLICY).replace(" required", "").replace(" *<", "<"), False),
    (notice(POLICY).replace('id=terms', 'hidden id=terms'), False),
    (notice(POLICY + " et j’atteste que toutes mes réponses sont exactes"), False),
    (notice(POLICY, '<label><input type=checkbox>Je refuse</label>'), False),
    ("<footer>" + POLICY + "</footer>" + notice(""), False),
])
async def test_bare_acceptance_needs_its_own_complete_notice(page, markup, allowed):
    await content(page, markup + SEND)
    result = await run(page, facts=[], unattended=True, accept_terms=True, declare_notices=True)
    assert await page.locator("#accept").is_checked() == allowed, result
    assert bool(result.accepted_terms) == allowed
    if allowed and "href" in markup:
        assert "https://example.org/privacy" in result.accepted_terms[0]


async def test_one_click_form_from_queue_to_receipt(auto, monkeypatch):
    profile = answers._profile_facts

    async def facts(db):
        return [*await profile(db), LOCATION, Fact("profile_phone", "phone", GREEK)]

    monkeypatch.setattr(answers, "_profile_facts", facts)
    html = form(NAME, '<label>Nom<input required></label>', '<label>E-mail<input type=email required></label>',
                '<label>Confirmez votre e-mail<input type=email required></label>', CITY, PHONE, more=BANNER)
    html = html.replace('event.preventDefault();', """event.preventDefault();
        if (window.other || document.querySelector('#banner') || city.value !== window.picked ||
            city.value !== 'Paris, Île-de-France, France' || tel.value !== '6005550199' ||
            JSON.parse(host.getAttribute('value')).country !== 'GR') return;""")
    steps = [("CLICK", "Reject All", "none"), *FILL, ("TYPE_TEXT", "Nom", "profile_last_name"),
             ("TYPE_TEXT", "E-mail", "profile_email"), ("TYPE_TEXT", "Confirmez votre e-mail", "profile_email"),
             *CITY_STEP, ("TYPE_TEXT", "Numéro de téléphone", "profile_phone")]
    application, request = await auto.run(html, steps)
    assert application.status == "applied" and auto.clicks == 1, request.reason


@pytest.mark.parametrize("text,allowed", [(POLICY, True), (POLICY + " et les frais de dossier", False)])
async def test_queue_accepts_only_the_bound_notice(auto, text, allowed):
    application, request = await auto.run(form(NAME, notice(text)), accept_terms=True)
    assert auto.clicks == int(allowed), request.reason
    assert bool(application.accepted_terms) == allowed


async def test_visible_calling_code_must_agree_even_when_the_widget_data_looks_right(page):
    await content(page, PHONE.replace("textContent = '+30'", "textContent = 'France (+33)'") + SEND)
    result = await run(page, TYPE, facts=FACTS, unattended=True)
    assert not result.report.ready and "Numéro de téléphone" in result.interrupted


async def test_city_reset_after_another_answer_blocks_next(page):
    await content(page, CITY + """<label>First name<input oninput="city.value='Other'"></label>
        <button type=button onclick="window.advanced=true">Next</button><p>Step 1 of 2</p>""")
    steps = [*CITY_STEP, ("TYPE_TEXT", "First name", "first"), ("CLICK", "Next", "none")]
    result = await run(page, steps, facts=[LOCATION, *FACTS], unattended=True, handoff_s=0.3)
    assert not await page.evaluate("window.advanced")
    assert "Ville" in result.interrupted


async def test_dismissing_cookies_keeps_the_other_terms_of_the_step(auto):
    extra = '<p>By applying you join our talent pool.</p>'
    html = form(NAME, more=extra + BANNER.replace('banner.remove()', 'banner.previousElementSibling.remove();banner.remove()'))
    application, request = await auto.run(html, [("CLICK", "Reject All", "none"), *FILL], accept_terms=True)
    assert auto.clicks == 0 and "talent pool" in request.reason, (application.status, request.reason)


@pytest.mark.parametrize("cleared", [True, False])
async def test_an_ambiguous_optional_city_can_only_be_left_empty(page, cleared):
    html = CITY.replace("Paris, Texas, United States", "Paris, Sud, France").replace(" required", "")
    if cleared:
        html = html.replace("city.value=''", "city.value='';menu.replaceChildren()")
    await content(page, html + NAME + SEND)
    steps = [*CITY_STEP, ("TYPE_TEXT", "First name", "first")]
    result = await run(page, steps, facts=[LOCATION, *FACTS], unattended=True)
    assert not await page.evaluate("window.picked")
    assert result.report.ready == cleared, result.report


async def test_required_notice_beside_a_separate_optional_offer(auto):
    offer = """<div><label><input id="pool" type=checkbox>Consider me for future opportunities</label></div>"""
    html = form(NAME, offer, notice(POLICY)).replace(
        "event.preventDefault();", "event.preventDefault(); if(pool.checked || !accept.checked) return;")
    application, request = await auto.run(html, FILL * 2, accept_terms=True, verify_forms=True, declare_notices=True)
    assert auto.clicks == 1 and application.status == "applied", request.reason
    assert len(application.accepted_terms) == 1 and "confidentialité" in application.accepted_terms[0]


POSTING = """<h1>Technicien</h1><p>CDI</p><p class="salary">28650€</p>
<h3>Contrôles :</h3><p>· Participer aux essais pour garantir l'exactitude des résultats.</p>
<h3>Logistique :</h3><p>· Suivre l'approvisionnement et les stocks de consommables.</p>
<h3>Démarche qualité</h3><p>Préparer les instruments.</p>"""


@pytest.mark.parametrize("extra", [
    "",
    "<p>Frais de dossier</p><p>28650€</p>",
    "<p>28650€</p>",
    "<p>Je garantis l'exactitude de mes réponses</p>",
    "<p>En postulant, vous acceptez nos offres commerciales</p>",
    "<p>Garantir l'exactitude des résultats</p>",
])
async def test_job_duties_before_opening_do_not_excuse_any_condition_on_the_form(auto, extra):
    html = (POSTING + '<button onclick="this.replaceWith(t.content.cloneNode(true))">Postuler</button>'
            + '<template id=t><h2>Candidature</h2>' + form(NAME, extra) + '</template>')
    application, request = await auto.run(html, [("CLICK", "Postuler", "none"), *FILL])
    assert auto.clicks == int(not extra), request.reason
    if extra:
        assert "the page says" in request.reason, request.reason
    else:
        assert application.status == "applied"


LINES = ("<strong>Contrôles :</strong><br>· Réaliser les analyses, <br>· Participer aux essais pour garantir "
         "l'exactitude des résultats<br><br><b>Logistique :</b><br>· Suivre l'approvisionnement des consommables"
         "<br><b>Démarche qualité :</b><br>· Préparer les instruments")


@pytest.mark.parametrize("extra, sent", [
    ("", True), ("<p>Démarche qualité : vous acceptez nos offres commerciales</p>", False),
    ("<p>Je suis d'accord<br>Garantir l'exactitude des résultats</p>", False),
    ("<p>· Participer aux essais pour garantir l'exactitude des résultats</p>", False),
])
@pytest.mark.parametrize("tag", ["p", "div", "li"])
@pytest.mark.parametrize("anew", [False, True])
async def test_duties_in_one_text_with_line_breaks(auto, tag, extra, sent, anew):
    """Live 2027-01-02: all duties of a posting stood in one text, with a break after each."""
    top = f"<h1>Technicien</h1><{tag}>{LINES}</{tag}>"
    press = "page.innerHTML=t.innerHTML" if anew else "this.replaceWith(t.content.cloneNode(true))"
    html = (f"<div id=page>{top}<button onclick=\"{press}\">Postuler</button></div>"
            f"<template id=t>{top if anew else ''}<h2>Candidature</h2>{form(NAME, extra)}</template>")
    application, request = await auto.run(html, [("CLICK", "Postuler", "none"), *FILL])
    assert auto.clicks == int(sent), request.reason
    assert (application.status == "applied") is sent


AD = """**Vos missions**
* Vérifier la conformité des spécifications fournies par le client
* Suivre l'approvisionnement des consommables
Vous faites preuve d'un sens aigu du détail et d'un esprit d'équipe affirmé.
La possibilité de faire appel à un prêt (1% patronal), pour vous loger à moindre frais.
En postulant, vous acceptez de rejoindre notre vivier de talents.
Frais de dossier à votre charge : 40 euros."""
DUTIES = ("<h3>Vos missions</h3><ul><li>Vérifier la conformité des spécifications fournies par le client</li>"
          "<li>Suivre l'approvisionnement des consommables</li></ul><p>Vous faites preuve d'un sens aigu du "
          "détail et d'un esprit d'équipe affirmé.</p><p>La possibilité de faire appel à un prêt (1% patronal), "
          "pour vous loger à moindre frais.</p>")


@pytest.mark.parametrize("extra, sent", [
    ("", True),
    # It stands in the advertisement as well, and binds whoever applies.
    ("<p>En postulant, vous acceptez de rejoindre notre vivier de talents.</p>", False),
    ("<p>Frais de dossier à votre charge : 40 euros.</p>", False),
    # Not in the advertisement.
    ("<p>Vous suivez la formation payante de l'entreprise.</p>", False),
    ("<p>40 euros</p>", False),
])
async def test_the_words_of_the_advertisement_hold_no_form(auto, monkeypatch, extra, sent):
    """Live 2027-01-02: the whole advertisement stood above the form on the same page."""
    from backend.applier.harness import runner

    async def posting(db, job_id):
        return frozenset(), AD, ""

    monkeypatch.setattr(runner, "_posting", posting)
    application, request = await auto.run(DUTIES + form(NAME, extra), FILL)
    assert auto.clicks == int(sent), request.reason
    assert (application.status == "applied") is sent

TAKES = [
    "Vous payez 50 euros de frais de formation avant le premier jour.",
    "Une participation de 30 € est demandée à chaque candidat.",
    "En candidatant, vous nous autorisez à transmettre votre CV à nos partenaires commerciaux.",
    "Votre CV sera conservé deux ans dans notre base et proposé à nos clients.",
    "Your application will be shared with other employers in our network.",
    "We may share your data with third parties for marketing purposes.",
    "By applying you agree to our terms of service and to a background check.",
    "A non-refundable processing fee of $25 applies to every application.",
    "Applicants authorize us to contact their current employer.",
    "Votre candidature vaut acceptation de nos conditions générales.",
    "Vos données seront transmises à des sociétés tierces.",
    "Mit dem Absenden stimmen Sie der Weitergabe Ihrer Daten zu.",
    "Ihre Daten werden an Partnerunternehmen weitergegeben.",
    "Candidates must pay for their own medical examination.",
    "Submitting this form subscribes you to our weekly job offers by e-mail.",
    "Vous recevrez nos offres commerciales par e-mail.",
    "I certify that the information given is true and complete.",
    "Un abonnement de 9,90 € par mois démarre après l'envoi.",
    "Votre compte premium sera débité après 30 jours.",
]
DESCRIBES = [
    "Vérifier la conformité des spécifications fournies par le client",
    "Gérer les factures et les paiements des fournisseurs",
    "Salaire : 2 300 à 2 600 € brut par mois sur 13 mois",
    "Mutuelle prise en charge à 60 %, tickets restaurant à 9 €",
    "Vous acceptez les déplacements ponctuels dans toute la France",
    "Vous vous reconnaissez dans nos valeurs d'exigence et de partage",
    "Prise en charge à 75 % de l'abonnement de transport en commun",
]


@pytest.mark.parametrize("line", TAKES + DESCRIBES)
def test_what_an_advertisement_takes_from_the_applicant_still_holds(line):
    from backend.applier.harness import unattended

    left = unattended.without_the_ad(line, "\n".join(TAKES + DESCRIBES))
    assert bool(unattended.accepted_by_sending([left], [])) is (line in TAKES)


MENU = ("<header><nav><ul><li><a href=/news>Actualités</a></li></ul></nav><nav style='visibility:hidden'>"
        "<a href=/uht>Sans conservateurs, procédé UHT</a></nav></header>")


@pytest.mark.parametrize("page, extra, sent", [
    (MENU, "", True),
    (MENU, "<label><input type=checkbox name=n checked> Actualités</label>", False),
    (MENU.replace("href=/news", "href='#'"), "", False),  # it leads nowhere: a button
    (MENU.replace("Actualités", "En postulant, vous acceptez notre newsletter"), "", False),
])
async def test_the_menu_of_the_site_holds_no_form(auto, page, extra, sent):
    application, request = await auto.run(page + form(NAME, extra), FILL)
    assert auto.clicks == int(sent), request.reason
    assert (application.status == "applied") is sent

ICON = "<ul><li><span class=moneyIcon><svg width=12 height=12></svg></span><p>28650€</p></li></ul>"


@pytest.mark.parametrize("extra, sent", [
    ("", True), ("<p>Frais de dossier</p><p>28650€</p>", False), ("<p>28650€</p>", False),
    ("<p>En postulant, vous acceptez nos offres commerciales</p>", False),
])
async def test_a_page_that_draws_its_posting_anew_keeps_what_it_said(auto, extra, sent):
    """Live 2027-01-02: the button stands above the text, and opening the form redraws it all."""
    button = '<button onclick="page.innerHTML=t.innerHTML">Postuler</button>'
    duties = POSTING.partition("</p><h3>")[2] or POSTING.partition("<h3>")[2]
    html = (f"<div id=page><h1>Technicien</h1>{button}{ICON}<h3>{duties}{button}</div>"
            f"<template id=t><h1>Technicien</h1>{ICON}{form(NAME, extra)}</template>")
    application, request = await auto.run(html, [("CLICK", "Postuler", "none"), *FILL])
    assert auto.clicks == int(sent), request.reason
    assert (application.status == "applied") is sent


DISCLOSE = "Êtes-vous d'accord pour nous dire comment vous décrivez votre sexe ?*"


@pytest.mark.parametrize("select", [False, True])
@pytest.mark.parametrize("modal", [False, True])
async def test_decline_only_the_invitation_to_disclose(auto, select, modal, monkeypatch):
    from backend.applier import site_policy
    from tests.test_modal_form import with_dialog
    from tests.test_nothing_waits import radios

    question = (f"<label>{DISCLOSE}<select required><option value=''>Choisir</option>"
                "<option>Oui</option><option>Non</option></select></label>" if select
                else radios(DISCLOSE, "Oui", "Non"))
    follow = '<label>Si oui, comment décririez-vous votre sexe ?<input name=gender></label>'
    html = form(NAME, question, follow)
    if modal:
        monkeypatch.setattr(site_policy, "dialog_form", lambda url: True)
        html = with_dialog(html, behind="<h1>Job</h1>")
    application, request = await auto.run(html)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert [a["value"] for a in request.new_answers if "sexe" in a["question"]] == ["Non"]
    assert not any(a["question"].startswith("Si oui") for a in request.new_answers)


@pytest.mark.parametrize("question", [
    "Votre sexe est-il féminin ?",
    "Êtes-vous d'accord pour le traitement de votre sexe ?",
    "Would you like to disclose your gender and work authorization?",
    "Would you like to disclose your gender?",
    "Do you have the right to work?",
])
async def test_no_default_no_for_a_fact_or_a_consent(page, question):
    from tests.test_nothing_waits import radios

    required = question != "Would you like to disclose your gender?"
    await content(page, radios(question, "Yes", "No", required=required) + SEND)
    await run(page, facts=[], unattended=True)
    assert not await page.locator("input:checked").count()


@pytest.mark.parametrize("home, suggestion", [
    ("Athens, Greece", "Athènes, Attique, Grèce"),
    ("Αθήνα, Ελλάδα", "Athen, Griechenland"),
    ("Athen, Griechenland", "Αθήνα, Ελλάδα"),
    ("Thessaloniki, Greece", "Thessalonique, Grèce"),
    ("Munich, Allemagne", "München, Deutschland"),
])
async def test_translated_city_is_selected_and_read_back(page, home, suggestion):
    html = CITY.replace("Paris, Île-de-France, France", suggestion).replace(
        "!== 'Paris'", f"!== '{home.split(',')[0]}'")
    await content(page, html + SEND)
    result = await run(page, CITY_STEP, facts=[Fact(LOCATION.id, "location", home)], unattended=True)
    assert result.report.ready, result.report
    assert await page.evaluate("window.picked") == suggestion


@pytest.mark.parametrize("options", [
    ["Athens, Georgia, United States"], ["Athènes-Nord, Grèce"], ["Thessalonique, Grèce"],
    ["Athens, Greece", "Athènes, Attique, Grèce"], ["Athènes"],
])
async def test_translated_city_still_requires_a_unique_exact_match(options):
    from backend.applier.persona import city_suggestion

    assert city_suggestion(options, "Athens, Greece", []) is None


@pytest.mark.parametrize("name", ["Athens", "Αθήνα", "Athen"])
async def test_french_city_search_that_only_returns_results_in_french(page, name):
    html = CITY.replace("Paris, Île-de-France, France", "Athènes, Grèce").replace(
        "!== 'Paris'", "!== 'Athènes'")
    await content(page, html + SEND)
    result = await run(page, CITY_STEP, facts=[Fact(LOCATION.id, "location", name + ", Greece")],
                       unattended=True)
    assert result.report.ready, result.report
    assert await page.evaluate("window.picked") == "Athènes, Grèce"
