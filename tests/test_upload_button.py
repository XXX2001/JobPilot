"""A step that offers stored files and a button that opens the file chooser, with no file
input in the page (seen live 2026-12-29 on the CV step of a job board's own form)."""

from __future__ import annotations

import pytest

from backend.applier import site_policy
from backend.applier.harness import agent
from tests.test_harness_facts import (  # noqa: F401
    ScriptedModel,
    browser,
    page,
    run,
    short_handoffs,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")


def card(name, checked=False, n=0):
    return (
        '<div><div><div><div role="button" tabindex="0"><div><div><p>PDF</p></div><div><div><div>'
        f"<p><span>{name}</span></p></div></div><p>7/9/2026</p></div></div></div>"
        f'<a tabindex="0" href="https://files.invalid/{n}" target="_blank">'
        f'<svg role="img" aria-label="Download {name}"></svg></a></div>'
        f'<div><div aria-label="{name}"><input id="r{n}" aria-label="{name}" tabindex="0" '
        f'type="radio" {"checked" if checked else ""} name="stored"><label for="r{n}"></label>'
        "</div></div></div></div>"
    )


def step(*, takes=True, letter=True):
    """The step as the site draws it; `takes`: whether the upload ends as the chosen file."""
    return (
        "<script>window.sent=0</script><h2>Apply to Example</h2>"
        "<form onsubmit='sent++;return false'><h3>Resume*</h3>"
        "<p>Select or upload a resume in DOC, DOCX, or PDF format that is less than 2MB</p>"
        '<fieldset role="radiogroup"><div><div id="uploaded"></div><div>'
        + card("CV_OLD.pdf", True, 1) + card("Older-cv.pdf", False, 2)
        + '</div></div></fieldset><button type="button" id="up">Upload resume</button>'
        + ("<h3>Cover letter</h3><p>Be sure to include an updated cover letter</p>"
           '<button type="button" id="upl">Upload cover letter</button>' if letter else "")
        + "<label>Known<input></label></form><script>const CARD = " + repr(card("NAME", True, 9))
        + """;
        window.choosers = 0; window.got = {};
        for (const [id, list] of [['up', 'uploaded'], ['upl', null]]) {
          const b = document.getElementById(id); if (!b) continue;
          b.onclick = () => { const i = document.createElement('input'); i.type = 'file';
            window.choosers++;
            i.onchange = () => setTimeout(() => { got[id] = i.files[0].name;
              if (!list || !TAKES) return;
              const old = document.querySelector('input[type=radio]:checked');
              document.getElementById(list).innerHTML = CARD.replaceAll('NAME', i.files[0].name);
              if (TAKES === 'listed') old.checked = true;  // shown, and the old one stays chosen
            }, 300);
            i.click(); }; }
        </script>""".replace("TAKES", {True: "true", False: "false"}.get(takes, repr(takes)))
    )


@pytest.fixture
def cv(tmp_path):
    path = tmp_path / "CV_Ada_Example.pdf"
    path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    return path


async def test_the_cv_of_this_job_goes_in_through_the_upload_button(page, cv):  # noqa: F811
    """Seen live: no upload line in the trace, and "Filled by the site: <a stored file>"."""
    await page.set_content(step())
    model = ScriptedModel([])
    result = await run(page, models=[model], documents={"cv": cv})
    assert result.uploads == ["cv"] and result.stop == "ready"
    assert await page.evaluate(
        "document.querySelector('input[type=radio]:checked').ariaLabel") == cv.name
    assert result.site_filled == [] and not result.open_questions
    assert await page.evaluate("choosers") == 1
    # The stored files are no question for the form model, before or after.
    assert all("pdf" not in e["label"].lower() for seen in model.pages for e in seen["elements"])


async def test_a_page_that_keeps_its_own_file_leaves_the_choice_to_the_owner(page, cv):  # noqa: F811
    """The file was given, the page did not choose it: nothing is claimed."""
    await page.set_content(step(takes=False))
    result = await run(page, [], documents={"cv": cv})
    assert await page.evaluate("choosers") == 1  # pressed once, not at every look
    assert result.site_filled == ["CV_OLD.pdf: CV_OLD.pdf"]


async def test_a_file_that_is_listed_and_not_chosen_leaves_the_choice_to_the_owner(
    page, cv  # noqa: F811
):
    await page.set_content(step(takes="listed"))
    result = await run(page, [], documents={"cv": cv})
    assert cv.name in await page.inner_text("body")
    assert result.site_filled == ["CV_OLD.pdf: CV_OLD.pdf"]


async def test_a_button_that_opens_no_chooser_is_pressed_once(page, cv):  # noqa: F811
    await page.set_content(step().replace(
        '<button type="button" id="up">Upload resume</button>',
        '<button type="button" onclick="window.presses=(window.presses||0)+1">Upload resume'
        "</button>"))
    result = await run(page, [], documents={"cv": cv})
    assert await page.evaluate("presses") == 1 and result.uploads == []


async def test_a_letter_at_hand_goes_in_through_its_own_button(page, cv, tmp_path):  # noqa: F811
    letter = tmp_path / "Letter_Ada_Example.pdf"
    letter.write_bytes(b"%PDF-1.4\n%%EOF\n")
    await page.set_content(step())
    result = await run(page, [],
                       documents={"cv": cv, "letter": letter})
    assert sorted(result.uploads) == ["cv", "letter"]
    assert await page.evaluate("got") == {"up": cv.name, "upl": letter.name}


async def test_without_a_letter_at_hand_the_letter_button_is_left_alone(page, cv):  # noqa: F811
    await page.set_content(step())
    await run(page, [], documents={"cv": cv})
    assert await page.evaluate("got") == {"up": cv.name}


@pytest.mark.parametrize("change", [
    # Two buttons ask for the CV: which one is the form's is not known.
    lambda html: html.replace("<h3>Cover letter</h3>",
                              '<button type="button" onclick="choosers++">Upload CV</button>'),
    # The button also sends.
    lambda html: html.replace(">Upload resume<", ">Upload resume and apply<"),
    # A download, by its word.
    lambda html: html.replace(">Upload resume<", ">Télécharger le CV<"),
])
async def test_a_button_that_is_not_plainly_the_upload_is_not_pressed_by_code(
    page, cv, change  # noqa: F811
):
    await page.set_content(change(step()))
    result = await run(page, [], documents={"cv": cv})
    assert await page.evaluate("choosers") == 0 and result.uploads == []


async def test_a_page_that_is_no_form_gets_no_press(page, cv):  # noqa: F811
    """"Upload resume" on a profile page changes the profile, not an application."""
    await page.set_content(
        "<script>window.sent=0;window.choosers=0</script><h1>Your profile</h1>"
        '<button type="button" onclick="choosers++">Upload resume</button>')
    result = await run(page, [], documents={"cv": cv})
    assert await page.evaluate("choosers") == 0 and result.uploads == []


async def test_a_file_input_is_used_and_the_button_is_left_alone(page, cv):  # noqa: F811
    await page.set_content(step().replace(
        '<button type="button" id="up">Upload resume</button>',
        '<label>Resume<input type="file" id="real"></label>'
        '<button type="button" onclick="choosers++">Upload resume</button>'))
    result = await run(page, [], documents={"cv": cv})
    assert result.uploads == ["cv"] and await page.evaluate("choosers") == 0
    assert await page.evaluate("document.getElementById('real').files[0].name") == cv.name


async def test_an_upload_button_below_the_visible_part_of_its_box_is_brought_into_view(
    page,  # noqa: F811
    cv,
):
    """Seen live 2026-12-29: seven stored files filled a scrolling box and the button stood
    under its visible part. The page reader lists what can be pressed where it stands, so the
    button was not listed, the form model pressed "Next", and the CV of the job never went in.
    """
    html = step(letter=False).replace(
        '<fieldset role="radiogroup">',
        '<div id="box" style="overflow:auto"><fieldset role="radiogroup">',
    ).replace(
        "<label>Known<input></label>",
        "</div><button type=\"button\" onclick=\"document.getElementById('box').innerHTML="
        "'<label>Known<input></label>'\">Next</button>",
    )
    await page.set_content(html)
    # The box ends just above the button: the stored files show, the button does not.
    assert await page.evaluate("""() => { const b = document.getElementById('up'),
        box = document.getElementById('box'), top = e => e.getBoundingClientRect().top;
        box.style.height = (top(b) - top(box) - 4) + 'px';
        return box.contains(b) && top(b) > box.getBoundingClientRect().bottom; }""")
    result = await run(page, [("CLICK", "Next", "none")], documents={"cv": cv})
    assert result.uploads == ["cv"] and await page.evaluate("got") == {"up": cv.name}


async def test_a_hidden_upload_button_is_found_on_a_later_step_of_the_form(page, cv):  # noqa: F811
    """Seen live 2026-12-29: the first step had no upload button, the look "once" was spent
    there, and on the CV step the button under the box was not looked for again."""
    html = step(letter=False).replace(
        '<fieldset role="radiogroup">',
        '<div id="box" style="overflow:auto;display:none"><fieldset role="radiogroup">',
    ).replace(
        "<label>Known<input></label>",
        '</div><p id="bar">Step 1 of 3</p><label id="one">Known<input></label>'
        '<button type="button" onclick="next()">Next</button><script>function next() {'
        " const one = document.getElementById('one'), box = document.getElementById('box'),"
        " b = document.getElementById('up'), top = e => e.getBoundingClientRect().top,"
        " bar = document.getElementById('bar');"
        " if (one) { one.remove(); box.style.display = 'block'; bar.innerText = 'Step 2 of 3';"
        " box.style.height = (top(b) - top(box) - 4) + 'px'; }"
        " else { box.innerHTML = '<label>Later<input></label>';"
        " bar.innerText = 'Step 3 of 3'; } }</script>",
    )
    await page.set_content(html)
    steps = [("TYPE_TEXT", "Known", "known"), ("CLICK", "Next", "none"), ("CLICK", "Next", "none")]
    result = await run(page, steps, documents={"cv": cv})
    assert result.uploads == ["cv"] and await page.evaluate("got") == {"up": cv.name}


async def test_a_list_of_stored_files_in_a_scrolling_box_is_read_whole(page, cv):  # noqa: F811
    """The chosen file may stand out of sight: the list is read in the page, not on screen."""
    html = step().replace(
        '<fieldset role="radiogroup">',
        '<div id="box" style="height:150px;overflow:auto"><fieldset role="radiogroup">',
    ).replace("<h3>Cover letter</h3>", "</div><h3>Cover letter</h3>")
    await page.set_content(html)
    result = await run(page, [], documents={"cv": cv})
    assert result.uploads == ["cv"] and result.site_filled == []


def boxed(html):
    """The files in a box that scrolls, with the upload button under its visible part."""
    return html.replace(
        '<fieldset role="radiogroup">',
        '<div id="box" style="overflow:auto;height:60px"><fieldset role="radiogroup">',
    ).replace("<label>Known<input></label>", "</div><label>Known<input></label>")


COUNT = ("<script>window.reveals = 0; Element.prototype.scrollIntoView = "
         "function () { window.reveals++; };</script>")


async def test_an_upload_button_that_does_not_come_into_view_is_scrolled_to_twice_at_most(
    page, cv  # noqa: F811
):
    """A page that does not answer the scroll is not scrolled to again and again."""
    await page.set_content(boxed(step(letter=False)) + COUNT)
    await run(page, [], documents={"cv": cv})
    assert await page.evaluate("reveals") == 2


async def test_an_upload_button_behind_a_modal_dialog_is_not_looked_for(
    page, cv, monkeypatch  # noqa: F811
):
    """Nobody can press what stands behind it: it is no part of the form that is open."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: True)
    await page.set_content(
        boxed(step(letter=False)) + COUNT
        + "<dialog id='d'><form><label>First name <input></label><button>Send</button></form>"
        "</dialog><script>document.getElementById('d').showModal()</script>")
    result = await run(page, [], documents={"cv": cv})
    assert await page.evaluate("reveals") == 0
    assert await page.evaluate("choosers") == 0 and result.uploads == []


@pytest.mark.parametrize("measured", [False, True])
async def test_an_entry_whose_name_nobody_is_shown_proves_no_upload_on_another_site(
    page, cv, monkeypatch, measured  # noqa: F811
):
    """Proven by an eighth review: an entry named by a label that is not shown counted as
    the file that JobPilot attached, on every site. Only the form of a job site that was read
    live is read by the entries of its list; elsewhere the page must show the name."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: measured)
    unseen = ('<div><label style="display:none" for="NAME">NAME</label>'
              '<input type="radio" name="stored" id="NAME" checked></div>')
    shown = repr(card("NAME", True, 9))
    assert shown in step(letter=False)
    await page.set_content(step(letter=False).replace(shown, repr(unseen)))
    result = await run(page, [], documents={"cv": cv})
    assert result.uploads == ["cv"]
    # A rule of the job site had its effect, or none had: a form of two sites needs to know.
    assert result.site_rules is measured
    if measured:
        assert result.site_filled == [] and cv.name in result.stored_files
    else:  # a value that the site filled, for the owner
        assert not result.stored_files
        assert any(cv.name in value for value in result.site_filled)


async def test_a_page_that_changed_before_the_press_gets_the_press_at_the_next_look(
        page, cv, monkeypatch):  # noqa: F811
    """Seen live 2026-12-30 on a form of one page: the button was listed, the page changed
    between the look and the press, and the button counted as pressed from then on. The CV of
    the job never went in, and the form model ticked a stored file of the same name.
    """
    await page.set_content(step(letter=False))
    real, refused = agent._Run.require_fresh, []

    async def changed_once(self, snap, action=None):
        if action is not None and action.get("full_label") == "Upload resume" and not refused:
            refused.append(action)
            raise agent.StalePage("Page changed since the decision. Observe again.")
        return await real(self, snap, action)

    monkeypatch.setattr(agent._Run, "require_fresh", changed_once)
    result = await run(page, models=[ScriptedModel([])], documents={"cv": cv})
    assert refused and result.uploads == ["cv"] and await page.evaluate("choosers") == 1


@pytest.mark.parametrize("kind, button", [("cv", "up"), ("letter", "upl")])
async def test_a_late_chooser_gets_the_document_of_its_button(  # noqa: F811
        page, cv, tmp_path, kind, button):
    letter = tmp_path / "Letter_Ada_Example.pdf"
    letter.write_bytes(b"%PDF-1.4\n%%EOF\n")
    late = step().replace("i.click(); }; }", "setTimeout(() => i.click(), 2600); }; }")
    if kind == "letter":
        late = late.replace('<button type="button" id="up">Upload resume</button>', "")
    assert "2600" in late
    await page.set_content(late)
    await run(page, models=[ScriptedModel([])], documents={"cv": cv, "letter": letter})
    await page.wait_for_timeout(3_000)
    got = await page.evaluate("got")
    assert set(got) <= {button} and set(got.values()) <= {{"cv": cv, "letter": letter}[kind].name}
    assert await page.evaluate("window.choosers") == 1


async def test_a_page_that_changed_during_the_pause_before_the_press_gets_it_later(
        page, cv, monkeypatch):  # noqa: F811
    """Live 2026-12-30, the same form again: the page passed the look, and changed while
    JobPilot read it at its human pace, so `act` pressed nothing."""
    await page.set_content(step(letter=False))
    real, refused = agent.act, []

    async def changed_once(tab, snap, action, *args, **kwargs):
        if action.get("full_label") == "Upload resume" and not refused:
            refused.append(action)
            raise agent.StalePage("Page changed since this decision. Observe again.")
        return await real(tab, snap, action, *args, **kwargs)

    monkeypatch.setattr(agent, "act", changed_once)
    result = await run(page, models=[ScriptedModel([])], documents={"cv": cv})
    assert refused and result.uploads == ["cv"] and await page.evaluate("choosers") == 1


async def test_an_upload_button_that_moved_away_after_it_was_seen_is_looked_for_again(
        page, cv, monkeypatch):  # noqa: F811
    """Each time the button was seen the page changed and scrolled back: more than two scrolls
    are needed, and they are not for a page that ignores the scroll."""
    await page.set_content(boxed(step(letter=False)))
    real, refused = agent.act, []

    async def changed(tab, snap, action, *args, **kwargs):
        if action.get("full_label") == "Upload resume" and len(refused) < 2:
            refused.append(action)
            await tab.evaluate("document.getElementById('box').scrollTop = 0")
            raise agent.StalePage("Page changed since this decision. Observe again.")
        return await real(tab, snap, action, *args, **kwargs)

    monkeypatch.setattr(agent, "act", changed)
    result = await run(page, models=[ScriptedModel([])], documents={"cv": cv})
    assert len(refused) == 2 and result.uploads == ["cv"]
    assert await page.evaluate("choosers") == 1
