"""Credit & workload statistics endpoints (read-only, advisory).

Three category-separated views are exposed:
  GET /api/credits/case-metrics    seven labelled metrics for one case
  GET /api/credits/dashboard       case-aggregated dashboard statistics
  GET /api/records/summary         categorised academic records

No endpoint writes to the database and none approves a credit transfer.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import User
from app.services.credit_metrics import (
    compute_case_credit_metrics,
    compute_dashboard_credit_metrics,
)
from app.services.records_summary import compute_records_summary

router = APIRouter(
    tags=["credits"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


@router.get("/case-metrics")
def case_metrics(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Seven separately labelled credit metrics for one student case."""
    auth_lib.ensure_case_access(db, user, case_id)
    try:
        return compute_case_credit_metrics(db, case_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc))


@router.get("/dashboard")
def dashboard(
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Case-aggregated, category-separated credit statistics."""
    return compute_dashboard_credit_metrics(
        db, case_ids=auth_lib.accessible_case_ids(db, user)
    )


@router.get("/records-summary")
def records_summary(
    case_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Categorised academic records (credit-bearing / audit / GPC / review)."""
    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
        return compute_records_summary(db, case_id)
    return compute_records_summary(
        db, case_ids=auth_lib.accessible_case_ids(db, user)
    )
