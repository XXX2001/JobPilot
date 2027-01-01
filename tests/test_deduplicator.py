from __future__ import annotations

import hashlib

from backend.scraping.deduplicator import dedup_key


def test_the_key_of_a_job_ignores_case_spaces_and_all_but_the_city():
    """The stored hashes of older versions stay valid: the text that is hashed is fixed."""
    stored = hashlib.md5(b"acme|robotics engineer|paris").hexdigest()
    assert dedup_key("ACME ", "Robotics\t Engineer", " Paris, France") == stored
    assert dedup_key("Acme", "Robotics Engineer", "Paris (On-site)") == stored
    assert dedup_key("Acme", "Dev", "Remote (Spain)") != dedup_key("Acme", "Dev", "Remote (Italy)")
    assert dedup_key("acme", "engineer", None) == dedup_key("acme", "engineer", "")
