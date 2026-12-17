from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field

from app import auth as auth_lib
from app.database import get_db
from app.models import (
    Analysis,
    CompetencyGap,
    CurriculumVersion,
    PathwaySelection,
    RecoveryAssessment,
    RecoveryItem,
    RecoveryPlan,
    RecoveryResource,
    RecoverySubmission,
    StudentCase,
    User,
)
from app.schemas import (
    RecoveryItemStatusIn,
    RecoveryPlanOut,
    RecoveryResourceIn,
    RecoveryResourceOut,
    RecoveryResourcePatch,
)
from app.services.analysis_service import generate_recovery_plan
from app.services.decision_service import item_state, latest_analysis
from app.services.recovery_lifecycle import (
    authorize_plan,
    create_revision_plan,
    record_competency_validation,
)
from app.services.recovery_task_service import case_tasks, task_view

router = APIRouter(
    tags=["recovery"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


class RecoveryPlanGenerateIn(BaseModel):
    """Scope the plan to ONE analysis so case/analysis context is preserved."""

    analysis_id: Optional[int] = None


class RecoveryTaskIn(BaseModel):
    """Phase 3: assigned faculty links a bridge task to a specific gap."""

    case_id: int
    gap_id: Optional[int] = None
    competency_id: Optional[int] = None
    title: str = Field(min_length=3, max_length=255)
    assessment_criteria: str = Field(
        min_length=3, max_length=4000,
        description="Rubric the student must satisfy for verification",
    )
    mandatory: bool = True
    rationale: Optional[str] = Field(None, max_length=4000)
    learning_objective: Optional[str] = Field(None, max_length=4000)
    validation_method: Optional[str] = Field(None, max_length=4000)
    estimated_hours: Optional[float] = Field(None, ge=0)
    analysis_id: Optional[int] = None


class RecoverySubmissionIn(BaseModel):
    """Phase 3: the student submits against one bridge task."""

    content: str = Field(min_length=1, max_length=8000)
    attachment_note: Optional[str] = Field(None, max_length=4000)


class RecoveryAssessmentIn(BaseModel):
    """Phase 3: the assigned faculty records one assessment of a submission."""

    outcome: str = Field(pattern="^(sufficient|insufficient)$")
    explanation: str = Field(min_length=3, max_length=8000)
    score: Optional[float] = None
    request_resubmission: bool = False


@router.get("/resources", response_model=list[RecoveryResourceOut])
def list_resources(
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    return db.query(RecoveryResource).order_by(RecoveryResource.id).all()


@router.post("/resources", response_model=RecoveryResourceOut, status_code=201)
def create_resource(
    body: RecoveryResourceIn,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    if body.curriculum_version_id is not None and db.get(
        CurriculumVersion, body.curriculum_version_id
    ) is None:
        raise HTTPException(422, "curriculum_version_id does not exist")
    obj = RecoveryResource(**body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.patch("/resources/{resource_id}", response_model=RecoveryResourceOut)
def update_resource(
    resource_id: int,
    body: RecoveryResourcePatch,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.require_admin),
):
    """Update catalogue fields or retire/reactivate a resource (Phase 3).

    Retirement is `is_active=False`, never a delete: existing plans keep
    their items; only NEW plan generation stops selecting the resource.
    Changes are audit-revisioned and affected analyses marked stale.
    """
    from app.services.analysis_state import mark_cases_stale, record_config_revision

    obj = db.get(RecoveryResource, resource_id)
    if obj is None:
        raise HTTPException(404, "Resource not found")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return obj
    if changes.get("curriculum_version_id") is not None and db.get(
        CurriculumVersion, changes["curriculum_version_id"]
    ) is None:
        raise HTTPException(422, "curriculum_version_id does not exist")
    fields = (
        "title", "activity_type", "topics", "competency_codes",
        "estimated_hours", "prerequisites", "learning_objective",
        "validation_method", "institution", "programme",
        "curriculum_version_id", "authority_class", "is_active",
    )
    old = {f: getattr(obj, f) for f in fields}
    if old.get("is_active") is not None:
        old["is_active"] = bool(old["is_active"])
    changed = {k: v for k, v in changes.items() if old.get(k) != v}
    if not changed:
        return obj
    for field, value in changed.items():
        setattr(obj, field, value)
    record_config_revision(db, f"recovery_resource:{obj.id}", old, {**old, **changed}, actor=user)
    case_ids = {
        cid
        for (cid,) in db.query(RecoveryPlan.case_id)
        .join(RecoveryItem, RecoveryItem.plan_id == RecoveryPlan.id)
        .filter(RecoveryItem.resource_id == obj.id)
        .distinct()
        .all()
    }
    mark_cases_stale(db, case_ids, f"recovery resource changed: #{obj.id} ({sorted(changed)})")
    db.commit()
    db.refresh(obj)
    return obj


@router.get("/plans", response_model=list[RecoveryPlanOut])
def list_plans(
    db: Session = Depends(get_db),
    case_id: int | None = None,
    analysis_id: int | None = None,
    user: User = Depends(auth_lib.get_current_user),
):
    q = db.query(RecoveryPlan)
    if case_id is not None:
        auth_lib.ensure_case_access(db, user, case_id)
        q = q.filter(RecoveryPlan.case_id == case_id)
    else:
        q = auth_lib.apply_case_filter(q, RecoveryPlan, db, user)
    if analysis_id is not None:
        q = q.filter(RecoveryPlan.analysis_id == analysis_id)
    return q.order_by(RecoveryPlan.id.desc()).all()


@router.post("/plans/generate/{case_id}", response_model=RecoveryPlanOut, status_code=201)
def generate(
    case_id: int,
    body: Optional[RecoveryPlanGenerateIn] = None,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    auth_lib.ensure_case_access(db, user, case_id)
    analysis_id = body.analysis_id if body else None
    if analysis_id is None:
        # Same-case default: the latest analysis of THIS case only.
        latest = (
            db.query(Analysis)
            .filter(Analysis.case_id == case_id)
            .order_by(Analysis.id.desc())
            .first()
        )
        analysis_id = latest.id if latest else None
    else:
        owner = db.get(Analysis, analysis_id)
        if owner is None or owner.case_id != case_id:
            raise HTTPException(400, "analysis_id not found for this case")
    # Phase 7: a generated plan binds to the faculty-selected pathway when
    # one is active — unselected candidates never create obligations.
    selection_id = None
    active_selection = (
        db.query(PathwaySelection)
        .filter(
            PathwaySelection.case_id == case_id,
            PathwaySelection.selection_status == "selected",
        )
        .first()
    )
    if active_selection is not None:
        selection_id = active_selection.id
    try:
        return generate_recovery_plan(
            db, case_id, analysis_id=analysis_id, pathway_selection_id=selection_id
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class RecoveryCriteriaIn(BaseModel):
    """Faculty-set authorized assessment criteria for one recovery item."""

    assessment_criteria: str = Field(min_length=3, max_length=4000)


@router.patch("/items/{item_id}/criteria", response_model=RecoveryPlanOut)
def set_item_criteria(
    item_id: int,
    body: RecoveryCriteriaIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Assigned faculty sets the rubric a submission will be judged against.

    Without criteria a sufficient assessment verifies the task but can
    never validate the underlying competency (Phase 7 §11).
    """
    item = db.get(RecoveryItem, item_id)
    if item is None:
        raise HTTPException(404, "Item not found")
    plan = db.get(RecoveryPlan, item.plan_id)
    if plan is None:
        raise HTTPException(404, "Item plan not found")
    _require_faculty_for_case(db, user, plan.case_id)
    if plan.status == "superseded":
        raise HTTPException(409, "This plan has been superseded")
    item.assessment_criteria = body.assessment_criteria
    db.commit()
    db.refresh(plan)
    return plan


class RecoveryAuthorizeIn(BaseModel):
    """Confirm obligations on a proposed plan (all items when omitted)."""

    item_ids: Optional[list[int]] = None


def _require_faculty_for_case(db: Session, user: User, case_id: int) -> StudentCase:
    case = auth_lib.ensure_case_access(db, user, case_id)
    if user.role not in ("faculty", "admin"):
        raise HTTPException(
            403, "Only the assigned faculty member or an administrator can do this"
        )
    return case


@router.post("/plans/{plan_id}/authorize", response_model=RecoveryPlanOut)
def authorize_recovery_plan(
    plan_id: int,
    body: Optional[RecoveryAuthorizeIn] = None,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Faculty authorization: proposed -> authorized (obligations confirmed).

    Students can never authorize their own plan. Authorizing a revision
    supersedes the plan it replaces; historical items stay readable.
    """
    plan = db.get(RecoveryPlan, plan_id)
    if plan is None:
        raise HTTPException(404, "Recovery plan not found")
    _require_faculty_for_case(db, user, plan.case_id)
    try:
        return authorize_plan(db, plan, user, (body.item_ids if body else None))
    except ValueError as exc:
        raise HTTPException(409, str(exc))


@router.post("/plans/{plan_id}/revise", response_model=RecoveryPlanOut, status_code=201)
def revise_recovery_plan(
    plan_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Propose a revision scoped to still-unresolved competencies.

    Idempotent for identical inputs: repeated calls return the same
    proposed revision instead of duplicating proposed obligations.
    """
    plan = db.get(RecoveryPlan, plan_id)
    if plan is None:
        raise HTTPException(404, "Recovery plan not found")
    case = _require_faculty_for_case(db, user, plan.case_id)
    if plan.status == "superseded":
        raise HTTPException(409, "A superseded plan cannot be revised")
    try:
        revision = create_revision_plan(db, case, plan)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if revision is None:
        raise HTTPException(409, "No unresolved competency requirements remain to revise")
    return revision


@router.patch("/items/{item_id}/status", response_model=RecoveryPlanOut)
def set_item_status(
    item_id: int,
    body: RecoveryItemStatusIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Study-progress tracking only — never verification.

    Students may move between not_started/in_progress; ``completed`` is
    reached solely through a sufficient faculty assessment. Superseded
    plans accept no further progress changes.
    """
    item = db.get(RecoveryItem, item_id)
    if not item:
        raise HTTPException(404, "Item not found")
    plan = db.get(RecoveryPlan, item.plan_id)
    if plan is not None:
        auth_lib.ensure_case_access(db, user, plan.case_id)
    if plan is not None and plan.status == "superseded":
        raise HTTPException(409, "This plan has been superseded — work on the current plan")
    if user.role == "student":
        if body.completion_status == "completed":
            raise HTTPException(
                403,
                "Completion is recorded by faculty assessment, not by student self-report",
            )
        if item_state(db, item)["verified"]:
            raise HTTPException(409, "This task is already verified")
    item.completion_status = body.completion_status
    db.commit()
    db.refresh(plan)
    return plan


# ----- Phase 3: bridge tasks, submissions, assessments -----------------------


@router.get("/case/{case_id}")
def recovery_case_tasks(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Every bridge task of one case with submission + verified state."""
    auth_lib.ensure_case_access(db, user, case_id)
    return {"case_id": case_id, "tasks": case_tasks(db, case_id)}


@router.post("/tasks", status_code=201)
def link_bridge_task(
    body: RecoveryTaskIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Assigned faculty links a bridge task to a specific competency gap.

    Duplicate prevention happens HERE (not in plan generation): while an
    unverified task already exists for the same gap, linking again is a
    clean 409. Plan generation is deterministic/idempotent per Phase 7.
    """
    case = auth_lib.ensure_case_access(db, user, body.case_id)
    if user.role not in ("faculty", "admin"):
        raise HTTPException(
            403, "Only the assigned faculty member or an administrator can link bridge tasks"
        )

    analysis_id = body.analysis_id
    if analysis_id is not None:
        a = db.get(Analysis, analysis_id)
        if a is None or a.case_id != case.id:
            raise HTTPException(400, "analysis_id not found for this case")
    else:
        latest = latest_analysis(db, case.id)
        analysis_id = latest.id if latest else None

    competency_id = body.competency_id
    if body.gap_id is not None:
        gap = db.get(CompetencyGap, body.gap_id)
        if gap is None or gap.case_id != case.id:
            raise HTTPException(400, "gap_id not found for this case")
        competency_id = competency_id or gap.competency_id
        existing = (
            db.query(RecoveryItem)
            .join(RecoveryPlan, RecoveryItem.plan_id == RecoveryPlan.id)
            .filter(RecoveryPlan.case_id == case.id, RecoveryItem.gap_id == gap.id)
            .order_by(RecoveryItem.id)
            .all()
        )
        for it in existing:
            if not item_state(db, it)["verified"]:
                raise HTTPException(
                    409,
                    f"An unverified bridge task already exists for this gap (item #{it.id})",
                )

    q = db.query(RecoveryPlan).filter(RecoveryPlan.case_id == case.id)
    if analysis_id is not None:
        q = q.filter(RecoveryPlan.analysis_id == analysis_id)
    else:
        q = q.filter(RecoveryPlan.analysis_id.is_(None))
    plan = q.order_by(RecoveryPlan.id).first()
    if plan is None:
        plan = RecoveryPlan(
            case_id=case.id,
            analysis_id=analysis_id,
            status="proposed",
            summary="Faculty-linked bridge tasks",
        )
        db.add(plan)
        db.flush()

    item = RecoveryItem(
        plan_id=plan.id,
        competency_id=competency_id,
        gap_id=body.gap_id,
        activity_type="bridge_task",
        title=body.title,
        rationale=body.rationale,
        learning_objective=body.learning_objective,
        validation_method=body.validation_method,
        estimated_hours=body.estimated_hours,
        assessment_criteria=body.assessment_criteria,
        mandatory=bool(body.mandatory),
        completion_status="not_started",
    )
    db.add(item)
    db.flush()
    # Phase 7: linking a faculty-authored task IS the authorization act for
    # its plan (the task carries faculty criteria). Generated items on the
    # same plan stay non-mandatory until explicitly confirmed.
    if plan.status == "proposed":
        from app.models import utcnow

        plan.status = "authorized"
        plan.authorized_by = user.id
        plan.authorized_by_username = user.username
        plan.authorized_at = utcnow()
        db.flush()
    auth_lib.record_event(
        db,
        case.id,
        "task_linked",
        user,
        {
            "item_id": item.id,
            "gap_id": item.gap_id,
            "mandatory": item.mandatory,
            "title": item.title,
        },
    )
    db.commit()
    db.refresh(item)
    return task_view(db, item)


@router.post("/items/{item_id}/submissions", status_code=201)
def submit_task(
    item_id: int,
    body: RecoverySubmissionIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """The owning student submits work for one bridge task.

    Append-only: every submission is kept, so a later resubmission never
    erases the earlier attempt. Verified tasks accept no further work.
    """
    item = db.get(RecoveryItem, item_id)
    if item is None:
        raise HTTPException(404, "Task not found")
    plan = db.get(RecoveryPlan, item.plan_id)
    if plan is None:
        raise HTTPException(404, "Task plan not found")
    case = auth_lib.ensure_case_access(db, user, plan.case_id)
    if user.role not in ("student", "admin"):
        raise HTTPException(
            403, "Only the owning student can submit work for a bridge task"
        )
    if item_state(db, item)["verified"]:
        raise HTTPException(409, "This task is already verified — no further submission")
    if plan.status == "superseded":
        raise HTTPException(409, "This plan has been superseded — submit work on the current plan")
    # Submission requires an authorized obligation. Criteria alone never
    # authorize work (generated items may inherit configured criteria while
    # still merely proposed); legacy faculty-linked tasks carry
    # mandatory=True from their creation act and remain submittable.
    if plan.status != "authorized" and not item.mandatory:
        raise HTTPException(
            409,
            "This recovery work is not yet authorized — faculty must confirm the plan first",
        )
    # Duplicate guard: identical content while the previous submission is
    # still awaiting assessment is a retry, not a new attempt.
    existing = sorted(item.submissions, key=lambda s: s.id)
    if existing and existing[-1].content == body.content:
        latest_id = existing[-1].id
        already_assessed = any(a.submission_id == latest_id for a in item.assessments)
        if not already_assessed:
            raise HTTPException(
                409, "This submission is already recorded and awaiting assessment"
            )

    sub = RecoverySubmission(
        item_id=item.id,
        case_id=case.id,
        submitted_by=user.id,
        submitted_by_username=user.username,
        content=body.content,
        attachment_note=body.attachment_note,
    )
    db.add(sub)
    if item.completion_status == "not_started":
        item.completion_status = "in_progress"
    db.flush()
    auth_lib.record_event(
        db,
        case.id,
        "task_submitted",
        user,
        {"item_id": item.id, "submission_id": sub.id},
    )
    db.commit()
    db.refresh(item)
    return task_view(db, item)


@router.post("/submissions/{submission_id}/assessments", status_code=201)
def assess_submission(
    submission_id: int,
    body: RecoveryAssessmentIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Assigned faculty records one assessment of one submission.

    Append-only history: an earlier sufficient assessment is never rewritten;
    a later assessment decides the CURRENT verified state. Requesting a
    resubmission requires an 'insufficient' outcome.
    """
    sub = db.get(RecoverySubmission, submission_id)
    if sub is None:
        raise HTTPException(404, "Submission not found")
    item = db.get(RecoveryItem, sub.item_id)
    if item is None:
        raise HTTPException(404, "Task not found")
    plan = db.get(RecoveryPlan, item.plan_id)
    if plan is None:
        raise HTTPException(404, "Task plan not found")
    case = auth_lib.ensure_case_access(db, user, plan.case_id)
    if user.role not in ("faculty", "admin"):
        raise HTTPException(
            403, "Only the assigned faculty member or an administrator can assess a submission"
        )
    if body.request_resubmission and body.outcome != "insufficient":
        raise HTTPException(
            400, "A resubmission request requires the outcome 'insufficient'"
        )
    if plan.status == "superseded":
        raise HTTPException(409, "This plan has been superseded — assess work on the current plan")
    submissions = sorted(item.submissions, key=lambda s: s.id)
    if submissions and submissions[-1].id != sub.id:
        raise HTTPException(
            409, "Only the latest submission of a task can be assessed"
        )

    row = RecoveryAssessment(
        submission_id=sub.id,
        item_id=item.id,
        assessed_by=user.id,
        assessed_by_username=user.username,
        outcome=body.outcome,
        explanation=body.explanation,
        score=body.score,
        resubmission_requested=bool(body.request_resubmission),
    )
    db.add(row)
    if body.outcome == "sufficient":
        item.completion_status = "completed"
    elif item.completion_status == "completed":
        # The latest assessment withdrew verification — study progress goes
        # back to in_progress; the verified flag is derived, never stored.
        item.completion_status = "in_progress"
    db.flush()
    # Phase 7 bridge: a faculty judgement against authorized criteria becomes
    # competency evidence (or records a still-gap attempt). Missing criteria
    # verify the task only — they never validate the competency.
    validation = record_competency_validation(db, case, item, row, user)
    revision_plan_id = None
    if (
        body.outcome == "insufficient"
        and plan.status == "authorized"
        and not getattr(case, "is_illustrative_demo", False)
    ):
        # Adaptive cycle: propose (never assign) a revision scoped to what
        # remains unresolved. Faculty authorization supersedes this plan.
        revision = create_revision_plan(db, case, plan)
        if revision is not None:
            revision_plan_id = revision.id
    auth_lib.record_event(
        db,
        case.id,
        "task_assessed",
        user,
        {
            "item_id": item.id,
            "submission_id": sub.id,
            "assessment_id": row.id,
            "outcome": row.outcome,
            "resubmission_requested": row.resubmission_requested,
            "competency_validation": validation.get("status"),
            "revision_plan_id": revision_plan_id,
        },
    )
    db.commit()
    db.refresh(item)
    return task_view(db, item)
