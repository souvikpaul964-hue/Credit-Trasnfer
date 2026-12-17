"""Idempotent restoration of ``AcademicResultEvidence`` rows.

Authoritative source: THIS case's preliminary marksheet grades
(``preliminary_grades`` — student tap / OCR draft / office entry) joined to
this case's uploaded marksheet documents. No global transcription file is
read, so restoration can never borrow another student's grades.

Safety rules:
- read-only unless ``apply=True`` is passed explicitly (dry run is the default);
- one transaction: nothing is written unless every row validates;
- idempotent: a record that already has an evidence row is skipped, never
  overwritten, so re-running can never create duplicates (the column is also
  ``UNIQUE`` at the database level);
- every target ``academic_record_id`` must exist, belong to the requested case
  and have ``role='source'`` — anything else is rejected before any insert;
- no academic record, course version, grade, verification flag, official
  mapping or approval status is ever modified here.

Run:  python -m app.services.evidence_restore --case 1          # dry run
      python -m app.services.evidence_restore --case 1 --apply   # write
"""
from __future__ import annotations

import argparse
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
from app.services.grade_evidence import pass_status_for

from app.services.grading_policy import PROTOTYPE_POINTS as _GRADE_POINTS

EVIDENCE_FIELDS = (
    "academic_record_id",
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


class EvidenceRestoreError(ValueError):
    """Raised when the payload fails validation; nothing is written."""


def _norm(name: str) -> str:
    return " ".join((name or "").lower().split())


def _offering(db: Session, record: AcademicRecord) -> Optional[CurriculumCourse]:
    cv = record.course_version
    if not cv or not cv.curriculum_offering_id:
        return None
    return db.get(CurriculumCourse, cv.curriculum_offering_id)


def source_records(db: Session, case_id: int) -> list[AcademicRecord]:
    return (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "source")
        .order_by(AcademicRecord.id)
        .all()
    )


