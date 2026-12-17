"""Canonical course-category classification for the credit-transfer prototype.

Three categories are kept strictly apart, plus one explicit "needs review"
bucket for records the stored data cannot classify safely:

  credit_bearing          the course carries credits (stored credits > 0)
  zero_credit_audit       an explicitly marked audit / non-credit course
                          (stored ``is_audit``, ``component_kind='audit'`` or
                          ``course_type='AUC'``)
  gpc                     a GPC / qualifying course (stored
                          ``component_kind='gpc'`` or ``course_type='GPC'``)
  unclassified_zero_credit a zero-credit course WITHOUT an explicit audit or
                          GPC marker — flagged for manual review

Rules (data integrity first):
- credits = 0 stays 0: a zero-credit course is never promoted to
  credit-bearing, and workload hours are NOT credits;
- a zero-credit course with positive workload hours is still zero-credit;
- GPC stays GPC even at 0 credits and is never reclassified as audit;
- a zero-credit course is NEVER assumed to be an audit: without an explicit
  marker it lands in ``unclassified_zero_credit`` with a review reason;
- stored classifications are never overridden — a conflict is only flagged;
- classification is read-only: nothing here writes to the database.
"""
from __future__ import annotations

from typing import Any, Optional

CREDIT_BEARING = "credit_bearing"
ZERO_CREDIT_AUDIT = "zero_credit_audit"
GPC = "gpc"
UNCLASSIFIED_ZERO_CREDIT = "unclassified_zero_credit"

CATEGORY_LABELS = {
    CREDIT_BEARING: "Credit-bearing course",
    ZERO_CREDIT_AUDIT: "Zero-credit audit course",
    GPC: "GPC / qualifying course",
    UNCLASSIFIED_ZERO_CREDIT: "Zero-credit course — classification needs review",
}

CATEGORY_ORDER = (
    CREDIT_BEARING,
    ZERO_CREDIT_AUDIT,
    GPC,
    UNCLASSIFIED_ZERO_CREDIT,
)

