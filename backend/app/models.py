"""SQLAlchemy ORM models."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class StudentCase(Base, TimestampMixin):
    __tablename__ = "student_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name_or_alias: Mapped[str] = mapped_column(String(255))
    anonymized: Mapped[bool] = mapped_column(Boolean, default=False)
    previous_institution: Mapped[str] = mapped_column(String(255))
    target_institution: Mapped[str] = mapped_column(String(255))
    programme: Mapped[str] = mapped_column(String(255))
    discipline: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    previous_enrollment_start: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    previous_enrollment_end: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    interruption_months: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_curriculum_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    target_curriculum_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Phase 3 explicit curriculum pins (DB ids, additive). NULL = unpinned
    # (legacy resolution applies); status: unpinned | pinned | ambiguous.
    source_curriculum_version_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("curriculum_versions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    target_curriculum_version_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("curriculum_versions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    curriculum_pin_status: Mapped[str] = mapped_column(
        String(16), default="unpinned", nullable=False
    )
    curriculum_pin_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    verified_records_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    learning_evidence_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Phase 6: optional explicitly student-provided pathway preference note.
    # Advisory context only — never a feasibility/ranking input.
    pathway_preference_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="open")
    is_illustrative_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # Soft-delete marker. When set the case is archived but every dependent
    # row (academic records, marksheet evidence, analyses, recovery plans)
    # stays in place. Only the explicitly authorised purge operation removes
    # them — see routers/students.py.
    archived_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Phase 1 application lifecycle. user_id is the owning student account
    # (NULL for legacy/imported cases — admin-only until claimed). The
    # assigned faculty reviewer is tracked separately; both are plain columns
    # so legacy rows keep working without backfill.
    user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assigned_faculty_id: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True, index=True
    )
    # Reason of the latest correction request (cleared on resubmission).
    correction_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Optional Academic Bank of Credits ID (12 digits) supplied by the
    # student. Stored as an identifier only — DigiLocker/ABC auto-fetch is a
    # later phase; the issuing institution remains the credit authority.
    abc_id: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)

    @property
    def archived(self) -> bool:
        return self.archived_at is not None

    records: Mapped[list["AcademicRecord"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    analyses: Mapped[list["Analysis"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    competency_gaps: Mapped[list["CompetencyGap"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    assessments: Mapped[list["CompetencyAssessment"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    recovery_plans: Mapped[list["RecoveryPlan"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    rpl_evidence: Mapped[list["RPLEvidence"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )


class Course(Base, TimestampMixin):
    __tablename__ = "courses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    course_code: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(255))
    institution: Mapped[str] = mapped_column(String(255))
    programme: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_illustrative_demo: Mapped[bool] = mapped_column(Boolean, default=False)

    versions: Mapped[list["CourseVersion"]] = relationship(
        back_populates="course", cascade="all, delete-orphan"
    )


class CourseVersion(Base, TimestampMixin):
    __tablename__ = "course_versions"
    __table_args__ = (UniqueConstraint("course_id", "version_label"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"))
    version_label: Mapped[str] = mapped_column(String(64))
    credits: Mapped[float] = mapped_column(Float)
    total_workload_hours: Mapped[float] = mapped_column(Float)
    lecture_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tutorial_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    lab_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    practical_project_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    independent_learning_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    completion_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    grade: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    syllabus_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    objectives_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    prerequisites_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Explicit prerequisite-data state: unknown | confirmed_none | listed.
    # Distinguishes confirmed absence from missing information (never inferred
    # from ambiguous blank/placeholder text at evaluation time).
    prerequisite_status: Mapped[str] = mapped_column(String(16), default="unknown")
    curriculum_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    practical_components: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    assessment_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Curriculum-bridge provenance (populated for PDF-imported offerings).
    # title = version-specific course name (codes can change meaning by year).
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_document: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    curriculum_offering_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("curriculum_courses.id", ondelete="SET NULL"), nullable=True
    )
    # Detailed-syllabus provenance: the syllabus_courses row (Semester 3
    # official / provisional document) this version was linked to. NULL for
    # Semester 1-2 courses that have no detailed syllabus.
    syllabus_course_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("syllabus_courses.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    course: Mapped["Course"] = relationship(back_populates="versions")
    outcomes: Mapped[list["LearningOutcome"]] = relationship(
        back_populates="course_version", cascade="all, delete-orphan"
    )


class AcademicRecord(Base, TimestampMixin):
    __tablename__ = "academic_records"
    __table_args__ = (UniqueConstraint("case_id", "course_version_id", "role"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("student_cases.id", ondelete="CASCADE"), index=True)
    course_version_id: Mapped[int] = mapped_column(
        ForeignKey("course_versions.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(16))  # source | target
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verification_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    case: Mapped["StudentCase"] = relationship(back_populates="records")
    course_version: Mapped["CourseVersion"] = relationship()
    evidence: Mapped[Optional["AcademicResultEvidence"]] = relationship(
        back_populates="record", uselist=False, cascade="all, delete-orphan"
    )


class LearningOutcome(Base, TimestampMixin):
    __tablename__ = "learning_outcomes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    course_version_id: Mapped[int] = mapped_column(
        ForeignKey("course_versions.id", ondelete="CASCADE"), index=True
    )
    outcome_code: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text)
    bloom_level: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 0-5
    importance_weight: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # alpha for targets
    # Provenance: syllabus_outcomes row this outcome was materialised from
    # (verbatim copy). NULL for outcomes entered by other means.
    syllabus_outcome_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("syllabus_outcomes.id", ondelete="SET NULL"),
        nullable=True,
    )

    course_version: Mapped["CourseVersion"] = relationship(back_populates="outcomes")


class PolicyRule(Base, TimestampMixin):
    __tablename__ = "policy_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rule_code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    institution: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    programme: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    rule_type: Mapped[str] = mapped_column(String(64))
    config_json: Mapped[str] = mapped_column(Text, default="{}")
    version: Mapped[str] = mapped_column(String(32), default="1.0")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    mandatory: Mapped[bool] = mapped_column(Boolean, default=True)
    source_reference: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_illustrative_demo: Mapped[bool] = mapped_column(Boolean, default=False)


class Analysis(Base, TimestampMixin):
    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("student_cases.id", ondelete="CASCADE"), index=True)
    source_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True
    )
    target_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True
    )
    policy_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    policy_detail_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    workload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    semantic_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    coverage_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    equivalence_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    recommendation_category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    recommendation_rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="awaiting_review")
    active_semantic_method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_illustrative_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # Case-level multi-pair rollup (additive; NULL for legacy single-pair runs).
    summary_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Phase 2: reproducibility pins. The policy/curriculum versions and the
    # evidence fingerprint recorded at run time make a result reproducible and
    # let a retry detect "same inputs -> same analysis" instead of inserting
    # a duplicate row. `stale` marks results invalidated by a later evidence
    # change; a stale analysis is never published.
    policy_version: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    source_curriculum_version: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    target_curriculum_version: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    evidence_fingerprint: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    # Phase 3 reproducibility pins: explicit version ids + deterministic
    # settings/input fingerprints (NULL on legacy runs -> component checks).
    source_curriculum_version_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("curriculum_versions.id", ondelete="SET NULL"), nullable=True
    )
    target_curriculum_version_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("curriculum_versions.id", ondelete="SET NULL"), nullable=True
    )
    settings_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    input_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    stale: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    stale_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    case: Mapped["StudentCase"] = relationship(back_populates="analyses")
    outcome_mappings: Mapped[list["OutcomeMapping"]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan"
    )
    pairs: Mapped[list["AnalysisPair"]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan", order_by="AnalysisPair.id"
    )
    exclusions: Mapped[list["AnalysisPairExclusion"]] = relationship(
        back_populates="analysis", cascade="all, delete-orphan",
        order_by="AnalysisPairExclusion.id",
    )


class OutcomeMapping(Base, TimestampMixin):
    __tablename__ = "outcome_mappings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), index=True)
    # Additive: scopes an outcome mapping to one candidate pair. NULL = legacy
    # single-pair analysis row (pre multi-pair runs). Never re-pointed.
    pair_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("analysis_pairs.id", ondelete="CASCADE"), nullable=True, index=True
    )
    target_outcome_id: Mapped[int] = mapped_column(ForeignKey("learning_outcomes.id", ondelete="CASCADE"))
    source_outcome_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("learning_outcomes.id", ondelete="SET NULL"), nullable=True
    )
    similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    partial_support: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    coverage_status: Mapped[str] = mapped_column(String(48), default="unresolved")
    # unresolved_no_source_evidence | pending_faculty_adjudication |
    # reviewer_covered | reviewer_not_covered | partial_* (auto_* kept only for
    # legacy rows: automatic suggestions NEVER write covered_flag anymore)
    resolved_for_calc: Mapped[bool] = mapped_column(Boolean, default=False)
    covered_flag: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    reviewer_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    importance_weight: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    analysis: Mapped["Analysis"] = relationship(back_populates="outcome_mappings")
    pair: Mapped[Optional["AnalysisPair"]] = relationship(back_populates="outcome_mappings")
    target_outcome: Mapped["LearningOutcome"] = relationship(foreign_keys=[target_outcome_id])
    source_outcome: Mapped[Optional["LearningOutcome"]] = relationship(
        foreign_keys=[source_outcome_id]
    )


class AnalysisPair(Base, TimestampMixin):
    """One evaluated candidate source-record x target-record pair in an analysis.

    A candidate is NOT an equivalent course. `pair_status == "evidence_supported"`
    requires a successfully calculated Eq.5 result (status ok) on a VERIFIED
    source record; every other pair stays explicitly insufficient-evidence.
    Faculty review is always required and nothing here is auto-approved.
    """

    __tablename__ = "analysis_pairs"
    __table_args__ = (
        UniqueConstraint(
            "analysis_id", "source_record_id", "target_record_id",
            name="ux_analysis_pairs_triple",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(
        ForeignKey("analyses.id", ondelete="CASCADE"), index=True
    )
    source_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True, index=True
    )
    target_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Denormalized display values (stable even if records are re-pointed).
    source_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    target_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    target_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    target_credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    source_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    target_verified: Mapped[bool] = mapped_column(Boolean, default=False)

    # mapping | same_code | exact_title | semantic_strong | semantic_partial |
    # explicit_selection (legacy API call with record ids)
    tier: Mapped[str] = mapped_column(String(32))
    candidate_scores_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    signals_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    workload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    semantic_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    coverage_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    equivalence_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    recommendation_category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    recommendation_rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    eq5_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    eq5_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # evidence_supported | insufficient_evidence
    pair_status: Mapped[str] = mapped_column(String(32), default="insufficient_evidence")
    insufficient_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Phase 4: curriculum evolution evidence (advisory only; never alters Eq.1–7,
    # pair_status, policy gates, or approval state). Null = same curriculum version;
    # non-null object = either full evolution payload or {"skipped_reason": "..."}.
    evolution_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    requires_faculty_review: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_approved: Mapped[bool] = mapped_column(Boolean, default=False)

    analysis: Mapped["Analysis"] = relationship(back_populates="pairs")
    outcome_mappings: Mapped[list["OutcomeMapping"]] = relationship(
        back_populates="pair", cascade="all, delete-orphan"
    )
    prerequisite_assessments: Mapped[list["PrerequisiteAssessment"]] = relationship(
        back_populates="pair", cascade="all, delete-orphan"
    )


class PrerequisiteAssessment(Base, TimestampMixin):
    """Evidence-linked reviewer assessment of ONE target prerequisite criterion.

    The evidence-linked prerequisite workflow for Equation 5 (S_pre): each
    documented prerequisite criterion of the pair's target course is assessed
    explicitly by a reviewer against a linked source-record evidence item.

    Status semantics (derived server-side at write time, never client-supplied):
    - matched:     reviewer marks satisfied AND the linked source record passes
                   the verified-pass evidence gate (record verified + printed
                   pass grade) — the ONLY status that counts as satisfied.
    - provisional: reviewer marks satisfied but the linked evidence is not
                   independently verified — recorded for transparency, NEVER
                   counted toward S_pre.
    - unmatched:   reviewer's explicit definitive verdict that the criterion is
                   not satisfied (counts as not satisfied in the ratio).

    Similar course names or auto-suggested candidates never write this table —
    only an explicit reviewer decision does (no automatic inference).
    """

    __tablename__ = "prerequisite_assessments"
    __table_args__ = (
        UniqueConstraint("pair_id", "criterion", name="ux_prereq_assess_pair_criterion"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pair_id: Mapped[int] = mapped_column(
        ForeignKey("analysis_pairs.id", ondelete="CASCADE"), index=True
    )
    criterion: Mapped[str] = mapped_column(String(512))
    criterion_index: Mapped[int] = mapped_column(Integer, default=0)
    satisfied: Mapped[bool] = mapped_column(Boolean, default=False)
    # matched | provisional | unmatched (derived from evidence at write time)
    status: Mapped[str] = mapped_column(String(16))
    source_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True
    )
    reviewer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Snapshot of the linked evidence state when the reviewer decided.
    evidence_verified: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    evidence_basis: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    pair: Mapped["AnalysisPair"] = relationship(back_populates="prerequisite_assessments")
    source_record: Mapped[Optional["AcademicRecord"]] = relationship()


class PrerequisiteAspectLink(Base, TimestampMixin):
    """Reviewer decision for ONE aspect of ONE prerequisite criterion.

    A compound criterion ("basic mathematics AND elementary problem solving")
    is reviewed aspect by aspect, and every aspect may be supported by its
    own source-course evidence record. One course is never assumed to cover
    two aspects.

    Distinctions kept explicit:
    - ``content_support``  — how the stored course content evidences the
      aspect: ``stored_content`` (syllabus / objectives / description),
      ``title_only`` (title wording only, reviewer justification required) or
      ``none`` (no stored support — reviewer justification required).
    - ``decision``         — the reviewer's verdict: ``supported``,
      ``provisional`` or ``unsupported``.
    - ``evidence_verified`` — the EXISTING verified-pass gate (record verified
      AND printed pass evidence). A pass grade or a reviewer label alone is
      never content-coverage proof and never satisfies this gate.

    ``history_json`` keeps the append-only decision history for this link.
    """

    __tablename__ = "prerequisite_aspect_links"
    __table_args__ = (
        UniqueConstraint(
            "pair_id",
            "criterion",
            "aspect",
            "source_record_id",
            name="ux_prereq_aspect_link",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pair_id: Mapped[int] = mapped_column(
        ForeignKey("analysis_pairs.id", ondelete="CASCADE"), index=True
    )
    criterion: Mapped[str] = mapped_column(String(512))
    criterion_index: Mapped[int] = mapped_column(Integer, default=0)
    aspect: Mapped[str] = mapped_column(String(512))
    source_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL")
    )
    decision: Mapped[str] = mapped_column(String(16))
    content_support: Mapped[str] = mapped_column(String(32), default="none")
    content_terms: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    justification_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence_verified: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    evidence_basis: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    record_verified: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    reviewer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    history_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    pair: Mapped["AnalysisPair"] = relationship()
    source_record: Mapped[Optional["AcademicRecord"]] = relationship()


class AnalysisPairExclusion(Base, TimestampMixin):
    """A cross-type pair that is NOT offered as an ordinary candidate.

    Persisted for transparency only: the pair was considered and rejected as a
    direct candidate (e.g. theory -> lab without restructuring evidence). No
    equation is evaluated, no outcome mapping is written, and nothing here is
    ever approved for credit transfer.
    """

    __tablename__ = "analysis_pair_exclusions"
    __table_args__ = (
        UniqueConstraint(
            "analysis_id", "source_record_id", "target_record_id",
            name="ux_analysis_pair_exclusions_triple",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(
        ForeignKey("analyses.id", ondelete="CASCADE"), index=True
    )
    source_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True, index=True
    )
    target_record_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    target_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    target_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_kind: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    target_kind: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    reason: Mapped[str] = mapped_column(String(64))
    # rejected | needs_data — how the pair was classified when it was not
    # offered as a candidate.
    bucket: Mapped[str] = mapped_column(String(16), default="rejected")
    detail_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    analysis: Mapped["Analysis"] = relationship(back_populates="exclusions")


class Competency(Base, TimestampMixin):
    __tablename__ = "competencies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    subject_area: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    scale_max: Mapped[int] = mapped_column(Integer, default=4)
    is_illustrative_demo: Mapped[bool] = mapped_column(Boolean, default=False)


class CompetencyRequirement(Base, TimestampMixin):
    __tablename__ = "competency_requirements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competency_id: Mapped[int] = mapped_column(ForeignKey("competencies.id", ondelete="CASCADE"))
    course_version_id: Mapped[int] = mapped_column(
        ForeignKey("course_versions.id", ondelete="CASCADE"), index=True
    )
    outcome_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("learning_outcomes.id", ondelete="SET NULL"), nullable=True
    )
    required_level: Mapped[float] = mapped_column(Float)
    criticality: Mapped[int] = mapped_column(Integer, default=3)  # 1-5
    urgency: Mapped[int] = mapped_column(Integer, default=3)  # 1-5
    # Phase 3 lifecycle: retirement is a flag, never a delete — historical
    # gap rows keep referencing this requirement as their provenance.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    competency: Mapped["Competency"] = relationship()


class CompetencyGap(Base, TimestampMixin):
    __tablename__ = "competency_gaps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("student_cases.id", ondelete="CASCADE"), index=True)
    competency_id: Mapped[int] = mapped_column(ForeignKey("competencies.id", ondelete="CASCADE"))
    requirement_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("competency_requirements.id", ondelete="SET NULL"), nullable=True
    )
    analysis_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True
    )
    required_level: Mapped[float] = mapped_column(Float)
    demonstrated_level: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    gap_status: Mapped[str] = mapped_column(String(32), default="unassessed")
    # assessed_gap | no_gap_assessed | potential_gap | unassessed | insufficient_evidence
    raw_gap: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    normalized_severity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    criticality: Mapped[int] = mapped_column(Integer, default=3)
    urgency: Mapped[int] = mapped_column(Integer, default=3)
    priority_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    evidence_source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    recommended_intervention: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    validation_status: Mapped[str] = mapped_column(String(32), default="pending")
    # pending | validated | still_gap | not_applicable

    case: Mapped["StudentCase"] = relationship(back_populates="competency_gaps")
    competency: Mapped["Competency"] = relationship()


class CompetencyAssessment(Base, TimestampMixin):
    __tablename__ = "competency_assessments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("student_cases.id", ondelete="CASCADE"), index=True)
    competency_id: Mapped[int] = mapped_column(ForeignKey("competencies.id", ondelete="CASCADE"))
    assessment_type: Mapped[str] = mapped_column(String(32))  # theoretical | practical
    rubric: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    required_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    demonstrated_result: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    demonstrated_proficiency: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    assessment_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    reviewer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    evidence_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    validation_outcome: Mapped[str] = mapped_column(String(32), default="pending")
    # pending | sufficient | insufficient

    case: Mapped["StudentCase"] = relationship(back_populates="assessments")
    competency: Mapped["Competency"] = relationship()


class RecoveryResource(Base, TimestampMixin):
    __tablename__ = "recovery_resources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    title: Mapped[str] = mapped_column(String(255))
    activity_type: Mapped[str] = mapped_column(String(64))
    # bridge_module | reading | practical | programming | lab | project | assessment | review | full_course
    topics: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    competency_codes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # comma codes
    estimated_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    prerequisites: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    learning_objective: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    validation_method: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Phase 6 applicability. Blank scope means institution/programme/
    # curriculum agnostic, not "unknown institution". A populated scope is
    # an explicit restriction and must match the target context.
    institution: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    programme: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    curriculum_version_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Provenance of the catalogue entry itself (institution_configured |
    # university_provided | ...). Provisional/demo provenance is excluded
    # from production feasibility and ranking.
    authority_class: Mapped[str] = mapped_column(
        String(64), default="institution_configured", nullable=False
    )
    is_illustrative_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # Phase 3 lifecycle: retired resources stay in the catalogue (history
    # preserved) but are never selected for new recovery plans.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class PathwaySelection(Base, TimestampMixin):
    """Phase 7: faculty-authorized selection of ONE Phase 6 candidate pathway.

    Selection is the smallest authorized boundary between advisory candidate
    synthesis and recovery obligations: candidates stay `candidate_unselected`
    until assigned faculty/admin selects one against the exact pathway
    fingerprint they reviewed. At most one row per case is `selected` at a
    time (partial unique index); superseded selections are preserved.
    """

    __tablename__ = "pathway_selections"
    __table_args__ = (
        Index(
            "ux_pathway_selections_active_case",
            "case_id",
            unique=True,
            sqlite_where=text("selection_status = 'selected'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    analysis_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True
    )
    pathway_id: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(128))
    selected_options_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    additional_learning: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    conditional: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    selection_status: Mapped[str] = mapped_column(String(32), default="selected")
    # selected | superseded
    selected_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    selected_by_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)


class RecoveryPlan(Base, TimestampMixin):
    __tablename__ = "recovery_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("student_cases.id", ondelete="CASCADE"), index=True)
    analysis_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True
    )
    # proposed | authorized | superseded (Phase 7 lifecycle; legacy plans
    # stay 'proposed' until a faculty authorization act).
    status: Mapped[str] = mapped_column(String(32), default="proposed")
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Phase 7 authorization + revision lineage (additive).
    authorized_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    authorized_by_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    authorized_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    supersedes_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recovery_plans.id", ondelete="SET NULL"), nullable=True
    )
    pathway_selection_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("pathway_selections.id", ondelete="SET NULL"), nullable=True
    )
    generation_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    case: Mapped["StudentCase"] = relationship(back_populates="recovery_plans")
    items: Mapped[list["RecoveryItem"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )


class RecoveryItem(Base, TimestampMixin):
    __tablename__ = "recovery_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("recovery_plans.id", ondelete="CASCADE"), index=True)
    competency_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("competencies.id", ondelete="SET NULL"), nullable=True
    )
    gap_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("competency_gaps.id", ondelete="SET NULL"), nullable=True
    )
    resource_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recovery_resources.id", ondelete="SET NULL"), nullable=True
    )
    activity_type: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(255))
    rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    estimated_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    learning_objective: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    validation_method: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    prerequisites: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    priority_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    completion_status: Mapped[str] = mapped_column(String(32), default="not_started")
    # not_started | in_progress | completed
    # Phase 3: faculty-linked bridge task. `assessment_criteria` is the
    # rubric the assigned faculty member requires; `mandatory` items must be
    # verified before an approval decision may be published. Verified state
    # itself is DERIVED from the append-only assessment history (never a
    # column) so an earlier pass can never be silently overwritten.
    assessment_criteria: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mandatory: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    plan: Mapped["RecoveryPlan"] = relationship(back_populates="items")
    competency: Mapped[Optional["Competency"]] = relationship()
    submissions: Mapped[list["RecoverySubmission"]] = relationship(
        back_populates="item", cascade="all, delete-orphan", order_by="RecoverySubmission.id"
    )
    assessments: Mapped[list["RecoveryAssessment"]] = relationship(
        back_populates="item", cascade="all, delete-orphan", order_by="RecoveryAssessment.id"
    )


class RPLEvidence(Base, TimestampMixin):
    __tablename__ = "rpl_evidence"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("student_cases.id", ondelete="CASCADE"), index=True)
    evidence_type: Mapped[str] = mapped_column(String(64))
    # certification | employment | workplace_training | mooc | micro_credential | portfolio
    title: Mapped[str] = mapped_column(String(255))
    issuer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    stated_competencies: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    verification_status: Mapped[str] = mapped_column(String(32), default="unverified")
    # verified | unverified | disputed
    reviewer_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    case: Mapped["StudentCase"] = relationship(back_populates="rpl_evidence")


class CurriculumComparison(Base, TimestampMixin):
    __tablename__ = "curriculum_comparisons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"))
    source_version_label: Mapped[str] = mapped_column(String(64))
    target_version_label: Mapped[str] = mapped_column(String(64))
    result_json: Mapped[str] = mapped_column(Text)
    semantic_method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class EvaluationCase(Base, TimestampMixin):
    __tablename__ = "evaluation_cases"
    __table_args__ = (UniqueConstraint("dataset_id", "source_title", "target_title"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_id: Mapped[str] = mapped_column(String(64), index=True)
    dataset_version: Mapped[str] = mapped_column(String(32), default="v1")
    group_key: Mapped[str] = mapped_column(String(128), index=True)
    split: Mapped[str] = mapped_column(String(32))  # development | validation | heldout_test
    source_title: Mapped[str] = mapped_column(String(255))
    target_title: Mapped[str] = mapped_column(String(255))
    source_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    target_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expert_label: Mapped[str] = mapped_column(String(48))
    # equivalent | partial_bridge_needed | not_equivalent | insufficient_evidence
    is_illustrative_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    source_institution: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    target_institution: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Optional Eq.5 component inputs for the proposed method, JSON:
    # {"source_workload","target_workload","coverage","source_bloom","target_bloom","prereq_ratio"}
    components_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Phase 9: expert annotations (multiple reviewers, with rationale)
    annotations: Mapped[list["EvaluationAnnotation"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )


class EvaluationRun(Base, TimestampMixin):
    __tablename__ = "evaluation_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    dataset_id: Mapped[str] = mapped_column(String(64))
    dataset_version: Mapped[str] = mapped_column(String(32), default="v1")
    purpose: Mapped[str] = mapped_column(String(32), default="calibration")
    # calibration | heldout_test
    config_json: Mapped[str] = mapped_column(Text)
    results_json: Mapped[str] = mapped_column(Text)


class EvaluationAnnotation(Base, TimestampMixin):
    """Phase 9: Expert annotation of an evaluation case.
    
    Each annotation represents one reviewer's independent academic equivalence
    judgment. Original annotations are preserved; disagreements are resolved
    through an authorized process. The adjudicated label is stored in the
    case's expert_label field.
    """
    
    __tablename__ = "evaluation_annotations"
    __table_args__ = (
        UniqueConstraint("case_id", "reviewer_id", name="uq_annotation_case_reviewer"),
    )
    
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("evaluation_cases.id", ondelete="CASCADE"), index=True
    )
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # equivalent | partial_bridge_needed | not_equivalent | insufficient_evidence
    label: Mapped[str] = mapped_column(String(48))
    rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Insufficient evidence flag for this specific annotation
    insufficient_evidence: Mapped[bool] = mapped_column(Boolean, default=False)
    # Whether this annotation was hidden during independent review (to reduce anchoring)
    hidden_during_review: Mapped[bool] = mapped_column(Boolean, default=False)
    
    case: Mapped["EvaluationCase"] = relationship(back_populates="annotations")
    reviewer: Mapped["User"] = relationship()


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_illustrative_default: Mapped[bool] = mapped_column(Boolean, default=True)


class SettingRevision(Base, TimestampMixin):
    """Append-only audit of every settings change (Phase 3 governance)."""

    __tablename__ = "setting_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(128), index=True)
    old_value_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    new_value_json: Mapped[str] = mapped_column(Text)
    changed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    changed_by_role: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


# ---------------------------------------------------------------------------
# Curriculum intelligence module (imported from official curriculum PDFs).
# Source documents are never modified; every offering keeps filename + page.
# ---------------------------------------------------------------------------


class University(Base, TimestampMixin):
    __tablename__ = "universities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    address_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    programmes: Mapped[list["Programme"]] = relationship(
        back_populates="university", cascade="all, delete-orphan"
    )


class Programme(Base, TimestampMixin):
    __tablename__ = "programmes"
    __table_args__ = (UniqueConstraint("university_id", "track_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    university_id: Mapped[int] = mapped_column(
        ForeignKey("universities.id", ondelete="CASCADE"), index=True
    )
    # Unified analysis track: Data Science and Data Science & AI are treated as
    # one compatible track for comparison, while each curriculum version keeps
    # its original programme title (see CurriculumVersion.title_original).
    track_code: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(512))
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    university: Mapped["University"] = relationship(back_populates="programmes")
    curriculum_versions: Mapped[list["CurriculumVersion"]] = relationship(
        back_populates="programme", cascade="all, delete-orphan"
    )


class CurriculumVersion(Base, TimestampMixin):
    __tablename__ = "curriculum_versions"
    # Phase 4 final gate: no UNIQUE(programme_id, year) — same-year revisions
    # are distinct rows selected by stable id (pins), never by year alone.
    # Year-only lookups remain labelled preliminary fallbacks in resolvers.

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    programme_id: Mapped[int] = mapped_column(
        ForeignKey("programmes.id", ondelete="CASCADE"), index=True
    )
    year: Mapped[int] = mapped_column(Integer, index=True)
    # Exact programme title line as printed in the source PDF for this year.
    title_original: Mapped[str] = mapped_column(String(512))
    # Detected PDF layout: "legacy" (2023-style) or "modern" (CIA/TEE tables).
    format: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # "cia_tee" when CIA/TEE columns exist, "total_only" otherwise.
    marks_scheme: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    declared_total_credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    declared_total_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    computed_total_credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    computed_total_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    validation_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Verbatim department line from the PDF header for this year.
    department_original: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Non-course curriculum components captured verbatim (induction programme,
    # MOOC footnotes, etc.) as JSON list: [{"kind","page","text"}, ...].
    components_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    programme: Mapped["Programme"] = relationship(back_populates="curriculum_versions")
    semesters: Mapped[list["Semester"]] = relationship(
        back_populates="curriculum_version", cascade="all, delete-orphan"
    )
    offerings: Mapped[list["CurriculumCourse"]] = relationship(
        back_populates="curriculum_version", cascade="all, delete-orphan"
    )


class Semester(Base, TimestampMixin):
    __tablename__ = "semesters"
    __table_args__ = (UniqueConstraint("curriculum_version_id", "number"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    curriculum_version_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(32))  # e.g. "SEMESTER–I"
    declared_total_credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    declared_total_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    computed_total_credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    computed_total_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    declared_cia_total: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    declared_tee_total: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Raw declared hour cells (may be non-numeric, e.g. "15+2*").
    declared_l_hours_raw: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    declared_t_hours_raw: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    declared_p_hours_raw: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    total_hours_raw: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    curriculum_version: Mapped["CurriculumVersion"] = relationship(
        back_populates="semesters"
    )
    offerings: Mapped[list["CurriculumCourse"]] = relationship(
        back_populates="semester", cascade="all, delete-orphan"
    )


class CurriculumCourse(Base, TimestampMixin):
    """One course offering inside a specific curriculum version + semester.

    Identity is (curriculum_version_id, course_code): the same code can carry
    different content in different years and must never be merged across
    versions. Zero-credit / zero-hour rows (audits, GPC, projects) are kept.
    """

    __tablename__ = "curriculum_courses"
    __table_args__ = (UniqueConstraint("curriculum_version_id", "course_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    curriculum_version_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="CASCADE"), index=True
    )
    semester_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("semesters.id", ondelete="CASCADE"), nullable=True, index=True
    )
    course_code: Mapped[str] = mapped_column(String(64), index=True)
    course_name: Mapped[str] = mapped_column(String(512))
    lecture_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tutorial_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    practical_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    credits: Mapped[float] = mapped_column(Float, default=0.0)
    cia_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tee_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    total_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    marks_scheme: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Canonical type: HSMC/BSC/ESC/PCC/PEC/OEC/AUC/PROJ/GPC (normalised).
    course_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Verbatim type cell from the PDF (e.g. "HS", "AUC*", "PC").
    course_type_source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # theory | lab | project | internship | seminar | viva | elective_group |
    # audit | gpc | other
    component_kind: Mapped[str] = mapped_column(String(32), default="theory")
    is_elective_group: Mapped[bool] = mapped_column(Boolean, default=False)
    is_audit: Mapped[bool] = mapped_column(Boolean, default=False)
    elective_group_label: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    sort_order: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_row_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_document: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    curriculum_version: Mapped["CurriculumVersion"] = relationship(
        back_populates="offerings"
    )
    semester: Mapped[Optional["Semester"]] = relationship(back_populates="offerings")
    elective_group: Mapped[Optional["ElectiveGroup"]] = relationship(
        back_populates="course_offering", cascade="all, delete-orphan", uselist=False
    )


class ElectiveGroup(Base, TimestampMixin):
    """An elective slot (e.g. PEC-CSD501 'Elective-I') and its options."""

    __tablename__ = "elective_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    curriculum_course_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_courses.id", ondelete="CASCADE"), unique=True, index=True
    )
    label: Mapped[str] = mapped_column(String(128))  # "Elective-I" / "PEC - I"
    group_kind: Mapped[str] = mapped_column(String(16))  # PEC | OEC | OTHER
    option_count: Mapped[int] = mapped_column(Integer, default=0)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    course_offering: Mapped["CurriculumCourse"] = relationship(
        back_populates="elective_group"
    )
    options: Mapped[list["ElectiveOption"]] = relationship(
        back_populates="group", cascade="all, delete-orphan"
    )


class ElectiveOption(Base, TimestampMixin):
    __tablename__ = "elective_options"
    __table_args__ = (UniqueConstraint("elective_group_id", "option_label"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    elective_group_id: Mapped[int] = mapped_column(
        ForeignKey("elective_groups.id", ondelete="CASCADE"), index=True
    )
    option_label: Mapped[str] = mapped_column(String(8))  # "A", "B", ...
    title: Mapped[str] = mapped_column(String(512))
    lecture_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tutorial_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    practical_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Modern option tables carry a separate "Credit Hours" column (contact hrs).
    credit_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sort_order: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    group: Mapped["ElectiveGroup"] = relationship(back_populates="options")


class CurriculumSource(Base, TimestampMixin):
    """Traceability record for one source PDF file (never modified)."""

    __tablename__ = "curriculum_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_path: Mapped[str] = mapped_column(Text)  # repo-relative, POSIX separators
    file_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    file_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    page_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    curriculum_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    year_detected: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    programme_title_detected: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Explicit administrator-asserted document authority for structure
    # imports: university_provided | reconstructed_provisional | unknown.
    # Never defaults to official — absence stays "unknown".
    authority_class: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="discovered")
    # discovered | imported | failed | skipped
    curriculum_version_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="SET NULL"), nullable=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_imported_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    runs: Mapped[list["CurriculumImportRun"]] = relationship(
        back_populates="source", cascade="all, delete-orphan"
    )


class CurriculumImportRun(Base, TimestampMixin):
    __tablename__ = "curriculum_import_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_sources.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(32))  # success | skipped_duplicate | failed
    triggered_by: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    courses_imported: Mapped[int] = mapped_column(Integer, default=0)
    semesters_imported: Mapped[int] = mapped_column(Integer, default=0)
    options_imported: Mapped[int] = mapped_column(Integer, default=0)
    validation_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    source: Mapped["CurriculumSource"] = relationship(back_populates="runs")


class CurriculumVersionComparison(Base, TimestampMixin):
    """Persisted, reproducible year-pair curriculum diff."""

    __tablename__ = "curriculum_version_comparisons"
    __table_args__ = (
        UniqueConstraint("source_version_id", "target_version_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_version_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="CASCADE"), index=True
    )
    target_version_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="CASCADE"), index=True
    )
    result_json: Mapped[str] = mapped_column(Text)
    semantic_method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class CourseEquivalenceMapping(Base, TimestampMixin):
    """Structural equivalence classification between two curriculum offerings.

    Content-level equivalence is never claimed from titles alone: content_status
    stays 'pending_detailed_syllabus' until unit-wise syllabus evidence exists.
    """

    __tablename__ = "course_equivalence_mappings"
    __table_args__ = (
        UniqueConstraint("source_offering_id", "target_offering_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_offering_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_courses.id", ondelete="CASCADE"), index=True
    )
    target_offering_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_courses.id", ondelete="CASCADE"), index=True
    )
    classification: Mapped[str] = mapped_column(String(48))
    # exact_match | strong_match | partial_match | weak_match | no_match |
    # requires_faculty_review
    requires_faculty_review: Mapped[bool] = mapped_column(Boolean, default=True)
    content_status: Mapped[str] = mapped_column(
        String(48), default="pending_detailed_syllabus"
    )
    scores_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class AcademicResultEvidence(Base, TimestampMixin):
    """Examination result evidence transcribed from grade cards.

    One row per AcademicRecord (source role) that has printed result evidence.
    Traceable to the source PDF filename and page. Values are copied exactly
    as printed — never inferred. `pass_status` is the EXAMINATION COMPLETION
    status (pass/fail/None); it is fully separate from `AcademicRecord.verified`
    (evidence authenticity). Null pass_status means no grade was printed —
    it is never treated as a pass or a fail.
    """

    __tablename__ = "academic_result_evidence"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    academic_record_id: Mapped[int] = mapped_column(
        ForeignKey("academic_records.id", ondelete="CASCADE"),
        unique=True,
        index=True,
    )
    course_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    course_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    semester_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    academic_year: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    exam_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    semester_result: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    letter_grade: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    grade_point: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    marks_obtained: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    marks_full: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    credit_earned: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    credit_points: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # pass | fail | None (None = no grade printed; never invented)
    pass_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    source_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Provenance of the transcription (marksheet-transcribed) and the explicit
    # evidence state. The state is never promoted by an import:
    # marksheet_transcribed -> human_reviewed -> institution_verified.
    provenance: Mapped[str] = mapped_column(
        String(32), default="marksheet-transcribed", nullable=False
    )
    verification_state: Mapped[str] = mapped_column(
        String(32), default="marksheet_transcribed", nullable=False
    )
    source_pdf_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_pdf_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    imported_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    transcription_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Course-wise review outcome (never promoted automatically).
    review_decision: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Explicit institutional attestation (separate from human review).
    attested_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    attested_institution: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    attestation_reference: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    attested_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Phase 2: document revisions. The counter is the CURRENT revision number;
    # every historical revision lives in academic_result_evidence_revisions
    # (append-only). A corrected transcription creates revision N+1 and resets
    # the verification state — verification always belongs to ONE revision.
    current_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    record: Mapped["AcademicRecord"] = relationship(back_populates="evidence")
    revisions: Mapped[list["AcademicResultEvidenceRevision"]] = relationship(
        back_populates="evidence",
        cascade="all, delete-orphan",
        order_by="AcademicResultEvidenceRevision.revision",
    )
    reviews: Mapped[list["AcademicResultEvidenceReview"]] = relationship(
        back_populates="evidence", cascade="all, delete-orphan"
    )


class AcademicResultEvidenceRevision(Base, TimestampMixin):
    """Append-only document revision of one transcribed result evidence row.

    Revision 1 is written when the grade card is first imported; each
    corrected transcription appends the next revision and keeps the previous
    snapshot untouched. A review decision is always linked to the exact
    revision that was reviewed (``AcademicResultEvidenceReview.
    evidence_revision_id``).
    """

    __tablename__ = "academic_result_evidence_revisions"
    __table_args__ = (
        UniqueConstraint(
            "academic_result_evidence_id", "revision",
            name="ux_evidence_revisions_evidence_revision",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    academic_result_evidence_id: Mapped[int] = mapped_column(
        ForeignKey("academic_result_evidence.id", ondelete="CASCADE"), index=True
    )
    revision: Mapped[int] = mapped_column(Integer)
    # Full snapshot of the transcribed values as of this revision.
    snapshot_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_pdf_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_pdf_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    evidence: Mapped["AcademicResultEvidence"] = relationship(back_populates="revisions")


class AcademicResultEvidenceReview(Base, TimestampMixin):
    """Append-only audit trail of course-wise evidence review decisions.

    One row per decision (human review, rejection or institutional
    attestation). Rows are never updated or deleted: the current state lives
    on the evidence row, the history lives here.
    """

    __tablename__ = "academic_result_evidence_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    academic_result_evidence_id: Mapped[int] = mapped_column(
        ForeignKey("academic_result_evidence.id", ondelete="CASCADE"), index=True
    )
    decision: Mapped[str] = mapped_column(String(32))
    reviewer: Mapped[str] = mapped_column(String(128))
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence_reference: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_pdf_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_pdf_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    previous_state: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    resulting_state: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Phase 2: the decision is bound to the EXACT document revision that was
    # reviewed, and the reviewer is linked to the session user account.
    # Both nullable so legacy audit rows stay valid.
    evidence_revision_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("academic_result_evidence_revisions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    reviewer_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    evidence: Mapped["AcademicResultEvidence"] = relationship(back_populates="reviews")


class SyllabusDocument(Base, TimestampMixin):
    """One detailed-syllabus PDF (never modified by the system).

    Provenance record: exact file, SHA-256, page count and the authority
    class of the document. `authority_class` distinguishes university-issued
    PDFs from AI-reconstructed provisional drafts; the distinction must
    survive into every SyllabusCourse row derived from this document.
    """

    __tablename__ = "syllabus_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_path: Mapped[str] = mapped_column(Text)  # repo-relative, POSIX
    file_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    file_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    page_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # university_provided | ai_reconstructed_provisional_2026
    authority_class: Mapped[str] = mapped_column(String(64))
    # discovered | imported | failed
    status: Mapped[str] = mapped_column(String(32), default="discovered")
    curriculum_version_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    courses: Mapped[list["SyllabusCourse"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class SyllabusCourse(Base, TimestampMixin):
    """Detailed academic content for ONE course in ONE syllabus document.

    Matched to the official structure by (curriculum_version_id,
    course_code) — that key is unique, which makes the import idempotent.
    Structure columns here are a *copy of what the PDF says*; the official
    `curriculum_courses` row remains authoritative and is never written by
    the syllabus import. `structure_match_status` records the Phase-C
    comparison result.

    Analysis linkage: `syllabus_linkage.link_case_syllabus` copies this
    table's detail into analysis-facing CourseVersion text columns and
    `learning_outcomes` — additively (empty fields only), idempotently,
    and with provenance (`course_versions.syllabus_course_id`,
    `learning_outcomes.syllabus_outcome_id`). The official `curriculum_*`
    rows remain authoritative and are never written here or by linkage.
    """

    __tablename__ = "syllabus_courses"
    __table_args__ = (
        UniqueConstraint("curriculum_version_id", "course_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    syllabus_document_id: Mapped[int] = mapped_column(
        ForeignKey("syllabus_documents.id", ondelete="CASCADE"), index=True
    )
    curriculum_version_id: Mapped[int] = mapped_column(
        ForeignKey("curriculum_versions.id", ondelete="CASCADE"), index=True
    )
    curriculum_course_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("curriculum_courses.id", ondelete="SET NULL"), nullable=True
    )
    course_code: Mapped[str] = mapped_column(String(64), index=True)
    course_name: Mapped[str] = mapped_column(String(512))
    semester_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # --- structure as printed in this PDF (never overwrites official rows) ---
    credits: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    lecture_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tutorial_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    practical_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    course_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    cia_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tee_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    total_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # --- detailed academic content (verbatim where present) ---
    objectives_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    prerequisites_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Phase 2: explicit prerequisite status on the syllabus course itself
    # (listed | confirmed_none | unknown) so a governed decision persists
    # and is readable even before any CourseVersion is linked. Default
    # unknown = not yet determined, never "no prerequisites".
    prerequisite_status: Mapped[str] = mapped_column(
        String(16), default="unknown", nullable=False
    )
    textbooks_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    references_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Raw header fields as printed (contact, allotted hour, L-T-P, evaluation).
    header_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Verbatim "Reconstruction note:" line (provisional documents only).
    reconstruction_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # --- provenance ---
    # university_provided | ai_reconstructed_provisional_2026
    authority_class: Mapped[str] = mapped_column(String(64))
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # matched | mismatch | unmatched  (Phase-C comparison vs official structure)
    structure_match_status: Mapped[str] = mapped_column(String(32), default="unchecked")
    structure_mismatch_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    document: Mapped["SyllabusDocument"] = relationship(back_populates="courses")
    outcomes: Mapped[list["SyllabusOutcome"]] = relationship(
        back_populates="course", cascade="all, delete-orphan"
    )
    modules: Mapped[list["SyllabusModule"]] = relationship(
        back_populates="course",
        cascade="all, delete-orphan",
        order_by="SyllabusModule.module_index",
    )


class SyllabusOutcome(Base, TimestampMixin):
    """One CO line, preserved verbatim, with SEPARATE inferred Bloom data.

    `description` is the exact outcome text from the PDF. `bloom_level` is
    only ever an inference: `bloom_inferred` is always True for imported
    rows and `bloom_inference_method` documents the lexicon used. No
    importance/faculty weight is ever stored here.
    """

    __tablename__ = "syllabus_outcomes"
    __table_args__ = (
        UniqueConstraint("syllabus_course_id", "outcome_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    syllabus_course_id: Mapped[int] = mapped_column(
        ForeignKey("syllabus_courses.id", ondelete="CASCADE"), index=True
    )
    outcome_code: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text)
    bloom_level: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 0-5
    bloom_inferred: Mapped[bool] = mapped_column(Boolean, default=True)
    bloom_inference_method: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    course: Mapped["SyllabusCourse"] = relationship(back_populates="outcomes")


class SyllabusModule(Base, TimestampMixin):
    """One module / practical / tutorial / stage with its printed hours."""

    __tablename__ = "syllabus_modules"
    __table_args__ = (
        UniqueConstraint("syllabus_course_id", "module_index"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    syllabus_course_id: Mapped[int] = mapped_column(
        ForeignKey("syllabus_courses.id", ondelete="CASCADE"), index=True
    )
    module_index: Mapped[int] = mapped_column(Integer)
    # module | practical | tutorial | stage
    module_type: Mapped[str] = mapped_column(String(32))
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    course: Mapped["SyllabusCourse"] = relationship(back_populates="modules")


class OutcomeBridgeScenario(Base, TimestampMixin):
    """Isolated provisional research-demonstration scenario.

    Links imported detailed-syllabus COs (syllabus_outcomes) to the existing
    analysis engines WITHOUT touching CASE-001, student records, OutcomeMapping
    rows, verification flags or any analysis-facing table. Re-running the
    bridge upserts on the unique (scenario, source outcome, target outcome)
    key, so it never duplicates.
    """

    __tablename__ = "outcome_bridge_scenarios"
    __table_args__ = (UniqueConstraint("name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    source_syllabus_document_id: Mapped[int] = mapped_column(
        ForeignKey("syllabus_documents.id", ondelete="CASCADE"), index=True
    )
    target_syllabus_document_id: Mapped[int] = mapped_column(
        ForeignKey("syllabus_documents.id", ondelete="CASCADE"), index=True
    )
    source_course_code: Mapped[str] = mapped_column(String(64))
    target_course_code: Mapped[str] = mapped_column(String(64))
    source_provenance: Mapped[str] = mapped_column(String(64))
    target_provenance: Mapped[str] = mapped_column(String(64))
    source_sha256: Mapped[str] = mapped_column(String(64))
    target_sha256: Mapped[str] = mapped_column(String(64))
    source_page_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    target_page_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    coverage_threshold: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(
        String(48), default="provisional_research_demo"
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    suggestions: Mapped[list["OutcomeBridgeSuggestion"]] = relationship(
        back_populates="scenario", cascade="all, delete-orphan"
    )


class OutcomeBridgeSuggestion(Base, TimestampMixin):
    """One suggested source-CO -> target-CO correspondence.

    `covered_flag` is ALWAYS NULL here: the engine only proposes; faculty
    adjudication is always pending. `counts_toward_coverage` marks the single
    best suggestion per target outcome so a target is counted once even when
    several source outcomes contribute suggestions.
    """

    __tablename__ = "outcome_bridge_suggestions"
    __table_args__ = (
        UniqueConstraint(
            "scenario_id", "source_outcome_id", "target_outcome_id",
            name="ux_outcome_bridge_triple",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scenario_id: Mapped[int] = mapped_column(
        ForeignKey("outcome_bridge_scenarios.id", ondelete="CASCADE"), index=True
    )
    source_outcome_id: Mapped[int] = mapped_column(
        ForeignKey("syllabus_outcomes.id", ondelete="CASCADE"), index=True
    )
    target_outcome_id: Mapped[int] = mapped_column(
        ForeignKey("syllabus_outcomes.id", ondelete="CASCADE"), index=True
    )
    similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_best_match: Mapped[bool] = mapped_column(Boolean, default=False)
    counts_toward_coverage: Mapped[bool] = mapped_column(Boolean, default=False)
    source_bloom_level: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    target_bloom_level: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    bloom_uncertainty_note: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    supporting_modules_json: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    faculty_adjudication_pending: Mapped[bool] = mapped_column(Boolean, default=True)
    coverage_status: Mapped[str] = mapped_column(
        String(48), default="pending_faculty_adjudication"
    )
    covered_flag: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    scenario: Mapped["OutcomeBridgeScenario"] = relationship(
        back_populates="suggestions"
    )
    source_outcome: Mapped["SyllabusOutcome"] = relationship(
        foreign_keys=[source_outcome_id]
    )
    target_outcome: Mapped["SyllabusOutcome"] = relationship(
        foreign_keys=[target_outcome_id]
    )


class AIPipelineRun(Base, TimestampMixin):
    """Idempotent one-click AI-provisional pipeline state per analysis.

    Stores only stage results, the active semantic method and warnings.
    Human/faculty decisions live in their own tables and are never written
    here; AI suggestions live in ``AISuggestion`` and never overwrite them.
    """

    __tablename__ = "ai_pipeline_runs"

    analysis_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("analyses.id", ondelete="CASCADE"), primary_key=True
    )
    stages_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    semantic_method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    semantic_model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    warnings_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    summary_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class AISuggestion(Base, TimestampMixin):
    """AI-provisional suggestions stored SEPARATELY from human decisions.

    kind: "outcome" | "prerequisite" | "eq3eq4" | "eq5" | "eq3eq4_pair"
    ref_id: related row id (outcome_mapping id / criterion index / pair id).
    These rows never write covered_flag, reviewer decisions, prerequisite
    assessments or faculty credit approvals; they are advisory only.
    """

    __tablename__ = "ai_suggestions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    analysis_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("analyses.id", ondelete="CASCADE"), index=True
    )
    pair_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("analysis_pairs.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    ref_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)


# ----- Phase 1: accounts, sessions, application lifecycle -------------------


class User(Base, TimestampMixin):
    """University account. Roles: student | faculty | admin."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # student|faculty|admin
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Phase 3: explicit publication authority. The admin/faculty role alone
    # NEVER grants the right to publish a final decision — the account must
    # carry this flag (granted by an administrator).
    can_approve: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Phase 6 pre-merge: temporary credentials (admin-issued resets/creates)
    # must be changed at first login before any other API use.
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )

    documents: Mapped[list["CaseDocument"]] = relationship(
        back_populates="uploader", foreign_keys="CaseDocument.uploaded_by"
    )


