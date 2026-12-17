"""Course-wise review of marksheet-transcribed result evidence.

States (explicit, never silently promoted):

- ``marksheet_transcribed``  — values copied from the stored grade-card
  extraction; nobody has checked the document yet.
- ``human_reviewed``         — a named reviewer checked the transcription
  against the stored PDF reference and confirmed the printed values.
- ``institution_verified``   — an explicitly authorised institutional
  attestation was recorded (attested by, institution, reference). Human
  review NEVER implies this state.
- ``rejected``               — the reviewer rejected the transcription (for
  example the printed course/credit does not match the attached record).

Every decision appends an audit row (reviewer, timestamp, decision, note,
evidence reference). Submissions are idempotent and conflicting or duplicate
attestations are refused. ``AcademicRecord.verified`` is never touched here:
transcription review is not record authenticity.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    AcademicResultEvidenceReview,
    AcademicResultEvidenceRevision,
    User,
    utcnow,
)
from app.services.analysis_state import mark_analyses_stale

STATE_TRANSCRIBED = "marksheet_transcribed"
STATE_HUMAN = "human_reviewed"
STATE_INSTITUTION = "institution_verified"
STATE_REJECTED = "rejected"

DECISION_HUMAN = "human_reviewed"
DECISION_REJECTED = "rejected"
DECISION_INSTITUTION = "institution_verified"

# Transcribed document values — the snapshot kept for every revision.
_SNAPSHOT_FIELDS = (
    "course_code",
    "course_name",
    "semester_number",
    "academic_year",
    "exam_name",
    "semester_result",
    "letter_grade",
    "grade_point",
    "marks_obtained",
    "marks_full",
    "credit_earned",
    "credit_points",
    "pass_status",
    "source_filename",
    "source_page",
)

ALLOWED_TRANSITIONS = {
    STATE_TRANSCRIBED: {STATE_HUMAN, STATE_REJECTED, STATE_INSTITUTION},
    # A same-state decision by a different reviewer is a legitimate second,
    # audited review; the same reviewer repeating it is idempotent.
    STATE_HUMAN: {STATE_HUMAN, STATE_REJECTED, STATE_INSTITUTION},
    STATE_REJECTED: {STATE_REJECTED, STATE_HUMAN, STATE_INSTITUTION},
    STATE_INSTITUTION: set(),
}


class EvidenceReviewError(ValueError):
    """Raised for refused review submissions (conflict / invalid request)."""


def _evidence_for_record(db: Session, record_id: int) -> AcademicResultEvidence:
    rec = db.get(AcademicRecord, record_id)
    if rec is None:
        raise EvidenceReviewError("Academic record not found.")
    if rec.role != "source":
        raise EvidenceReviewError(
            "Only SOURCE records carry result evidence; target records are never attested."
        )
    if rec.evidence is None:
        raise EvidenceReviewError(
            "This record has no marksheet evidence to review."
        )
    return rec.evidence


def _evidence_reference(ev: AcademicResultEvidence) -> str:
    parts = [p for p in (ev.source_pdf_path, ev.source_filename) if p]
    ref = parts[0] if parts else "grade-card transcription (no PDF reference)"
    if ev.source_pdf_sha256:
        ref = f"{ref} sha256:{ev.source_pdf_sha256[:12]}"
    if ev.source_page:
        ref = f"{ref} p.{ev.source_page}"
    return ref


def _snapshot_of(ev: AcademicResultEvidence) -> dict[str, Any]:
    return {f: getattr(ev, f, None) for f in _SNAPSHOT_FIELDS}


def append_revision(
    db: Session,
    ev: AcademicResultEvidence,
    *,
    created_by: Optional[str] = None,
    note: Optional[str] = None,
    changes: Optional[dict[str, Any]] = None,
) -> AcademicResultEvidenceRevision:
    """Append the next document revision of an evidence row.

    ``changes`` are applied to the evidence row FIRST (a corrected
    transcription), then the resulting values are snapshotted as the new
    revision. The verification state is reset to ``marksheet_transcribed``:
    verification always belongs to the exact document revision that was
    reviewed, and a new document supersedes it.
    """
    existing_rev = (
        db.query(AcademicResultEvidenceRevision.id)
        .filter(
            AcademicResultEvidenceRevision.academic_result_evidence_id == ev.id
        )
        .first()
    )
    if existing_rev is None:
        # Evidence created before revision tracking (no revision rows yet):
        # snapshot the ORIGINAL (pre-correction) transcription first, so the
        # revision history stays complete and append-only.
        _current_revision_row(db, ev)
    if changes:
        for key, value in changes.items():
            if key in _SNAPSHOT_FIELDS:
                setattr(ev, key, value)
    next_no = (ev.current_revision or 1) + 1
    rev = AcademicResultEvidenceRevision(
        academic_result_evidence_id=ev.id,
        revision=next_no,
        snapshot_json=json.dumps(_snapshot_of(ev), default=str),
        source_pdf_path=ev.source_pdf_path,
        source_pdf_sha256=ev.source_pdf_sha256,
        source_page=ev.source_page,
        created_by=created_by,
        note=note,
    )
    db.add(rev)
    ev.current_revision = next_no
    # New document => previous verification no longer applies to it.
    ev.verification_state = STATE_TRANSCRIBED
    ev.review_decision = None
    ev.reviewed_by = None
    ev.reviewed_at = None
    ev.attested_by = None
    ev.attested_institution = None
    ev.attestation_reference = None
    ev.attested_at = None
    db.flush()
    return rev


def _current_revision_row(
    db: Session, ev: AcademicResultEvidence
) -> AcademicResultEvidenceRevision:
    """Revision row for the evidence's current revision (backfills legacy rows)."""
    rev = (
        db.query(AcademicResultEvidenceRevision)
        .filter(
            AcademicResultEvidenceRevision.academic_result_evidence_id == ev.id,
            AcademicResultEvidenceRevision.revision == (ev.current_revision or 1),
        )
        .first()
    )
    if rev is None:
        rev = AcademicResultEvidenceRevision(
            academic_result_evidence_id=ev.id,
            revision=ev.current_revision or 1,
            snapshot_json=json.dumps(_snapshot_of(ev), default=str),
            source_pdf_path=ev.source_pdf_path,
            source_pdf_sha256=ev.source_pdf_sha256,
            source_page=ev.source_page,
            created_by=ev.imported_by,
            note="backfilled revision snapshot for a pre-revision evidence row",
        )
        db.add(rev)
        db.flush()
    return rev


