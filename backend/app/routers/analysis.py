from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import (
    AcademicRecord,
    Analysis,
    AnalysisPair,
    AnalysisPairExclusion,
    AIPipelineRun,
    AISuggestion,
    CourseVersion,
    LearningOutcome,
    OutcomeMapping,
    StudentCase,
    User,
)
from app.schemas import (
    AnalysisOut,
    AnalysisRunIn,
    AnalysisPairOut,
    AnalysisPairExclusionOut,
    OutcomeMappingOut,
    OutcomeResolveIn,
    PrerequisiteAspectAssessIn,
    PrerequisiteAssessIn,
)
from app.services.analysis_service import (
    _get_settings,
    _record_meta,
    assess_pair_prerequisite,
    assess_prerequisite_aspect,
    compute_coverage_for_analysis,
    pair_prerequisite_detail,
    recompute_pair_after_review,
    run_analysis,
)
from app.services.ai_pipeline_service import (
    build_equation_trace,
    run_full_ai_analysis,
)
from app.services.pairing_service import build_analysis_summary, candidate_summary
from app.services.outcome_pair_registry import PAIRS
from app.services.outcome_recommendation_service import generate_recommendations
from app.services.syllabus_linkage import syllabus_course_for_version

router = APIRouter(
    tags=["analysis"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


def _require_analysis_operator(user: User) -> None:
    """Full Eq.1-7 runs are reviewer operations. Students use the
    preliminary eligibility workflow instead (no direct invocation)."""
    # Internal direct calls (tests/services invoking an endpoint function
    # with its Depends defaults) carry no authenticated user; HTTP requests
    # always inject a real User, so the gate below always applies there.
    if not hasattr(user, "role"):
        return
    if user.role not in ("admin", "faculty"):
        raise HTTPException(
            403, "Only academic reviewers can run the full analysis. "
            "Your expected result is available in My Result."
        )


def _analysis_or_403(db: Session, user: User, analysis_id: int) -> Analysis:
    obj = db.get(Analysis, analysis_id)
    if obj is None:
        raise HTTPException(404, "Analysis not found")
    auth_lib.ensure_case_access(db, user, obj.case_id)
    return obj


def _pair_or_403(db: Session, user: User, pair_id: int) -> AnalysisPair:
    pair = db.get(AnalysisPair, pair_id)
    if pair is None:
        raise HTTPException(404, "Pair not found")
    analysis = db.get(Analysis, pair.analysis_id)
    if analysis is None:
        raise HTTPException(404, "Analysis not found")
    auth_lib.ensure_case_access(db, user, analysis.case_id)
    return pair


def _refresh_summary(db: Session, analysis: Analysis) -> None:
    """Rebuild the case-level summary from persisted pair rows (unique counts)."""
    if not analysis.pairs:
        return
    rows = [
        {
            "pair_id": p.id,
            "source_record_id": p.source_record_id,
            "source_code": p.source_code,
            "source_title": p.source_title,
            "target_record_id": p.target_record_id,
            "target_code": p.target_code,
            "target_title": p.target_title,
            "tier": p.tier,
            "eq5_status": p.eq5_status,
            "eq5_score": p.eq5_score,
            "pair_status": p.pair_status,
            "recommendation_category": p.recommendation_category,
            "requires_faculty_review": p.requires_faculty_review,
            "auto_approved": p.auto_approved,
        }
        for p in analysis.pairs
    ]
    src_ids = {r.id for r in analysis.case.records if r.role == "source"}
    tgt_ids = {r.id for r in analysis.case.records if r.role == "target"}
    exclusions = [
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
            "detail": json.loads(e.detail_json) if e.detail_json else {},
        }
        for e in analysis.exclusions
    ]
    analysis.summary_json = json.dumps(
        build_analysis_summary(
            rows,
            src_ids,
            tgt_ids,
            exclusions=exclusions,
            record_meta=_record_meta(db, list(analysis.case.records)),
            conflicts=_pair_conflicts(rows),
        )
    )


def _pair_conflicts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Recompute one-to-many / many-to-one multiplicity flags from pairs."""
    by_target: dict[int, list[dict[str, Any]]] = {}
    by_source: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        if r.get("target_record_id") is not None:
            by_target.setdefault(r["target_record_id"], []).append(r)
        if r.get("source_record_id") is not None:
            by_source.setdefault(r["source_record_id"], []).append(r)
    return {
        "many_to_one_targets": [
            {
                "target_record_id": rid,
                "target_code": items[0].get("target_code"),
                "target_title": items[0].get("target_title"),
                "source_codes": [i.get("source_code") for i in items],
                "source_count": len(items),
                "note": (
                    "Several previous courses point at the same target course; "
                    "faculty must choose which one counts."
                ),
            }
            for rid, items in sorted(by_target.items())
            if len(items) > 1
        ],
        "one_to_many_sources": [
            {
                "source_record_id": rid,
                "source_code": items[0].get("source_code"),
                "source_title": items[0].get("source_title"),
                "target_codes": [i.get("target_code") for i in items],
                "target_count": len(items),
                "note": (
                    "One previous course points at several target courses; "
                    "split coverage needs faculty adjudication."
                ),
            }
            for rid, items in sorted(by_source.items())
            if len(items) > 1
        ],
    }


@router.get("", response_model=list[AnalysisOut])
def list_analyses(
    db: Session = Depends(get_db),
    case_id: int | None = None,
    user: User = Depends(auth_lib.get_current_user),
):
    q = db.query(Analysis)
    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
        q = q.filter(Analysis.case_id == case_id)
    else:
        q = auth_lib.apply_case_filter(q, Analysis, db, user)
    return q.order_by(Analysis.id.desc()).all()


@router.post("/run", response_model=AnalysisOut, status_code=201)
def run(
    body: AnalysisRunIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    _require_analysis_operator(user)
    auth_lib.ensure_case_access(db, user, body.case_id)
    try:
        a = run_analysis(
            db,
            body.case_id,
            source_record_id=body.source_record_id,
            target_record_id=body.target_record_id,
            eq5_mode_override=body.eq5_mode,
        )
        return a
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/ai/run")
def ai_run(
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """One-click AI-provisional pipeline. Advisory only; never overwrites human decisions."""
    _require_analysis_operator(user)
    case_id = body.get("case_id")
    if not case_id:
        raise HTTPException(400, "case_id required")
    auth_lib.ensure_case_access(db, user, int(case_id))
    try:
        result = run_full_ai_analysis(db, int(case_id))
        # Keep the stored case summary consistent with any pair state the
        # pipeline refreshed (e.g. evidence-gate refresh after marksheet import).
        analysis = db.get(Analysis, result.get("analysis_id"))
        if analysis is not None:
            _refresh_summary(db, analysis)
            db.commit()
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/{analysis_id}/equation-trace")
def equation_trace(
    analysis_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Read-only Eq.1-7 execution trace from stored production results."""
    obj = _analysis_or_403(db, user, analysis_id)
    return build_equation_trace(db, obj)


@router.get("/{analysis_id}/ai-suggestions")
def ai_suggestions(
    analysis_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """AI-provisional suggestions stored SEPARATELY from human decisions."""
    _analysis_or_403(db, user, analysis_id)
    run_row = db.query(AIPipelineRun).filter_by(analysis_id=analysis_id).first()
    sugs = db.query(AISuggestion).filter_by(analysis_id=analysis_id).all()
    return {
        "analysis_id": analysis_id,
        "run": {
            "semantic_method": run_row.semantic_method if run_row else None,
            "semantic_model": run_row.semantic_model if run_row else None,
            "status": run_row.status if run_row else None,
            "stages": json.loads(run_row.stages_json) if run_row and run_row.stages_json else [],
            "warnings": json.loads(run_row.warnings_json) if run_row and run_row.warnings_json else [],
        },
        "suggestions": [
            {
                "id": s.id, "kind": s.kind, "pair_id": s.pair_id, "ref_id": s.ref_id,
                "method": s.method, "state": s.state,
                "payload": json.loads(s.payload_json) if s.payload_json else {},
            }
            for s in sugs
        ],
    }


@router.get("/case-summary")
def case_summary(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Read-only candidate overview for a case (hypotheses, never equivalences)."""
    from app.services.credit_metrics import compute_case_credit_metrics

    case = auth_lib.ensure_case_access(db, user, case_id)
    latest = (
        db.query(Analysis)
        .filter(Analysis.case_id == case_id)
        .order_by(Analysis.id.desc())
        .first()
    )
    return {
        "case_id": case_id,
        "candidate_overview": candidate_summary(db, case),
        "credit_metrics": compute_case_credit_metrics(db, case_id),
        "latest_analysis": {
            "id": latest.id if latest else None,
            "summary": json.loads(latest.summary_json) if latest and latest.summary_json else None,
        },
    }


@router.get("/faculty-workspace")
def faculty_workspace(
    case_id: int,
    analysis_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """One assigned-case faculty workspace (Phase 2).

    Read-only aggregation for the reviewing faculty member: evidence review
    state, policy results with pinned versions, course pairs with workload /
    Eq.5 state and missing components, learning-outcome mappings, stored
    prerequisite assessments, faculty recommendations, and on-demand links
    to the full Eq.1-7 traces. Analysis status is reported separately from
    the application status; stale results are flagged, never hidden.
    """
    from app.services.analysis_state import latest_analysis
    from app.services.evidence_review import review_workspace

    case = auth_lib.ensure_case_access(db, user, case_id)
    if analysis_id is not None:
        analysis = db.get(Analysis, analysis_id)
        if analysis is None or analysis.case_id != case.id:
            raise HTTPException(404, "Analysis not found for this case")
    else:
        analysis = latest_analysis(db, case.id)

    assigned = None
    if case.assigned_faculty_id is not None:
        u = db.get(User, case.assigned_faculty_id)
        assigned = {"id": u.id, "username": u.username, "full_name": u.full_name} if u else None

    def _jl(raw):
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return None

    policy = _jl(analysis.policy_detail_json) if analysis else None
    pairs_out = []
    prereq_out = []
    if analysis is not None:
        for p in analysis.pairs:
            eq = _jl(p.equivalence_json) or {}
            eq5 = eq.get("equation5") or {}
            inputs = eq5.get("inputs") or {}
            comps = inputs.get("components")
            if isinstance(comps, dict):
                # Eq.5 components: null means the component is missing
                # (never zero-filled) — surface exactly those.
                missing = sorted(k for k, v in comps.items() if v is None)
            elif isinstance(inputs.get("missing_components"), list):
                missing = sorted(str(k) for k in inputs["missing_components"])
            else:
                missing = sorted(k for k, v in inputs.items() if v is None)
            pairs_out.append(
                {
                    "pair_id": p.id,
                    "source_record_id": p.source_record_id,
                    "source_code": p.source_code,
                    "source_title": p.source_title,
                    "target_record_id": p.target_record_id,
                    "target_code": p.target_code,
                    "target_title": p.target_title,
                    "source_credits": p.source_credits,
                    "target_credits": p.target_credits,
                    "source_verified": p.source_verified,
                    "target_verified": p.target_verified,
                    "tier": p.tier,
                    "pair_status": p.pair_status,
                    "insufficient_reason": p.insufficient_reason,
                    "eq5_status": p.eq5_status,
                    "eq5_score": p.eq5_score,
                    "eq5_missing_components": missing if p.eq5_status != "ok" else [],
                    "eq5_explanation": eq5.get("explanation"),
                    "requires_faculty_review": p.requires_faculty_review,
                    "auto_approved": p.auto_approved,
                    "workload": _jl(p.workload_json),
                    "semantic": _jl(p.semantic_json),
                    "coverage": _jl(p.coverage_json),
                    "prerequisite_summary": _jl(p.equivalence_json).get("S_pre_detail")
                    if _jl(p.equivalence_json)
                    else None,
                    "evolution": _jl(p.evolution_json),
                }
            )
            assessments = [
                {
                    "criterion": a.criterion,
                    "criterion_index": a.criterion_index,
                    "status": a.status,
                    "satisfied": a.satisfied,
                    "source_record_id": a.source_record_id,
                    "reviewer": a.reviewer,
                    "reviewed_at": a.reviewed_at.isoformat()
                    if a.reviewed_at is not None
                    else None,
                    "notes": a.notes,
                    "evidence_verified": a.evidence_verified,
                    "evidence_basis": a.evidence_basis,
                }
                for a in p.prerequisite_assessments
            ]
            if assessments:
                prereq_out.append({"pair_id": p.id, "assessments": assessments})

    mappings_out = []
    recommendations_out = []
    if analysis is not None:
        for m in analysis.outcome_mappings:
            t = db.get(LearningOutcome, m.target_outcome_id)
            s = (
                db.get(LearningOutcome, m.source_outcome_id)
                if m.source_outcome_id
                else None
            )
            mappings_out.append(
                {
                    "mapping_id": m.id,
                    "pair_id": m.pair_id,
                    "target_outcome": {
                        "id": m.target_outcome_id,
                        "outcome_code": t.outcome_code if t else None,
                        "description": t.description if t else None,
                        "bloom_level": t.bloom_level if t else None,
                    },
                    "source_outcome": {
                        "id": m.source_outcome_id,
                        "outcome_code": s.outcome_code if s else None,
                        "description": s.description if s else None,
                    }
                    if s
                    else None,
                    "similarity": m.similarity,
                    "coverage_status": m.coverage_status,
                    "resolved_for_calc": m.resolved_for_calc,
                    "covered_flag": m.covered_flag,
                    "reviewer_notes": m.reviewer_notes,
                }
            )
        for p in analysis.pairs:
            recommendations_out.append(
                {
                    "pair_id": p.id,
                    "source_code": p.source_code,
                    "target_code": p.target_code,
                    "recommendation_category": p.recommendation_category,
                    "recommendation_rationale": p.recommendation_rationale,
                    "pair_status": p.pair_status,
                    "requires_faculty_review": p.requires_faculty_review,
                    "auto_approved": p.auto_approved,
                }
            )

    endpoints = {
        "analysis_detail": f"/api/analysis/{analysis.id}/detail" if analysis else None,
        "equation_trace": f"/api/analysis/{analysis.id}/equation-trace" if analysis else None,
        "recompute_coverage": f"/api/analysis/{analysis.id}/recompute-coverage" if analysis else None,
        "pair_prerequisites": "/api/analysis/pairs/{pair_id}/prerequisites",
        "pair_syllabus_intel": "/api/analysis/pairs/{pair_id}/syllabus-intel",
        "resolve_mapping": "/api/analysis/mappings/{mapping_id}/resolve",
        "run_analysis": "/api/analysis/run",
    }

    return {
        "case": {
            "id": case.id,
            "case_code": case.case_code,
            "name_or_alias": case.name_or_alias,
            "application_status": case.status,
            "programme": case.programme,
            "previous_institution": case.previous_institution,
            "target_institution": case.target_institution,
            "source_curriculum_version": case.source_curriculum_version,
            "target_curriculum_version": case.target_curriculum_version,
            "assigned_faculty": assigned,
            "is_illustrative_demo": case.is_illustrative_demo,
        },
        "analysis": {
            "id": analysis.id,
            "status": analysis.status,
            "stale": bool(analysis.stale),
            "stale_reason": analysis.stale_reason,
            "policy_status": analysis.policy_status,
            "policy_version": analysis.policy_version,
            "source_curriculum_version": analysis.source_curriculum_version,
            "target_curriculum_version": analysis.target_curriculum_version,
            "evidence_fingerprint": analysis.evidence_fingerprint,
            "recommendation_category": analysis.recommendation_category,
            "created_at": analysis.created_at.isoformat()
            if analysis.created_at is not None
            else None,
        }
        if analysis
        else None,
        "policy": policy,
        "evidence": review_workspace(db, case.id),
        "pairs": pairs_out,
        "outcome_mappings": mappings_out,
        "prerequisites": prereq_out,
        "faculty_recommendations": recommendations_out,
        "equation_endpoints": endpoints,
        "note": (
            "Faculty workspace: evidence, policy results, course pairs, learning "
            "outcomes, workload, prerequisites and recommendations for THIS case. "
            "Equation traces load on demand. Incomplete Eq.5 shows its missing "
            "components without changing any scoring rule. Nothing here is an "
            "approved credit transfer."
        ),
    }


@router.get("/{analysis_id}", response_model=AnalysisOut)
def get_analysis(
    analysis_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    return _analysis_or_403(db, user, analysis_id)


@router.get("/{analysis_id}/detail")
def detail(
    analysis_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    obj = _analysis_or_403(db, user, analysis_id)

    def loads(s):
        try:
            return json.loads(s) if s else None
        except json.JSONDecodeError:
            return None

    mappings = []
    for m in obj.outcome_mappings:
        t = db.get(LearningOutcome, m.target_outcome_id)
        s = db.get(LearningOutcome, m.source_outcome_id) if m.source_outcome_id else None
        mappings.append(
            {
                **OutcomeMappingOut.model_validate(m).model_dump(),
                "target_outcome": {
                    "outcome_code": t.outcome_code if t else None,
                    "description": t.description if t else None,
                    "bloom_level": t.bloom_level if t else None,
                },
                "source_outcome": {
                    "outcome_code": s.outcome_code if s else None,
                    "description": s.description if s else None,
                    "bloom_level": s.bloom_level if s else None,
                },
            }
        )
    gaps = [
        {
            "id": g.id,
            "competency_code": g.competency.code if g.competency else None,
            "competency_name": g.competency.name if g.competency else None,
            "required_level": g.required_level,
            "demonstrated_level": g.demonstrated_level,
            "gap_status": g.gap_status,
            "raw_gap": g.raw_gap,
            "normalized_severity": g.normalized_severity,
            "priority_score": g.priority_score,
            "criticality": g.criticality,
            "urgency": g.urgency,
        }
        for g in obj.case.competency_gaps
        if g.analysis_id == obj.id
    ]
    # Pair-scoped Eq.3/Eq.4: a fully adjudicated pair carries its own valid
    # coverage result regardless of other pairs. Analysis-wide coverage is a
    # SEPARATE, explicitly labelled aggregate over every mapping row of the
    # analysis — it stays insufficient_evidence (incomplete) until each pair's
    # outcomes are resolved; unresolved rows are never treated as not covered.
    partial_policy = _get_settings(db).get("partial_policy", "treat_as_not_covered")
    analysis_wide = {
        **compute_coverage_for_analysis(db, obj, partial_policy),
        "scope": "analysis_wide",
    }
    pairs_out = []
    for p in obj.pairs:
        pair_cov = loads(p.coverage_json)
        if isinstance(pair_cov, dict):
            pair_cov = {**pair_cov, "scope": "pair"}
        pairs_out.append(
            {
                **AnalysisPairOut.model_validate(p).model_dump(),
                "coverage": pair_cov,
                "evolution": loads(p.evolution_json),
            }
        )

    return {
        "analysis": AnalysisOut.model_validate(obj).model_dump(),
        "policy": loads(obj.policy_detail_json),
        "workload": loads(obj.workload_json),
        "semantic": loads(obj.semantic_json),
        "coverage": loads(obj.coverage_json),
        "analysis_wide_coverage": analysis_wide,
        "equivalence": loads(obj.equivalence_json),
        "outcome_mappings": mappings,
        "pairs": pairs_out,
        "exclusions": [
            AnalysisPairExclusionOut.model_validate(e).model_dump()
            for e in obj.exclusions
        ],
        "summary": loads(obj.summary_json),
        "competency_gaps": gaps,
        "settings": {
            k: v
            for k, v in _get_settings(db).items()
            if k in ("equivalence_weights", "equivalence_mode", "coverage_threshold", "partial_policy", "decision_bands", "pairing_thresholds")
        },
    }


@router.get("/{analysis_id}/mappings", response_model=list[OutcomeMappingOut])
def mappings(
    analysis_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    _analysis_or_403(db, user, analysis_id)
    return db.query(OutcomeMapping).filter(OutcomeMapping.analysis_id == analysis_id).all()


@router.post("/mappings/{mapping_id}/resolve", response_model=OutcomeMappingOut)
def resolve_mapping(
    mapping_id: int,
    body: OutcomeResolveIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    _require_analysis_operator(user)
    m = db.get(OutcomeMapping, mapping_id)
    if not m:
        raise HTTPException(404, "Mapping not found")
    _analysis_or_403(db, user, m.analysis_id)
    settings = _get_settings(db)
    partial_policy = settings.get("partial_policy", "treat_as_not_covered")
    from app.engines.learning_outcome_engine import resolve_binary_flag

    if m.coverage_status in ("auto_covered", "reviewer_covered"):
        auto: bool | None = True
    elif m.coverage_status == "auto_not_covered":
        auto = False
    else:
        # unresolved_* or partial_* statuses carry no automatic decision
        auto = None
    flag, source = resolve_binary_flag(auto, body.covered, body.partial_support, partial_policy)
    if body.covered is True:
        m.coverage_status = "reviewer_covered"
    elif body.covered is False:
        m.coverage_status = "reviewer_not_covered"
    elif source == "auto_threshold" and auto is not None:
        m.coverage_status = "auto_covered" if auto else "auto_not_covered"
    elif (
        flag is None
        and m.coverage_status == "pending_faculty_adjudication"
        and body.partial_support is None
    ):
        # No reviewer value and no partial evidence submitted: an
        # un-adjudicated suggestion stays pending — never re-labelled.
        pass
    else:
        m.coverage_status = source
    m.covered_flag = flag
    m.resolved_for_calc = flag is not None
    m.partial_support = body.partial_support
    m.reviewer_notes = body.reviewer_notes
    analysis = db.get(Analysis, m.analysis_id)
    if analysis:
        if m.pair_id is not None:
            # Pair-scoped: reviewer decisions never recompute other pairs.
            cov = compute_coverage_for_analysis(
                db, analysis, partial_policy, pair_id=m.pair_id
            )
            pair = db.get(AnalysisPair, m.pair_id)
            if pair is not None:
                pair.coverage_json = json.dumps(cov)
                # D13: coverage is an Eq.5 input — rescore Eq.5 and the
                # recommendation so no stale score survives the decision.
                recompute_pair_after_review(db, analysis, pair)
            if analysis.pairs and analysis.pairs[0].id == m.pair_id:
                analysis.coverage_json = json.dumps(cov)
            _refresh_summary(db, analysis)
        else:
            # Legacy single-pair analysis rows.
            cov = compute_coverage_for_analysis(db, analysis, partial_policy)
            analysis.coverage_json = json.dumps(cov)
            if analysis.pairs:
                recompute_pair_after_review(db, analysis, analysis.pairs[0])
                _refresh_summary(db, analysis)
    db.commit()
    db.refresh(m)
    return m


@router.post("/{analysis_id}/recompute-coverage")
def recompute_coverage(
    analysis_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    _require_analysis_operator(user)
    obj = _analysis_or_403(db, user, analysis_id)
    settings = _get_settings(db)
    partial_policy = settings.get("partial_policy", "treat_as_not_covered")
    if obj.pairs:
        for pair in obj.pairs:
            cov = compute_coverage_for_analysis(
                db, obj, partial_policy, pair_id=pair.id
            )
            pair.coverage_json = json.dumps(cov)
            # D13: same dependent-field refresh as the resolve endpoint.
            recompute_pair_after_review(db, obj, pair)
        if obj.pairs[0].coverage_json:
            obj.coverage_json = obj.pairs[0].coverage_json
        _refresh_summary(db, obj)
        db.commit()
        return json.loads(obj.coverage_json or "{}")
    cov = compute_coverage_for_analysis(db, obj, partial_policy)
    obj.coverage_json = json.dumps(cov)
    db.commit()
    return cov


def _intel_side(
    db: Session, record_id: int | None, role: str
) -> dict:
    """Read-only syllabus provenance + detailed content for one pair side."""
    if record_id is None:
        return {"role": role, "linked": False, "reason": "Record not found"}
    record = db.get(AcademicRecord, record_id)
    if record is None:
        return {"role": role, "linked": False, "reason": "Record not found"}
    version = db.get(CourseVersion, record.course_version_id)
    if version is None:
        return {"role": role, "linked": False, "reason": "Course version not found"}
    code = version.course.course_code if version.course else None
    title = version.title
    linked = syllabus_course_for_version(db, version)
    base = {
        "role": role,
        "course_version_id": version.id,
        "course_code": code,
        "course_title": title,
        "learning_outcome_count": len(version.outcomes),
    }
    if linked is None:
        base["linked"] = False
        base["reason"] = (
            "Detailed syllabus / learning outcomes unavailable for this "
            "course (structure-only record)."
        )
        return base
    document = linked.document
    base["linked"] = True
    base["syllabus"] = {
        "syllabus_course_id": linked.id,
        "course_name": linked.course_name,
        "authority_class": linked.authority_class,
        "provisional": linked.authority_class.startswith("ai_reconstructed"),
        "document_year": document.year if document else None,
        "file_name": document.file_name if document else None,
        "sha256": document.sha256 if document else None,
        "page_count": document.page_count if document else None,
        "semester_number": linked.semester_number,
        "credits": linked.credits,
        "structure_match_status": linked.structure_match_status,
        "objectives_text": linked.objectives_text,
        "prerequisites_text": linked.prerequisites_text,
        "textbooks_text": linked.textbooks_text,
        "reconstruction_note": linked.reconstruction_note,
        "module_count": len(linked.modules),
        "modules": [
            {
                "module_index": m.module_index,
                "module_type": m.module_type,
                "title": m.title,
                "hours": m.hours,
            }
            for m in linked.modules
        ],
        "outcomes": [
            {
                "outcome_code": o.outcome_code,
                "description": o.description,
                "bloom_level": o.bloom_level,
                "bloom_inferred": o.bloom_inferred,
                "source_page": o.source_page,
            }
            for o in sorted(linked.outcomes, key=lambda o: o.outcome_code)
        ],
    }
    return base


def _stored_eq5(pair: AnalysisPair) -> dict:
    stored: dict = {}
    if pair.equivalence_json:
        try:
            stored = json.loads(pair.equivalence_json)
        except (ValueError, TypeError):
            stored = {}
    return {
        "eq5_status": pair.eq5_status,
        "eq5_score": pair.eq5_score,
        "pair_status": pair.pair_status,
        "auto_approved": pair.auto_approved,
        "S_pre_detail": stored.get("S_pre_detail"),
        "equation5": stored.get("equation5"),
    }


@router.get("/pairs/{pair_id}/prerequisites")
def get_pair_prerequisites(
    pair_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Evidence-linked prerequisite (S_pre) view for one pair — READ-ONLY.

    Returns every documented prerequisite criterion with its advisory
    source-course candidates (suggestion only), the stored reviewer
    assessment (status + provenance + evidence state) and the live S_pre
    computed with the existing prerequisite formula. Nothing is written and
    no satisfaction is inferred from similar course names.
    """
    pair = _pair_or_403(db, user, pair_id)
    detail = pair_prerequisite_detail(db, pair)
    detail["stored_eq5"] = _stored_eq5(pair)
    return detail


@router.post("/pairs/{pair_id}/prerequisites/assess", status_code=201)
def post_pair_prerequisite_assess(
    pair_id: int,
    body: PrerequisiteAssessIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Store ONE reviewer prerequisite decision and re-propagate S_pre into
    the pair's Eq.5 (strict mode: non-final criteria keep INCOMPLETE).

    ``satisfied=true`` needs a linked SOURCE record that passes the
    verified-pass evidence gate; otherwise the decision is stored as
    ``provisional`` and does not count. No credit approval happens here.
    """
    _require_analysis_operator(user)
    pair = _pair_or_403(db, user, pair_id)
    try:
        detail = assess_pair_prerequisite(
            db,
            pair,
            criterion=body.criterion,
            satisfied=body.satisfied,
            source_record_id=body.source_record_id,
            reviewer=body.reviewer,
            notes=body.notes,
        )
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    detail["stored_eq5"] = _stored_eq5(pair)
    return detail


@router.post("/pairs/{pair_id}/prerequisites/aspects/assess", status_code=201)
def post_pair_prerequisite_aspect_assess(
    pair_id: int,
    body: PrerequisiteAspectAssessIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Store ONE reviewer decision for ONE aspect of ONE prerequisite criterion.

    Compound prerequisites are reviewed aspect by aspect, each with its own
    linked source-course evidence. The existing verified-pass gate still
    applies (unverified evidence stays provisional) and no credit is approved.
    """
    _require_analysis_operator(user)
    pair = _pair_or_403(db, user, pair_id)
    try:
        result = assess_prerequisite_aspect(
            db,
            pair,
            criterion=body.criterion,
            aspect=body.aspect,
            source_record_id=body.source_record_id,
            decision=body.decision,
            reviewer=body.reviewer,
            justification_note=body.justification_note,
            notes=body.notes,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    detail = result.pop("detail", None) or pair_prerequisite_detail(db, pair)
    detail["stored_eq5"] = _stored_eq5(db.get(AnalysisPair, pair_id))
    return {**result, **detail}


@router.get("/pairs/{pair_id}/syllabus-intel")
def pair_syllabus_intel(
    pair_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Detailed-syllabus intelligence for one analysis pair (read-only).

    Returns both sides' linked syllabus provenance and content (Semester 3
    only; Semester 1-2 sides report the honest 'unavailable' reason) plus
    advisory AI recommendations for audited registry pairs. Recommendations
    never approve credit — faculty decisions remain the only authority.
    """
    pair = _pair_or_403(db, user, pair_id)
    analysis = db.get(Analysis, pair.analysis_id)
    source = _intel_side(db, pair.source_record_id, "source")
    target = _intel_side(db, pair.target_record_id, "target")

    ai: dict = {
        "available": False,
        "reason": (
            "Detailed syllabus unavailable for one or both sides of this pair."
        ),
    }
    if source.get("linked") and target.get("linked"):
        registry_pair = next(
            (
                p
                for p in PAIRS
                if p.source_code.upper() == (pair.source_code or "").upper()
                and p.target_code.upper() == (pair.target_code or "").upper()
            ),
            None,
        )
        if registry_pair is None:
            ai = {
                "available": False,
                "reason": (
                    "Not an audited registry pair — AI recommendations are "
                    "generated only for the audited 2023→2026 course pairs."
                ),
            }
        else:
            src_year = source["syllabus"]["document_year"]
            tgt_year = target["syllabus"]["document_year"]
            if src_year != registry_pair.source_year or tgt_year != registry_pair.target_year:
                ai = {
                    "available": False,
                    "reason": (
                        "Syllabus document years do not match the audited "
                        "pair scope."
                    ),
                }
            else:
                try:
                    recommendations = generate_recommendations(db, registry_pair)
                except Exception as exc:  # engine needs a graceful reason
                    recommendations = []
                    ai = {
                        "available": False,
                        "reason": (
                            f"Recommendation engine could not run for this "
                            f"pair: {exc}"
                        ),
                    }
                if recommendations:
                    by_status: dict[str, int] = {}
                    for row in recommendations:
                        status = row.get("recommendation") or "unknown"
                        by_status[status] = by_status.get(status, 0) + 1
                    ai = {
                        "available": True,
                        "pair_id": registry_pair.pair_id,
                        "kind": registry_pair.kind,
                        "credit_bearing": registry_pair.credit_bearing,
                        "audit_class": registry_pair.audit_class,
                        "audit_reference": registry_pair.audit_reference,
                        "rationale": registry_pair.rationale,
                        "label": recommendations[0].get("label"),
                        "disclaimer": recommendations[0].get("disclaimer"),
                        "summary": {
                            "total_target_outcomes": len(recommendations),
                            "by_recommendation": by_status,
                        },
                        "recommendations": recommendations,
                    }

    return {
        "pair_id": pair.id,
        "analysis_id": pair.analysis_id,
        "case_id": analysis.case_id if analysis else None,
        "source_code": pair.source_code,
        "target_code": pair.target_code,
        "pair_status": pair.pair_status,
        "auto_approved": pair.auto_approved,
        "requires_faculty_review": pair.requires_faculty_review,
        "source": source,
        "target": target,
        "ai_recommendations": ai,
        "note": (
            "AI recommendations are advisory evidence only — they never "
            "approve credit. Faculty Covered / Not Covered / Unresolved "
            "decisions remain the only authority."
        ),
        "provisional_warning": (
            "The 2026 detailed syllabus is an AI-reconstructed PROVISIONAL "
            "draft — not university verified."
        ),
    }