class InstallationState(Base):
    """Singleton (id=1) persistent proof that first-time setup completed.

    Inserted in the same transaction as the initial administrator, so the
    primary key enforces one-time setup at the database level across
    processes — even if every user row is later deleted, setup stays closed.
    """

    __tablename__ = "installation_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    initialized_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserEvent(Base):
    """Append-only account-management audit history (Phase 6).

    Records creations, password changes/resets, activation changes,
    approver grants, session revocations, and first-time setup. Never
    stores passwords or tokens.
    """

    __tablename__ = "user_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    actor_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    detail_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class UserSession(Base):
    """Server-side session. Only the SHA-256 of the token is stored."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class CaseEvent(Base):
    """Append-only case history. Never updated, never deleted (CASCADE on purge only)."""

    __tablename__ = "case_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # submitted | correction_requested | resubmitted | assigned | created | ...
    actor_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    actor_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    actor_role: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    detail_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class CaseSubmission(Base):
    """Immutable snapshot of every submission (draft submit and resubmission)."""

    __tablename__ = "case_submissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    submission_no: Mapped[int] = mapped_column(Integer, nullable=False)
    submitted_by: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    submitted_by_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ----- Phase 3: bridge tasks, assessments, final decisions -------------------


class RecoverySubmission(Base, TimestampMixin):
    """Append-only student submission against one recovery (bridge) task.

    Earlier submissions are never deleted or rewritten: a resubmission after
    a requested revision is a new row, so the full history stays reviewable.
    """

    __tablename__ = "recovery_submissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(
        ForeignKey("recovery_items.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[int] = mapped_column(
        ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    submitted_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    submitted_by_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    attachment_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    item: Mapped["RecoveryItem"] = relationship(back_populates="submissions")


class RecoveryAssessment(Base, TimestampMixin):
    """Append-only faculty assessment of ONE submission.

    `outcome` is sufficient | insufficient; `resubmission_requested` asks the
    student to submit again. The item's verified state is derived from the
    LATEST assessment across its submissions — submission and verified
    competency are therefore tracked separately.
    """

    __tablename__ = "recovery_assessments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    submission_id: Mapped[int] = mapped_column(
        ForeignKey("recovery_submissions.id", ondelete="CASCADE"), index=True
    )
    item_id: Mapped[int] = mapped_column(
        ForeignKey("recovery_items.id", ondelete="CASCADE"), index=True
    )
    assessed_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    assessed_by_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    # sufficient | insufficient
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    resubmission_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    item: Mapped["RecoveryItem"] = relationship(back_populates="assessments")


class FinalDecision(Base, TimestampMixin):
    """One published (or returned) decision record — append-only history.

    `snapshot_json` freezes the report payload, recognized credit items and
    credit separation at publish time: later analysis/evidence changes can
    never silently alter a published report. A partial unique index allows
    at most ONE terminal (approved | declined) decision per case, so
    duplicate or concurrent publish requests leave exactly one decision.
    """

    __tablename__ = "final_decisions"
    __table_args__ = (
        Index(
            "ux_final_decisions_terminal_case",
            "case_id",
            unique=True,
            sqlite_where=text(
                "decision IN ('approved','declined') AND published_at IS NOT NULL"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    analysis_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    # approved | declined | returned
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reentry_semester: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    decided_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_by_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    decided_by_role: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    policy_version: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    evidence_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    snapshot_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    recognized_credits: Mapped[list["RecognizedCredit"]] = relationship(
        back_populates="decision", cascade="all, delete-orphan"
    )


class RecognizedCredit(Base, TimestampMixin):
    """Course-level credit recognized by a published approval decision.

    Kept separate from `verified earned` (evidence-backed prior study) and
    `potential/candidate` transferable credits: recognized credits exist only
    because an authorised approver recorded them on an approved decision.
    """

    __tablename__ = "recognized_credits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    decision_id: Mapped[int] = mapped_column(
        ForeignKey("final_decisions.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[int] = mapped_column(
        ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    source_record_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("academic_records.id", ondelete="SET NULL"), nullable=True
    )
    pair_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("analysis_pairs.id", ondelete="SET NULL"), nullable=True
    )
    course_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    course_title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    credits: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    basis: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    decision: Mapped["FinalDecision"] = relationship(back_populates="recognized_credits")


class PreliminaryGrade(Base, TimestampMixin):
    """Student-entered grade from their own marksheet (preliminary).

    The student taps the printed grade for each prefilled subject after
    uploading the marksheet; this row is their declaration, NOT verified
    evidence. Verified grades live in AcademicResultEvidence (faculty/admin
    check against the photo later) and always win over these rows in
    eligibility computation. One row per (case, course code).
    """

    __tablename__ = "preliminary_grades"
    __table_args__ = (UniqueConstraint("case_id", "course_code", name="uq_prelim_grade_case_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    academic_record_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("academic_records.id", ondelete="CASCADE"), nullable=True, index=True
    )
    course_code: Mapped[str] = mapped_column(String(64), nullable=False)
    grade: Mapped[str] = mapped_column(String(16), nullable=False)
    # student_tap (typed/tapped by student) | upload_extract (OCR/text draft)
    # | office_entry (reviewer-entered from the uploaded photo)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="student_tap")
    # Provenance of an extracted/tapped grade: the uploaded marksheet row it
    # came from, extraction confidence and page (OCR/text drafts only).
    document_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("case_documents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    page_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Printed values as read from the card (may differ from the record's
    # curriculum credits/semester — that difference is a preview conflict).
    printed_credit: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Printed numeric marks as read from the card, when explicitly present.
    # Never converted to a grade here — conversion needs an authorized scale.
    printed_marks: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    semester_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    entered_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )


class CaseDocument(Base, TimestampMixin):
    """Append-only file attached to a case (uploaded through the UI).

    One row per uploaded file: a marksheet scan or supporting evidence.
    Files are stored on disk under ``data/uploads/case_<id>/`` with a
    server-generated name (the client filename never becomes a path);
    this row keeps the original filename for display and the sha256 for
    integrity. Rows are never updated or deleted (append-only, matching
    the project's evidence-protection rules) — case purge cascades.
    """

    __tablename__ = "case_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("student_cases.id", ondelete="CASCADE"), index=True
    )
    # marksheet | evidence — a marksheet is a document type, not a pipeline:
    # uploaded files are stored and downloadable; transcription/verification
    # stays a separate, staff-run step.
    doc_type: Mapped[str] = mapped_column(String(16), nullable=False, default="evidence")
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_path: Mapped[str] = mapped_column(String(512), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    uploaded_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Latest extraction diagnostics for this document (JSON): conflicts,
    # unmatched subjects, needs-confirmation codes, printed-semester
    # evidence. Recomputed on re-extraction; read back by the grade panel
    # so unresolved items survive refresh / re-login / draft resume.
    extraction_diagnostics: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    uploader: Mapped[Optional["User"]] = relationship(
        back_populates="documents", foreign_keys=[uploaded_by]
    )
