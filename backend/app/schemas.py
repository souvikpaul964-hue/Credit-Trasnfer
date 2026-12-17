"""Pydantic request/response schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# Eq. 5 mode is exactly one of these two values. Validated at every API
# boundary so an invalid value is a clear client error — never a silent
# fallback to another mode.
EQ5_MODE_PATTERN = "^(strict|partial)$"


# ----- Students -------------------------------------------------------------


class StudentCaseBase(BaseModel):
    case_code: str
    name_or_alias: str
    previous_institution: str
    target_institution: str
    programme: str
    discipline: Optional[str] = None
    previous_enrollment_start: Optional[str] = None
    previous_enrollment_end: Optional[str] = None
    interruption_months: Optional[int] = None
    source_curriculum_version: Optional[str] = None
    target_curriculum_version: Optional[str] = None
    # Phase 3 explicit pins (DB identifiers; set at creation or via the
    # authorized curriculum-pins endpoint — PATCH never changes them).
    source_curriculum_version_id: Optional[int] = None
    target_curriculum_version_id: Optional[int] = None
    verified_records_summary: Optional[str] = None
    learning_evidence_notes: Optional[str] = None
    # Phase 6: optional student-provided pathway preference (advisory only).
    pathway_preference_note: Optional[str] = Field(default=None, max_length=500)
    # Optional ABC ID: exactly 12 digits when supplied (blank = None).
    abc_id: Optional[str] = Field(default=None, pattern=r"^(\d{12})?$")
    status: str = "open"
    anonymized: bool = False
    is_illustrative_demo: bool = False


class StudentCaseCreate(StudentCaseBase):
    # Students never invent a case code: the server generates a unique one
    # when omitted (guided student creation). Staff may still supply one.
    case_code: Optional[str] = None


class StudentCaseUpdate(BaseModel):
    name_or_alias: Optional[str] = None
    previous_institution: Optional[str] = None
    target_institution: Optional[str] = None
    programme: Optional[str] = None
    discipline: Optional[str] = None
    previous_enrollment_start: Optional[str] = None
    previous_enrollment_end: Optional[str] = None
    interruption_months: Optional[int] = None
    source_curriculum_version: Optional[str] = None
    target_curriculum_version: Optional[str] = None
    verified_records_summary: Optional[str] = None
    learning_evidence_notes: Optional[str] = None
    pathway_preference_note: Optional[str] = Field(default=None, max_length=500)
    abc_id: Optional[str] = Field(default=None, pattern=r"^(\d{12})?$")
    status: Optional[str] = None
    anonymized: Optional[bool] = None


class StudentCaseOut(ORMModel, StudentCaseBase):
    id: int
    created_at: datetime
    updated_at: datetime
    archived: bool = False
    archived_at: Optional[datetime] = None
    # Phase 1 application lifecycle
    user_id: Optional[int] = None
    assigned_faculty_id: Optional[int] = None
    correction_reason: Optional[str] = None
    # Phase 3 pin state (read-only in output; changes via endpoint)
    curriculum_pin_status: str = "unpinned"
    curriculum_pin_note: Optional[str] = None


class CurriculumPinsIn(BaseModel):
    """Authorized pin change: both explicit version ids required."""

    source_curriculum_version_id: int
    target_curriculum_version_id: int
    note: Optional[str] = Field(default=None, max_length=500)


class SubmitIn(BaseModel):
    """Draft submission or correction resubmission.

    ``notes`` is free text recorded in the case history. The optional field
    updates let a student answer a correction request; they snapshot into
    ``case_submissions`` so the previous submission is always retained.
    """

    notes: Optional[str] = Field(None, max_length=4000)
    verified_records_summary: Optional[str] = Field(None, max_length=8000)
    learning_evidence_notes: Optional[str] = Field(None, max_length=8000)


class CorrectionIn(BaseModel):
    reason: str = Field(min_length=1, max_length=4000)


class AssignIn(BaseModel):
    faculty_user_id: int


class CaseEventOut(ORMModel):
    id: int
    case_id: int
    event_type: str
    actor_user_id: Optional[int] = None
    actor_username: Optional[str] = None
    actor_role: Optional[str] = None
    detail_json: Optional[str] = None
    created_at: datetime


class CaseSubmissionOut(ORMModel):
    id: int
    case_id: int
    submission_no: int
    submitted_by: Optional[int] = None
    submitted_by_username: Optional[str] = None
    payload_json: str
    created_at: datetime


class StudentCasePurgeRequest(BaseModel):
    """Explicit, separately authorised destruction of a student case.

    Both fields are validated by the endpoint. Purging is additionally gated by
    the ``ACADEMIC_ALLOW_CASE_PURGE`` environment switch (on by default, set it
    to ``0`` to disable), and both acknowledgements must be exact, so no stray
    request can destroy academic records or marksheet evidence.
    """

    confirm_case_code: str
    purge_scope: str


# ----- Courses / versions ---------------------------------------------------


class LearningOutcomeIn(BaseModel):
    outcome_code: str
    description: str
    bloom_level: Optional[int] = Field(None, ge=0, le=5)
    importance_weight: Optional[float] = Field(None, gt=0)


class LearningOutcomeOut(ORMModel, LearningOutcomeIn):
    id: int
    course_version_id: int
    # Stored rows may carry 0 (or null) weights; only input creation enforces > 0.
    importance_weight: Optional[float] = Field(None, ge=0)


class CourseVersionIn(BaseModel):
    version_label: str = "v1"
    credits: float = Field(gt=0)
    total_workload_hours: float = Field(ge=0)
    lecture_hours: Optional[float] = Field(None, ge=0)
    tutorial_hours: Optional[float] = Field(None, ge=0)
    lab_hours: Optional[float] = Field(None, ge=0)
    practical_project_hours: Optional[float] = Field(None, ge=0)
    independent_learning_hours: Optional[float] = Field(None, ge=0)
    completion_date: Optional[str] = None
    grade: Optional[str] = None
    description: Optional[str] = None
    syllabus_text: Optional[str] = None
    objectives_text: Optional[str] = None
    prerequisites_text: Optional[str] = None
    prerequisite_status: str = Field(
        "unknown",
        pattern="^(unknown|confirmed_none|listed)$",
        description=(
            "Explicit prerequisite-data state. 'confirmed_none' means the course "
            "is recorded as having no prerequisites; 'unknown' is missing "
            "information and is never treated as confirmed absence."
        ),
    )
    curriculum_version: Optional[str] = None
    practical_components: Optional[str] = None
    assessment_description: Optional[str] = None
    outcomes: list[LearningOutcomeIn] = []


class CourseVersionOut(ORMModel, CourseVersionIn):
    id: int
    course_id: int
    # 0-credit audit/GPC courses exist by design (curriculum import); only
    # input creation enforces credits > 0.
    credits: float = Field(ge=0)


class CourseIn(BaseModel):
    course_code: str
    title: str
    institution: str
    programme: Optional[str] = None
    is_illustrative_demo: bool = False
    version: CourseVersionIn = Field(default_factory=CourseVersionIn)


class CourseOut(ORMModel):
    id: int
    course_code: str
    title: str
    institution: str
    programme: Optional[str]
    is_illustrative_demo: bool
    versions: list[CourseVersionOut] = []


class AcademicRecordIn(BaseModel):
    case_id: int
    course_version_id: int
    role: str = Field(pattern="^(source|target)$")
    verified: bool = False
    verification_note: Optional[str] = None


class AcademicRecordOut(ORMModel, AcademicRecordIn):
    id: int
    # Evidence state of the attached course (never silently promoted):
    # none | marksheet_transcribed | human_reviewed | institution_verified.
    evidence_state: str = "none"
    evidence_provenance: Optional[str] = None
    letter_grade: Optional[str] = None
    grade_point: Optional[float] = None
    credit_earned: Optional[float] = None
    pass_status: Optional[str] = None
    source_pdf_path: Optional[str] = None
    source_page: Optional[int] = None
    imported_by: Optional[str] = None


class MarksheetImportIn(BaseModel):
    """Explicit, reviewer-confirmed import of grade-card transcriptions."""

    case_id: int
    confirmed_codes: list[str] = Field(default_factory=list)
    # Phase 2: the importing reviewer is derived from the session on the
    # server; this field is optional and kept only for API compatibility.
    reviewer: Optional[str] = Field(default=None, max_length=128)
    note: Optional[str] = Field(default=None, max_length=2000)


class EvidenceReviewIn(BaseModel):
    """Course-wise human review of one transcribed result."""

    decision: str = Field(pattern="^(human_reviewed|rejected)$")
    # Phase 2: reviewer identity comes from the authenticated session.
    reviewer: Optional[str] = Field(default=None, max_length=128)
    note: Optional[str] = Field(default=None, max_length=2000)


class EvidenceAttestationIn(BaseModel):
    """Explicit institutional attestation — the only route to institution_verified."""

    # Phase 2: the attesting officer is the authenticated session user.
    attested_by: Optional[str] = Field(default=None, max_length=128)
    institution: str = Field(min_length=1, max_length=255)
    attestation_reference: str = Field(min_length=1, max_length=255)
    note: Optional[str] = Field(default=None, max_length=2000)


class EvidenceRevisionIn(BaseModel):
    """Corrected transcription: append a new document revision (Phase 2)."""

    letter_grade: Optional[str] = Field(default=None, max_length=16)
    grade_point: Optional[float] = None
    marks_obtained: Optional[float] = None
    marks_full: Optional[float] = None
    credit_earned: Optional[float] = None
    credit_points: Optional[float] = None
    pass_status: Optional[str] = Field(default=None, max_length=16)
    course_code: Optional[str] = Field(default=None, max_length=32)
    course_name: Optional[str] = Field(default=None, max_length=512)
    source_filename: Optional[str] = Field(default=None, max_length=255)
    source_page: Optional[int] = None
    note: Optional[str] = Field(default=None, max_length=2000)


class SemesterAttachIn(BaseModel):
    """Bulk semester attachment: every course in a semester -> one case+role."""

    case_id: int
    semester_id: int
    role: str = Field(pattern="^(source|target)$")
    # Opt-in faculty approval for every attached record; default off.
    verified: bool = False


class SemesterAttachOut(BaseModel):
    attached: int
    existed: int
    failed: int
    total: int
    semester: str


# ----- Policy ---------------------------------------------------------------


class PolicyRuleIn(BaseModel):
    rule_code: str
    name: str
    description: Optional[str] = None
    institution: Optional[str] = None
    programme: Optional[str] = None
    rule_type: str
    config: dict[str, Any] = {}
    version: str = "1.0"
    enabled: bool = True
    mandatory: bool = True
    source_reference: Optional[str] = None
    is_illustrative_demo: bool = False


class PolicyRuleOut(ORMModel):
    id: int
    rule_code: str
    name: str
    description: Optional[str]
    institution: Optional[str]
    programme: Optional[str]
    rule_type: str
    config_json: str
    version: str
    enabled: bool
    mandatory: bool
    source_reference: Optional[str]
    is_illustrative_demo: bool


class PolicyCheckResult(BaseModel):
    rule_id: int
    rule_code: str
    rule_name: str
    rule_type: str
    mandatory: bool
    status: str  # pass | fail | review | insufficient_information
    explanation: str
    config: dict[str, Any] = {}
    # Phase 2: pinned rule version consumed by this evaluation.
    version: Optional[str] = None
    is_illustrative_demo: bool = False


class PolicyEvaluationOut(BaseModel):
    overall_status: str  # eligible | not_eligible | requires_review | insufficient_information
    results: list[PolicyCheckResult]
    blocking_failures: list[str] = []
    # Phase 2: explicit reason (mandatory failures / no applicable rules)
    # and the exact policy versions consumed.
    reason: Optional[str] = None
    policy_versions: list[dict[str, Any]] = []
    policy_version: Optional[str] = None
    note: Optional[str] = None


# ----- Analysis / outcomes --------------------------------------------------


class OutcomeResolveIn(BaseModel):
    covered: Optional[bool] = None  # reviewer decision; None clears override
    partial_support: Optional[float] = Field(None, ge=0, le=1)
    reviewer_notes: Optional[str] = None


class OutcomeMappingOut(ORMModel):
    id: int
    analysis_id: int
    pair_id: Optional[int] = None
    target_outcome_id: int
    source_outcome_id: Optional[int]
    similarity: Optional[float]
    partial_support: Optional[float]
    coverage_status: str
    resolved_for_calc: bool
    covered_flag: Optional[bool]
    reviewer_notes: Optional[str]
    evidence: Optional[str]
    importance_weight: Optional[float]


class AnalysisRunIn(BaseModel):
    case_id: int
    source_record_id: Optional[int] = None
    target_record_id: Optional[int] = None
    eq5_mode: Optional[str] = Field(None, pattern=EQ5_MODE_PATTERN)  # override setting


class PrerequisiteAspectAssessIn(BaseModel):
    """Reviewer decision for ONE aspect of ONE prerequisite criterion."""

    criterion: str = Field(min_length=1, max_length=512)
    aspect: str = Field(min_length=1, max_length=512)
    source_record_id: Optional[int] = None
    decision: str = Field(pattern="^(supported|provisional|unsupported)$")
    reviewer: str = Field(min_length=1, max_length=255)
    justification_note: Optional[str] = Field(default=None, max_length=2000)
    notes: Optional[str] = Field(default=None, max_length=2000)


class PrerequisiteAssessIn(BaseModel):
    """One reviewer decision on ONE documented prerequisite criterion.

    ``satisfied=true`` requires ``source_record_id`` (a SOURCE record of the
    case); the server derives matched vs provisional from the stored
    verified-pass evidence gate — the client can never assert verification.
    """

    criterion: str = Field(min_length=1, max_length=512)
    satisfied: bool
    source_record_id: Optional[int] = None
    reviewer: str = Field(min_length=1, max_length=255)
    notes: Optional[str] = Field(None, max_length=2000)


class AnalysisOut(ORMModel):
    id: int
    case_id: int
    source_record_id: Optional[int]
    target_record_id: Optional[int]
    policy_status: Optional[str]
    policy_detail_json: Optional[str]
    workload_json: Optional[str]
    semantic_json: Optional[str]
    coverage_json: Optional[str]
    equivalence_json: Optional[str]
    recommendation_category: Optional[str]
    recommendation_rationale: Optional[str]
    status: str
    active_semantic_method: Optional[str]
    is_illustrative_demo: bool
    summary_json: Optional[str] = None
    # Phase 2: reproducibility pins + staleness.
    policy_version: Optional[str] = None
    source_curriculum_version: Optional[str] = None
    target_curriculum_version: Optional[str] = None
    evidence_fingerprint: Optional[str] = None
    stale: bool = False
    stale_reason: Optional[str] = None
    created_at: datetime


class AnalysisPairOut(ORMModel):
    """One candidate pair. Candidate != equivalence; always faculty-reviewable."""

    id: int
    analysis_id: int
    source_record_id: Optional[int]
    target_record_id: Optional[int]
    source_code: Optional[str]
    source_title: Optional[str]
    target_code: Optional[str]
    target_title: Optional[str]
    source_credits: Optional[float]
    target_credits: Optional[float]
    source_verified: bool
    target_verified: bool
    tier: str
    candidate_scores_json: Optional[str]
    signals_json: Optional[str]
    workload_json: Optional[str]
    semantic_json: Optional[str]
    coverage_json: Optional[str]
    equivalence_json: Optional[str]
    recommendation_category: Optional[str]
    recommendation_rationale: Optional[str]
    eq5_status: Optional[str]
    eq5_score: Optional[float]
    pair_status: str
    insufficient_reason: Optional[str]
    requires_faculty_review: bool
    auto_approved: bool
    created_at: datetime


class AnalysisPairExclusionOut(ORMModel):
    """A type-inappropriate pair that is NOT an ordinary candidate."""

    id: int
    analysis_id: int
    source_record_id: Optional[int]
    target_record_id: Optional[int]
    source_code: Optional[str]
    source_title: Optional[str]
    target_code: Optional[str]
    target_title: Optional[str]
    source_kind: Optional[str]
    target_kind: Optional[str]
    reason: str
    bucket: str = "rejected"
    detail_json: Optional[str]
    created_at: datetime


# ----- Competencies ---------------------------------------------------------


class CompetencyIn(BaseModel):
    code: str
    name: str
    description: Optional[str] = None
    subject_area: Optional[str] = None
    scale_max: int = 4
    is_illustrative_demo: bool = False


class CompetencyOut(ORMModel, CompetencyIn):
    id: int


class CompetencyRequirementIn(BaseModel):
    competency_id: int
    course_version_id: int
    outcome_id: Optional[int] = None
    required_level: float = Field(ge=0)
    criticality: int = Field(3, ge=1, le=5)
    urgency: int = Field(3, ge=1, le=5)
    is_active: bool = True


class CompetencyRequirementOut(ORMModel, CompetencyRequirementIn):
    id: int


class CompetencyRequirementPatch(BaseModel):
    """Partial lifecycle update (Phase 3): levels and/or retirement.

    Identity fields (competency / course version / outcome) are immutable —
    a changed identity is a new requirement, never a silent rewrite of the
    row historical gap rows point at.
    """

    required_level: Optional[float] = Field(None, ge=0)
    criticality: Optional[int] = Field(None, ge=1, le=5)
    urgency: Optional[int] = Field(None, ge=1, le=5)
    is_active: Optional[bool] = None


class CompetencyGapOut(ORMModel):
    id: int
    case_id: int
    competency_id: int
    competency_code: Optional[str] = None
    competency_name: Optional[str] = None
    requirement_id: Optional[int]
    analysis_id: Optional[int]
    required_level: float
    demonstrated_level: Optional[float]
    gap_status: str
    raw_gap: Optional[float]
    normalized_severity: Optional[float]
    criticality: int
    urgency: int
    priority_score: Optional[float]
    evidence_source: Optional[str]
    recommended_intervention: Optional[str]
    validation_status: str
    # course association + syllabus provenance of the requirement's target
    course_version_id: Optional[int] = None
    course_code: Optional[str] = None
    course_title: Optional[str] = None
    outcome_id: Optional[int] = None
    outcome_code: Optional[str] = None
    requirement_scope: Optional[str] = None  # outcome-linked | course-level
    syllabus_authority_class: Optional[str] = None
    syllabus_provenance_note: Optional[str] = None
    # Phase 4 final gate: advisory evolution context (read-only; never a gap input)
    evolution_context: Optional[dict] = None


class GapComputeIn(BaseModel):
    case_id: int
    analysis_id: Optional[int] = None


class AssessmentIn(BaseModel):
    case_id: int
    competency_id: int
    assessment_type: str = Field(pattern="^(theoretical|practical)$")
    rubric: Optional[str] = None
    required_score: Optional[float] = None
    demonstrated_result: Optional[float] = None
    demonstrated_proficiency: Optional[float] = Field(None, ge=0)
    assessment_date: Optional[str] = None
    reviewer: Optional[str] = None
    evidence_notes: Optional[str] = None
    validation_outcome: str = "pending"


class AssessmentOut(ORMModel, AssessmentIn):
    id: int


# ----- Recovery -------------------------------------------------------------

_AUTHORITY_CLASSES = ("institution_configured", "university_provided")


class RecoveryResourceIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    activity_type: str = Field(min_length=1, max_length=64)
    topics: Optional[str] = None
    competency_codes: Optional[str] = None
    estimated_hours: Optional[float] = Field(None, ge=0)
    prerequisites: Optional[str] = None
    learning_objective: Optional[str] = None
    validation_method: Optional[str] = None
    # Phase 6 applicability. A blank scope is explicitly general; a populated
    # scope restricts the resource to that institution/programme/curriculum.
    institution: Optional[str] = Field(None, max_length=255)
    programme: Optional[str] = Field(None, max_length=255)
    curriculum_version_id: Optional[int] = Field(None, gt=0)
    authority_class: str = Field(default="institution_configured", pattern=f"^({'|'.join(_AUTHORITY_CLASSES)})$")
    # Phase 2: resources are production catalogue entries unless an admin
    # explicitly flags one illustrative/demo at creation time.
    is_illustrative_demo: bool = False
    is_active: bool = True


class RecoveryResourceOut(ORMModel, RecoveryResourceIn):
    id: int


class RecoveryResourcePatch(BaseModel):
    """Partial catalogue update (Phase 3): fields and/or retirement."""

    title: Optional[str] = Field(None, min_length=1, max_length=255)
    activity_type: Optional[str] = Field(None, min_length=1, max_length=64)
    topics: Optional[str] = None
    competency_codes: Optional[str] = None
    estimated_hours: Optional[float] = Field(None, ge=0)
    prerequisites: Optional[str] = None
    learning_objective: Optional[str] = None
    validation_method: Optional[str] = None
    institution: Optional[str] = Field(None, max_length=255)
    programme: Optional[str] = Field(None, max_length=255)
    curriculum_version_id: Optional[int] = Field(None, gt=0)
    authority_class: Optional[str] = Field(None, pattern=f"^({'|'.join(_AUTHORITY_CLASSES)})$")
    is_active: Optional[bool] = None


class RecoveryItemOut(ORMModel):
    id: int
    plan_id: int
    competency_id: Optional[int]
    gap_id: Optional[int]
    resource_id: Optional[int]
    activity_type: str
    title: str
    rationale: Optional[str]
    estimated_hours: Optional[float]
    learning_objective: Optional[str]
    validation_method: Optional[str]
    prerequisites: Optional[str]
    priority_score: Optional[float]
    completion_status: str
    # Phase 7: students/faculty must see the criteria work is judged against.
    assessment_criteria: Optional[str] = None
    mandatory: bool = False


class RecoveryPlanOut(ORMModel):
    id: int
    case_id: int
    analysis_id: Optional[int]
    status: str
    summary: Optional[str]
    # Phase 7 authorization + revision lineage (nullable for legacy plans).
    authorized_by: Optional[int] = None
    authorized_by_username: Optional[str] = None
    authorized_at: Optional[datetime] = None
    supersedes_id: Optional[int] = None
    pathway_selection_id: Optional[int] = None
    generation_fingerprint: Optional[str] = None
    items: list[RecoveryItemOut] = []
    created_at: datetime


class PathwaySelectionOut(ORMModel):
    """Phase 7 faculty-authorized pathway selection (one active per case)."""

    id: int
    case_id: int
    analysis_id: Optional[int]
    pathway_id: str
    fingerprint: str
    additional_learning: Optional[float]
    conditional: bool
    selection_status: str
    selected_by: Optional[int]
    selected_by_username: Optional[str]
    created_at: datetime


class RecoveryItemStatusIn(BaseModel):
    completion_status: str = Field(pattern="^(not_started|in_progress|completed)$")


# ----- Phase 3: final decisions ----------------------------------------------


class RecognizedCreditIn(BaseModel):
    """Course-level credit on an approval decision (approver-supplied)."""

    source_record_id: Optional[int] = None
    pair_id: Optional[int] = None
    course_code: Optional[str] = Field(None, max_length=32)
    course_title: Optional[str] = Field(None, max_length=512)
    credits: float = Field(ge=0)
    basis: Optional[str] = Field(None, max_length=4000)


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approved|declined|returned)$")
    reason: Optional[str] = Field(None, max_length=4000)
    reentry_semester: Optional[str] = Field(None, max_length=64)
    analysis_id: Optional[int] = None
    recognized_items: Optional[list[RecognizedCreditIn]] = None


class DecisionOut(BaseModel):
    id: int
    case_id: int
    analysis_id: Optional[int]
    decision: str
    reason: Optional[str]
    reentry_semester: Optional[str]
    decided_by: dict
    published_at: Optional[str]
    policy_version: Optional[str]
    evidence_fingerprint: Optional[str]
    recognized_items: list
    recognized_total: float
    credits: dict
    has_snapshot: bool = False


# ----- RPL ------------------------------------------------------------------


class RPLEvidenceIn(BaseModel):
    case_id: int
    evidence_type: str = Field(
        pattern="^(certification|employment|workplace_training|mooc|micro_credential|portfolio)$"
    )
    title: str
    issuer: Optional[str] = None
    date: Optional[str] = None
    stated_competencies: Optional[str] = None
    verification_status: str = Field("unverified", pattern="^(verified|unverified|disputed)$")
    reviewer_notes: Optional[str] = None


class RPLEvidenceOut(ORMModel, RPLEvidenceIn):
    id: int


# ----- Curriculum evolution -------------------------------------------------


class CurriculumCompareIn(BaseModel):
    course_id: int
    source_version_label: str
    target_version_label: str


class CurriculumImportIn(BaseModel):
    """On-demand curriculum import request (never runs at startup)."""

    force: bool = False  # re-import even if sha256 already imported
    year: Optional[int] = None  # restrict to one curriculum year


# ----- Evaluation -----------------------------------------------------------


class EvaluationCaseIn(BaseModel):
    dataset_id: str
    split: str = Field(pattern="^(development|validation|heldout_test)$")
    source_title: str
    target_title: str
    source_description: Optional[str] = None
    target_description: Optional[str] = None
    expert_label: str = Field(
        pattern="^(equivalent|partial_bridge_needed|not_equivalent|insufficient_evidence)$"
    )
    group_key: Optional[str] = None
    source_institution: Optional[str] = None
    target_institution: Optional[str] = None
    dataset_version: str = "v1"
    is_illustrative_demo: bool = False
    components_json: Optional[str] = None


class EvaluationCaseOut(ORMModel, EvaluationCaseIn):
    id: int


class EvaluationRunIn(BaseModel):
    name: str
    dataset_id: str
    dataset_version: Optional[str] = None  # required when dataset has >1 version
    purpose: str = Field("calibration", pattern="^(calibration|heldout_test)$")
    splits: Optional[list[str]] = None  # default by purpose
    thresholds: Optional[dict[str, float]] = None
    weights: Optional[dict[str, float]] = None
    eq5_mode: Optional[str] = Field(None, pattern=EQ5_MODE_PATTERN)
    # NOTE: coverage_threshold/partial_policy are main-analysis settings only;
    # they never influenced evaluation scoring and are deliberately absent.


class EvaluationRunOut(ORMModel):
    id: int
    name: str
    dataset_id: str
    dataset_version: str
    purpose: str
    config_json: str
    results_json: str
    created_at: datetime


class EvaluationAnnotationIn(BaseModel):
    """Expert annotation input (reviewer's independent judgment)."""
    label: str = Field(
        pattern="^(equivalent|partial_bridge_needed|not_equivalent|insufficient_evidence)$"
    )
    rationale: Optional[str] = Field(None, max_length=8000)
    insufficient_evidence: bool = False


class EvaluationAnnotationOut(ORMModel):
    id: int
    case_id: int
    reviewer_id: int
    reviewer_username: Optional[str] = None
    label: str
    rationale: Optional[str] = None
    insufficient_evidence: bool
    hidden_during_review: bool
    created_at: datetime


# ----- System ---------------------------------------------------------------


class SystemStatusOut(BaseModel):
    status: str
    semantic_method: str  # sentence-transformers | lexical_baseline
    model_name: Optional[str]
    model_available: bool
    sbert_import_error: Optional[str] = None
    demo_data_notice: str
    disclaimer: str


# ----- Student-specific gap analysis ----------------------------------------


class StudentGapTargetRef(BaseModel):
    course_code: str
    course_name: str
    mapping_classification: str
    requires_faculty_review: bool
    auto_approved: bool
    content_status: str


class StudentGapRow(BaseModel):
    record_id: Optional[int] = None
    course_code: str
    course_name: str
    credits: Optional[float] = None
    workload_hours: Optional[float] = None
    semester: Optional[int] = None
    course_type: Optional[str] = None
    credit_category: Optional[str] = None
    credit_category_label: Optional[str] = None
    needs_manual_review: bool = False
    review_reasons: list[str] = []
    role: str
    verified: Optional[bool] = None
    letter_grade: Optional[str] = None
    grade_point: Optional[float] = None
    marks_obtained: Optional[float] = None
    marks_full: Optional[float] = None
    credit_earned: Optional[float] = None
    pass_status: Optional[str] = None
    source_filename: Optional[str] = None
    source_page: Optional[int] = None
    classification: str
    reason: str
    targets: list[StudentGapTargetRef] = []
    requires_faculty_review: Optional[bool] = None
    auto_approved: Optional[bool] = None
    content_status: Optional[str] = None
    advisory: Optional[bool] = None
    confirmed_deficiency: Optional[bool] = None


class StudentGapSummary(BaseModel):
    source_records: int
    target_records: int
    potentially_equivalent: int
    unmatched_previous_courses: int
    new_target_requirements: int
    failed_incomplete: int
    insufficient_evidence: int
    non_credit_audit: int
    target_non_credit_audit: int
    gpc_courses: int = 0
    unclassified_zero_credit: int = 0
    earned_credits_pass_evidence: float
    target_credits_not_counted: float
    mappings_available: int


class StudentGapCaseRef(BaseModel):
    id: int
    case_code: str
    name_or_alias: str


class StudentGapVersionRef(BaseModel):
    id: int
    year: int


class StudentGapsOut(BaseModel):
    case: StudentGapCaseRef
    source: StudentGapVersionRef
    target: StudentGapVersionRef
    summary: StudentGapSummary
    potentially_equivalent: list[StudentGapRow]
    unmatched_previous_courses: list[StudentGapRow]
    new_target_requirements: list[StudentGapRow]
    failed_incomplete: list[StudentGapRow]
    insufficient_evidence: list[StudentGapRow]
    non_credit_audit: list[StudentGapRow]
    target_non_credit_audit: list[StudentGapRow]
    gpc_courses: list[StudentGapRow] = []
    unclassified_zero_credit: list[StudentGapRow] = []
    faculty_approval_required: bool
    auto_approved: bool
    content_status: str
    disclaimer: str
