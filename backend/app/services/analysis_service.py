"""End-to-end credit-transfer analysis pipeline (orchestrates engines)."""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.config import DEFAULT_SETTINGS
from app.engines import competency_engine, learning_outcome_engine, recovery_engine
from app.engines.equivalence_engine import (
    aspect_content_support,
    build_equivalence,
    criterion_aspects,
    parse_prerequisite_criteria,
    prerequisite_compatibility,
    prerequisite_evidence_detail,
    propose_prerequisite_candidates,
    is_topic_based_criteria,
)
from app.engines.policy_engine import evaluate_rules, similarity_gate_override_check
from app.engines.semantic_engine import compare_texts, model_status
from app.engines.curriculum_evolution_engine import compare_versions
from app.engines.workload_engine import compute_workload_compatibility
from app.models import (
    AcademicRecord,
    Analysis,
    AnalysisPair,
    AnalysisPairExclusion,
    Competency,
    CompetencyGap,
    CompetencyRequirement,
    Course,
    CourseVersion,
    CurriculumCourse,
    CurriculumSource,
    CurriculumVersion,
    LearningOutcome,
    OutcomeMapping,
    PolicyRule,
    PrerequisiteAssessment,
    PrerequisiteAspectLink,
    Programme,
    RecoveryItem,
    RecoveryPlan,
    RecoveryResource,
    StudentCase,
    SyllabusCourse,
    University,
    utcnow,
)
from app.services.analysis_state import (
    evidence_fingerprint,
    latest_analysis,
    mark_analyses_stale,
)
from app.services.curriculum_matching import RESTRUCTURE_TIER, generate_candidate_plan
from app.services.grade_evidence import verified_pass_state
from app.services.pairing_service import build_analysis_summary, generate_candidates
from app.services.syllabus_linkage import link_case_syllabus


def _loads(s: Optional[str]) -> Any:
    try:
        return json.loads(s) if s else None
    except json.JSONDecodeError:
        return None


def _get_settings(db: Session) -> dict[str, Any]:
    # Phase 3: canonical reader lives in analysis_state (shared everywhere).
    from app.services.analysis_state import load_settings

    return load_settings(db)


def _version_dict(v: CourseVersion) -> dict[str, Any]:
    return {
        "id": v.id,
        "version_label": v.version_label,
        "credits": v.credits,
        "total_workload_hours": v.total_workload_hours,
        "lecture_hours": v.lecture_hours,
        "tutorial_hours": v.tutorial_hours,
        "lab_hours": v.lab_hours,
        "practical_project_hours": v.practical_project_hours,
        "independent_learning_hours": v.independent_learning_hours,
        "completion_date": v.completion_date,
        # Phase 2B: no "grade" — CourseVersion.grade is shared curriculum
        # data and must never enter a student-specific computation.
        "description": v.description,
        "syllabus_text": v.syllabus_text,
        "objectives_text": v.objectives_text,
        "prerequisites_text": v.prerequisites_text,
        "curriculum_version": v.curriculum_version,
        "practical_components": v.practical_components,
        "assessment_description": v.assessment_description,
    }


def _semantic_text(v: CourseVersion) -> str:
    parts = [v.description, v.syllabus_text, v.objectives_text, v.practical_components]
    return "\n".join(p for p in parts if p)


def _record_meta(db: Session, records: list[AcademicRecord]) -> dict[int, dict[str, Any]]:
    """Per-record display + resolved course-type metadata (provenance kept)."""
    from app.models import CurriculumCourse
    from app.services.course_classification import classify_course
    from app.services.pairing_service import resolve_course_kind

    out: dict[int, dict[str, Any]] = {}
    for r in records:
        cv = db.get(CourseVersion, r.course_version_id)
        offering = None
        if cv is not None and cv.curriculum_offering_id:
            offering = db.get(CurriculumCourse, cv.curriculum_offering_id)
        course = cv.course if cv is not None else None
        credit_info = classify_course(cv, offering)
        out[r.id] = {
            "code": course.course_code if course is not None else None,
            "title": (
                (cv.title if cv is not None and cv.title else None)
                or (course.title if course is not None else None)
            ),
            "role": r.role,
            "course_type": resolve_course_kind(cv, offering),
            "credit_category": credit_info["category"],
            "credit_category_label": credit_info["category_label"],
            "credits": credit_info["credits"],
            "workload_hours": credit_info["workload_hours"],
            "classification_basis": credit_info["basis"],
            "needs_credit_review": credit_info["needs_manual_review"],
        }
    return out


def _aggregate_source(
    db: Session, records: list[AcademicRecord]
) -> dict[str, Any]:
    """Aggregate a previous course GROUP (e.g. theory + lab) into one source side.

    Only the INPUTS are aggregated (credits, hours, outcomes, text). The seven
    equations are applied unchanged to the aggregated inputs.
    """
    versions = [db.get(CourseVersion, r.course_version_id) for r in records]
    versions = [v for v in versions if v is not None]
    if not versions:
        return {}

    def _sum(attr: str) -> float:
        return float(sum(getattr(v, attr, None) or 0.0 for v in versions))

    version_dict = {
        "id": [v.id for v in versions],
        "version_label": "+".join(str(v.version_label) for v in versions),
        "credits": _sum("credits"),
        "total_workload_hours": _sum("total_workload_hours"),
        "lecture_hours": _sum("lecture_hours"),
        "tutorial_hours": _sum("tutorial_hours"),
        "lab_hours": _sum("lab_hours"),
        "practical_project_hours": _sum("practical_project_hours"),
        "independent_learning_hours": _sum("independent_learning_hours"),
        "prerequisites_text": "\n".join(
            str(v.prerequisites_text) for v in versions if v.prerequisites_text
        ),
    }
    outcomes = []
    for v in versions:
        for o in v.outcomes:
            outcomes.append(
                {
                    "id": o.id,
                    "outcome_code": o.outcome_code,
                    "description": o.description,
                    "bloom_level": o.bloom_level,
                    "importance_weight": o.importance_weight,
                }
            )
    semantic_text = "\n".join(_semantic_text(v) for v in versions if _semantic_text(v))
    passed_flags = []
    for r in records:
        v = db.get(CourseVersion, r.course_version_id)
        if v is None:
            continue
        passed_flags.append(verified_pass_state(r, v, r.evidence)[0])
    return {
        "version_dict": version_dict,
        "outcomes": outcomes,
        "semantic_text": semantic_text,
        "prerequisites_text": version_dict["prerequisites_text"],
        "verified": all(bool(r.verified) for r in records) if records else False,
        "passed": all(passed_flags) if passed_flags else False,
        "record_ids": [r.id for r in records],
        "credits_total": version_dict["credits"],
        "workload_total": version_dict["total_workload_hours"],
    }


def _current_year(db: Session, case: StudentCase) -> int:
    try:
        from datetime import date

        from app.services.curriculum_pins import resolve_case_versions

        _src, _tgt = resolve_case_versions(db, case)
        if _tgt is not None and _tgt.year:
            return int(_tgt.year)
        return date.today().year
    except Exception:
        from datetime import date

        return date.today().year


def build_policy_context(
    db: Session, case: StudentCase, records: Optional[list[AcademicRecord]] = None
) -> dict[str, Any]:
    """Shared policy context for the analysis pipeline and /api/policies/evaluate.

    Academic semantics (D1 / D3 / D5):
    - completed prior learning uses the shared verified-pass evidence
      predicate (:func:`verified_pass_state`): a SOURCE course counts only
      when the record is verified AND a printed pass grade exists. Failed,
      ungraded and unverified records never satisfy ``compulsory_courses`` or
      ``prerequisite``.
    - ``source_credits`` is the aggregate transferable-credit amount: the
      credit-bearing credits of the previous curriculum, each source record
      counted exactly once (never the first course only, never once per
      candidate pair). It is the amount of credit the student asks to
      transfer — not an approved amount.
    - ``student_has_verified_records`` comes from stored records only; a
      free-text ``verified_records_summary`` never satisfies the mandatory
      ``evidence_required`` rule.
    """
    from app.models import CourseVersion
    from app.services.course_classification import CREDIT_BEARING, classify_record

    if records is None:
        records = list(case.records)
    src_records = [r for r in records if r.role == "source"]

    completed_codes: list[str] = []
    source_credits = 0.0
    _seen_cv_ids: set[int] = set()
    for r in src_records:
        cv = db.get(CourseVersion, r.course_version_id)
        if cv is None:
            continue
        passed, _basis = verified_pass_state(r, cv, r.evidence)
        if passed and cv.course is not None:
            completed_codes.append(cv.course.course_code)
        info = classify_record(db, r)
        # Repeated attempts at one course version count credits once.
        if info["category"] == CREDIT_BEARING and r.course_version_id not in _seen_cv_ids:
            _seen_cv_ids.add(r.course_version_id)
            source_credits += float(info["credits"] or 0.0)

    first_src = src_records[0] if src_records else None
    first_src_v = (
        db.get(CourseVersion, first_src.course_version_id) if first_src else None
    )
    # Phase 4 (§3D): min_grade aggregation semantics are NOT established.
    # The rule definition + context carry ONE grade; feeding the first
    # record's grade (the Phase 2B behaviour) was never an approved
    # institutional rule — which of a student's grades a minimum applies
    # to (first? lowest? latest? per-course?) is institutionally ambiguous.
    # The rule is therefore marked insufficiently specified: source_grade
    # stays None so min_grade evaluates insufficient_information and can
    # never authoritatively pass/fail a case until an authorized
    # institution configures established semantics. (The engine primitive
    # still evaluates a single explicitly-supplied grade correctly.)
    source_grade = None
    completion_year = None
    try:
        if (
            first_src_v
            and first_src_v.completion_date
            and len(str(first_src_v.completion_date)) >= 4
        ):
            completion_year = int(str(first_src_v.completion_date)[:4])
    except ValueError:
        completion_year = None
    from app.services.grading_policy import resolve_grading_scale

    return {
        "source_grade": source_grade,
        # Phase 4: semantics deliberately unsupported (see source_grade note).
        "source_grade_basis": "insufficiently_specified_min_grade_semantics",
        # Phase 1: min_grade rules may only rank grades under an
        # established (authorized) grading scale supplied here; the engine
        # refuses to pass/fail on any other basis.
        "grading_scale": resolve_grading_scale(db),
        "source_credits": source_credits,
        "source_completion_year": completion_year,
        # Phase 5: no hardcoded year — target curriculum year if resolvable,
        # else the current calendar year.
        "current_year": _current_year(db, case),
        "student_completed_codes": completed_codes,
        "student_has_verified_records": any(
            bool(r.verified) for r in src_records
        ),
        "programme": case.programme,
        "institution": case.target_institution,
        "source_prerequisites_text": first_src_v.prerequisites_text
        if first_src_v
        else None,
    }


def applicable_policy_rules(db: Session, case: StudentCase) -> list[dict[str, Any]]:
    """Enabled policy rules that apply to this case (institution/programme).

    Shared by the analysis pipeline and ``POST /api/policies/evaluate`` so
    both resolve the SAME rules with the SAME versions (Phase 2 pinning).
    Phase 3: delegates to the canonical resolver in analysis_state.
    """
    from app.services.analysis_state import applicable_policy_rules_for

    return applicable_policy_rules_for(
        db,
        institutions=[case.target_institution, case.previous_institution],
        programme_name=case.programme or "",
    )


