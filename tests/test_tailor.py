"""The CV that goes with a form: adapted when every check passed, else the base CV with a reason."""

from __future__ import annotations

import io
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pypdf import PdfWriter
from sqlalchemy import select

from backend.applier import autopilot, tailor
from backend.applier.harness import runner
from backend.config import DATA_DIR, settings
from backend.database import AsyncSessionLocal
from backend.latex.applicator import CVApplicator
from backend.latex.pipeline import CVPipeline
from backend.llm.validators import CVModifierOutput, CVReplacement
from backend.models import JobMatch, PrepareRequest, SearchSettings
from backend.models.document import TailoredDocument
from backend.models.operation import DocumentOperation
from backend.models.user import UserProfile
from tests.factories import make_job, make_job_match

CV = r"""\documentclass{article}
\begin{document}
\section{Profile}
Materials testing technician with 4 years of laboratory experience in mechanical testing.
\section{Skills}
Mechanical testing, granulometry, rheology of fresh mortar, Excel, quality procedures.
\end{document}
"""
SKILLS = "Mechanical testing, granulometry, rheology of fresh mortar, Excel, quality procedures."
REORDERED = "Rheology of fresh mortar, mechanical testing, granulometry, Excel, quality procedures."


def pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class Compiler:
    """Stands for Tectonic: a PDF with *pages* pages, more when the text asks for it."""

    def __init__(self, pages=1):
        self.pages = pages

    async def compile(self, tex: Path, output_dir: Path) -> Path:
        out = output_dir / "cv.pdf"
        out.write_bytes(pdf(self.pages + ("mortar, mechanical" in tex.read_text())
                            if self.pages > 1 else self.pages))
        return out


class Client:
    """A writing model that proposes *edits* for any CV."""

    model = "dir/local.gguf"

    def __init__(self, *edits):
        self.edits, self.prompts = edits, []

    async def generate_json(self, prompt, schema, **_):
        self.prompts.append(prompt)
        if schema is CVModifierOutput:
            return CVModifierOutput(replacements=[CVReplacement(
                section="Skills", original_text=old, replacement_text=new, reason="r",
                job_requirement_matched="m", confidence=0.9) for old, new in self.edits])
        return schema.model_validate(dict(
            required_skills=["rheology"], nice_to_have_skills=[], keywords=["mortar"],
            candidate_matches=["rheology"], candidate_gaps=["titration"], do_not_touch=[],
            top_changes_hint=["Skills: reorder"]))


