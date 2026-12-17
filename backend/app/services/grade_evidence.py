"""Grade-card evidence: persistent, traceable result rows for AcademicRecords.

Syncs ONE case's preliminary marksheet grades (student tap / OCR draft /
office entry, stored per case in preliminary_grades) into one
AcademicResultEvidence row per matched SOURCE academic record. No global
transcription file is read.

Guardrails:
- Values are copied exactly as printed; missing fields stay NULL (never invented).
- pass_status is derived ONLY from a printed letter grade (FAIL_GRADES set);
  no printed grade => pass_status NULL (not a pass, not a fail).
- AcademicRecord.verified (authenticity) is never touched here: verification
  and examination completion are separate concepts.
- TARGET-role records are never given evidence rows.
- Idempotent: existing evidence rows are preserved (never overwritten).
- Provenance refresh: if an existing row's source_filename differs from the
  case's uploaded marksheet filename, ONLY source_filename is
  updated — grades, marks, credits and pass_status stay untouched.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    CaseDocument,
    CurriculumCourse,
    PreliminaryGrade,
)

from app.services.grading_policy import PROTOTYPE_FAIL_GRADES as _FAIL_SET
from app.services.grading_policy import PROTOTYPE_POINTS as _GRADE_POINTS
from app.services.grading_policy import pass_status_for as _policy_pass_status

FAIL_GRADES = set(_FAIL_SET)


def pass_status_for(letter_grade: Optional[str]) -> Optional[str]:
    """pass | fail | None — membership-safe prototype conversion.

    Phase 3A: a recorded letter outside the prototype map is *unclassified*
    (None), never an invented pass. (Established-scale aware derivation
    lives in grading_policy.recorded_pass_status; sync paths with a DB
    session use that.)
    """
    if not letter_grade or not str(letter_grade).strip():
        return None
    return _policy_pass_status(str(letter_grade).strip().upper(), None) if str(letter_grade).strip().upper() in _GRADE_POINTS else (
        "fail" if str(letter_grade).strip().upper() in _FAIL_SET else None
    )


def verified_pass_state(
    record: Any,
    course_version: Any = None,
    evidence: Any = None,
) -> tuple[bool, str]:
    """Single verified-pass evidence predicate (D1/D2, Phase 2B).

    A SOURCE record represents completed prior learning only when ALL hold:
      1. the record is verified (authenticity), and
      2. a printed PASS grade exists on THIS CASE's grade-card evidence row
         for the record (never rejected evidence).

    ``course_version`` is accepted for signature compatibility with existing
    callers but is NEVER consulted for grades: ``CourseVersion.grade`` is a
    shared curriculum field and must never supply a student grade (Phase 2B
    §2). Missing evidence therefore stays "no printed grade evidence" —
    unknown, never a pass inferred from curriculum data.

    Returns (is_completed_pass, basis) where basis is a short provenance
    string used in policy explanations. Failed, unverified, ungraded,
    rejected-evidence and evidence-free records are never completed prior
    learning.
    """
    if record is None:
        return False, "no record"
    if not getattr(record, "verified", False):
        return False, "record unverified"
    if evidence is None:
        return False, "no printed grade evidence"
    if (getattr(evidence, "verification_state", None) or "") == "rejected":
        return False, "printed grade evidence rejected"
    status = getattr(evidence, "pass_status", None) or pass_status_for(
        getattr(evidence, "letter_grade", None)
    )
    if status == "pass":
        return True, "printed pass grade on stored evidence"
    if status == "fail":
        return False, "printed fail grade on stored evidence"
    return False, "no printed grade evidence"


def case_grade_state(
    record: Any,
    evidence: Any = None,
    preliminary_grade: Optional[str] = None,
    preliminary_source: Optional[str] = None,
) -> dict[str, Any]:
    """Canonical per-record grade tier for one student's case (Phase 2B).

    Single source for the grade provenance every assessment path reads:

    - ``verified_evidence`` — :func:`verified_pass_state` holds (verified
      record + printed pass/fail on this case's evidence, not rejected).
      Only this tier counts as verified earned credit / verified pass.
    - ``transcribed_evidence`` — this case has stored grade evidence with a
      printed grade, but the record is not verified (e.g. a pending
      ``marksheet_transcribed`` sync row): the printed grade is shown as
      preliminary-tier evidence and can never authorize credit by itself.
    - ``preliminary`` — the student's own tap / OCR draft / office entry for
      this case (``preliminary_grades``), pending reviewer verification.
    - ``None`` — no case-specific grade at all: missing stays missing
      (``insufficient_evidence`` downstream), never filled from curriculum
      data such as ``CourseVersion.grade``.

    Returns grade, grade_source, pass_status, the verified-pass flag +
    basis, and a coarse ``grade_tier`` used by the canonical classifier:
    verified_pass | transcribed_pass | preliminary_pass | fail | missing.
    """
    if (
        evidence is not None
        and getattr(evidence, "letter_grade", None)
        and (getattr(evidence, "verification_state", None) or "") != "rejected"
    ):
        passed, basis = verified_pass_state(record, None, evidence)
        status = pass_status_for(evidence.letter_grade)
        if record is not None and getattr(record, "verified", False) and basis != "printed grade evidence rejected":
            return {
                "grade": evidence.letter_grade,
                "grade_source": "verified_evidence",
                "pass_status": status,
                "verified_pass": bool(passed),
                "pass_basis": basis,
                "grade_tier": "verified_pass" if status == "pass" else ("fail" if status == "fail" else "recorded_unclassified"),
            }
        # Reviewer-checked transcription (human_reviewed/institution_verified):
        # the printed grade VALUE is verified even though record authenticity
        # (Analysis strict gate) is a separate concept that stays False here.
        if (getattr(evidence, "verification_state", None) or "") in (
            "human_reviewed",
            "institution_verified",
        ):
            return {
                "grade": evidence.letter_grade,
                "grade_source": "verified_evidence",
                "pass_status": status,
                "verified_pass": bool(passed),
                "pass_basis": "reviewer-verified printed grade on stored evidence",
                "grade_tier": "verified_pass" if status == "pass" else ("fail" if status == "fail" else "recorded_unclassified"),
            }
        return {
            "grade": evidence.letter_grade,
            "grade_source": "transcribed_evidence",
            "pass_status": status,
            "verified_pass": False,
            "pass_basis": basis,
            "grade_tier": "transcribed_pass" if status == "pass" else ("fail" if status == "fail" else "recorded_unclassified"),
        }
    if preliminary_grade:
        status = pass_status_for(preliminary_grade)
        return {
            "grade": preliminary_grade,
            "grade_source": "preliminary",
            "pass_status": status,
            "verified_pass": False,
            "pass_basis": "preliminary grade pending reviewer verification",
            "grade_tier": "preliminary_pass" if status == "pass" else ("fail" if status == "fail" else "recorded_unclassified"),
        }
    return {
        "grade": None,
        "grade_source": None,
        "pass_status": None,
        "verified_pass": False,
        "pass_basis": "no case-specific grade recorded",
        "grade_tier": "missing",
    }


def _norm(name: str) -> str:
    return " ".join((name or "").lower().split())


def _offering(db: Session, record: AcademicRecord) -> Optional[CurriculumCourse]:
    cv = record.course_version
    if not cv or not cv.curriculum_offering_id:
        return None
    return db.get(CurriculumCourse, cv.curriculum_offering_id)


def _match_record(
    db: Session, case_id: int, code: str, name: str
) -> Optional[AcademicRecord]:
    """Match a printed subject to a SOURCE record of the case by code, then title."""
    records = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "source")
        .all()
    )
    for r in records:
        off = _offering(db, r)
        if off and (off.course_code or "").strip() == code:
            return r
    if name:
        for r in records:
            off = _offering(db, r)
            if off and _norm(off.course_name) == _norm(name):
                return r
    return None


def sync_from_preliminary_grades(db: Session, case_id: int) -> dict[str, Any]:
    """Create missing evidence rows from THIS case's preliminary grades.

    Per-case only: rows are matched to this case's source records by stored
    academic_record_id first, then course code. No other case's grades are
    ever read. Idempotent; existing evidence is never overwritten (only a
    source-filename provenance refresh may update).
    """
    prelims = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case_id)
        .order_by(PreliminaryGrade.id)
        .all()
    )
    if not prelims:
        return {
            "created": 0,
            "skipped": 0,
            "updated": 0,
            "reason": "no preliminary marksheet grades for this case",
        }
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case_id, CaseDocument.doc_type == "marksheet")
        .order_by(CaseDocument.id)
        .all()
    )
    doc_by_id = {d.id: d for d in docs}
    latest_doc = docs[-1] if docs else None
    created = 0
    skipped = 0
    updated = 0
    for p in prelims:
        record = None
        if p.academic_record_id:
            cand = db.get(AcademicRecord, p.academic_record_id)
            if cand is not None and cand.case_id == case_id and cand.role == "source":
                record = cand
        if record is None:
            record = _match_record(db, case_id, p.course_code, "")
        if record is None:
            continue
        doc = doc_by_id.get(p.document_id) or latest_doc
        filename = doc.original_filename if doc else None
        if record.evidence is not None:
            ev = record.evidence
            # Provenance-only refresh: update traceability filename only.
            # Marks, grades, credits and pass_status are NEVER touched here.
            if filename and ev.source_filename != filename:
                ev.source_filename = filename
                updated += 1
            else:
                skipped += 1
            continue
        cv = record.course_version
        credits = (
            p.printed_credit
            if p.printed_credit is not None
            else (float(cv.credits) if cv is not None and cv.credits is not None else None)
        )
        gp = _GRADE_POINTS.get(p.grade)
        off = _offering(db, record)
        db.add(
            AcademicResultEvidence(
                academic_record_id=record.id,
                course_code=p.course_code or None,
                course_name=(off.course_name if off else None) or p.course_code,
                semester_number=p.semester_number
                or (off.semester.number if off is not None and off.semester else None),
                academic_year=None,
                exam_name=None,
                semester_result=None,
                letter_grade=p.grade or None,
                grade_point=gp,
                marks_obtained=None,
                marks_full=None,
                credit_earned=credits,
                credit_points=(gp * credits)
                if gp is not None and credits is not None
                else None,
                pass_status=pass_status_for(p.grade),
                source_filename=filename,
                source_page=p.page_number or 1,
                provenance="marksheet-transcribed",
                verification_state="marksheet_transcribed",
                # Stored path exactly as recorded on the document row — no
                # environment-specific directory prefix is invented here.
                source_pdf_path=doc.stored_path if doc else None,
                transcription_note=(
                    "Synced from this case's preliminary marksheet grades "
                    "(pending human review)."
                ),
            )
        )
        created += 1
    db.commit()
    return {"created": created, "skipped": skipped, "updated": updated}