def source_course_evidence(db: Session, case_id: int) -> list[dict[str, Any]]:
    """All SOURCE records of a case with their stored verified-pass evidence
    state (report-only — nothing is verified or inferred here).

    Feeds advisory prerequisite candidate suggestions and the per-criterion
    evidence display of the evidence-linked S_pre workflow.
    """
    out: list[dict[str, Any]] = []
    recs = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "source")
        .all()
    )
    for r in recs:
        cv = db.get(CourseVersion, r.course_version_id)
        if cv is None:
            continue
        passed, basis = verified_pass_state(r, cv, r.evidence)
        course = getattr(cv, "course", None)
        out.append(
            {
                "record_id": r.id,
                "course_code": getattr(course, "course_code", None),
                "course_title": cv.title or getattr(course, "title", None),
                "syllabus_text": cv.syllabus_text,
                "objectives_text": cv.objectives_text,
                "description": cv.description,
                "lab_hours": cv.lab_hours,
                "verified": bool(r.verified),
                "passed": bool(passed),
                "evidence_basis": basis,
                # Phase 2B: case evidence grade only (cv.grade removed).
                "grade": getattr(r.evidence, "letter_grade", None)
                if r.evidence is not None
                else None,
                "evidence_provenance": getattr(r.evidence, "provenance", None)
                if r.evidence is not None
                else None,
                "evidence_state": getattr(r.evidence, "verification_state", None)
                if r.evidence is not None
                else None,
                "letter_grade": getattr(r.evidence, "letter_grade", None)
                if r.evidence is not None
                else None,
                "grade_point": getattr(r.evidence, "grade_point", None)
                if r.evidence is not None
                else None,
                "credit_earned": getattr(r.evidence, "credit_earned", None)
                if r.evidence is not None
                else None,
                "pass_status": getattr(r.evidence, "pass_status", None)
                if r.evidence is not None
                else None,
            }
        )
    return out


def run_analysis(
    db: Session,
    case_id: int,
    source_record_id: Optional[int] = None,
    target_record_id: Optional[int] = None,
    eq5_mode_override: Optional[str] = None,
) -> Analysis:
    """Run (or idempotently reuse) the analysis for a case (Phase 2).

    - Same inputs (identical evidence fingerprint) and a fresh stored result
      -> the existing analysis is returned: a retry never inserts a
      duplicate row and never disturbs stored reviewer decisions.
    - Inputs changed (evidence revised/reviewed/imported) -> previous results
      were already marked stale; the fresh run creates a NEW analysis and
      carries the faculty reviewer history (outcome-mapping decisions,
      prerequisite assessments/aspect links) forward by course pair.
    - Explicit single-pair selections and eq5 mode overrides always run
      fresh (they are different operations, not retries).
    """
    case = db.get(StudentCase, case_id)
    if not case:
        raise ValueError(f"Student case {case_id} not found")

    # Phase 1 pipeline integration: student applications carry source
    # records only. Materialize the target scope (idempotent; no-op when
    # target records already exist) BEFORE fingerprints are computed, so
    # the research pipeline is reachable for real student cases. This runs
    # only on this authorized POST path — never on a GET.
    from app.services.curriculum_pins import materialize_target_records

    materialize_target_records(db, case)
    db.flush()

    if eq5_mode_override is None:
        # Phase 1 guard: legacy/tampered stored settings must surface on
        # EVERY run — including an idempotent retry — instead of being
        # silently skipped by the reuse path. No fallback mode is applied.
        _stored_mode = _get_settings(db).get("equivalence_mode", "strict")
        if _stored_mode not in ("strict", "partial"):
            raise ValueError(
                f"Invalid eq5_mode '{_stored_mode}': must be 'strict' or "
                "'partial'. No fallback mode is applied."
            )

    is_plain_retry = source_record_id is None and target_record_id is None
    fingerprint = evidence_fingerprint(db, case)
    if is_plain_retry and eq5_mode_override is None:
        existing = (
            db.query(Analysis)
            .filter(
                Analysis.case_id == case.id,
                Analysis.evidence_fingerprint == fingerprint,
                Analysis.stale.is_(False),
            )
            .order_by(Analysis.id.desc())
            .first()
        )
        if existing is not None:
            # Phase 3: reuse only when the deterministic input fingerprint
            # (versions/syllabus/settings/policy) also matches when pinned.
            _reuse = True
            if getattr(existing, "input_fingerprint", None):
                try:
                    from app.services.analysis_state import analysis_input_fingerprint
                    from app.services.curriculum_pins import resolve_case_versions

                    _s_now, _t_now = resolve_case_versions(db, case)
                    _cur_input = analysis_input_fingerprint(
                        db,
                        case,
                        source_version_id=_s_now.id if _s_now else None,
                        target_version_id=_t_now.id if _t_now else None,
                        settings=_get_settings(db),
                        policy_rules=applicable_policy_rules(db, case),
                    )
                    _reuse = _cur_input == existing.input_fingerprint
                except Exception:
                    _reuse = False
            if _reuse:
                # Idempotent retry: identical inputs -> same stored analysis.
                return existing
            mark_analyses_stale(
                db, case.id, "analysis inputs changed (input fingerprint)"
            )
            db.commit()
        # Belt and braces: any other fresh result consumed different inputs.
        mark_analyses_stale(
            db, case.id, "analysis inputs changed (evidence fingerprint)"
        )
        db.commit()

    previous = latest_analysis(db, case.id)
    analysis = analyse_case(
        db,
        case,
        source_record_id=source_record_id,
        target_record_id=target_record_id,
        eq5_mode_override=eq5_mode_override,
    )
    if (
        previous is not None
        and previous.id != analysis.id
        and source_record_id is None
        and target_record_id is None
    ):
        carried = _carry_forward_review_history(db, previous, analysis)
        if any(carried.values()):
            _resync_carried_pairs(db, analysis)
            _record_retry_event(db, case, previous, analysis, carried)
        db.commit()
    return analysis


def _record_retry_event(
    db: Session,
    case: StudentCase,
    previous: Analysis,
    analysis: Analysis,
    carried: dict[str, int],
) -> None:
    """Append-only case history entry for a fresh analysis run (Phase 2)."""
    from app import auth as auth_lib

    auth_lib.record_event(
        db,
        case.id,
        "analysis_run",
        None,
        detail={
            "previous_analysis_id": previous.id,
            "analysis_id": analysis.id,
            "carried_forward": carried,
            "previous_stale": bool(previous.stale),
        },
    )


def _carry_forward_review_history(
    db: Session, previous: Analysis, analysis: Analysis
) -> dict[str, int]:
    """Copy faculty reviewer decisions onto the matching pairs of a new run.

    Matching is by (source_record_id, target_record_id) for pairs and by
    (target_outcome_id, source_outcome_id) for outcome mappings. Only rows
    with an explicit reviewer decision are copied; automatic suggestions are
    recomputed fresh as usual. Nothing is ever deleted from ``previous`` —
    its history stays intact.
    """
    counts = {"mappings": 0, "prereq_assessments": 0, "prereq_aspect_links": 0}
    old_pairs = {
        (p.source_record_id, p.target_record_id): p for p in previous.pairs
    }
    for pair in analysis.pairs:
        old = old_pairs.get((pair.source_record_id, pair.target_record_id))
        if old is None:
            continue
        old_maps = {
            (m.target_outcome_id, m.source_outcome_id): m
            for m in old.outcome_mappings
        }
        for m in pair.outcome_mappings:
            om = old_maps.get((m.target_outcome_id, m.source_outcome_id))
            if om is None:
                continue
            has_decision = (
                om.resolved_for_calc
                or om.covered_flag is not None
                or bool(om.reviewer_notes)
            )
            if not has_decision:
                continue
            m.reviewer_notes = om.reviewer_notes
            m.covered_flag = om.covered_flag
            m.resolved_for_calc = om.resolved_for_calc
            if om.resolved_for_calc or om.covered_flag is not None:
                m.coverage_status = om.coverage_status
            counts["mappings"] += 1
        existing_criteria = {a.criterion for a in pair.prerequisite_assessments}
        for pa in old.prerequisite_assessments:
            if pa.criterion in existing_criteria:
                continue
            db.add(
                PrerequisiteAssessment(
                    pair_id=pair.id,
                    criterion=pa.criterion,
                    criterion_index=pa.criterion_index,
                    satisfied=pa.satisfied,
                    status=pa.status,
                    source_record_id=pa.source_record_id,
                    reviewer=pa.reviewer,
                    reviewed_at=pa.reviewed_at,
                    notes=pa.notes,
                    evidence_verified=pa.evidence_verified,
                    evidence_basis=pa.evidence_basis,
                )
            )
            counts["prereq_assessments"] += 1
        existing_links = {
            (a.criterion, a.aspect, a.source_record_id)
            for a in _aspect_links_of(db, pair)
        }
        for al in _aspect_links_of(db, old):
            key = (al.criterion, al.aspect, al.source_record_id)
            if key in existing_links:
                continue
            db.add(
                PrerequisiteAspectLink(
                    pair_id=pair.id,
                    criterion=al.criterion,
                    criterion_index=al.criterion_index,
                    aspect=al.aspect,
                    source_record_id=al.source_record_id,
                    decision=al.decision,
                    content_support=al.content_support,
                    content_terms=al.content_terms,
                    justification_note=al.justification_note,
                    evidence_verified=al.evidence_verified,
                    evidence_basis=al.evidence_basis,
                    record_verified=al.record_verified,
                    reviewer=al.reviewer,
                    reviewed_at=al.reviewed_at,
                    notes=al.notes,
                    history_json=al.history_json,
                )
            )
            counts["prereq_aspect_links"] += 1
    db.flush()
    return counts


def _aspect_links_of(db: Session, pair: AnalysisPair) -> list[PrerequisiteAspectLink]:
    return (
        db.query(PrerequisiteAspectLink)
        .filter(PrerequisiteAspectLink.pair_id == pair.id)
        .all()
    )


def _resync_carried_pairs(db: Session, analysis: Analysis) -> None:
    """Recompute coverage / Eq.5 for pairs that received carried decisions.

    Mirrors the resolve-endpoint sequence: pair-scoped coverage rebuild,
    Eq.5 re-score, headline sync and case-summary refresh.
    """
    settings = _get_settings(db)
    partial_policy = settings.get("partial_policy", "treat_as_not_covered")
    for pair in analysis.pairs:
        cov = compute_coverage_for_analysis(
            db, analysis, partial_policy, pair_id=pair.id
        )
        pair.coverage_json = json.dumps(cov)
        recompute_pair_after_review(db, analysis, pair)
    if analysis.pairs:
        if analysis.pairs[0].coverage_json:
            analysis.coverage_json = analysis.pairs[0].coverage_json
        from app.routers.analysis import _refresh_summary

        _refresh_summary(db, analysis)
    db.flush()


