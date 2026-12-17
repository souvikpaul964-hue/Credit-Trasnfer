"""Persist extracted curricula into the DB and bridge them into analysis.

Guardrails (non-negotiable):
- Source PDFs are read-only; this module never writes inside the source tree
  (the JSON snapshot goes to data/curriculum/extracted/, alongside sources).
- Idempotency by sha256: an already-imported file is skipped
  (status=skipped_duplicate) unless force=True, which replaces that
  version's semester/offerings rows in place.
- Nothing fabricated: syllabus / objectives / outcomes / prerequisites stay
  NULL (the PDFs contain none) and prerequisite_status stays "unknown".
- Bridge rows (courses/course_versions) carry the version-specific title,
  source filename and page; course identity across years stays
  (curriculum_version_id, course_code) because codes change meaning
  (e.g. BTD50115 = Professional Ethics 2024 vs Blockchain 2025).
- total_workload_hours on bridge rows = the declared weekly L+T+P contact
  hours — the only workload figure the PDFs state. No week multiplier is
  invented.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    Course,
    CourseVersion,
    CurriculumCourse,
    CurriculumImportRun,
    CurriculumSource,
    CurriculumVersion,
    ElectiveGroup,
    ElectiveOption,
    Programme,
    Semester,
    University,
)
from app.services.curriculum_extraction import (
    DEFAULT_CURRICULUM_ROOT,
    DiscoveredPdf,
    ExtractedCurriculum,
    discover_pdfs,
    extract_curriculum,
    sha256_of,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
# Snapshots live beside the active curriculum root (runtime data/curriculum
# normally; the isolated fixture tree under tests) — never in runtime data
# during test runs.
SNAPSHOT_DIR = DEFAULT_CURRICULUM_ROOT / "extracted"

# Unified-track resolution is entirely configuration-driven
# (`unified_tracks` setting, administrator-supplied) with a dynamic
# per-title slug fallback — see _resolve_programme. No institution- or
# programme-specific track constants live in production code.


def _slugify(text: str) -> str:
    import re as _re

    slug = _re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:48] or "programme"


def _resolve_university(db, cur, metadata: Optional[dict]):
    """Institution for an import.

    An explicitly selected existing programme is the administrator-confirmed
    identity, so its institution wins (the document/selected institution may
    still differ — that difference is surfaced as a preview conflict that
    must be resolved explicitly, never silently merged).
    """
    meta = metadata or {}
    programme_id = meta.get("programme_id")
    if programme_id:
        programme = db.get(Programme, int(programme_id))
        if programme is not None and programme.university is not None:
            return programme.university
    name = (meta.get("institution_name") or "").strip() or cur.university_name
    if not name:
        raise RuntimeError(
            "University could not be detected from the document and none was "
            "supplied — supply institution_name in the upload form (never guessed)."
        )
    university = db.query(University).filter_by(name=name).first()
    if university is None:
        lowered = name.lower()
        university = (
            db.query(University)
            .filter(University.name.ilike(f"%{lowered}%"))
            .first()
        )
    if university is None:
        university = University(name=name, address_text=cur.university_address)
        db.add(university)
        db.flush()
    elif cur.university_address and not university.address_text:
        university.address_text = cur.university_address
    return university


def _resolve_programme(db, university, cur, metadata: Optional[dict]):
    """Canonical programme for an import: explicit id > configured unified
    track > dynamic slug programme. Different names never merge silently."""
    meta = metadata or {}
    if meta.get("programme_id"):
        programme = db.get(Programme, meta["programme_id"])
        if programme is None:
            raise RuntimeError(f"programme_id {meta['programme_id']} not found")
        if programme.university_id != university.id:
            raise RuntimeError("Selected programme belongs to a different institution")
        return programme
    title = (meta.get("programme_name") or "").strip() or cur.programme_title
    from app.services.analysis_state import load_settings

    for track in load_settings(db).get("unified_tracks") or []:
        uni_contains = str(track.get("university_contains") or "").lower()
        needles = [str(s).lower() for s in track.get("title_contains_any") or []]
        if uni_contains and uni_contains in university.name.lower() and any(
            n in title.lower() for n in needles
        ):
            programme = (
                db.query(Programme)
                .filter_by(university_id=university.id, track_code=track["track_code"])
                .first()
            )
            if programme is None:
                programme = Programme(
                    university_id=university.id,
                    track_code=track["track_code"],
                    name=track.get("name") or title,
                    notes=str(track.get("notes") or ""),
                )
                db.add(programme)
                db.flush()
            return programme
    slug = _slugify(title)
    programme = (
        db.query(Programme)
        .filter_by(university_id=university.id, track_code=slug)
        .first()
    )
    if programme is None:
        programme = Programme(university_id=university.id, track_code=slug, name=title)
        db.add(programme)
        db.flush()
    return programme


@dataclass
class ImportResult:
    source_path: str
    status: str  # imported | skipped_duplicate | failed
    message: str = ""
    curriculum_version_id: Optional[int] = None
    courses_imported: int = 0
    semesters_imported: int = 0
    options_imported: int = 0
    run_id: Optional[int] = None
    validation: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Validation summary (stored on version + run; discrepancies reported, never
# "fixed")
# ---------------------------------------------------------------------------


def build_validation(cur: ExtractedCurriculum) -> dict[str, Any]:
    sem_rows = []
    for sem in cur.semesters:
        sem_rows.append(
            {
                "number": sem.number,
                "declared_credits": sem.declared_total_credits,
                "computed_credits": sem.computed_total_credits,
                "declared_marks": sem.declared_total_marks,
                "computed_marks": sem.computed_total_marks,
                "match": (
                    sem.declared_total_credits == sem.computed_total_credits
                    and sem.declared_total_marks == sem.computed_total_marks
                ),
            }
        )
    sum_credits = round(
        sum(s.declared_total_credits or 0.0 for s in cur.semesters), 3
    )
    sum_marks = sum(s.declared_total_marks or 0.0 for s in cur.semesters)
    return {
        "footer_declared_credits": cur.declared_total_credits,
        "footer_declared_marks": cur.declared_total_marks,
        "semester_sum_credits": sum_credits,
        "semester_sum_marks": sum_marks,
        "footer_matches_semester_credits": (
            cur.declared_total_credits is not None
            and abs(cur.declared_total_credits - sum_credits) < 1e-9
        ),
        # e.g. 2023: semesters sum 6100 vs footer 6200 — source discrepancy
        # reported as-is.
        "footer_matches_semester_marks": (
            cur.declared_total_marks is not None
            and abs(cur.declared_total_marks - sum_marks) < 1e-9
        ),
        "per_semester": sem_rows,
        "warnings": list(cur.warnings),
    }


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


def write_snapshot(cur: ExtractedCurriculum) -> Path:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    year = cur.year_detected or cur.year_hint
    stem = Path(cur.source_filename).stem
    name = f"{year}_{stem}.json" if year else f"{stem}.json"
    path = SNAPSHOT_DIR / name
    path.write_text(
        json.dumps(cur.to_dict(), indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def import_all(
    *,
    triggered_by: str = "cli",
    force: bool = False,
    only_year: Optional[int] = None,
    session: Optional[Session] = None,
    metadata: Optional[dict] = None,
) -> list[ImportResult]:
    """Discover PDFs under the curriculum root and import each one."""
    # Imported lazily so callers always get the current app.database module
    # (pytest swaps ACADEMIC_DB_PATH by re-importing it between sessions).
    from app.database import SessionLocal

    db = session or SessionLocal()
    own = session is None
    results: list[ImportResult] = []
    try:
        for found in discover_pdfs():
            if only_year is not None and found.year != only_year:
                continue
            results.append(import_one(found, triggered_by=triggered_by, force=force, session=db, metadata=metadata))
        if own:
            db.commit()
    finally:
        if own:
            db.close()
    return results


def import_one(
    found: DiscoveredPdf,
    *,
    triggered_by: str = "cli",
    force: bool = False,
    session: Session,
    metadata: Optional[dict] = None,
) -> ImportResult:
    db = session
    digest = sha256_of(found.path)
    # Explicit document authority (administrator-asserted in the browser
    # form). Absence stays "unknown" — a structure document is never
    # silently treated as officially provided.
    supplied_authority = ((metadata or {}).get("authority_class") or "").strip() or None
    source = db.query(CurriculumSource).filter_by(sha256=digest).first()
    if source is None:
        source = CurriculumSource(
            file_path=found.rel_path,
            file_name=found.path.name,
            sha256=digest,
            file_size=found.path.stat().st_size,
            curriculum_year=found.year,
            authority_class=supplied_authority or "unknown",
            status="discovered",
        )
        db.add(source)
        db.flush()
    elif supplied_authority and supplied_authority != source.authority_class:
        source.authority_class = supplied_authority
        db.flush()
    # Provenance defaults: a missing authority stays explicitly "unknown"
    # (never upgraded), and the stored path follows the file actually
    # present for this hash so it remains resolvable.
    if not source.authority_class:
        source.authority_class = "unknown"
    if found.path.exists() and source.file_path != found.rel_path:
        source.file_path = found.rel_path
        db.flush()

    already_imported = (
        source.status == "imported" and source.curriculum_version_id is not None
    )
    if already_imported and not force:
        run = CurriculumImportRun(
            source_id=source.id,
            status="skipped_duplicate",
            triggered_by=triggered_by,
            message="sha256 already imported; use force to re-import",
        )
        db.add(run)
        db.flush()
        db.commit()
        return ImportResult(
            source_path=found.rel_path,
            status="skipped_duplicate",
            message=run.message or "",
            curriculum_version_id=source.curriculum_version_id,
            run_id=run.id,
        )

    try:
        cur = extract_curriculum(found.path, year_hint=found.year)
        override_year = (metadata or {}).get("year")
        year = override_year or cur.year_detected or cur.year_hint
        if override_year and cur.year_detected and int(override_year) != cur.year_detected:
            cur.warnings.append(
                f"administrator-supplied year {override_year} overrides detected title year "
                f"{cur.year_detected} for this import"
            )
        if year is None:
            raise RuntimeError(
                "no curriculum year detectable (title/folder) and none supplied; "
                "cannot key version — supply the year in the upload form"
            )
        result = _persist(
            cur,
            year=int(year),
            source=source,
            force=force,
            triggered_by=triggered_by,
            session=db,
            metadata=metadata,
        )
        result.status = "imported"
        db.commit()
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop others
        db.rollback()
        result = ImportResult(
            source_path=found.rel_path, status="failed", message=str(exc)
        )
        # Re-attach/create records for the failure (rollback discarded them).
        source = db.query(CurriculumSource).filter_by(sha256=digest).first()
        if source is None:
            source = CurriculumSource(
                file_path=found.rel_path,
                file_name=found.path.name,
                sha256=digest,
                file_size=found.path.stat().st_size,
                curriculum_year=found.year,
                authority_class=supplied_authority or "unknown",
                status="failed",
            )
            db.add(source)
            db.flush()
        elif supplied_authority:
            source.authority_class = supplied_authority
        if not source.authority_class:
            source.authority_class = "unknown"
        source.status = "failed"
        source.last_error = str(exc)
        run = CurriculumImportRun(
            source_id=source.id,
            status="failed",
            triggered_by=triggered_by,
            error=str(exc),
        )
        db.add(run)
        db.flush()
        result.run_id = run.id
        db.commit()
    return result


def _persist(
    cur: ExtractedCurriculum,
    *,
    year: int,
    source: CurriculumSource,
    force: bool,
    triggered_by: str,
    session: Session,
    metadata: Optional[dict] = None,
) -> ImportResult:
    db = session

    university = _resolve_university(db, cur, metadata)
    programme = _resolve_programme(db, university, cur, metadata)

    version = (
        db.query(CurriculumVersion)
        .filter_by(programme_id=programme.id, year=year)
        .first()
    )
    if version is not None and force:
        _wipe_version(db, version)
    if version is None:
        version = CurriculumVersion(programme_id=programme.id, year=year)
        db.add(version)

    validation = build_validation(cur)
    version.title_original = cur.programme_title
    version.format = cur.format
    version.marks_scheme = cur.marks_scheme
    version.declared_total_credits = cur.declared_total_credits
    version.declared_total_marks = cur.declared_total_marks
    version.computed_total_credits = validation["semester_sum_credits"]
    version.computed_total_marks = validation["semester_sum_marks"]
    version.validation_json = json.dumps(validation, ensure_ascii=False)
    version.department_original = cur.department_original
    version.components_json = json.dumps(cur.components, ensure_ascii=False)
    db.flush()

    semesters_imported = 0
    courses_imported = 0
    options_imported = 0

    offerings_by_code: dict[str, CurriculumCourse] = {}
    for sem in cur.semesters:
        row = Semester(
            curriculum_version_id=version.id,
            number=sem.number,
            label=sem.label,
            declared_total_credits=sem.declared_total_credits,
            declared_total_marks=sem.declared_total_marks,
            computed_total_credits=sem.computed_total_credits,
            computed_total_marks=sem.computed_total_marks,
            declared_cia_total=sem.declared_cia_total,
            declared_tee_total=sem.declared_tee_total,
            declared_l_hours_raw=sem.declared_l_hours_raw,
            declared_t_hours_raw=sem.declared_t_hours_raw,
            declared_p_hours_raw=sem.declared_p_hours_raw,
            total_hours_raw=sem.total_hours_raw,
            source_page=sem.source_page,
        )
        db.add(row)
        db.flush()
        semesters_imported += 1
        for course in sem.courses:
            offering = CurriculumCourse(
                curriculum_version_id=version.id,
                semester_id=row.id,
                course_code=course.course_code,
                course_name=course.course_name,
                lecture_hours=course.lecture_hours,
                tutorial_hours=course.tutorial_hours,
                practical_hours=course.practical_hours,
                credits=course.credits,
                cia_marks=course.cia_marks,
                tee_marks=course.tee_marks,
                total_marks=course.total_marks,
                marks_scheme=course.marks_scheme,
                course_type=course.course_type,
                course_type_source=course.course_type_source,
                component_kind=course.component_kind,
                is_elective_group=course.is_elective_group,
                is_audit=course.is_audit,
                elective_group_label=course.elective_group_label,
                sort_order=course.sort_order,
                source_page=course.source_page,
                source_row_index=course.source_row_index,
                source_document=cur.source_filename,
                notes=course.notes,
            )
            db.add(offering)
            db.flush()
            offerings_by_code[course.course_code] = offering
            courses_imported += 1

    for group in cur.elective_groups:
        offering = offerings_by_code.get(group.course_code)
        if offering is None:
            continue  # group without a course row: not importable, never invented
        eg = ElectiveGroup(
            curriculum_course_id=offering.id,
            label=group.label,
            group_kind=group.group_kind,
            option_count=len(group.options),
            source_page=group.source_page,
        )
        db.add(eg)
        db.flush()
        for opt in group.options:
            db.add(
                ElectiveOption(
                    elective_group_id=eg.id,
                    option_label=opt.option_label,
                    title=opt.title,
                    lecture_hours=opt.lecture_hours,
                    tutorial_hours=opt.tutorial_hours,
                    practical_hours=opt.practical_hours,
                    credits=opt.credits,
                    credit_hours=opt.credit_hours,
                    sort_order=opt.sort_order,
                    source_page=opt.source_page,
                )
            )
            options_imported += 1

    # Bridge into courses / course_versions for existing analysis pipelines.
    for offering in offerings_by_code.values():
        _bridge_offering(
            db, offering, university, year, cur.source_filename,
            programme_name=programme.name,
            curriculum_label=(
                f"{programme.track_code}-{year}" if programme.track_code else str(year)
            ),
        )

    snapshot = write_snapshot(cur)

    source.status = "imported"
    source.curriculum_version_id = version.id
    source.year_detected = cur.year_detected
    source.programme_title_detected = cur.programme_title
    source.last_imported_at = datetime.now(timezone.utc)
    source.last_error = None

    message = f"imported {courses_imported} courses; snapshot {snapshot.name}"
    run = CurriculumImportRun(
        source_id=source.id,
        status="success",
        triggered_by=triggered_by,
        message=message,
        courses_imported=courses_imported,
        semesters_imported=semesters_imported,
        options_imported=options_imported,
        validation_json=json.dumps(validation, ensure_ascii=False),
    )
    db.add(run)
    db.flush()

    return ImportResult(
        source_path=source.file_path,
        status="imported",
        message=message,
        curriculum_version_id=version.id,
        courses_imported=courses_imported,
        semesters_imported=semesters_imported,
        options_imported=options_imported,
        run_id=run.id,
        validation=validation,
    )


def _wipe_version(db: Session, version: CurriculumVersion) -> None:
    """Remove a version's offerings in place (force re-import).

    Explicit order because bulk deletes bypass ORM relationship cascades.
    Bridge CourseVersion rows are unlinked first so no stale offering ids
    survive.
    """
    offering_ids = [
        rid
        for (rid,) in db.query(CurriculumCourse.id).filter_by(
            curriculum_version_id=version.id
        )
    ]
    if offering_ids:
        db.query(CourseVersion).filter(
            CourseVersion.curriculum_offering_id.in_(offering_ids)
        ).update({"curriculum_offering_id": None}, synchronize_session=False)
        group_ids = [
            gid
            for (gid,) in db.query(ElectiveGroup.id).filter(
                ElectiveGroup.curriculum_course_id.in_(offering_ids)
            )
        ]
        if group_ids:
            db.query(ElectiveOption).filter(
                ElectiveOption.elective_group_id.in_(group_ids)
            ).delete(synchronize_session=False)
            db.query(ElectiveGroup).filter(
                ElectiveGroup.id.in_(group_ids)
            ).delete(synchronize_session=False)
        db.query(CurriculumCourse).filter(
            CurriculumCourse.id.in_(offering_ids)
        ).delete(synchronize_session=False)
    db.query(Semester).filter_by(curriculum_version_id=version.id).delete(
        synchronize_session=False
    )
    db.flush()


def _bridge_offering(
    db: Session,
    offering: CurriculumCourse,
    university: University,
    year: int,
    source_document: str,
    *,
    programme_name: str = "",
    curriculum_label: str = "",
) -> None:
    """Upsert Course + CourseVersion for one offering (analysis bridge).

    Programme and curriculum label come from the resolved stored programme
    (configuration/import metadata) — never from institution-specific
    literals baked into production code.
    """
    course = (
        db.query(Course)
        .filter_by(course_code=offering.course_code, institution=university.name)
        .first()
    )
    if course is None:
        course = Course(
            course_code=offering.course_code,
            title=offering.course_name,
            institution=university.name,
            programme=programme_name,
            is_illustrative_demo=False,
        )
        db.add(course)
        db.flush()
    else:
        # Import order is ascending by year: the newest title wins.
        course.title = offering.course_name
        if programme_name:
            course.programme = programme_name

    label = str(year)
    version = (
        db.query(CourseVersion)
        .filter_by(course_id=course.id, version_label=label)
        .first()
    )
    if version is None:
        version = CourseVersion(course_id=course.id, version_label=label)
        db.add(version)

    hours = [
        h
        for h in (
            offering.lecture_hours,
            offering.tutorial_hours,
            offering.practical_hours,
        )
        if h is not None
    ]
    version.credits = offering.credits or 0.0
    version.total_workload_hours = round(sum(hours), 3) if hours else 0.0
    version.lecture_hours = offering.lecture_hours
    version.tutorial_hours = offering.tutorial_hours
    version.lab_hours = offering.practical_hours
    version.curriculum_version = curriculum_label or str(year)
    version.title = offering.course_name
    version.source_document = source_document
    version.source_page = offering.source_page
    version.curriculum_offering_id = offering.id
    # Never fabricated: syllabus/outcomes/prerequisites stay unset and
    # prerequisite_status remains "unknown" (default).
    db.flush()
