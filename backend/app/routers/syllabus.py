"""Read-only API for imported detailed syllabi (syllabus_* tables).

The detailed-syllabus content is isolated from analysis-facing models: this
router only ever *reads* SyllabusDocument / SyllabusCourse / SyllabusOutcome
/ SyllabusModule rows. It never writes to curriculum, course-version or
outcome-mapping tables, and never triggers analysis.
"""
from __future__ import annotations

from app import auth as auth_lib
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    AcademicRecord,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    Programme,
    Semester,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusModule,
    SyllabusOutcome,
    University,
    User,
)
from app.services.outcome_bridge_service import (
    build_bridge,
    build_semester_summary,
    simulate_decisions,
)
from app.services.outcome_pair_registry import PAIRS, get_pair

router = APIRouter(tags=["syllabus"], dependencies=[Depends(auth_lib.get_current_user)])


class SimulateBody(BaseModel):
    decisions: dict[str, str] = {}
    pair: str | None = None


def _doc_summary(doc: SyllabusDocument, db: Session) -> dict:
    count = (
        db.query(SyllabusCourse)
        .filter(SyllabusCourse.syllabus_document_id == doc.id)
        .count()
    )
    return {
        "id": doc.id,
        "file_name": doc.file_name,
        "file_path": doc.file_path,
        "sha256": doc.sha256,
        "file_size": doc.file_size,
        "page_count": doc.page_count,
        "year": doc.year,
        "authority_class": doc.authority_class,
        "status": doc.status,
        "curriculum_version_id": doc.curriculum_version_id,
        "notes": doc.notes,
        "course_count": count,
    }


def _syllabus_course(db: Session, year: int, code: str) -> SyllabusCourse:
    return (
        db.query(SyllabusCourse)
        .join(
            SyllabusDocument,
            SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
        )
        .filter(SyllabusDocument.year == year, SyllabusCourse.course_code == code)
        .one()
    )


def _course_summary(c: SyllabusCourse) -> dict:
    return {
        "id": c.id,
        "curriculum_version_id": c.curriculum_version_id,
        "curriculum_course_id": c.curriculum_course_id,
        "course_code": c.course_code,
        "course_name": c.course_name,
        "semester_number": c.semester_number,
        "credits": c.credits,
        "lecture_hours": c.lecture_hours,
        "tutorial_hours": c.tutorial_hours,
        "practical_hours": c.practical_hours,
        "course_type": c.course_type,
        "cia_marks": c.cia_marks,
        "tee_marks": c.tee_marks,
        "total_marks": c.total_marks,
        "authority_class": c.authority_class,
        "source_page": c.source_page,
        "structure_match_status": c.structure_match_status,
    }


@router.get("/documents")
def list_documents(db: Session = Depends(get_db)):
    docs = db.query(SyllabusDocument).order_by(SyllabusDocument.year).all()
    return [_doc_summary(d, db) for d in docs]