_BASIS_LABELS = {
    "stored_course_type_gpc": "stored curriculum type GPC",
    "stored_audit_marker": "stored audit marker (is_audit / component kind / AUC)",
    "stored_credit_value": "stored credit value (credits > 0)",
    "no_explicit_marker": "no explicit audit or GPC marker",
    "credits_unknown": "stored credit value missing",
}


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN
        return None
    return out


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def classify_course(
    course_version: Any = None,
    offering: Any = None,
    *,
    credits: Optional[float] = None,
    workload_hours: Optional[float] = None,
) -> dict[str, Any]:
    """Classify one course version / curriculum offering into a category.

    ``course_version`` supplies the credit and workload values of the studied
    version; ``offering`` supplies the stored curriculum classification
    (component kind, course type, audit flag). Either may be None.
    """
    if credits is None:
        if course_version is not None:
            credits = _num(getattr(course_version, "credits", None))
        if credits is None and offering is not None:
            credits = _num(getattr(offering, "credits", None))
    if workload_hours is None and course_version is not None:
        workload_hours = _num(getattr(course_version, "total_workload_hours", None))

    component_kind = _text(getattr(offering, "component_kind", None) if offering else None)
    component_kind = component_kind.lower() if component_kind else None
    course_type = _text(getattr(offering, "course_type", None) if offering else None)
    course_type = course_type.upper() if course_type else None
    is_audit = bool(getattr(offering, "is_audit", False)) if offering else False

    gpc_marker = component_kind == "gpc" or course_type == "GPC"
    audit_marker = (
        is_audit or component_kind == "audit" or course_type == "AUC"
    )

    review_reasons: list[str] = []

    if gpc_marker:
        category = GPC
        basis = "stored_course_type_gpc"
        if credits is not None and credits > 0:
            review_reasons.append(
                "GPC / qualifying course carries positive credits — confirm the "
                "stored classification."
            )
    elif audit_marker:
        category = ZERO_CREDIT_AUDIT
        basis = "stored_audit_marker"
        if credits is not None and credits > 0:
            review_reasons.append(
                "Audit / non-credit course carries positive credits — confirm the "
                "stored classification."
            )
    elif credits is None:
        category = UNCLASSIFIED_ZERO_CREDIT
        basis = "credits_unknown"
        review_reasons.append(
            "No stored credit value and no explicit audit or GPC marker — "
            "classification needs manual review."
        )
    elif credits > 0:
        category = CREDIT_BEARING
        basis = "stored_credit_value"
    else:
        category = UNCLASSIFIED_ZERO_CREDIT
        basis = "no_explicit_marker"
        review_reasons.append(
            "Zero-credit course without an explicit audit or GPC marker — not "
            "assumed to be an audit; classification needs manual review."
        )

    is_zero_credit = bool(credits is not None and credits <= 0)
    counts_toward_credits = category == CREDIT_BEARING and bool(credits and credits > 0)

    notes: list[str] = []
    if is_zero_credit and workload_hours is not None and workload_hours > 0:
        notes.append(
            "Zero-credit course with recorded workload hours — workload is not "
            "credit and the course stays zero-credit."
        )
    if category == UNCLASSIFIED_ZERO_CREDIT:
        notes.append(
            "Not counted as an audit course and never counted as earned credit."
        )

    return {
        "category": category,
        "category_label": CATEGORY_LABELS[category],
        "credits": credits,
        "workload_hours": workload_hours,
        "is_zero_credit": is_zero_credit,
        "counts_toward_credit_totals": counts_toward_credits,
        "basis": basis,
        "basis_label": _BASIS_LABELS[basis],
        "stored_component_kind": component_kind,
        "stored_course_type": course_type,
        "stored_is_audit": is_audit,
        "needs_manual_review": bool(review_reasons),
        "review_reasons": review_reasons,
        "notes": notes,
    }


def classify_record(db: Any, record: Any) -> dict[str, Any]:
    """Classify an ``AcademicRecord`` (course version + linked offering)."""
    from app.models import CourseVersion, CurriculumCourse

    course_version = getattr(record, "course_version", None)
    if course_version is None:
        course_version = db.get(CourseVersion, record.course_version_id)
    offering = None
    offering_id = (
        getattr(course_version, "curriculum_offering_id", None)
        if course_version is not None
        else None
    )
    if offering_id:
        offering = db.get(CurriculumCourse, offering_id)
    return classify_course(course_version, offering)


# ---------------------------------------------------------------------------
# Phase 2B: canonical transfer classification (single source of truth)
# ---------------------------------------------------------------------------
# Every path that classifies ONE target subject against a student's source
# history (preliminary eligibility, student-gap service, full Analysis
# surfacing) maps its facts through classify_transfer_subject() below, so
# equivalent inputs — same target classification, match, grade tier and
# content/credit facts — always yield the same underlying
# ``canonical_status``. Path-specific labels stay presentation only:
# eligibility's ``category`` (student plain language), student-gap letters
# A–I, and Analysis recommendation categories are all derived FROM (or
# mapped TO) these canonical statuses, never invented independently.
# Nothing here is ever "confirmed"/auto-approved: faculty decision remains
# the only path to recognized credit.

CANONICAL_NON_CREDIT_GPC = "non_credit_gpc"
CANONICAL_NON_CREDIT_AUDIT = "non_credit_audit"
CANONICAL_UNCLASSIFIED_ZERO_CREDIT = "unclassified_zero_credit"
CANONICAL_UNCOVERED = "uncovered_target_requirement"
CANONICAL_INSUFFICIENT = "insufficient_evidence"
CANONICAL_FAILED = "failed_grade"
CANONICAL_PARTIAL = "partial_coverage"
CANONICAL_MATCHED_PASS = "matched_pass_pending_review"
CANONICAL_UNMATCHED_SOURCE = "unmatched_completed_source"
CANONICAL_PRELIMINARY_PASS = "preliminary_pass_pending_verification"
CANONICAL_LOW_SIGNAL = "low_equivalence_signal"
CANONICAL_POLICY_BLOCKED = "policy_blocked"

