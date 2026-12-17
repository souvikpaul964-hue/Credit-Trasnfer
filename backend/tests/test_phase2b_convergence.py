"""Phase 2B convergence regressions (unit/service level).

Covers: shared CourseVersion.grade removal (verified_pass_state +
case_grade_state tiers + policy context source_grade), canonical
classification parity inputs, Eq.3/Eq.4 weighted coverage, qualified vs
unqualified Eq.5, Eq.6/Eq.7 computation, lexical-vs-SBERT method labels,
and two-student isolation on a shared course version.
"""
from __future__ import annotations

import pytest


def _evidence(db, record_id, **kw):
    from app.models import AcademicResultEvidence

    ev = AcademicResultEvidence(academic_record_id=record_id, **kw)
    db.add(ev)
    db.flush()
    return ev


def test_verified_pass_state_ignores_cv_grade(env):
    """cv.grade never supplies a pass; case evidence always wins."""
    from app.services.grade_evidence import verified_pass_state

    db = env["db"]
    case = env["make_case"]()
    rec, cv = env["add_version"](
        case, code="CVG101", title="Grade Source Course", role="source",
        verified=True, grade="A",
    )
    db.commit()
    # No evidence at all: populated cv.grade must NOT count as a pass.
    passed, basis = verified_pass_state(rec, cv, None)
    assert passed is False and basis == "no printed grade evidence"
    # Evidence fail beats cv.grade A.
    ev_fail = _evidence(db, rec.id, course_code="CVG101", letter_grade="F",
                        pass_status="fail", credit_earned=0.0)
    db.commit()
    passed, basis = verified_pass_state(rec, cv, ev_fail)
    assert passed is False and "fail" in basis
    # Evidence pass beats cv.grade F (fresh version row pattern).
    rec2, cv2 = env["add_version"](
        case, code="CVG102", title="Grade Source Two", role="source",
        verified=True, grade="F",
    )
    _evidence(db, rec2.id, course_code="CVG102", letter_grade="A",
              pass_status="pass", credit_earned=3.0)
    db.commit()
    passed, _basis = verified_pass_state(rec2, cv2, rec2.evidence)
    assert passed is True


def test_case_grade_state_tiers(env):
    """Canonical tiers: verified > transcribed/reviewed > preliminary > missing."""
    from app.services.grade_evidence import case_grade_state

    db = env["db"]
    case = env["make_case"]()
    rec_v, cv_v = env["add_version"](
        case, code="TIE101", title="Tier One", role="source", verified=True, grade="F")
    ev_v = _evidence(db, rec_v.id, course_code="TIE101", letter_grade="A",
                     pass_status="pass", credit_earned=3.0)
    rec_u, _cv_u = env["add_version"](
        case, code="TIE102", title="Tier Two", role="source", verified=False, grade="A")
    ev_u = _evidence(db, rec_u.id, course_code="TIE102", letter_grade="A",
                     pass_status="pass", credit_earned=3.0,
                     verification_state="marksheet_transcribed")
    rec_h, _cv_h = env["add_version"](
        case, code="TIE103", title="Tier Three", role="source", verified=False)
    ev_h = _evidence(db, rec_h.id, course_code="TIE103", letter_grade="B",
                     pass_status="pass", credit_earned=3.0,
                     verification_state="human_reviewed")
    rec_p, _cv_p = env["add_version"](
        case, code="TIE104", title="Tier Four", role="source", verified=False)
    rec_n, _cv_n = env["add_version"](
        case, code="TIE105", title="Tier Five", role="source", verified=False)
    db.commit()

    s = case_grade_state(rec_v, ev_v)
    assert s["grade_tier"] == "verified_pass" and s["verified_pass"] is True
    assert s["grade_source"] == "verified_evidence"

    s = case_grade_state(rec_u, ev_u)
    assert s["grade_tier"] == "transcribed_pass" and s["verified_pass"] is False
    assert s["grade_source"] == "transcribed_evidence"

    s = case_grade_state(rec_h, ev_h)
    # Grade VALUE reviewer-verified; strict record gate still False.
    assert s["grade_source"] == "verified_evidence"
    assert s["grade_tier"] == "verified_pass" and s["verified_pass"] is False

    s = case_grade_state(rec_p, None, "O", "student_tap")
    assert s["grade_tier"] == "preliminary_pass" and s["grade"] == "O"

    s = case_grade_state(rec_n, None, None)
    assert s["grade_tier"] == "missing" and s["grade"] is None


