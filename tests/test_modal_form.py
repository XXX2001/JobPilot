"""A form in a dialog that the browser holds modal: nobody can press or fill what stands
outside it, so the send check and the page reader read the dialog (seen live 2026-12-29: a form
that was ready was held over the words of the site's page behind it)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.applier import site_policy
from backend.applier.harness import agent, execute
from backend.applier.harness import unattended as u
from backend.applier.harness.snapshot import observe
from tests.test_harness_facts import browser, page  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture(autouse=True)
def on_a_site_that_was_read_live(monkeypatch):
    """These pages stand for the own form of a job site whose dialog was read live."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: True)


DIALOG_FORM = site_policy.dialog_form  # as it is, before the fixture above

BEHIND = (
    "<header><p>Reactivate Premium: 50% Off</p></header>"
    '<footer><label>Select language <select id="lang"><option selected>English</option>'
    "<option>Deutsch</option></select></label></footer>"
)
FORM = "<form id='f'><label>First name <input id='first'></label><button>Send</button></form>"


def with_dialog(inside=FORM, behind=BEHIND, opened="showModal()", tag="dialog"):
    return (f"{behind}<{tag} id='d'>{inside}</{tag}>"
            f"<script>document.getElementById('d').{opened}</script>")


async def words(page) -> str:  # noqa: F811
    return "\n".join((await u.read_page(page)).words)


async def test_the_send_check_reads_the_dialog_and_not_the_page_behind_it(page):  # noqa: F811
    await page.set_content(with_dialog())
    said = await words(page)
    assert "First name" in said and "Premium" not in said and "Select language" not in said


@pytest.mark.parametrize("html", [
    with_dialog(opened="show()"),  # open, and not modal: the page behind it can be pressed
    with_dialog(opened="setAttribute('open', '')"),
    # A box that calls itself a modal dialog: only its author says so.
    with_dialog(tag="div role='dialog' aria-modal='true'", opened="hidden = false"),
    # Two modal dialogs: which one is on top is not read here.
    with_dialog() + "<dialog id='e'><p>Sure?</p></dialog>"
    "<script>document.getElementById('e').showModal()</script>",
    BEHIND + FORM,
])
async def test_without_one_modal_dialog_the_whole_page_is_read(page, html):  # noqa: F811
    await page.set_content(html)
    assert "Premium" in await words(page)


async def test_a_field_of_the_dialogs_form_that_stands_behind_it_is_read(page):  # noqa: F811
    """`form=` ties a field to a form anywhere in the page: it is sent with it."""
    hidden = '<input type="hidden" form="f" name="newsletter_optin" value="yes">'
    await page.set_content(with_dialog(behind=BEHIND + hidden))
    assert (await u.read_page(page)).unlisted == ["newsletter_optin"]
    # Without it a script may still send it: it says yes behind the dialog.
    await page.set_content(with_dialog(behind=BEHIND + hidden.replace(' form="f"', "")))
    assert (await u.read_page(page)).unlisted == ["newsletter_optin (hidden behind the dialog)"]
    await page.set_content(with_dialog(
        behind=BEHIND + '<input type="hidden" name="lang" value="en">'))
    assert (await u.read_page(page)).unlisted == []


async def test_a_dialog_inside_a_form_brings_the_fields_of_that_form(page):  # noqa: F811
    await page.set_content(
        '<form><input type="hidden" name="marketing_consent" value="true">'
        + with_dialog(inside="<p>Send it?</p><button>Send</button>", behind="") + "</form>")
    assert (await u.read_page(page)).unlisted == ["marketing_consent"]


async def test_a_frame_behind_the_dialog_is_not_read_and_one_in_it_is(page):  # noqa: F811
    frame = '<iframe srcdoc="<p>{}</p>"></iframe>'
    await page.set_content(with_dialog(
        inside=FORM + frame.format("By applying you join our talent pool"),
        behind=BEHIND + frame.format("Subscribe to our newsletter")))
    await page.wait_for_function("document.querySelectorAll('iframe').length === 2")
    for inner in page.frames[1:]:
        await inner.wait_for_load_state()
    said = await words(page)
    assert "talent pool" in said and "newsletter" not in said


async def test_the_page_reader_lists_nothing_behind_the_dialog(page):  # noqa: F811
    await page.set_content(with_dialog())
    snap = await observe(page)
    names = [a.get("full_label") or a.get("label") for a in snap["actions"] if a.get("node")]
    assert any("First name" in name for name in names)
    assert not any("Select language" in name for name in names)
    assert "Premium" not in snap["text"]
    await page.set_content(with_dialog(opened="show()"))
    snap = await observe(page)
    assert any("Select language" in (a.get("full_label") or "") for a in snap["actions"])


@pytest.mark.parametrize("sentence, binds", [
    ("1 notification", False), ("0 notifications", False), ("2 new notifications", False),
    ("3 nouvelles notifications", False), ("5 messages", False),
    ("Get notifications about new jobs", True), ("Notifications", True),
    ("1 notification from our partners", True),
])
def test_a_count_of_notifications_binds_nobody(sentence, binds):
    """On the own page of the job site that was read live (`measured`)."""
    assert bool(u.accepted_by_sending([sentence], measured=True)) is binds


@pytest.mark.parametrize("line, price", [
    # Seen on the live page 2026-12-30: the pay of the job in its text behind the form. The
    # point of "1897.35" ended a sentence, and "35€ bruts/mois" alone read as a price.
    ("Rémunération : A partir de 1897.35€ bruts/mois (selon expérience)", False),
    ("Rémunération : A partir de 1897,35€ bruts/mois (selon expérience)", False),
    # No word for pay, or a word for money that is owed: a price, with or without cents.
    ("A partir de 1897.35€ bruts/mois", True),
    ("Frais de dossier, retenus sur le salaire : 20.50 € par mois", True),
    ("We charge 20.50 EUR per month to the card on file.", True),
    # A point that ends a sentence still ends it.
    ("Rémunération selon profil. 35€ de frais par mois", True),
])
def test_the_point_of_a_number_ends_no_sentence_on_the_site_that_was_read_live(line, price):
    assert bool(u.priced([line])) is price
    assert bool(u.accepted_by_sending([line], measured=True)) is price
    assert bool(u.conditions([line], measured=True)) is price
    # On any other page a point ends a sentence, as before.
    assert u.accepted_by_sending(["Rémunération : A partir de 1897.35€ bruts/mois"])


PAID = "Rémunération : 1897.35 € bruts mensuels + primes trimestrielles sur objectifs"


@pytest.mark.parametrize("line, price", [
    (PAID, False),  # seen live 2026-12-30, in the text of the job behind the form
    ("Salaire : 2 100 € brut par mois", False), ("Salary: 28000 EUR gross per year", False),
    (PAID + " et frais de dossier", True), (PAID.replace("primes", "frais"), True),
    ("Rémunération : 20.50 € mensuels", True), ("1897.35 € bruts mensuels", True),
    ("Frais : 1897.35 € mensuels", True), ("Rémunération du service : 1500 € mensuels", True),
    (PAID + ". 35 € prélevés chaque mois", True), (PAID + " *", True),
])
def test_a_line_that_is_only_the_pay_of_the_job_costs_nothing(line, price):
    assert bool(u.accepted_by_sending([line], measured=True)) is price
    assert bool(u.conditions([line], measured=True)) is price


def test_what_the_employer_pays_beside_the_pay_is_not_owed():
    """Seen live 2026-12-30, on the line above the pay."""
    meals = "Avantages : tickets restaurant (prise en charge employeur 60%)"
    assert not u.priced([f"{meals}\n{PAID}"])
    assert u.priced([f"{meals}, à payer au départ\n{PAID}"])


@pytest.mark.parametrize("above, below", [
    ("En cas de départ avant six mois vous nous devez", ""), ("Montant dû au cabinet", ""),
    ("Penalty if you withdraw", ""), ("Vous versez au cabinet votre premier mois", ""),
    ("", "Tuition for the training, taken from it"), ("Caution à verser avant l'embauche", ""),
    ("Penalty if you withdraw\nExample", ""),
])
def test_a_pay_line_beside_what_is_owed_holds_the_form(above, below):
    """Proven by a review: the line alone was judged, and the form was sent."""
    text = [f"{above}\n{PAID}\n{below}"]
    assert u.accepted_by_sending(text, measured=True) and u.priced(text)
    assert u.conditions(text, measured=True)
    # What was found is judged once more, without the lines that stood around it.
    assert u.accepted_by_sending(u.priced(text), measured=True)
    assert u.accepted_by_sending(u.conditions(text, measured=True), measured=True)


def test_the_pay_of_the_job_is_judged_by_its_words_on_another_page():
    assert u.accepted_by_sending([PAID]) and u.conditions([PAID])


LIST = ("<label>Where did you find this job? <select>{first}<option>LinkedIn</option>"
        "<option{chosen}>Newsletter Example</option></select></label>")


