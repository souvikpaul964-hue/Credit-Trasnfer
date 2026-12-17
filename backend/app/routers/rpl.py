from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import RPLEvidence, StudentCase, User
from app.schemas import RPLEvidenceIn, RPLEvidenceOut

router = APIRouter(
    tags=["rpl"],
    dependencies=[Depends(auth_lib.get_current_user)],
)

DISCLAIMER = (
    "RPL evidence does not automatically convert to academic credit. "
    "Credit recognition depends on configured institutional rules and authorised academic review."
)


@router.get("", response_model=list[RPLEvidenceOut])
def list_evidence(
    db: Session = Depends(get_db),
    case_id: int | None = None,
    user: User = Depends(auth_lib.get_current_user),
):
    q = db.query(RPLEvidence)
    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
        q = q.filter(RPLEvidence.case_id == case_id)
    else:
        q = auth_lib.apply_case_filter(q, RPLEvidence, db, user)
    return q.all()


@router.post("", response_model=RPLEvidenceOut, status_code=201)
def create_evidence(
    body: RPLEvidenceIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    auth_lib.ensure_case_access(db, user, body.case_id)
    obj = RPLEvidence(**body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.get("/disclaimer")
def disclaimer():
    return {"disclaimer": DISCLAIMER}
