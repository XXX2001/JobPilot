"""A hand pick with unbound labels. Only the local page can issue this receipt."""

from unittest.mock import AsyncMock

import pytest

from backend.applier.engine import ApplicantInfo
from tests.pdfs import real_pdf
from tests.test_autopilot_send import auto, form  # noqa: F401
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")


async def test_queue_attaches_the_resume_before_sending(auto, monkeypatch):
    auto.tab.cv.write_bytes(real_pdf("Ada Example"))
    monkeypatch.setattr("backend.api.applications.application_inputs", AsyncMock(return_value=(
        ApplicantInfo(full_name="Ada Example", email="ada@example.com"), auto.tab.cv, None)))

    def row(label, control, mark="<span>*</span>"):
        return f'<div class="form-group row"><label>{label} {mark}</label><div>{control}</div></div>'

    html = form(
        "<legend>APPLICATION DETAILS</legend>",
        row("First name", '<input id="firstName" placeholder="John">'),
        row("Last name", '<input id="lastName" placeholder="Smith">'),
        row("Email", '<input id="email" type="email" placeholder="youremail@email.com">'),
        row("Resume", """<div class="uniform-uploader">
            <input id="upload" type="file" onchange="fileName.textContent=this.files[0].name">
            <span id="fileName">No file selected</span><span>Choose File</span></div>
            <div>Allowed file types: <span>pdf docx doc rtf odt</span> up to 3MB</div>
            <label for="cvFile" hidden></label>"""),
        row("Cover letter", '<textarea id="comment"></textarea>', ""),
    ).replace("Send application", "Submit your application").replace(
        "event.preventDefault();", """event.preventDefault();
            if (firstName.value !== 'Ada' || lastName.value !== 'Example' ||
                email.value !== 'ada@example.com' || upload.files.length !== 1 ||
                upload.files[0].name !== 'cv.pdf') return;""")
    steps = [("TYPE_TEXT", label + " *", "profile_" + key)
             for label, key in (("First name", "first_name"), ("Last name", "last_name"), ("Email", "email"))]
    application, request = await auto.run(html, steps)
    assert application.status == "applied" and auto.clicks == 1, request.reason