def _record_decision(
    db: Session,
    ev: AcademicResultEvidence,
    *,
    decision: str,
    reviewer: str,
    note: Optional[str],
    resulting_state: str,
    attestation_reference: Optional[str] = None,
    attested_institution: Optional[str] = None,
    reviewer_user: Optional[User] = None,
) -> dict[str, Any]:
    previous = ev.verification_state or STATE_TRANSCRIBED
    already = (
        previous == resulting_state
        and (ev.reviewed_by or "") == reviewer
        and (ev.attestation_reference or "") == (attestation_reference or "")
    )
    if already:
        return {
            "evidence_id": ev.id,
            "state": previous,
            "decision": decision,
            "status": "already_recorded",
            "reviewer": reviewer,
            "audit_id": None,
        }
    if resulting_state not in ALLOWED_TRANSITIONS.get(previous, set()):
        raise EvidenceReviewError(
            f"Conflicting decision: evidence is already '{previous}' and cannot be changed to "
            f"'{resulting_state}' by this action."
        )
    now = utcnow()
    ev.verification_state = resulting_state
    ev.review_decision = decision
    ev.reviewed_by = reviewer
    ev.reviewed_at = now
    if resulting_state == STATE_INSTITUTION:
        ev.attested_by = reviewer
        ev.attested_institution = attested_institution
        ev.attestation_reference = attestation_reference
        ev.attested_at = now
    # The decision is bound to the EXACT document revision reviewed.
    rev = _current_revision_row(db, ev)
    audit = AcademicResultEvidenceReview(
        academic_result_evidence_id=ev.id,
        decision=decision,
        reviewer=reviewer,
        note=note,
        evidence_reference=_evidence_reference(ev),
        source_pdf_path=ev.source_pdf_path,
        source_pdf_sha256=ev.source_pdf_sha256,
        previous_state=previous,
        resulting_state=resulting_state,
        evidence_revision_id=rev.id,
        reviewer_user_id=reviewer_user.id if reviewer_user is not None else None,
    )
    db.add(audit)
    db.flush()
    # Evidence state feeds the analysis evidence gate: existing results that
    # consumed the previous state are now stale.
    rec = ev.record
    if rec is not None:
        mark_analyses_stale(
            db, rec.case_id, f"evidence review changed verification state of record {rec.id}"
        )
    return {
        "evidence_id": ev.id,
        "state": resulting_state,
        "previous_state": previous,
        "decision": decision,
        "status": "recorded",
        "reviewer": reviewer,
        "audit_id": audit.id,
        "evidence_revision": rev.revision,
        "reviewed_at": now.isoformat() if hasattr(now, "isoformat") else str(now),
    }


