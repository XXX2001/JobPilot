"""Task 12 will expose form model setup, checks and owner confirmation."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/form-model", tags=["form-model"], redirect_slashes=False)
