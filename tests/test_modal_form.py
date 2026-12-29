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


@pytest.mark.parametrize("line, with_profile, kept", [
    (SAVED, True, False),
    (SAVED, False, True),  # without the owner's permission for the site's profile
    ("Vos réponses et votre CV seront enregistrés pour vos prochaines candidatures.", True, False),
    ("Ihr Lebenslauf wird gespeichert.", True, False),
    # A document from before, or one that goes somewhere: never.
    ("Your resume is stored on file and will be sent to the employer.", True, True),
    ("We will use your saved resume.", True, True),
    ("Your resume will be saved and shared with our partners.", True, True),
    ("Your stored CV will be forwarded to the employer.", True, True),
])
def test_what_the_site_keeps_for_later_passes_only_with_the_profile(line, with_profile, kept):
    assert bool(u.kept_by_the_site([line], profile=with_profile)) is kept
    assert bool(u.saved_by_the_site([line])) is (not kept or line == SAVED)