@pytest.mark.parametrize("dialog", [True, False])
@pytest.mark.parametrize("markup, held", [
    (LIST.format(first="<option>Select an option</option>", chosen=""), False),
    # What is chosen is an answer, and the same words outside the list are words of the page.
    (LIST.format(first="", chosen=" selected"), True),
    (LIST.format(first="<option>Select an option</option>", chosen="")
     + "<p>Newsletter Example</p>", True),
    ("<p>Newsletter Example</p>" + LIST.format(first="", chosen=""), True),
    # A list that stands open shows its entries.
    (LIST.format(first="", chosen="").replace("<select>", "<select size=3>"), True),
    (LIST.format(first="", chosen="").replace("<select>", "<select multiple>"), True),
    ("<label>Where did you find this job? <select><optgroup label='I subscribe to the newsletter"
     " for'><option>Jobs</option><option>News</option></optgroup></select></label>", True),
    # Proven by a review: in any other list an entry left alone tells what silence means, or
    # a price, and so does an entry that says more than a place.
    *((f"<label>{asked} <select><option value=''>Select an option</option><option>{entry}"
       "</option></select></label>", True) for asked, entry in (
        ("Messages", "Never send me offers by SMS"), ("Communication", "No job news, please"),
        ("Your file", "Do not pass it to partner agencies"), ("Handling", "Express (40 EUR)"),
        ("Where did you find this job, and what would you like from us?", "The newsletter"),
        ("Where did you find this job?", "LinkedIn, and the newsletter"))),
])
async def test_an_entry_that_nobody_chose_in_a_closed_list_says_nothing(  # noqa: F811
        page, dialog, markup, held):
    await page.set_content(with_dialog(inside=f"<form>{markup}</form>", behind="<p>Job</p>")
                           if dialog else f"<form>{markup}</form>")
    read = await u.read_step(page)
    assert bool(u.accepted_by_sending(read.words, measured=dialog)) is held
    assert bool(u.step_lines(read, dialog)[0]) is held


def test_on_another_page_a_count_is_judged_by_its_words_as_before():
    """Proven by a seventh review: "10 alerts" under "Included in your application" went out."""
    assert u.accepted_by_sending(["Included in your application\n10 alerts"])
    assert u.conditions(["Applicant package\n20 messages\n10 alerts"])
    assert u.accepted_by_sending(["1 notification"])
    # A range of amounts with the period after each amount is no pay there.
    assert u.accepted_by_sending(["Candidate service\n1,000 EUR/yr - 2,000 EUR/yr"])
    assert not u.accepted_by_sending(["Candidate service\n1,000 EUR/yr - 2,000 EUR/yr"],
                                     measured=True)


@pytest.mark.parametrize("line", [
    # The line of the live form, and shorter ones: no permission lets such a sentence pass.
    "Application powered by LinkedIn. Your answers and resume will be saved to simplify future "
    "applications and personalize your experience. Learn more about how LinkedIn uses your data "
    "in AI-Assisted features that connect hirers and job seekers. Notice of Employment Rights",
    "Your answers and resume will be saved to simplify future applications.",
    "Your resume will be saved for future applications and may be viewed by hiring teams.",
    "Vos réponses et votre CV seront enregistrés pour vos prochaines candidatures.",
])
def test_what_the_site_says_it_keeps_holds_the_form(line):
    assert u.kept_by_the_site([line], profile=True) == [line]
    assert u.kept_by_the_site(u.conditions([line]), profile=True)


@pytest.mark.parametrize("label, unticks", [
    ("Follow Example to stay up to date with their page", True),
    ("Subscribe to the newsletter", True),
    ("Send me the newsletter and job alerts", True),
    ("Suivre Example pour rester informé", True),
    # Unticking these would enrol the owner, or take the news of the application away.
    ("Opt me out of marketing emails", False), ("Turn off job alerts", False),
    ("Exclude me from marketing emails", False), ("Disable job alerts", False),
    ("Pause job alerts", False), ("Decline marketing emails", False),
    ("Remove me from the talent pool", False), ("Hide my profile from the talent community", False),
    ("Désactiver les alertes emploi", False), ("Arrêter de recevoir la newsletter", False),
    ("Me retirer du vivier de talents", False), ("Do not send me the newsletter", False),
    ("Receive fewer marketing emails", False), ("Send me less marketing", False),
    ("Join the marketing suppression list", False), ("Recevoir moins de newsletters", False),
    ("Weniger Newsletter erhalten", False), ("Send me only essential job alerts", False),
    ("Follow the status of my application by e-mail", False),
    ("Suivre ma candidature par e-mail", False), ("Suivre mon dossier", False),
    ("Suivre l'avancement du recrutement", False),
    ("Receive updates about my application status by SMS", False),
    ("Receive SMS notifications for interview invitations", False),
    ("Send me updates about the hiring process", False),
    ("Send me alerts about the status of my application", False),
    ("Subscribe to news about the hiring process", False),
    ("Recevoir les actualités de ma candidature", False),
    # What it adds is no news, alert or page: an undertaking is not withdrawn.
    ("Follow our code of conduct", False), ("Follow the safety rules", False),
    # Nothing in it says that it adds something.
    ("Newsletter and job alerts", False),
    ("Recevoir les offres d'emploi par e-mail", True), ("Newsletter abonnieren", True),
    ("Add me to your talent pool", True),
    # A word that the rule does not know leaves the box to the owner: less often, another way,
    # news of his own application or offer, an undertaking, a list that keeps mail away.
    ("Receive job alerts weekly instead of daily", False), ("Newsletter seltener erhalten", False),
    ("Follow the company page anonymously", False), ("Receive the offer letter by e-mail", False),
    ("Receive alerts when the employer replies", False),
    ("Send me news about this position", False), ("Follow the instructions on this page", False),
    ("Add me to the marketing blacklist", False),
    ("Add me to the marketing opposition list", False),
    ("Join the Robinson list against marketing", False),
    ("Recevoir la newsletter plus rarement", False),
    ("Recevoir une alerte quand l'employeur répond", False),
    ("Recevoir les offres d'embauche par e-mail", False),
    ("Suivre les consignes de cette page", False), ("Receive news about my candidature", False),
    ("Neuigkeiten zu dieser Stelle erhalten", False), ("Send me 3 job alerts a day", False),
    # Another name than the employer's.
    ("Follow Contoso to stay up to date with their page", False),
    # Proven by a fourth review: one job and one offer may be the owner's own.
    ("Send me news about this job", False), ("Receive offers from this employer by email", False),
    ("Recevoir votre offre d'emploi par e-mail", False),
    ("Receive news from the employer about this job", False),
    ("Keep me updated with news about this job", False),
    ("Receive your job offers by email", False), ("Recevoir l'offre par courriel", False),
    ("Recevoir les informations sur l'offre d'emploi par e-mail", False),
    ("Send me job alerts", True), ("Recevoir des alertes emploi", True),
    ("Send me job alerts and news about this job", False),
    # Proven by a fifth review: news from the employer may be the answer to the application.
    ("Send me news from the employer by e-mail", False),
    ("Follow up with me by e-mail with news from the company", False),
    ("Recevoir les offres de l'entreprise par e-mail", False),
    ("Keep me updated with news from the employer", False),
    ("Notify me by email with news from the company", False),
    ("Neuigkeiten von Example erhalten", False), ("Send me company updates", False),
    ("Recevoir les offres d'emploi par e-mail", True),
    ("Subscribe to the newsletter of Example", True),
])
def test_only_a_box_that_adds_something_is_unticked(label, unticks):
    box = {"kind": "click", "role": "checkbox", "checked": "true", "group_size": 1,
           "full_label": label, "label": label}
    assert bool(u.ticked_offer(box, "Example GmbH")) is unticks


@pytest.mark.parametrize("shown", [
    "CV_\u200b2024.pdf", "CV_\u00ad2024.pdf", "\U0001f4ceCV_2024.pdf", "\u2713CV_2024.pdf",
    "\u201cCV_2024.pdf\u201d", "(CV_2024.pdf)", "\ue900CV_2024.pdf",
])
def test_a_sign_or_an_unseen_character_at_a_name_does_not_hide_it(shown):
    listed = ["CV_2024.pdf\nmy_cv.pdf"]
    outside = u.names_outside_lists([*listed, f"Cover letter\n{shown}"], listed)
    assert outside == ["cv_2024.pdf"]
    assert u.kept_by_the_site([shown], ["my_cv.pdf"], listed=["CV_2024.pdf"], outside=outside)
    assert not u.kept_by_the_site(["CV_2024.pdf"], ["my_cv.pdf"], listed=["CV_2024.pdf"])


@pytest.mark.parametrize("line, own", [
    ("Resume: my_cv.pdf", True), ("New my_cv.pdf", False), ("CV my_cv.pdf", False),
    ("Letter my_cv.pdf", False), ("2023-03-16 my_cv.pdf", False),
])
def test_a_stored_file_whose_name_ends_with_the_own_name_is_that_stored_file(line, own):
    stored = ["my_cv.pdf", "New my_cv.pdf", "CV my_cv.pdf", "Letter my_cv.pdf",
              "2023-03-16 my_cv.pdf"]
    assert (not u.kept_by_the_site([line], ["my_cv.pdf"], stored=stored)) is own


NOTICE = (
    "Application powered by LinkedIn. Your answers and resume will be saved to simplify future "
    "applications and personalize your experience. Learn more about how LinkedIn uses your data "
    "in AI-Assisted features that connect hirers and job seekers. Notice of Employment Rights")