@router.get("/documents/{doc_id}")
def get_document(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(SyllabusDocument, doc_id)
    if doc is None:
        raise HTTPException(404, "Syllabus document not found")
    courses = (
        db.query(SyllabusCourse)
        .filter(SyllabusCourse.syllabus_document_id == doc.id)
        .order_by(SyllabusCourse.course_code)
        .all()
    )
    out = _doc_summary(doc, db)
    out["courses"] = [_course_summary(c) for c in courses]
    return out


@router.get("/courses")
def list_courses(
    year: Optional[int] = None,
    document_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    q = db.query(SyllabusCourse)
    if document_id is not None:
        q = q.filter(SyllabusCourse.syllabus_document_id == document_id)
    if year is not None:
        q = q.join(
            SyllabusDocument,
            SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
        ).filter(SyllabusDocument.year == year)
    rows = q.order_by(SyllabusCourse.syllabus_document_id, SyllabusCourse.course_code).all()
    return [_course_summary(c) for c in rows]


@router.get("/courses/{course_id}")
def get_course(course_id: int, db: Session = Depends(get_db)):
    c = db.get(SyllabusCourse, course_id)
    if c is None:
        raise HTTPException(404, "Syllabus course not found")
    outcomes = (
        db.query(SyllabusOutcome)
        .filter(SyllabusOutcome.syllabus_course_id == c.id)
        .order_by(SyllabusOutcome.outcome_code)
        .all()
    )
    modules = (
        db.query(SyllabusModule)
        .filter(SyllabusModule.syllabus_course_id == c.id)
        .order_by(SyllabusModule.module_index)
        .all()
    )
    out = _course_summary(c)
    out.update({
        "objectives_text": c.objectives_text,
        "prerequisites_text": c.prerequisites_text,
        "prerequisite_status": getattr(c, "prerequisite_status", "unknown") or "unknown",
        "textbooks_text": c.textbooks_text,
        "references_text": c.references_text,
        "header_json": c.header_json,
        "reconstruction_note": c.reconstruction_note,
        "structure_mismatch_json": c.structure_mismatch_json,
        "outcomes": [
            {
                "outcome_code": o.outcome_code,
                "description": o.description,
                "bloom_level": o.bloom_level,
                "bloom_inferred": o.bloom_inferred,
                "bloom_inference_method": o.bloom_inference_method,
                "source_page": o.source_page,
            }
            for o in outcomes
        ],
        "modules": [
            {
                "module_index": m.module_index,
                "module_type": m.module_type,
                "title": m.title,
                "hours": m.hours,
                "content": m.content,
                "source_page": m.source_page,
            }
            for m in modules
        ],
    })
    return out


class PrerequisiteUpdateIn(BaseModel):
    prerequisites_text: str | None = None
    prerequisite_status: str


@router.patch("/courses/{course_id}/prerequisites")
def update_course_prerequisites(
    course_id: int,
    body: PrerequisiteUpdateIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Governed prerequisite configuration for one syllabus course.

    Authorized staff (admin/faculty) only. The documented text and the
    explicit status are stored verbatim — *listed* requires text,
    *confirmed_none* requires empty text, *unknown* means not yet
    determined (never treated as "no prerequisites"). The update
    propagates to linked analysis-facing course versions and marks
    affected case analyses stale. This is the single write path out of
    this otherwise read-only router.
    """
    if user.role not in ("admin", "faculty"):
        raise HTTPException(403, "Only academic staff can configure prerequisites")
    status = (body.prerequisite_status or "").strip()
    if status not in ("listed", "confirmed_none", "unknown"):
        raise HTTPException(
            400, "prerequisite_status must be listed, confirmed_none, or unknown"
        )
    text = (body.prerequisites_text or "").strip() or None
    if status == "listed" and not text:
        raise HTTPException(400, "listed prerequisites require prerequisite text")
    if status == "confirmed_none" and text:
        raise HTTPException(
            400, "confirmed_none prerequisites must have empty prerequisite text"
        )
    if status == "unknown" and text:
        raise HTTPException(
            400,
            "unknown prerequisites must have empty text; use listed for "
            "documented prerequisite text",
        )
    course = db.get(SyllabusCourse, course_id)
    if course is None:
        raise HTTPException(404, "Syllabus course not found")
    course.prerequisites_text = text
    course.prerequisite_status = status

    linked_query = db.query(CourseVersion).filter(
        CourseVersion.syllabus_course_id == course.id
    )
    if course.curriculum_course_id:
        linked_query = linked_query.union(
            db.query(CourseVersion).filter(
                CourseVersion.curriculum_offering_id == course.curriculum_course_id
            )
        )
    linked_cvs = linked_query.all()
    for cv in linked_cvs:
        cv.prerequisites_text = text
        cv.prerequisite_status = status
    db.flush()

    affected_case_ids = sorted(
        {
            cid
            for (cid,) in db.query(AcademicRecord.case_id)
            .filter(AcademicRecord.course_version_id.in_([cv.id for cv in linked_cvs]))
            .distinct()
            .all()
        }
    ) if linked_cvs else []
    stale_marked = 0
    if affected_case_ids:
        from app.services.analysis_state import mark_analyses_stale

        for cid in affected_case_ids:
            stale_marked += mark_analyses_stale(
                db, cid, f"prerequisites updated for {course.course_code}"
            )
            auth_lib.record_event(
                db,
                cid,
                "prerequisites_updated",
                user,
                {
                    "syllabus_course_id": course.id,
                    "course_code": course.course_code,
                    "prerequisite_status": status,
                },
            )
    db.commit()
    return {
        "syllabus_course_id": course.id,
        "prerequisites_text": text,
        "prerequisite_status": status,
        "updated_course_versions": len(linked_cvs),
        "affected_cases": affected_case_ids,
        "analyses_marked_stale": stale_marked,
    }


@router.get("/experimental/compare")
def experimental_compare(db: Session = Depends(get_db)):
    """EXPERIMENTAL: side-by-side 2023 (official) vs 2026 (provisional).

    Never mixes authority classes: every row keeps its source authority and
    provisional rows are explicitly flagged. Advisory only.
    """
    docs = {d.year: d for d in db.query(SyllabusDocument).all()}
    result = {"experimental": True, "disclaimer": (
        "Comparison only. 2026 content is an AI-reconstructed provisional "
        "draft, NOT university-issued, and must not be treated as authority."
    ), "years": {}}
    for year, doc in docs.items():
        rows = (
            db.query(SyllabusCourse)
            .filter(SyllabusCourse.syllabus_document_id == doc.id)
            .order_by(SyllabusCourse.course_code)
            .all()
        )
        result["years"][year] = {
            "authority_class": doc.authority_class,
            "course_count": len(rows),
            "courses": [
                {
                    "course_code": c.course_code,
                    "course_name": c.course_name,
                    "credits": c.credits,
                    "course_type": c.course_type,
                    "authority_class": c.authority_class,
                }
                for c in rows
            ],
        }
    return result


@router.get("/outcome-demo/pairs")
def outcome_bridge_demo_pairs(db: Session = Depends(get_db)):
    """EXPERIMENTAL: the audited 2023 -> 2026 course-pair inventory.

    Every pair comes from the previously audited course mapping. The zero-credit
    audit pair is listed separately from the credit-bearing pairs.
    """
    rows = []
    for pair in PAIRS:
        row = pair.as_dict()
        src = _syllabus_course(db, pair.source_year, pair.source_code)
        tgt = _syllabus_course(db, pair.target_year, pair.target_code)
        row.update({
            "source_course_name": src.course_name,
            "target_course_name": tgt.course_name,
            "source_credits": src.credits,
            "target_credits": tgt.credits,
            "source_outcome_count": len(src.outcomes),
            "target_outcome_count": len(tgt.outcomes),
            "source_weekly_ltp": {
                "lecture_hours": src.lecture_hours,
                "tutorial_hours": src.tutorial_hours,
                "practical_hours": src.practical_hours,
            },
            "target_weekly_ltp": {
                "lecture_hours": tgt.lecture_hours,
                "tutorial_hours": tgt.tutorial_hours,
                "practical_hours": tgt.practical_hours,
            },
        })
        rows.append(row)
    return {
        "experimental": True,
        "provisional_label": "PROVISIONAL / NOT UNIVERSITY VERIFIED",
        "semester": "III",
        "pairs": rows,
        "pair_count": len(rows),
        "credit_bearing_pair_count": sum(1 for p in PAIRS if p.credit_bearing),
        "audit_pair_count": sum(1 for p in PAIRS if not p.credit_bearing),
        "note": (
            "Pairs are taken from the audited 2023->2026 course mapping. The "
            "withdrawn COA-lab-absorption hypothesis is excluded, and no "
            "cross-type equivalence is created."
        ),
    }


@router.get("/outcome-demo/semester-summary")
def outcome_bridge_semester_summary(db: Session = Depends(get_db)):
    """EXPERIMENTAL: semester-level evidence summary across all audited pairs.

    READ-ONLY evidence report. It does NOT determine official Semester 4
    eligibility and awards no credit.
    """
    return build_semester_summary(db)


@router.get("/outcome-demo")
def outcome_bridge_demo(
    pair: str | None = None, db: Session = Depends(get_db)
):
    """EXPERIMENTAL provisional research demonstration.

    Links imported detailed-syllabus COs to the existing semantic/coverage/
    equation engines for the selected audited course pair (default: the DSA
    theory pair). Suggestions only: no outcome is marked covered, no CASE-001
    or analysis-facing data is touched.
    """
    try:
        selected = get_pair(pair)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return build_bridge(db, selected)


@router.post("/outcome-demo/rebuild")
def outcome_bridge_demo_rebuild(
    pair: str | None = None, db: Session = Depends(get_db)
):
    """EXPERIMENTAL: recompute the bridge from the current imported PDFs.

    Upserts on stable keys, so re-running never duplicates rows.
    """
    try:
        selected = get_pair(pair)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return build_bridge(db, selected)


@router.post("/outcome-demo/rebuild-all")
def outcome_bridge_demo_rebuild_all(db: Session = Depends(get_db)):
    """EXPERIMENTAL: rebuild every audited course pair.

    Each pair owns its own scenario; upserts on stable keys, so re-running
    never duplicates rows and no pair overwrites another.
    """
    results = []
    for pair in PAIRS:
        payload = build_bridge(db, pair)
        results.append({
            "pair_id": pair.pair_id,
            "scenario_id": payload["scenario"]["id"],
            "target_outcome_count": len(payload["ai_recommendations"]),
            "recommendation_counts": payload["ai_recommendation_summary"],
        })
    return {
        "experimental": True,
        "rebuilt": results,
        "pair_count": len(results),
    }


# ----- Phase 6: browser-based detailed syllabus import (admin only) -------


def _normalize_authority(raw: Optional[str], year: int) -> str:
    value = (raw or "").strip()
    if not value or value == "ai_reconstructed_provisional":
        return f"ai_reconstructed_provisional_{year}"
    if value == "university_provided":
        return value
    import re as _re

    if not _re.fullmatch(r"[a-z0-9_]{3,64}", value):
        raise HTTPException(400, "Invalid authority_class")
    return value


async def _save_syllabus_upload(file: UploadFile) -> tuple[Any, str, int]:
    """Validate + store an uploaded syllabus PDF (server-generated name).

    Mirrors the curriculum upload hardening: extension + content-type +
    magic bytes, 20 MB cap, page-count bound, traversal-safe storage.
    Returns (path, display_name, size). Caller owns cleanup on failure.
    """
    import re as _re
    import uuid as _uuid
    from pathlib import Path as _Path

    import pymupdf

    from app.services.curriculum_extraction import DEFAULT_CURRICULUM_ROOT as _CURR_ROOT

    name = _Path(file.filename or "").name
    if not name.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF syllabus files are accepted")
    if (file.content_type or "").split(";")[0].strip().lower() not in (
        "application/pdf",
        "application/x-pdf",
        "",
    ):
        raise HTTPException(400, "Uploaded file is not a PDF")
    # Outside the curriculum discovery tree (data/curriculum/**) so the
    # structure importer never mistakes syllabus PDFs for curricula.
    upload_dir = _CURR_ROOT.parent / "uploads" / "syllabus"
    upload_dir.mkdir(parents=True, exist_ok=True)
    display = _re.sub(r"[^A-Za-z0-9._\- ]+", "_", name)[:255] or "syllabus.pdf"
    final = upload_dir / f"syllabus_{_uuid.uuid4().hex}.pdf"

    def _drop() -> None:
        try:
            final.unlink(missing_ok=True)
        except OSError:
            pass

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


def _storage_rel_path(final) -> str:
    """Repo-relative path of a stored upload, so the persisted file_path
    resolves to the actual storage location (data/uploads/syllabus/...)."""
    from pathlib import Path as _P

    repo_root = _P(__file__).resolve().parents[3]
    try:
        return _P(final).resolve().relative_to(repo_root).as_posix()
    except ValueError:
        return _P(final).as_posix()


def _resolve_programme(db, programme_id, programme_name, university_name):
    """Find (never create here) the programme for preview targeting."""
    if programme_id:
        prog = db.get(Programme, programme_id)
        if prog is None:
            raise HTTPException(400, "Unknown programme_id")
        return prog
    if programme_name:
        q = db.query(Programme).filter(Programme.name == programme_name.strip())
        if university_name:
            q = q.join(University, University.id == Programme.university_id).filter(
                University.name == university_name.strip()
            )
        rows = q.all()
        if len(rows) == 1:
            return rows[0]
        if len(rows) > 1:
            raise HTTPException(400, "Programme name is ambiguous — select programme_id")
    return None


def _ensure_programme_and_version(db, programme_id, programme_name, university_name, year):
    """Find-or-create programme + curriculum version (import transaction)."""
    import re as _re
    import uuid as _uuid

    prog = _resolve_programme(db, programme_id, programme_name, university_name)
    if prog is None:
        if not (programme_name or "").strip():
            raise HTTPException(400, "Select a programme or provide a new programme name")
        uni_name = (university_name or "").strip() or "Imported institution"
        uni = db.query(University).filter(University.name == uni_name).first()
        if uni is None:
            uni = University(name=uni_name)
            db.add(uni)
            db.flush()
        slug = _re.sub(r"[^a-z0-9]+", "-", programme_name.strip().lower()).strip("-")[:40] or "programme"
        prog = Programme(
            university_id=uni.id,
            track_code=f"{slug}-{_uuid.uuid4().hex[:6]}",
            name=programme_name.strip(),
        )
        db.add(prog)
        db.flush()
    version = (
        db.query(CurriculumVersion)
        .filter(CurriculumVersion.programme_id == prog.id, CurriculumVersion.year == year)
        .first()
    )
    created_version = False
    if version is None:
        version = CurriculumVersion(
            programme_id=prog.id,
            year=year,
            title_original=f"{prog.name} ({year})",
        )
        db.add(version)
        db.flush()
        created_version = True
    return prog, version, created_version


def _ensure_structure_courses(db, version, extracted, semester_number, display_name=None):
    """Create missing CurriculumCourse rows from the PDF structure table.

    Existing official rows are never overwritten; conflicts are reported by
    validate_extracted, not silently merged. Returns (created, semester_id).
    """
    sem = (
        db.query(Semester)
        .filter(Semester.curriculum_version_id == version.id, Semester.number == semester_number)
        .first()
    )
    if sem is None:
        sem = Semester(
            curriculum_version_id=version.id,
            number=semester_number,
            label=f"SEMESTER-{semester_number}",
        )
        db.add(sem)
        db.flush()
    created = 0
    for row in extracted.get("structure_rows") or []:
        code = (row.get("course_code") or "").strip()
        if not code:
            continue
        exists = (
            db.query(CurriculumCourse)
            .filter(
                CurriculumCourse.curriculum_version_id == version.id,
                CurriculumCourse.course_code == code,
            )
            .first()
        )
        if exists is not None:
            continue
        db.add(CurriculumCourse(
            curriculum_version_id=version.id,
            semester_id=sem.id,
            course_code=code,
            course_name=row.get("course_name") or code,
            lecture_hours=row.get("lecture_hours"),
            tutorial_hours=row.get("tutorial_hours"),
            practical_hours=row.get("practical_hours"),
            # None (missing in source) stays None — never conflated with a
            # genuine zero-credit course.
            credits=row.get("credits"),
            cia_marks=row.get("cia_marks"),
            tee_marks=row.get("tee_marks"),
            total_marks=row.get("total_marks"),
            course_type=row.get("course_type"),
            source_page=row.get("source_page"),
            source_document=display_name,
        ))
        created += 1
    if created:
        db.flush()
    return created, sem.id


def _build_preview(db, extracted, *, version, programme):
    from app.services.detailed_syllabus import validate_extracted

    warnings: list[str] = []
    validation = []
    if version is not None:
        try:
            validation = validate_extracted(
                extracted, db, curriculum_version_id=version.id
            )
        except Exception as exc:  # noqa: BLE001 - surfaced in preview
            warnings.append(f"Structure validation unavailable: {exc}")
    val_by_code = {v["course_code"]: v for v in validation}
    struct_by_code = {
        (r.get("course_code") or "").strip(): r
        for r in extracted.get("structure_rows") or []
    }
    courses = []
    for sec in extracted.get("sections") or []:
        code = (sec.get("course_code") or "").strip()
        if not code:
            warnings.append("A parsed section is missing its course code and will be skipped.")
            continue
        struct = struct_by_code.get(code, {})
        val = val_by_code.get(code, {})
        status = val.get("status") or ("new" if version is None else "unmatched")
        courses.append({
            "course_code": code,
            "course_name": sec.get("course_name") or struct.get("course_name") or code,
            "course_type": struct.get("course_type"),
            "credits": struct.get("credits"),
            "lecture_hours": struct.get("lecture_hours"),
            "tutorial_hours": struct.get("tutorial_hours"),
            "practical_hours": struct.get("practical_hours"),
            "cia_marks": struct.get("cia_marks"),
            "tee_marks": struct.get("tee_marks"),
            "total_marks": struct.get("total_marks"),
            "objectives_text": sec.get("objectives_text"),
            "prerequisites_text": sec.get("prerequisites_text"),
            "header": sec.get("header") or {},
            "reconstruction_note": sec.get("reconstruction_note"),
            "modules": [
                {
                    "module_type": m.get("module_type"),
                    "title": m.get("title"),
                    "hours": m.get("hours"),
                    "content_preview": (m.get("content") or "")[:500],
                }
                for m in sec.get("modules") or []
            ],
            "outcomes": [
                {"outcome_code": o.get("outcome_code"), "description": o.get("description")}
                for o in sec.get("outcomes") or []
            ],
            "status": status,
            "mismatches": val.get("mismatches") or [],
            "curriculum_course_id": val.get("curriculum_course_id"),
        })
        if not (sec.get("outcomes") or []):
            warnings.append(f"{code}: no learning outcomes parsed (coverage will stay insufficient).")
        if not (sec.get("modules") or []):
            warnings.append(f"{code}: no modules parsed.")
    section_codes = {c["course_code"] for c in courses}
    for code in struct_by_code:
        if code not in section_codes:
            warnings.append(f"{code}: in structure table but no syllabus section parsed.")
    if not extracted.get("structure_rows"):
        warnings.append("No curriculum structure table parsed from this PDF (combined structure+syllabus import needs it to create missing courses).")
    # Filename-vs-selection cross-checks (clear warnings, never silent).
    import re as _re

    _fname = extracted.get("file_name") or ""
    _ym = _re.search(r"(20\d{2})", _fname)
    if _ym and int(_ym.group(1)) != extracted["year"]:
        warnings.append(
            f"Filename suggests curriculum year {_ym.group(1)} but the selected year is "
            f"{extracted['year']} — verify the year selection before confirming."
        )
    _sm = _re.search(r"sem(?:ester)?[_\s-]*(\d)", _fname, _re.I)
    if _sm and int(_sm.group(1)) != extracted["semester_number"]:
        warnings.append(
            f"Filename suggests semester {_sm.group(1)} but the selected semester is "
            f"{extracted['semester_number']} — verify the semester selection before confirming."
        )
    if str(extracted.get("authority_class") or "").startswith("ai_reconstructed"):
        warnings.append(
            "This document is classified reconstructed/provisional — importing it never "
            "grants it official institutional authority."
        )
        _will_create = sum(1 for c in courses if c["curriculum_course_id"] is None)
        if _will_create:
            warnings.append(
                f"Reconstructed document: {_will_create} curriculum course(s) will be created "
                "from its structure table — provisional structure only, to be confirmed or "
                "replaced by an official curriculum import."
            )
    existing_doc = (
        db.query(SyllabusDocument)
        .filter(SyllabusDocument.sha256 == extracted["sha256"])
        .first()
    )
    return {
        "supported": len(courses) > 0,
        "detected": {
            "programme_name": programme.name if programme else None,
            "curriculum_version_id": version.id if version else None,
            "year": extracted["year"],
            "semester_number": extracted["semester_number"],
            "authority_class": extracted["authority_class"],
            "format": extracted["format"],
            "page_count": extracted["page_count"],
            "file_name": extracted["file_name"],
            "sha256": extracted["sha256"],
            "file_size": extracted["file_size"],
        },
        "courses": courses,
        "warnings": warnings,
        "summary": {
            "sections": len(courses),
            "structure_rows": len(extracted.get("structure_rows") or []),
            "total_modules": sum(len(c["modules"]) for c in courses),
            "total_outcomes": sum(len(c["outcomes"]) for c in courses),
            "matched": sum(1 for c in courses if c["status"] == "matched"),
            "mismatched": sum(1 for c in courses if c["status"] == "mismatch"),
            "unmatched": sum(1 for c in courses if c["status"] in ("unmatched", "new")),
            "duplicate_document": existing_doc is not None,
            "existing_document_id": existing_doc.id if existing_doc else None,
            "will_create_version": version is None,
            "will_create_courses": sum(
                1 for c in courses if c["curriculum_course_id"] is None
            ),
        },
    }


@router.post("/import-preview")
async def syllabus_import_preview(
    file: UploadFile = File(...),
    programme_id: Optional[int] = Form(default=None),
    programme_name: Optional[str] = Form(default=None),
    university_name: Optional[str] = Form(default=None),
    year: int = Form(...),
    semester: int = Form(...),
    authority_class: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Parse-only preview of a detailed syllabus PDF (writes nothing)."""
    if not (2000 <= year <= 2100):
        raise HTTPException(400, "year must be between 2000 and 2100")
    if not (1 <= semester <= 8):
        raise HTTPException(400, "semester must be between 1 and 8")
    from app.services.detailed_syllabus import extract_uploaded

    path, display, _size = await _save_syllabus_upload(file)
    try:
        authority = _normalize_authority(authority_class, year)
        extracted = extract_uploaded(
            path,
            display_path=_storage_rel_path(path),
            year=year,
            authority_class=authority,
            semester_number=semester,
        )
        # Original filename is preserved for provenance/warnings even
        # though the persisted file_path is the resolvable storage path.
        extracted["file_name"] = display
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    programme = _resolve_programme(db, programme_id, programme_name, university_name)
    version = None
    if programme is not None:
        version = (
            db.query(CurriculumVersion)
            .filter(
                CurriculumVersion.programme_id == programme.id,
                CurriculumVersion.year == year,
            )
            .first()
        )
    return _build_preview(db, extracted, version=version, programme=programme)


@router.post("/import")
async def syllabus_import(
    file: UploadFile = File(...),
    programme_id: Optional[int] = Form(default=None),
    programme_name: Optional[str] = Form(default=None),
    university_name: Optional[str] = Form(default=None),
    year: int = Form(...),
    semester: int = Form(...),
    authority_class: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    actor: User = Depends(auth_lib.require_admin),
):
    """Import a detailed syllabus PDF transactionally (admin only).

    Creates the target curriculum version/semester/courses from the embedded
    structure table only where missing (official rows are never overwritten;
    conflicts are reported), then runs the existing idempotent
    detailed-syllabus import. Any failure rolls the whole import back.
    Affected analyses are marked stale; published decisions are untouched.
    """
    if not (2000 <= year <= 2100):
        raise HTTPException(400, "year must be between 2000 and 2100")
    if not (1 <= semester <= 8):
        raise HTTPException(400, "semester must be between 1 and 8")
    from app.services.analysis_state import mark_analyses_stale
    from app.services.detailed_syllabus import (
        extract_uploaded,
        import_document,
        validate_extracted,
    )
    from app.models import AcademicRecord, CourseVersion

    path, display, _size = await _save_syllabus_upload(file)
    try:
        authority = _normalize_authority(authority_class, year)
        extracted = extract_uploaded(
            path,
            display_path=_storage_rel_path(path),
            year=year,
            authority_class=authority,
            semester_number=semester,
        )
        extracted["file_name"] = display
        programme, version, created_version = _ensure_programme_and_version(
            db, programme_id, programme_name, university_name, year
        )
        created_courses, _sem_id = _ensure_structure_courses(
            db, version, extracted, semester, display_name=extracted.get("file_name")
        )
        validation = validate_extracted(
            extracted, db, curriculum_version_id=version.id
        )
        stats = import_document(
            db, extracted, validation, apply=True,
            curriculum_version_id=version.id,
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 - roll back everything, report cleanly
        db.rollback()
        raise HTTPException(400, f"Import failed and was rolled back: {exc}") from exc

    # Audit note + stale invalidation for analyses over this version.
    doc = (
        db.query(SyllabusDocument)
        .filter(SyllabusDocument.sha256 == extracted["sha256"])
        .first()
    )
    if doc is not None:
        doc.notes = ((doc.notes or "") + f" Imported via browser by {actor.username}.").strip()
    offering_ids = [
        o.id
        for o in db.query(CurriculumCourse)
        .filter(CurriculumCourse.curriculum_version_id == version.id)
        .all()
    ]
    stale_marked = 0
    if offering_ids:
        cv_ids = [
            r[0]
            for r in db.query(CourseVersion.id)
            .filter(CourseVersion.curriculum_offering_id.in_(offering_ids))
            .all()
        ]
        case_ids = {
            r[0]
            for r in db.query(AcademicRecord.case_id)
            .filter(AcademicRecord.course_version_id.in_(cv_ids))
            .all()
        } if cv_ids else set()
        for cid in case_ids:
            stale_marked += mark_analyses_stale(
                db, cid, "detailed syllabus imported for curriculum version"
            )
    db.commit()
    return {
        "document_id": doc.id if doc else None,
        "curriculum_version_id": version.id,
        "programme_name": programme.name,
        "created_version": created_version,
        "created_courses": created_courses,
        "analyses_marked_stale": stale_marked,
        **stats,
    }


@router.post("/outcome-demo/simulate")
def outcome_bridge_simulate(body: SimulateBody, db: Session = Depends(get_db)):
    """EXPERIMENTAL: compute simulated Eq.3/Eq.4 from research-simulation
    decision states (covered / not_covered / unresolved per target outcome).

    READ-ONLY — writes nothing, grants no academic credit. Eq.3/Eq.4 are
    returned only when every target outcome is explicitly resolved; partial
    resolution stays insufficient_evidence (unresolved is never counted as
    not covered).
    """
    try:
        selected = get_pair(body.pair)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        return simulate_decisions(db, body.decisions, selected)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