# Grade tiers produced by grade_evidence.case_grade_state().
GRADE_TIER_VERIFIED_PASS = "verified_pass"
GRADE_TIER_TRANSCRIBED_PASS = "transcribed_pass"
GRADE_TIER_PRELIMINARY_PASS = "preliminary_pass"
GRADE_TIER_FAIL = "fail"
GRADE_TIER_MISSING = "missing"
# Recorded grade outside the applicable scale: honestly unclassified
# (classify_transfer_subject maps it to insufficient_evidence, never pass).
GRADE_TIER_RECORDED_UNCLASSIFIED = "recorded_unclassified"

_PASS_TIERS = {GRADE_TIER_VERIFIED_PASS, GRADE_TIER_TRANSCRIBED_PASS, GRADE_TIER_PRELIMINARY_PASS}

# Match strengths (callers map their tier vocabularies onto these):
#   strong  — same code / exact title / strong mapping / strong semantic
#   partial — partial/weak mapping, similar/subset title, semantic partial
#   content — syllabus-content token match (exploratory; never "strong")
#   slot    — same-semester/credits slot heuristic (weakest hypothesis)
MATCH_STRENGTH_STRONG = "strong"
MATCH_STRENGTH_PARTIAL = "partial"
MATCH_STRENGTH_CONTENT = "content"
MATCH_STRENGTH_SLOT = "slot"

# Exploratory syllabus token-overlap gates for the CONTENT match kind only.
# These label a token-overlap hypothesis; they are NOT Equation 3 and never
# produce a confirmed equivalence (see analysis surfacing for real Eq.3).
CONTENT_TOKEN_POTENTIAL_MIN = 0.60
CONTENT_TOKEN_PARTIAL_MIN = 0.35