def build_expected_rows(db: Session, case_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Turn THIS case's preliminary grades into validated evidence rows.

    Returns ``(rows, unmatched)`` where ``rows`` carry a resolved
    ``academic_record_id`` and ``unmatched`` lists preliminary entries that
    could not be matched to a source record of this case.
    """
    records = source_records(db, case_id)
    by_id = {r.id: r for r in records}
    by_code: dict[str, list[AcademicRecord]] = {}
    for rec in records:
        off = _offering(db, rec)
        if off is None:
            continue
        by_code.setdefault((off.course_code or "").strip(), []).append(rec)

    prelims = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case_id)
        .order_by(PreliminaryGrade.id)
        .all()
    )
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case_id, CaseDocument.doc_type == "marksheet")
        .order_by(CaseDocument.id)
        .all()
    )
    doc_by_id = {d.id: d for d in docs}
    latest_doc = docs[-1] if docs else None

    rows: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    for p in prelims:
        match: Optional[AcademicRecord] = None
        if p.academic_record_id and p.academic_record_id in by_id:
            match = by_id[p.academic_record_id]
        if match is None:
            cands = by_code.get((p.course_code or "").strip(), [])
            match = cands[0] if cands else None
        if match is None:
            unmatched.append(
                {"semester": p.semester_number, "code": p.course_code, "name": p.course_code}
            )
            continue
        off = _offering(db, match)
        cv = match.course_version
        credits = (
            p.printed_credit
            if p.printed_credit is not None
            else (float(cv.credits) if cv is not None and cv.credits is not None else None)
        )
        gp = _GRADE_POINTS.get(p.grade)
        doc = doc_by_id.get(p.document_id) or latest_doc
        year = (
            off.curriculum_version.year
            if off is not None and off.curriculum_version is not None
            else None
        )
        status = pass_status_for(p.grade)
        rows.append(
            {
                "academic_record_id": match.id,
                "course_code": p.course_code or None,
                "course_name": (off.course_name if off else None) or p.course_code,
                "semester_number": p.semester_number
                or (off.semester.number if off is not None and off.semester else None),
                "academic_year": f"{year}-{year + 1}" if isinstance(year, int) else None,
                "exam_name": None,
                "semester_result": "PP" if status == "pass" else ("F" if status == "fail" else None),
                "letter_grade": p.grade or None,
                "grade_point": gp,
                "marks_obtained": None,
                "marks_full": None,
                "credit_earned": credits,
                "credit_points": (gp * credits)
                if gp is not None and credits is not None
                else None,
                "pass_status": status,
                "source_filename": doc.original_filename if doc else None,
                "source_page": p.page_number or 1,
            }
        )
    rows.sort(key=lambda r: (r["semester_number"] or 0, r["academic_record_id"]))
    return rows, unmatched


def _validate(db: Session, case_id: int, rows: list[dict[str, Any]]) -> None:
    """Reject the whole payload before a single row is written."""
    if not rows:
        raise EvidenceRestoreError("no rows supplied")
    seen: set[int] = set()
    for row in rows:
        rid = row.get("academic_record_id")
        if not isinstance(rid, int):
            raise EvidenceRestoreError(f"academic_record_id must be an int, got {rid!r}")
        if rid in seen:
            raise EvidenceRestoreError(
                f"duplicate academic_record_id {rid} in payload — would violate UNIQUE"
            )
        seen.add(rid)
        record = db.get(AcademicRecord, rid)
        if record is None:
            raise EvidenceRestoreError(
                f"academic_record_id {rid} does not exist — reference rejected"
            )
        if record.case_id != case_id:
            raise EvidenceRestoreError(
                f"academic_record_id {rid} belongs to case {record.case_id}, not {case_id}"
            )
        if record.role != "source":
            raise EvidenceRestoreError(
                f"academic_record_id {rid} has role {record.role!r}; only 'source' "
                "records may carry examination evidence"
            )
        if record.evidence is not None:
            # Idempotency: an existing row is never duplicated or overwritten.
            continue


def restore_evidence(
    db: Session,
    case_id: int,
    *,
    dry_run: bool = True,
    rows: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Restore missing examination evidence for one case.

    Default is a dry run: nothing is written and the report describes exactly
    what an ``apply`` run would do. Pass ``dry_run=False`` to write, inside a
    single transaction.
    """
    if rows is None:
        has_prelim = (
            db.query(PreliminaryGrade.id)
            .filter(PreliminaryGrade.case_id == case_id)
            .first()
            is not None
        )
        if not has_prelim:
            raise EvidenceRestoreError(
                "no preliminary marksheet grades for this case — upload a "
                "marksheet and add or extract grades first"
            )
        rows, unmatched = build_expected_rows(db, case_id)
    else:
        unmatched = []
        rows = [dict(r) for r in rows]

    # Pre-existing state, always reported.
    existing_ids = {
        r.academic_record_id
        for r in db.query(AcademicResultEvidence)
        .join(AcademicRecord, AcademicRecord.id == AcademicResultEvidence.academic_record_id)
        .filter(AcademicRecord.case_id == case_id)
    }
    dangling = [
        r.id
        for r in db.query(AcademicResultEvidence)
        .outerjoin(AcademicRecord, AcademicRecord.id == AcademicResultEvidence.academic_record_id)
        .filter(AcademicRecord.id.is_(None))
    ]

    if rows:
        _validate(db, case_id, rows)

    to_create = [r for r in rows if r["academic_record_id"] not in existing_ids]
    already = [r for r in rows if r["academic_record_id"] in existing_ids]

    report: dict[str, Any] = {
        "dry_run": dry_run,
        "case_id": case_id,
        "source": "per-case preliminary grades (this case only)",
        "matched": len(rows),
        "already_present": len(already),
        "to_create": len(to_create),
        "created": 0,
        "unmatched": unmatched,
        "orphan_evidence_records": dangling,
        "errors": [],
        "rows_to_create": to_create,
    }

    if dry_run:
        report["status"] = "dry_run"
        return report

    try:
        for payload in to_create:
            db.add(AcademicResultEvidence(**{k: payload[k] for k in EVIDENCE_FIELDS}))
        db.flush()
        db.commit()
    except Exception:
        db.rollback()
        raise

    report["created"] = len(to_create)
    report["status"] = "applied"
    return report


def _main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Restore marksheet examination evidence (idempotent, dry-run by default)."
    )
    parser.add_argument("--case", type=int, default=1, help="student case id (default 1)")
    parser.add_argument(
        "--apply", action="store_true", help="actually write; without it this is a dry run"
    )
    args = parser.parse_args(argv)

    from app.database import SessionLocal

    db = SessionLocal()
    try:
        try:
            report = restore_evidence(db, args.case, dry_run=not args.apply)
        except EvidenceRestoreError as exc:
            print(f"REJECTED: {exc}")
            return 2
        finally:
            pass
        print(f"{'DRY RUN' if report['dry_run'] else 'APPLIED'} — case {report['case_id']}")
        print(f"  source               : {report['source']}")
        print(f"  matched subjects     : {report['matched']}")
        print(f"  already present      : {report['already_present']}")
        print(f"  {'would create' if report['dry_run'] else 'created':21}: {report['to_create'] if report['dry_run'] else report['created']}")
        print(f"  unmatched subjects   : {len(report['unmatched'])}")
        print(f"  orphan evidence rows : {len(report['orphan_evidence_records'])}")
        if report["unmatched"]:
            for u in report["unmatched"]:
                print(f"      UNMATCHED sem {u['semester']}: {u['code']} {u['name']}")
        if report["rows_to_create"]:
            print("  rows:")
            for r in report["rows_to_create"]:
                print(
                    f"      rec#{r['academic_record_id']:>3} sem{r['semester_number']} "
                    f"{r['course_code']:<12} {str(r['letter_grade']):<4} "
                    f"cr={r['credit_earned']} {r['pass_status']} <- {r['source_filename']}"
                )
        return 0 if not report["unmatched"] and not report["orphan_evidence_records"] else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(_main())
