"""Applier package.

Canonical vocabulary for application/job-match status values.

DESIGN
------
``backend.applier.*`` strategies (manual, assisted, auto) return an
:class:`ApplicationResult` whose ``status`` field describes the *strategy
outcome* — one of ``RESULT_*`` below.

The engine's :meth:`ApplicationEngine._record_application` translates that
outcome into the *persisted* :class:`Application.status` value, which must
belong to :data:`APPLICATION_STATUSES`. The API layer
(``CreateApplicationRequest`` in ``backend/api/applications.py``) enforces
the same vocabulary on the read side, so callers can rely on a single
known set of strings (``"pending"``, ``"applied"``, ``"cancelled"``,
``"failed"``, ``"interview"``, ``"offer"``, ``"rejected"``).

BACKWARD COMPATIBILITY
----------------------
Older rows persisted before this consolidation may still carry the
legacy strings ``"manual"`` or ``"assisted"`` directly in
``Application.status``. Read-side filters treat those as aliases for
``"applied"`` via :data:`SUCCESS_STATUSES` and :data:`LEGACY_APPLIED_ALIASES`.
Writers MUST emit only members of :data:`APPLICATION_STATUSES`.
"""

from __future__ import annotations

# ── Strategy result statuses (in-memory, on ApplicationResult.status) ──
# W06 / F02, F12: preparation is not submission, and submission needs
# destination evidence. Only CONFIRMED becomes an applied application.
RESULT_CONFIRMED = "confirmed"  # destination confirmed the submission
RESULT_AWAITING_USER = "awaiting_user_submission"  # opened/prefilled; the user submits
RESULT_NEEDS_VERIFICATION = "needs_verification"  # a submit may have happened; no evidence
RESULT_CANCELLED = "cancelled"
RESULT_FAILED = "failed"

# ── Persisted Application.status canonical set (writer-side) ──
STATUS_PENDING = "pending"
STATUS_APPLIED = "applied"
STATUS_CANCELLED = "cancelled"
STATUS_FAILED = "failed"
STATUS_AWAITING_SUBMISSION = "awaiting_submission"
STATUS_NEEDS_VERIFICATION = "needs_verification"
# Post-submission lifecycle states. No writer persists these yet; they are
# part of the canonical vocabulary so that PATCH validators
# (CreateApplicationRequest / update_application) can accept them once the
# lifecycle UI lands. Forward use only — do not grep-trace as dead code.
STATUS_INTERVIEW = "interview"
STATUS_OFFER = "offer"
STATUS_REJECTED = "rejected"

#: All statuses a writer is allowed to persist into ``Application.status``.
APPLICATION_STATUSES: frozenset[str] = frozenset({
    STATUS_PENDING,
    STATUS_APPLIED,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_AWAITING_SUBMISSION,
    STATUS_NEEDS_VERIFICATION,
    STATUS_INTERVIEW,
    STATUS_OFFER,
    STATUS_REJECTED,
})

#: Legacy values previously written for successful applies. Read-side
#: filters treat these as aliases for :data:`STATUS_APPLIED` so existing
#: DB rows remain countable without a data migration.
#:
#: .. deprecated:: 2026-05-24
#:    Slated for removal once the legacy rows have been migrated via
#:    ``scripts/migrate_legacy_applied.py``. Writers MUST emit
#:    :data:`STATUS_APPLIED` directly; the alias set exists purely so old
#:    DB rows remain queryable until the data migration runs in production.
#:    See ``CHANGELOG.md`` "fix-sprint 2026-05-24 / T9".
LEGACY_APPLIED_ALIASES: frozenset[str] = frozenset({"manual", "assisted"})

#: All values that should be treated as "a submission was made" — used by
#: analytics, daily-limit, queue, and the engine's JobMatch.status update.
SUCCESS_STATUSES: frozenset[str] = frozenset({STATUS_APPLIED}) | LEGACY_APPLIED_ALIASES

#: Statuses of an attempt that was, or may have been, submitted. Recruiting
#: progress (interview/offer/rejected) only happens after a submission, so it
#: never gives back the quota slot or re-enables an apply (second review R03).
POSSIBLY_SUBMITTED_STATUSES: frozenset[str] = SUCCESS_STATUSES | {
    STATUS_NEEDS_VERIFICATION,
    STATUS_INTERVIEW,
    STATUS_OFFER,
    STATUS_REJECTED,
}

