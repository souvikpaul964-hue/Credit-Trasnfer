"""Phase 6 pathway recommendations + Phase 7 faculty pathway selection.

Recommendation synthesis stays advisory and ephemeral. Selection is the
Phase 7 authorized boundary: assigned faculty (or admin) selects exactly
one candidate against the fingerprint they reviewed; selecting again
supersedes the previous selection. Students may preview candidates but can
never authorize one, and illustrative/demo cases can never be selected.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import PathwaySelection, User
from app.schemas import PathwaySelectionOut

router = APIRouter(tags=["pathways"], dependencies=[Depends(auth_lib.get_current_user)])


class PathwaySelectionIn(BaseModel):
    pathway_id: str = Field(min_length=1, max_length=64)
    fingerprint: str = Field(min_length=1, max_length=128)


def _active_selection(db: Session, case_id: int) -> PathwaySelection | None:
    return (
        db.query(PathwaySelection)
        .filter(
            PathwaySelection.case_id == case_id,
            PathwaySelection.selection_status == "selected",
        )
        .first()
    )


@router.get("/cases/{case_id}")
def get_case_pathways(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    case = auth_lib.ensure_case_access(db, user, case_id)
    from app.services.pathway_service import build_pathway_recommendations

    return build_pathway_recommendations(db, case)


@router.get("/cases/{case_id}/selection", response_model=list[PathwaySelectionOut])
def list_case_selections(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Selection history for a case (active row first)."""
    auth_lib.ensure_case_access(db, user, case_id)
    rows = (
        db.query(PathwaySelection)
        .filter(PathwaySelection.case_id == case_id)
        .order_by(PathwaySelection.id.desc())
        .all()
    )
    active = [r for r in rows if r.selection_status == "selected"]
    rest = [r for r in rows if r.selection_status != "selected"]
    return active + rest


@router.post("/cases/{case_id}/selection", response_model=PathwaySelectionOut, status_code=201)
def select_case_pathway(
    case_id: int,
    body: PathwaySelectionIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Authorize one candidate pathway for this case (faculty/admin only).

    The pathway context is recomputed server-side and the submitted
    fingerprint must match it exactly — a stale review cannot silently
    create obligations. Selection alone creates no recovery plan; plan
    generation binds to the selection explicitly.
    """
    case = auth_lib.ensure_case_access(db, user, case_id)
    if user.role not in ("faculty", "admin"):
        raise HTTPException(
            403, "Only the assigned faculty member or an administrator can select a pathway"
        )
    if getattr(case, "is_illustrative_demo", False):
        raise HTTPException(
            409, "Illustrative/demo cases cannot create production pathway selections"
        )
    from app.services.pathway_service import build_pathway_recommendations

    context = build_pathway_recommendations(db, case)
    if body.fingerprint != context.get("fingerprint"):
        raise HTTPException(
            409,
            "Pathway context changed since review (fingerprint mismatch) — "
            "refresh and review the current candidates before selecting",
        )
    candidates = (
        (context.get("case_pathway") or {}).get("candidate_pathways") or []
    )
    candidate = next(
        (c for c in candidates if c.get("pathway_id") == body.pathway_id), None
    )
    if candidate is None:
        raise HTTPException(404, "Candidate pathway not found in current context")

    analysis_id = None
    analysis_summary = context.get("analysis_summary") or {}
    # analysis_summary carries no id; bind to the latest case analysis if any.
    from app.services.decision_service import latest_analysis

    latest = latest_analysis(db, case.id)
    analysis_id = latest.id if latest else None
    _ = analysis_summary

    previous = _active_selection(db, case.id)
    if previous is not None:
        previous.selection_status = "superseded"
        db.flush()
    row = PathwaySelection(
        case_id=case.id,
        analysis_id=analysis_id,
        pathway_id=candidate["pathway_id"],
        fingerprint=context["fingerprint"],
        selected_options_json=json.dumps(candidate.get("selected_options") or {}),
        additional_learning=candidate.get("additional_learning"),
        conditional=bool(candidate.get("conditional")),
        selection_status="selected",
        selected_by=user.id,
        selected_by_username=user.username,
    )
    db.add(row)
    db.flush()
    auth_lib.record_event(
        db,
        case.id,
        "pathway_selected",
        user,
        {
            "selection_id": row.id,
            "pathway_id": row.pathway_id,
            "additional_learning": row.additional_learning,
            "conditional": row.conditional,
            "superseded_selection_id": previous.id if previous else None,
        },
    )
    db.commit()
    db.refresh(row)
    return row
