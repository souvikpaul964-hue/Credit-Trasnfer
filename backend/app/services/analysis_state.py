"""Analysis reproducibility state (Phase 2): fingerprints and staleness.

Kept separate from :mod:`app.services.analysis_service` so lightweight
services (evidence review, marksheet import) can mark results stale without
importing the full analysis pipeline.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from app.models import AcademicRecord, Analysis, StudentCase


def evidence_fingerprint(db: Session, case: StudentCase) -> str:
    """Stable hash of every input an analysis consumes from case records.

    Covers record identity/role/verified flags and the transcribed evidence
    values, revision counter, verification state and source PDF hash. Any
    evidence change yields a different fingerprint, so a retry can tell
    "same inputs" (reuse the stored analysis) from "inputs changed" (the old
    results are stale).
    """
    parts: list[str] = []
    records = sorted(case.records, key=lambda r: (r.role, r.id))
    for r in records:
        ev = r.evidence
        if ev is None:
            ev_part = "-"
        else:
            ev_part = "|".join(
                str(x)
                for x in (
                    ev.id,
                    ev.current_revision,
                    ev.verification_state,
                    ev.letter_grade,
                    ev.grade_point,
                    ev.credit_earned,
                    ev.pass_status,
                    ev.source_pdf_sha256,
                )
            )
        parts.append(f"{r.id}:{r.role}:{int(bool(r.verified))}:{ev_part}")
    raw = ";".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def mark_analyses_stale(db: Session, case_id: int, reason: str) -> int:
    """Mark every non-stale analysis of a case stale. Returns rows changed.

    The caller commits. Stale results are never published and a later run
    with fresh inputs creates a new analysis instead of reusing them.
    """
    rows = (
        db.query(Analysis)
        .filter(Analysis.case_id == case_id, Analysis.stale.is_(False))
        .all()
    )
    for a in rows:
        a.stale = True
        a.stale_reason = reason
    return len(rows)


def record_config_revision(
    db: Session, key: str, old: Any, new: Any, actor: Any = None
) -> None:
    """Append-only audit for governed configuration changes (Phase 3).

    Reuses the existing ``SettingRevision`` append-only log with a
    namespaced key (e.g. ``competency_requirement:17``) instead of creating
    a second audit system. Settings reads filter by their own keys, so
    namespaced config revisions never surface as settings. Caller commits.
    """
    import json as _json

    from app.models import SettingRevision

    db.add(
        SettingRevision(
            key=key,
            old_value_json=_json.dumps(old, sort_keys=True, default=str) if old is not None else None,
            new_value_json=_json.dumps(new, sort_keys=True, default=str),
            changed_by=getattr(actor, "username", None),
            changed_by_role=getattr(actor, "role", None),
        )
    )


def mark_cases_stale(db: Session, case_ids: Iterable[int], reason: str) -> int:
    """Mark live analyses of the given cases stale (config invalidation)."""
    total = 0
    for cid in dict.fromkeys(case_ids):
        total += mark_analyses_stale(db, int(cid), reason)
    return total


def load_settings(db: Session) -> dict[str, Any]:
    """Canonical settings reader (defaults merged with stored rows).

    Single implementation shared by the analysis pipeline, eligibility,
    guest preview, and fingerprinting (Phase 3 §4). ``analysis_service``
    keeps its historical ``_get_settings`` name as a delegate.
    """
    import json as _json

    from app.config import DEFAULT_SETTINGS
    from app.models import Setting

    out = dict(DEFAULT_SETTINGS)
    try:
        rows = {r.key: r for r in db.query(Setting).all()}
    except Exception:
        return out
    for key in list(out.keys()):
        if key in rows:
            try:
                val = _json.loads(rows[key].value_json)
            except (TypeError, ValueError):
                val = None
            if val is not None:
                out[key] = val
    return out


def applicable_policy_rules_for(
    db: Session,
    *,
    institutions: Optional[Iterable[str]] = None,
    programme_name: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Enabled rules applying to given institutions/programme (Phase 3).

    Shared by Analysis (case-based), eligibility, and guest preview so all
    resolve the SAME rules. ``analysis_service.applicable_policy_rules``
    delegates here with the case's institutions/programme.
    """
    import json as _json

    from app.models import PolicyRule

    inst_set = {i for i in (institutions or []) if i}
    prog = (programme_name or "").lower()
    out: list[dict[str, Any]] = []
    for r in db.query(PolicyRule).filter(PolicyRule.enabled.is_(True)).all():
        if r.institution and inst_set and r.institution not in inst_set:
            continue
        if r.institution and not inst_set:
            continue
        if r.programme and prog and r.programme.lower() not in prog:
            continue
        if r.programme and not prog:
            continue
        try:
            cfg = _json.loads(r.config_json or "{}")
        except (TypeError, ValueError):
            cfg = {}
        out.append({
            "id": r.id,
            "rule_code": r.rule_code,
            "name": r.name,
            "rule_type": r.rule_type,
            "enabled": r.enabled,
            "mandatory": r.mandatory,
            "version": r.version,
            "is_illustrative_demo": r.is_illustrative_demo,
            "institution": r.institution,
            "programme": r.programme,
            "config": cfg if isinstance(cfg, dict) else {},
        })
    return out