#: The owner has not said yet whether these were sent. ``pending`` outside a running attempt
#: is a tracker entry, or a result that could not be recorded.
UNRESOLVED_STATUSES: frozenset[str] = frozenset({
    STATUS_PENDING,
    STATUS_AWAITING_SUBMISSION,
    STATUS_NEEDS_VERIFICATION,
})

#: While a job has an application in one of these, no second attempt may start: the first was
#: sent, or a filled form of it can still be sent. The daily limit does not use this set.
BLOCKS_NEW_ATTEMPT: frozenset[str] = POSSIBLY_SUBMITTED_STATUSES | UNRESOLVED_STATUSES

#: Strategy-outcome strings that mean the engine should mark the row as
#: a successful application when persisting (i.e. set ``applied_at`` and
#: flip ``JobMatch.status`` to ``"applied"``).
SUCCESS_RESULT_STATUSES: frozenset[str] = frozenset({RESULT_CONFIRMED})

#: How an ``applied`` row's submission is known (``Application.confirmation_source``).
CONFIRMATION_SOURCES: frozenset[str] = frozenset({"destination", "user", "legacy_unknown"})


class ApplicationRecordError(RuntimeError):
    """Raised when persisting an :class:`Application` row fails.

    The remote application submission may have already succeeded — we
    only failed to write the local DB record. Callers must surface a
    *failure* result to the user so they don't believe the submission
    was tracked; the reserved daily-limit placeholder should be marked
    ``cancelled``/``failed`` rather than left as ``pending``.

    See the EH-07 typed-exception guideline in the standards backlog.
    """


def normalize_result_status(result_status: str) -> str:
    """Map a strategy ``ApplicationResult.status`` to the canonical
    persisted :class:`Application.status` value.

    Unknown strings are returned verbatim — callers should validate
    against :data:`APPLICATION_STATUSES` if strictness is required.
    """
    if result_status in SUCCESS_RESULT_STATUSES:
        return STATUS_APPLIED
    if result_status == RESULT_AWAITING_USER:
        return STATUS_AWAITING_SUBMISSION
    if result_status == RESULT_NEEDS_VERIFICATION:
        return STATUS_NEEDS_VERIFICATION
    if result_status == RESULT_CANCELLED:
        return STATUS_CANCELLED
    if result_status == RESULT_FAILED:
        return STATUS_FAILED
    return result_status


def warn_if_legacy_status(status: str) -> None:
    """Emit a one-shot deprecation warning if ``status`` is a legacy alias.

    Used by read-side filters that handle DB rows persisted before the
    2026-05-24 vocabulary consolidation. The matching data-migration
    script lives at ``scripts/migrate_legacy_applied.py`` — once that
    has run in every deployed environment the alias path can be removed
    along with :data:`LEGACY_APPLIED_ALIASES`.
    """
    if status in LEGACY_APPLIED_ALIASES:
        import warnings

        warnings.warn(
            f"Legacy Application.status={status!r} detected. Run "
            "`uv run python scripts/migrate_legacy_applied.py` to migrate "
            "rows to the canonical 'applied' status; the alias path will "
            "be removed in a future release.",
            DeprecationWarning,
            stacklevel=2,
        )


__all__ = [
    "APPLICATION_STATUSES",
    "ApplicationRecordError",
    "LEGACY_APPLIED_ALIASES",
    "SUCCESS_STATUSES",
    "SUCCESS_RESULT_STATUSES",
    "CONFIRMATION_SOURCES",
    "RESULT_CONFIRMED",
    "RESULT_AWAITING_USER",
    "RESULT_NEEDS_VERIFICATION",
    "RESULT_CANCELLED",
    "RESULT_FAILED",
    "STATUS_PENDING",
    "STATUS_APPLIED",
    "STATUS_CANCELLED",
    "STATUS_FAILED",
    "STATUS_AWAITING_SUBMISSION",
    "STATUS_NEEDS_VERIFICATION",
    "STATUS_INTERVIEW",
    "STATUS_OFFER",
    "STATUS_REJECTED",
    "POSSIBLY_SUBMITTED_STATUSES",
    "UNRESOLVED_STATUSES",
    "BLOCKS_NEW_ATTEMPT",
    "normalize_result_status",
    "warn_if_legacy_status",
]
