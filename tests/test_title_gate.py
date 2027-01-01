"""Title gate: browser-source titles judged in batches, without a network."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

from sqlalchemy import select

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.llm.base import LLMCallFailed
from backend.models import PrepareRequest
from backend.models.job import Job, JobMatch, JobSource
from backend.models.user import SearchSettings
from backend.monitor import form_models, shortlist, store, title_gate

CRITERIA = {"levels": ["engineer"]}


async def _seed():
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(keywords={"include": []}, criteria=CRITERIA))
        src = JobSource(name="board", type="browser")
        db.add(src)
        await db.flush()
        jobs = {}
        for name, title in (
            ("misfit", "Chef de rayon"),
            ("good", "Robotics Engineer"),
            ("bad", "Sales Manager"),
        ):
            job = Job(
                source_id=src.id,
                title=title,
                company="ACME " + name,
                location="Paris",
                url="https://example.com/" + name,
                description="",
                dedup_hash=store.dedup_key("ACME " + name, title, "Paris"),
            )
            db.add(job)
            await db.flush()
            match = JobMatch(
                job_id=job.id,
                score=0,
                status="new",
                matched_at=datetime(2026, 11, 14, 9, 0) + _offset(name),
            )
            if name == "good":
                match.criteria_hash = store.ALERT_PENDING
            db.add(match)
            await db.flush()
            jobs[name] = match.id
        await db.commit()
    return jobs


def _offset(name: str) -> timedelta:
    return timedelta(minutes={"misfit": 0, "good": 1, "bad": 2}[name])


async def _search():
    return "Criteria: levels engineer\nProfile: robotics"


class Model:
    def __init__(self, verdicts):
        self.verdicts, self.calls = verdicts, 0

    async def complete_json(self, prompt, schema, timeout=120):
        self.calls += 1
        return {"verdicts": [{"id": i, "open": yes} for i, yes in self.verdicts.items()]}


def gate(monkeypatch, model, rejected=(), search_of=None):
    async def misfits(jobs, search):
        return set(rejected) & {match_id for match_id, _ in jobs}

    async def brief(models, search):
        return "Robotics work. Not wanted: sales."

    monkeypatch.setattr(form_models, "available", AsyncMock(return_value=[model]))
    monkeypatch.setattr(settings, "captcha_model_url", "http://decision.test")
    monkeypatch.setattr(title_gate, "_brief", brief)
    monkeypatch.setattr(title_gate, "_clear_misfits", misfits)
    monkeypatch.setattr(title_gate, "_not_before", 0.0)
    return lambda: title_gate.run(search_of or _search)


async def states(ids):
    async with AsyncSessionLocal() as db:
        found = {name: await db.get(JobMatch, i) for name, i in ids.items()}
    return {name: (m.status, m.triage) for name, m in found.items()}, found


async def test_each_title_is_judged_once_and_a_rejected_one_leaves_the_lists(monkeypatch):
    ids = await _seed()
    model = Model({ids["good"]: True, ids["bad"]: False})
    run = gate(monkeypatch, model, [ids["misfit"]])
    assert await run() == 3
    assert await run() == 0 and model.calls == 1
    state, found = await states(ids)
    assert state == {"misfit": ("skipped", "skip"), "good": ("new", "title_only"),
                     "bad": ("skipped", "skip")}
    assert found["good"].criteria_hash == store.ALERT_PENDING


async def test_a_title_the_model_leaves_out_is_opened_not_asked_for_ever(monkeypatch):
    ids = await _seed()
    model = Model({ids["bad"]: False})
    run = gate(monkeypatch, model)
    assert await run() == 3 and await run() == 0 and model.calls == 1
    assert (await states(ids))[0]["good"] == ("new", "title_only")


async def test_new_criteria_judge_rejected_titles_again_but_not_what_the_owner_skipped(
    monkeypatch,
):
    ids = await _seed()
    real = shortlist._search_text
    await gate(monkeypatch, Model({ids["good"]: True}), [ids["misfit"], ids["bad"]], real)()
    async with AsyncSessionLocal() as db:
        (await db.get(JobMatch, ids["good"])).status = "skipped"  # The owner skipped it.
        (await db.scalars(select(SearchSettings))).one().criteria = {"levels": ["junior"]}
        await db.commit()
    model = Model({ids["bad"]: True, ids["misfit"]: False})
    assert await gate(monkeypatch, model, search_of=real)() == 2
    assert (await states(ids))[0] == {
        "misfit": ("skipped", "skip"), "bad": ("new", "title_only"),
        "good": ("skipped", "title_only")}


async def test_a_rejected_title_is_judged_again_when_the_search_text_changes(monkeypatch):
    ids = await _seed()
    current = ["Criteria: levels engineer\nProfile: robotics"]

    async def search():
        return current[0]

    model = Model({ids["good"]: True, ids["bad"]: False})
    run = gate(monkeypatch, model, [ids["misfit"]], search)
    assert await run() == 3
    assert await run() == 0 and model.calls == 1
    async with AsyncSessionLocal() as db:
        (await db.get(JobMatch, ids["good"])).status = "skipped"  # The owner skipped it.
        await db.commit()
    current[0] = "Criteria: levels engineer\nProfile: robotics, Python"
    assert await gate(monkeypatch, Model({ids["bad"]: True}), [ids["misfit"]], search)() == 2
    assert (await states(ids))[0] == {
        "misfit": ("skipped", "skip"), "bad": ("new", "title_only"),
        "good": ("skipped", "title_only")}


async def test_wanted_and_queued_titles_are_not_judged_again(monkeypatch):
    ids = await _seed()
    current = ["Criteria: levels engineer\nProfile: robotics"]

    async def search():
        return current[0]

    assert await gate(monkeypatch, Model({ids["good"]: True, ids["bad"]: True}),
                      [ids["misfit"]], search)() == 3
    async with AsyncSessionLocal() as db:
        (await db.get(JobMatch, ids["good"])).owner_label = "want"
        db.add(PrepareRequest(job_match_id=ids["bad"], apply_url="https://example.com/bad",
                              host="example.com", status="queued"))
        await db.commit()
    current[0] = "Criteria: levels engineer\nProfile: robotics, Python"
    model = Model({ids["good"]: False, ids["bad"]: False, ids["misfit"]: False})
    assert await gate(monkeypatch, model, search_of=search)() == 1  # only the rejected one
    state, _ = await states(ids)
    assert state["good"] == ("new", "title_only")
    assert state["bad"] == ("new", "title_only")


async def test_a_bare_mark_judges_a_monitor_source_but_no_mark_does_not(monkeypatch):
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(keywords={"include": []}, criteria=CRITERIA))
        src = JobSource(name="watch", type="monitor")
        db.add(src)
        await db.flush()
        job = Job(
            source_id=src.id, title="Robotics Engineer", company="ACME", location="Paris",
            url="https://example.com/1", description="",
            dedup_hash=store.dedup_key("ACME", "Robotics Engineer", "Paris"),
        )
        db.add(job)
        await db.flush()
        match = JobMatch(job_id=job.id, score=0, status="new",
                         matched_at=datetime(2026, 11, 14, 9, 0))
        db.add(match)
        await db.flush()
        match_id = match.id
        await db.commit()
    model = Model({match_id: True})
    assert await gate(monkeypatch, model)() == 0 and model.calls == 0
    async with AsyncSessionLocal() as db:
        (await db.get(JobMatch, match_id)).triage_model = "title:"
        await db.commit()
    assert await gate(monkeypatch, model)() == 1
    async with AsyncSessionLocal() as db:
        found = await db.get(JobMatch, match_id)
    assert (found.status, found.triage) == ("new", "title_only")


async def test_title_gate_model_failure_changes_nothing(monkeypatch):
    await _seed()

    async def no_rejects(jobs, search):
        return set()

    class FailingModel:
        async def complete_json(self, prompt, schema, timeout=120):
            raise LLMCallFailed("down")

    monkeypatch.setattr(form_models, "available", AsyncMock(return_value=[FailingModel()]))
    monkeypatch.setattr(title_gate, "_clear_misfits", no_rejects)
    monkeypatch.setattr(title_gate, "_not_before", 0.0)
    assert await title_gate.run(_search) == 0
    async with AsyncSessionLocal() as db:
        matches = (await db.execute(select(JobMatch))).scalars().all()
    assert len(matches) == 3
    assert all(m.triage is None and m.triage_model is None for m in matches)
    assert [m.criteria_hash for m in matches].count(store.ALERT_PENDING) == 1


async def test_brief_is_saved_and_reused_for_the_same_search(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "jobpilot_data_dir", str(tmp_path))

    class BriefModel:
        def __init__(self):
            self.calls = 0

        async def complete_json(self, prompt, schema, timeout=60):
            self.calls += 1
            return {"brief": "  Robotics   work.\nNot wanted: sales.  "}

    class FailingModel:
        async def complete_json(self, prompt, schema, timeout=60):
            raise LLMCallFailed("down")

    model = BriefModel()
    brief = await title_gate._brief([model], "search one")
    assert brief == "Robotics work. Not wanted: sales." and model.calls == 1
    path = tmp_path / title_gate.BRIEF_FILE
    assert path.is_file()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "key": hashlib.sha256(b"search one").hexdigest(), "brief": brief}
    assert await title_gate._brief([model], "search one") == brief and model.calls == 1
    assert await title_gate._brief([model], "search two") == brief and model.calls == 2
    before = path.read_bytes()
    assert await title_gate._brief([FailingModel()], "search three") == ""
    assert path.read_bytes() == before


async def test_an_odd_verdict_counts_as_open_and_does_not_cost_the_others():
    answer = {"verdicts": [{"id": 1, "open": False, "why": "sales"}, {"id": 2, "open": None}]}
    model = AsyncMock(model="local", complete_json=AsyncMock(return_value=answer))
    verdicts = await title_gate._ask([model], [(1, "Sales"), (2, "Robots")], "Robotics")
    assert verdicts == {1: False, 2: True}
