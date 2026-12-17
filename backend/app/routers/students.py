from __future__ import annotations

import csv
import io
import json
import os

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    Analysis,
    CaseSubmission,
    RecoveryPlan,
    StudentCase,
    User,
    utcnow,
)
from app.schemas import (
    AssignIn,
    CaseEventOut,
    CaseSubmissionOut,
    CorrectionIn,
    CurriculumPinsIn,
    StudentCaseCreate,
    StudentCaseOut,
    StudentCasePurgeRequest,
    StudentCaseUpdate,
    SubmitIn,
)

router = APIRouter(
    tags=["students"],
    dependencies=[Depends(auth_lib.get_current_user)],
)

# Case statuses that behave like "submitted" for transition purposes.
# 'open'/'analysed'/'awaiting_review'/'closed' are legacy values preserved
# for existing rows and CSV imports — they are never rewritten.
SUBMITTED_LIKE = {"submitted", "open", "analysed", "awaiting_review"}

# The only value accepted by the purge endpoint as a scope acknowledgement.
PURGE_SCOPE = "permanent"
# Environment switch for the destructive operation. Purge is ON by default so
# the UI Delete button works out of the box; set ACADEMIC_ALLOW_CASE_PURGE=0
# to switch every purge off (the endpoint then returns 403).
PURGE_ENV_FLAG = "ACADEMIC_ALLOW_CASE_PURGE"
_PURGE_OFF_VALUES = {"0", "false", "no", "off"}


def purge_enabled() -> bool:
    """Whether the destructive purge endpoint is switched on.

    Enabled by default; any explicit off value (``0``/``false``/``no``/``off``)
    disables it.
    """
    return os.environ.get(PURGE_ENV_FLAG, "").strip().lower() not in _PURGE_OFF_VALUES

CSV_FIELDS = [
    "case_code",
    "name_or_alias",
    "previous_institution",
    "target_institution",
    "programme",
    "discipline",
    "previous_enrollment_start",
    "previous_enrollment_end",
    "interruption_months",
    "source_curriculum_version",
    "target_curriculum_version",
    "verified_records_summary",
    "learning_evidence_notes",
    "status",
    "is_illustrative_demo",
]


@router.get("", response_model=list[StudentCaseOut])
def list_cases(
    db: Session = Depends(get_db),
    archived: bool | None = None,
    user: User = Depends(auth_lib.get_current_user),
):
    """List student cases the caller may access.

    Students see only their own cases, faculty only assigned cases, admins
    every case. ``archived`` is optional: omitted returns every case
    (unchanged behaviour), ``false`` active only, ``true`` archived ones.
    """
    q = db.query(StudentCase)
    if archived is True:
        q = q.filter(StudentCase.archived_at.is_not(None))
    elif archived is False:
        q = q.filter(StudentCase.archived_at.is_(None))
    ids = auth_lib.accessible_case_ids(db, user)
    if ids is not None:
        q = q.filter(StudentCase.id.in_(ids))
    return q.order_by(StudentCase.id).all()


def _generate_case_code(db: Session) -> str:
    """Unique server-generated application reference (students never
    invent case codes)."""
    import secrets
    import string

    alphabet = string.ascii_uppercase + string.digits
    for _ in range(20):
        code = "APP-" + "".join(secrets.choice(alphabet) for _ in range(6))
        if not db.query(StudentCase).filter(StudentCase.case_code == code).first():
            return code
    raise HTTPException(500, "Could not generate a unique application reference")