def _hash_json(payload: Any) -> str:
    import json as _json

    canonical = _json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def settings_fingerprint(settings: dict[str, Any]) -> str:
    """Deterministic fingerprint of the full effective settings dict."""
    return _hash_json(settings)


def policy_snapshot_fingerprint(rules: list[dict[str, Any]]) -> str:
    """Fingerprint of the exact rule set consumed (incl. config bodies)."""
    snapshot = [
        {
            "rule_code": r.get("rule_code"),
            "version": r.get("version"),
            "config": r.get("config") or {},
            "mandatory": bool(r.get("mandatory", True)),
            "rule_type": r.get("rule_type"),
        }
        for r in sorted(rules, key=lambda x: str(x.get("rule_code")))
    ]
    return _hash_json(snapshot)


def syllabus_fingerprint(db: Session, version_ids: Iterable[int]) -> str:
    """Deterministic content hash of syllabus courses for versions.

    Covers course identity + module titles/content + outcome codes/
    descriptions/Bloom/weights — content-addressed, so a touch that does
    not change content does not stale results, and a content edit stale
    results even if timestamps are preserved (Phase 3 §6).
    """
    from app.models import SyllabusCourse

    ids = [int(v) for v in version_ids if v]
    if not ids:
        return _hash_json([])
    courses = (
        db.query(SyllabusCourse)
        .filter(SyllabusCourse.curriculum_version_id.in_(ids))
        .order_by(SyllabusCourse.id)
        .all()
    )
    payload = []
    for sc in courses:
        modules = [
            [m.module_index, m.module_type, m.title, m.content]
            for m in sorted(sc.modules or [], key=lambda x: (x.module_index or 0, x.id))
        ]
        # SyllabusOutcome has no importance_weight column (weights live only
        # on LearningOutcome rows); getattr keeps this fingerprint total
        # instead of crashing on syllabus courses that carry outcomes.
        outcomes = [
            [o.outcome_code, o.description, o.bloom_level,
             getattr(o, "importance_weight", None)]
            for o in sorted(sc.outcomes or [], key=lambda x: (x.outcome_code or "", x.id))
        ]
        payload.append([
            sc.curriculum_version_id, sc.course_code, sc.course_name,
            sc.authority_class, modules, outcomes,
        ])
    return _hash_json(payload)


def course_version_fingerprint(db: Session, version_ids: Iterable[int]) -> str:
    """Content hash of course versions + learning outcomes for versions."""
    from app.models import CourseVersion, CurriculumCourse, LearningOutcome

    ids = [int(v) for v in version_ids if v]
    if not ids:
        return _hash_json([])
    offering_ids = [
        o.id
        for o in db.query(CurriculumCourse)
        .filter(CurriculumCourse.curriculum_version_id.in_(ids))
        .all()
    ]
    if not offering_ids:
        return _hash_json([])
    cvs = (
        db.query(CourseVersion)
        .filter(CourseVersion.curriculum_offering_id.in_(offering_ids))
        .order_by(CourseVersion.id)
        .all()
    )
    payload = []
    for cv in cvs:
        outcomes = [
            [o.outcome_code, o.description, o.bloom_level, o.importance_weight]
            for o in sorted(cv.outcomes or [], key=lambda x: (x.outcome_code or "", x.id))
        ]
        payload.append([
            cv.curriculum_offering_id, cv.version_label, cv.credits,
            cv.total_workload_hours, cv.lecture_hours, cv.tutorial_hours,
            cv.lab_hours, cv.practical_project_hours,
            cv.independent_learning_hours, cv.description, cv.syllabus_text,
            cv.objectives_text, cv.prerequisites_text, cv.prerequisite_status,
            cv.practical_components, cv.assessment_description,
            outcomes,
        ])
    return _hash_json(payload)