@pytest.mark.parametrize("line, site, passes", [
    (NOTICE, "linkedin", True),
    (NOTICE.split(". Learn")[0] + ".", "linkedin", True),  # a part of it, word for word
    (NOTICE, "indeed", False), (NOTICE, "", False),
    (NOTICE.replace("saved", "shared"), "linkedin", False),
    (NOTICE + " Hiring teams can view it.", "linkedin", False),
    (NOTICE.replace("AI-Assisted features", "AI-Assisted features and advertising"),
     "linkedin", False),
    ("Your resume will be saved for future applications.", "linkedin", False),
    ("", "linkedin", False),
])
def test_the_notice_of_a_job_site_passes_word_for_word_only(line, site, passes):
    assert u.site_notice(line, site) is passes
    assert u.kept_by_the_site([NOTICE], profile=True) == [NOTICE]  # held without the permission


def test_a_stored_file_is_excused_only_as_an_entry_of_its_list():
    lines = ["PDF CV_2024.pdf 3/16/2026", "Download CV_2024.pdf", "CV_2024.pdf 120 KB",
             "Also attached: CV_2024.pdf", "2023_my_cv.pdf", "my_cv.pdf"]
    assert u.kept_by_the_site(lines, ["my_cv.pdf"], listed=["CV_2024.pdf"]) == [
        "Also attached: CV_2024.pdf", "2023_my_cv.pdf"]
    # A name that a page showed outside a list is no entry of one, whatever its line looks like.
    assert u.kept_by_the_site(["CV_2024.pdf"], listed=["CV_2024.pdf"]) == []
    assert u.kept_by_the_site(["CV_2024.pdf"], listed=["CV_2024.pdf"],
                              outside=["cv_2024.pdf"]) == ["CV_2024.pdf"]


def test_a_file_name_outside_a_list_of_stored_files_is_found_by_counting():
    card = "PDF\nCV_2024.pdf\n3/16/2026\nmy_cv.pdf"
    assert u.names_outside_lists([card], [card]) == []
    assert u.names_outside_lists([card + "\nCover letter\nCV_2024.pdf"], [card]) == ["cv_2024.pdf"]
    assert u.names_outside_lists(["Resume\nCV_2024.pdf"], []) == ["cv_2024.pdf"]


@pytest.mark.parametrize("line, own", [
    ("my_cv.pdf", True), ("Resume: my_cv.pdf", True), ("PDF my_cv.pdf 12/29/2026", True),
    ("Uploaded my_cv.pdf 120 KB", True), ("Votre CV : my_cv.pdf", True),
    # Another file whose name holds the name of JobPilot's own.
    ("Old my_cv.pdf", False), ("Copy of my_cv.pdf", False), ("2023 my_cv.pdf", False),
    ("my_cv.pdf.pdf", False), ("my_cv.pdf.docx", False), ("2023_my_cv.pdf", False),
])
def test_only_the_whole_name_of_its_own_file_is_taken_for_it(line, own):
    assert (not u.kept_by_the_site([line], ["my_cv.pdf"])) is own


async def test_the_dialog_itself_is_read(page):  # noqa: F811
    """Its own name and what a style sheet draws on it are not among its descendants."""
    drawn = ('<style>dialog::before{content:"By applying you agree to receive marketing '
             'e-mails.";display:block}</style>')
    await page.set_content(with_dialog(behind=drawn))
    assert "agree to receive marketing" in await words(page)
    await page.set_content(with_dialog().replace(
        "<dialog id='d'>", "<dialog id='d' aria-label='You join our talent pool'>"))
    assert "talent pool" in await words(page)


async def test_a_form_behind_the_dialog_that_a_control_in_it_belongs_to_is_read(page):  # noqa: F811
    outer = '<form id="f"><input type="hidden" name="newsletter_optin" value="yes"></form>'
    inner = '<label>First name <input form="f"></label><button form="f">Send</button>'
    await page.set_content(with_dialog(inside=inner, behind=BEHIND + outer))
    assert (await u.read_page(page)).unlisted == ["newsletter_optin"]


async def test_a_frame_in_a_shadow_root_of_the_dialog_is_read(page):  # noqa: F811
    await page.set_content(with_dialog(inside=FORM + "<div id='host'></div>") + """<script>
        document.getElementById('host').attachShadow({mode: 'open'}).innerHTML =
            '<iframe srcdoc="<p>By applying you join our talent pool</p>"></iframe>';</script>""")
    for _ in range(50):
        if len(page.frames) == 2:
            break
        await page.wait_for_timeout(100)
    await page.frames[1].wait_for_load_state()
    assert "talent pool" in await words(page)


async def test_a_frame_in_a_frame_behind_the_dialog_is_behind_it(page):  # noqa: F811
    inner = "&lt;iframe srcdoc=&quot;&lt;p&gt;Subscribe to our newsletter&lt;/p&gt;&quot;&gt;"
    await page.set_content(with_dialog(
        behind=BEHIND + f'<iframe srcdoc="<p>Outer</p>{inner}&lt;/iframe&gt;"></iframe>'))
    await page.wait_for_function(
        "window.frames.length === 1 && window.frames[0].frames.length === 1")
    for frame in page.frames[1:]:
        await frame.wait_for_load_state()
    read = await u.read_page(page)
    assert "newsletter" not in "\n".join(read.words) and "newsletter" in "\n".join(read.behind)


async def test_a_popover_shown_over_the_dialog_is_read(page):  # noqa: F811
    await page.set_content(with_dialog(
        behind=BEHIND + "<div id='p' popover='manual'>You also join our talent pool</div>")
        + "<script>document.getElementById('p').showPopover()</script>")
    assert "talent pool" in await words(page)


@pytest.mark.parametrize("where", [
    "<p>{}</p>",
    "<div id='h'></div><script>document.getElementById('h').attachShadow({{mode: 'open'}})"
    ".innerHTML = '<p>{}</p>'</script>",
    "<style>#drawn::before{{content:'{}'}}</style><p id='drawn'></p>",
    "<p aria-label='{}'>?</p>",
])
async def test_what_stands_behind_the_dialog_is_kept_for_what_it_says_about_applying(
    page, where  # noqa: F811
):
    said = "When you apply your CV is shared with our partners"
    await page.set_content(with_dialog(behind=BEHIND + where.format(said)))
    read = await u.read_page(page)
    assert u.about_applying(read.behind) == [said]
    assert said not in "\n".join(read.words)
    assert u.accepted_by_sending(u.about_applying(read.behind))
    await page.set_content(with_dialog())
    assert u.about_applying((await u.read_page(page)).behind) == []


@pytest.mark.parametrize("line", [
    "By continuing you accept our terms and agree to receive marketing e-mails.",
    "Your CV will be shared with our partner companies and recruitment agencies.",
    "En validant, vous acceptez de recevoir nos offres et celles de nos partenaires.",
    "Mit dem Klick auf den Button stimmen Sie der Weitergabe Ihrer Daten an Partner zu.",
    "When you apply\nWe charge 20 EUR to your saved card.",
])
def test_a_line_behind_the_dialog_binds_without_a_word_for_applying(line):
    kept = u.about_applying([f"Reactivate Premium\n{line}\nSet alert for similar jobs"])
    assert kept == u._lines(line)
    assert u.accepted_by_sending(kept) or u.kept_by_the_site(kept, profile=True)


def test_what_stands_under_a_line_that_ends_in_ordering_is_what_is_ordered():
    assert "with your application you order: 12 messages" in u.accepted_by_sending(
        ["With your application you order\n12 messages"])
    kept = u.conditions(["Step 3\nWith your application you order\n12 messages\nBack"])
    assert kept and u.accepted_by_sending(kept)
    assert u.accepted_by_sending(["Vous commandez\nUn accompagnement"])
    # A title and its line come as one line where nothing ends the title.
    assert u.accepted_by_sending(["With your application you order 12 messages"])
    # Seen on the live form: the count of the site's messages under the title of the dialog.
    for above in ("Messages", "Apply to Example", "Submit application"):
        assert not u.accepted_by_sending([f"{above}\n1 notification"], measured=True)


SHOWN = (
    "<main><p>We charge 20 EUR to the card on file.</p>"
    "<p>Job search smarter with Premium.</p><p>Example is hiring a robotics engineer.</p>"
    "<p>1,100 EUR/month - 1,600 EUR/month</p><p>$90K/yr - $120K/yr</p><p>Promoted by hirer</p>"
    '<a href="/p">Premium for 9 EUR</a><button type="button">Tailor my resume</button>'
    '<div style="display:contents"><p>Costs 5 EUR more.</p></div>'
    '<p hidden>Costs 7 EUR.</p><p style="visibility:hidden">Costs 8 EUR.</p>'
    '<label><input type="checkbox" checked> Share my CV with recruiters</label>'
    '<label><input type="checkbox"> Share my profile with agencies</label></main>'
)


async def test_behind_the_dialog_a_shown_price_and_a_ticked_box_are_judged(page):  # noqa: F811
    """A price in a line that is shown, also in a box without a box of its own; no pay, no
    name of a link, nothing that is not shown. And what is ticked there, in full."""
    await page.set_content(with_dialog(behind=BEHIND + SHOWN))
    read = await u.read_page(page)
    assert read.beyond == ["We charge 20 EUR to the card on file.", "Costs 5 EUR more.",
                           "Select language: English"]
    assert len(u.accepted_by_sending(read.beyond)) == 2
    # A box that is ticked there is a value that nobody was shown, whatever its words.
    assert read.ticked_behind == ["Share my CV with recruiters"]
    assert read.unlisted == ["Share my CV with recruiters (ticked behind the dialog)"]


