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


@pytest.mark.parametrize("more", [
    "Pour en savoir plus, consultez notre politique de confidentialité",
    "Nos recettes sont faites maison.",  # Not a pure notice: the words of the button decide.
])
async def test_going_on_without_accepting_is_no_step_of_the_form(page, more):  # noqa: F811
    """Live 2027-01-02: the banner hid the fields, and its refusal was held as "Next"."""
    said = f"Notre site utilise des cookies afin de mesurer l'audience.</p><p>{more}"
    await page.set_content(over(FORM.replace(" value=Robin", ""), (
        "Continuer sans accepter", GONE), ("Tout accepter", GONE), said=said).replace(
            "inset:0", "left:0;bottom:0;width:480px;height:95vh"))
    result = await run(page, [("CLICK", "Continuer sans accepter", "none"),
                              ("TYPE_TEXT", "First name", "first")], facts=FACTS)
    assert await page.evaluate("pressed") == ["Continuer sans accepter"]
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
"""
BY_HAND = '<a role=button href="/register">Apply manually</a>'


async def ways(page, more=BY_HAND):  # noqa: F811
    async def answer(route):
        await route.fulfill(content_type="text/html", body=WAYS + more if route.request.url.endswith("/ways")
                            else f"<script>window.sent = 0; window.got = []</script>{FORM}")
    await page.route("https://form.example/**", answer)
    await page.goto("https://form.example/ways")


async def test_a_page_of_ways_takes_the_cv_from_the_device(page, cv):  # noqa: F811
    await ways(page, more="")
    with suppress(HarnessBlocked):
        await run(page, [], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("got") == ["robin-cv.pdf"]


async def test_a_page_of_ways_is_filled_by_hand_where_it_offers_that(page, cv):  # noqa: F811
    await ways(page)
    result = await run(page, [], facts=FACTS, documents={"cv": cv})
    assert page.url.endswith("/register") and result.report.ready, result


async def test_the_way_of_a_partner_is_never_taken(page):  # noqa: F811
    await ways(page)
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", "Upload your CV from LinkedIn", "none")], facts=FACTS)
    assert await page.evaluate("got") == []


@pytest.mark.parametrize("said, names", [
    ("Interview on 5 January at 10:00 with the team.", ("Decline interview", "OK")),
    ("Le poste demande de travailler la nuit.", ("Je refuse", "OK")),
    ("Votre disponibilit\u00e9 : 1er f\u00e9vrier", ("Refuser", "Modifier")),
    ("We process your personal data as described in our privacy policy.", ("Decline", "Accept")),
    ("May we keep your CV for two years?", ("Decline", "Accept")),
    ("We use cookies.", ("Refuser et s'abonner pour 2 \u20ac", "Accepter")),
    ("We use cookies.", ("Refuse and delete my entries", "Accept")),
    ("Notre usine de biscuits tourne la nuit. Cela vous convient ?", ("Je refuse", "OK")),
    ("You will bake cookies from 4 a.m. Do you agree?", ("Disagree", "Agree")),
    ("We push hard before a release: weekend work is part of this job.", ("I decline", "OK")),
    ("We send the notification of your interview by SMS.", ("Decline", "OK")),
    ("Ce poste en publicité demande des déplacements chez nos partenaires.", ("Je refuse", "OK")),
    ("Please accept the terms of use of this career portal, including cookies.", ("Decline", "Accept")),
    ("May we keep your CV for two years and send you our newsletter?", ("No thanks", "Accept")),
    ("This bakery makes cookies and needs staff at 4 a.m.", ("Decline", "OK")),
    ("The client is an advertising agency, you travel to partners three days a week.", ("I decline", "OK")),
    ("We call you about your file and add you to our job alerts.", ("Decline", "OK")),
    ("Contrat de six mois, 39 heures.<footer>Ce site utilise des cookies.</footer>", ("Je refuse", "J'accepte")),
    ("You start at 5 a.m. Do you agree?<footer>This site uses cookies.</footer>", ("Disagree", "Agree")),
    ("Nous utilisons des cookies pour garder votre candidature.", ("Refuser", "Accepter")),
    ("Nous utilisons des cookies. Un recrutement de nuit vous convient ?", ("Refuser", "Accepter")),
    ("We use cookies and keep your CV for future recruitment.", ("Decline", "Accept")),
    ("Nous utilisons des cookies.<br>Travail de nuit<br>", ("Refuser", "Accepter", "En savoir plus sur le travail de nuit")),
    ("Can you drive?<footer>Ce site utilise des cookies.</footer>", ("Je refuse", "OK")),
])
async def test_a_question_over_the_page_is_not_refused(page, said, names):  # noqa: F811
    """Only cookies, tracking and offers of the site are refused. The rest asks the applicant."""
    await page.set_content(over(FORM, *((name, GONE) for name in names), said=said))
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", names[0], "none")], facts=FACTS)
    assert await page.evaluate("pressed") == []


@pytest.mark.parametrize("refusal", ["Deny", "Non merci", "Nein, danke", "Tout rejeter", "Nur notwendige Cookies",
    "Use necessary cookies only", "Nur essenzielle Cookies akzeptieren", "Do not consent", "Nicht zustimmen",
    "Continuer sans consentir", "Accept necessary", "Uniquement les cookies indispensables",
    "Weiter ohne Annahme", "Opt out", "Tout interdire", "Je n'accepte pas", "Decline optional and accept necessary",
    "Alle ablehnen und nur notwendige akzeptieren"])
async def test_the_refusal_is_taken_when_the_model_would_accept(page, refusal):  # noqa: F811
    await page.set_content(over(FORM, ("Accept all", GONE), (refusal, GONE), said="Cookies help us."))
    result = await run(page, [("CLICK", "Accept all", "none")], facts=FACTS)
    assert await page.evaluate("pressed") == [refusal]
    assert result.report.ready


@pytest.mark.parametrize("other", ["Settings", "Cookie-Einstellungen", "Plus d'options", "Refuser et s'abonner pour 2 €"])
async def test_accept_all_is_not_pressed_beside_another_way_out(page, other):  # noqa: F811
    await page.set_content(over(FORM, ("Accept all", GONE), (other, GONE), said="This site uses cookies."))
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", "Accept all", "none")], facts=FACTS)
    assert await page.evaluate("pressed") == []


async def test_accept_all_of_a_notice_presses_nothing_elsewhere(page):  # noqa: F811
    """"Disagree" below the notice answers a question of the form."""
    await page.set_content(f"""<script>window.sent = 0; window.pressed = []</script>{FORM}<div>
        <div id=notice style="position:fixed;bottom:0">We use cookies.
        <button type=button onclick="pressed.push('OK'); notice.remove()">OK</button></div>
        <section>Night shifts, paid double. <button type=button onclick="pressed.push('no')">Disagree</button>
        </section></div>""")
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", "OK", "none")], facts=FACTS)
    assert await page.evaluate("pressed") == ["OK"]


@pytest.mark.parametrize("said", [
    "Nos partenaires et nous affichons des publicités selon votre navigation et votre profil.",
    "We and our partners show personalised ads based on your profile. You can change your choices at any time."])
async def test_a_tracking_notice_about_the_visitor_is_refused(page, said):  # noqa: F811
    await page.set_content(over(FORM, ("Tout refuser", GONE), ("Tout accepter", GONE), said=said))
    result = await run(page, [("CLICK", "Tout refuser", "none")], facts=FACTS)
    assert await page.evaluate("pressed") == ["Tout refuser"] and result.report.ready


@pytest.mark.parametrize("said, names", [
    ("We use cookies for audience measurement.", ("Refuse", "OK")),
    ("We use <a href=#x>cookies</a> to improve this site.", ("Reject all", "Accept all"))])
async def test_the_names_of_buttons_do_not_hide_what_a_notice_is_about(page, said, names):  # noqa: F811
    await page.set_content(over(FORM, *((name, GONE) for name in names), said=said))
    result = await run(page, [("CLICK", names[0], "none")], facts=FACTS)
    assert await page.evaluate("pressed") == [names[0]] and result.report.ready


async def test_the_notice_of_a_job_site_may_speak_of_recruitment(page):  # noqa: F811
    """Live 2027-01-01: the words of its other buttons stand on two lines each."""
    await page.set_content(over(FORM, ("Continuer sans accepter", GONE), ("Tout accepter", GONE), said=(
        "D'autres cookies sont déposés pour mesurer nos campagnes de communication concernant le recrutement."
        "<button type=button>Personnaliser<br>les paramètres de confidentialité</button>")))
    result = await run(page, [("CLICK", "Continuer sans accepter", "none")], facts=FACTS)
    assert await page.evaluate("pressed") == ["Continuer sans accepter"] and result.report.ready


@pytest.mark.parametrize("onward", ["Save and continue", "Étape suivante", "Speichern und weiter", "Valider"])
async def test_a_step_of_a_form_with_a_line_about_cookies_is_no_notice(page, onward):  # noqa: F811
    await page.set_content(over("", ("Je refuse", GONE), ("OK", GONE), (onward, GONE),
                                said="Un permis est demandé.<footer>Ce site utilise des cookies.</footer>"))
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", "Je refuse", "none")], facts=FACTS)
    assert await page.evaluate("pressed") == []


async def test_a_required_box_of_a_form_in_a_fixed_container_stays_a_question(page):  # noqa: F811
    await page.set_content(f"""<script>window.sent = 0</script><div style="position:fixed;inset:0">
        <label><input type=checkbox required>I have read the privacy policy</label>
        <a href=#>Cookies</a>{SEND}</div>""")
    with suppress(HarnessBlocked):
        result = await run(page, [], facts=FACTS)
        assert not result.report.ready and (result.open_questions or result.needs_you or result.report.missing)


@pytest.mark.parametrize("name", ["Add LinkedIn CV", "CV aus Ihrem XING-Profil importieren", "Upload CV via Dropbox",
                                  "Attach CV via Box", "Upload CV from iCloud"])
async def test_a_partner_on_an_upload_button_is_never_taken(page, cv, name):  # noqa: F811
    await page.set_content(f"""<script>window.sent = 0; window.got = []</script><form>{NAME}
        <button type=button onclick="got.push(1)">{name}</button>{SEND}</form>""")
    with suppress(HarnessBlocked):
        await run(page, [("CLICK", name, "none")], facts=FACTS, documents={"cv": cv})
    assert await page.evaluate("got") == []
