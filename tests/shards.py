"""The parts of the test suite that CI runs side by side (``JOBPILOT_TEST_SHARD=i/n``)."""

from __future__ import annotations

import zlib

import pytest


def in_shard(nodeid: str, shard: str) -> bool:
    """Whether a test belongs to part i of n, i from 0.

    The part comes from the test's own id, so every test is in exactly one part whatever
    else is collected. An invalid value stops the run: it must never run fewer tests quietly.
    """
    index, _, total = shard.partition("/")
    if not (index.isdecimal() and total.isdecimal() and int(index) < int(total)):
        raise pytest.UsageError(f"JOBPILOT_TEST_SHARD must be i/n with i < n, not {shard!r}")
    return zlib.crc32(nodeid.encode()) % int(total) == int(index)
