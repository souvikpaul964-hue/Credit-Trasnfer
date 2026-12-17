"""Phase 3: final decision workflow.

- ``GET  /queue``               approver decision queue (explicit permission)
- ``GET  /case/{id}``           decision history + readiness for ONE case
- ``POST /case/{id}``           record + publish a decision (one transaction)
- ``GET  /case/{id}/snapshot``  the frozen published snapshot

Every endpoint keeps the existing case-level permissions on top of the
role checks: students see only their own cases, faculty only assigned
cases, admins everything — and publishing additionally requires the
explicit ``can_approve`` permission (role alone is never enough).
"""
from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import (
    Analysis,
    FinalDecision,
    RecoveryItem,
    RecoveryPlan,
    StudentCase,
    User,
)
from app.schemas import DecisionIn, DecisionOut
from app.services.decision_service import (
    approval_blockers,
    decision_out,
    item_state,
    latest_analysis,
    latest_terminal_decision,
    publish_decision,
)

router = APIRouter(
    tags=["decisions"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


def _analysis_brief(analysis: Optional[Analysis]) -> Optional[dict[str, Any]]:
    if analysis is None:
        return None
    return {
        "id": analysis.id,
        "created_at": analysis.created_at.isoformat() if analysis.created_at else None,
        "stale": analysis.stale,
        "stale_reason": analysis.stale_reason,
        "policy_status": analysis.policy_status,
        "recommendation_category": analysis.recommendation_category,
        "policy_version": analysis.policy_version,
        "evidence_fingerprint": analysis.evidence_fingerprint,
    }


def _recovery_summary(db: Session, case_id: int) -> dict[str, Any]:
    rows = (
        db.query(RecoveryItem)
        .join(RecoveryPlan, RecoveryItem.plan_id == RecoveryPlan.id)
        .filter(RecoveryPlan.case_id == case_id, RecoveryItem.mandatory.is_(True))
        .order_by(RecoveryItem.id)
        .all()
    )
    verified = sum(1 for it in rows if item_state(db, it)["verified"])
    return {
        "mandatory_total": len(rows),
        "mandatory_verified": verified,
        "mandatory_incomplete": len(rows) - verified,
    }


def _latest_published(db: Session, case_id: int) -> Optional[FinalDecision]:
    return (
        db.query(FinalDecision)
        .filter(
            FinalDecision.case_id == case_id,
            FinalDecision.published_at.isnot(None),
        )
        .order_by(FinalDecision.id.desc())
        .first()
    )


def _case_brief(case: StudentCase) -> dict[str, Any]:
    return {
        "id": case.id,
        "case_code": case.case_code,
        "name_or_alias": case.name_or_alias,
        "programme": case.programme,
        "status": case.status,
        "user_id": case.user_id,
        "assigned_faculty_id": case.assigned_faculty_id,
        "archived": case.archived_at is not None,
    }


@router.get("/queue")
def decision_queue(
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.require_approver),
):
    """Approver queue: every accessible case that still needs a decision."""
    q = db.query(StudentCase).filter(StudentCase.archived_at.is_(None))
    q = auth_lib.apply_case_filter(q, StudentCase, db, user)
    rows = q.order_by(StudentCase.id).all()
    items = []
    for case in rows:
        if latest_terminal_decision(db, case.id) is not None:
            continue  # finished — history stays in the case decision view
        analysis = latest_analysis(db, case.id)
        blocks = approval_blockers(db, case, analysis)
        latest = _latest_published(db, case.id)
        items.append(
            {
                "case": _case_brief(case),
                "analysis": _analysis_brief(analysis),
                "recovery": _recovery_summary(db, case.id),
                "blockers": blocks,
                "ready": not blocks,
                "latest_decision": decision_out(db, latest) if latest else None,
            }
        )
    return {"items": items, "count": len(items)}


@router.get("/case/{case_id}")
def case_decisions(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Decision history and readiness for one case (existing case access)."""
    case = auth_lib.ensure_case_access(db, user, case_id)
    rows = (
        db.query(FinalDecision)
        .filter(
            FinalDecision.case_id == case.id,
            FinalDecision.published_at.isnot(None),
        )
        .order_by(FinalDecision.id.asc())
        .all()
    )
    analysis = latest_analysis(db, case.id)
    terminal = latest_terminal_decision(db, case.id)
    blocks = [] if terminal is not None else approval_blockers(db, case, analysis)
    from app.services.decision_context import build_decision_context

    return {
        "case": _case_brief(case),
        "analysis": _analysis_brief(analysis),
        "decisions": [decision_out(db, r) for r in rows],
        "latest": decision_out(db, rows[-1]) if rows else None,
        "terminal": terminal is not None,
        "blockers": blocks,
        "ready": terminal is None and not blocks,
        "recovery": _recovery_summary(db, case.id),
        # Phase 8 canonical context — same computation for approver,
        # faculty and student views of this case.
        "decision_context": build_decision_context(
            db, case, analysis, blocks=blocks, terminal=terminal is not None
        ),
    }


@router.post("/case/{case_id}", response_model=DecisionOut, status_code=201)
def publish(
    case_id: int,
    body: DecisionIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.require_approver),
):
    """Record approval / decline / return-for-review and publish it in one
    transaction (decision + recognized credits + case history event)."""
    case = auth_lib.ensure_case_access(db, user, case_id)
    return publish_decision(db, user, case, body.model_dump())


@router.get("/case/{case_id}/snapshot")
def published_snapshot(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """The frozen snapshot the published decision and final report render
    from — later analysis/evidence changes never touch it."""
    case = auth_lib.ensure_case_access(db, user, case_id)
    row = _latest_published(db, case.id)
    if row is None or not row.snapshot_json:
        raise HTTPException(404, "No published decision exists for this case")
    try:
        return json.loads(row.snapshot_json)
    except (ValueError, TypeError):
        raise HTTPException(500, "Stored decision snapshot is unreadable")