def analysis_input_fingerprint(
    db: Session,
    case: StudentCase,
    *,
    source_version_id: Optional[int],
    target_version_id: Optional[int],
    settings: dict[str, Any],
    policy_rules: list[dict[str, Any]],
) -> str:
    """Combined deterministic input fingerprint for one analysis run.

    Components: evidence fingerprint, explicit curriculum version ids,
    syllabus content hash, course-version content hash, settings
    fingerprint (incl. effective Eq.5 weights + all thresholds), and the
    policy snapshot fingerprint. Semantic method is pinned separately via
    ``Analysis.active_semantic_method`` (authoritative check in validity)
    so predictive no-load peeks can never false-stale a stored run.
    """
    version_ids = [v for v in (source_version_id, target_version_id) if v]
    return _hash_json([
        evidence_fingerprint(db, case),
        source_version_id,
        target_version_id,
        syllabus_fingerprint(db, version_ids),
        course_version_fingerprint(db, version_ids),
        settings_fingerprint(settings),
        policy_snapshot_fingerprint(policy_rules),
    ])


def latest_analysis(db: Session, case_id: int) -> Optional[Analysis]:
    return (
        db.query(Analysis)
        .filter(Analysis.case_id == case_id)
        .order_by(Analysis.id.desc())
        .first()
    )


def _year_of(label: Optional[str]) -> Optional[int]:
    m = re.search(r"(20\d{2})", label or "")
    return int(m.group(1)) if m else None