def analyse_case(
    db: Session,
    case: StudentCase,
    *,
    source_record_id: Optional[int] = None,
    target_record_id: Optional[int] = None,
    eq5_mode_override: Optional[str] = None,
) -> Analysis:
    """Multi-course analysis: every relevant candidate pair is evaluated.

    Candidates are generated from evidence tiers (existing mapping, same code,
    normalized title, semantic similarity) — never insertion order. A candidate
    is NOT an equivalence: ``pair_status == "evidence_supported"`` (and therefore
    "potential equivalence") requires a qualified Eq.5 result on a VERIFIED
    source record. Everything else stays explicitly insufficient-evidence.
    """
    # Phase 1: direct callers of analyse_case get the same canonical
    # target materialization as run_analysis (idempotent no-op when target
    # records already exist). Runs before syllabus linkage below so newly
    # materialized target versions receive linked syllabus evidence too.
    from app.services.curriculum_pins import materialize_target_records

    materialize_target_records(db, case)

    records = list(case.records)
    if not any(r.role == "source" for r in records) or not any(
        r.role == "target" for r in records
    ):
        raise ValueError("Case must have both a source and a target academic record")

    # Detailed-syllabus linkage (additive, idempotent): connect imported
    # Semester-3 syllabus text / COs / prerequisites to the analysis-facing
    # course versions BEFORE pairing and the equations consume them.
    # Semester 1-2 records have no detailed syllabus and stay structure-only.
    link_case_syllabus(db, case)

    settings = _get_settings(db)
    weights = settings["equivalence_weights"]
    mode = eq5_mode_override or settings.get("equivalence_mode", "strict")
    if mode not in ("strict", "partial"):
        # Client input is schema-validated; this guards legacy/tampered
        # settings state. No silent fallback to another mode is ever applied.
        raise ValueError(
            f"Invalid eq5_mode '{mode}': must be 'strict' or 'partial'. "
            "No fallback mode is applied."
        )
    coverage_threshold = float(settings.get("coverage_threshold", 0.75))
    partial_policy = settings.get("partial_policy", "treat_as_not_covered")
    bands = settings.get("decision_bands", {})

    # --- Policy (case-level gate; inherited by every pair) ---
    rules = applicable_policy_rules(db, case)
    ctx = build_policy_context(db, case, records)
    completed_codes = ctx["student_completed_codes"]
    policy = evaluate_rules(rules, ctx)

    # Phase 3: resolve explicit pins first (shared resolver), persist ids.
    from app.services.curriculum_pins import resolve_case_versions

    _resolved_src, _resolved_tgt = resolve_case_versions(db, case)

    def _lbl(v, fallback):
        if v is None:
            return fallback
        from app.services.curriculum_pins import _version_label

        return _version_label(v)

    analysis = Analysis(
        case_id=case.id,
        policy_status=policy["overall_status"],
        policy_detail_json=json.dumps(policy),
        is_illustrative_demo=case.is_illustrative_demo,
        status="awaiting_review",
        # Phase 2 reproducibility pins: the exact policy rule versions and
        # curriculum versions consumed by THIS run.
        policy_version=policy.get("policy_version"),
        source_curriculum_version=_lbl(_resolved_src, case.source_curriculum_version),
        target_curriculum_version=_lbl(_resolved_tgt, case.target_curriculum_version),
        source_curriculum_version_id=_resolved_src.id if _resolved_src else None,
        target_curriculum_version_id=_resolved_tgt.id if _resolved_tgt else None,
        evidence_fingerprint=evidence_fingerprint(db, case),
        stale=False,
    )
    db.add(analysis)
    db.flush()

    candidates = generate_candidate_plan(
        db,
        case,
        thresholds=settings.get("pairing_thresholds"),
        matching_thresholds=settings.get("matching_thresholds"),
        explicit_source_record_id=source_record_id,
        explicit_target_record_id=target_record_id,
    )
    candidate_rows = candidates["candidates"]
    exclusions = candidates["exclusions"]
    conflicts = candidates.get("conflicts") or {
        "many_to_one_targets": [],
        "one_to_many_sources": [],
    }

    # Type-inappropriate / weak-evidence pairs are persisted for transparency
    # only. No equation is evaluated for them and nothing is ever approved.
    for exc in exclusions:
        db.add(
            AnalysisPairExclusion(
                analysis_id=analysis.id,
                source_record_id=exc.get("source_record_id"),
                target_record_id=exc.get("target_record_id"),
                source_code=exc.get("source_code"),
                source_title=exc.get("source_title"),
                target_code=exc.get("target_code"),
                target_title=exc.get("target_title"),
                source_kind=exc.get("source_kind"),
                target_kind=exc.get("target_kind"),
                reason=exc.get("reason", "type_inappropriate"),
                bucket=exc.get("bucket", "rejected"),
                detail_json=json.dumps(
                    {
                        "would_be_tier": exc.get("would_be_tier"),
                        **{
                            k: v
                            for k, v in (exc.get("detail") or {}).items()
                            if k != "note"
                        },
                        "note": (exc.get("detail") or {}).get("note"),
                    }
                ),
            )
        )
    db.flush()

    pair_rows: list[dict[str, Any]] = []
    headline: Optional[AnalysisPair] = None
    aggregate_cache: dict[str, dict[str, Any]] = {}
    for cand in candidate_rows:
        src_rec = cand["source_record"]
        tgt_rec = cand["target_record"]
        pair = AnalysisPair(
            analysis_id=analysis.id,
            source_record_id=src_rec.id,
            target_record_id=tgt_rec.id,
            source_code=cand["source"]["code"],
            source_title=cand["source"]["title"],
            target_code=cand["target"]["code"],
            target_title=cand["target"]["title"],
            source_credits=cand["source"]["credits"],
            target_credits=cand["target"]["credits"],
            source_verified=bool(src_rec.verified),
            target_verified=bool(tgt_rec.verified),
            tier=cand["tier"],
            candidate_scores_json=json.dumps(cand["candidate_scores"]),
            signals_json=json.dumps(cand["signals"]),
            requires_faculty_review=True,
            auto_approved=False,
        )
        db.add(pair)
        db.flush()

        # A curriculum-restructuring candidate evaluates the whole previous
        # course GROUP against the combined target course (aggregated inputs);
        # the seven equations themselves are unchanged.
        aggregate = None
        group = cand.get("restructuring_group")
        if group is not None:
            key = group["group_key"]
            if key not in aggregate_cache:
                group_records = [
                    db.get(AcademicRecord, rid) for rid in group["source_record_ids"]
                ]
                group_records = [r for r in group_records if r is not None]
                aggregate_cache[key] = _aggregate_source(db, group_records)
            aggregate = aggregate_cache[key]

        pair_rows.append(
            _analyse_pair(
                db,
                analysis=analysis,
                pair=pair,
                src_rec=src_rec,
                tgt_rec=tgt_rec,
                policy=policy,
                completed_codes=completed_codes,
                coverage_threshold=coverage_threshold,
                partial_policy=partial_policy,
                bands=bands,
                weights=weights,
                mode=mode,
                source_aggregate=aggregate,
            )
        )
        if headline is None:
            headline = pair

    if headline is not None:
        analysis.source_record_id = headline.source_record_id
        analysis.target_record_id = headline.target_record_id
        analysis.workload_json = headline.workload_json
        analysis.semantic_json = headline.semantic_json
        analysis.coverage_json = headline.coverage_json
        analysis.equivalence_json = headline.equivalence_json
        analysis.recommendation_category = headline.recommendation_category
        analysis.recommendation_rationale = headline.recommendation_rationale
        sem = _loads(headline.semantic_json) or {}
        analysis.active_semantic_method = sem.get("method")
        # Eq.6 requirements live on the target course versions of THIS
        # analysis's pairs — compute gaps across all of them (falling back
        # to the headline target when pairs are not resolvable).
        target_versions = _pair_target_versions(db, analysis)
        if not target_versions:
            tgt_rec = db.get(AcademicRecord, headline.target_record_id)
            tgt_v = (
                db.get(CourseVersion, tgt_rec.course_version_id)
                if tgt_rec is not None
                else None
            )
            if tgt_v is not None:
                target_versions = [tgt_v]
        if target_versions:
            compute_and_store_gaps(
                db,
                case,
                analysis,
                target_versions,
                _loads(headline.coverage_json) or {},
                scale_max=float(settings.get("proficiency_scale_max", 4) or 4),
            )
    else:
        analysis.recommendation_category = "insufficient_evidence"
        analysis.recommendation_rationale = (
            "No candidate source-target pairs were generated from the available "
            "evidence. Faculty review required; no equivalence is implied."
        )
        analysis.active_semantic_method = model_status()["semantic_method"]

    record_meta = _record_meta(db, records)
    analysis.summary_json = json.dumps(
        build_analysis_summary(
            pair_rows,
            {r.id for r in records if r.role == "source"},
            {r.id for r in records if r.role == "target"},
            exclusions=[
                {
                    "bucket": e.bucket,
                    "source_record_id": e.source_record_id,
                    "target_record_id": e.target_record_id,
                    "source_code": e.source_code,
                    "source_title": e.source_title,
                    "target_code": e.target_code,
                    "target_title": e.target_title,
                    "source_kind": e.source_kind,
                    "target_kind": e.target_kind,
                    "reason": e.reason,
                    "detail": _loads(e.detail_json) or {},
                }
                for e in analysis.exclusions
            ],
            record_meta=record_meta,
            conflicts=conflicts,
        )
    )
    # Phase 3: pin settings + deterministic input fingerprints for THIS run.
    # Historical runs/decisions are never rewritten by later config changes;
    # a mismatch simply makes this stored run stale/unavailable downstream.
    try:
        from app.services.analysis_state import (
            analysis_input_fingerprint,
            settings_fingerprint,
        )

        analysis.settings_fingerprint = settings_fingerprint(settings)
        analysis.input_fingerprint = analysis_input_fingerprint(
            db,
            case,
            source_version_id=_resolved_src.id if _resolved_src else None,
            target_version_id=_resolved_tgt.id if _resolved_tgt else None,
            settings=settings,
            policy_rules=rules,
        )
    except Exception:
        # Fingerprinting must never break a completed analysis run; the
        # Phase 2B component pins on the row still govern staleness.
        pass
    # Application status and analysis status are SEPARATE (Phase 2): running
    # an analysis never rewrites the application lifecycle
    # (draft/submitted/action_required). Only legacy analysis-era case
    # statuses are advanced to "analysed".
    if case.status in (None, "", "open", "analysed", "awaiting_review"):
        case.status = "analysed"
    db.commit()
    db.refresh(analysis)
    return analysis