async def test_a_price_or_a_ticked_box_that_comes_behind_the_dialog_changes_the_last_look(
    page  # noqa: F811
):
    await page.set_content(with_dialog(behind=BEHIND + "<main><p id='n'>3 views</p>"
                                       "<input type='checkbox' id='b' aria-label='Remote'></main>"))
    before = (await u.read_page(page)).signature
    await page.evaluate("document.getElementById('n').textContent = '4 views'")
    assert (await u.read_page(page)).signature == before
    await page.evaluate("document.getElementById('n').textContent = 'We charge 20 EUR.'")
    priced = (await u.read_page(page)).signature
    assert priced != before
    await page.evaluate("document.getElementById('b').checked = true")
    assert (await u.read_page(page)).signature != priced


def test_only_what_speaks_of_applying_counts_behind_the_dialog():
    lines = ["Reactivate Premium: 50% Off", "Set alert for similar jobs", "3 new notifications",
             "Applying costs 20 EUR.", "Si vous postulez, vos données sont transmises.",
             "Wer sich bewirbt, akzeptiert die AGB.", "Each application is subject to a fee."]
    assert u.about_applying(["\n".join(lines)]) == lines[3:]


async def test_a_popover_in_a_shadow_root_shown_over_the_dialog_is_read(page):  # noqa: F811
    await page.set_content(with_dialog(behind=BEHIND + "<div id='h'></div>") + """<script>
        const root = document.getElementById('h').attachShadow({mode: 'open'});
        root.innerHTML = '<div id="p" popover="manual">You also join our talent pool</div>';
        root.getElementById('p').showPopover();</script>""")
    assert "talent pool" in await words(page)


@pytest.mark.parametrize("outer", [
    "<p>We share your CV with our partners and charge 20 EUR</p>",
    "<div role='checkbox' aria-checked='true'>Share my CV with partners</div>",
])
async def test_the_words_of_a_form_that_is_sent_with_the_dialog_are_read(page, outer):  # noqa: F811
    inner = '<label>First name <input form="f"></label><button form="f">Send</button>'
    await page.set_content(
        with_dialog(inside=inner, behind=BEHIND + f'<form id="f">{outer}</form>'))
    read = await u.read_page(page)
    assert u.accepted_by_sending(read.words)
    assert "Premium" not in "\n".join(read.words)


async def test_what_stands_behind_the_dialog_may_change_unless_it_speaks_of_applying(
    page  # noqa: F811
):
    await page.set_content(with_dialog(behind=BEHIND + "<p id='n'>3 notifications</p>"))
    first = (await u.read_page(page)).signature
    await page.evaluate("document.getElementById('n').textContent = '4 notifications'")
    assert (await u.read_page(page)).signature == first
    await page.evaluate("document.getElementById('n').textContent = 'Applying costs 20 EUR'")
    assert (await u.read_page(page)).signature != first


async def test_a_ticked_box_is_read_in_the_page_also_out_of_sight(page):  # noqa: F811
    follow = ("<label><input type='checkbox' id='follow' checked> Follow Example to stay up to "
              "date with their page</label><div style='height:3000px'></div>")
    await page.set_content(f"<form>{follow}<button>Send</button></form>")
    await page.evaluate("window.scrollTo(0, 5000)")
    read = await u.read_page(page)
    left = ["Follow Example to stay up to date with their page", "Send me the newsletter"]
    assert u.ticked_again(left, read.ticked) == left[:1]
    await page.evaluate("document.getElementById('follow').checked = false")
    assert u.ticked_again(left, (await u.read_page(page)).ticked) == []


async def test_a_control_behind_the_dialog_counts_for_the_last_look(page):  # noqa: F811
    """What it holds may change what a script of the page sends."""
    await page.set_content(with_dialog(
        behind=BEHIND + '<form action="/a"><input type="hidden" id="h" value="1"></form>'))
    first = (await u.read_page(page)).signature
    assert (await u.read_page(page)).signature == first
    await page.evaluate("document.getElementById('h').value = '2'")
    second = (await u.read_page(page)).signature
    assert second != first
    # Also a field in a shadow root behind the dialog.
    await page.evaluate("""() => { const host = document.createElement('div');
        document.body.prepend(host);
        host.attachShadow({mode: 'open'}).innerHTML = '<input type="hidden" id="s" value="1">';
        window.shadowField = host.shadowRoot.getElementById('s'); }""")
    with_field = (await u.read_page(page)).signature
    await page.evaluate("window.shadowField.value = '2'")
    assert (await u.read_page(page)).signature != with_field
    second = (await u.read_page(page)).signature
    await page.evaluate("document.forms[0].action = '/b'")
    assert (await u.read_page(page)).signature != second


@pytest.mark.parametrize("html, listed", [
    (with_dialog(), False),
    (with_dialog(opened="show()"), True),
    (with_dialog(tag="div role='dialog' aria-modal='true'", opened="hidden = false"), True),
    (with_dialog() + "<dialog id='e'><p>Sure?</p></dialog>"
     "<script>document.getElementById('e').showModal()</script>", True),
])
async def test_the_page_reader_reads_what_stands_behind_only_without_one_modal_dialog(
    page, html, listed  # noqa: F811
):
    await page.set_content(html)
    assert ("Premium" in (await observe(page))["text"]) is listed


@pytest.mark.parametrize("modal", [True, False])
async def test_a_title_behind_the_dialog_does_not_stand_above_a_field_in_it(page, modal):  # noqa: F811
    behind = ("<h2>Emergency contact</h2>"
              "<p>Whom should we call if something happens to you at work?</p>")
    await page.set_content(with_dialog(behind=behind, opened="showModal()" if modal else "show()"))
    snap = await observe(page)
    first = next(a for a in snap["actions"] if a.get("full_label") == "First name")
    above = await u.titles_above(page.main_frame, first["node"])
    said = " ".join([*above["inside"], *above["outside"], *above["sentence"]])
    assert ("Emergency contact" in said) is not modal
    assert ("Whom should we call" in said) is not modal


PAGE_FORM = (
    '<form id="p" onsubmit="event.preventDefault()"><label>First name <input id="first"></label>'
    '<label><input type="checkbox" id="follow" checked> Follow Example for news</label>'
    "<p>Your CV will be shared with our partner companies.</p></form>"
)
CONFIRM = "<h2>Ready?</h2><button type='button'>Submit application</button>"


async def test_a_page_on_which_jobpilot_worked_behind_the_dialog_is_read_whole(page):  # noqa: F811
    """Proven by a review: the form is the page, "Next" opens a dialog whose button sends it."""
    await page.set_content(with_dialog(inside=CONFIRM, behind=BEHIND + PAGE_FORM))
    await observe(page)
    # Not worked on: the dialog alone is the form, and what is ticked behind it is still read.
    read = await u.read_page(page)
    assert "partner companies" not in "\n".join(read.words)
    assert read.ticked == ["Follow Example for news"]
    await page.evaluate("window.__jobpilotHarness.touched.add(document.getElementById('first'))")
    read = await u.read_page(page)
    assert "partner companies" in "\n".join(read.words) and "Premium" in "\n".join(read.words)
    assert read.behind == []


async def test_a_button_pressed_behind_the_dialog_does_not_make_the_page_the_form(page):  # noqa: F811
    opener = '<button id="open" type="button">Easy Apply</button>'
    await page.set_content(with_dialog(behind=BEHIND + opener))
    await observe(page)
    await page.evaluate("window.__jobpilotHarness.touched.add(document.getElementById('open'))")
    assert "Premium" not in await words(page)


async def test_a_frame_behind_the_dialog_is_read_where_jobpilot_worked_behind_it(page):  # noqa: F811
    frame = '<iframe srcdoc="<p>We share your data with partners.</p>"></iframe>'
    await page.set_content(with_dialog(inside=CONFIRM, behind=BEHIND + PAGE_FORM + frame))
    while len(page.frames) < 2:
        await page.wait_for_timeout(50)
    await observe(page)
    assert "share your data" not in await words(page)
    await page.evaluate("window.__jobpilotHarness.touched.add(document.getElementById('first'))")
    assert "share your data" in await words(page)


@pytest.mark.parametrize("box", [
    '<span id="n">Follow Example for news</span>'
    '<input type="checkbox" aria-labelledby="n" checked>',
    '<span id="n">Follow Example for news</span>'
    '<span role="switch" aria-checked="true" aria-labelledby="n"></span>',
])
async def test_a_ticked_box_named_by_another_element_is_read_by_that_name(page, box):  # noqa: F811
    await page.set_content(with_dialog(inside=FORM.replace("<button>", box + "<button>")))
    assert (await u.read_page(page)).ticked == ["Follow Example for news"]
    assert u.ticked_again(["Follow Example for news"], ["Follow Example for news"])
    assert u.ticked_again(["Updates\nE-mail"], ["E-mail"])  # a short name under a title


async def test_a_list_of_stored_files_that_is_not_shown_counts_for_nothing(page):  # noqa: F811
    """Proven by a review: a hidden list that names each file twice hid a caption."""
    cards = "".join(
        f'<div><label><input type="radio" name="r" aria-label="{name}"{mark}>{name}</label>'
        f"<span>{name}</span></div>"
        for name, mark in (("CV_2024.pdf", ""), ("my_cv.pdf", " checked")))
    for style, listed in (("", True), (' style="display:none"', False)):
        await page.set_content(with_dialog(
            inside=f"<div{style}>{cards}</div><p>Cover letter</p><p>CV_2024.pdf</p>" + FORM))
        read = await u.read_page(page)
        assert bool(read.listed) is listed
        assert u.names_outside_lists(read.words, read.listed) == ["cv_2024.pdf"]