def human_review(
    db: Session,
    record_id: int,
    reviewer: str,
    note: Optional[str] = None,
    decision: str = DECISION_HUMAN,
    *,
    reviewer_user: Optional[User] = None,
) -> dict[str, Any]:
    """Confirm (or reject) a transcribed grade against the stored document."""
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise EvidenceReviewError("A reviewer name is required.")
    if decision not in (DECISION_HUMAN, DECISION_REJECTED):
        raise EvidenceReviewError("Unknown review decision.")
    ev = _evidence_for_record(db, record_id)
    state = STATE_HUMAN if decision == DECISION_HUMAN else STATE_REJECTED
    result = _record_decision(
        db,
        ev,
        decision=decision,
        reviewer=reviewer,
        note=note,
        resulting_state=state,
        reviewer_user=reviewer_user,
    )
    db.commit()
    return result


def attest_institution(
    db: Session,
    record_id: int,
    attested_by: str,
    institution: str,
    attestation_reference: str,
    note: Optional[str] = None,
    *,
    reviewer_user: Optional[User] = None,
) -> dict[str, Any]:
    """Explicit institutional attestation — the only path to institution_verified."""
    attested_by = (attested_by or "").strip()
    institution = (institution or "").strip()
    attestation_reference = (attestation_reference or "").strip()
    if not attested_by or not institution or not attestation_reference:
        raise EvidenceReviewError(
            "Institutional attestation requires the attesting officer, the institution and "
            "an attestation reference."
        )
    ev = _evidence_for_record(db, record_id)
    if (
        ev.verification_state == STATE_INSTITUTION
        and ev.attestation_reference == attestation_reference
    ):
        return {
            "evidence_id": ev.id,
            "state": STATE_INSTITUTION,
            "decision": DECISION_INSTITUTION,
            "status": "already_recorded",
            "reviewer": attested_by,
            "audit_id": None,
        }
    result = _record_decision(
        db,
        ev,
        decision=DECISION_INSTITUTION,
        reviewer=attested_by,
        note=note,
        resulting_state=STATE_INSTITUTION,
        attestation_reference=attestation_reference,
        attested_institution=institution,
        reviewer_user=reviewer_user,
    )
    db.commit()
    return result


