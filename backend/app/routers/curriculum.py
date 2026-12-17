from __future__ import annotations

import json
from typing import Optional

from app import auth as auth_lib
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    Course,
    CourseVersion,
    CurriculumComparison,
    CurriculumCourse,
    CurriculumImportRun,
    CurriculumSource,
    CurriculumVersion,
    LearningOutcome,
    Programme,
    Semester,
    StudentCase,
    University,
    User,
)
from app.schemas import CurriculumCompareIn, CurriculumImportIn, StudentGapsOut
from app.engines.curriculum_evolution_engine import compare_versions
from app.engines.semantic_engine import model_status
from app.services.curriculum_import import import_all

router = APIRouter(
    tags=["curriculum"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


@router.post("/compare")
def compare(
    body: CurriculumCompareIn,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    course = db.get(Course, body.course_id)
    if not course:
        raise HTTPException(404, "Course not found")
    versions = {v.version_label: v for v in course.versions}
    if body.source_version_label not in versions:
        raise HTTPException(404, f"Source version '{body.source_version_label}' not found")
    if body.target_version_label not in versions:
        raise HTTPException(404, f"Target version '{body.target_version_label}' not found")
    src = versions[body.source_version_label]
    tgt = versions[body.target_version_label]

    def vd(v: CourseVersion):
        return {
            "version_label": v.version_label,
            "curriculum_version": v.curriculum_version,
            "total_workload_hours": v.total_workload_hours,
            "credits": v.credits,
            "description": v.description,
            "syllabus_text": v.syllabus_text,
            "prerequisites_text": v.prerequisites_text,
            "prerequisite_status": v.prerequisite_status or "unknown",
            "practical_components": v.practical_components,
            "assessment_description": v.assessment_description,
        }

    def od(v: CourseVersion):
        return [
            {"outcome_code": o.outcome_code, "description": o.description, "bloom_level": o.bloom_level}
            for o in v.outcomes
        ]

    result = compare_versions(vd(src), vd(tgt), od(src), od(tgt))
    result["course"] = {"id": course.id, "code": course.course_code, "title": course.title}
    result["semantic_method"] = model_status()["semantic_method"]
    rec = CurriculumComparison(
        course_id=course.id,
        source_version_label=body.source_version_label,
        target_version_label=body.target_version_label,
        result_json=json.dumps(result),
        semantic_method=result["semantic_method"],
    )
    db.add(rec)
    db.commit()
    result["comparison_id"] = rec.id
    return result


@router.get("/comparisons")
def list_comparisons(db: Session = Depends(get_db)):
    rows = db.query(CurriculumComparison).order_by(CurriculumComparison.id.desc()).limit(50).all()
    out = []
    for r in rows:
        try:
            payload = json.loads(r.result_json)
        except json.JSONDecodeError:
            payload = {}
        out.append(
            {
                "id": r.id,
                "course_id": r.course_id,
                "source_version_label": r.source_version_label,
                "target_version_label": r.target_version_label,
                "semantic_method": r.semantic_method,
                "result": payload,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Imported curriculum intelligence (read-only views + on-demand import)
# ---------------------------------------------------------------------------


def _loads(raw: Optional[str]) -> object:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


@router.get("/versions")
def list_versions(db: Session = Depends(get_db)):
    rows = (
        db.query(CurriculumVersion)
        .join(Programme)
        .join(University)
        .order_by(CurriculumVersion.year)
        .all()
    )
    out = []
    for v in rows:
        out.append(
            {
                "id": v.id,
                "year": v.year,
                "title_original": v.title_original,
                "programme": v.programme.name,
                "track_code": v.programme.track_code,
                "university": v.programme.university.name,
                "department_original": v.department_original,
                "format": v.format,
                "marks_scheme": v.marks_scheme,
                "declared_total_credits": v.declared_total_credits,
                "declared_total_marks": v.declared_total_marks,
                "computed_total_credits": v.computed_total_credits,
                "computed_total_marks": v.computed_total_marks,
                "semester_count": len(v.semesters),
                "course_count": sum(len(s.offerings) for s in v.semesters),
                "validation": _loads(v.validation_json),
                "components": _loads(v.components_json),
            }
        )
    return out


@router.get("/versions/{version_id}")
def version_detail(version_id: int, db: Session = Depends(get_db)):
    v = db.get(CurriculumVersion, version_id)
    if not v:
        raise HTTPException(404, "Curriculum version not found")
    cv_by_offering = {
        cv.curriculum_offering_id: cv.id
        for cv in db.query(CourseVersion).filter(CourseVersion.curriculum_offering_id.isnot(None))
    }
    semesters_out = []
    for sem in sorted(v.semesters, key=lambda s: s.number):
        courses_out = []
        for c in sorted(
            sem.offerings,
            key=lambda c: (
                c.sort_order if c.sort_order is not None else 10**6,
                c.source_row_index or 0,
            ),
        ):
            group = c.elective_group
            courses_out.append(
                {
                    "id": c.id,
                    "course_code": c.course_code,
                    "course_name": c.course_name,
                    "course_version_id": cv_by_offering.get(c.id),
                    "credits": c.credits,
                    "lecture_hours": c.lecture_hours,
                    "tutorial_hours": c.tutorial_hours,
                    "practical_hours": c.practical_hours,
                    "cia_marks": c.cia_marks,
                    "tee_marks": c.tee_marks,
                    "total_marks": c.total_marks,
                    "marks_scheme": c.marks_scheme,
                    "course_type": c.course_type,
                    "course_type_source": c.course_type_source,
                    "component_kind": c.component_kind,
                    "is_elective_group": c.is_elective_group,
                    "is_audit": c.is_audit,
                    "elective_group_label": c.elective_group_label,
                    "source_page": c.source_page,
                    "source_row_index": c.source_row_index,
                    "source_document": c.source_document,
                    "notes": c.notes,
                    "elective_group": (
                        {
                            "id": group.id,
                            "label": group.label,
                            "group_kind": group.group_kind,
                            "source_page": group.source_page,
                            "options": [
                                {
                                    "option_label": o.option_label,
                                    "title": o.title,
                                    "credits": o.credits,
                                    "credit_hours": o.credit_hours,
                                    "lecture_hours": o.lecture_hours,
                                    "tutorial_hours": o.tutorial_hours,
                                    "practical_hours": o.practical_hours,
                                    "source_page": o.source_page,
                                }
                                for o in sorted(
                                    group.options,
                                    key=lambda o: (
                                        o.sort_order
                                        if o.sort_order is not None
                                        else 10**6
                                    ),
                                )
                            ],
                        }
                        if group
                        else None
                    ),
                }
            )
        semesters_out.append(
            {
                "id": sem.id,
                "number": sem.number,
                "label": sem.label,
                "source_page": sem.source_page,
                "declared_total_credits": sem.declared_total_credits,
                "declared_total_marks": sem.declared_total_marks,
                "computed_total_credits": sem.computed_total_credits,
                "computed_total_marks": sem.computed_total_marks,
                "declared_cia_total": sem.declared_cia_total,
                "declared_tee_total": sem.declared_tee_total,
                "declared_l_hours_raw": sem.declared_l_hours_raw,
                "declared_t_hours_raw": sem.declared_t_hours_raw,
                "declared_p_hours_raw": sem.declared_p_hours_raw,
                "total_hours_raw": sem.total_hours_raw,
                "courses": courses_out,
            }
        )
    return {
        "id": v.id,
        "year": v.year,
        "title_original": v.title_original,
        "programme": v.programme.name,
        "track_code": v.programme.track_code,
        "university": v.programme.university.name,
        "department_original": v.department_original,
        "format": v.format,
        "marks_scheme": v.marks_scheme,
        "declared_total_credits": v.declared_total_credits,
        "declared_total_marks": v.declared_total_marks,
        "computed_total_credits": v.computed_total_credits,
        "computed_total_marks": v.computed_total_marks,
        "validation": _loads(v.validation_json),
        "components": _loads(v.components_json),
        "semesters": semesters_out,
    }


@router.get("/courses")
def explore_courses(
    year: Optional[int] = None,
    semester: Optional[int] = None,
    course_type: Optional[str] = None,
    component: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Browse imported offerings with filters (year / semester / type / text)."""
    query = db.query(CurriculumCourse).join(CurriculumVersion)
    if year is not None:
        query = query.filter(CurriculumVersion.year == year)
    if semester is not None:
        query = query.join(
            Semester, CurriculumCourse.semester_id == Semester.id
        ).filter(Semester.number == semester)
    if course_type:
        query = query.filter(CurriculumCourse.course_type == course_type)
    if component:
        query = query.filter(CurriculumCourse.component_kind == component)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            CurriculumCourse.course_code.ilike(like)
            | CurriculumCourse.course_name.ilike(like)
        )
    rows = query.order_by(
        CurriculumVersion.year, CurriculumCourse.course_code
    ).limit(500).all()
    return [
        {
            "id": c.id,
            "year": c.curriculum_version.year,
            "title_original": c.curriculum_version.title_original,
            "semester": c.semester.number if c.semester else None,
            "course_code": c.course_code,
            "course_name": c.course_name,
            "credits": c.credits,
            "cia_marks": c.cia_marks,
            "tee_marks": c.tee_marks,
            "total_marks": c.total_marks,
            "course_type": c.course_type,
            "component_kind": c.component_kind,
            "is_elective_group": c.is_elective_group,
            "is_audit": c.is_audit,
            "source_page": c.source_page,
            "source_document": c.source_document,
        }
        for c in rows
    ]


@router.get("/sources")
def list_sources(db: Session = Depends(get_db)):
    rows = (
        db.query(CurriculumSource)
        .order_by(CurriculumSource.curriculum_year.nullslast())
        .all()
    )
    out = []
    for s in rows:
        runs = (
            db.query(CurriculumImportRun)
            .filter_by(source_id=s.id)
            .order_by(CurriculumImportRun.id.desc())
            .limit(10)
            .all()
        )
        out.append(
            {
                "id": s.id,
                "file_path": s.file_path,
                "file_name": s.file_name,
                "sha256": s.sha256,
                "file_size": s.file_size,
                "page_count": s.page_count,
                "curriculum_year": s.curriculum_year,
                "year_detected": s.year_detected,
                "programme_title_detected": s.programme_title_detected,
                "status": s.status,
                "last_error": s.last_error,
                "last_imported_at": s.last_imported_at.isoformat()
                if s.last_imported_at
                else None,
                "curriculum_version_id": s.curriculum_version_id,
                "runs": [
                    {
                        "id": r.id,
                        "status": r.status,
                        "triggered_by": r.triggered_by,
                        "message": r.message,
                        "courses_imported": r.courses_imported,
                        "semesters_imported": r.semesters_imported,
                        "options_imported": r.options_imported,
                        "error": r.error,
                        "created_at": r.created_at.isoformat()
                        if r.created_at
                        else None,
                    }
                    for r in runs
                ],
            }
        )
    return out


@router.post("/import")
def trigger_import(
    body: CurriculumImportIn,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """On-demand import (CLI: python -m app.curriculum_import).

    Never runs at startup. Already-imported files (same sha256) are skipped
    unless force=true, which replaces that version's rows.
    """
    results = import_all(
        triggered_by="api",
        force=body.force,
        only_year=body.year,
        session=db,
    )
    return {
        "results": [
            {
                "source_path": r.source_path,
                "status": r.status,
                "message": r.message,
                "curriculum_version_id": r.curriculum_version_id,
                "courses_imported": r.courses_imported,
                "semesters_imported": r.semesters_imported,
                "options_imported": r.options_imported,
                "run_id": r.run_id,
                "validation": r.validation,
            }
            for r in results
        ]
    }


async def _save_curriculum_upload(file: UploadFile):
    """Validate + store an uploaded curriculum PDF (server-generated name)."""
    import re
    import uuid
    from pathlib import Path

    import pymupdf

    from app.services.curriculum_extraction import DEFAULT_CURRICULUM_ROOT

    name = Path(file.filename or "").name
    if not name.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF curriculum files are accepted")
    if (file.content_type or "").split(";")[0].strip().lower() not in (
        "application/pdf",
        "application/x-pdf",
        "",
    ):
        raise HTTPException(400, "Uploaded file is not a PDF")

    upload_dir = DEFAULT_CURRICULUM_ROOT / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    display = re.sub(r"[^A-Za-z0-9._\- ]+", "_", name)[:255] or "curriculum.pdf"
    final = upload_dir / f"{uuid.uuid4().hex}.pdf"

    def _drop() -> None:
        try:
            final.unlink(missing_ok=True)
        except OSError:
            pass  # Windows: a failed pymupdf open may still hold the handle

    size = 0
    head = b""
    try:
        with final.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                if len(head) < 8:
                    head += chunk[: 8 - len(head)]
                size += len(chunk)
                if size > 20 * 1024 * 1024:
                    raise HTTPException(413, "File exceeds the 20 MB upload limit")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "Uploaded file is empty")
        if not head.startswith(b"%PDF-"):
            raise HTTPException(400, "Uploaded file is not a PDF")
        with pymupdf.open(final) as doc:
            if doc.page_count < 1:
                raise HTTPException(400, "PDF has no pages")
            if doc.page_count > 500:
                raise HTTPException(400, "PDF exceeds the 500-page processing limit")
    except HTTPException:
        _drop()
        raise
    except Exception as exc:  # noqa: BLE001
        _drop()
        raise HTTPException(400, f"Could not read the uploaded PDF: {exc}") from exc
    return final, display, size


# Explicit document authority for structure imports. "unknown" is the
# default and is never upgraded to official without an administrator
# assertion in the import form.
STRUCTURE_AUTHORITIES = {
    "university_provided",
    "reconstructed_provisional",
    "unknown",
}


def _clean_authority(document_authority):
    value = (document_authority or "").strip()
    if not value:
        return "unknown"
    if value not in STRUCTURE_AUTHORITIES:
        raise HTTPException(
            400,
            f"Invalid document authority '{value}'; expected one of "
            f"{sorted(STRUCTURE_AUTHORITIES)}",
        )
    return value


def _import_metadata(institution_name, programme_name, programme_id, year, document_authority=None):
    meta: dict = {"authority_class": _clean_authority(document_authority)}
    if institution_name and institution_name.strip():
        meta["institution_name"] = institution_name.strip()
    if programme_name and programme_name.strip():
        meta["programme_name"] = programme_name.strip()
    if programme_id:
        meta["programme_id"] = int(programme_id)
    if year:
        meta["year"] = int(year)
    return meta


def _canonical_import_meta(metadata: dict) -> dict:
    """Normalised administrator-supplied metadata used for preview binding."""
    return {
        "institution_name": (metadata.get("institution_name") or "").strip(),
        "programme_name": (metadata.get("programme_name") or "").strip(),
        "programme_id": metadata.get("programme_id"),
        "year": metadata.get("year"),
        "authority_class": metadata.get("authority_class") or "unknown",
    }


def _preview_binding(sha256: str, metadata: dict) -> str:
    """Bind a confirmation to the exact previewed bytes + reviewed metadata."""
    import hashlib
    import json

    payload = json.dumps(
        {"sha256": sha256, "metadata": _canonical_import_meta(metadata)},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_PROGRAMME_TOKEN_STOPWORDS = {
    "b", "btech", "bt", "tech", "technology", "of", "in", "and", "the",
    "engineering", "science", "degree", "programme", "program", "track",
    "unified", "semester", "sem", "year",
}


def _programme_tokens(text: str) -> set[str]:
    """Comparable programme-name tokens (tech/technology normalised)."""
    import re as _re

    raw = _re.findall(r"[a-z0-9]+", (text or "").lower())
    out: set[str] = set()
    for token in raw:
        token = "technology" if token in ("tech", "technologies") else token
        if token in _PROGRAMME_TOKEN_STOPWORDS:
            continue
        out.add(token)
    return out


def _programme_titles_contradict(detected: str, selected: str) -> bool:
    """True when two programme titles share no meaningful token.

    Token comparison (not string equality) keeps legitimate configured
    aliases — e.g. a unified-track programme name versus the document's own
    title — free of false conflicts while still catching a genuinely
    different programme.
    """
    det = _programme_tokens(detected)
    sel = _programme_tokens(selected)
    if not det or not sel:
        return False
    return not (det & sel)


def _metadata_conflicts(cur, metadata: dict, db=None) -> list[str]:
    """Detected-vs-supplied conflicts requiring explicit admin resolution.

    Covers institution, curriculum year and programme (both a newly typed
    programme name and an explicitly selected existing programme).
    """
    conflicts: list[str] = []
    sup_institution = (metadata.get("institution_name") or "").strip()
    detected_institution = (getattr(cur, "university_name", None) or "").strip()
    if (
        sup_institution
        and detected_institution
        and sup_institution.lower() != detected_institution.lower()
    ):
        conflicts.append(
            f"Selected institution '{sup_institution}' differs from detected "
            f"'{detected_institution}'"
        )
    sup_year = metadata.get("year")
    cur_year = getattr(cur, "year_detected", None)
    if sup_year and cur_year and int(sup_year) != int(cur_year):
        conflicts.append(
            f"Selected year {sup_year} differs from detected title year {cur_year}"
        )

    detected_title = (getattr(cur, "programme_title", None) or "").strip()
    selected_programme = None
    programme_id = metadata.get("programme_id")
    if programme_id and db is not None:
        from app.models import Programme as _Programme

        selected_programme = db.get(_Programme, int(programme_id))
        if selected_programme is None:
            conflicts.append(f"Selected programme id {programme_id} no longer exists")
        else:
            if detected_title and _programme_titles_contradict(
                detected_title, selected_programme.name
            ):
                conflicts.append(
                    f"Selected programme '{selected_programme.name}' does not match the "
                    f"document's programme title '{detected_title}'"
                )
            selected_uni = (
                selected_programme.university.name
                if selected_programme.university is not None
                else ""
            )
            compare_institution = sup_institution or detected_institution
            if (
                selected_uni
                and compare_institution
                and selected_uni.lower() != compare_institution.lower()
            ):
                conflicts.append(
                    f"Selected programme belongs to institution '{selected_uni}' but the "
                    f"document/selection says '{compare_institution}'"
                )
    elif (metadata.get("programme_name") or "").strip() and detected_title:
        if _programme_titles_contradict(detected_title, metadata["programme_name"]):
            conflicts.append(
                f"New programme name '{metadata['programme_name']}' does not match the "
                f"document's programme title '{detected_title}'"
            )
    return conflicts


@router.post("/upload-preview")
async def upload_curriculum_preview(
    file: UploadFile = File(...),
    institution_name: str | None = Form(default=None),
    programme_name: str | None = Form(default=None),
    programme_id: int | None = Form(default=None),
    year: int | None = Form(default=None),
    document_authority: str | None = Form(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Parse-only preview of a curriculum structure PDF (writes nothing).

    Returns detected institution/programme/year plus any administrator-
    supplied metadata conflicts, semester/course structure, and duplicate
    detection — the administrator confirms against this exact file (the
    confirm call binds to its sha256 via expected_sha256).
    """
    from app.services.curriculum_extraction import extract_curriculum, sha256_of

    metadata = _import_metadata(institution_name, programme_name, programme_id, year, document_authority)
    final, display, size = await _save_curriculum_upload(file)
    try:
        digest = sha256_of(final)
        binding = _preview_binding(digest, metadata)
        try:
            cur = extract_curriculum(final, year_hint=year)
        except Exception as exc:  # noqa: BLE001 - unsupported layout etc.
            return {
                "supported": False,
                "error": str(exc),
                "detected": {"sha256": digest, "file_name": display, "file_size": size},
                "warnings": [str(exc)],
                "conflicts": [],
                "preview_binding": binding,
                "semesters": [],
            }
        warnings = list(cur.warnings)
        conflicts = _metadata_conflicts(cur, metadata, db=db)
        for conflict in conflicts:
            warnings.append(
                f"{conflict} — administrator input is used only after explicit "
                "conflict resolution on confirm."
            )
        sup_institution = (institution_name or "").strip()
        if not cur.university_name and not sup_institution:
            warnings.append(
                "University could not be detected from the document — supply the institution name before confirming."
            )
        if not (int(year) if year else (cur.year_detected or cur.year_hint)):
            warnings.append(
                "Curriculum year could not be detected from the document — supply the year before confirming (it is never assumed)."
            )
        # Existing-version conflicts (read-only).
        existing_version_id = None
        existing_course_count = 0
        from app.models import CurriculumCourse as _CC
        from app.models import CurriculumVersion as _CV

        eff_year = int(year) if year else (cur.year_detected or cur.year_hint)
        if eff_year:
            vq = db.query(_CV).filter(_CV.year == eff_year)
            if programme_id:
                vq = vq.filter(_CV.programme_id == programme_id)
            vrow = vq.first()
            if vrow is not None:
                existing_version_id = vrow.id
                existing_course_count = (
                    db.query(_CC).filter_by(curriculum_version_id=vrow.id).count()
                )
        duplicate = (
            db.query(CurriculumSource).filter_by(sha256=digest).first() is not None
        )
        return {
            "supported": True,
            "detected": {
                "university_name": cur.university_name,
                "programme_title": cur.programme_title,
                "year_detected": cur.year_detected,
                "year_hint": cur.year_hint,
                "effective_year": eff_year,
                "format": cur.format,
                "marks_scheme": cur.marks_scheme,
                "sha256": digest,
                "file_name": display,
                "file_size": size,
                "page_count": cur.page_count,
                "department_original": cur.department_original,
                "declared_total_credits": cur.declared_total_credits,
                "declared_total_marks": cur.declared_total_marks,
            },
            "warnings": warnings,
            "conflicts": conflicts,
            "requires_conflict_resolution": bool(conflicts),
            "preview_binding": binding,
            "document_authority": metadata["authority_class"],
            "semesters": [
                {
                    "number": s.number,
                    "label": s.label,
                    "declared_total_credits": s.declared_total_credits,
                    "courses": [
                        {
                            "course_code": c.course_code,
                            "course_name": c.course_name,
                            "course_type": c.course_type,
                            "credits": c.credits,
                            "lecture_hours": c.lecture_hours,
                            "tutorial_hours": c.tutorial_hours,
                            "practical_hours": c.practical_hours,
                            "cia_marks": c.cia_marks,
                            "tee_marks": c.tee_marks,
                            "total_marks": c.total_marks,
                        }
                        for c in s.courses
                    ],
                }
                for s in cur.semesters
            ],
            "existing": {
                "curriculum_version_id": existing_version_id,
                "course_count": existing_course_count,
                "duplicate_document": duplicate,
            },
        }
    finally:
        try:
            final.unlink(missing_ok=True)
        except OSError:
            pass


@router.post("/upload")
async def upload_curriculum_pdf(
    file: UploadFile = File(...),
    institution_name: str | None = Form(default=None),
    programme_name: str | None = Form(default=None),
    programme_id: int | None = Form(default=None),
    year: int | None = Form(default=None),
    document_authority: str | None = Form(default=None),
    expected_sha256: str | None = Form(default=None),
    preview_binding: str | None = Form(default=None),
    resolve_conflicts: str | None = Form(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Upload one curriculum PDF, then import it (admin only).

    Optional administrator metadata (institution/programme/year/authority)
    overrides detection only after preview. When ``expected_sha256`` /
    ``preview_binding`` are supplied, the import is bound to the previewed
    document bytes AND reviewed metadata and rejected on mismatch.
    Detected-vs-supplied conflicts require ``resolve_conflicts=true``.
    Without any supplied metadata the legacy discovery import runs unchanged.
    """
    final, display, size = await _save_curriculum_upload(file)
    metadata = _import_metadata(institution_name, programme_name, programme_id, year, document_authority)
    supplied_fields = bool(
        institution_name or programme_name or programme_id or year or document_authority
    )

    def _abort(status: int, message: str):
        try:
            final.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(status, message)

    from app.services.curriculum_extraction import sha256_of

    digest = sha256_of(final)
    if expected_sha256 and digest != expected_sha256.strip().lower():
        _abort(409, "Uploaded file does not match the previewed document (sha256 mismatch)")
    if preview_binding and _preview_binding(digest, metadata) != preview_binding.strip().lower():
        _abort(
            409,
            "Confirmation does not match the previewed document/metadata "
            "(preview binding mismatch) — re-run the preview and review again",
        )
    if supplied_fields and (
        institution_name or year or programme_name or programme_id
    ):
        # Server-side conflict enforcement (never rely on the UI alone).
        from app.services.curriculum_extraction import extract_curriculum

        try:
            cur = extract_curriculum(final, year_hint=year)
        except Exception:  # noqa: BLE001 - import_one will surface the parse failure
            cur = None
        if cur is not None:
            conflicts = _metadata_conflicts(cur, metadata, db=db)
            acknowledged = (resolve_conflicts or "").strip().lower() in ("true", "1", "yes")
            if conflicts and not acknowledged:
                _abort(
                    409,
                    "Metadata conflicts require explicit resolution before "
                    "import: " + "; ".join(conflicts),
                )

    try:
        if supplied_fields or expected_sha256 or preview_binding:
            from app.services.curriculum_extraction import DiscoveredPdf
            from app.services.curriculum_import import import_one

            from app.services.curriculum_extraction import REPO_ROOT as _RR

            try:
                rel = final.resolve().relative_to(_RR.resolve()).as_posix()
            except ValueError:
                rel = final.resolve().as_posix()
            found = DiscoveredPdf(path=final, year=year, rel_path=rel)
            results = [
                import_one(found, triggered_by="api-upload", session=db, metadata=metadata or None)
            ]
        else:
            results = import_all(triggered_by="api-upload", session=db)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Import failed after upload: {exc}") from exc
    return {
        "saved_as": display,
        "size_bytes": size,
        "results": [
            {
                "source_path": r.source_path,
                "status": r.status,
                "message": r.message,
                "curriculum_version_id": r.curriculum_version_id,
                "courses_imported": r.courses_imported,
                "semesters_imported": r.semesters_imported,
                "options_imported": r.options_imported,
                "run_id": r.run_id,
                "validation": r.validation,
            }
            for r in results
        ],
    }


@router.get("/compare-years")
def compare_years(
    source: int,
    target: int,
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    """Persisted year-pair curriculum diff (structural + title-level only)."""
    from app.services.curriculum_year_compare import get_or_compute

    try:
        return get_or_compute(db, source, target, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(404 if "not found" in str(exc) else 400, str(exc))


def _pair(db: Session, source: int, target: int):
    s = db.get(CurriculumVersion, source)
    t = db.get(CurriculumVersion, target)
    if not s or not t:
        raise HTTPException(404, "Curriculum version not found")
    if s.id == t.id:
        raise HTTPException(400, "source and target must differ")
    return s, t


@router.post("/equivalence/build")
def build_equivalence(
    body: dict,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Build advisory equivalence mappings for a version pair (title-level)."""
    from app.services.curriculum_equivalence import build_mappings

    try:
        source_id = int(body["source_version_id"])
        target_id = int(body["target_version_id"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "source_version_id and target_version_id required")
    s, t = _pair(db, source_id, target_id)
    try:
        return build_mappings(db, s, t, refresh=bool(body.get("refresh")))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/equivalence")
def list_equivalence(source: int, target: int, db: Session = Depends(get_db)):
    from app.services.curriculum_equivalence import _rows_for

    s, t = _pair(db, source, target)
    rows = _rows_for(db, s, t)
    return {
        "source": {"id": s.id, "year": s.year},
        "target": {"id": t.id, "year": t.year},
        "count": len(rows),
        "all_require_faculty_review": all(r["requires_faculty_review"] for r in rows),
        "mappings": rows,
    }


@router.get("/transfer-gaps")
def transfer_gaps(source: int, target: int, db: Session = Depends(get_db)):
    """Source offerings with no plausible target equivalent (advisory gaps)."""
    from app.services.curriculum_equivalence import _offerings, _rows_for

    s, t = _pair(db, source, target)
    mappings = _rows_for(db, s, t)
    mapped = {m["source"]["id"] for m in mappings}
    gaps = [
        {
            "id": c.id,
            "course_code": c.course_code,
            "course_name": c.course_name,
            "credits": c.credits,
            "semester": c.semester.number if c.semester else None,
            "source_page": c.source_page,
            "reason": "no plausible title/code match in target curriculum",
        }
        for c in _offerings(s)
        if c.id not in mapped and c.credits > 0
    ]
    by_class: dict[str, int] = {}
    for m in mappings:
        by_class[m["classification"]] = by_class.get(m["classification"], 0) + 1
    src_credits = sum(c.credits for c in _offerings(s))
    gap_credits = sum(g["credits"] for g in gaps)
    return {
        "source": {"id": s.id, "year": s.year},
        "target": {"id": t.id, "year": t.year},
        "summary": {
            "source_offerings": len(_offerings(s)),
            "mapped": len(mappings),
            "gaps": len(gaps),
            "by_classification": by_class,
            "source_total_credits": round(src_credits, 3),
            "gap_credits": round(gap_credits, 3),
        },
        "gaps": gaps,
        "content_status": "pending_detailed_syllabus",
        "disclaimer": (
            "Advisory only. Gaps mean no title/code-level match was found; "
            "faculty review with detailed syllabus is required before any "
            "credit-transfer decision."
        ),
    }


@router.get("/student-gaps", response_model=StudentGapsOut)
def student_gaps(
    case_id: int,
    source: int,
    target: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Student-specific gap categories for one case (read-only, advisory).

    Uses only records linked to the selected case plus persisted grade-card
    evidence. Existing curriculum-level /transfer-gaps is unchanged.
    """
    from app.services.student_gap_service import compute_student_gaps

    auth_lib.ensure_case_access(db, user, case_id)
    _pair(db, source, target)  # 404 unknown versions, 400 identical pair
    try:
        return compute_student_gaps(db, case_id, source, target)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