@pytest.fixture
async def job(monkeypatch):
    """A job with a match and a request, a base CV, and a pipeline that never calls a model."""
    tag = uuid.uuid4().hex[:8]
    source = DATA_DIR / "templates" / f"cv-{tag}.tex"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(CV + f"% {tag}\n", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        profile = (await db.execute(select(UserProfile).where(UserProfile.id == 1))
                   ).scalar_one_or_none()
        if profile is None:
            profile = UserProfile(id=1, full_name="Ines Caradec", email="ines@example.org")
            db.add(profile)
        profile.base_cv_path = str(source)
        search = (await db.execute(select(SearchSettings).limit(1))).scalar_one_or_none()
        if search is not None:
            search.cv_tailoring_enabled = True
        row = make_job(url=f"https://jobs.example/{tag}", unique=True,
                       description="We test mortar. " * 400 + "You know titration.")
        db.add(row)
        await db.flush()
        match = make_job_match(job_id=row.id)
        db.add(match)
        await db.flush()
        request = PrepareRequest(job_match_id=match.id, apply_url=row.url, host="jobs.example",
                                 status="filling")
        db.add(request)
        await db.commit()
        ids = SimpleNamespace(match=match.id, request=request.id, source=source)
    monkeypatch.setattr("backend.applier.harness.form_config.load_form_config",
                        AsyncMock(return_value=SimpleNamespace(mode="off")))
    return ids


def app_with(client, compiler=None):
    from backend.llm.cv_modifier import CVModifier
    from backend.llm.job_analyzer import JobAnalyzer

    pipeline = CVPipeline(
        compiler=compiler or Compiler(), job_analyzer=JobAnalyzer(client=client),
        cv_modifier=CVModifier(client=client), cv_applicator=CVApplicator())
    return SimpleNamespace(state=SimpleNamespace(cv_pipeline=pipeline))


async def choose(job, app):
    async with AsyncSessionLocal() as db:
        return await tailor.choose_cv(db, app, job.match, job.request, DATA_DIR)


async def test_an_edit_that_passes_every_check_is_attached_and_said(job):
    client = Client((SKILLS, REORDERED))
    choice = await choose(job, app_with(client))
    assert choice.cv_document_id is not None and not choice.use_base_cv
    assert choice.note == "adapted CV attached: 1 edit"
    async with AsyncSessionLocal() as db:
        doc = await db.get(TailoredDocument, choice.cv_document_id)
        assert doc.job_match_id == job.match and len(doc.diff_json) == 1
        assert REORDERED in Path(doc.tex_path).read_text()
    # The whole posting reaches the analysis, not its first 2,000 characters.
    assert "You know titration." in client.prompts[0]
    # The second form of the same job reuses it.
    again = await choose(job, app_with(Client()))
    assert again.cv_document_id == choice.cv_document_id and "made earlier" in again.note
    # A change of the base CV, such as another address, reaches the next form.
    written = job.source.stat().st_mtime
    os.utime(job.source, (written + 3600, written + 3600))
    fresh = await choose(job, app_with(Client((SKILLS, REORDERED))))
    assert fresh.cv_document_id != choice.cv_document_id and "made earlier" not in fresh.note
    async with AsyncSessionLocal() as db:
        await db.delete(await db.get(TailoredDocument, fresh.cv_document_id))
        await db.commit()
    os.utime(job.source, (written, written))
    # An earlier CV whose edit adds what the CV does not hold is not used again.
    async with AsyncSessionLocal() as db:
        doc = await db.get(TailoredDocument, choice.cv_document_id)
        doc.diff_json = [{**doc.diff_json[0], "edited_text": REORDERED + " Python."}]
        await db.commit()
    third = await choose(job, app_with(Client()))
    assert third.use_base_cv and third.cv_document_id is None
    assert third.note.startswith("base CV attached:")


@pytest.mark.parametrize("edits,reason", [
    ([], "the model proposed no usable edit"),
    ([(SKILLS, SKILLS.replace("Excel", "Excel, titration"))], "adds what the CV does not hold"),
    ([(SKILLS, SKILLS + " Motivated to learn titration.")], "a gap or a wish to learn"),
    ([("text that is not in the CV", "x")], "names text that the CV does not hold"),
])
async def test_a_refused_edit_means_the_base_cv_and_its_reason(job, edits, reason):
    choice = await choose(job, app_with(Client(*edits)))
    assert choice.use_base_cv and choice.cv_document_id is None
    assert choice.note.startswith("base CV attached: ") and reason in choice.note
    async with AsyncSessionLocal() as db:
        assert (await db.scalars(select(TailoredDocument).where(
            TailoredDocument.job_match_id == job.match))).all() == []


async def test_an_adapted_cv_with_another_page_count_is_not_attached(job):
    choice = await choose(job, app_with(Client((SKILLS, REORDERED)), Compiler(pages=2)))
    assert choice.use_base_cv
    assert choice.note == "base CV attached: the adapted CV has 3 pages, the base CV has 2"


async def test_switched_off_or_failing_means_the_base_cv(job):
    async with AsyncSessionLocal() as db:
        search = (await db.execute(select(SearchSettings).limit(1))).scalar_one_or_none()
        if search is None:
            search = SearchSettings(id=1, keywords={})
            db.add(search)
        search.cv_tailoring_enabled = False
        await db.commit()
    choice = await choose(job, app_with(Client((SKILLS, REORDERED))))
    assert choice.use_base_cv and "is off in Settings" in choice.note
    async with AsyncSessionLocal() as db:
        search = (await db.execute(select(SearchSettings).limit(1))).scalar_one()
        search.cv_tailoring_enabled = True
        await db.commit()

    class Broken(Client):
        async def generate_json(self, prompt, schema, **_):
            raise RuntimeError("the text of an error can hold the owner's data")

    choice = await choose(job, app_with(Broken()))
    assert choice.use_base_cv
    assert choice.note == "base CV attached: the writing model failed (RuntimeError)"


async def test_regeneration_says_when_the_cv_was_not_adapted(job):
    from backend.latex import regeneration

    app = app_with(Client((SKILLS, SKILLS + " Eager to learn titration.")))
    async with AsyncSessionLocal() as db:
        op = await regeneration.request_cv_regeneration(db, job.match, force=True,
                                                        data_dir=DATA_DIR)
        op_id = op.id
    await regeneration.run_operation(op_id, pipeline=app.state.cv_pipeline,
                                     session_factory=AsyncSessionLocal, data_dir=DATA_DIR)
    async with AsyncSessionLocal() as db:
        op = await db.get(DocumentOperation, op_id)
        assert op.state == "succeeded" and op.document_id is not None
        assert op.error.startswith("not adapted: an edit states a gap")


async def test_the_trace_route_reads_the_attempt_and_the_request_names_the_cv(test_app, job):
    folder = runner.attempt_folder(None)
    await runner._note_attempt(folder, job.request)
    sink = runner._trace_sink(folder, job.request)
    await sink(dict(t="2026-12-28T10:00:00+00:00", kind="fill", target="First name",
                    result="ok", step=3, value_len=4, model="local.gguf", model_s=3.4,
                    pace_s=1.5, work_s=12.5, page_changed=True))
    (folder / "steps.jsonl").open("a").write('{"n": 2, "kind": "cut by a cra')
    async with AsyncSessionLocal() as db:
        row = await db.get(PrepareRequest, job.request)
        assert (row.steps, row.seconds, row.attempt_id) == (3, 12.5, folder.name)
        row.cv_note = "base CV attached: the model proposed no usable edit"
        row.new_answers = [dict(question="Why us?", value="Because.", fact_id=None, new=True,
                                model="local.gguf")]
        row.status = "needs_owner"
        await db.commit()
    got = test_app.get(f"/api/prepare/{job.request}/trace")
    assert got.status_code == 200
    (step,) = got.json()["steps"]
    assert step["n"] == 1 and step["target"] == "First name" and step["value_len"] == 4
    assert test_app.get("/api/prepare/999999/trace").status_code == 404
    shown = next(r for r in test_app.get("/api/prepare").json()["requests"]
                 if r["id"] == job.request)
    assert shown["cv_note"].startswith("base CV attached")
    assert shown["answers"][0]["model"] == "local.gguf" and shown["answers"][0]["written"]
    # A folder name that is not JobPilot's own is never read.
    async with AsyncSessionLocal() as db:
        (await db.get(PrepareRequest, job.request)).attempt_id = "../../etc"
        await db.commit()
    assert test_app.get(f"/api/prepare/{job.request}/trace").json() == {"steps": []}
    assert json.loads((folder / "steps.jsonl").read_text().splitlines()[0])["n"] == 1
    assert settings.jobpilot_data_dir in str(folder)


async def test_the_screen_gets_how_many_jobs_autopilot_can_still_pick(job):
    from backend.monitor.shortlist import criteria_hash

    async with AsyncSessionLocal() as db:
        search = (await db.execute(select(SearchSettings).limit(1))).scalar_one_or_none()
        digest = criteria_hash(search.criteria or {} if search else {})
        before = await autopilot.left_to_pick(db)
        row = make_job(url=f"https://jobs.example/{uuid.uuid4().hex[:8]}", unique=True)
        db.add(row)
        await db.flush()
        db.add(make_job_match(job_id=row.id, triage="maybe", criteria_hash=digest))
        await db.commit()
        assert await autopilot.left_to_pick(db) == (before[0], before[1] + 1)
        match = (await db.scalars(select(JobMatch).where(JobMatch.job_id == row.id))).one()
        match.triage = "apply"
        await db.commit()
        assert await autopilot.left_to_pick(db) == (before[0] + 1, before[1])


async def test_in_auto_claude_writes_when_the_server_address_may_not_get_a_form(monkeypatch):
    """As for the form itself, and not the base CV without a word."""
    from backend.applier.harness import form_config

    for mode in ("auto", "local"):
        monkeypatch.setattr(form_config, "load_form_config", AsyncMock(
            return_value=form_config.FormModelConfig(
                mode, "http://model.example.test/v1", "m", False)))
        if mode == "auto":
            _, _, models = await tailor._writing_pipeline(MagicMock())
            assert [m.model for m in models] == ["sonnet"]
        else:
            with pytest.raises(ValueError):
                await tailor._writing_pipeline(MagicMock())
