from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import Analysis, FinalDecision, User
from app.engines.report_service import case_report_payload, report_csv_bytes, report_pdf_bytes

router = APIRouter(
    tags=["reports"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


def _publish_blocker(db: Session, case_id: int, analysis_id: int | None) -> str | None:
    """Phase 2: a stale analysis can never be published (PDF/CSV export).

    Returns the refusal reason, or None when publication is allowed.
    """
    if analysis_id is not None:
        a = db.get(Analysis, analysis_id)
        if a is None or a.case_id != case_id:
            return None  # payload builder reports its own missing-analysis error
        target = a
    else:
        target = (
            db.query(Analysis)
            .filter(Analysis.case_id == case_id)
            .order_by(Analysis.id.desc())
            .first()
        )
    if target is not None and target.stale:
        return (
            f"Analysis {target.id} is stale ({target.stale_reason or 'evidence changed'}) "
            "and cannot be published. Re-run the analysis first."
        )
    return None


@router.get("/case/{case_id}")
def get_report_payload(
    case_id: int,
    analysis_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    case = auth_lib.ensure_case_access(db, user, case_id)
    return case_report_payload(db, case, analysis_id=analysis_id)


@router.get("/case/{case_id}/pdf")
def download_pdf(
    case_id: int,
    analysis_id: int | None = None,
    share: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    case = auth_lib.ensure_case_access(db, user, case_id)
    blocker = _publish_blocker(db, case_id, analysis_id)
    if blocker:
        raise HTTPException(409, blocker)
    # share=public → sharing-safe copy: pseudonym instead of the student's
    # name throughout the PDF; the default remains the internal copy.
    # Even the pseudonymised copy requires case access (Phase 1).
    public = share == "public"
    payload = case_report_payload(db, case, analysis_id=analysis_id)
    data = report_pdf_bytes(payload, public=public)
    suffix = "_public" if public else ""
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="review_{case.case_code}{suffix}.pdf"'
        },
    )


@router.get("/case/{case_id}/csv")
def download_csv(
    case_id: int,
    analysis_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    case = auth_lib.ensure_case_access(db, user, case_id)
    blocker = _publish_blocker(db, case_id, analysis_id)
    if blocker:
        raise HTTPException(409, blocker)
    payload = case_report_payload(db, case, analysis_id=analysis_id)
    data = report_csv_bytes(payload)
    return Response(
        content=data,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="review_{case.case_code}.csv"'
        },
    )


@router.get("/case/{case_id}/final/pdf")
def download_final_pdf(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Phase 3: final report rendered from the PUBLISHED snapshot.

    Deliberately NOT subject to the live ``_publish_blocker``: the snapshot
    was frozen at publish time, so later analysis/evidence changes can
    never alter it (and can never be blocked from it either).
    """
    case = auth_lib.ensure_case_access(db, user, case_id)
    row = (
        db.query(FinalDecision)
        .filter(
            FinalDecision.case_id == case.id,
            FinalDecision.published_at.isnot(None),
        )
        .order_by(FinalDecision.id.desc())
        .first()
    )
    if row is None or not row.snapshot_json:
        raise HTTPException(404, "No published decision exists for this case")
    try:
        snapshot = json.loads(row.snapshot_json)
    except (ValueError, TypeError):
        raise HTTPException(500, "Stored decision snapshot is unreadable")
    payload = snapshot.get("report") or {}
    if not payload:
        raise HTTPException(409, "The published snapshot contains no report payload")
    data = report_pdf_bytes(payload)
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="final_{case.case_code}.pdf"'
        },
    )
