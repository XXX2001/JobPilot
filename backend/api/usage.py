"""What the model calls of the last days used: calls, seconds, tokens and list-price cost."""

from typing import Annotated

from fastapi import APIRouter, Query

from backend.llm import usage

router = APIRouter(prefix="/api/usage", tags=["usage"], redirect_slashes=False)


@router.get("", response_model_exclude_none=True)
def read_usage(
    days: Annotated[int, Query(ge=1, le=62)] = 7,
    recent: Annotated[int, Query(ge=0, le=500)] = 30,
) -> usage.Summary:
    """Totals for today (UTC), per purpose and per model, the last *days* days and the last calls.

    A call holds numbers and labels only: no prompt and no answer is ever stored.
    """
    return usage.summary(days, recent=recent)