# ── Proven by a fourth review ────────────────────────────────────────────────

DRAWN_AGAIN = (
    "<form id='page'><label>First name <input id='first'></label>"
    "<input type='hidden' name='marketing_consent' value='yes'>"
    "<p>You join our talent pool and receive marketing messages.</p></form>"
    "<dialog id='d'><button>Submit application</button></dialog>"
)
REDRAW = ("const p = document.getElementById('page'); p.replaceWith(p.cloneNode(true)); "
          "document.getElementById('d').showModal()")


@pytest.mark.parametrize("worked", [True, False])
async def test_a_page_where_jobpilot_worked_is_read_whole_also_when_it_is_drawn_again(
    page, worked  # noqa: F811
):
    """The field that JobPilot filled is replaced by a copy when the dialog opens."""
    await page.set_content(DRAWN_AGAIN)
    await observe(page)
    if worked:
        await execute.note_work(page, await page.query_selector("#first"))
    await page.evaluate(REDRAW)
    read = await u.read_page(page)
    assert ("talent pool" in "\n".join(read.words)) is worked
    assert ("marketing_consent" in read.unlisted) is worked
    assert bool(u.accepted_by_sending(read.words)) is worked


async def test_only_a_field_outside_every_modal_dialog_makes_the_page_the_form(page):  # noqa: F811
    await page.set_content("<button id='b'>Easy Apply</button><a id='a' href='#'>Jobs</a>"
                           + with_dialog())
    for selector in ("#b", "#a", "#first"):
        await execute.note_work(page, await page.query_selector(selector))
    assert not execute.worked_outside(page)
    await page.evaluate(
        "document.body.insertAdjacentHTML('afterbegin', '<label id=l>City <input></label>')")
    await execute.note_work(page, await page.query_selector("#l"))
    assert execute.worked_outside(page)


def test_a_box_that_is_ticked_again_is_found_whatever_stands_between_its_words():
    """The page reader spaces a label with a link in it in another way than the page does."""
    assert u.ticked_again(["Subscribe to our newsletter ."], ["Subscribe to our newsletter."])
    assert u.ticked_again(["Subscribe to our\nnewsletter"], [" Subscribe to our newsletter. "])
    assert not u.ticked_again(["Subscribe to our newsletter"], ["Follow Example"])


def cards(names, group, checked=""):
    return "".join(
        f'<div class="card"><span>{name}</span><input type="radio" name="{group}" '
        f'aria-label="{name}"{" checked" if name == checked else ""}></div>' for name in names)


@pytest.mark.parametrize("caption, outside", [
    ("<h3>Cover letter</h3><p>CV_2024.pdf</p><p>Other files</p>", ["cv_2024.pdf"]), ("", []),
])
async def test_a_caption_between_two_lists_of_stored_files_is_no_entry_of_one(
    page, caption, outside  # noqa: F811
):
    await page.set_content(with_dialog(
        inside=f"<fieldset>{cards(['CV_2024.pdf', 'my_cv.pdf'], 'cv', 'my_cv.pdf')}</fieldset>"
               f"{caption}{cards(['CV_2024.pdf', 'CV_2023.pdf'], 'other')}" + FORM))
    read = await u.read_page(page)
    assert u.names_outside_lists(read.words, read.listed) == outside


async def test_a_list_behind_the_dialog_does_not_pay_for_a_name_in_the_dialog(page):  # noqa: F811
    behind = BEHIND + f"<main><h2>My documents</h2>{cards(['CV_2024.pdf', 'CV_2023.pdf'], 'doc')}"
    await page.set_content(with_dialog(
        inside="<h4>Cover letter</h4><p>CV_2024.pdf</p>" + FORM, behind=behind + "</main>"))
    read = await u.read_page(page)
    assert read.listed == []
    assert u.names_outside_lists(read.words, read.listed) == ["cv_2024.pdf"]


@pytest.mark.parametrize("line", [
    "Your profile will be shared with our partner companies.",
    "Your contact info will be shared with recruitment agencies and other employers.",
    "Votre profil sera transmis à nos partenaires.",
    "Ihr Profil wird an Partner weitergegeben.",
    "Your responses are shared with third parties.",
    "Your name, photo and mobile number are passed on to partner agencies.",
    # Proven by a fifth review: without "your".
    "The information you provide will be shared with our partner companies and agencies.",
    "All personal data collected here is transferred to our partner companies.",
    "Les informations que vous fournissez sont transmises à nos partenaires.",
])
def test_a_line_about_what_is_the_applicants_counts_behind_the_dialog(line):
    assert u.about_applying([line]) == [line]
    assert u.accepted_by_sending([line])


CHOSEN = [
    ("<fieldset><legend>Who can see my profile</legend><label><input type='radio' name='v' "
     "checked> Share my profile with all employers and partners</label><label><input "
     "type='radio' name='v'> Nobody</label></fieldset>",
     "Who can see my profile: Share my profile with all employers and partners"),
    ("<fieldset><legend>Share my profile with partner companies?</legend><label><input "
     "type='radio' name='v' checked> Yes</label></fieldset>",
     "Share my profile with partner companies?: Yes"),
    ("<div role='radiogroup' aria-label='Marketing e-mails from partners'><span role='radio' "
     "aria-checked='true'>Send them to me</span></div>",
     "Marketing e-mails from partners: Send them to me"),
    ("<button aria-pressed='true'>Share my CV with recruitment agencies</button>",
     "Share my CV with recruitment agencies"),
    ("<label>Newsletter and offers of our partners <select><option>Never</option>"
     "<option selected>Every week</option></select></label>",
     "Newsletter and offers of our partners: Every week"),
]


@pytest.mark.parametrize("control, line", CHOSEN)
async def test_what_is_chosen_behind_the_dialog_is_judged_by_its_words(
    page, control, line  # noqa: F811
):
    await page.set_content(with_dialog(behind=f"<footer>{control}</footer>"))
    read = await u.read_page(page)
    assert line in read.beyond
    assert u.accepted_by_sending([line])
    before = read.signature
    await page.evaluate("document.querySelector('footer').replaceChildren()")
    assert (await u.read_page(page)).signature != before


async def test_a_plain_choice_behind_the_dialog_holds_nothing(page):  # noqa: F811
    await page.set_content(with_dialog(
        behind=BEHIND + "<button aria-pressed='true'>Saved</button><label><input type='radio' "
                        "checked> Most recent</label>"))
    read = await u.read_page(page)
    assert read.beyond == ["Select language: English", "Saved", "Most recent"]
    assert not u.accepted_by_sending(read.beyond) and not read.unlisted


@pytest.mark.parametrize("label", ["Make my profile searchable", "Let hiring managers call me",
                                   "Save my answers for next time"])
async def test_a_box_that_is_ticked_behind_the_dialog_is_a_value_nobody_was_shown(
    page, label  # noqa: F811
):
    await page.set_content(with_dialog(
        behind=f"<footer><label><input type='checkbox' checked> {label}</label></footer>"))
    read = await u.read_page(page)
    assert read.unlisted == [f"{label} (ticked behind the dialog)"]


NOTICE_SHOWN = (
    "<p>Application powered by LinkedIn. Your answers and resume will be saved to simplify "
    "future applications and personalize your experience. <a href='/help/'>Learn more</a> about "
    "how LinkedIn uses your data in AI-Assisted features that connect hirers and job seekers. "
    "<a href='/legal/'>Notice of Employment Rights</a></p>"
)
MORE = "Hiring teams of all LinkedIn customers can view them for five years."


def reviewed(after="", before="", style=""):
    """The last step of a job site's form, with its notice at the end."""
    return with_dialog(
        f"<style>{style}</style><h3>Review your application</h3><p>Email address</p>{before}"
        f"<input type='checkbox' id='follow'><label for='follow'>Follow Example</label>"
        f"<div id='notice'>{NOTICE_SHOWN}</div>{after}"
        "<footer><button>Back</button><button>Submit application</button></footer>")


@pytest.fixture
def on_linkedin(monkeypatch):
    monkeypatch.setattr(u, "own_page", lambda url: "linkedin")


@pytest.mark.parametrize("html, beside", [
    (reviewed(), []),
    # A sentence after it, in a block of its own or in the block of the notice.
    (reviewed(after=f"<p>{MORE}</p>"), [MORE]),
    (reviewed().replace("Rights</a></p>", f"Rights</a> {MORE}</p>"), [MORE]),
    # As the name of a link, as a label of no field, and drawn by a style sheet.
    (reviewed(after=f"<p><a href='/x'>{MORE}</a></p>"), [MORE]),
    (reviewed(after=f"<label>{MORE}</label>"), [MORE]),
    (reviewed(style=f"#notice::after {{ content: '{MORE}' }}"), [MORE]),
    # Before it in the code, and drawn under it.
    (reviewed(before=f"<p id='late'>{MORE}</p>",
              style="form, dialog { display: flex; flex-direction: column } #late { order: 9 }"
                    " #notice { order: 8 } footer { order: 10 }"), [MORE]),
    # The label of a field is its name; a part of the notice once more is beside the notice.
    (reviewed(after="<label>City <input></label>"), []),
    (reviewed(after="<p>Notice of Employment Rights</p>"), ["Notice of Employment Rights"]),
])
async def test_nothing_but_the_notice_stands_beside_the_notice_of_the_site(
    page, on_linkedin, html, beside  # noqa: F811
):
    await page.set_content(html)
    assert (await u.read_page(page)).beside_notice == beside


