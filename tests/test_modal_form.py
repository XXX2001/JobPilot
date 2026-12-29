"""A form in a dialog that the browser holds modal: nobody can press or fill what stands
outside it, so the send check and the page reader read the dialog (seen live 2026-12-29: a form
that was ready was held over the words of the site's page behind it)."""

from __future__ import annotations

import pytest

from backend.applier.harness import execute
from backend.applier.harness import unattended as u
from backend.applier.harness.snapshot import observe
from tests.test_harness_facts import browser, page  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")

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
    await page.set_content(with_dialog(behind=BEHIND + hidden.replace(' form="f"', "")))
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
    assert bool(u.accepted_by_sending([sentence])) is binds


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
        assert not u.accepted_by_sending([f"{above}\n1 notification"])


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


SHOWN_NOTICE = (
    "Review your application\nApplication powered by LinkedIn. Your answers and resume will be "
    "saved to simplify future applications and personalize your experience.  about how "
    "LinkedIn uses your data in AI-Assisted features that connect hirers and job seekers. "
)


def test_nothing_but_the_notice_follows_the_notice_of_the_site():
    """Without its links, as the page shows it in so many words."""
    assert u.after_notice([SHOWN_NOTICE], "linkedin") == []
    assert u.after_notice(["Step 4", SHOWN_NOTICE + "\n\n"], "linkedin") == []
    more = "Hiring teams of all LinkedIn customers can view them for five years."
    assert u.after_notice([SHOWN_NOTICE + "\n" + more], "linkedin") == [more.lower().rstrip(".")]
    assert u.after_notice([SHOWN_NOTICE + " " + more], "linkedin") == [more.lower().rstrip(".")]
    # Not shown as a text, and on another site.
    assert u.after_notice(["Review your application"], "linkedin")
    assert u.after_notice([SHOWN_NOTICE], "indeed")


def test_a_count_under_a_line_that_gives_it_to_the_applicant_is_what_he_gets():
    given = ["Every week you get by e-mail\n5 alerts"]
    assert u.accepted_by_sending(given) == ["every week you get by e-mail: 5 alerts"]
    assert u.conditions(given) == ["Every week you get by e-mail\n5 alerts"]
    assert u.accepted_by_sending(["Vous recevez chaque semaine\n3 alertes"])
    for counter in ("Apply to Example\n1 notification", "1/4 pages\n1 notification",
                    "Your job application progress is at 33 percent.\n1 notification"):
        assert not u.accepted_by_sending([counter]) and not u.conditions([counter])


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
