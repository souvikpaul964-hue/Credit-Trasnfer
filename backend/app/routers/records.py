from __future__ import annotations

import csv
import io

import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import (
    AcademicRecord,
    Course,
    CourseVersion,
    CurriculumCourse,
    Semester,
    StudentCase,
    User,
)
from app.schemas import (
    AcademicRecordIn,
    AcademicRecordOut,
    EvidenceAttestationIn,
    EvidenceRevisionIn,
    EvidenceReviewIn,
    MarksheetImportIn,
    SemesterAttachIn,
    SemesterAttachOut,
)
from app.services.analysis_state import mark_analyses_stale
from app.services.evidence_review import (
    EvidenceReviewError,
    attest_institution,
    human_review,
    review_workspace,
    submit_correction,
)
from app.services.marksheet_evidence import (
    import_marksheet_evidence,
    preview_marksheet_evidence,
)

router = APIRouter(
    tags=["records"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


def _record_or_403(db: Session, user: User, record_id: int) -> AcademicRecord:
    """Load a record and enforce case access on its parent case."""
    rec = db.get(AcademicRecord, record_id)
    if rec is None:
        raise HTTPException(404, "Record not found")
    auth_lib.ensure_case_access(db, user, rec.case_id)
    return rec


def _evidence_state(record: AcademicRecord) -> str:
    """Explicit evidence state — never silently promoted."""
    ev = record.evidence
    if ev is None:
        return "none"
    return getattr(ev, "verification_state", None) or "marksheet_transcribed"


def _session_reviewer(user: User) -> str:
    """Reviewer identity is ALWAYS the authenticated session user (Phase 2)."""
    return (user.full_name or "").strip() or user.username


@router.get("", response_model=list[AcademicRecordOut])
def list_records(
    db: Session = Depends(get_db),
    case_id: int | None = None,
    user: User = Depends(auth_lib.get_current_user),
):
    q = db.query(AcademicRecord)
    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
        q = q.filter(AcademicRecord.case_id == case_id)
    else:
        q = auth_lib.apply_case_filter(q, AcademicRecord, db, user)
    out: list[dict] = []
    for r in q.all():
        ev = r.evidence
        out.append(
            {
                "id": r.id,
                "case_id": r.case_id,
                "course_version_id": r.course_version_id,
                "role": r.role,
                "verified": bool(r.verified),
                "verification_note": r.verification_note,
                "evidence_state": _evidence_state(r),
                "evidence_provenance": getattr(ev, "provenance", None) if ev else None,
                "letter_grade": getattr(ev, "letter_grade", None) if ev else None,
                "grade_point": getattr(ev, "grade_point", None) if ev else None,
                "credit_earned": getattr(ev, "credit_earned", None) if ev else None,
                "pass_status": getattr(ev, "pass_status", None) if ev else None,
                "source_pdf_path": getattr(ev, "source_pdf_path", None) if ev else None,
                "source_page": getattr(ev, "source_page", None) if ev else None,
                "imported_by": getattr(ev, "imported_by", None) if ev else None,
            }
        )
    return out


@router.get("/marksheet/preview")
def marksheet_preview(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Read-only preview of the stored grade-card transcription for a case."""
    auth_lib.ensure_case_access(db, user, case_id)
    return preview_marksheet_evidence(db, case_id)


@router.post("/marksheet/import")
def marksheet_import(
    body: MarksheetImportIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Import reviewer-confirmed grade-card transcriptions (INSERT-only)."""
    auth_lib.ensure_case_access(db, user, body.case_id)
    try:
        result = import_marksheet_evidence(
            db,
            body.case_id,
            body.confirmed_codes,
            _session_reviewer(user),
            body.note,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return result


@router.get("/evidence-review")
def evidence_review_workspace(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Course-wise review workspace: transcribed results and their state."""
    auth_lib.ensure_case_access(db, user, case_id)
    return review_workspace(db, case_id)


@router.post("/{record_id}/evidence-review")
def record_evidence_review(
    record_id: int,
    body: EvidenceReviewIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Record a human review decision for one transcribed result.

    The reviewer identity comes from the authenticated session (Phase 2) and
    the decision is linked to the exact evidence revision reviewed.
    """
    _record_or_403(db, user, record_id)
    try:
        return human_review(
            db,
            record_id,
            _session_reviewer(user),
            body.note,
            body.decision,
            reviewer_user=user,
        )
    except EvidenceReviewError as exc:
        raise HTTPException(409, str(exc))


@router.post("/{record_id}/evidence/attestation")
def record_evidence_attestation(
    record_id: int,
    body: EvidenceAttestationIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Record an explicit institutional attestation for one result.

    The attesting officer is the authenticated session user (Phase 2).
    """
    _record_or_403(db, user, record_id)
    try:
        return attest_institution(
            db,
            record_id,
            _session_reviewer(user),
            body.institution,
            body.attestation_reference,
            body.note,
            reviewer_user=user,
        )
    except EvidenceReviewError as exc:
        raise HTTPException(409, str(exc))


@router.post("/{record_id}/evidence/revision")
def record_evidence_revision(
    record_id: int,
    body: EvidenceRevisionIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Append a corrected transcription as a NEW document revision (Phase 2).

    Previous revisions are never overwritten; verification state resets to
    ``marksheet_transcribed`` and stored analyses of the case become stale.
    """
    _record_or_403(db, user, record_id)
    changes = body.model_dump(exclude={"note"})
    changes = {k: v for k, v in changes.items() if v is not None}
    try:
        result = submit_correction(
            db,
            record_id,
            changes,
            body.note,
            submitted_by=_session_reviewer(user),
        )
    except EvidenceReviewError as exc:
        raise HTTPException(409, str(exc))
    rec = db.get(AcademicRecord, record_id)
    auth_lib.record_event(
        db,
        rec.case_id,
        "evidence_revision",
        user,
        detail={
            "record_id": record_id,
            "revision": result["revision"],
            "previous_revision": result["previous_revision"],
        },
    )
    db.commit()
    return result


@router.post("", response_model=AcademicRecordOut, status_code=201)
def create_record(
    body: AcademicRecordIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    auth_lib.ensure_case_access(db, user, body.case_id)
    if not db.get(CourseVersion, body.course_version_id):
        raise HTTPException(404, "Course version not found")
    obj = AcademicRecord(**body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.post("/attach-semester", response_model=SemesterAttachOut)
def attach_semester(
    body: SemesterAttachIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Attach every course of a semester to a case under one role.

    INSERT-ONLY bulk operation:
    - duplicates (same case + course_version + role) are skipped, never updated;
    - existing records (grades, verified flags, evidence) are never touched;
    - new records carry no academic results — target rows stay programme
      requirements, source rows stay claims; verification is only set when the
      caller explicitly opts in (verified=True, default False);
    - each insert runs in a savepoint so a failure cannot corrupt the batch.
    """
    auth_lib.ensure_case_access(db, user, body.case_id)
    sem = db.get(Semester, body.semester_id)
    if not sem:
        raise HTTPException(404, "Semester not found")

    offerings = (
        db.query(CurriculumCourse).filter(CurriculumCourse.semester_id == sem.id).all()
    )
    if not offerings:
        raise HTTPException(400, "Selected semester has no courses to attach.")

    attached = 0
    existed = 0
    failed = 0
    for off in offerings:
        versions = (
            db.query(CourseVersion)
            .filter(CourseVersion.curriculum_offering_id == off.id)
            .all()
        )
        if not versions:
            failed += 1
            continue
        for ver in versions:
            already = (
                db.query(AcademicRecord)
                .filter(
                    AcademicRecord.case_id == body.case_id,
                    AcademicRecord.course_version_id == ver.id,
                    AcademicRecord.role == body.role,
                )
                .first()
            )
            if already is not None:
                existed += 1
                continue
            try:
                with db.begin_nested():
                    db.add(
                        AcademicRecord(
                            case_id=body.case_id,
                            course_version_id=ver.id,
                            role=body.role,
                            verified=body.verified,
                        )
                    )
                    db.flush()
                attached += 1
            except IntegrityError:
                existed += 1
    db.commit()

    year = sem.curriculum_version.year if sem.curriculum_version else None
    return SemesterAttachOut(
        attached=attached,
        existed=existed,
        failed=failed,
        total=len(offerings),
        semester=f"{year} · Semester {sem.number}" if year else f"Semester {sem.number}",
    )


@router.delete("/{record_id}", status_code=204)
def delete_record(
    record_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    obj_rec = _record_or_403(db, user, record_id)
    case_id = obj_rec.case_id
    obj = db.get(AcademicRecord, record_id)
    db.delete(obj)
    mark_analyses_stale(db, case_id, f"academic record {record_id} deleted")
    db.commit()


@router.get("/export/csv")
def export_csv(
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    rows = db.query(AcademicRecord).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "case_code",
            "role",
            "course_code",
            "course_title",
            "institution",
            "credits",
            "total_workload_hours",
            "curriculum_version",
            "completion_date",
            "grade",
            "description",
            "syllabus_text",
            "objectives_text",
            "prerequisites_text",
            "prerequisite_status",
            "verified",
        ]
    )
    for r in rows:
        cv = r.course_version
        c = cv.course if cv else None
        w.writerow(
            [
                r.case.case_code if r.case else r.case_id,
                r.role,
                c.course_code if c else "",
                c.title if c else "",
                c.institution if c else "",
                cv.credits if cv else "",
                cv.total_workload_hours if cv else "",
                cv.curriculum_version if cv else "",
                cv.completion_date if cv else "",
                # Phase 2B: student grade from THIS record's case evidence,
                # never the shared CourseVersion.grade curriculum field.
                (r.evidence.letter_grade if getattr(r, "evidence", None) else "") or "",
                (cv.description or "") if cv else "",
                (cv.syllabus_text or "") if cv else "",
                (cv.objectives_text or "") if cv else "",
                (cv.prerequisites_text or "") if cv else "",
                (cv.prerequisite_status or "unknown") if cv else "unknown",
                r.verified,
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=academic_records.csv"},
    )


@router.post("/import/csv")
def import_csv(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    try:
        df = pd.read_csv(io.BytesIO(file.file.read()))
    except Exception as exc:
        raise HTTPException(400, f"Could not parse CSV: {exc}")
    errors = []
    created = 0
    for idx, row in df.iterrows():
        rn = int(idx) + 2
        # Missing markers (NaN/None/blank/whitespace) normalise to None before
        # validation; blank cells are never accepted as literal identifiers.
        case_code = _ident_s(row, "case_code")
        if not case_code:
            errors.append({"row": rn, "column": "case_code", "message": "required"})
            continue
        case = db.query(StudentCase).filter(StudentCase.case_code == case_code).first()
        if not case:
            errors.append({"row": rn, "column": "case_code", "message": f"'{case_code}' not found"})
            continue
        role = _ident_s(row, "role")
        if role not in ("source", "target"):
            errors.append({"row": rn, "column": "role", "message": "must be source|target"})
            continue
        code = _ident_s(row, "course_code")
        title = _s(row, "course_title")
        inst = _ident_s(row, "institution")
        if not code or not title or not inst:
            errors.append({"row": rn, "column": "course_*", "message": "course_code/title/institution required"})
            continue
        c_present, credits = _num_cell(row, "credits")
        w_present, workload = _num_cell(row, "total_workload_hours")
        if credits is None:
            errors.append(
                {
                    "row": rn,
                    "column": "credits",
                    "message": "required" if not c_present else "must be numeric",
                }
            )
            continue
        if workload is None:
            errors.append(
                {
                    "row": rn,
                    "column": "total_workload_hours",
                    "message": "required" if not w_present else "must be numeric",
                }
            )
            continue
        if credits <= 0:
            errors.append({"row": rn, "column": "credits", "message": "must be > 0"})
            continue
        if workload < 0:
            errors.append({"row": rn, "column": "total_workload_hours", "message": "must be >= 0"})
            continue
        course = (
            db.query(Course)
            .filter(Course.course_code == code, Course.institution == inst)
            .first()
        )
        if not course:
            course = Course(course_code=code, title=title, institution=inst)
            db.add(course)
            db.flush()
        pre_text = _s(row, "prerequisites_text")
        pre_status_raw = _ident_s(row, "prerequisite_status")
        if pre_status_raw in ("unknown", "confirmed_none", "listed"):
            pre_status = pre_status_raw
        elif pre_status_raw:
            errors.append(
                {
                    "row": rn,
                    "column": "prerequisite_status",
                    "message": "must be one of unknown|confirmed_none|listed",
                }
            )
            continue
        else:
            from app.engines.equivalence_engine import derive_prerequisite_status

            pre_status = derive_prerequisite_status(pre_text)
        cv = CourseVersion(
            course=course,
            version_label=_ident_s(row, "curriculum_version") or "v1",
            credits=credits,
            total_workload_hours=workload,
            completion_date=_s(row, "completion_date"),
            grade=_s(row, "grade"),
            description=_s(row, "description"),
            syllabus_text=_s(row, "syllabus_text"),
            objectives_text=_s(row, "objectives_text"),
            prerequisites_text=pre_text,
            prerequisite_status=pre_status,
            curriculum_version=_s(row, "curriculum_version"),
        )
        db.add(cv)
        db.flush()
        db.add(
            AcademicRecord(
                case_id=case.id,
                course_version_id=cv.id,
                role=role,
                verified=(_ident_s(row, "verified") or "false").lower()
                in ("1", "1.0", "true", "yes"),
            )
        )
        created += 1
    db.commit()
    if errors:
        return {"detail": f"Validation failed for {len(errors)} row(s)", "row_errors": errors, "imported": created}
    return {"imported": created, "row_errors": []}


def _s(row, key):
    v = row.get(key)
    if v is None or (isinstance(v, float) and v != v):
        return None
    s = str(v).strip()
    return s or None


# Placeholder tokens that must never be accepted as identifiers.
_PLACEHOLDER_IDS = {"nan", "none", "null", "n/a", "na", "n.a."}


def _ident_s(row, key):
    """Identifier cell: missing/placeholder -> None (never a literal identifier)."""
    s = _s(row, key)
    if s is not None and s.lower() in _PLACEHOLDER_IDS:
        return None
    return s


def _num_cell(row, key):
    """Numeric cell -> (present, value).

    Missing/NaN -> (False, None). Present but non-numeric/non-finite ->
    (True, None). Literal 0 is preserved and returned as 0.0.
    """
    v = row.get(key)
    if v is None or (isinstance(v, float) and v != v):
        return False, None
    if isinstance(v, bool):
        return True, None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return True, None
    if f != f or f in (float("inf"), float("-inf")):
        return True, None
    return True, f