@router.post("", response_model=StudentCaseOut, status_code=201)
def create_case(
    body: StudentCaseCreate,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    if not (body.case_code or "").strip():
        body = body.model_copy(update={"case_code": _generate_case_code(db)})
    if db.query(StudentCase).filter(StudentCase.case_code == body.case_code).first():
        raise HTTPException(400, f"case_code {body.case_code} already exists")
    data = body.model_dump()
    # Phase 3: creation-time pins must be complete + valid (both ids).
    _src_id = data.get("source_curriculum_version_id")
    _tgt_id = data.get("target_curriculum_version_id")
    if (_src_id is None) != (_tgt_id is None):
        raise HTTPException(
            400, "Both source and target curriculum version ids are required to pin"
        )
    if _src_id is not None:
        from app.models import CurriculumVersion
        from app.services.curriculum_pins import validate_pin_pair

        _s = db.get(CurriculumVersion, _src_id)
        _t = db.get(CurriculumVersion, _tgt_id)
        if _s is None or _t is None:
            raise HTTPException(400, "Pinned curriculum version not found")
        try:
            validate_pin_pair(_s, _t)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        # Student selections are PROPOSED curricula for preliminary
        # assessment — formal pinning stays a reviewer action.
        data["curriculum_pin_status"] = (
            "proposed" if user.role == "student" else "pinned"
        )
    if user.role == "student":
        # A student application always starts as a draft owned by the student.
        data["user_id"] = user.id
        data["status"] = "draft"
        # Phase 7 §15: students can never enable illustrative/demo mode;
        # that flag is staff/research provisioning only.
        data["is_illustrative_demo"] = False
    elif data.get("status") == "open":
        # Admin/staff-created cases enter the submitted queue by default.
        data["status"] = "submitted"
    obj = StudentCase(**data)
    db.add(obj)
    db.flush()
    auth_lib.record_event(
        db,
        obj.id,
        "created",
        user,
        {"case_code": obj.case_code, "status": obj.status},
    )
    db.commit()
    db.refresh(obj)
    return obj


@router.get("/{case_id}", response_model=StudentCaseOut)
def get_case(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    return auth_lib.ensure_case_access(db, user, case_id)


@router.patch("/{case_id}", response_model=StudentCaseOut)
def update_case(
    case_id: int,
    body: StudentCaseUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    obj = auth_lib.ensure_case_access(db, user, case_id)
    changes = body.model_dump(exclude_unset=True)
    if user.role == "student":
        # Students edit only while the application is editable, and never
        # the lifecycle status directly (submit/correction endpoints own it).
        changes.pop("status", None)
        if obj.status not in ("draft", "action_required"):
            raise HTTPException(
                409, f"Case cannot be edited while status is '{obj.status}'"
            )
    elif user.role == "faculty":
        raise HTTPException(403, "Faculty reviewers cannot edit case details")
    for k, v in changes.items():
        setattr(obj, k, v)
    db.commit()
    db.refresh(obj)
    return obj


@router.put("/{case_id}/curriculum-pins", response_model=StudentCaseOut)
def set_curriculum_pins(
    case_id: int,
    body: CurriculumPinsIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Authorized reviewer pin change (admin or assigned faculty).

    Pins explicit curriculum versions, writes audit history, and marks
    stored analyses stale. Published decisions are never rewritten.
    """
    obj = db.get(StudentCase, case_id)
    if obj is None:
        raise HTTPException(404, "Case not found")
    allowed = user.role == "admin" or (
        user.role == "faculty" and obj.assigned_faculty_id == user.id
    )
    if not allowed:
        raise HTTPException(403, "Only a reviewer can change curriculum pins")
    from app.services.curriculum_pins import set_case_pins

    try:
        set_case_pins(
            db,
            obj,
            source_version_id=body.source_curriculum_version_id,
            target_version_id=body.target_curriculum_version_id,
            actor=user,
            note=body.note,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.commit()
    db.refresh(obj)
    return obj


class ProposedCurriculumIn(BaseModel):
    source_curriculum_version_id: int
    target_curriculum_version_id: int


@router.put("/{case_id}/proposed-curriculum", response_model=StudentCaseOut)
def set_proposed_curriculum(
    case_id: int,
    body: ProposedCurriculumIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Student-proposed previous/intended curricula (guided creation).

    Owner-student only, only while the case is editable and not yet
    reviewer-pinned. This never creates a formal pin: ``curriculum_pins``
    remains reviewer authority, and preliminary assessment treats
    proposed versions as student selections to be confirmed at review.
    Cross-programme / cross-university pairs are rejected server-side.
    """
    obj = auth_lib.ensure_case_access(db, user, case_id)
    if user.role != "student":
        raise HTTPException(403, "Only the owning student can propose curricula")
    if obj.status not in ("draft", "action_required"):
        raise HTTPException(
            409, f"Curriculum can only be proposed while the application is editable (status '{obj.status}')"
        )
    if getattr(obj, "curriculum_pin_status", None) == "pinned":
        raise HTTPException(
            409, "Curriculum is formally pinned by a reviewer and cannot be changed by the student"
        )
    from app.models import CurriculumVersion
    from app.services.curriculum_pins import _version_label, validate_pin_pair

    _s = db.get(CurriculumVersion, body.source_curriculum_version_id)
    _t = db.get(CurriculumVersion, body.target_curriculum_version_id)
    if _s is None or _t is None:
        raise HTTPException(400, "Selected curriculum version not found")
    try:
        validate_pin_pair(_s, _t)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    obj.source_curriculum_version_id = _s.id
    obj.target_curriculum_version_id = _t.id
    obj.source_curriculum_version = _version_label(_s)
    obj.target_curriculum_version = _version_label(_t)
    obj.curriculum_pin_status = "proposed"
    obj.curriculum_pin_note = "student-proposed previous/intended curricula, subject to reviewer confirmation"
    auth_lib.record_event(
        db, obj.id, "proposed_curriculum_selected", user,
        {"source_curriculum_version_id": _s.id, "target_curriculum_version_id": _t.id},
    )
    db.commit()
    db.refresh(obj)
    return obj


@router.delete("/{case_id}", status_code=204)
def delete_case(
    case_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Soft delete: archive the case, destroy nothing.

    Historically this endpoint hard-deleted the case, which cascaded through
    ``StudentCase.records -> AcademicRecord.evidence`` and erased the
    marksheet evidence (24 rows were lost exactly this way). Deleting is now an
    archive: the case is flagged and every academic record, evidence row,
    analysis and recovery plan stays in place. Permanent removal requires the
    separately authorised ``POST /{case_id}/purge`` operation.
    """
    obj = db.get(StudentCase, case_id)
    if not obj:
        raise HTTPException(404, "Case not found")
    if obj.archived_at is None:
        obj.archived_at = utcnow()
        db.commit()
    return None


@router.post("/{case_id}/archive", response_model=StudentCaseOut)
def archive_case(
    case_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Archive a case (soft delete). Nothing is deleted."""
    obj = db.get(StudentCase, case_id)
    if not obj:
        raise HTTPException(404, "Case not found")
    if obj.archived_at is None:
        obj.archived_at = utcnow()
        db.commit()
        db.refresh(obj)
    return obj


@router.post("/{case_id}/unarchive", response_model=StudentCaseOut)
def unarchive_case(
    case_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Restore an archived case to active use."""
    obj = db.get(StudentCase, case_id)
    if not obj:
        raise HTTPException(404, "Case not found")
    if obj.archived_at is not None:
        obj.archived_at = None
        db.commit()
        db.refresh(obj)
    return obj


# ----- Phase 1 application lifecycle ----------------------------------------


def _submission_payload(case: StudentCase) -> dict:
    return {
        "case_code": case.case_code,
        "name_or_alias": case.name_or_alias,
        "previous_institution": case.previous_institution,
        "target_institution": case.target_institution,
        "programme": case.programme,
        "discipline": case.discipline,
        "previous_enrollment_start": case.previous_enrollment_start,
        "previous_enrollment_end": case.previous_enrollment_end,
        "interruption_months": case.interruption_months,
        "source_curriculum_version": case.source_curriculum_version,
        "target_curriculum_version": case.target_curriculum_version,
        "verified_records_summary": case.verified_records_summary,
        "learning_evidence_notes": case.learning_evidence_notes,
        "status": case.status,
    }


def _next_submission_no(db: Session, case_id: int) -> int:
    last = (
        db.query(CaseSubmission)
        .filter(CaseSubmission.case_id == case_id)
        .order_by(CaseSubmission.submission_no.desc())
        .first()
    )
    return (last.submission_no + 1) if last else 1


@router.post("/{case_id}/submit", response_model=StudentCaseOut)
def submit_case(
    case_id: int,
    body: SubmitIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Submit a draft, or resubmit after a correction request.

    The case code never changes. Every submission appends an immutable
    ``case_submissions`` snapshot, so the previous submission is retained.
    """
    obj = auth_lib.ensure_case_access(db, user, case_id)
    if user.role != "student":
        raise HTTPException(403, "Only the owning student can submit")

    resubmission = obj.status == "action_required"
    if not resubmission and obj.status != "draft":
        raise HTTPException(
            409, f"Cannot submit from status '{obj.status}'"
        )
    if resubmission and body.verified_records_summary is not None:
        obj.verified_records_summary = body.verified_records_summary
    if resubmission and body.learning_evidence_notes is not None:
        obj.learning_evidence_notes = body.learning_evidence_notes

    # Phase 3: pin at submission when the association is reliable (single
    # source version behind records + unique programme target by label).
    # Ambiguous associations stay unpinned for authorized review — never guessed.
    if (
        obj.source_curriculum_version_id is None
        and obj.target_curriculum_version_id is None
    ):
        from app.models import CurriculumVersion
        from app.services.curriculum_pins import _source_record_version_ids, _year_of

        _src_ids = sorted(set(_source_record_version_ids(db, obj)))
        if len(_src_ids) == 1:
            _s = db.get(CurriculumVersion, _src_ids[0])
            _ty = _year_of(obj.target_curriculum_version)
            _cands = (
                db.query(CurriculumVersion)
                .filter(
                    CurriculumVersion.programme_id == _s.programme_id,
                    CurriculumVersion.year == _ty,
                )
                .all()
                if _s is not None and _ty is not None
                else []
            )
            if len(_cands) == 1 and _cands[0].id != _s.id:
                obj.source_curriculum_version_id = _s.id
                obj.target_curriculum_version_id = _cands[0].id
                obj.curriculum_pin_status = "pinned"
                obj.curriculum_pin_note = "pinned at submission (reliable association)"

    obj.status = "submitted"
    obj.correction_reason = None
    obj.updated_at = utcnow()

    snapshot = CaseSubmission(
        case_id=obj.id,
        submission_no=_next_submission_no(db, obj.id),
        submitted_by=user.id,
        submitted_by_username=user.username,
        payload_json=json.dumps(_submission_payload(obj), default=str),
    )
    db.add(snapshot)
    auth_lib.record_event(
        db,
        obj.id,
        "resubmitted" if resubmission else "submitted",
        user,
        {
            "submission_no": snapshot.submission_no,
            "notes": body.notes,
            "responded_to_correction": resubmission,
        },
    )
    db.commit()
    db.refresh(obj)
    return obj


@router.post("/{case_id}/request-correction", response_model=StudentCaseOut)
def request_correction(
    case_id: int,
    body: CorrectionIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Assigned faculty (or admin) sends the application back with a reason."""
    obj = auth_lib.ensure_case_access(db, user, case_id)
    if user.role == "faculty" and obj.assigned_faculty_id != user.id:
        raise HTTPException(403, "Only the assigned reviewer can request corrections")
    if user.role == "student":
        raise HTTPException(403, "Students cannot request corrections")
    if obj.status not in SUBMITTED_LIKE:
        raise HTTPException(
            409, f"Cannot request correction from status '{obj.status}'"
        )
    obj.status = "action_required"
    obj.correction_reason = body.reason.strip()
    obj.updated_at = utcnow()
    auth_lib.record_event(
        db,
        obj.id,
        "correction_requested",
        user,
        {"reason": obj.correction_reason},
    )
    db.commit()
    db.refresh(obj)
    return obj


@router.post("/{case_id}/assign", response_model=StudentCaseOut)
def assign_reviewer(
    case_id: int,
    body: AssignIn,
    db: Session = Depends(get_db),
    admin: User = Depends(auth_lib.require_admin),
):
    """Admin assigns (or reassigns) the faculty reviewer for a case."""
    obj = db.get(StudentCase, case_id)
    if not obj:
        raise HTTPException(404, "Case not found")
    faculty = db.get(User, body.faculty_user_id)
    if faculty is None or faculty.role != "faculty":
        raise HTTPException(400, "faculty_user_id must reference a faculty account")
    previous = obj.assigned_faculty_id
    obj.assigned_faculty_id = faculty.id
    obj.updated_at = utcnow()
    auth_lib.record_event(
        db,
        obj.id,
        "assigned",
        admin,
        {
            "faculty_user_id": faculty.id,
            "faculty_username": faculty.username,
            "previous_faculty_user_id": previous,
        },
    )
    db.commit()
    db.refresh(obj)
    return obj


@router.get("/{case_id}/events", response_model=list[CaseEventOut])
def case_events(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Append-only case history, oldest first."""
    auth_lib.ensure_case_access(db, user, case_id)
    from app.models import CaseEvent

    return (
        db.query(CaseEvent)
        .filter(CaseEvent.case_id == case_id)
        .order_by(CaseEvent.id)
        .all()
    )


@router.get("/{case_id}/submissions", response_model=list[CaseSubmissionOut])
def case_submissions(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Every retained submission snapshot for the case, oldest first."""
    auth_lib.ensure_case_access(db, user, case_id)
    return (
        db.query(CaseSubmission)
        .filter(CaseSubmission.case_id == case_id)
        .order_by(CaseSubmission.submission_no)
        .all()
    )


@router.post("/{case_id}/purge")
def purge_case(
    case_id: int,
    body: StudentCasePurgeRequest,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Permanently destroy a case and everything hanging off it.

    This is the ONLY operation that removes academic records or marksheet
    evidence. It is protected five ways and refuses to run unless every check
    passes:

    1. the caller must be an authenticated administrator;
    2. the ``ACADEMIC_ALLOW_CASE_PURGE`` environment switch must not be off;
    3. ``confirm_case_code`` must exactly match the stored case code;
    4. ``purge_scope`` must be the literal value ``permanent``;
    5. the caller must have reached this endpoint deliberately — it is a
       separate route from ``DELETE``, which only archives.
    """
    obj = db.get(StudentCase, case_id)
    if not obj:
        raise HTTPException(404, "Case not found")
    if not purge_enabled():
        raise HTTPException(
            403,
            f"Case purge is disabled on this server ({PURGE_ENV_FLAG}=0). "
            "Use DELETE (archive) for normal use.",
        )
    if body.confirm_case_code != obj.case_code:
        raise HTTPException(
            400,
            f"confirm_case_code must exactly match the case code "
            f"'{obj.case_code}' to authorise destruction.",
        )
    if body.purge_scope != PURGE_SCOPE:
        raise HTTPException(
            400,
            f"purge_scope must be '{PURGE_SCOPE}' to confirm permanent, "
            "irreversible removal of all records and evidence.",
        )

    records = db.query(AcademicRecord).filter(AcademicRecord.case_id == case_id).count()
    record_ids = [r.id for r in db.query(AcademicRecord.id).filter(AcademicRecord.case_id == case_id)]
    evidence = (
        db.query(AcademicResultEvidence)
        .filter(AcademicResultEvidence.academic_record_id.in_(record_ids))
        .count()
        if record_ids
        else 0
    )
    analyses = db.query(Analysis).filter(Analysis.case_id == case_id).count()
    plans = db.query(RecoveryPlan).filter(RecoveryPlan.case_id == case_id).count()
    case_code = obj.case_code

    # ORM cascade (StudentCase.records/analyses/recovery_plans -> ... ->
    # AcademicRecord.evidence) plus the ON DELETE CASCADE foreign keys remove
    # the whole tree consistently in one transaction.
    db.delete(obj)
    db.commit()

    return {
        "purged": {
            "case_id": case_id,
            "case_code": case_code,
            "academic_records": records,
            "academic_result_evidence": evidence,
            "analyses": analyses,
            "recovery_plans": plans,
        },
        "warning": "This data is not recoverable. Restore from a database backup only.",
    }


@router.get("/export/csv")
def export_csv(
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    rows = db.query(StudentCase).all()
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: getattr(r, k, None) for k in CSV_FIELDS})
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=student_cases.csv"},
    )


@router.post("/import/csv")
def import_csv(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
    atomic: bool = True,
):
    import pandas as pd

    try:
        df = pd.read_csv(io.BytesIO(file.file.read()))
    except Exception as exc:
        raise HTTPException(400, f"Could not parse CSV: {exc}")
    row_errors = []
    prepared = []
    for idx, row in df.iterrows():
        rn = int(idx) + 2
        code = str(row.get("case_code") or "").strip()
        if not code:
            row_errors.append({"row": rn, "column": "case_code", "message": "required"})
            continue
        if db.query(StudentCase).filter(StudentCase.case_code == code).first():
            row_errors.append({"row": rn, "column": "case_code", "message": "already exists"})
            continue
        status = str(row.get("status") or "open").strip()
        if status not in (
            "draft",
            "submitted",
            "action_required",
            "open",
            "analysed",
            "awaiting_review",
            "closed",
        ):
            row_errors.append({"row": rn, "column": "status", "message": f"invalid status '{status}'"})
            continue
        prepared.append(
            StudentCase(
                case_code=code,
                name_or_alias=str(row.get("name_or_alias") or code),
                previous_institution=str(row.get("previous_institution") or ""),
                target_institution=str(row.get("target_institution") or ""),
                programme=str(row.get("programme") or ""),
                discipline=_opt(row, "discipline"),
                previous_enrollment_start=_opt(row, "previous_enrollment_start"),
                previous_enrollment_end=_opt(row, "previous_enrollment_end"),
                interruption_months=_opt_int(row, "interruption_months"),
                source_curriculum_version=_opt(row, "source_curriculum_version"),
                target_curriculum_version=_opt(row, "target_curriculum_version"),
                verified_records_summary=_opt(row, "verified_records_summary"),
                learning_evidence_notes=_opt(row, "learning_evidence_notes"),
                status=status,
                is_illustrative_demo=str(row.get("is_illustrative_demo") or "false").lower() in ("1", "true", "yes"),
            )
        )
    if row_errors and atomic:
        return {"detail": f"Validation failed for {len(row_errors)} row(s)", "row_errors": row_errors, "imported": 0}
    for obj in prepared:
        db.add(obj)
    db.commit()
    return {"imported": len(prepared), "row_errors": row_errors}


def _opt(row, key):
    v = row.get(key)
    if v is None or (isinstance(v, float) and v != v):
        return None
    s = str(v).strip()
    return s or None


def _opt_int(row, key):
    v = _opt(row, key)
    if v is None:
        return None
    try:
        return int(float(v))
    except ValueError:
        return None
