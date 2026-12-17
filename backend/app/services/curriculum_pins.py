"""Explicit curriculum version pinning per case (Phase 3 §1).

Resolution order (database identifiers first, never hardcoded years):
  1. pinned ``source/target_curriculum_version_id`` on the case;
  2. source: the single distinct curriculum version behind the case's
     source records' offerings (reliable association only);
  3. legacy string labels (``BW-YYYY``) scoped by programme — retained for
     unpinned legacy cases so historical behaviour is preserved;
  4. latest imported year (legacy fallback for unpinned cases only).

Once pinned, importing a newer curriculum can never retarget a case:
resolution step 1 always wins. Pin changes require an authorized reviewer,
write an audit event, and invalidate stored analyses (never decisions).
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    AcademicRecord,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    StudentCase,
)

PIN_UNPINNED = "unpinned"
PIN_PINNED = "pinned"
PIN_AMBIGUOUS = "ambiguous"


def _year_of(label: Optional[str]) -> Optional[int]:
    m = re.search(r"(20\d{2})", label or "")
    return int(m.group(1)) if m else None


def _version_label(version: CurriculumVersion) -> str:
    """Stored version name for pin labels — never an invented institution prefix.

    Prefers the curriculum version's own stored title line; falls back to its
    year, then its id. Legacy stored labels (e.g. ``BW-2026``) remain parseable
    by :func:`_year_of` for historical rows.
    """
    title = (getattr(version, "title_original", None) or "").strip()
    if title:
        return title
    return str(int(version.year)) if version.year else str(version.id)


def _source_record_version_ids(db: Session, case: StudentCase) -> list[int]:
    ids: list[int] = []
    for rec in case.records or []:
        if rec.role != "source":
            continue
        cv = rec.course_version
        off_id = getattr(cv, "curriculum_offering_id", None) if cv else None
        if not off_id:
            continue
        off = db.get(CurriculumCourse, off_id)
        if off is not None and off.curriculum_version_id:
            ids.append(off.curriculum_version_id)
    return ids


def resolve_case_versions_detailed(
    db: Session, case: StudentCase
) -> tuple[Optional[CurriculumVersion], Optional[CurriculumVersion], dict[str, str]]:
    """Resolve versions + record HOW each was resolved (Phase 4 §2).

    ``via`` values: pinned | records | legacy_label | legacy_latest | none.
    The latest-year fallback applies ONLY to unpinned cases without a
    target label, and is always surfaced explicitly (never silent) — such
    assessments remain preliminary-tier (never authoritative/confirmed).
    """
    via = {"source": "none", "target": "none"}
    source = None
    target = None
    # Student-proposed selections resolve for preliminary assessment but
    # are labelled 'proposed', never as reviewer-pinned authority.
    _id_via = (
        "proposed"
        if getattr(case, "curriculum_pin_status", None) == "proposed"
        else "pinned"
    )
    if getattr(case, "source_curriculum_version_id", None):
        source = db.get(CurriculumVersion, case.source_curriculum_version_id)
        if source is not None:
            via["source"] = _id_via
    if getattr(case, "target_curriculum_version_id", None):
        target = db.get(CurriculumVersion, case.target_curriculum_version_id)
        if target is not None:
            via["target"] = _id_via

    src_ids = _source_record_version_ids(db, case)
    if source is None and src_ids:
        distinct = sorted(set(src_ids))
        if len(distinct) == 1:
            source = db.get(CurriculumVersion, distinct[0])
        else:
            majority = Counter(src_ids).most_common(1)[0][0]
            source = db.get(CurriculumVersion, majority)
        if source is not None:
            via["source"] = "records"

    if source is None:
        year = _year_of(getattr(case, "source_curriculum_version", None))
        if year is not None:
            source = (
                db.query(CurriculumVersion)
                .filter(CurriculumVersion.year == year)
                .order_by(CurriculumVersion.id)
                .first()
            )
            if source is not None:
                via["source"] = "legacy_label"

    if target is None:
        year = _year_of(getattr(case, "target_curriculum_version", None))
        via_target = "legacy_label" if year is not None else "legacy_latest"
        if year is None:
            latest = (
                db.query(CurriculumVersion.year)
                .order_by(CurriculumVersion.year.desc())
                .first()
            )
            year = int(latest[0]) if latest else None
        if year is not None:
            q = db.query(CurriculumVersion).filter(CurriculumVersion.year == year)
            if source is not None:
                q = q.filter(CurriculumVersion.programme_id == source.programme_id)
            target = q.order_by(CurriculumVersion.id).first()
            if target is not None:
                via["target"] = via_target
    return source, target, via


def resolve_case_versions(
    db: Session, case: StudentCase
) -> tuple[Optional[CurriculumVersion], Optional[CurriculumVersion]]:
    """Resolve (source, target) CurriculumVersion rows for a case."""
    source, target, _via = resolve_case_versions_detailed(db, case)
    return source, target


def materialize_target_records(
    db: Session, case: StudentCase, actor: Any = None
) -> dict[str, Any]:
    """Create target-role academic records for a case that has none.

    Canonical materialization for student applications, which record the
    student's *previous* studies as source records only. The research
    pipeline (:func:`analysis_service.analyse_case`) pairs source records
    against target records, so a case with no target records could never
    reach faculty analysis.

    Scope: offerings of the resolved target curriculum version in semesters
    up to the student's completed semester (max source-record semester) —
    the same scope the preliminary assessment evaluates.

    Existing target records are never removed or rewritten. When they all
    belong to the resolved target version, missing eligible records are
    reconciled (added) idempotently. When existing target records belong
    to a *different* curriculum version than the resolved target, the
    scope is explicitly reported inconsistent (``inconsistent_scope``)
    and nothing is added — a reviewer must resolve it. Cases with a
    published terminal decision are never touched. Student-proposed
    selections are *used* for scope when they are the resolved version,
    but pin status is never promoted — proposal remains proposal until a
    reviewer pins it. A target resolved only by the legacy latest-year
    guess is never materialized from.

    Creates bare unverified target records (no grades, no credits, no
    evidence). Caller owns the transaction; this flushes and writes audit
    events when records are created or an inconsistent scope is first seen.
    """
    from app import auth as auth_lib
    from app.models import CaseEvent, FinalDecision

    summary: dict[str, Any] = {
        "created": 0,
        "skipped_existing": 0,
        "skipped_no_course_version": 0,
        "reason": None,
        "target_version_id": None,
        "via": None,
        "completed_semester": 0,
        "scope_complete": None,
        "missing_eligible": 0,
        "inconsistent_scope": False,
        "finalized": False,
    }
    # Finalized cases are frozen: published decisions and their snapshots
    # must never gain or lose target records afterwards.
    _terminal = (
        db.query(FinalDecision)
        .filter(
            FinalDecision.case_id == case.id,
            FinalDecision.decision.in_(("approved", "declined")),
            FinalDecision.published_at.isnot(None),
        )
        .first()
    )
    if _terminal is not None:
        summary["finalized"] = True
        summary["reason"] = "case has a published terminal decision; records preserved unchanged"
        return summary
    existing_targets = [r for r in (case.records or []) if r.role == "target"]
    summary["skipped_existing"] = len(existing_targets)

    _source, target, via = resolve_case_versions_detailed(db, case)
    summary["via"] = via.get("target")
    summary["target_version_id"] = target.id if target is not None else None
    if target is None or via.get("target") in (None, "legacy_latest"):
        summary["reason"] = (
            "target curriculum version not reliably resolved "
            "(latest-year guessing is never materialized)"
        )
        return summary

    completed = 0
    for rec in case.records or []:
        if rec.role != "source":
            continue
        cv = rec.course_version
        off_id = getattr(cv, "curriculum_offering_id", None) if cv else None
        off = db.get(CurriculumCourse, off_id) if off_id else None
        if off is not None and off.semester is not None:
            completed = max(completed, int(off.semester.number))
    summary["completed_semester"] = completed
    if completed <= 0:
        summary["reason"] = "no completed source semester in scope"
        return summary

    offerings = [
        o
        for o in (target.offerings or [])
        if o.semester is not None and int(o.semester.number) <= completed
    ]
    offerings.sort(key=lambda o: (int(o.semester.number), o.course_code or ""))

    cv_by_offering: dict[int, CourseVersion] = {}
    if offerings:
        for cv in (
            db.query(CourseVersion)
            .filter(
                CourseVersion.curriculum_offering_id.in_([o.id for o in offerings])
            )
            .order_by(CourseVersion.id.asc())
            .all()
        ):
            cv_by_offering.setdefault(cv.curriculum_offering_id, cv)

    # --- Scope reconciliation (Phase 1 release gate) ---
    eligible_cv_ids = {
        cv.id for cv in cv_by_offering.values()
    }
    existing_cv_ids = {r.course_version_id for r in existing_targets}
    existing_version_ids: set[int] = set()
    for rec in existing_targets:
        cv = rec.course_version
        off_id = getattr(cv, "curriculum_offering_id", None) if cv else None
        off = db.get(CurriculumCourse, off_id) if off_id else None
        if off is not None and off.curriculum_version_id:
            existing_version_ids.add(off.curriculum_version_id)
    stale_existing = bool(existing_version_ids - {target.id})
    missing_cv_ids = eligible_cv_ids - existing_cv_ids
    summary["missing_eligible"] = len(missing_cv_ids)
    if stale_existing:
        summary["inconsistent_scope"] = True
        summary["scope_complete"] = False
        summary["reason"] = (
            "existing target records belong to a different curriculum "
            "version than the resolved target; preserved unchanged — "
            "authorized reviewer must resolve the target scope"
        )
        _prior = (
            db.query(CaseEvent)
            .filter_by(case_id=case.id, event_type="target_scope_inconsistent")
            .first()
        )
        if _prior is None:
            auth_lib.record_event(
                db,
                case.id,
                "target_scope_inconsistent",
                actor,
                {
                    "existing_version_ids": sorted(existing_version_ids),
                    "resolved_target_version_id": target.id,
                    "missing_eligible": len(missing_cv_ids),
                    "pin_status": getattr(case, "curriculum_pin_status", None),
                },
            )
            db.flush()
        return summary

    for off in offerings:
        cv = cv_by_offering.get(off.id)
        if cv is None:
            summary["skipped_no_course_version"] += 1
            continue
        if cv.id in existing_cv_ids:
            continue
        record = AcademicRecord(
            case_id=case.id,
            course_version_id=cv.id,
            role="target",
            verified=False,
        )
        db.add(record)
        case.records.append(record)
        summary["created"] += 1

    summary["missing_eligible"] = 0
    summary["scope_complete"] = summary["skipped_no_course_version"] == 0

    db.flush()
    if summary["created"]:
        auth_lib.record_event(
            db,
            case.id,
            "target_records_materialized",
            actor,
            {
                "created": summary["created"],
                "skipped_no_course_version": summary["skipped_no_course_version"],
                "target_version_id": target.id,
                "resolved_via": via.get("target"),
                "pin_status": getattr(case, "curriculum_pin_status", None),
                "completed_semester": completed,
            },
        )
    return summary


def validate_pin_pair(
    source: CurriculumVersion, target: CurriculumVersion
) -> None:
    if source.id == target.id:
        raise ValueError("source and target curriculum versions must differ")
    if source.programme_id != target.programme_id:
        raise ValueError(
            "source and target curriculum versions must belong to the same "
            "programme (cross-programme pinning is not configured)"
        )


def set_case_pins(
    db: Session,
    case: StudentCase,
    *,
    source_version_id: int,
    target_version_id: int,
    actor: Any = None,
    note: Optional[str] = None,
) -> dict[str, Any]:
    """Pin a case to explicit version ids. Caller commits.

    Authorized-reviewer operation: writes an audit event and marks existing
    analyses stale (published decisions are never touched).
    """
    from app import auth as auth_lib
    from app.services.analysis_state import mark_analyses_stale

    source = db.get(CurriculumVersion, source_version_id)
    target = db.get(CurriculumVersion, target_version_id)
    if source is None:
        raise ValueError(f"source curriculum version {source_version_id} not found")
    if target is None:
        raise ValueError(f"target curriculum version {target_version_id} not found")
    validate_pin_pair(source, target)
    previous = {
        "source_curriculum_version_id": case.source_curriculum_version_id,
        "target_curriculum_version_id": case.target_curriculum_version_id,
        "curriculum_pin_status": case.curriculum_pin_status,
    }
    case.source_curriculum_version_id = source.id
    case.target_curriculum_version_id = target.id
    case.source_curriculum_version = _version_label(source)
    case.target_curriculum_version = _version_label(target)
    case.curriculum_pin_status = PIN_PINNED
    case.curriculum_pin_note = note
    db.flush()
    # Reviewer-confirmed pin: materialize the target scope for cases that
    # have no target records yet (student applications). No-op when target
    # records already exist. Pin status itself is set above by the reviewer;
    # materialization never promotes a proposal on its own.
    _mat = materialize_target_records(db, case, actor)
    marked = mark_analyses_stale(db, case.id, "curriculum versions re-pinned")
    auth_lib.record_event(
        db,
        case.id,
        "curriculum_pins_changed",
        actor,
        {
            "previous": previous,
            "source_curriculum_version_id": source.id,
            "target_curriculum_version_id": target.id,
            "analyses_marked_stale": marked,
            "target_records_materialized": _mat["created"],
            "note": note,
        },
    )
    return {
        "source_curriculum_version_id": source.id,
        "target_curriculum_version_id": target.id,
        "curriculum_pin_status": PIN_PINNED,
        "analyses_marked_stale": marked,
        "target_records_materialized": _mat["created"],
    }


def backfill_curriculum_pins(db: Session, *, commit: bool = True) -> dict[str, Any]:
    """Pin legacy cases ONLY where the association is reliable.

    Source: exactly one distinct version behind source records.
    Target: exactly one programme version matching the case's legacy target
    year label within the source version's programme. Anything else stays
    unpinned/ambiguous — latest-year guessing is never used here.
    Already-pinned cases are skipped (historical pins are preserved).
    """
    stats = {"pinned": 0, "ambiguous": 0, "unpinned": 0, "skipped": 0}
    cases = db.query(StudentCase).all()
    for case in cases:
        if (
            getattr(case, "source_curriculum_version_id", None)
            or getattr(case, "target_curriculum_version_id", None)
            or getattr(case, "curriculum_pin_status", None) == PIN_PINNED
        ):
            stats["skipped"] += 1
            continue
        ambiguous = False
        src_ids = sorted(set(_source_record_version_ids(db, case)))
        source = None
        if len(src_ids) == 1:
            source = db.get(CurriculumVersion, src_ids[0])
        elif len(src_ids) > 1:
            ambiguous = True
        target = None
        if source is not None:
            year = _year_of(getattr(case, "target_curriculum_version", None))
            if year is not None:
                cands = (
                    db.query(CurriculumVersion)
                    .filter(
                        CurriculumVersion.programme_id == source.programme_id,
                        CurriculumVersion.year == year,
                    )
                    .all()
                )
                if len(cands) == 1:
                    target = cands[0]
                elif len(cands) > 1:
                    ambiguous = True
        if source is not None:
            case.source_curriculum_version_id = source.id
            case.source_curriculum_version = _version_label(source)
        if target is not None:
            case.target_curriculum_version_id = target.id
            case.target_curriculum_version = _version_label(target)
        if source is not None and target is not None and source.id != target.id:
            case.curriculum_pin_status = PIN_PINNED
            case.curriculum_pin_note = "backfilled: reliable record/label association"
            stats["pinned"] += 1
        elif ambiguous:
            case.curriculum_pin_status = PIN_AMBIGUOUS
            case.curriculum_pin_note = (
                "ambiguous legacy curriculum association — authorized review required"
            )
            stats["ambiguous"] += 1
        else:
            case.curriculum_pin_status = PIN_UNPINNED
            case.curriculum_pin_note = (
                "insufficient reliable association to pin automatically"
            )
            stats["unpinned"] += 1
    db.flush()
    if commit:
        db.commit()
    return stats
