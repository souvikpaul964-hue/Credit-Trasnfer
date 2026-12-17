from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import (
    Competency,
    CompetencyAssessment,
    CompetencyGap,
    CompetencyRequirement,
    CourseVersion,
    LearningOutcome,
    StudentCase,
    SyllabusCourse,
    User,
)
from app.schemas import (
    AssessmentIn,
    AssessmentOut,
    CompetencyGapOut,
    CompetencyIn,
    CompetencyOut,
    CompetencyRequirementIn,
    CompetencyRequirementOut,
    CompetencyRequirementPatch,
    GapComputeIn,
)
from app.engines.competency_engine import compute_gap_row, latest_demonstrated_level
from app.services.analysis_service import compute_and_store_gaps, _get_settings

router = APIRouter(
    tags=["competencies"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


def _with_comp(gaps, db: Session):
    """Attach competency code/name + target-course association + provenance."""
    ids = {g.competency_id for g in gaps}
    comps = {c.id: c for c in db.query(Competency).filter(Competency.id.in_(ids)).all()} if ids else {}
    req_ids = {g.requirement_id for g in gaps if g.requirement_id}
    reqs = (
        {r.id: r for r in db.query(CompetencyRequirement).filter(CompetencyRequirement.id.in_(req_ids)).all()}
        if req_ids else {}
    )
    cv_ids = {r.course_version_id for r in reqs.values()}
    cvs = (
        {v.id: v for v in db.query(CourseVersion).filter(CourseVersion.id.in_(cv_ids)).all()}
        if cv_ids else {}
    )
    out_ids = {r.outcome_id for r in reqs.values() if r.outcome_id}
    outs = (
        {o.id: o for o in db.query(LearningOutcome).filter(LearningOutcome.id.in_(out_ids)).all()}
        if out_ids else {}
    )
    syl_ids = {v.syllabus_course_id for v in cvs.values() if v.syllabus_course_id}
    syls = (
        {s.id: s for s in db.query(SyllabusCourse).filter(SyllabusCourse.id.in_(syl_ids)).all()}
        if syl_ids else {}
    )
    # Phase 4: advisory evolution context per target course (read-only).
    from app.services.evolution_advisory import evolution_context_for_pair

    _evo_by_course: dict[str, dict] = {}
    _analysis_ids = {g.analysis_id for g in gaps if g.analysis_id}
    if _analysis_ids:
        from app.models import Analysis

        for _an in db.query(Analysis).filter(Analysis.id.in_(_analysis_ids)).all():
            for _pair in _an.pairs or []:
                if _pair.target_code and getattr(_pair, "evolution_json", None):
                    _code_key = _pair.target_code.strip().upper()
                    if _code_key not in _evo_by_course:
                        _ctx = evolution_context_for_pair(_pair.evolution_json)
                        if _ctx:
                            _evo_by_course[_code_key] = _ctx
    for g in gaps:
        c = comps.get(g.competency_id)
        g.competency_code = c.code if c else None
        g.competency_name = c.name if c else None
        r = reqs.get(g.requirement_id)
        v = cvs.get(r.course_version_id) if r else None
        o = outs.get(r.outcome_id) if r else None
        sc = syls.get(v.syllabus_course_id) if v else None
        g.course_version_id = v.id if v else None
        g.course_code = getattr(v.course, "course_code", None) if v else None
        g.course_title = (
            (getattr(v, "title", None) or getattr(v.course, "title", None)) if v else None
        )
        g.outcome_id = o.id if o else None
        g.outcome_code = o.outcome_code if o else None
        g.requirement_scope = "outcome-linked" if (r and r.outcome_id) else "course-level"
        g.syllabus_authority_class = getattr(sc, "authority_class", None) if sc else None
        g.syllabus_provenance_note = (
            f"syllabus record #{sc.id} authority_class={sc.authority_class}"
            if sc else "no syllabus linkage"
        )
        g.evolution_context = _evo_by_course.get((g.course_code or "").strip().upper()) if g.course_code else None
    return gaps


@router.get("", response_model=list[CompetencyOut])
def list_competencies(db: Session = Depends(get_db)):
    return db.query(Competency).order_by(Competency.id).all()


@router.post("", response_model=CompetencyOut, status_code=201)
def create_competency(
    body: CompetencyIn,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    if db.query(Competency).filter(Competency.code == body.code).first():
        raise HTTPException(400, "code exists")
    obj = Competency(**body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.get("/requirements", response_model=list[CompetencyRequirementOut])
def list_requirements(db: Session = Depends(get_db), course_version_id: int | None = None):
    q = db.query(CompetencyRequirement)
    if course_version_id is not None:
        q = q.filter(CompetencyRequirement.course_version_id == course_version_id)
    return q.all()


@router.post("/requirements", response_model=CompetencyRequirementOut, status_code=201)
def create_requirement(
    body: CompetencyRequirementIn,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    """Store ONE logical requirement per (competency, target course, outcome).

    Re-submitting the same combination is an explicit conflict (409) — it
    must never create a second row, because every stored requirement yields
    its own Eq. 6 gap row.
    """
    existing = (
        db.query(CompetencyRequirement)
        .filter(
            CompetencyRequirement.competency_id == body.competency_id,
            CompetencyRequirement.course_version_id == body.course_version_id,
            CompetencyRequirement.outcome_id == body.outcome_id,
        )
        .order_by(CompetencyRequirement.id)
        .first()
    )
    if existing is not None:
        raise HTTPException(
            409,
            f"A requirement for this competency on this target course already "
            f"exists (id {existing.id}, required level {existing.required_level}, "
            f"criticality {existing.criticality}, urgency {existing.urgency}). "
            "Duplicate logical requirements are rejected — recompute gaps "
            "instead of adding the same requirement again.",
        )
    obj = CompetencyRequirement(**body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.patch("/requirements/{requirement_id}", response_model=CompetencyRequirementOut)
def update_requirement(
    requirement_id: int,
    body: CompetencyRequirementPatch,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.require_admin),
):
    """Update levels or retire/reactivate a requirement (Phase 3 lifecycle).

    Retirement is `is_active=False`, never a delete: stored Eq.6 gap rows
    keep pointing at this row as their provenance. A substantive change
    writes an append-only config revision and marks affected analyses
    stale so they can never be published against superseded requirements.
    """
    from app.models import AcademicRecord
    from app.services.analysis_state import mark_cases_stale, record_config_revision

    obj = db.get(CompetencyRequirement, requirement_id)
    if obj is None:
        raise HTTPException(404, "Requirement not found")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return obj
    old = {
        "required_level": obj.required_level,
        "criticality": obj.criticality,
        "urgency": obj.urgency,
        "is_active": bool(obj.is_active),
    }
    changed = {k: v for k, v in changes.items() if old.get(k) != v}
    if not changed:
        return obj
    for field, value in changed.items():
        setattr(obj, field, value)
    record_config_revision(
        db,
        f"competency_requirement:{obj.id}",
        old,
        {**old, **changed},
        actor=user,
    )
    case_ids = {
        cid
        for (cid,) in db.query(CompetencyGap.case_id)
        .filter(CompetencyGap.requirement_id == obj.id)
        .distinct()
        .all()
    }
    case_ids |= {
        cid
        for (cid,) in db.query(AcademicRecord.case_id)
        .filter(
            AcademicRecord.course_version_id == obj.course_version_id,
            AcademicRecord.role == "target",
        )
        .distinct()
        .all()
    }
    mark_cases_stale(
        db, case_ids, f"competency requirement changed: #{obj.id} ({sorted(changed)})"
    )
    db.commit()
    db.refresh(obj)
    return obj


@router.get("/gaps", response_model=list[CompetencyGapOut])
def list_gaps(
    db: Session = Depends(get_db),
    case_id: int | None = None,
    analysis_id: int | None = None,
    user: User = Depends(auth_lib.get_current_user),
):
    q = db.query(CompetencyGap)
    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
        q = q.filter(CompetencyGap.case_id == case_id)
    else:
        q = auth_lib.apply_case_filter(q, CompetencyGap, db, user)
    if analysis_id is not None:
        q = q.filter(CompetencyGap.analysis_id == analysis_id)
    return _with_comp(q.all(), db)


@router.get("/graph")
def get_competency_graph(
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
    curriculum_version_id: int | None = None,
    programme_id: int | None = None,
    include_inactive: bool = False,
):
    """Canonical graph projection (Phase 5). Read-only; recomputed per request."""
    from app.services.competency_graph import build_graph

    return build_graph(
        db,
        curriculum_version_id=curriculum_version_id,
        programme_id=programme_id,
        include_inactive=include_inactive,
    )


@router.get("/graph/dependencies")
def get_graph_dependencies(
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
    course_version_id: int | None = None,
    case_id: int | None = None,
    max_depth: int = 12,
):
    """Dependency traversal for a target course version (Phase 5)."""
    from app.services.competency_graph import traverse_dependencies

    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
    if course_version_id is None:
        raise HTTPException(422, "course_version_id is required")
    result = traverse_dependencies(
        db,
        target_course_version_id=course_version_id,
        case_id=case_id,
        max_depth=max(0, min(int(max_depth), 12)),
    )
    if result.get("status") == "not_found":
        raise HTTPException(404, "course version not found")
    return result


@router.post("/gaps/compute", response_model=list[CompetencyGapOut])
def recompute_gaps(
    body: GapComputeIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    case = auth_lib.ensure_case_access(db, user, body.case_id)
    analysis = None
    if body.analysis_id:
        analysis = next((a for a in case.analyses if a.id == body.analysis_id), None)
    else:
        analysis = case.analyses[-1] if case.analyses else None
    if not analysis:
        raise HTTPException(400, "Run a credit-transfer analysis first")
    # Eq.6 requirements are joined against the target course versions of the
    # SELECTED analysis's pairs (never the first target record of the case).
    from app.services.analysis_service import _loads, _pair_target_versions

    target_versions = _pair_target_versions(db, analysis)
    if not target_versions:
        raise HTTPException(
            400,
            "The selected analysis has no target pairs — run the credit-transfer "
            "analysis for this case first, then recompute gaps.",
        )

    coverage = _loads(analysis.coverage_json) or {}
    compute_and_store_gaps(db, case, analysis, target_versions, coverage)
    db.commit()
    return _with_comp([g for g in case.competency_gaps if g.analysis_id == analysis.id], db)


@router.post("/assessments", response_model=AssessmentOut, status_code=201)
def create_assessment(
    body: AssessmentIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    auth_lib.ensure_case_access(db, user, body.case_id)
    if not db.get(Competency, body.competency_id):
        raise HTTPException(404, "Competency not found")
    _outcome = (body.validation_outcome or "pending").strip().lower()
    if _outcome not in ("pending", "sufficient", "insufficient"):
        raise HTTPException(
            400, "validation_outcome must be pending, sufficient, or insufficient"
        )
    if _outcome == "sufficient" and user.role not in ("admin", "faculty"):
        # Governance: a student may submit evidence for validation but may
        # never self-authorize it as sufficient. Downgrade to pending so
        # gap recalculation below cannot consume it.
        body = body.model_copy(update={"validation_outcome": "pending"})
    obj = CompetencyAssessment(**body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    # Recalculate matching gaps
    gaps = (
        db.query(CompetencyGap)
        .filter(
            CompetencyGap.case_id == body.case_id,
            CompetencyGap.competency_id == body.competency_id,
        )
        .all()
    )
    for g in gaps:
        # D6: only a validated-sufficient assessment demonstrates proficiency.
        # Pending / insufficient assessments never lower a gap or erase it.
        if body.demonstrated_proficiency is None:
            continue
        if (body.validation_outcome or "pending") != "sufficient":
            continue
        g.demonstrated_level = body.demonstrated_proficiency
        g.evidence_source = body.evidence_notes or body.assessment_type
        row = compute_gap_row(
            {"id": g.competency_id, "code": "", "name": "", "subject_area": None},
            {
                "required_level": g.required_level,
                "criticality": g.criticality,
                "urgency": g.urgency,
            },
            body.demonstrated_proficiency,
            evidence_source=g.evidence_source,
        )
        g.gap_status = row["gap_status"]
        g.raw_gap = row["raw_gap"]
        g.normalized_severity = row["normalized_severity"]
        g.priority_score = row["priority_score"]
        if g.gap_status == "no_gap_assessed":
            g.validation_status = "validated"
        elif g.gap_status == "assessed_gap":
            g.validation_status = "still_gap"
    db.commit()
    return obj


@router.get("/assessments", response_model=list[AssessmentOut])
def list_assessments(
    db: Session = Depends(get_db),
    case_id: int | None = None,
    user: User = Depends(auth_lib.get_current_user),
):
    q = db.query(CompetencyAssessment)
    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
        q = q.filter(CompetencyAssessment.case_id == case_id)
    else:
        q = auth_lib.apply_case_filter(q, CompetencyAssessment, db, user)
    return q.all()


@router.get("/gaps/preview")
def preview_gap(competency_id: int, required_level: float, demonstrated_level: float | None = None):
    row = compute_gap_row(
        {"id": competency_id, "code": "?", "name": "?", "subject_area": None},
        {"required_level": required_level, "criticality": 3, "urgency": 3},
        demonstrated_level,
    )
    return row