def test_two_students_shared_course_version_isolated(env):
    """Identical course code/cv across cases: evidence decides per student."""
    from app.models import AcademicRecord
    from app.services.grade_evidence import verified_pass_state

    db = env["db"]
    case1 = env["make_case"]()
    case2 = env["make_case"]()
    rec1, cv = env["add_version"](
        case1, code="ISO101", title="Shared Course", role="source",
        verified=True, grade="A")
    rec2 = AcademicRecord(case_id=case2.id, course_version_id=cv.id,
                          role="source", verified=True)
    db.add(rec2)
    db.flush()
    _evidence(db, rec1.id, course_code="ISO101", letter_grade="A",
              pass_status="pass", credit_earned=3.0)
    _evidence(db, rec2.id, course_code="ISO101", letter_grade="F",
              pass_status="fail", credit_earned=0.0)
    db.commit()
    assert verified_pass_state(rec1, cv, rec1.evidence)[0] is True
    assert verified_pass_state(rec2, cv, rec2.evidence)[0] is False


def test_policy_context_source_grade_from_case_evidence_only(env):
    """Phase 4: min_grade producer is unsupported — source_grade stays None
    regardless of cv.grade or evidence (aggregation semantics unestablished);
    completed codes still come from verified case evidence only."""
    from app.services.analysis_service import build_policy_context

    db = env["db"]
    case = env["make_case"]()
    rec, cv = env["add_version"](
        case, code="POL101", title="Policy Course", role="source",
        verified=True, grade="F")
    _evidence(db, rec.id, course_code="POL101", letter_grade="A",
              pass_status="pass", credit_earned=3.0)
    db.commit()
    ctx = build_policy_context(db, case)
    assert ctx["source_grade"] is None
    assert ctx["source_grade_basis"] == "insufficiently_specified_min_grade_semantics"
    assert ctx["student_completed_codes"] == ["POL101"]

    case2 = env["make_case"]()
    _rec2, _cv2 = env["add_version"](
        case2, code="POL102", title="Policy Course Two", role="source",
        verified=True, grade="A")
    db.commit()
    ctx2 = build_policy_context(db, case2)
    assert ctx2["source_grade"] is None


def test_canonical_classifier_parity_inputs():
    """Equivalent facts -> one canonical status (direct/potential share it)."""
    from app.services.course_classification import (
        CANONICAL_FAILED,
        CANONICAL_INSUFFICIENT,
        CANONICAL_MATCHED_PASS,
        CANONICAL_PARTIAL,
        CREDIT_BEARING,
        GPC,
        classify_transfer_subject,
    )

    direct = classify_transfer_subject(
        target_classification=CREDIT_BEARING, matched=True,
        grade_tier="verified_pass", match_strength="strong")
    potential = classify_transfer_subject(
        target_classification=CREDIT_BEARING, matched=True,
        grade_tier="preliminary_pass", match_strength="partial")
    assert direct["canonical_status"] == potential["canonical_status"] == CANONICAL_MATCHED_PASS
    assert direct["presentation_category"] == "direct_transfer"
    assert potential["presentation_category"] == "potential_transfer"
    assert direct["confirmed"] is False and potential["confirmed"] is False

    # Credit difference alone never becomes a bridge.
    credit_only = classify_transfer_subject(
        target_classification=CREDIT_BEARING, matched=True,
        grade_tier="verified_pass", match_strength="strong", credit_differs=True)
    assert credit_only["canonical_status"] == CANONICAL_MATCHED_PASS

    partial = classify_transfer_subject(
        target_classification=CREDIT_BEARING, matched=True,
        grade_tier="verified_pass", match_strength="strong", has_content_gap=True)
    assert partial["canonical_status"] == CANONICAL_PARTIAL

    missing = classify_transfer_subject(
        target_classification=CREDIT_BEARING, matched=True, grade_tier="missing")
    assert missing["canonical_status"] == CANONICAL_INSUFFICIENT

    failed = classify_transfer_subject(
        target_classification=CREDIT_BEARING, matched=True, grade_tier="fail")
    assert failed["canonical_status"] == CANONICAL_FAILED

    # GPC classification wins over pass/match facts in every path.
    gpc = classify_transfer_subject(
        target_classification=GPC, matched=True,
        grade_tier="verified_pass", match_strength="strong")
    assert gpc["presentation_category"] == "gpc"


