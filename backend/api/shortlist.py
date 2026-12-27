"""Task 9 will expose shortlisted matches and owner labels."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/shortlist", tags=["shortlist"], redirect_slashes=False)