async def test_what_a_frame_says_beside_the_notice_counts(page, on_linkedin):  # noqa: F811
    await page.set_content(reviewed(after=f'<iframe srcdoc="<p>{MORE}</p>"></iframe>'))
    await page.frames[-1].wait_for_load_state()
    assert (await u.read_page(page)).beside_notice == [MORE]


async def test_a_notice_that_is_not_shown_or_of_another_site_is_none(page, monkeypatch):  # noqa: F811
    await page.set_content(reviewed())
    assert (await u.read_page(page)).beside_notice is None  # no page of that job site
    monkeypatch.setattr(u, "own_page", lambda url: "linkedin")
    await page.set_content(reviewed().replace(NOTICE_SHOWN, "<p>Thank you.</p>"))
    assert (await u.read_page(page)).beside_notice is None


def test_a_count_under_a_line_that_gives_it_to_the_applicant_is_what_he_gets():
    given = ["Every week you get by e-mail\n5 alerts"]
    assert u.accepted_by_sending(given, measured=True) == [
        "every week you get by e-mail: 5 alerts"]
    assert u.conditions(given, measured=True) == ["Every week you get by e-mail\n5 alerts"]
    assert u.accepted_by_sending(given) and u.conditions(given)  # on any other page as well
    assert u.accepted_by_sending(["Vous recevez chaque semaine\n3 alertes"], measured=True)
    # Proven by a fifth review: two lines above it, and how it comes.
    assert u.accepted_by_sending(["On Mondays by e-mail\n5 alerts"], measured=True)
    assert u.accepted_by_sending(["Every week you get\nBy post\n5 alerts"], measured=True)
    kept = u.conditions(["Good luck.\nEvery week you get\nBy post\n5 alerts"], measured=True)
    assert kept == ["Every week you get\nBy post\n5 alerts"]
    assert u.accepted_by_sending(kept, measured=True) and u.accepted_by_sending(kept)
    for counter in ("Apply to Example\n1 notification", "1/4 pages\n1 notification",
                    "Apply to Example\n1/4 pages\n1 notification",
                    "Your job application progress is at 33 percent.\n1 notification"):
        assert not u.accepted_by_sending([counter], measured=True)
        assert not u.conditions([counter], measured=True)


@pytest.mark.parametrize("opened, asks", [("show()", True), ("showModal()", True)])
async def test_a_sign_up_in_a_modal_dialog_is_asked_for_what_stands_behind_it(
    page, opened, asks  # noqa: F811
):
    await page.set_content(with_dialog(
        inside="<form><label>E-mail <input type='email'></label><label>Password <input "
               "type='password'></label><button>Create account</button></form>",
        behind="<p>By creating an account you agree to receive marketing e-mails.</p>",
        opened=opened))
    assert bool(await u.account_asks_more(page)) is asks


async def test_a_sign_up_is_asked_for_a_count_on_every_site(
    page, monkeypatch  # noqa: F811
):
    """Also on a job site that was read live: what a sign-up page excused is kept nowhere."""
    await page.set_content(
        "<p>Welcome</p><p>Job board</p><p>10 alerts</p><form><label>E-mail <input "
        "type='email'></label><label>Password <input type='password'></label>"
        "<button>Create account</button></form>")
    assert "10 alerts" in " ".join(await u.account_asks_more(page))
    monkeypatch.setattr(site_policy, "dialog_form", DIALOG_FORM)
    assert "10 alerts" in " ".join(await u.account_asks_more(page))


# ── Proven by a fifth review ─────────────────────────────────────────────────

def test_only_the_own_form_of_a_job_site_that_was_read_live_is_a_dialog_form():
    assert DIALOG_FORM("https://www.linkedin.com/jobs/view/1/")
    assert u.own_page("https://fr.linkedin.com/jobs/view/1/") == "linkedin"
    for url in ("https://jobs.example.com/apply", "https://fr.indeed.com/viewjob?jk=1",
                "https://linkedin.example.com/apply", "https://notlinkedin.com/apply",
                "http://www.linkedin.com/jobs/view/1/", "about:blank"):
        assert not DIALOG_FORM(url)


async def test_on_every_other_site_a_page_with_a_modal_dialog_is_read_whole(
    page, monkeypatch  # noqa: F811
):
    hidden = '<input type="hidden" name="marketing_consent" value="yes">'
    await page.set_content(with_dialog(behind=BEHIND + hidden + "<p>You join our talent pool.</p>"))
    assert "talent pool" not in await words(page)
    monkeypatch.setattr(site_policy, "dialog_form", DIALOG_FORM)
    read = await u.read_page(page)
    assert "talent pool" in "\n".join(read.words) and "Premium" in "\n".join(read.words)
    assert read.unlisted == ["marketing_consent"] and not read.behind


async def test_a_press_that_answers_or_uploads_outside_the_dialog_makes_the_page_the_form(
    page  # noqa: F811
):
    await page.set_content("<button id='yes'>Yes</button>"
                           + with_dialog(inside=FORM + "<button id='in'>Yes</button>"))
    await execute.note_work(page, await page.query_selector("#yes"))
    await execute.note_work(page, await page.query_selector("#in"), True)
    assert not execute.worked_outside(page)
    await execute.note_work(page, await page.query_selector("#yes"), True)
    assert execute.worked_outside(page)


SUBSCRIBES = "We subscribe you to the newsletter and marketing e-mails."


@pytest.mark.parametrize("block, kept", [
    (f"<h4>When you apply</h4><ul><li>{SUBSCRIBES}</li></ul>", True),
    (f"<p>When you apply:</p><ul><li>We keep you posted.</li><li>We wish you luck.</li>"
     f"<li>{SUBSCRIBES}</li></ul>", True),
    (f"<h4>Your profile</h4><p>Good to know.</p><p>{SUBSCRIBES}</p>", True),
    (f"<table><tr><th>By applying</th><td>{SUBSCRIBES}</td></tr></table>", True),
    # A heading below it in rank does not end its block; one of its rank does.
    (f"<h3>When you apply</h3><h4>News</h4><p>{SUBSCRIBES}</p>", True),
    (f"<h4>When you apply</h4><p>Good luck.</p><h4>Our news</h4><p>{SUBSCRIBES}</p>", False),
    (f"<h4>When you apply</h4><p>Good luck.</p><h2>Our news</h2><p>{SUBSCRIBES}</p>", False),
    (f"<h4>Our news</h4><p>{SUBSCRIBES}</p><p>Good luck when you apply.</p>", False),
])
async def test_what_stands_under_a_heading_about_applying_is_judged_with_it(
    page, block, kept  # noqa: F811
):
    await page.set_content(with_dialog(behind=f"{BEHIND}<main>{block}</main><h2>Jobs</h2>"
                                              "<p>Engineer</p>"))
    read = await u.read_page(page)
    assert (SUBSCRIBES in read.beyond) is kept
    assert bool(u.accepted_by_sending(read.beyond)) is kept
    assert "Engineer" not in read.beyond and "\ue004" not in "\n".join(read.beyond)


def test_the_buttons_of_a_sites_own_page_bear_no_mark():
    assert u.about_applying(["Tailor my resume\nMy jobs\nMy Network\nShow my profile"]) == []


CHOSEN_IN_A_LIST = "Share my profile with all employers and partners"


@pytest.mark.parametrize("control", [
    f"<div role='listbox' aria-label='Who sees me'><div role='option' aria-selected='true'>"
    f"{CHOSEN_IN_A_LIST}</div><div role='option'>Nobody</div></div>",
    f"<div role='menu'><div role='menuitemradio' aria-checked='true'>{CHOSEN_IN_A_LIST}</div>"
    "</div>",
])
async def test_an_entry_of_a_list_that_is_chosen_behind_the_dialog_is_judged(
    page, control  # noqa: F811
):
    await page.set_content(with_dialog(behind=f"<footer>{control}</footer>"))
    read = await u.read_page(page)
    assert any(CHOSEN_IN_A_LIST in line for line in read.chosen_behind)
    assert u.accepted_by_sending(read.beyond)


async def test_a_frame_behind_the_dialog_is_read_as_the_page_behind_it_is(page):  # noqa: F811
    inner = (
        "<fieldset><legend>Who sees me</legend><label><input type=radio name=v checked> "
        f"{CHOSEN_IN_A_LIST}</label></fieldset><label><input type=checkbox checked> Call me"
        "</label><input type=hidden name=marketing_consent value=yes>"
        f"<h4>When you apply</h4><p>{SUBSCRIBES}</p><p><a href=/x>Premium</a></p>")
    await page.set_content(with_dialog(behind=f'{BEHIND}<iframe srcdoc="{inner}"></iframe>'))
    await page.frames[-1].wait_for_load_state()
    read = await u.read_page(page)
    assert f"Who sees me: {CHOSEN_IN_A_LIST}" in read.beyond and SUBSCRIBES in read.beyond
    assert read.unlisted == ["Call me (ticked behind the dialog)",
                             "marketing_consent (hidden behind the dialog)"]
    assert "Who sees me" not in "\n".join(read.words)