def stored_analysis_validity(
    db: Session,
    case: StudentCase,
    analysis: Optional[Analysis],
    *,
    source_version: Any = None,
    target_version: Any = None,
    current_policy_version: Optional[str] = None,
    current_semantic_method: Optional[str] = None,
    current_semantic_authoritative: bool = False,
    current_input_fingerprint: Optional[str] = None,
    current_settings_fingerprint: Optional[str] = None,
) -> dict[str, Any]:
    """Phase 2B stale-result guard for surfacing stored Analysis values.

    A stored run may only be reused (read-only) when every input it consumed
    still matches the student's current inputs. Checks, using only existing
    provenance snapshots (no new columns):

    - the run belongs to this case and is not already marked stale;
    - ``evidence_fingerprint`` is present and equals the CURRENT fingerprint
      (records, verified flags, evidence revisions/values/PDF hashes);
    - the pinned source/target curriculum version years still match the
      versions resolved for this case now;
    - the pinned ``policy_version`` still equals the currently applicable
      policy fingerprint (rule codes + versions);
    - ``active_semantic_method`` still matches the currently available
      semantic method (lexical vs SBERT are never interchangeable);
    - no syllabus course/module/outcome of either resolved version, and no
      course version referenced by the run's pairs, was updated after the
      run was created.

    Returns ``{"valid": bool, "reasons": [...], "analysis_id": ...}``.
    This NEVER mutates anything: callers surface stale/unavailable and the
    reviewer re-runs analysis explicitly when needed.
    """
    if analysis is None:
        return {"valid": False, "available": False, "analysis_id": None,
                "stale": None, "reasons": ["no_analysis_run"]}
    reasons: list[str] = []
    if analysis.case_id != case.id:
        reasons.append("analysis_belongs_to_another_case")
    if bool(getattr(analysis, "stale", False)):
        reasons.append("analysis_marked_stale")
    # Evidence fingerprint pin.
    stored_fp = getattr(analysis, "evidence_fingerprint", None)
    if not stored_fp:
        reasons.append("missing_evidence_fingerprint")
    elif stored_fp != evidence_fingerprint(db, case):
        reasons.append("evidence_inputs_changed")
    # Curriculum version pins. Phase 4 integrity fix: when the stored run
    # carries explicit version IDS (Phase 3 pins), those govern — a year-only
    # check would silently accept a same-year swap to a different programme
    # or revision. The legacy year check remains only for runs without ids.
    for label, stored_id, version, reason in (
        (getattr(analysis, "source_curriculum_version", None),
         getattr(analysis, "source_curriculum_version_id", None), source_version,
         "source_curriculum_version_changed"),
        (getattr(analysis, "target_curriculum_version", None),
         getattr(analysis, "target_curriculum_version_id", None), target_version,
         "target_curriculum_version_changed"),
    ):
        if version is not None:
            if stored_id is not None:
                if int(stored_id) != int(version.id):
                    reasons.append(reason)
                continue
            stored_year = _year_of(label)
            if stored_year is None:
                reasons.append("missing_" + reason.replace("_changed", "_pin"))
            elif stored_year != int(version.year):
                reasons.append(reason)
    # Policy version pin.
    if current_policy_version is not None:
        if not getattr(analysis, "policy_version", None):
            reasons.append("missing_policy_version_pin")
        elif analysis.policy_version != current_policy_version:
            reasons.append("policy_rules_changed")
    # Semantic method pin — enforced only when the current method is
    # authoritative (model actually loaded or a recorded load failure);
    # a predictive no-load peek must never false-stale a stored run.
    if current_semantic_method is not None and current_semantic_authoritative:
        stored_method = getattr(analysis, "active_semantic_method", None)
        if not stored_method:
            reasons.append("missing_semantic_method_pin")
        elif stored_method != current_semantic_method:
            reasons.append("semantic_method_changed")
    # Phase 3 deterministic input fingerprint (content-addressed; when
    # present it governs — the updated_at drift check below is legacy-only).
    stored_input_fp = getattr(analysis, "input_fingerprint", None)
    stored_settings_fp = getattr(analysis, "settings_fingerprint", None)
    if stored_input_fp:
        if current_input_fingerprint is None:
            reasons.append("missing_current_input_fingerprint")
        elif stored_input_fp != current_input_fingerprint:
            reasons.append("input_fingerprint_changed")
    if (
        current_settings_fingerprint
        and stored_settings_fp
        and stored_settings_fp != current_settings_fingerprint
        and "settings_changed" not in reasons
    ):
        reasons.append("settings_changed")
    # Syllabus / course-version drift after the run (legacy fallback only).
    created = getattr(analysis, "created_at", None) if not stored_input_fp else None
    if created is not None:
        from app.models import SyllabusCourse, SyllabusModule, SyllabusOutcome

        def _updated_after(rows: Iterable[Any]) -> bool:
            for row in rows:
                upd = getattr(row, "updated_at", None)
                if upd is not None and upd > created:
                    return True
            return False

        drift = False
        for version in (source_version, target_version):
            if version is None:
                continue
            courses = (
                db.query(SyllabusCourse)
                .filter(SyllabusCourse.curriculum_version_id == version.id)
                .all()
            )
            if _updated_after(courses):
                drift = True
                break
            course_ids = [c.id for c in courses]
            if course_ids:
                modules = (
                    db.query(SyllabusModule)
                    .filter(SyllabusModule.syllabus_course_id.in_(course_ids))
                    .all()
                )
                outcomes = (
                    db.query(SyllabusOutcome)
                    .filter(SyllabusOutcome.syllabus_course_id.in_(course_ids))
                    .all()
                )
                if _updated_after(modules) or _updated_after(outcomes):
                    drift = True
                    break
        if not drift:
            from app.models import CourseVersion

            cv_ids = set()
            for pair in getattr(analysis, "pairs", []) or []:
                for rid in (pair.source_record_id, pair.target_record_id):
                    if rid:
                        rec = db.get(AcademicRecord, rid)
                        if rec is not None:
                            cv_ids.add(rec.course_version_id)
            if cv_ids:
                cvs = db.query(CourseVersion).filter(CourseVersion.id.in_(cv_ids)).all()
                drift = _updated_after(cvs)
        if drift:
            reasons.append("syllabus_or_course_inputs_changed_after_run")
    return {
        "valid": not reasons,
        "available": not reasons,
        "analysis_id": analysis.id,
        "stale": bool(reasons),
        "reasons": reasons,
    }