def classify_transfer_subject(
    *,
    target_classification: str,
    matched: bool,
    grade_tier: str = GRADE_TIER_MISSING,
    match_strength: Optional[str] = None,
    has_content_gap: bool = False,
    content_token_coverage: Optional[float] = None,
    credit_differs: bool = False,
    content_potential_min: float = CONTENT_TOKEN_POTENTIAL_MIN,
    content_partial_min: float = CONTENT_TOKEN_PARTIAL_MIN,
) -> dict[str, Any]:
    """Canonical classification of one target subject for one student case.

    Decision order (identical in every consuming path):
      1. target credit classification (GPC / audit / unclassified) — these
         never become transfer/bridge by grade or match facts;
      2. no matched source -> uncovered target requirement;
      3. matched but no case-specific grade -> insufficient evidence;
      4. matched with a fail grade -> failed grade (never transfers);
      5. matched pass with a content/outcome gap -> partial coverage;
      6. matched pass with only a credit-value difference -> matched pass
         pending review (credit difference alone is never a bridge);
      7. content-token matches: >=0.60 potential, 0.35–0.60 partial
         (exploratory only — Equation 3 governs confirmed coverage);
      8. otherwise matched pass pending review.

    ``presentation_category`` is the student-facing eligibility label;
    ``canonical_status`` is the shared underlying classification. Both are
    always ``confirmed=False`` / ``requires_faculty_review=True``.
    """
    base = {"confirmed": False, "requires_faculty_review": True, "auto_approved": False}
    if target_classification == GPC:
        return {**base, "canonical_status": CANONICAL_NON_CREDIT_GPC,
                "presentation_category": "gpc", "confidence": "high"}
    if target_classification == ZERO_CREDIT_AUDIT:
        return {**base, "canonical_status": CANONICAL_NON_CREDIT_AUDIT,
                "presentation_category": "audit", "confidence": "high"}
    if target_classification == UNCLASSIFIED_ZERO_CREDIT:
        return {**base, "canonical_status": CANONICAL_UNCLASSIFIED_ZERO_CREDIT,
                "presentation_category": "unclassified_zero_credit", "confidence": "medium"}
    if not matched:
        # Phase 1: an uncovered target requirement is a NEW subject to
        # study (subject to faculty review), not bridge learning — there
        # is no matched prior learning to bridge from. Bridge learning is
        # reserved for partial_coverage above/below.
        return {**base, "canonical_status": CANONICAL_UNCOVERED,
                "presentation_category": "new_subject_needed", "confidence": "medium"}
    if grade_tier == GRADE_TIER_MISSING:
        return {**base, "canonical_status": CANONICAL_INSUFFICIENT,
                "presentation_category": "insufficient_evidence", "confidence": "medium"}
    if grade_tier == GRADE_TIER_FAIL:
        return {**base, "canonical_status": CANONICAL_FAILED,
                "presentation_category": "not_equivalent", "confidence": "high"}
    if grade_tier not in _PASS_TIERS:
        return {**base, "canonical_status": CANONICAL_INSUFFICIENT,
                "presentation_category": "insufficient_evidence", "confidence": "medium"}

    # Passed, matched subject from here on.
    if has_content_gap:
        return {**base, "canonical_status": CANONICAL_PARTIAL,
                "presentation_category": "partial_bridge", "confidence": "medium"}
    if match_strength == MATCH_STRENGTH_CONTENT:
        cov = content_token_coverage or 0.0
        if cov >= content_potential_min:
            return {**base, "canonical_status": CANONICAL_MATCHED_PASS,
                    "presentation_category": "potential_transfer", "confidence": "medium"}
        return {**base, "canonical_status": CANONICAL_PARTIAL,
                "presentation_category": "partial_bridge", "confidence": "medium"}
    if match_strength == MATCH_STRENGTH_SLOT:
        return {**base, "canonical_status": CANONICAL_MATCHED_PASS,
                "presentation_category": "potential_transfer", "confidence": "low"}
    if credit_differs:
        return {**base, "canonical_status": CANONICAL_MATCHED_PASS,
                "presentation_category": "potential_transfer", "confidence": "medium"}
    if match_strength == MATCH_STRENGTH_PARTIAL:
        return {**base, "canonical_status": CANONICAL_MATCHED_PASS,
                "presentation_category": "potential_transfer", "confidence": "medium"}
    return {**base, "canonical_status": CANONICAL_MATCHED_PASS,
            "presentation_category": "direct_transfer", "confidence": "high"}


_ANALYSIS_RECOMMENDATION_CANONICAL = {
    "equivalent_review_required": CANONICAL_MATCHED_PASS,
    "partial_recognition_bridge": CANONICAL_PARTIAL,
    "not_equivalent": CANONICAL_LOW_SIGNAL,
    "policy_review_required": CANONICAL_POLICY_BLOCKED,
    "insufficient_evidence": CANONICAL_INSUFFICIENT,
}


def canonical_from_analysis_recommendation(
    recommendation_category: Optional[str],
    pair_status: Optional[str] = None,
) -> Optional[str]:
    """Map a stored Analysis recommendation onto the canonical status.

    A pair only counts as matched-pass when it is evidence-supported
    (qualified Eq.5 on a verified pass); any other pair sharing the
    ``equivalent_review_required`` label degrades to insufficient evidence
    rather than inheriting a pass classification it did not earn.
    """
    if not recommendation_category:
        return None
    canonical = _ANALYSIS_RECOMMENDATION_CANONICAL.get(recommendation_category)
    if canonical == CANONICAL_MATCHED_PASS and pair_status != "evidence_supported":
        return CANONICAL_INSUFFICIENT
    return canonical
