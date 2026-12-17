"""Phase 3: recovery (bridge) task views shared by the recovery and
decision APIs.

Submission state and verified competency state are always reported as two
separate facts: a student submission never verifies a task, only a faculty
assessment does — and only the LATEST assessment decides.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import CompetencyAssessment, CompetencyGap, RecoveryItem, RecoveryPlan
from app.services.decision_service import item_state


def _submission_view(sub, assessments_by_submission: dict[int, list]) -> dict[str, Any]:
    rows = sorted(assessments_by_submission.get(sub.id, []), key=lambda a: a.id)
    return {
        "id": sub.id,
        "content": sub.content,
        "attachment_note": sub.attachment_note,
        "submitted_by": sub.submitted_by,
        "submitted_by_username": sub.submitted_by_username,
        "created_at": sub.created_at.isoformat() if sub.created_at else None,
        "assessments": [
            {
                "id": a.id,
                "outcome": a.outcome,
                "explanation": a.explanation,
                "score": a.score,
                "resubmission_requested": a.resubmission_requested,
                "assessed_by": a.assessed_by,
                "assessed_by_username": a.assessed_by_username,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in rows
        ],
    }


def task_view(db: Session, item: RecoveryItem) -> dict[str, Any]:
    st = item_state(db, item)
    plan: RecoveryPlan | None = item.plan
    comp = item.competency
    by_submission: dict[int, list] = {}
    for a in sorted(item.assessments, key=lambda x: x.id):
        by_submission.setdefault(a.submission_id, []).append(a)
    submissions = sorted(item.submissions, key=lambda s: s.id)
    # Phase 7: competency validation is a separate fact from task verification.
    competency_validation_status = None
    if item.competency_id and plan is not None:
        if not (item.assessment_criteria or "").strip():
            competency_validation_status = "missing_assessment_criteria"
        else:
            # Phase 8 §8 mirror of decision_service._competency_validated:
            # the latest applicable (sufficient|insufficient) assessment
            # governs, and a mandatory criterion requires the recorded
            # rubric to match it exactly (missing provenance fails closed).
            _latest = (
                db.query(CompetencyAssessment)
                .filter(
                    CompetencyAssessment.case_id == plan.case_id,
                    CompetencyAssessment.competency_id == item.competency_id,
                    CompetencyAssessment.validation_outcome.in_(("sufficient", "insufficient")),
                )
                .order_by(
                    CompetencyAssessment.assessment_date.desc(),
                    CompetencyAssessment.id.desc(),
                )
                .first()
            )
            _gap = db.get(CompetencyGap, item.gap_id) if item.gap_id else None
            _required = (
                _gap.required_level
                if _gap is not None and _gap.case_id == plan.case_id
                else None
            )
            _criteria_now = (item.assessment_criteria or "").strip()
            _rubric_recorded = (
                (_latest.rubric or "").strip()
                if _latest is not None and _latest.rubric
                else ""
            )
            _criteria_match = _rubric_recorded == _criteria_now if _criteria_now else True
            has_validated = (
                _latest is not None
                and _latest.validation_outcome == "sufficient"
                and _latest.demonstrated_proficiency is not None
                and _criteria_match
                and (
                    _required is None
                    or float(_latest.demonstrated_proficiency) >= float(_required)
                )
            )
            if has_validated:
                competency_validation_status = "validated"
            elif item.assessments:
                competency_validation_status = "still_gap"
            else:
                competency_validation_status = "pending"
    return {
        "id": item.id,
        "plan_id": item.plan_id,
        "plan_status": plan.status if plan else None,
        "competency_validation_status": competency_validation_status,
        "case_id": plan.case_id if plan else None,
        "analysis_id": plan.analysis_id if plan else None,
        "gap_id": item.gap_id,
        "competency_id": item.competency_id,
        "competency_code": comp.code if comp else None,
        "competency_name": comp.name if comp else None,
        "activity_type": item.activity_type,
        "title": item.title,
        "rationale": item.rationale,
        "learning_objective": item.learning_objective,
        "validation_method": item.validation_method,
        "prerequisites": item.prerequisites,
        "estimated_hours": item.estimated_hours,
        "priority_score": item.priority_score,
        "completion_status": item.completion_status,
        "assessment_criteria": item.assessment_criteria,
        "mandatory": item.mandatory,
        "submission_state": st["submission_state"],
        "verified": st["verified"],
        "resubmission_requested": st["resubmission_requested"],
        "submission_count": st["submission_count"],
        "assessment_count": st["assessment_count"],
        "submissions": [
            _submission_view(s, by_submission) for s in submissions
        ],
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def case_tasks(db: Session, case_id: int) -> list[dict[str, Any]]:
    rows = (
        db.query(RecoveryItem)
        .join(RecoveryPlan, RecoveryItem.plan_id == RecoveryPlan.id)
        .filter(RecoveryPlan.case_id == case_id)
        .order_by(RecoveryItem.id)
        .all()
    )
    return [task_view(db, item) for item in rows]
