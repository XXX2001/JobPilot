"""Task 12 will expose stored answers, approved wordings and open questions."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/answers", tags=["answers"], redirect_slashes=False)