def review_workspace(db: Session, case_id: int) -> dict[str, Any]:
    """Course-wise review workspace for one case (read-only)."""
    from app.models import Course

    records = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "source")
        .all()
    )
    rows: list[dict[str, Any]] = []
    for rec in records:
        cv = rec.course_version
        course = getattr(cv, "course", None) if cv else None
        ev = rec.evidence
        audits = (
            db.query(AcademicResultEvidenceReview)
            .filter(
                AcademicResultEvidenceReview.academic_result_evidence_id
                == (ev.id if ev else -1)
            )
            .order_by(AcademicResultEvidenceReview.id)
            .all()
        )
        rev_rows = (
            db.query(AcademicResultEvidenceRevision)
            .filter(
                AcademicResultEvidenceRevision.academic_result_evidence_id
                == (ev.id if ev else -1)
            )
            .order_by(AcademicResultEvidenceRevision.revision)
            .all()
        )
        rev_no_by_id = {r.id: r.revision for r in rev_rows}
        rows.append(
            {
                "record_id": rec.id,
                "course_version_id": rec.course_version_id,
                "course_code": getattr(course, "course_code", None),
                "course_title": getattr(course, "title", None),
                "semester": getattr(ev, "semester_number", None) if ev else None,
                "academic_year": getattr(ev, "academic_year", None) if ev else None,
                "letter_grade": getattr(ev, "letter_grade", None) if ev else None,
                "grade_point": getattr(ev, "grade_point", None) if ev else None,
                "credit_earned": getattr(ev, "credit_earned", None) if ev else None,
                "pass_status": getattr(ev, "pass_status", None) if ev else None,
                "printed_credits_record": cv.credits if cv else None,
                "provenance": getattr(ev, "provenance", None) if ev else None,
                "state": getattr(ev, "verification_state", None) if ev else "none",
                "current_revision": getattr(ev, "current_revision", None) if ev else None,
                "revisions": [
                    {
                        "revision": r.revision,
                        "created_by": r.created_by,
                        "note": r.note,
                        "source_pdf_sha256": r.source_pdf_sha256,
                        "created_at": r.created_at.isoformat()
                        if r.created_at is not None
                        else None,
                    }
                    for r in rev_rows
                ],
                "source_pdf_path": getattr(ev, "source_pdf_path", None) if ev else None,
                "source_pdf_sha256": getattr(ev, "source_pdf_sha256", None) if ev else None,
                "source_page": getattr(ev, "source_page", None) if ev else None,
                "evidence_reference": _evidence_reference(ev) if ev else None,
                "imported_by": getattr(ev, "imported_by", None) if ev else None,
                "reviewed_by": getattr(ev, "reviewed_by", None) if ev else None,
                "reviewed_at": (
                    ev.reviewed_at.isoformat()
                    if ev is not None and ev.reviewed_at is not None
                    else None
                ),
                "attested_by": getattr(ev, "attested_by", None) if ev else None,
                "attested_institution": getattr(ev, "attested_institution", None) if ev else None,
                "attestation_reference": getattr(ev, "attestation_reference", None) if ev else None,
                "record_verified": bool(rec.verified),
                "has_evidence": ev is not None,
                "audit": [
                    {
                        "id": a.id,
                        "decision": a.decision,
                        "reviewer": a.reviewer,
                        "note": a.note,
                        "evidence_reference": a.evidence_reference,
                        "previous_state": a.previous_state,
                        "resulting_state": a.resulting_state,
                        "evidence_revision": rev_no_by_id.get(a.evidence_revision_id),
                        "created_at": a.created_at.isoformat()
                        if a.created_at is not None
                        else None,
                    }
                    for a in audits
                ],
            }
        )
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return {
        "case_id": case_id,
        "rows": rows,
        "counts": counts,
        "states": {
            "transcribed": STATE_TRANSCRIBED,
            "human_reviewed": STATE_HUMAN,
            "institution_verified": STATE_INSTITUTION,
            "rejected": STATE_REJECTED,
        },
        "policy_note": (
            "Human review confirms the transcription against the stored document. It does not "
            "verify the academic record and is not an institutional attestation."
        ),
    }


def submit_correction(
    db: Session,
    record_id: int,
    changes: dict[str, Any],
    note: Optional[str] = None,
    *,
    submitted_by: Optional[str] = None,
) -> dict[str, Any]:
    """Corrected transcription: append a NEW document revision (Phase 2).

    The previous revision snapshot is never touched. Verification state is
    reset to ``marksheet_transcribed`` (the old verification belonged to the
    old document) and every stored analysis of the case is marked stale.
    """
    ev = _evidence_for_record(db, record_id)
    clean = {
        k: v for k, v in (changes or {}).items() if k in _SNAPSHOT_FIELDS
    }
    if not clean:
        raise EvidenceReviewError(
            "No correctable transcription values supplied."
        )
    previous_revision = ev.current_revision or 1
    rev = append_revision(
        db, ev, created_by=submitted_by, note=note, changes=clean
    )
    rec = ev.record
    if rec is not None:
        mark_analyses_stale(
            db,
            rec.case_id,
            (
                f"evidence revision {previous_revision} -> {rev.revision} on "
                f"record {rec.id}"
            ),
        )
    db.commit()
    return {
        "evidence_id": ev.id,
        "record_id": record_id,
        "previous_revision": previous_revision,
        "revision": rev.revision,
        "state": ev.verification_state,
        "status": "revision_recorded",
        "submitted_by": submitted_by,
        "snapshot": _snapshot_of(ev),
    }
