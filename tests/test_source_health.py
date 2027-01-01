"""How the last searches of each source ended."""

from __future__ import annotations

from backend.scraping.source_health import SourceHealthTracker


def test_a_source_goes_down_after_three_failures_and_recovers():
    health = SourceHealthTracker()
    states = []
    for outcome in ("ok", "error", "empty", "error", "empty", "ok"):
        health.record("indeed", outcome=outcome, error="403" * 400 if outcome == "error" else "")
        (row,) = health.snapshot()
        states.append((row.status, row.consecutive_failures, (row.last_error or "")[:3]))
    assert states == [
        ("healthy", 0, ""), ("degraded", 1, "403"), ("degraded", 2, "403"), ("down", 3, "403"),
        ("down", 4, "403"), ("healthy", 0, "")]
    assert row.total_attempts == 6 and len(row.history) == 5
