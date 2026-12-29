"""A form in a dialog that the browser holds modal: nobody can press or fill what stands
outside it, so the send check and the page reader read the dialog (seen live 2026-12-29: a form
that was ready was held over the words of the site's page behind it)."""

from __future__ import annotations

import pytest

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


SAVED = ("Your answers and resume will be saved to simplify future applications and "
         "personalize your experience.")


@pytest.mark.parametrize("line, allowed, passes", [
    (SAVED, True, True),
    (SAVED, False, False),  # without the owner's permissions
    ("Vos réponses et votre CV seront enregistrés pour vos prochaines candidatures.", True, True),
    # Nothing says "for later applications".
    ("Your resume will be saved.", True, False),
    # A document from before, or one that somebody gets, finds or uses: never.
    ("Your resume is stored on file and will be sent to the employer.", True, False),
    ("We will use your saved resume for future applications.", True, False),
    ("Your resume will be saved for future applications and shared with our partners.", True,
     False),
    ("Your resume will be saved for future applications and can be found by companies.", True,
     False),
    ("Your resume will be saved for future applications and made searchable by hiring managers.",
     True, False),
    ("Your previous CV will be stored and used for future applications.", True, False),
    ("Your existing resume will be saved and attached to future applications.", True, False),
    ("Your resume will be saved for future applications and used to train our AI models.", True,
     False),
    ("Votre CV sera enregistré pour vos prochaines candidatures et proposé aux entreprises.",
     True, False),
])
def test_what_the_site_keeps_passes_only_as_that_and_with_permission(line, allowed, passes):
    held = u.kept_by_the_site([line], keeps=allowed) or u.accepted_by_sending([line])
    assert bool(held) is not passes
    assert bool(u.saved_by_the_site([line])) is (passes or line == SAVED)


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
    ("Follow the status of my application by e-mail", False),
    ("Suivre ma candidature par e-mail", False),
    ("Receive updates about my application status by SMS", False),
    # Nothing in it says that it adds something.
    ("Newsletter and job alerts", False),
])
def test_only_a_box_that_adds_something_is_unticked(label, unticks):
    box = {"kind": "click", "role": "checkbox", "checked": "true", "group_size": 1,
           "full_label": label, "label": label}
    assert bool(u.ticked_offer(box)) is unticks


def test_a_stored_file_is_excused_only_as_an_entry_of_its_list():
    lines = ["PDF CV_2024.pdf 3/16/2026", "Download CV_2024.pdf", "CV_2024.pdf 120 KB",
             "Also attached: CV_2024.pdf", "2023_my_cv.pdf", "my_cv.pdf"]
    assert u.kept_by_the_site(lines, ["my_cv.pdf"], listed=["CV_2024.pdf"]) == [
        "Also attached: CV_2024.pdf", "2023_my_cv.pdf"]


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


async def test_what_stands_behind_the_dialog_is_kept_for_what_it_says_about_applying(page):  # noqa: F811
    behind = BEHIND + "<p>By applying you agree to receive marketing e-mails.</p>"
    await page.set_content(with_dialog(behind=behind))
    read = await u.read_page(page)
    assert u.agreed_behind(read.behind) == ["by applying you agree to receive marketing e-mails"]
    assert not u.accepted_by_sending(read.words)
    await page.set_content(with_dialog())
    assert u.agreed_behind((await u.read_page(page)).behind) == []


async def test_a_control_behind_the_dialog_counts_for_the_last_look(page):  # noqa: F811
    """What it holds may change what a script of the page sends."""
    await page.set_content(with_dialog(
        behind=BEHIND + '<form action="/a"><input type="hidden" id="h" value="1"></form>'))
    first = (await u.read_page(page)).signature
    assert (await u.read_page(page)).signature == first
    await page.evaluate("document.getElementById('h').value = '2'")
    second = (await u.read_page(page)).signature
    assert second != first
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
