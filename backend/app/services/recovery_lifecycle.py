"""Phase 7: recovery lifecycle transitions and competency-validation bridge.

Single home for the transitions that turn proposed recovery work into
authorized obligations and faculty assessments into competency evidence:

- ``authorize_plan`` — faculty authorization of a proposed plan. Only items
  confirmed here become mandatory obligations; authorizing a revision
  supersedes the plan it replaces.
- ``create_revision_plan`` — adaptive re-proposal after an insufficient
  assessment, scoped to competencies that remain unresolved (never a blind
  repeat of the whole previous plan).
- ``record_competency_validation`` — bridges the two pre-existing assessment
  tracks: a faculty ``RecoveryAssessment`` on an item with authorized
  criteria records a ``CompetencyAssessment`` and re-evaluates stored
  Eq.6 gaps. Submission completion alone never validates a competency, and
  missing criteria block confirmed validation (§11).

The service never invents criteria, scores, deadlines or attempt limits;
missing configuration is reported as an explicit status.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.models import (
    CompetencyAssessment,
    CompetencyGap,
    RecoveryAssessment,
    RecoveryItem,
    RecoveryPlan,
    StudentCase,
    User,
    utcnow,
)


def _is_demo_case(case: StudentCase) -> bool:
    return bool(getattr(case, "is_illustrative_demo", False))


def _verify_selection_current(db: Session, case: Optional[StudentCase], plan: RecoveryPlan) -> None:
    """Phase 7 §5: authorization must not bind to a stale pathway selection.

    The selection must still be the case's active selection, and the exact
    candidate the faculty reviewed (same pathway_id and selected options)
    must still exist in the recomputed Phase 6 context. A changed context
    requires fresh faculty review + selection, never silent obligations.
    """
    from app.models import PathwaySelection

    selection = db.get(PathwaySelection, plan.pathway_selection_id)
    if selection is None or selection.case_id != plan.case_id:
        raise ValueError("The pathway selection bound to this plan no longer exists")
    if selection.selection_status != "selected":
        raise ValueError(
            "The pathway selection bound to this plan has been superseded — "
            "review the current pathway selection before authorizing recovery"
        )
    if case is None:
        raise ValueError("Case for this recovery plan no longer exists")
    from app.services.pathway_service import build_pathway_recommendations

    context = build_pathway_recommendations(db, case)
    if context.get("error"):
        raise ValueError("Current pathway context is unavailable — cannot verify the selection")
    candidates = (context.get("case_pathway") or {}).get("candidate_pathways") or []
    candidate = next(
        (c for c in candidates if c.get("pathway_id") == selection.pathway_id), None
    )
    if candidate is None:
        raise ValueError(
            "The selected pathway is no longer among the current candidates — "
            "the academic context changed since review"
        )
    import json as _json

    try:
        stored_options = _json.loads(selection.selected_options_json or "{}")
    except (TypeError, ValueError):
        stored_options = {}
    if stored_options and candidate.get("selected_options") != stored_options:
        raise ValueError(
            "The selected pathway's options changed since faculty review — "
            "review the current candidates and select again before authorizing"
        )


def authorize_plan(
    db: Session,
    plan: RecoveryPlan,
    user: User,
    item_ids: Optional[list[int]] = None,
) -> RecoveryPlan:
    """Authorize a proposed plan, confirming the given items as obligations.

    ``item_ids=None`` confirms every item on the plan. Items not confirmed
    stay non-mandatory. Authorizing a revision supersedes its predecessor.
    Demo cases can never create production obligations.
    """
    case = db.get(StudentCase, plan.case_id)
    if case is not None and _is_demo_case(case):
        raise ValueError(
            "Illustrative/demo cases cannot create production recovery obligations"
        )
    if plan.status == "superseded":
        raise ValueError("A superseded recovery plan cannot be authorized")
    if plan.status == "authorized":
        raise ValueError("Recovery plan is already authorized")
    if plan.pathway_selection_id:
        _verify_selection_current(db, case, plan)
    items = list(plan.items)
    if item_ids is not None:
        known = {item.id for item in items}
        unknown = [i for i in item_ids if i not in known]
        if unknown:
            raise ValueError(f"Item(s) not on this plan: {unknown}")
        chosen = set(item_ids)
    else:
        chosen = {item.id for item in items}
    for item in items:
        item.mandatory = item.id in chosen
    plan.status = "authorized"
    plan.authorized_by = user.id
    plan.authorized_by_username = user.username
    plan.authorized_at = utcnow()
    if plan.supersedes_id:
        old = db.get(RecoveryPlan, plan.supersedes_id)
        if old is not None and old.status != "superseded":
            old.status = "superseded"
    db.flush()
    auth_lib.record_event(
        db,
        plan.case_id,
        "plan_authorized",
        user,
        {
            "plan_id": plan.id,
            "mandatory_item_ids": sorted(chosen),
            "supersedes_plan_id": plan.supersedes_id,
            "pathway_selection_id": plan.pathway_selection_id,
        },
    )
    db.commit()
    db.refresh(plan)
    return plan


def create_revision_plan(
    db: Session, case: StudentCase, source_plan: RecoveryPlan
) -> Optional[RecoveryPlan]:
    """Propose a revised plan for competencies still unresolved.

    Reuses the canonical generation path restricted to unresolved gaps.
    The revision is only ever ``proposed`` — it becomes obligations solely
    through ``authorize_plan`` (which supersedes the source plan).
    """
    from app.services.analysis_service import generate_recovery_plan

    revision = generate_recovery_plan(
        db,
        case.id,
        analysis_id=source_plan.analysis_id,
        only_unresolved=True,
        supersedes_id=source_plan.id,
        pathway_selection_id=source_plan.pathway_selection_id,
    )
    if revision is None or not revision.items:
        # Nothing remains unresolved: an empty revision plan must never be
        # persisted as if it were a proposal (and repeated calls stay clean).
        if revision is not None:
            db.delete(revision)
            db.commit()
        return None
    return revision


def _recompute_gaps_for_competency(
    db: Session, case_id: int, competency_id: int, assessment: CompetencyAssessment
) -> None:
    """Mirror competencies.create_assessment: a validated-sufficient result
    re-evaluates every stored gap row for (case, competency) via Eq.6."""
    from app.engines.competency_engine import compute_gap_row

    gaps = (
        db.query(CompetencyGap)
        .filter(
            CompetencyGap.case_id == case_id,
            CompetencyGap.competency_id == competency_id,
        )
        .all()
    )
    for g in gaps:
        demonstrated = assessment.demonstrated_proficiency
        if demonstrated is None:
            continue
        g.demonstrated_level = demonstrated
        g.evidence_source = assessment.evidence_notes or assessment.assessment_type
        row = compute_gap_row(
            {"id": g.competency_id, "code": "", "name": "", "subject_area": None},
            {
                "required_level": g.required_level,
                "criticality": g.criticality,
                "urgency": g.urgency,
            },
            demonstrated,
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
    db.flush()


def record_competency_validation(
    db: Session,
    case: StudentCase,
    item: RecoveryItem,
    recovery_assessment: RecoveryAssessment,
    assessor: User,
) -> dict[str, Any]:
    """Record the competency-track consequence of a faculty assessment.

    Returns an explicit status; only ``sufficient`` assessments judged
    against the item's authorized criteria validate a competency. The
    demonstrated proficiency recorded for a sufficient result is the
    requirement floor (the gap's required level) — no finer proficiency
    is invented from a binary faculty judgement or an unmapped score.
    """
    if _is_demo_case(case):
        return {"status": "skipped_demo_case"}
    if not item.competency_id:
        return {"status": "no_competency_on_item"}
    gap: Optional[CompetencyGap] = None
    if item.gap_id:
        candidate = db.get(CompetencyGap, item.gap_id)
        if candidate is not None and candidate.case_id == case.id:
            gap = candidate
    criteria = (item.assessment_criteria or "").strip()
    outcome = recovery_assessment.outcome

    if outcome == "sufficient":
        if not criteria:
            return {"status": "missing_assessment_criteria"}
        if gap is None or gap.required_level is None:
            return {"status": "missing_required_level"}
        assessment = CompetencyAssessment(
            case_id=case.id,
            competency_id=item.competency_id,
            assessment_type=item.activity_type or "bridge_task",
            rubric=criteria,
            required_score=None,
            demonstrated_result=recovery_assessment.score,
            demonstrated_proficiency=float(gap.required_level),
            assessment_date=date.today().isoformat(),
            reviewer=assessor.username,
            evidence_notes=recovery_assessment.explanation,
            validation_outcome="sufficient",
        )
        db.add(assessment)
        db.flush()
        _recompute_gaps_for_competency(db, case.id, item.competency_id, assessment)
        return {
            "status": "validated",
            "competency_assessment_id": assessment.id,
            "demonstrated_proficiency": float(gap.required_level),
        }

    # insufficient: preserve the attempt historically; no proficiency is
    # inferred (a binary judgement cannot fabricate a level, and Eq.6/D6
    # consume only sufficient results as demonstrated evidence).
    assessment = CompetencyAssessment(
        case_id=case.id,
        competency_id=item.competency_id,
        assessment_type=item.activity_type or "bridge_task",
        rubric=criteria or None,
        required_score=None,
        demonstrated_result=recovery_assessment.score,
        demonstrated_proficiency=None,
        assessment_date=date.today().isoformat(),
        reviewer=assessor.username,
        evidence_notes=recovery_assessment.explanation,
        validation_outcome="insufficient",
    )
    db.add(assessment)
    db.flush()
    if gap is not None and gap.gap_status == "assessed_gap":
        gap.validation_status = "still_gap"
        db.flush()
    return {
        "status": "still_gap",
        "competency_assessment_id": assessment.id,
    }
