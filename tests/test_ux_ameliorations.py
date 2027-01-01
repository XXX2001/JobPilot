"""An edit of the CV found in spite of its spaces, and the connection test of the settings."""
from __future__ import annotations


# ── #6: whitespace-tolerant CV-edit matching ────────────────────────────────
def test_applicator_whitespace_tolerant_match():
    from backend.latex.applicator import CVApplicator
    from backend.llm.validators import CVReplacement

    # Source has irregular spacing + a line wrap; the LLM returns single-spaced
    # original_text. The old exact-match code skipped this; now it should land.
    cv = "\\begin{rSection}{Profile}\nSoftware  engineer   with\n  experience.\n\\end{rSection}"
    repl = CVReplacement(
        section="Profile",
        original_text="Software engineer with experience.",
        replacement_text="Senior software engineer with experience.",
        reason="emphasise seniority",
        job_requirement_matched="seniority",
        confidence=0.9,
    )
    out, applied = CVApplicator().apply(cv, [repl])
    assert len(applied) == 1
    assert "Senior software engineer" in out


def test_applicator_still_skips_genuinely_absent_text():
    from backend.latex.applicator import CVApplicator
    from backend.llm.validators import CVReplacement

    cv = "\\begin{rSection}{Profile}\nBackend developer.\n\\end{rSection}"
    repl = CVReplacement(
        section="Profile", original_text="Frontend wizard with Vue.",
        replacement_text="Frontend wizard with React.", reason="x",
        job_requirement_matched="React", confidence=0.9,
    )
    out, applied = CVApplicator().apply(cv, [repl])
    assert applied == []
    assert out == cv


# ── #4: model-detect parsing + endpoint ──────────────────────────────────────
def test_parse_model_ids_handles_both_shapes():
    from backend.api.settings import _Models

    for answer, names in (
        ({"data": [{"id": "gpt-4o", "object": "model"}, {"id": "emb"}]}, ["gpt-4o", "emb"]),
        ({"models": [{"model": "qwen"}, {"name": "q2"}]}, ["qwen", "q2"]),
        ({"nope": 1}, []),
    ):
        assert _Models.model_validate(answer).names() == names


def test_models_endpoint_no_base_url(test_app):
    # Hosted-OpenAI default has no LLM_BASE_URL in the test env.
    resp = test_app.get("/api/settings/models?role=llm")
    assert resp.status_code == 200
    body = resp.json()
    assert body["models"] == []
    assert body["error"]


# ── #2: test-connection endpoint ─────────────────────────────────────────────
def test_test_connection_endpoint(test_app, monkeypatch):
    import backend.llm.factory as factory

    class FakeLLM:
        async def generate_text(self, *a, **k):
            return "OK"

    monkeypatch.setattr(factory, "make_llm_client", lambda: FakeLLM())

    resp = test_app.post("/api/settings/test-connection")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["generation"]["ok"] is True
    assert "embedding" not in body
