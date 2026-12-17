"""Categorised Academic Records view (read-only).

Separates the stored academic records into the three maintained categories
(credit-bearing / zero-credit audit / GPC) plus an explicit
"classification needs review" bucket, so the Records page never shows an
audit course and a GPC course as if they were the same thing.

Rules:
- nothing is written; the view is derived from stored columns only;
- a stored classification is never overridden — only flagged;
- credits and workload hours are reported separately: workload is not credit;
- a zero-credit course is never assumed to be an audit.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import AcademicRecord, AcademicResultEvidence, StudentCase
from app.services.course_classification import (
    CATEGORY_ORDER,
    classify_record,
)


def _row(db: Session, record: AcademicRecord, classification: dict[str, Any]) -> dict[str, Any]:
    cv = record.course_version
    course = cv.course if cv is not None else None
    evidence: Optional[AcademicResultEvidence] = record.evidence
    if evidence is None:
        evidence = (
            db.query(AcademicResultEvidence)
            .filter(AcademicResultEvidence.academic_record_id == record.id)
            .first()
        )
    code = None
    title = None
    if course is not None:
        code = course.course_code
        title = course.title
    if cv is not None:
        title = (cv.title or title)
    offering = None
    semester = None
    offering_id = getattr(cv, "curriculum_offering_id", None) if cv is not None else None
    if offering_id:
        from app.models import CurriculumCourse

        offering = db.get(CurriculumCourse, offering_id)
        if offering is not None and offering.semester is not None:
            semester = offering.semester.number
    return {
        "record_id": record.id,
        "case_id": record.case_id,
        "role": record.role,
        "course_version_id": record.course_version_id,
        "course_code": code,
        "course_title": title,
        "credits": classification["credits"],
        "workload_hours": classification["workload_hours"],
        "credit_category": classification["category"],
        "credit_category_label": classification["category_label"],
        "classification_basis": classification["basis"],
        "classification_basis_label": classification["basis_label"],
        "stored_component_kind": classification["stored_component_kind"],
        "stored_course_type": classification["stored_course_type"],
        "stored_is_audit": classification["stored_is_audit"],
        "needs_manual_review": classification["needs_manual_review"],
        "review_reasons": classification["review_reasons"],
        "notes": classification["notes"],
        "semester": semester,
        "verified": bool(record.verified),
        "pass_status": evidence.pass_status if evidence is not None else None,
        "letter_grade": evidence.letter_grade if evidence is not None else None,
        "credit_earned": evidence.credit_earned if evidence is not None else None,
        "source_filename": evidence.source_filename if evidence is not None else None,
    }


def compute_records_summary(
    db: Session,
    case_id: Optional[int] = None,
    case_ids: Optional[list[int]] = None,
) -> dict[str, Any]:
    """Categorised record rows + summary counts (read-only).

    ``case_ids=None`` means every case (admin scope); otherwise only the
    caller's accessible cases are summarised.
    """
    q = db.query(AcademicRecord)
    if case_id is not None:
        q = q.filter(AcademicRecord.case_id == case_id)
    elif case_ids is not None:
        q = q.filter(AcademicRecord.case_id.in_(case_ids))
    records = q.order_by(AcademicRecord.case_id, AcademicRecord.role, AcademicRecord.id).all()

    sections: dict[str, list[dict[str, Any]]] = {key: [] for key in CATEGORY_ORDER}
    totals = {
        key: {"courses": 0, "credits": 0.0, "workload_hours": 0.0}
        for key in CATEGORY_ORDER
    }
    for record in records:
        classification = classify_record(db, record)
        row = _row(db, record, classification)
        sections[classification["category"]].append(row)
        bucket = totals[classification["category"]]
        bucket["courses"] += 1
        bucket["credits"] += float(classification["credits"] or 0.0)
        bucket["workload_hours"] += float(classification["workload_hours"] or 0.0)
    for key in totals:
        totals[key]["credits"] = round(totals[key]["credits"], 3)
        totals[key]["workload_hours"] = round(totals[key]["workload_hours"], 3)

    cases = {
        row["case_id"]: row["case_id"] for row in (r for s in sections.values() for r in s)
    }
    review_rows = [
        row
        for bucket in sections.values()
        for row in bucket
        if row["needs_manual_review"]
    ]

    return {
        "case_id": case_id,
        "total_records": len(records),
        "case_ids": sorted(cases),
        "sections": {
            key: {
                "category": key,
                "label": sections[key][0]["credit_category_label"] if sections[key] else None,
                "count": len(sections[key]),
                "credits": totals[key]["credits"],
                "workload_hours": totals[key]["workload_hours"],
                "rows": sections[key],
            }
            for key in CATEGORY_ORDER
        },
        "counts": {
            "total_records": len(records),
            **{key: len(sections[key]) for key in CATEGORY_ORDER},
            "needs_manual_review": len(review_rows),
        },
        "classification_review": review_rows,
        "notes": [
            "Credit-bearing, zero-credit audit and GPC courses are listed "
            "separately; workload hours are never treated as credits.",
            "A zero-credit course without an explicit audit or GPC marker is not "
            "assumed to be an audit — it is flagged for manual review.",
            "Stored classifications are preserved and never overridden.",
            "This view reads stored records only; it creates no grades, "
            "evidence or approvals.",
        ],
    }


def case_exists(db: Session, case_id: int) -> bool:
    return db.get(StudentCase, case_id) is not None
