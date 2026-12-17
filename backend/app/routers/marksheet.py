"""Legacy global marksheet profile — retired (M7, Phase 1).

The old endpoint served one student's stored grade-card analysis
to every signed-in user. Grades are now per-case
only: open a case and use its marksheet preview / eligibility result.
This stub keeps the response shape the frontend already handles
(`available: False`) without reading any global student file.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app import auth as auth_lib

router = APIRouter(tags=["marksheet"], dependencies=[Depends(auth_lib.get_current_user)])


@router.get("/profile")
def marksheet_profile() -> dict:
    return {
        "available": False,
        "message": "No global marksheet profile. Open a case to view its marksheet evidence.",
    }