def test_canonical_from_analysis_recommendation():
    from app.services.course_classification import canonical_from_analysis_recommendation

    assert canonical_from_analysis_recommendation(
        "equivalent_review_required", "evidence_supported") == "matched_pass_pending_review"
    # Same label without evidence support must not inherit a pass class.
    assert canonical_from_analysis_recommendation(
        "equivalent_review_required", "insufficient_evidence") == "insufficient_evidence"
    assert canonical_from_analysis_recommendation(
        "partial_recognition_bridge", "insufficient_evidence") == "partial_coverage"
    assert canonical_from_analysis_recommendation(
        "policy_review_required", "insufficient_evidence") == "policy_blocked"
    assert canonical_from_analysis_recommendation(None, None) is None


def test_eq3_weighted_coverage_and_eq4_gap():
    from app.engines.learning_outcome_engine import compute_coverage_from_mappings

    mappings = [
        {"target_outcome_id": 1, "covered_flag": True, "importance_weight": 2.0,
         "similarity": 0.9, "coverage_status": "reviewer_covered"},
        {"target_outcome_id": 2, "covered_flag": False, "importance_weight": 1.0,
         "similarity": 0.3, "coverage_status": "reviewer_not_covered"},
    ]
    out = compute_coverage_from_mappings(mappings)
    assert out["status"] == "ok"
    assert out["equation3"]["value"] == pytest.approx(2 / 3, abs=1e-6)
    assert out["equation4"]["value"] == pytest.approx(1 / 3, abs=1e-6)

    unresolved = [dict(mappings[0], covered_flag=None)]
    out2 = compute_coverage_from_mappings(unresolved)
    assert out2["status"] == "insufficient_evidence"
    assert out2["equation3"] is None


def test_eq5_qualified_and_unqualified():
    from app.engines.equations import multi_factor_equivalence

    weights = {"w_s": 0.3, "w_lo": 0.3, "w_c": 0.1, "w_w": 0.1, "w_p": 0.2}
    full = multi_factor_equivalence(
        {"S_sem": 0.9, "S_lo": 0.8, "S_cog": 0.8, "S_work": 0.9, "S_pre": 1.0},
        weights, mode="strict")
    assert full.status.value == "ok" and full.value is not None
    missing = multi_factor_equivalence(
        {"S_sem": 0.9, "S_lo": None, "S_cog": 0.8, "S_work": 0.9, "S_pre": 1.0},
        weights, mode="strict")
    assert missing.status.value == "incomplete" and missing.value is None


def test_eq6_eq7_competency_gap_and_priority():
    from app.engines.competency_engine import compute_gap_row

    row = compute_gap_row(
        {"id": 1, "code": "C1", "name": "Comp"},
        {"required_level": 4, "criticality": 5, "urgency": 5},
        demonstrated_level=1,
    )
    assert row["raw_gap"] == 3.0
    assert row["normalized_severity"] == pytest.approx(0.75)
    assert row["priority_score"] == pytest.approx(0.75)  # 0.75 * 1 * 1
    assert row["gap_status"] == "assessed_gap"

    unassessed = compute_gap_row(
        {"id": 2, "code": "C2", "name": "Comp2"},
        {"required_level": 4, "criticality": 5, "urgency": 5},
        demonstrated_level=None,
    )
    # Unassessed is never zero: gap and priority stay explicitly absent.
    assert unassessed["gap_status"] == "unassessed"
    assert unassessed["raw_gap"] is None and unassessed["priority_score"] is None


def test_semantic_method_labels_are_never_interchangeable():
    from app.engines.semantic_engine import compare_texts

    lex = compare_texts("Calculus fundamentals", "Calculus basics", force_method="lexical")
    assert lex["method"] == "lexical_baseline"
    assert lex["raw_cosine"] is None  # lexical ratio is NOT a cosine
    assert 0.0 <= float(lex["bounded_score"]) <= 1.0

    default = compare_texts("Calculus fundamentals", "Calculus basics")
    assert default["method"] in ("lexical_baseline", "sentence-transformers")
    if default["method"] == "sentence-transformers":
        # Bounded score is the documented (cos+1)/2 transform of Eq.2.
        assert default["bounded_score"] == pytest.approx(
            (float(default["raw_cosine"]) + 1) / 2, abs=1e-6)
    else:
        assert default["raw_cosine"] is None

    empty = compare_texts("", "Calculus")
    assert empty["status"] == "insufficient_evidence"
    assert empty["bounded_score"] is None
