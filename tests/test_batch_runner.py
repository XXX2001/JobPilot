"""One search run on request, over the real database. Replaced: the browser agent's answer
and the CV pipeline (a model and a LaTeX compiler)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.latex.pipeline import DiffEntry, TailoredCV
from backend.models.document import TailoredDocument
from backend.models.job import Job, JobMatch, JobSource
from backend.models.schemas import RawJob
from backend.models.user import SearchSettings, UserProfile
from backend.monitor.store import ALERT_PENDING
from backend.scheduler import batch_runner
from backend.scheduler.batch_runner import BatchRunner
from backend.scraping.source_health import SourceHealthTracker
from backend.utils.time import naive_utc_now
from tests.pdfs import real_pdf

BODY = "We are a small team shipping robots to industrial customers every week, from our office."


@dataclass
class Pipeline:
    """Writes a PDF per CV and records what it was asked for."""

    fails: set[str] = field(default_factory=set)
    made: list[tuple[str, str, Path, str]] = field(default_factory=list)

    async def _cv(self, kind: str, title: str, folder: Path, context: str = "") -> TailoredCV:
        self.made.append((kind, title, folder, context))
        if title in self.fails:
            raise RuntimeError("LaTeX compile error")
        folder.mkdir(parents=True)
        (folder / "cv.pdf").write_bytes(real_pdf(title))
        (folder / "cv.tex").write_text("x")
        diff = [DiffEntry("skills", "a", "b", "shorter")] if kind == "tailored" else []
        return TailoredCV(folder / "cv.tex", folder / "cv.pdf", diff)

    async def compile_base_cv(self, base_cv_path, output_dir):
        return (await self._cv("base", output_dir.parent.name.split("_")[1].capitalize(), output_dir)).pdf_path

    async def generate_tailored_cv(
        self, *, base_cv_path, job, output_dir, additional_context, fit_assessment
    ):
        return await self._cv("tailored", job.title, output_dir, additional_context)

    @property
    def titles(self) -> list[str]:
        return [title for _, title, _, _ in self.made]


@pytest.fixture
async def run(monkeypatch, tmp_path):
    """``await run(titles to texts)`` runs one batch; it returns the closing status text."""
    monkeypatch.setattr(batch_runner, "DATA_DIR", tmp_path)
    cv = tmp_path / "cv.tex"
    cv.write_text("Skills: Python, Docker")
    os.utime(cv, (0, 0))
    async with AsyncSessionLocal() as db:
        db.add(JobSource(name="own", type="custom", url="https://own.test"))
        db.add(JobSource(name="off", type="custom", url="https://off.test", enabled=False))
        db.add(UserProfile(full_name="A", email="a@example.test", base_cv_path=str(cv),
                           driver_license="B", updated_at=naive_utc_now() - timedelta(days=1)))
        db.add(SearchSettings(keywords={"include": ["robotics"]}, min_match_score=0,
                              excluded_companies={"items": ["Banned"]}, daily_limit=5))
        await db.commit()

    async def batch(jobs: dict[str, str], *, company="ACME", dry_run=False):
        async def search(sources, _prefs, _health):
            assert [source.name for source in sources] == ["own"]
            return [(sources[0], [
                RawJob(title=title, company=company, url=f"https://own.test/{title}", description=text)
                for title, text in jobs.items()])]

        monkeypatch.setattr(batch_runner.custom_sites, "search_all", search)
        preview = await batch.runner.run_batch(dry_run)
        return preview if dry_run else batch.runner.last_status.message

    batch.pipeline, batch.cv = Pipeline(), cv
    batch.runner = BatchRunner(batch.pipeline, SourceHealthTracker())
    return batch


async def rows(model) -> list:
    async with AsyncSessionLocal() as db:
        return list(await db.scalars(select(model).order_by(model.id)))


async def settings_row(**values) -> None:
    async with AsyncSessionLocal() as db:
        row = (await db.scalars(select(SearchSettings))).one()
        for name, value in values.items():
            setattr(row, name, value)
        await db.commit()


async def test_a_run_stores_the_jobs_and_makes_a_cv_from_the_owners_notes(run):
    text = await run({"Robotics engineer": BODY, "Card": "Apply now!"})
    assert text == "Custom sites: 2 jobs found, 2 new matches, 0 already in the queue, 1 CV ready."
    # The card was scored on its title alone: it is stored, and it takes no CV.
    assert run.pipeline.titles == ["Robotics engineer"]
    assert "Driver license: B" in run.pipeline.made[0][3]
    assert [match.criteria_hash for match in await rows(JobMatch)] == [ALERT_PENDING] * 2
    (doc,) = await rows(TailoredDocument)
    job = (await rows(Job))[0]
    assert job.title == "Robotics engineer" and Path(doc.pdf_path).is_file()


async def test_a_dry_run_shows_what_would_match_and_writes_nothing(run):
    preview = await run({"Robotics engineer": BODY}, dry_run=True)
    assert [match.title for match in preview] == ["Robotics engineer"]
    assert await run({"Robotics engineer": BODY}, company="Banned", dry_run=True) == []
    assert not await rows(Job) and not run.pipeline.made


async def test_a_cv_that_fails_does_not_stop_the_others(run):
    run.pipeline.fails = {"Robotics lead"}
    text = await run({"Robotics lead": BODY, "Robotics engineer": BODY + " Python."})
    assert text.endswith("1 CV ready, 1 CV failed.")


async def test_the_day_has_no_more_cvs_than_applications_left(run):
    await settings_row(daily_limit=1)
    await run({"Robotics lead": BODY, "Robotics engineer": BODY + " Python."})
    assert len(run.pipeline.made) == 1


async def test_a_later_run_keeps_a_good_cv_until_the_base_cv_or_the_file_changes(run):
    job = {"Robotics engineer": BODY}
    await run(job)
    assert (await run(job)).endswith("0 new matches, 1 already in the queue, 1 CV ready.")
    assert len(run.pipeline.made) == 1
    os.utime(run.cv)  # the owner edited the CV
    await run(job)
    Path((await rows(TailoredDocument))[-1].pdf_path).write_bytes(b"damaged")
    os.utime(run.cv, (0, 0))
    await run(job)
    folders = [folder for _, _, folder, _ in run.pipeline.made]
    assert len(folders) == len(set(folders)) == 3  # an earlier document is never overwritten


async def test_the_fit_of_each_posting_is_stored_and_decides_on_the_tailoring(run):
    await run({
        "Fits": "Requirements:\n- Python and Docker\n\n" + BODY,
        "Gaps": "Requirements:\n- Java, Kubernetes and Terraform\n\n" + BODY,
        "No skill": BODY,
    })
    fits = {job.title: match for match, job in zip(await rows(JobMatch), await rows(Job), strict=True)}
    assert fits["No skill"].fit_assessment_json is None
    assert fits["Fits"].ats_score > fits["Gaps"].ats_score
    assert {title: kind for kind, title, _, _ in run.pipeline.made} == {
        "Fits": "base", "Gaps": "tailored", "No skill": "tailored"}


async def test_with_tailoring_off_every_cv_is_the_base_cv(run):
    await settings_row(cv_tailoring_enabled=False)
    await run({"Robotics engineer": BODY})
    assert [kind for kind, *_ in run.pipeline.made] == ["base"]


async def test_without_a_cv_the_jobs_are_still_stored(run):
    run.cv.unlink()
    assert (await run({"Robotics engineer": BODY})).endswith("1 new match, 0 already in the queue, 0 CVs ready.")


async def test_a_failed_run_is_told_and_the_next_one_can_start(run, monkeypatch):
    async def broken(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(batch_runner, "load_prefs", broken)
    await run.runner.run_batch()
    assert run.runner.last_status.message == "Batch failed: disk full"
    assert run.runner.last_status.progress == -1.0 and not run.runner.running


async def test_an_error_after_the_jobs_are_stored_does_not_fail_the_run(run, monkeypatch):
    class Broken:
        async def status(self):
            raise ValueError("no state")

        def assess(self, *_args):
            raise ValueError("bad posting")

    monkeypatch.setattr(run.runner, "_plan", Broken())
    monkeypatch.setattr(batch_runner, "FitEngine", Broken)
    message = await run({"Fits": "Requirements:\n- Python and Docker\n\n" + BODY})
    assert message.endswith("1 new match, 0 already in the queue, 1 CV ready.")