async def test_a_box_that_is_ticked_is_read_by_every_name_it_has(page):  # noqa: F811
    """The page reader names a box by its `aria-label`, the page by its label."""
    await page.set_content("<input type='checkbox' id='f' checked aria-label='Subscribe to our "
                           "newsletter'><label for='f'>E-mail</label>")
    read = await u.read_page(page)
    assert read.ticked == ["E-mail"]
    assert not u.ticked_again(["Subscribe to our newsletter"], read.ticked)
    assert u.ticked_again(["Subscribe to our newsletter"], [*read.ticked, *read.ticked_also])


@pytest.mark.parametrize("other", [
    # The letter that is set, and one other file to change it for, in a box of their own.
    "<section><h4>Cover letter</h4><p>CV_2024.pdf</p><h4>Change it</h4>"
    + cards(["CV_2024.pdf"], "letter") + "</section>",
    # A caption in the card of another file.
    '<div class="card"><p>Cover letter</p><p>CV_2024.pdf</p><span>CV_2023.pdf</span>'
    '<input type="radio" name="letter" aria-label="CV_2023.pdf"></div>',
])
async def test_a_box_that_names_a_file_twice_or_two_files_is_no_entry_of_a_list(
    page, other  # noqa: F811
):
    await page.set_content(with_dialog(
        inside=f"<fieldset>{cards(['CV_2024.pdf', 'my_cv.pdf'], 'cv', 'my_cv.pdf')}</fieldset>"
               f"{other}" + FORM))
    read = await u.read_page(page)
    assert "cv_2024.pdf" in u.names_outside_lists(read.words, read.listed)


async def test_a_stored_file_chosen_out_of_sight_is_known_by_its_choice(page):  # noqa: F811
    await page.set_content(
        "<div style='position:absolute;left:-9999px'>"
        + cards(["CV_Old.pdf", "CV_2023.pdf"], "letter", "CV_Old.pdf") + "</div>" + FORM)
    await observe(page)
    read = await u.read_page(page)
    assert read.unlisted == ["CV_Old.pdf"]
    [(frame, document, node, name)] = read.unlisted_files
    files = await page.evaluate(agent._STORED_FILES)
    assert (frame, name) == (page.main_frame, "CV_Old.pdf")
    assert node == next(entry["node"] for entry in files if entry["checked"])
    assert document == await page.evaluate("performance.timeOrigin")


# ── Proven by a sixth review: on a site that was not read live ──────────────────

async def test_on_another_site_a_modal_dialog_hides_nothing_from_the_page_reader(
    page, monkeypatch  # noqa: F811
):
    """There a choice that the site made behind the dialog went out unseen, and a field in
    the dialog lost the heading of the page: "Emergency contact", then "First name"."""
    monkeypatch.setattr(site_policy, "dialog_form", DIALOG_FORM)
    await page.set_content(with_dialog(behind=(
        "<h2>Emergency contact</h2><div role='radiogroup' aria-label='Do you need a visa?'>"
        "<div role='radio' tabindex='0' aria-checked='true'>No</div></div>")))
    snap = await observe(page)
    assert "Emergency contact" in snap["text"]
    assert [c["label"] for c in snap["covered"]] == ["No"]  # seen, and under the dialog
    first = next(a for a in snap["actions"] if a.get("full_label") == "First name")
    above = await u.titles_above(page.main_frame, first["node"])
    assert "Emergency contact" in " ".join(
        [*above["inside"], *above["outside"], *above["sentence"]])


@pytest.mark.parametrize("host, whole", [("www.linkedin.com", True), ("jobs.example.com", True)])
async def test_a_frame_of_another_site_is_read_whole_on_a_page_of_the_site(
    page, monkeypatch, host, whole  # noqa: F811
):
    """An employer's frame with a dialog of its own: what stands behind that dialog is read
    as the words of the form, also where the page around it is the site's own."""
    monkeypatch.setattr(site_policy, "dialog_form", DIALOG_FORM)
    inner = ("<p>We subscribe you to the newsletter and marketing e-mails.</p><dialog id='d'>"
             + FORM + "</dialog><script>document.getElementById('d').showModal()</script>")

    async def serve(route):
        own = "careers.example.com" not in route.request.url
        await route.fulfill(content_type="text/html", body=(
            "<p>A job</p><iframe src='https://careers.example.com/f'></iframe>" if own else inner))

    await page.route("**/*", serve)
    await page.goto(f"https://{host}/x")
    frame = page.frames[1]
    await frame.wait_for_selector("dialog[open]")
    assert site_policy.by_dialog(page.main_frame) is (host == "www.linkedin.com")
    assert not site_policy.by_dialog(frame)
    read = await u.read_page(page)
    assert ("subscribe" in " ".join(read.words)) is whole and not read.behind


async def test_a_frame_without_an_address_is_of_the_page_that_holds_it(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: url.startswith("https://www."))

    async def serve(route):
        await route.fulfill(content_type="text/html", body="<iframe srcdoc='<p>x</p>'></iframe>")

    await page.route("**/*", serve)
    await page.goto("https://www.example.com/x")
    assert site_policy.by_dialog(page.frames[1])


# ── Proven by an eighth review: pages of two sites ───────────────────────────────────────────

def framed(*addresses):
    """A frame whose address is the last one, in frames of the addresses before it."""
    frame = None
    for address in addresses:
        frame = SimpleNamespace(url=address, parent_frame=frame)
    return frame


@pytest.mark.parametrize("addresses, own", [
    (["https://www.linkedin.com/jobs/view/1"], True),
    (["https://www.linkedin.com/jobs/view/1", "https://www.linkedin.com/preload/"], True),
    (["https://www.linkedin.com/jobs/view/1", "about:srcdoc"], True),
    (["https://www.linkedin.com/jobs/view/1", "about:blank", "https://www.linkedin.com/w"], True),
    # A frame of the job site on an employer's page is the employer's to place.
    (["https://jobs.example.org/apply", "https://www.linkedin.com/w"], False),
    (["https://jobs.example.org/apply", "about:srcdoc", "https://www.linkedin.com/w"], False),
    (["https://www.linkedin.com/jobs/view/1", "https://jobs.example.org/f",
      "https://www.linkedin.com/w"], False),
    # A frame of another site on a page of the job site, and a frame with no address.
    (["https://www.linkedin.com/jobs/view/1", "https://jobs.example.org/f"], False),
    (["https://www.linkedin.com/jobs/view/1", "https://jobs.example.org/f", "about:srcdoc"],
     False),
    (["https://www.linkedin.com/jobs/view/1", ""], False),
    (["about:blank"], False),
])
def test_a_frame_is_read_by_its_dialog_only_with_every_frame_above_it_of_the_job_site(
    monkeypatch, addresses, own
):
    monkeypatch.setattr(site_policy, "dialog_form", DIALOG_FORM)
    assert site_policy.by_dialog(framed(*addresses)) is own


COUNTED = "Included in your application\n10 alerts"
RANGE = "$90K/yr - $120K/yr"


def test_a_line_of_a_step_is_excused_only_where_step_and_send_are_of_the_job_site():
    on_the_site = u.PageRead(words=[COUNTED, RANGE])
    kept, always, elsewhere = u.step_lines(on_the_site, True)
    assert (kept, always) == ([], []) and len(elsewhere) == 2
    assert not u.accepted_by_sending(u.lines_apart(always, elsewhere, True))
    assert len(u.accepted_by_sending(u.lines_apart(always, elsewhere, False))) == 2
    # A step on any other page: judged so at every send, on the job site as well.
    kept, always, elsewhere = u.step_lines(on_the_site, False)
    assert kept == always and len(always) == 2 and elsewhere == []
    assert len(u.accepted_by_sending(u.lines_apart(always, elsewhere, True))) == 2
    # A frame of another site on a page of the job site: its words, at every send.
    framed_in = u.PageRead(words=["Apply to Example", COUNTED], foreign=[COUNTED])
    kept, always, elsewhere = u.step_lines(framed_in, True)
    assert kept == [] and len(always) == 1 and "10 alerts" in always[0]
    assert u.accepted_by_sending(u.lines_apart(always, elsewhere, True))


def test_what_a_frame_of_another_site_shows_behind_the_dialog_is_priced_as_on_any_page():
    read = u.PageRead(shown_behind=[RANGE], shown_foreign=[RANGE, "Costs 20.50 EUR per month."])
    assert read.apart == [RANGE, "Costs 20.50 EUR per month."]
    assert RANGE not in u.priced(read.shown_behind)


async def test_a_frame_of_another_site_on_a_sign_up_page_of_the_job_site_is_judged_as_any_page(
    page, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: "example.org" not in url)
    await page.route("https://frames.example.org/f", lambda route: route.fulfill(
        content_type="text/html", body="<p>Welcome</p><p>Job board</p><p>10 alerts</p>"))
    await page.set_content(
        "<form><label>E-mail <input type='email'></label><label>Password <input "
        "type='password'></label><button>Create account</button></form>"
        '<iframe width="300" height="80" src="https://frames.example.org/f"></iframe>')
    await page.frame_locator("iframe").locator("text=10 alerts").wait_for()
    assert "10 alerts" in " ".join(await u.account_asks_more(page))
    await page.unroute("https://frames.example.org/f")


