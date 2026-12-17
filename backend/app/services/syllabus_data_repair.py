"""Safe, idempotent correction procedure for post-import integrity defects.

Preview-first: ``build_correction_preview`` only reads (re-extracting each
document from its SHA-256-verified stored PDF with the fixed parser) and
proposes old -> new values with source evidence and a reason for every
change. ``apply_corrections`` applies a preview transactionally, appends
an audit entry to each affected syllabus course's ``header_json``
(``repair_history``), and marks affected analyses stale via the existing
mechanism. Official curriculum rows are never modified; document
authority and provenance (filename, SHA-256) are preserved; missing
authority stays ``unknown`` and is never upgraded. Research test fixtures
are never used as production evidence: stored files are resolved only
under the data storage roots.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    CurriculumCourse,
    CurriculumSource,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusModule,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_STORAGE_ROOTS = (
    REPO_ROOT / "data" / "uploads" / "syllabus",
    REPO_ROOT / "data" / "curriculum" / "uploads",
)

_SYLLABUS_FIELDS = (
    "course_name", "credits", "lecture_hours", "tutorial_hours",
    "practical_hours", "course_type", "cia_marks", "tee_marks",
    "total_marks", "structure_match_status", "structure_mismatch_json",
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def find_stored_file(sha256: str, roots: Optional[list[Path]] = None) -> Optional[Path]:
    """Resolve a stored PDF by content hash under the storage roots."""
    for root in (roots or list(DEFAULT_STORAGE_ROOTS)):
        if not root.exists():
            continue
        for candidate in sorted(root.rglob("*.pdf")):
            if _sha256(candidate) == sha256:
                return candidate
    return None


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _proposed_course_values(db, sc, extracted, sec, struct, val):
    """Reconciled values mirroring detailed_syllabus.import_document."""
    cc = db.get(CurriculumCourse, sc.curriculum_course_id)
    header = sec.get("header") or {}

    def _res(field, extracted_val):
        if extracted_val is not None:
            return extracted_val
        return getattr(cc, field) if cc is not None else None

    # Zero / NULL / not-applicable must stay distinct: under a total-only
    # evaluation scheme CIA/TEE do not exist, so a stored NULL is never
    # "corrected" to the legacy parser's 0.0 placeholder.
    total_only = bool(
        cc is not None
        and cc.curriculum_version is not None
        and (cc.curriculum_version.marks_scheme or "") == "total_only"
    )
    ex_type = struct.get("course_type") or header.get("course_type")
    return {
        "course_name": sec.get("course_name") or struct.get("course_name")
        or (cc.course_name if cc else None) or sc.course_code,
        "credits": _res("credits", struct.get("credits")),
        "lecture_hours": _res("lecture_hours", struct.get("lecture_hours")),
        "tutorial_hours": _res("tutorial_hours", struct.get("tutorial_hours")),
        "practical_hours": _res("practical_hours", struct.get("practical_hours")),
        "course_type": _res("course_type", ex_type),
        "cia_marks": sc.cia_marks if total_only else _res("cia_marks", struct.get("cia_marks")),
        "tee_marks": sc.tee_marks if total_only else _res("tee_marks", struct.get("tee_marks")),
        "total_marks": _res("total_marks", struct.get("total_marks")),
        "structure_match_status": (val or {}).get("status", "unchecked"),
        "structure_mismatch_json": json.dumps(
            (val or {}).get("mismatches") or [], ensure_ascii=False
        ),
    }


def build_correction_preview(
    db: Session, storage_roots: Optional[list[Path]] = None
) -> dict[str, Any]:
    """Read-only preview of every proposed correction (writes nothing)."""
    from app.services.detailed_syllabus import extract_uploaded, validate_extracted

    corrections: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []

    def add(entity, eid, key, field, old, new, reason, evidence):
        if old != new:
            corrections.append({
                "entity": entity, "id": eid, "key": key, "field": field,
                "old": old, "new": new, "reason": reason, "evidence": evidence,
            })

    # --- Syllabus documents: resolvable path by SHA-256 -------------------
    for doc in db.query(SyllabusDocument).order_by(SyllabusDocument.id).all():
        found = find_stored_file(doc.sha256, storage_roots)
        if found is not None:
            add(
                "syllabus_document", doc.id, doc.file_name, "file_path",
                doc.file_path, _rel(found),
                "stored path must resolve to the actual storage file",
                f"SHA-256 verified file {_rel(found)}",
            )
        elif doc.file_path and not (REPO_ROOT / doc.file_path).exists():
            unresolved.append({
                "entity": "syllabus_document", "id": doc.id,
                "key": doc.file_name, "field": "file_path",
                "reason": "no SHA-256-matching stored file found; path left unchanged",
            })

    # --- Syllabus courses + modules: re-extract with the fixed parser -----
    for doc in db.query(SyllabusDocument).order_by(SyllabusDocument.id).all():
        courses = (
            db.query(SyllabusCourse)
            .filter(SyllabusCourse.syllabus_document_id == doc.id)
            .order_by(SyllabusCourse.course_code)
            .all()
        )
        if not courses:
            continue
        found = find_stored_file(doc.sha256, storage_roots)
        if found is None:
            unresolved.append({
                "entity": "syllabus_document", "id": doc.id,
                "key": doc.file_name, "field": "re_extraction",
                "reason": "source PDF not resolvable by SHA-256; courses left unchanged",
            })
            continue
        extracted = extract_uploaded(
            found,
            display_path=_rel(found),
            year=doc.year,
            authority_class=doc.authority_class,
            semester_number=courses[0].semester_number,
        )
        validation = validate_extracted(
            extracted, db, curriculum_version_id=doc.curriculum_version_id
        )
        val_by_code = {v["course_code"]: v for v in validation}
        struct_by_code = {
            r["course_code"]: r for r in extracted.get("structure_rows") or []
        }
        sec_by_code = {
            (s.get("course_code") or "").strip(): s
            for s in extracted.get("sections") or []
            if (s.get("course_code") or "").strip()
        }
        evidence_base = f"SHA-256-verified source PDF {_rel(found)} re-extracted with fixed parser"
        for sc in courses:
            sec = sec_by_code.get(sc.course_code)
            if sec is None:
                unresolved.append({
                    "entity": "syllabus_course", "id": sc.id,
                    "key": sc.course_code, "field": "re_extraction",
                    "reason": "course section not found in re-extracted PDF; left unchanged",
                })
                continue
            struct = struct_by_code.get(sc.course_code) or {}
            val = val_by_code.get(sc.course_code) or {}
            proposed = _proposed_course_values(db, sc, extracted, sec, struct, val)
            cc_note = (
                f"curriculum offering #{sc.curriculum_course_id} ({doc.year}, {sc.course_code})"
                if sc.curriculum_course_id else "no curriculum offering"
            )
            field_reasons = {
                "course_name": "parser section-boundary fix: adjacent sections must not overwrite course names",
                "credits": "reconcile extracted value with authoritative curriculum offering (zero kept distinct from missing)",
                "lecture_hours": "reconcile extracted value with authoritative curriculum offering (zero kept distinct from missing)",
                "tutorial_hours": "reconcile extracted value with authoritative curriculum offering (zero kept distinct from missing)",
                "practical_hours": "reconcile extracted value with authoritative curriculum offering (zero kept distinct from missing)",
                "course_type": "reconcile extracted value with authoritative curriculum offering",
                "cia_marks": "reconcile extracted value with authoritative curriculum offering (zero kept distinct from missing)",
                "tee_marks": "reconcile extracted value with authoritative curriculum offering (zero kept distinct from missing)",
                "total_marks": "reconcile extracted value with authoritative curriculum offering (zero kept distinct from missing)",
                "structure_match_status": "recomputed by section-driven validation against the curriculum offering",
                "structure_mismatch_json": "classified mismatches (conflict/missing/not_applicable) from validation",
            }
            for field in _SYLLABUS_FIELDS:
                add(
                    "syllabus_course", sc.id, f"{doc.year}:{sc.course_code}",
                    field, getattr(sc, field), proposed.get(field),
                    field_reasons[field], f"{evidence_base}; {cc_note}",
                )
            # Modules: title/hours only (never invent text).
            stored_modules = (
                db.query(SyllabusModule)
                .filter(SyllabusModule.syllabus_course_id == sc.id)
                .order_by(SyllabusModule.module_index)
                .all()
            )
            for mod, new_mod in zip(stored_modules, sec.get("modules") or []):
                add(
                    "syllabus_module", mod.id,
                    f"{doc.year}:{sc.course_code}:module{mod.module_index}",
                    "title", mod.title, new_mod.get("title"),
                    "session-hour marker belongs in hours, not in the module title",
                    evidence_base,
                )
                add(
                    "syllabus_module", mod.id,
                    f"{doc.year}:{sc.course_code}:module{mod.module_index}",
                    "hours", mod.hours, new_mod.get("hours"),
                    "source session marker ([nL]/[nP]/[nT]/[nH]) parsed generically",
                    evidence_base,
                )

    # --- Curriculum sources: authority default + resolvable path ----------
    for src in db.query(CurriculumSource).order_by(CurriculumSource.id).all():
        if not src.authority_class:
            add(
                "curriculum_source", src.id, src.file_name, "authority_class",
                src.authority_class, "unknown",
                "missing authority remains unknown unless verified or confirmed by an administrator",
                "curriculum_sources row; no administrator assertion on record",
            )
        found = find_stored_file(src.sha256, storage_roots)
        if found is not None:
            add(
                "curriculum_source", src.id, src.file_name, "file_path",
                src.file_path, _rel(found),
                "stored path must resolve to the actual storage file",
                f"SHA-256 verified file {_rel(found)}",
            )
        elif src.file_path and not (REPO_ROOT / src.file_path).exists():
            unresolved.append({
                "entity": "curriculum_source", "id": src.id,
                "key": src.file_name, "field": "file_path",
                "reason": "historical path points to a file not present in storage; left unchanged (not restored)",
            })

    return {
        "corrections": corrections,
        "unresolved": unresolved,
        "summary": {
            "corrections": len(corrections),
            "unresolved": len(unresolved),
            "by_entity": {
                e: sum(1 for c in corrections if c["entity"] == e)
                for e in sorted({c["entity"] for c in corrections})
            },
        },
    }


def apply_corrections(
    db: Session, preview: dict[str, Any], *, apply: bool = False
) -> dict[str, Any]:
    """Apply a preview transactionally (or roll back when apply=False).

    Appends a ``repair_history`` entry to each affected syllabus course's
    header_json and marks affected case analyses stale via the existing
    mechanism. Official curriculum course rows are never modified.
    """
    from app.services.analysis_state import mark_analyses_stale

    corrections = preview.get("corrections") or []
    affected_offering_ids: set[int] = set()
    history_by_course: dict[int, list[dict[str, Any]]] = {}

    for c in corrections:
        entity, eid, field = c["entity"], c["id"], c["field"]
        if entity == "syllabus_course":
            sc = db.get(SyllabusCourse, eid)
            if sc is None:
                continue
            setattr(sc, field, c["new"])
            history_by_course.setdefault(sc.id, []).append({
                "field": field, "old": c["old"], "new": c["new"],
                "reason": c["reason"], "evidence": c["evidence"],
            })
            if sc.curriculum_course_id:
                affected_offering_ids.add(sc.curriculum_course_id)
        elif entity == "syllabus_module":
            mod = db.get(SyllabusModule, eid)
            if mod is None:
                continue
            setattr(mod, field, c["new"])
            sc = db.get(SyllabusCourse, mod.syllabus_course_id)
            if sc is not None:
                history_by_course.setdefault(sc.id, []).append({
                    "entity": "syllabus_module", "module_id": mod.id,
                    "field": field, "old": c["old"], "new": c["new"],
                    "reason": c["reason"], "evidence": c["evidence"],
                })
                if sc.curriculum_course_id:
                    affected_offering_ids.add(sc.curriculum_course_id)
        elif entity == "syllabus_document":
            doc = db.get(SyllabusDocument, eid)
            if doc is not None:
                setattr(doc, field, c["new"])
        elif entity == "curriculum_source":
            src = db.get(CurriculumSource, eid)
            if src is not None:
                setattr(src, field, c["new"])
        db.flush()

    for sc_id, entries in history_by_course.items():
        sc = db.get(SyllabusCourse, sc_id)
        if sc is None:
            continue
        try:
            header = json.loads(sc.header_json or "{}")
            if not isinstance(header, dict):
                header = {}
        except (TypeError, ValueError):
            header = {}
        header.setdefault("repair_history", []).extend(entries)
        sc.header_json = json.dumps(header, ensure_ascii=False)
        db.flush()

    stale_marked = 0
    if apply and affected_offering_ids:
        from app.models import AcademicRecord, CourseVersion

        cv_ids = [
            r[0] for r in db.query(CourseVersion.id).filter(
                CourseVersion.curriculum_offering_id.in_(affected_offering_ids)
            ).all()
        ]
        case_ids = {
            r[0] for r in db.query(AcademicRecord.case_id).filter(
                AcademicRecord.course_version_id.in_(cv_ids)
            ).all()
        } if cv_ids else set()
        for cid in case_ids:
            stale_marked += mark_analyses_stale(
                db, cid, "post-import data-integrity repair"
            )

    if apply:
        db.commit()
    else:
        db.rollback()
    return {
        "applied": bool(apply),
        "corrections": len(corrections),
        "courses_touched": len(history_by_course),
        "analyses_marked_stale": stale_marked if apply else 0,
    }
