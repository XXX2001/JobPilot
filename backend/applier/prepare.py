"""Prepare queue entry points for Task 13."""


async def prepare_tick() -> None:
    """Task 13 will prepare one queued form, respecting pace and waiting-tab limits."""
    return None


async def mark_interrupted(db) -> int:
    """Task 13: requests left "filling" by a restart become "failed" with reason "interrupted".

    Commits itself; never releases an application. Returns the number changed.
    """
    return 0