# ── Proven by a ninth review: a form of two sites ────────────────────────────────────────────

@pytest.mark.parametrize("frame, mixed", [
    ('<iframe width="300" height="80" src="https://frames.example.org/f"></iframe>', True),
    # As the frames of other sites stand on the live form: with no box that anybody sees.
    ('<iframe style="display:none" src="https://frames.example.org/f"></iframe>', False),
    ('<iframe width="0" height="0" style="border:0" src="https://frames.example.org/f">'
     "</iframe>", False),
    # A box of a few pixels is a box: what it shows cannot be told from here.
    ('<iframe width="1" height="1" src="https://frames.example.org/f"></iframe>', True),
    ('<iframe style="visibility:hidden" width="100" height="100" '
     'src="https://frames.example.org/f"></iframe>', False),
    # A frame that is only transparent has its box: what it does there cannot be told.
    ('<div style="opacity:0"><iframe width="300" height="80" '
     'src="https://frames.example.org/f"></iframe></div>', True),
    ("", False),
])
async def test_a_frame_of_another_site_that_is_shown_makes_a_page_of_two_sites(
    page, monkeypatch, frame, mixed  # noqa: F811
):
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: "example.org" not in url)
    await page.route("https://frames.example.org/f", lambda route: route.fulfill(
        content_type="text/html", body="<p>Hello</p>"))
    await page.set_content("<form><label>First name <input></label></form>" + frame)
    if frame:
        await page.wait_for_function("document.querySelector('iframe').contentWindow.length === 0")
        await page.frames[-1].wait_for_load_state()
    read = await u.read_page(page)
    assert read.mixed is mixed and read.narrowed is False
    await page.unroute("https://frames.example.org/f")


async def test_a_modal_dialog_of_the_job_site_narrows_what_is_read(page):  # noqa: F811
    await page.set_content(with_dialog(behind=BEHIND))
    assert (await u.read_page(page)).narrowed is True



# Proven by a tenth review: the readers of a page did not agree on what a dialog narrows.
OPENED = "<script>document.querySelector('dialog').showModal()</script>"
IN_SHADOW = ("<div id='h'></div><script>const r = document.getElementById('h').attachShadow("
             "{mode: 'open'}); r.innerHTML = '<dialog><p>Hi</p></dialog>'; "
             "r.querySelector('dialog').showModal()</script>")


@pytest.mark.parametrize("html, by_dialog, stands", [
    ("<dialog><p>Hi</p></dialog>" + OPENED, True, True),
    (IN_SHADOW, True, True),
    # Two of them: the send check reads such a page whole, the page reader may not.
    ("<dialog><p>Hi</p></dialog>" + OPENED + IN_SHADOW, True, True),
    ("<dialog open><p>Hi</p></dialog>", True, False),  # open, and not modal
    ("<p>Hi</p>", True, False),
    ("<dialog><p>Hi</p></dialog>" + OPENED, False, False),  # not a page read by its dialog
])
async def test_a_modal_dialog_on_a_page_read_by_its_dialog_is_noted(
    page, monkeypatch, html, by_dialog, stands  # noqa: F811
):
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: by_dialog)
    await page.set_content(html)
    assert await u.dialog_open(page) is stands
    assert (await u.read_page(page)).narrowed is stands


async def test_a_frame_of_another_site_that_gets_its_box_changes_the_page(
    page, monkeypatch  # noqa: F811
):
    """Between the check and the click: the last look compares what was judged."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: "example.org" not in url)
    await page.route("https://frames.example.org/f", lambda route: route.fulfill(
        content_type="text/html", body="<p>Hello</p>"))
    await page.set_content(
        "<form><label>First name <input></label></form>"
        '<iframe style="visibility:hidden" width="300" height="80" '
        'src="https://frames.example.org/f"></iframe>')
    await page.frames[-1].wait_for_load_state()
    before = await u.read_page(page)
    await page.evaluate("document.querySelector('iframe').style.visibility = 'visible'")
    after = await u.read_page(page)
    assert (before.mixed, after.mixed) == (False, True) and before.signature != after.signature
    await page.unroute("https://frames.example.org/f")


# Proven by a twelfth review: the tab is watched, not only looked at.
async def test_a_tab_is_noted_for_each_address_of_another_site_that_it_stands_on(
    page, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: "job.example.org" in url)
    for host in ("job.example.org", "other.example.org"):
        await page.route(f"https://{host}/**", lambda route: route.fulfill(
            content_type="text/html", body="<p>Hello</p>"))
    await page.goto("about:blank")
    assert site_policy.stood_elsewhere(page) or page in site_policy._WATCHED  # unknown: yes
    site_policy._WATCHED.discard(page), site_policy._ELSEWHERE.discard(page)
    assert site_policy.stood_elsewhere(page)  # a tab that nobody watched
    site_policy.watch(page)
    assert not site_policy.stood_elsewhere(page)  # the empty tab is of no site
    await page.goto("https://job.example.org/a")
    assert not site_policy.stood_elsewhere(page)
    # A frame of another site is not an address of the tab: `of_two_sites` judges its box.
    await page.set_content('<iframe src="https://other.example.org/f"></iframe>')
    await page.frames[-1].wait_for_load_state()
    assert not site_policy.stood_elsewhere(page)
    await page.goto("https://other.example.org/b")
    assert site_policy.stood_elsewhere(page)
    await page.goto("https://job.example.org/c")
    assert site_policy.stood_elsewhere(page)  # for good
    site_policy._WATCHED.discard(page), site_policy._ELSEWHERE.discard(page)
    await page.unroute("https://job.example.org/**")
    await page.unroute("https://other.example.org/**")


async def test_the_page_reader_says_that_a_dialog_narrowed_it(page):  # noqa: F811
    from backend.applier.harness.snapshot import observe

    await page.set_content(with_dialog(behind=BEHIND))
    assert [state["narrowed"] for state in (await observe(page))["frames"]] == [True]
    await page.set_content("<form><label>First name <input></label></form>")
    assert [state["narrowed"] for state in (await observe(page))["frames"]] == [False]



# ── The button that closes the box of the form (live, 2026-12-30) ────────────────────────────

STEP = ("<h2>Apply to Example</h2><progress value='25' max='100'></progress>"
        "<label>Phone <input id='phone'></label><button>Next</button>")


def offered_buttons(snap) -> list[str]:
    run = SimpleNamespace(excluded=set(), skipped_clicks=set(), chain=None)
    return [a["label"] for a in agent._Run.offered(run, snap)["actions"] if a["kind"] == "click"]


@pytest.mark.parametrize("close", [
    "<button aria-label='Dismiss'><svg></svg></button>",
    "<button>Close</button>",
    "<button aria-label='Fermer'>×</button>",
    "<button>×</button>",
])
async def test_the_button_that_closes_the_box_of_the_form_is_not_offered(page, close):  # noqa: F811
    await page.set_content(with_dialog(close + STEP))
    buttons = offered_buttons(await observe(page))
    assert "Next" in buttons and not {"Dismiss", "Close", "Fermer", "×"} & set(buttons)


@pytest.mark.parametrize("inside, kept", [
    # A box without a form: closing it is how the form behind it is reached.
    ("<button aria-label='Dismiss'></button><p>Save this application?</p>"
     "<button>Discard</button><button>Save</button>", "Dismiss"),
    # One field and no sign of an application: a box over the form (a newsletter).
    ("<button>Close</button><label>Your e-mail <input type='email'></label>"
     "<button>Subscribe</button>", "Close"),
    # The site asks what to do with the application, or for a consent, or for a sign-in.
    ("<h2>Enregistrer cette candidature ?</h2><button>Fermer</button>"
     "<button>Supprimer</button><button>Enregistrer</button>", "Fermer"),
    ("<button>Close</button><label><input type='checkbox'> Statistics</label>"
     "<label><input type='checkbox'> Adverts</label>", "Close"),
    ("<button>×</button><label>E-mail <input type='email'></label>"
     "<label>Password <input type='password'></label>", "×"),
    # The other buttons of the form's box stay.
    ("<button>Back</button>" + STEP, "Back"),
    ("<button>Dismiss this notice</button>" + STEP, "Dismiss this notice"),
])
async def test_other_buttons_of_a_box_stay_offered(page, inside, kept):  # noqa: F811
    await page.set_content(with_dialog(inside))
    assert kept in offered_buttons(await observe(page))


@pytest.mark.parametrize("inside", [
    "<label>CV <input type='file'></label><button>Send</button>",
    "<label>First name <input></label><label>Last name <input></label><button>Send</button>",
    "<h3>Postuler chez Exemple</h3><label>Follow <input type='checkbox'></label>"
    "<button>Send</button>",
])
async def test_a_box_holds_a_form_by_its_fields_or_by_its_title(page, inside):  # noqa: F811
    await page.set_content(with_dialog("<button>Close</button>" + inside))
    assert "Close" not in offered_buttons(await observe(page))
    # The same box that is not modal, on a page that is read whole.
    await page.set_content(with_dialog("<button>Close</button>" + inside, opened="show()"))
    assert "Close" not in offered_buttons(await observe(page))


async def test_a_close_button_outside_any_box_stays_offered(page):  # noqa: F811
    await page.set_content("<button>Close</button>" + FORM + "<label>Last <input></label>")
    assert "Close" in offered_buttons(await observe(page))