def _compute_evolution_evidence(
    db: Session,
    src_v: CourseVersion,
    tgt_v: CourseVersion,
    source_aggregate: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Compute curriculum evolution evidence for a pair.

    Returns:
      - None: same curriculum version (column stays null)
      - dict with "skipped_reason": evidence skipped (no_offering_linkage,
        cross_university, insufficient_data, aggregate_source, computation_error)
      - dict with full evolution payload including provenance and fingerprint
    """
    # Restructuring/aggregate pairs: synthetic source has no real version IDs
    if source_aggregate is not None:
        return {"skipped_reason": "aggregate_source"}

    # Both sides must have curriculum_offering_id to resolve to CurriculumCourse
    src_off_id = getattr(src_v, "curriculum_offering_id", None)
    tgt_off_id = getattr(tgt_v, "curriculum_offering_id", None)
    if not src_off_id or not tgt_off_id:
        return {"skipped_reason": "no_offering_linkage"}

    src_offering = db.get(CurriculumCourse, src_off_id)
    tgt_offering = db.get(CurriculumCourse, tgt_off_id)
    if not src_offering or not tgt_offering:
        return {"skipped_reason": "no_offering_linkage"}

    # Same curriculum version: no evolution evidence (column stays null)
    if src_offering.curriculum_version_id == tgt_offering.curriculum_version_id:
        return None

    # Cross-university check (pilot scope: same-university only)
    src_version = db.get(CurriculumVersion, src_offering.curriculum_version_id)
    tgt_version = db.get(CurriculumVersion, tgt_offering.curriculum_version_id)
    if not src_version or not tgt_version:
        return {"skipped_reason": "no_offering_linkage"}

    src_uni_id = src_version.programme.university_id if src_version.programme else None
    tgt_uni_id = tgt_version.programme.university_id if tgt_version.programme else None
    if src_uni_id and tgt_uni_id and src_uni_id != tgt_uni_id:
        return {"skipped_reason": "cross_university"}

    # Insufficient data check: both sides have no syllabus text and no outcomes
    src_has_content = (src_v.syllabus_text and src_v.syllabus_text.strip()) or (src_v.outcomes and len(src_v.outcomes) > 0)
    tgt_has_content = (tgt_v.syllabus_text and tgt_v.syllabus_text.strip()) or (tgt_v.outcomes and len(tgt_v.outcomes) > 0)
    if not src_has_content and not tgt_has_content:
        return {"skipped_reason": "insufficient_data"}

    # Build source/target dicts for compare_versions (reuse vd/od pattern)
    def _vd(v: CourseVersion) -> dict[str, Any]:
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

    def _od(v: CourseVersion) -> list[dict[str, Any]]:
        return [
            {
                "outcome_code": o.outcome_code,
                "description": o.description,
                "bloom_level": o.bloom_level,
                "importance_weight": o.importance_weight,
            }
            for o in v.outcomes
        ]

    # Resolve authority class for each side
    def _authority_class(offering: CurriculumCourse, version: CurriculumVersion) -> Optional[str]:
        # Sem 3: SyllabusCourse with authority_class
        syllabus_course = (
            db.query(SyllabusCourse)
            .filter(SyllabusCourse.curriculum_version_id == version.id)
            .filter(SyllabusCourse.course_code == offering.course_code)
            .first()
        )
        if syllabus_course and syllabus_course.authority_class:
            # Normalize known variants using existing helper
            from app.services.detailed_syllabus import _authority_family
            ac = syllabus_course.authority_class
            fam = _authority_family(ac)
            if fam == "provisional":
                return "reconstructed_provisional"
            if fam == "official":
                return "university_provided"
            return ac
        # Sem 1-2 or no syllabus link: CurriculumSource authority_class
        # Query CurriculumSource explicitly by curriculum_version_id
        src = (
            db.query(CurriculumSource)
            .filter(CurriculumSource.curriculum_version_id == version.id)
            .first()
        )
        if src and src.authority_class:
            return src.authority_class
        return "unknown"

    try:
        evo = compare_versions(_vd(src_v), _vd(tgt_v), _od(src_v), _od(tgt_v))

        # Build provenance and stable IDs
        from app.services.analysis_state import _hash_json

        src_prov = {
            "course_version_id": src_v.id,
            "curriculum_offering_id": src_off_id,
            "curriculum_version_id": src_offering.curriculum_version_id,
            "version_label": src_v.version_label,
            "authority_class": _authority_class(src_offering, src_version),
            "source_document": getattr(src_v, "source_document", None),
            "source_page": getattr(src_v, "source_page", None),
        }
        tgt_prov = {
            "course_version_id": tgt_v.id,
            "curriculum_offering_id": tgt_off_id,
            "curriculum_version_id": tgt_offering.curriculum_version_id,
            "version_label": tgt_v.version_label,
            "authority_class": _authority_class(tgt_offering, tgt_version),
            "source_document": getattr(tgt_v, "source_document", None),
            "source_page": getattr(tgt_v, "source_page", None),
        }

        # Evidence fingerprint over the full payload
        evidence_fp = _hash_json({
            "source": src_prov,
            "target": tgt_prov,
            "evolution": evo,
        })

        # Semantic method from the engine's model status
        from app.engines.semantic_engine import model_status
        sem_method = model_status()["semantic_method"]

        return {
            "evidence_fingerprint": evidence_fp,
            "computed_at_run": True,
            "source": src_prov,
            "target": tgt_prov,
            "semantic_method": sem_method,
            "evolution": evo,
        }
    except Exception as exc:  # noqa: BLE001
        return {"skipped_reason": "computation_error", "detail": str(exc)}


def _analyse_pair(
    db: Session,
    *,
    analysis: Analysis,
    pair: AnalysisPair,
    src_rec: AcademicRecord,
    tgt_rec: AcademicRecord,
    policy: dict[str, Any],
    completed_codes: list[str],
    coverage_threshold: float,
    partial_policy: str,
    bands: dict[str, Any],
    weights: dict[str, float],
    mode: str,
    source_aggregate: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Evaluate one candidate pair; writes pair-scoped mappings and JSON blobs.

    ``source_aggregate`` is used for curriculum-restructuring candidates: the
    previous course group is aggregated into one source side (same equations,
    aggregated inputs). Nothing here approves credit.
    """
    row: dict[str, Any] = {
        "pair_id": pair.id,
        "source_record_id": src_rec.id,
        "source_code": pair.source_code,
        "source_title": pair.source_title,
        "target_record_id": tgt_rec.id,
        "target_code": pair.target_code,
        "target_title": pair.target_title,
        "tier": pair.tier,
        "eq5_status": None,
        "eq5_score": None,
        "recommendation_category": None,
        "pair_status": "insufficient_evidence",
        "requires_faculty_review": True,
        "auto_approved": False,
    }

    src_v = db.get(CourseVersion, src_rec.course_version_id)
    tgt_v = db.get(CourseVersion, tgt_rec.course_version_id)
    if not src_v or not tgt_v:
        pair.pair_status = "insufficient_evidence"
        pair.insufficient_reason = "Linked course version missing for one side of the pair."
        db.flush()
        return row

    # --- Phase 4: Curriculum evolution evidence (advisory only) ---
    evo_evidence = _compute_evolution_evidence(db, src_v, tgt_v, source_aggregate)
    if evo_evidence is not None:
        pair.evolution_json = json.dumps(evo_evidence)
    # else: same curriculum version -> column stays null

    # --- Workload (Eq.1) ---
    if source_aggregate:
        src_version = source_aggregate["version_dict"]
    else:
        src_version = _version_dict(src_v)
    workload = compute_workload_compatibility(src_version, _version_dict(tgt_v))

    # --- Semantic (Eq.2) ---
    src_semantic_text = (
        source_aggregate["semantic_text"] if source_aggregate else _semantic_text(src_v)
    )
    semantic = compare_texts(src_semantic_text, _semantic_text(tgt_v))

    # --- Outcomes (Eq.3/4) ---
    if source_aggregate:
        src_outcomes = list(source_aggregate["outcomes"])
    else:
        src_outcomes = [
            {
                "id": o.id,
                "outcome_code": o.outcome_code,
                "description": o.description,
                "bloom_level": o.bloom_level,
                "importance_weight": o.importance_weight,
            }
            for o in src_v.outcomes
        ]
    tgt_outcomes = [
        {
            "id": o.id,
            "outcome_code": o.outcome_code,
            "description": o.description,
            "bloom_level": o.bloom_level,
            "importance_weight": o.importance_weight,
        }
        for o in tgt_v.outcomes
    ]

    # Mappings are per TARGET outcome: whenever target outcomes exist, every
    # one of them gets a row — with no comparable source evidence the row is
    # UNRESOLVED (never silently "not covered"). An automatic threshold match
    # is an AI *suggestion* only (similarity + evidence): covered_flag stays
    # NULL and the row is pending_faculty_adjudication, so Eq. 3 returns
    # INSUFFICIENT_EVIDENCE until a faculty reviewer explicitly resolves
    # every row. Only reviewer decisions write covered/not-covered.
    auto_matches = (
        learning_outcome_engine.match_outcomes(
            src_outcomes, tgt_outcomes, coverage_threshold
        )
        if tgt_outcomes
        else []
    )
    for m in auto_matches:
        t = m["target_outcome"]
        if m["auto_covered"] is None:
            status = "unresolved_no_source_evidence"
            evidence = m["evidence"]
        else:
            status = "pending_faculty_adjudication"
            evidence = (
                m["evidence"]
                + " | Suggestion only — NOT adjudicated: covered_flag stays "
                "NULL until an explicit faculty reviewer decision (Eq. 3 "
                "remains insufficient_evidence)."
            )
        db.add(
            OutcomeMapping(
                analysis_id=analysis.id,
                pair_id=pair.id,  # pair-scoped: mappings never leak across pairs
                target_outcome_id=t["id"],
                source_outcome_id=m["source_outcome_id"],
                similarity=m["similarity"],
                coverage_status=status,
                resolved_for_calc=False,
                covered_flag=None,
                evidence=evidence,
                importance_weight=t.get("importance_weight"),
            )
        )
    db.flush()

    coverage_result = compute_coverage_for_analysis(
        db, analysis, partial_policy, pair_id=pair.id
    )

    # --- Cognitive ---
    cog = learning_outcome_engine.cognitive_from_outcomes(src_outcomes, auto_matches)

    # --- Prerequisites ---
    src_prereq_text = (
        source_aggregate["prerequisites_text"] if source_aggregate else src_v.prerequisites_text
    )
    pre = prerequisite_compatibility(
        src_prereq_text,
        tgt_v.prerequisites_text,
        completed_codes,
        target_prerequisite_status=getattr(tgt_v, "prerequisite_status", None) or "unknown",
    )
    # Evidence-linked prerequisite workflow: documented TOPIC-based
    # prerequisites cannot be concluded by literal course-code matching (a
    # failed code match is never a non-satisfaction verdict). S_pre stays
    # INCOMPLETE with per-criterion requirements until a reviewer stores
    # evidence-linked decisions; suggested candidates are advisory only.
    tgt_criteria = parse_prerequisite_criteria(tgt_v.prerequisites_text)
    tgt_pre_status = getattr(tgt_v, "prerequisite_status", None) or "unknown"
    if tgt_pre_status == "listed" and is_topic_based_criteria(tgt_criteria):
        pre = prerequisite_evidence_detail(
            tgt_v.prerequisites_text,
            tgt_pre_status,
            [],
            propose_prerequisite_candidates(
                tgt_criteria, source_course_evidence(db, analysis.case_id)
            ),
        )
    elif tgt_pre_status == "listed" and tgt_criteria:
        pre = {**pre, "workflow": "literal_codes"}

    # --- Eq.5 ---
    s_sem = semantic.get("bounded_score") if semantic.get("status") == "ok" else None
    s_lo = (
        coverage_result["equation3"]["value"]
        if coverage_result.get("status") == "ok" and coverage_result.get("equation3")
        else None
    )
    s_cog = cog.get("value") if cog.get("status") == "ok" else None
    s_work = workload.get("value") if workload.get("status") == "ok" else None
    s_pre = pre.get("value") if pre.get("status") == "ok" else None
    eq5_pack = build_equivalence(s_sem, s_lo, s_cog, s_work, s_pre, weights, mode)

    category, rationale = decide_recommendation(
        policy["overall_status"], eq5_pack["equation5"], coverage_result, bands
    )
    override_note = similarity_gate_override_check(
        policy["overall_status"], eq5_pack["equation5"].get("value")
    )
    if override_note:
        rationale = (rationale or "") + " " + override_note

    eq5 = eq5_pack["equation5"]
    eq5_status = eq5.get("status")
    eq5_score = eq5.get("value")

    # Verified/pass evidence gate — evaluated once here, stored inside
    # equivalence_json.evidence_gate so a later reviewer-triggered recompute
    # re-checks the SAME gate instead of guessing (never auto-approves).
    source_verified = (
        bool(source_aggregate["verified"]) if source_aggregate else bool(src_rec.verified)
    )
    if source_aggregate is not None:
        source_passed = bool(source_aggregate.get("passed"))
        pass_basis = "group source records"
    else:
        source_passed, pass_basis = verified_pass_state(src_rec, src_v, src_rec.evidence)
    evidence_gate = {
        "source_verified": source_verified,
        "source_passed": source_passed,
        "pass_basis": pass_basis,
    }

    pair.workload_json = json.dumps(workload)
    pair.semantic_json = json.dumps(semantic)
    pair.coverage_json = json.dumps(coverage_result)
    pair.equivalence_json = json.dumps(
        {
            **eq5_pack,
            "S_cog_detail": cog,
            "S_pre_detail": pre,
            "evidence_gate": evidence_gate,
        }
    )
    pair.recommendation_category = category
    pair.recommendation_rationale = rationale
    pair.eq5_status = eq5_status
    pair.eq5_score = eq5_score

    if not source_verified:
        # Unverified transcripts must never silently drive equivalence results.
        pair.pair_status = "insufficient_evidence"
        pair.insufficient_reason = (
            "Source record is unverified; Eq.5 output is retained for transparency "
            "but the pair cannot be counted as a potential equivalence."
        )
    elif not source_passed:
        # D2: failed / ungraded / evidence-free prior learning is not completed
        # learning, so it can never become an evidence-supported equivalence.
        pair.pair_status = "insufficient_evidence"
        pair.insufficient_reason = (
            f"Source course has no verified pass evidence ({pass_basis}); "
            "failed or unproven prior learning cannot support a potential "
            "equivalence."
        )
    elif eq5_status == "ok" and eq5_score is not None:
        pair.pair_status = "evidence_supported"
        pair.insufficient_reason = None
    else:
        missing = (eq5.get("inputs") or {}).get("missing_components")
        pair.pair_status = "insufficient_evidence"
        pair.insufficient_reason = (
            "Eq.5 did not produce a qualified score"
            + (f" (missing components: {missing})" if missing else "")
            + "."
        )
    db.flush()

    row.update(
        {
            "eq5_status": pair.eq5_status,
            "eq5_score": pair.eq5_score,
            "recommendation_category": pair.recommendation_category,
            "pair_status": pair.pair_status,
        }
    )
    return row



def compute_coverage_for_analysis(
    db: Session,
    analysis: Analysis,
    partial_policy: str,
    pair_id: Optional[int] = None,
) -> dict[str, Any]:
    q = db.query(OutcomeMapping).filter(OutcomeMapping.analysis_id == analysis.id)
    if pair_id is not None:
        q = q.filter(OutcomeMapping.pair_id == pair_id)
    mappings = []
    for m in q.all():
        t = db.get(LearningOutcome, m.target_outcome_id)
        mappings.append(
            {
                "target_outcome_id": m.target_outcome_id,
                "target_outcome": {
                    "id": t.id if t else None,
                    "bloom_level": t.bloom_level if t else None,
                },
                "source_outcome_id": m.source_outcome_id,
                "similarity": m.similarity,
                "covered_flag": m.covered_flag,
                "coverage_status": m.coverage_status,
                "importance_weight": m.importance_weight,
            }
        )
    return learning_outcome_engine.compute_coverage_from_mappings(mappings, partial_policy)


def recompute_pair_after_review(
    db: Session, analysis: Analysis, pair: AnalysisPair
) -> None:
    """D13: keep Eq.5 and the recommendation consistent with fresh coverage.

    Called after a reviewer outcome-mapping decision (or a coverage
    recompute) has rewritten ``pair.coverage_json``. Rebuilds the Eq.5 inputs
    that depend on coverage, re-scores Eq.5 with the stored workload,
    semantic, cognitive and prerequisite components, re-runs the decision
    bands, re-evaluates the stored verified/pass evidence gate against the
    fresh Eq.5 result (a reviewer-adjudicated pair may become
    evidence_supported only when that run-time gate holds; a failing gate can
    never be promoted), and syncs the analysis-level headline fields when this
    pair is the headline. No credit is approved here — auto_approved stays
    False and faculty credit approval remains a separate decision.
    """
    settings = _get_settings(db)
    weights = settings["equivalence_weights"]
    mode = settings.get("equivalence_mode", "strict")
    bands = settings.get("decision_bands", {})
    if mode not in ("strict", "partial"):
        mode = "strict"

    cov = _loads(pair.coverage_json) or {}
    prev = _loads(pair.equivalence_json) or {}
    sem = _loads(pair.semantic_json) or {}
    work = _loads(pair.workload_json) or {}

    s_sem = sem.get("bounded_score") if sem.get("status") == "ok" else None
    s_lo = (
        cov["equation3"]["value"]
        if cov.get("status") == "ok" and cov.get("equation3")
        else None
    )
    s_work = work.get("value") if work.get("status") == "ok" else None
    cog = prev.get("S_cog_detail") or {}
    pre = prev.get("S_pre_detail") or {}
    # Evidence-linked prerequisite workflow: when reviewer assessments exist
    # for this pair, S_pre is rebuilt from them with the existing prerequisite
    # formula (satisfied / total) and re-propagated into Eq.5 — strict mode
    # keeps INCOMPLETE whenever any criterion is non-final.
    _prereq_rows = (
        db.query(PrerequisiteAssessment)
        .filter(PrerequisiteAssessment.pair_id == pair.id)
        .all()
    )
    _aspect_links = (
        db.query(PrerequisiteAspectLink)
        .filter(PrerequisiteAspectLink.pair_id == pair.id)
        .all()
    )
    if _prereq_rows or _aspect_links:
        pre = pair_prerequisite_detail(db, pair)["S_pre"]
    s_cog = cog.get("value") if cog.get("status") == "ok" else None
    s_pre = pre.get("value") if pre.get("status") == "ok" else None

    eq5_pack = build_equivalence(s_sem, s_lo, s_cog, s_work, s_pre, weights, mode)
    eq5 = eq5_pack["equation5"]

    policy_status = "insufficient_information"
    detail = _loads(analysis.policy_detail_json)
    if isinstance(detail, dict) and detail.get("overall_status"):
        policy_status = detail["overall_status"]
    category, rationale = decide_recommendation(policy_status, eq5, cov, bands)
    override_note = similarity_gate_override_check(policy_status, eq5.get("value"))
    if override_note:
        rationale = (rationale or "") + " " + override_note

    # Preserve the run-time verified/pass evidence gate across the rewrite
    # (older rows without a stored gate fall back to the single record).
    gate = prev.get("evidence_gate")
    if not isinstance(gate, dict):
        gate = {}
    if "source_verified" not in gate and pair.source_record_id:
        src_gate_rec = db.get(AcademicRecord, pair.source_record_id)
        if src_gate_rec is not None:
            src_gate_v = db.get(CourseVersion, src_gate_rec.course_version_id)
            if src_gate_v is not None:
                fb_passed, fb_basis = verified_pass_state(
                    src_gate_rec, src_gate_v, src_gate_rec.evidence
                )
            else:
                fb_passed, fb_basis = False, "linked course version missing"
            gate = {
                "source_verified": bool(src_gate_rec.verified),
                "source_passed": bool(fb_passed),
                "pass_basis": fb_basis,
            }

    pair.equivalence_json = json.dumps(
        {
            **eq5_pack,
            "S_cog_detail": cog,
            "S_pre_detail": pre,
            "evidence_gate": gate,
        }
    )
    pair.eq5_status = eq5.get("status")
    pair.eq5_score = eq5.get("value")
    pair.recommendation_category = category
    pair.recommendation_rationale = rationale

    # Re-evaluate the verified/pass evidence gate against the FRESH Eq.5
    # result: reviewer decisions may now qualify Eq.5, so a pair whose stored
    # gate (verified source + pass evidence) holds becomes
    # evidence_supported; a pair failing the gate can never be promoted, and
    # a previously qualified pair that lost Eq.5 is demoted. This approves no
    # credit: auto_approved stays False and faculty credit approval remains a
    # separate decision.
    gate_verified = bool(gate.get("source_verified"))
    gate_passed = bool(gate.get("source_passed"))
    gate_basis_text = gate.get("pass_basis") or "stored evidence gate"
    if not gate_verified:
        pair.pair_status = "insufficient_evidence"
        pair.insufficient_reason = (
            "Source record is unverified; Eq.5 output is retained for transparency "
            "but the pair cannot be counted as a potential equivalence."
        )
    elif not gate_passed:
        pair.pair_status = "insufficient_evidence"
        pair.insufficient_reason = (
            f"Source course has no verified pass evidence ({gate_basis_text}); "
            "failed or unproven prior learning cannot support a potential "
            "equivalence."
        )
    elif pair.eq5_status == "ok" and pair.eq5_score is not None:
        pair.pair_status = "evidence_supported"
        pair.insufficient_reason = None
    else:
        missing_components = (eq5.get("inputs") or {}).get("missing_components")
        pair.pair_status = "insufficient_evidence"
        pair.insufficient_reason = (
            "Eq.5 did not produce a qualified score"
            + (
                f" (missing components: {missing_components})"
                if missing_components
                else ""
            )
            + "."
        )
    db.flush()

    if analysis.pairs and analysis.pairs[0].id == pair.id:
        analysis.coverage_json = pair.coverage_json
        analysis.equivalence_json = pair.equivalence_json
        analysis.workload_json = pair.workload_json
        analysis.semantic_json = pair.semantic_json
        analysis.recommendation_category = pair.recommendation_category
        analysis.recommendation_rationale = pair.recommendation_rationale
    db.flush()


def _assess_row_dict(db: Session, row: PrerequisiteAssessment) -> dict[str, Any]:
    """JSON-safe assessment row enriched with the linked source-course identity."""
    code = None
    title = None
    if row.source_record_id:
        rec = db.get(AcademicRecord, row.source_record_id)
        if rec is not None:
            cv = db.get(CourseVersion, rec.course_version_id)
            if cv is not None:
                course = getattr(cv, "course", None)
                code = getattr(course, "course_code", None)
                title = cv.title or getattr(course, "title", None)
    return {
        "criterion": row.criterion,
        "criterion_index": row.criterion_index,
        "status": row.status,
        "satisfied": bool(row.satisfied),
        "source_record_id": row.source_record_id,
        "source_course_code": code,
        "source_course_title": title,
        "reviewer": row.reviewer,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "notes": row.notes,
        "evidence_verified": row.evidence_verified,
        "evidence_basis": row.evidence_basis,
    }


def _aspect_rows_for_pair(
    db: Session,
    pair: AnalysisPair,
    criteria: list[str],
    decided_criteria: Optional[set[str]] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Per-criterion aspect rows with their reviewer decisions and links.

    Rows are returned for EVERY compound criterion (so the reviewer sees and
    can decide each aspect even before any link exists) and for any criterion
    that already carries aspect links. A criterion with an existing
    criterion-level decision keeps that decision untouched (no aspect rows
    unless the reviewer already used the aspect workflow for it).
    """
    links = (
        db.query(PrerequisiteAspectLink)
        .filter(PrerequisiteAspectLink.pair_id == pair.id)
        .order_by(PrerequisiteAspectLink.id)
        .all()
    )
    decided = {c.casefold() for c in (decided_criteria or set())}
    by_crit: dict[str, list[dict[str, Any]]] = {}
    for crit in criteria:
        crit_links = [ln for ln in links if ln.criterion.casefold() == crit.casefold()]
        crit_aspects = criterion_aspects(crit)
        if not crit_links:
            # No aspect workflow yet: only compound criteria expose aspect
            # rows; a single criterion keeps its criterion-level row as is.
            if len(crit_aspects) <= 1 or crit.casefold() in decided:
                continue
        aspect_names: list[str] = []
        for name in crit_aspects:
            if name not in aspect_names:
                aspect_names.append(name)
        for ln in crit_links:
            if ln.aspect not in aspect_names:
                aspect_names.append(ln.aspect)
        rows: list[dict[str, Any]] = []
        for aspect in aspect_names:
            a_links = [ln for ln in crit_links if ln.aspect == aspect]
            row_links: list[dict[str, Any]] = []
            for ln in a_links:
                code = title = None
                if ln.source_record_id:
                    rec = db.get(AcademicRecord, ln.source_record_id)
                    if rec is not None:
                        cv = db.get(CourseVersion, rec.course_version_id)
                        if cv is not None:
                            course = getattr(cv, "course", None)
                            code = getattr(course, "course_code", None)
                            title = cv.title or getattr(course, "title", None)
                row_links.append(
                    {
                        "id": ln.id,
                        "source_record_id": ln.source_record_id,
                        "source_course_code": code,
                        "source_course_title": title,
                        "decision": ln.decision,
                        "content_support": ln.content_support,
                        "content_terms": ln.content_terms,
                        "justification_note": ln.justification_note,
                        "evidence_verified": bool(ln.evidence_verified),
                        "evidence_basis": ln.evidence_basis,
                        "record_verified": bool(ln.record_verified),
                        "reviewer": ln.reviewer,
                        "reviewed_at": ln.reviewed_at.isoformat() if ln.reviewed_at else None,
                        "notes": ln.notes,
                    }
                )
            decisions = {ln["decision"] for ln in row_links}
            supported = [ln for ln in row_links if ln["decision"] == "supported"]
            qualified = [ln for ln in supported if ln["evidence_verified"]]
            if qualified:
                status = "matched"
            elif supported or "provisional" in decisions:
                status = "provisional"
            elif decisions == {"unsupported"}:
                status = "unsupported"
            elif len(decisions) > 1:
                status = "ambiguous"
            else:
                status = "missing"
            rows.append(
                {
                    "aspect": aspect,
                    "status": status,
                    "links": row_links,
                    "explanation": _aspect_explanation(status, row_links),
                }
            )
        by_crit[crit] = rows
    return by_crit


def _aspect_explanation(status: str, links: list[dict[str, Any]]) -> str:
    if status == "matched":
        return (
            "Reviewer linked verified source evidence that covers this aspect "
            f"({links[0].get('source_course_code')}; "
            f"{links[0].get('evidence_basis') or 'verified pass evidence'})."
        )
    if status == "provisional":
        return (
            "Reviewer linked evidence for this aspect, but it is not independently "
            "verified (record verification and printed pass evidence are still required)."
        )
    if status == "unsupported":
        return "Reviewer found no supporting evidence for this aspect."
    if status == "ambiguous":
        return "Conflicting reviewer decisions for this aspect — one decision is required."
    return "No reviewer decision with linked evidence for this aspect yet."


def assess_prerequisite_aspect(
    db: Session,
    pair: AnalysisPair,
    *,
    criterion: str,
    aspect: str,
    source_record_id: Optional[int],
    decision: str,
    reviewer: str,
    justification_note: Optional[str] = None,
    notes: Optional[str] = None,
) -> dict[str, Any]:
    """Store ONE reviewer decision for ONE aspect of ONE prerequisite criterion.

    Guard rails (never bypassed):
    - the criterion must be a documented prerequisite of the target course and
      the aspect must be one of its documented aspects (compound criteria are
      split on ' and ');
    - the linked record must be a SOURCE record of this case;
    - the EXISTING verified-pass gate is evaluated, never fabricated: a
      supported aspect with unverified evidence stays provisional;
    - content coverage must come from the stored course content, or the
      reviewer must justify the link explicitly (name similarity, a passing
      grade or a reviewer label alone are never coverage proof).
    """
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise ValueError("A reviewer name is required.")
    if decision not in ("supported", "provisional", "unsupported"):
        raise ValueError("decision must be supported, provisional or unsupported.")
    analysis = db.get(Analysis, pair.analysis_id)
    case_id = analysis.case_id if analysis is not None else None
    tgt_rec = (
        db.get(AcademicRecord, pair.target_record_id) if pair.target_record_id else None
    )
    tgt_v = (
        db.get(CourseVersion, tgt_rec.course_version_id) if tgt_rec is not None else None
    )
    criteria = parse_prerequisite_criteria(tgt_v.prerequisites_text if tgt_v else None)
    match = next((c for c in criteria if c.casefold() == (criterion or "").strip().casefold()), None)
    if match is None:
        raise ValueError(
            f"'{criterion}' is not a documented prerequisite criterion of the target course."
        )
    aspect_names = criterion_aspects(match)
    aspect_match = next(
        (a for a in aspect_names if a.casefold() == (aspect or "").strip().casefold()), None
    )
    if aspect_match is None:
        raise ValueError(
            f"'{aspect}' is not an aspect of '{match}'. Documented aspects: "
            + ", ".join(f"'{a}'" for a in aspect_names)
        )

    src_courses = source_course_evidence(db, case_id) if case_id is not None else []
    src_map = {sc["record_id"]: sc for sc in src_courses}
    if source_record_id is None or source_record_id not in src_map:
        raise ValueError(
            "source_record_id must be a SOURCE record of this case with stored evidence."
        )
    sc = src_map[source_record_id]
    support = aspect_content_support(aspect_match, sc)
    if support["support"] != "stored_content" and not (justification_note or "").strip():
        raise ValueError(
            "The stored course content does not evidence this aspect — a reviewer "
            "justification note is required (title wording alone is not content proof)."
        )
    rec = db.get(AcademicRecord, source_record_id)
    cv = db.get(CourseVersion, rec.course_version_id) if rec is not None else None
    passed, basis = verified_pass_state(rec, cv, getattr(rec, "evidence", None))

    existing = (
        db.query(PrerequisiteAspectLink)
        .filter(
            PrerequisiteAspectLink.pair_id == pair.id,
            PrerequisiteAspectLink.criterion == match,
            PrerequisiteAspectLink.aspect == aspect_match,
            PrerequisiteAspectLink.source_record_id == source_record_id,
        )
        .first()
    )
    if (
        existing is not None
        and existing.decision == decision
        and (existing.justification_note or "") == (justification_note or "")
        and (existing.notes or "") == (notes or "")
    ):
        return {
            "status": "already_recorded",
            "criterion": match,
            "aspect": aspect_match,
            "source_record_id": source_record_id,
            "decision": existing.decision,
            "evidence_verified": bool(existing.evidence_verified),
            "detail": pair_prerequisite_detail(db, pair),
        }

    now = utcnow()
    content_terms = ", ".join(support["matched_terms"]) or None
    if existing is None:
        link = PrerequisiteAspectLink(
            pair_id=pair.id,
            criterion=match,
            criterion_index=criteria.index(match),
            aspect=aspect_match,
            source_record_id=source_record_id,
            decision=decision,
            content_support=support["support"],
            content_terms=content_terms,
            justification_note=justification_note,
            evidence_verified=bool(passed),
            evidence_basis=basis,
            record_verified=bool(rec.verified) if rec is not None else False,
            reviewer=reviewer,
            reviewed_at=now,
            notes=notes,
        )
        db.add(link)
    else:
        history = json.loads(existing.history_json or "[]")
        history.append(
            {
                "decision": existing.decision,
                "reviewer": existing.reviewer,
                "reviewed_at": existing.reviewed_at.isoformat()
                if existing.reviewed_at
                else None,
                "evidence_verified": bool(existing.evidence_verified),
                "content_support": existing.content_support,
                "justification_note": existing.justification_note,
                "notes": existing.notes,
            }
        )
        existing.decision = decision
        existing.content_support = support["support"]
        existing.content_terms = content_terms
        existing.justification_note = justification_note
        existing.evidence_verified = bool(passed)
        existing.evidence_basis = basis
        existing.record_verified = bool(rec.verified) if rec is not None else False
        existing.reviewer = reviewer
        existing.reviewed_at = now
        existing.notes = notes
        existing.history_json = json.dumps(history, ensure_ascii=False)
    db.flush()
    db.commit()

    pair = db.get(AnalysisPair, pair.id)
    analysis = db.get(Analysis, pair.analysis_id)
    if analysis is not None:
        recompute_pair_after_review(db, analysis, pair)
        db.commit()
    return {
        "status": "recorded",
        "criterion": match,
        "aspect": aspect_match,
        "source_record_id": source_record_id,
        "decision": decision,
        "content_support": support["support"],
        "evidence_verified": bool(passed),
        "evidence_basis": basis,
        "detail": pair_prerequisite_detail(db, pair),
    }


def pair_prerequisite_detail(db: Session, pair: AnalysisPair) -> dict[str, Any]:
    """Read-only evidence-linked prerequisite view for one pair.

    Returns per-criterion rows (criterion, advisory source-course candidates,
    stored reviewer assessment with provenance and evidence state) plus the
    live S_pre detail computed with the existing prerequisite formula. This
    never writes anything — reviewer decisions enter only via
    :func:`assess_pair_prerequisite`.
    """
    analysis = db.get(Analysis, pair.analysis_id)
    case_id = analysis.case_id if analysis is not None else None
    tgt_rec = (
        db.get(AcademicRecord, pair.target_record_id) if pair.target_record_id else None
    )
    tgt_v = (
        db.get(CourseVersion, tgt_rec.course_version_id) if tgt_rec is not None else None
    )
    text = tgt_v.prerequisites_text if tgt_v is not None else None
    status = (
        (getattr(tgt_v, "prerequisite_status", None) or "unknown")
        if tgt_v is not None
        else "unknown"
    )
    rows = (
        db.query(PrerequisiteAssessment)
        .filter(PrerequisiteAssessment.pair_id == pair.id)
        .order_by(PrerequisiteAssessment.criterion_index, PrerequisiteAssessment.id)
        .all()
    )
    row_dicts = [_assess_row_dict(db, r) for r in rows]
    criteria = parse_prerequisite_criteria(text)
    aspect_map = _aspect_rows_for_pair(
        db, pair, criteria, {r.criterion for r in rows}
    )
    srcs = source_course_evidence(db, case_id) if case_id is not None else []
    candidates = propose_prerequisite_candidates(criteria, srcs)
    detail = prerequisite_evidence_detail(text, status, row_dicts, candidates, aspect_map)
    counts = {"matched": 0, "unmatched": 0, "ambiguous": 0, "provisional": 0, "missing": 0}
    for r in detail.get("criteria", []):
        st = r.get("status")
        if st in counts:
            counts[st] += 1
    evidence_records = _evidence_backed_records(db, case_id)
    return {
        "pair_id": pair.id,
        "analysis_id": pair.analysis_id,
        "target": {
            "course_code": pair.target_code,
            "course_title": pair.target_title,
            "prerequisites_text": text,
            "prerequisite_status": status,
        },
        "criteria": detail.get("criteria", []),
        "counts": counts,
        "S_pre": detail,
        "assessments": row_dicts,
        "evidence_backed_records": evidence_records,
    }


def _evidence_backed_records(
    db: Session, case_id: Optional[int]
) -> list[dict[str, Any]]:
    """SOURCE records that carry marksheet result evidence (review state shown).

    Selection by a prerequisite reviewer is still explicit: listing an
    evidence-backed record never marks a prerequisite satisfied and never
    awards credit. The pass-state gate is unchanged — the record's own
    verification state still decides whether the evidence counts.
    """
    if case_id is None:
        return []
    rows: list[dict[str, Any]] = []
    recs = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "source")
        .all()
    )
    for rec in recs:
        ev = rec.evidence
        if ev is None:
            continue
        cv = rec.course_version
        course = getattr(cv, "course", None) if cv else None
        passed, basis = verified_pass_state(rec, cv, ev)
        rows.append(
            {
                "record_id": rec.id,
                "course_code": getattr(course, "course_code", None),
                "course_title": getattr(course, "title", None),
                "letter_grade": ev.letter_grade,
                "grade_point": ev.grade_point,
                "credit_earned": ev.credit_earned,
                "pass_status": ev.pass_status,
                "provenance": ev.provenance,
                "evidence_state": ev.verification_state,
                "reviewed_by": ev.reviewed_by,
                "attested_by": ev.attested_by,
                "attestation_reference": ev.attestation_reference,
                "record_verified": bool(rec.verified),
                "pass_state": passed,
                "pass_basis": basis,
                "counts_toward_s_pre": bool(passed),
            }
        )
    rows.sort(key=lambda r: (-int(bool(r["pass_state"])), str(r.get("course_code") or "")))
    return rows


def assess_pair_prerequisite(
    db: Session,
    pair: AnalysisPair,
    *,
    criterion: str,
    satisfied: bool,
    source_record_id: Optional[int] = None,
    reviewer: Optional[str] = None,
    notes: Optional[str] = None,
) -> dict[str, Any]:
    """Store ONE reviewer prerequisite decision and re-propagate S_pre into
    the pair's Eq.5 (strict mode keeps INCOMPLETE for non-final criteria).

    Guard rails (never bypassed):
    - ``satisfied=true`` requires a linked SOURCE record of this case that
      passes the verified-pass evidence gate; otherwise the row is stored as
      ``provisional`` and does NOT count toward S_pre.
    - Similar course names / suggested candidates never write anything by
      themselves — only this explicit reviewer decision does.
    - auto_approved, faculty credit approval and pair evidence gates are
      re-evaluated by the shared recompute path only; no credit is approved.
    """
    analysis = db.get(Analysis, pair.analysis_id)
    if analysis is None:
        raise LookupError("Analysis not found for pair")
    if not pair.target_record_id:
        raise LookupError("Pair has no target record")
    tgt_rec = db.get(AcademicRecord, pair.target_record_id)
    if tgt_rec is None:
        raise LookupError("Target record missing for pair")
    tgt_v = db.get(CourseVersion, tgt_rec.course_version_id)
    if tgt_v is None:
        raise LookupError("Target course version missing for pair")

    criteria = parse_prerequisite_criteria(tgt_v.prerequisites_text)
    needle = (criterion or "").strip().casefold()
    canonical = next((c for c in criteria if c.casefold() == needle), None)
    if canonical is None:
        raise ValueError(
            f"Unknown prerequisite criterion {criterion!r} for target course "
            f"{pair.target_code or tgt_rec.course_version_id}"
        )

    ev_verified: Optional[bool] = None
    ev_basis: Optional[str] = None
    if satisfied:
        if source_record_id is None:
            raise ValueError(
                "satisfied=true requires a linked source_record_id — "
                "satisfaction is never inferred from similar course names."
            )
        rec = db.get(AcademicRecord, source_record_id)
        if rec is None or rec.case_id != analysis.case_id or rec.role != "source":
            raise ValueError(
                "source_record_id must be a SOURCE record of this case"
            )
        rec_v = db.get(CourseVersion, rec.course_version_id)
        passed, basis = verified_pass_state(rec, rec_v, rec.evidence)
        ev_verified = bool(rec.verified)
        ev_basis = basis
        derived = "matched" if passed else "provisional"
    else:
        derived = "unmatched"
        if source_record_id is not None:
            rec = db.get(AcademicRecord, source_record_id)
            if rec is None or rec.case_id != analysis.case_id:
                raise ValueError("source_record_id must belong to this case")
            rec_v = db.get(CourseVersion, rec.course_version_id)
            _p, basis = verified_pass_state(rec, rec_v, rec.evidence)
            ev_verified = bool(rec.verified)
            ev_basis = f"considered but not covering ({basis})"

    idx = criteria.index(canonical)
    rows_all = (
        db.query(PrerequisiteAssessment)
        .filter(PrerequisiteAssessment.pair_id == pair.id)
        .all()
    )
    row = next(
        (r for r in rows_all if r.criterion.casefold() == canonical.casefold()), None
    )
    if row is None:
        row = PrerequisiteAssessment(pair_id=pair.id, criterion=canonical)
        db.add(row)
    row.criterion = canonical
    row.criterion_index = idx
    row.satisfied = bool(satisfied)
    row.status = derived
    row.source_record_id = source_record_id
    row.reviewer = reviewer
    row.reviewed_at = utcnow()
    row.notes = notes
    row.evidence_verified = ev_verified
    row.evidence_basis = ev_basis
    db.flush()

    # Rebuild the stored S_pre detail from ALL assessments, write it into the
    # pair's equivalence payload, then re-run the shared Eq.5 recompute so the
    # strict result propagates (missing S_pre stays missing — never zero-filled).
    detail = pair_prerequisite_detail(db, pair)
    prev = _loads(pair.equivalence_json) or {}
    prev["S_pre_detail"] = detail["S_pre"]
    pair.equivalence_json = json.dumps(prev, default=str)
    recompute_pair_after_review(db, analysis, pair)
    db.flush()
    return detail


def decide_recommendation(
    policy_status: str,
    eq5: dict[str, Any],
    coverage: dict[str, Any],
    bands: dict[str, Any],
) -> tuple[str, str]:
    if policy_status == "not_eligible":
        return (
            "policy_review_required",
            "Mandatory policy rule(s) failed. Academic equivalence cannot override the policy gate.",
        )
    if policy_status in ("insufficient_information",):
        return (
            "insufficient_evidence",
            "Policy information insufficient to evaluate eligibility.",
        )
    status = eq5.get("status")
    score = eq5.get("value")
    if status in ("incomplete", "insufficient_evidence") or score is None:
        cov_val = (coverage.get("equation3") or {}).get("value")
        if cov_val is None:
            return (
                "insufficient_evidence",
                "Required equivalence components missing; no unqualified score produced "
                "(strict mode never zero-fills).",
            )
        return (
            "insufficient_evidence",
            "Equivalence incomplete; inspect missing components before any decision.",
        )
    import math

    try:
        eq_thr = float(bands.get("equivalent_threshold", 0.8))
        part_thr = float(bands.get("partial_threshold", 0.55))
    except (TypeError, ValueError):
        return (
            "insufficient_evidence",
            "Configured decision bands are invalid (non-numeric); no classification produced.",
        )
    if not (math.isfinite(eq_thr) and math.isfinite(part_thr)):
        return (
            "insufficient_evidence",
            "Configured decision bands must be finite numbers; no classification produced.",
        )
    if not (0.0 <= eq_thr <= 1.0 and 0.0 <= part_thr <= 1.0):
        return (
            "insufficient_evidence",
            "Configured decision bands must lie in [0, 1]; no classification produced.",
        )
    if not (part_thr < eq_thr):
        return (
            "insufficient_evidence",
            "Configured decision bands overlap or are equal "
            f"(partial_threshold={part_thr} must be < equivalent_threshold={eq_thr}); "
            "no classification produced.",
        )
    unvalidated = bands.get("unvalidated", True)
    warn = " Decision bands are unvalidated prototype defaults." if unvalidated else ""
    if policy_status == "requires_review":
        return "policy_review_required", "Policy engine flagged items requiring academic review." + warn
    if score >= eq_thr:
        return "equivalent_review_required", (
            f"S_eq={score:.3f} ≥ {eq_thr}. Analytical equivalence signal only — "
            "faculty confirmation required." + warn
        )
    if score >= part_thr:
        return "partial_recognition_bridge", (
            f"S_eq={score:.3f} in partial band [{part_thr}, {eq_thr}). "
            "Bridge learning may be appropriate." + warn
        )
    return "not_equivalent", (
        f"S_eq={score:.3f} < {part_thr}. Low analytic equivalence under configured criteria." + warn
    )


def _pair_target_versions(db: Session, analysis: Analysis) -> list[CourseVersion]:
    """Distinct target course versions referenced by this analysis's pairs.

    Eq.6 requirements are stored per target course version; the analysis's
    pairs define which target courses belong to it (never hardcoded ids).
    """
    versions: list[CourseVersion] = []
    seen: set[int] = set()
    for p in analysis.pairs:
        if not p.target_record_id:
            continue
        rec = db.get(AcademicRecord, p.target_record_id)
        if rec is None or rec.course_version_id in seen:
            continue
        seen.add(rec.course_version_id)
        v = db.get(CourseVersion, rec.course_version_id)
        if v is not None:
            versions.append(v)
    return versions


def compute_and_store_gaps(
    db: Session,
    case: StudentCase,
    analysis: Analysis,
    target_version: CourseVersion | list[CourseVersion],
    coverage: dict[str, Any],
    scale_max: float = 4.0,
    include_illustrative: bool = False,
) -> list[CompetencyGap]:
    """Store Eq.6 gaps for an analysis.

    Release-gate isolation: requirements attached to *illustrative-demo*
    competencies (synthesized by the advisory AI pipeline with default
    proficiency/criticality/urgency) are excluded from production gap
    computation unless the caller explicitly opts in
    (``include_illustrative=True``, advisory pipeline only) or the case
    itself is an explicitly flagged illustrative/demo research case —
    the Lab fixtures. A warning label alone must never let synthesized
    standards contaminate production Eq.6/Eq.7 results on real cases.
    """
    # clear previous gaps for case from this analysis
    db.query(CompetencyGap).filter(
        CompetencyGap.case_id == case.id, CompetencyGap.analysis_id == analysis.id
    ).delete()

    if isinstance(target_version, CourseVersion):
        tv_ids = [target_version.id]
    else:
        tv_ids = [v.id for v in target_version if v is not None]
    reqs = (
        db.query(CompetencyRequirement)
        .filter(CompetencyRequirement.course_version_id.in_(tv_ids))
        .order_by(CompetencyRequirement.id)
        .all()
    )
    # Phase 3 lifecycle: retired requirements never produce new Eq.6 gaps
    # (historical gap rows were already replaced above for this analysis;
    # the requirement row itself is preserved as provenance elsewhere).
    reqs = [r for r in reqs if getattr(r, "is_active", True)]
    # One logical requirement per (competency, target course version, outcome):
    # legacy duplicate rows must never multiply Eq.6 gap rows. The lowest id
    # is the canonical row; nothing is deleted here.
    seen_keys: set[tuple[int, int, Optional[int]]] = set()
    unique_reqs: list[CompetencyRequirement] = []
    for req in reqs:
        key = (req.competency_id, req.course_version_id, req.outcome_id)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_reqs.append(req)
    reqs = unique_reqs
    assessments = [
        {
            "competency_id": a.competency_id,
            "demonstrated_proficiency": a.demonstrated_proficiency,
            "assessment_date": a.assessment_date,
            "assessment_type": a.assessment_type,
            "evidence_notes": a.evidence_notes,
            "validation_outcome": a.validation_outcome,
        }
        for a in case.assessments
    ]
    uncovered_ids = set((coverage.get("uncovered_drivers") and [d.get("target_outcome_id") for d in coverage["uncovered_drivers"]]) or [])

    stored: list[CompetencyGap] = []
    for req in reqs:
        comp = db.get(Competency, req.competency_id)
        if not comp:
            continue
        if (
            getattr(comp, "is_illustrative_demo", False)
            and not include_illustrative
            and not getattr(case, "is_illustrative_demo", False)
        ):
            continue
        demo, evidence = competency_engine.latest_demonstrated_level(assessments, comp.id)
        potential = req.outcome_id in uncovered_ids if req.outcome_id else False
        row = competency_engine.compute_gap_row(
            {
                "id": comp.id,
                "code": comp.code,
                "name": comp.name,
                "subject_area": comp.subject_area,
            },
            {
                "required_level": req.required_level,
                "criticality": req.criticality,
                "urgency": req.urgency,
            },
            demo,
            evidence_source=evidence,
            potential_signal=potential,
            scale_max=scale_max,
        )
        gap = CompetencyGap(
            case_id=case.id,
            competency_id=comp.id,
            requirement_id=req.id,
            analysis_id=analysis.id,
            required_level=req.required_level,
            demonstrated_level=demo,
            gap_status=row["gap_status"],
            raw_gap=row["raw_gap"],
            normalized_severity=row["normalized_severity"],
            criticality=req.criticality,
            urgency=req.urgency,
            priority_score=row["priority_score"],
            evidence_source=evidence,
            validation_status="pending",
        )
        db.add(gap)
        db.flush()
        stored.append(gap)
    return stored


def ensure_competency_requirements_for_versions(
    db: Session, target_versions: list[CourseVersion]
) -> dict[str, int]:
    """Idempotently derive traceable competency requirements from stored outcomes.

    One requirement per (competency, target course version, stored learning
    outcome). Only versions with real stored outcomes are processed — nothing
    is fabricated for courses without syllabus evidence. A competency already
    required on a version (e.g. DEMO_DSA_01) is reused; otherwise one is
    derived from the target course itself, marked illustrative with syllabus
    provenance in its description. Reconstructed/provisional syllabus content
    is never presented as official. Existing rows, assessments and human
    decisions are never touched or duplicated.
    """
    created = 0
    reused = 0
    skipped_no_outcomes = 0
    skipped_no_bloom = 0
    for v in target_versions:
        outs = [o for o in v.outcomes if o.id]
        if not outs:
            skipped_no_outcomes += 1
            continue
        existing = (
            db.query(CompetencyRequirement.competency_id)
            .filter(CompetencyRequirement.course_version_id == v.id)
            .first()
        )
        if existing:
            comp = db.get(Competency, existing.competency_id)
        else:
            code = f"COMP-{getattr(v.course, 'course_code', 'CV') or 'CV'}-{v.id}"
            comp = db.query(Competency).filter(Competency.code == code).first()
            if comp is None:
                sc = (
                    db.get(SyllabusCourse, v.syllabus_course_id)
                    if v.syllabus_course_id
                    else None
                )
                auth = getattr(sc, "authority_class", None) or "no syllabus linkage"
                comp = Competency(
                    code=code,
                    name=(
                        f"{getattr(v, 'title', None) or getattr(v.course, 'title', None) or v.id} "
                        "core competencies"
                    ),
                    # No institution-configured subject area exists for a
                    # derived illustrative competency — never invent one.
                    subject_area=None,
                    is_illustrative_demo=True,
                    description=(
                        "Reconstructed competency from stored syllabus learning "
                        f"outcomes (syllabus record #{v.syllabus_course_id}, "
                        f"authority_class={auth}); reconstructed/provisional "
                        "syllabus content is NOT institution-validated."
                    ),
                )
                db.add(comp)
                db.flush()
        for o in outs:
            # No invented proficiency: an outcome without a stored Bloom
            # level yields no derived requirement (explicitly skipped),
            # never a fallback level. Criticality/urgency below are the
            # neutral scale midpoint required by the column schema for
            # these ILLUSTRATIVE rows only — production Eq.6/7 paths
            # exclude illustrative competencies regardless (release gate).
            if o.bloom_level is None:
                skipped_no_bloom += 1
                continue
            dup = (
                db.query(CompetencyRequirement)
                .filter(
                    CompetencyRequirement.competency_id == comp.id,
                    CompetencyRequirement.course_version_id == v.id,
                    CompetencyRequirement.outcome_id == o.id,
                )
                .first()
            )
            if dup is not None:
                reused += 1
                continue
            db.add(
                CompetencyRequirement(
                    competency_id=comp.id,
                    course_version_id=v.id,
                    outcome_id=o.id,
                    required_level=min(float(o.bloom_level), 4.0),
                    criticality=3,
                    urgency=3,
                )
            )
            created += 1
    db.flush()
    return {
        "created": created,
        "reused": reused,
        "skipped_no_outcomes": skipped_no_outcomes,
        "skipped_no_bloom_level": skipped_no_bloom,
    }


def generate_recovery_plan(
    db: Session,
    case_id: int,
    analysis_id: Optional[int] = None,
    include_illustrative: bool = False,
    only_unresolved: bool = False,
    supersedes_id: Optional[int] = None,
    pathway_selection_id: Optional[int] = None,
) -> RecoveryPlan:
    """Generate a proposed recovery plan (deterministic + idempotent).

    Identical valid inputs (same case/analysis, same selected gaps and
    resources, same lineage) return the existing proposed/authorized plan
    instead of duplicating obligations. ``only_unresolved`` restricts the
    plan to gaps that are neither closed nor competency-validated — the
    Phase 7 adaptive-revision scope. A plan generated while a faculty
    pathway selection is active is bound to that selection.
    """
    case = db.get(StudentCase, case_id)
    if not case:
        raise ValueError("Case not found")
    # If an analysis_id is provided, it must refer to a non-stale analysis.
    if analysis_id is not None:
        analysis = db.get(Analysis, analysis_id)
        if not analysis:
            raise ValueError("Referenced analysis not found")
        if getattr(analysis, "stale", False):
            raise ValueError("Cannot generate recovery plan from stale analysis")
    gaps = [
        g
        for g in case.competency_gaps
        if analysis_id is None or g.analysis_id == analysis_id
    ]
    if only_unresolved:
        from app.engines.competency_engine import latest_demonstrated_level
        from app.models import CompetencyAssessment as _CA

        _assessment_dicts = [
            {
                "competency_id": a.competency_id,
                "demonstrated_proficiency": a.demonstrated_proficiency,
                "validation_outcome": a.validation_outcome,
                "assessment_date": a.assessment_date,
                "evidence_notes": a.evidence_notes,
                "assessment_type": a.assessment_type,
            }
            for a in db.query(_CA).filter(_CA.case_id == case.id).all()
        ]
        _remaining = []
        for g in gaps:
            if g.gap_status == "no_gap_assessed":
                continue
            demonstrated, _note = latest_demonstrated_level(_assessment_dicts, g.competency_id)
            if (
                demonstrated is not None
                and g.required_level is not None
                and float(demonstrated) >= float(g.required_level)
            ):
                continue
            _remaining.append(g)
        gaps = _remaining
    if not include_illustrative and not getattr(case, "is_illustrative_demo", False):
        # Production plans never derive from illustrative-demo competencies
        # (synthesized standards). The advisory AI pipeline opts in
        # explicitly for its own analysis-scoped plan; flagged demo cases
        # are the isolated research workflow.
        gaps = [
            g
            for g in gaps
            if not (
                g.competency is not None
                and getattr(g.competency, "is_illustrative_demo", False)
            )
        ]
    gap_rows = [
        {
            "id": g.id,
            "competency_id": g.competency_id,
            "competency_code": g.competency.code if g.competency else None,
            "competency_name": g.competency.name if g.competency else None,
            "gap_status": g.gap_status,
            "priority_score": g.priority_score,
            "normalized_severity": g.normalized_severity,
        }
        for g in gaps
    ]
    # Production plans select configured (non-illustrative) catalogue
    # resources only, mirroring the illustrative-gap filter above.
    # Illustrative rows remain available to explicitly opted-in demo
    # workflows (same condition as the gap filter).
    # Production plans select only active, production-provenance resources
    # whose recorded institution/programme/curriculum scope matches this
    # case and whose competency codes match the stored gaps. The same
    # canonical applicability helper is used by Phase 6 pathway ranking.
    _demo_workflow = bool(include_illustrative or getattr(case, "is_illustrative_demo", False))
    if _demo_workflow:
        _all_resources = [
            r for r in db.query(RecoveryResource).all()
            if getattr(r, "is_active", True)
        ]
    else:
        from app.services.recovery_catalog import applicable_resources, target_scope

        _scope = target_scope(
            db,
            target_version_id=getattr(case, "target_curriculum_version_id", None),
            institution=getattr(case, "target_institution", None),
            programme=getattr(case, "programme", None),
        )
        _all_resources = applicable_resources(
            db,
            scope=_scope,
            competency_codes_required=[g["competency_code"] for g in gap_rows if g.get("competency_code")],
        )
    resources = [
        {
            "id": r.id,
            "code": r.code,
            "title": r.title,
            "activity_type": r.activity_type,
            "competency_codes": r.competency_codes,
            "estimated_hours": r.estimated_hours,
            "prerequisites": r.prerequisites,
            "learning_objective": r.learning_objective,
            "validation_method": r.validation_method,
        }
        for r in _all_resources
    ]
    items = recovery_engine.select_items(
        gap_rows,
        resources,
        max_items=max(12, len(gap_rows)),
        allow_unmatched_fallback=_demo_workflow,
    )
    # Phase 7 (§7/§11): generated items inherit the criteria of an authorized
    # assessment mechanism covering their competency (active + criteria +
    # recorded scope, exactly the Phase 6 eligibility rule). No mechanism ->
    # no criteria is invented; the item stays explicitly missing-criteria
    # until faculty set them. Demo workflows never inherit production
    # mechanisms.
    if not _demo_workflow and items:
        from app.services.pathway_service import (
            _list_of_strings,
            _mechanism_has_criteria,
            _scope_matches,
            _setting_list,
        )
        from app.services.recovery_catalog import target_scope as _tscope

        _mscope = _tscope(
            db,
            target_version_id=getattr(case, "target_curriculum_version_id", None),
            institution=getattr(case, "target_institution", None),
            programme=getattr(case, "programme", None),
        )
        _course_by_gap: dict[int, str] = {}
        for _g in gaps:
            _req = db.get(CompetencyRequirement, _g.requirement_id) if _g.requirement_id else None
            _cv = db.get(CourseVersion, _req.course_version_id) if _req is not None else None
            _code = getattr(getattr(_cv, "course", None), "course_code", None) or getattr(_cv, "course_code", None)
            if _g.id is not None and _code:
                _course_by_gap[_g.id] = str(_code)
        _mechanisms = [
            e for e in _setting_list(db, "competency_assessment_mechanisms")
            if e.get("active") is True and _mechanism_has_criteria(e)
        ]
        for _it in items:
            _ccode = str(_it.get("competency_code") or "").strip().upper()
            if not _ccode:
                continue
            for _entry in _mechanisms:
                _codes = {c.upper() for c in _list_of_strings(_entry.get("competency_codes"))}
                if _ccode not in _codes:
                    continue
                if not _scope_matches(
                    _entry,
                    course_code=_course_by_gap.get(_it.get("gap_id"), ""),
                    scope=_mscope,
                ):
                    continue
                _parts: list[str] = []
                for _key in ("rubric", "criteria", "pass_criteria", "assessment_criteria"):
                    _val = _entry.get(_key)
                    if isinstance(_val, str) and _val.strip():
                        _parts.append(_val.strip())
                if _entry.get("required_score") is not None:
                    _parts.append(f"required score {_entry.get('required_score')}")
                if not _parts:
                    continue
                _label = str(_entry.get("title") or _entry.get("code") or "assessment mechanism").strip()
                _it["assessment_criteria"] = f"{_label}: " + "; ".join(_parts)
                break
    # Phase 4 final gate: append advisory evolution context to rationale.
    # Selection, obligations, gap ids and priorities are unchanged — this
    # only annotates why faculty may wish to look at the curriculum change.
    try:
        from app.services.evolution_advisory import evolution_context_for_pair

        _aid = analysis_id
        if _aid is None:
            _latest = (
                db.query(Analysis)
                .filter(Analysis.case_id == case.id)
                .order_by(Analysis.id.desc())
                .first()
            )
            _aid = _latest.id if _latest else None
        _evo_by_gap: dict[int, str] = {}
        if _aid is not None:
            _an = db.get(Analysis, _aid)
            _gap_by_comp_course = {}
            for _g in gaps:
                _req = db.get(CompetencyRequirement, _g.requirement_id) if _g.requirement_id else None
                _code = None
                if _req is not None:
                    _cv = db.get(CourseVersion, _req.course_version_id)
                    _code = getattr(getattr(_cv, "course", None), "course_code", None) or getattr(_cv, "course_code", None)
                _gap_by_comp_course[_g.id] = (_code or "").strip().upper()
            for _pair in (_an.pairs or []) if _an else []:
                _ctx = evolution_context_for_pair(getattr(_pair, "evolution_json", None))
                if not _ctx:
                    continue
                _target = (_pair.target_code or "").strip().upper()
                for _gid, _gcode in _gap_by_comp_course.items():
                    if _gcode and _gcode == _target:
                        _evo_by_gap[_gid] = _ctx.get("curriculum_changes") or ""
        if _evo_by_gap:
            for _it in items:
                _gid = _it.get("gap_id")
                if _gid in _evo_by_gap and _evo_by_gap[_gid]:
                    _it["rationale"] = (
                        (_it.get("rationale") or "")
                        + f" Curriculum evolution (advisory): {_evo_by_gap[_gid]}"
                    ).strip()
    except Exception:
        pass  # advisory annotation must never break plan generation
    # Phase 7: deterministic idempotency. The fingerprint covers exactly the
    # inputs that change the proposed obligations (selected gaps/resources
    # and lineage); an identical live plan is returned, never duplicated.
    from app.services.analysis_state import _hash_json

    _fingerprint = _hash_json({
        "case_id": case.id,
        "analysis_id": analysis_id,
        "supersedes_id": supersedes_id,
        "pathway_selection_id": pathway_selection_id,
        "only_unresolved": bool(only_unresolved),
        "items": [
            {
                "gap_id": it.get("gap_id"),
                "competency_id": it.get("competency_id"),
                "resource_id": it.get("resource_id"),
                "activity_type": it.get("activity_type"),
                "title": it.get("title"),
                "priority_score": it.get("priority_score"),
                "assessment_criteria": it.get("assessment_criteria"),
            }
            for it in items
        ],
    })
    _existing = (
        db.query(RecoveryPlan)
        .filter(
            RecoveryPlan.case_id == case.id,
            RecoveryPlan.generation_fingerprint == _fingerprint,
            RecoveryPlan.status.in_(("proposed", "authorized")),
        )
        .order_by(RecoveryPlan.id)
        .first()
    )
    if _existing is not None:
        return _existing
    plan = RecoveryPlan(
        case_id=case.id,
        analysis_id=analysis_id,
        status="proposed",
        summary=recovery_engine.plan_summary(items, gap_rows),
        supersedes_id=supersedes_id,
        pathway_selection_id=pathway_selection_id,
        generation_fingerprint=_fingerprint,
    )
    db.add(plan)
    db.flush()
    for it in items:
        db.add(
            RecoveryItem(
                plan_id=plan.id,
                competency_id=it.get("competency_id"),
                gap_id=it.get("gap_id"),
                resource_id=it.get("resource_id"),
                activity_type=it["activity_type"],
                title=it["title"],
                rationale=it["rationale"],
                estimated_hours=it.get("estimated_hours"),
                learning_objective=it.get("learning_objective"),
                validation_method=it.get("validation_method"),
                assessment_criteria=it.get("assessment_criteria"),
                prerequisites=it.get("prerequisites"),
                priority_score=it.get("priority_score"),
            )
        )
    db.commit()
    db.refresh(plan)
    return plan
