"""Task 13 will expose enqueue, queue status and closing prepared forms."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/prepare", tags=["prepare"], redirect_slashes=False)
