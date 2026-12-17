"""Equation Verification Demo endpoint (supervisor-facing)."""
from __future__ import annotations

from app import auth as auth_lib
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.equation_verification_service import build_verification_demo

router = APIRouter(tags=["equation-verification"], dependencies=[Depends(auth_lib.get_current_user), Depends(auth_lib.require_admin)])


@router.get("/verification")
def verification(db: Session = Depends(get_db)):
    """Return the complete Eq.1-Eq.7 verification payload."""
    return build_verification_demo(db)