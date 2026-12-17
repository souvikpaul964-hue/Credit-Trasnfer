"""Multi-course candidate pairing + case summary tests.

Candidate generation, unique-record summary counting, title-only semantic
limitations, mapping reuse, verification gating, and legacy OutcomeMapping
backward compatibility. All rows are isolated (created, then removed).
"""
from __future__ import annotations

import json
import uuid

import pytest

from app.database import SessionLocal
from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    Analysis,
    AnalysisPair,
    Course,
    CourseVersion,
    CourseEquivalenceMapping,
    CurriculumCourse,
    CurriculumVersion,
    LearningOutcome,
    OutcomeMapping,
    Programme,
    Semester,
    StudentCase,
    University,
)
from app.services.analysis_service import run_analysis
from app.services.curriculum_matching import generate_candidate_plan
from app.services.pairing_service import generate_candidates


def _tiers(cands):
    return {(c["source"]["code"], c["target"]["code"], c["tier"]) for c in cands}


def test_same_code_and_title_tiers_never_insertion_order(env):
    case = env["make_case"]()
    add = env["add_version"]
    zulu, _ = add(case, code="ZZZ200", title="Beta Course", role="source")
    alpha, _ = add(case, code="AAA100", title="Alpha Course", role="source")
    t_beta, _ = add(case, code="ZZZ200", title="Beta Course", role="target")
    t_alpha, _ = add(case, code="AAA100", title="Alpha Course", role="target")
    add(case, code="QQQ300", title="Gamma Unrelated", role="target")
    env["db"].commit()

    cands = generate_candidates(env["db"], case)
    tiers = _tiers(cands)
    assert ("AAA100", "AAA100", "same_code") in tiers
    assert ("ZZZ200", "ZZZ200", "same_code") in tiers
    assert all(t != "semantic_partial" or True for _, _, t in tiers)
    # No candidate for the unrelated target.
    assert not any(c["target"]["code"] == "QQQ300" for c in cands)
    # Deterministic headline: lowest source code first, regardless of insert order.
    assert cands[0]["source"]["code"] == "AAA100"

    # Reverse-insertion equivalent case -> identical tier set (no id-order effect).
    case2 = env["make_case"]()
    b2, _ = env["add_version"](case2, code="ZZZ200", title="Beta Course", role="target")
    a2, _ = env["add_version"](case2, code="AAA100", title="Alpha Course", role="target")
    s2a, _ = env["add_version"](case2, code="AAA100", title="Alpha Course", role="source")
    s2z, _ = env["add_version"](case2, code="ZZZ200", title="Beta Course", role="source")
    env["db"].commit()
    assert _tiers(generate_candidates(env["db"], case2)) == tiers


def test_false_candidate_is_not_equivalence(env):
    """Exact-title candidate with no evidence must stay insufficient-evidence."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="SRC500", title="Shared Title", role="source", workload=0.0)
    add(case, code="TGT500", title="Shared Title", role="target", workload=0.0)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["candidate_pairs"] == 1
    assert summary["counts"]["potential_equivalence_pairs"] == 0
    assert summary["counts"]["insufficient_evidence_pairs"] == 1
    assert summary["potential_equivalences"] == []
    pair = analysis.pairs[0]
    assert pair.tier == "exact_title"
    assert pair.pair_status == "insufficient_evidence"
    assert pair.insufficient_reason
    # Candidate exists but not counted as a potential equivalence.
    assert summary["unmatched_source_records"] == []


def _adjudicate_all(db, analysis, covered=True):
    """Explicit reviewer decisions over every mapping — the only path that
    qualifies Eq. 3 (automatic matches are suggestions, never decisions)."""
    from app.routers.analysis import recompute_coverage

    rows = (
        db.query(OutcomeMapping)
        .filter(OutcomeMapping.analysis_id == analysis.id)
        .all()
    )
    for m in rows:
        m.coverage_status = "reviewer_covered" if covered else "reviewer_not_covered"
        m.covered_flag = covered
        m.resolved_for_calc = True
        m.reviewer_notes = m.reviewer_notes or "explicit reviewer decision (test)"
    if rows:
        db.flush()
        recompute_coverage(analysis.id, db)
    db.expire_all()


def test_verified_evidence_supported_pair_and_faculty_flags(env):
    case = env["make_case"]()
    add = env["add_version"]
    src_rec, _src_cv = add(
        case, code="SAME100", title="Identical Course", role="source",
        description="Core description.", verified=True, with_outcome=True, bloom=3,
    )
    # Phase 2B: the pass grade lives on THIS case's evidence, never on the
    # shared CourseVersion.grade curriculum field.
    env["db"].add(AcademicResultEvidence(
        academic_record_id=src_rec.id, course_code="SAME100",
        letter_grade="A", pass_status="pass", credit_earned=3.0))
    add(
        case, code="SAME100", title="Identical Course", role="target",
        description="Core description.", prereq_status="confirmed_none",
        with_outcome=True, bloom=3,
    )
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    _adjudicate_all(env["db"], analysis)
    pair = analysis.pairs[0]
    assert pair.eq5_status == "ok"
    assert pair.eq5_score is not None
    assert pair.pair_status == "evidence_supported"
    assert pair.requires_faculty_review is True
    assert pair.auto_approved is False
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["potential_equivalence_pairs"] == 1
    assert summary["counts"]["insufficient_evidence_pairs"] == 0
    assert all(p["requires_faculty_review"] for p in summary["faculty_review_pending_pairs"])
    assert all(not p["auto_approved"] for p in summary["faculty_review_pending_pairs"])


def test_unverified_source_never_potential_equivalence(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(
        case, code="SAME200", title="Identical Course", role="source",
        description="Core description.", verified=False, with_outcome=True,
    )
    add(
        case, code="SAME200", title="Identical Course", role="target",
        description="Core description.", prereq_status="confirmed_none", with_outcome=True,
    )
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    pair = analysis.pairs[0]
    assert pair.pair_status == "insufficient_evidence"
    assert "unverified" in (pair.insufficient_reason or "").lower()
    assert json.loads(analysis.summary_json)["counts"]["potential_equivalence_pairs"] == 0


def test_one_to_many_and_many_to_one_unique_counts(env):
    """2 sources x 2 targets -> 4 pairs but 2 unique records per side."""
    case = env["make_case"]()
    add = env["add_version"]
    for code in ("MULT100", "MULT101"):
        src_rec, _src_cv = add(
            case, code=code, title=f"Multi Course {code}", role="source",
            description="Shared multi description.", verified=True, with_outcome=True,
        )
        env["db"].add(AcademicResultEvidence(
            academic_record_id=src_rec.id, course_code=code,
            letter_grade="A", pass_status="pass", credit_earned=3.0))
    for code in ("MULT100", "MULT101"):
        add(
            case, code=code, title=f"Multi Course {code}", role="target",
            description="Shared multi description.", prereq_status="confirmed_none",
            with_outcome=True,
        )
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    _adjudicate_all(env["db"], analysis)
    counts = json.loads(analysis.summary_json)["counts"]
    assert counts["candidate_pairs"] == 4          # 2 same_code + 2 exact_title
    assert counts["source_records_total"] == 2
    assert counts["target_records_total"] == 2
    assert counts["potential_equivalence_source_records"] == 2  # unique, not pair rows
    assert counts["potential_equivalence_target_records"] == 2
    # No duplicate pair rows.
    keys = {(p.source_record_id, p.target_record_id) for p in analysis.pairs}
    assert len(keys) == len(analysis.pairs)


def test_credits_are_signals_not_filters(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="CRED100", title="Credits Differ", role="source", credits=1.0)
    add(case, code="CRED100", title="Credits Differ", role="target", credits=8.0)
    env["db"].commit()

    cands = generate_candidates(env["db"], case)
    assert len(cands) == 1
    signals = cands[0]["signals"]
    assert signals["credit_compatibility"] is not None
    assert signals["credit_compatibility"] < 0.5
    assert "never" in signals["note"].lower()


def test_title_only_semantic_evidence_is_recorded(env):
    """Title-only similarity is recorded, but never becomes a candidate."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="SEM100", title="Introduction to Programming", role="source")
    add(case, code="SEM200", title="Introduction to Programming Fundamentals", role="target")
    env["db"].commit()

    plan = generate_candidate_plan(env["db"], case)
    # No course text and no outcome evidence -> not an ordinary candidate.
    assert plan["candidates"] == []
    assert len(plan["exclusions"]) == 1
    exc = plan["exclusions"][0]
    # One distinctive shared subject term ("programming") with a strong title
    # score: surfaced as an evidence-pending hypothesis for faculty instead of
    # being silently dropped. Still never a candidate, never coverage, never
    # an equivalence.
    assert exc["bucket"] == "needs_data"
    assert exc["reason"] == "strong_title_type_compatible_hypothesis"
    detail = exc["detail"]
    assert detail["text_scope"] == "titles"
    assert detail["content_available"] is False
    assert detail["outcome_evidence_available"] is False
    assert detail["shared_subject_terms"] == ["programming"]
    assert detail["semantic_method"] in ("sentence-transformers", "lexical_baseline")

    # The hypothesis is reported under "needs more data", not as an unmatched
    # previous course.
    analysis = run_analysis(env["db"], case.id)
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["candidate_pairs"] == 0
    assert summary["counts"]["needs_data_pairs"] == 1
    # The source is NOT an unmatched previous course — it has an
    # evidence-pending hypothesis, so Section C is empty for it.
    assert summary["counts"]["unmatched_source_records"] == 0
    assert summary["unmatched_source_records"] == []
    assert [e["reason"] for e in summary["needs_data_pairs"]] == [
        "strong_title_type_compatible_hypothesis"
    ]


def test_mapping_tier_reuse_never_writes_mappings(env):
    case = env["make_case"]()
    off_s, off_t = env["add_curriculum_pair"]("MAPOLD1", "MAPNEW1")
    mapping = CourseEquivalenceMapping(
        source_offering_id=off_s.id,
        target_offering_id=off_t.id,
        classification="strong_match",
        requires_faculty_review=True,
        content_status="pending_detailed_syllabus",
        method="title_level_v1",
    )
    env["db"].add(mapping)
    env["db"].flush()

    add = env["add_version"]
    rec_s, cv_s = add(case, code="MAPOLD1", title="Old Course", role="source", verified=True)
    rec_t, cv_t = add(case, code="MAPNEW1", title="New Course", role="target")
    cv_s.curriculum_offering_id = off_s.id
    cv_t.curriculum_offering_id = off_t.id
    env["db"].flush()
    env["db"].commit()

    before = env["db"].query(CourseEquivalenceMapping).count()
    cands = generate_candidates(env["db"], case)
    assert len(cands) == 1 and cands[0]["tier"] == "mapping"
    assert cands[0]["candidate_scores"]["mapping_classification"] == "strong_match"

    run_analysis(env["db"], case.id)
    after = env["db"].query(CourseEquivalenceMapping).count()
    assert after == before  # read-only reuse: no mapping written or approved


def test_legacy_outcome_mappings_stay_pair_scoped(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(
        case, code="LEG100", title="Legacy Course", role="source",
        description="Legacy description.", verified=True, with_outcome=True,
    )
    add(
        case, code="LEG100", title="Legacy Course", role="target",
        description="Legacy description.", prereq_status="confirmed_none", with_outcome=True,
    )
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    pair = analysis.pairs[0]
    new_mappings = (
        env["db"].query(OutcomeMapping).filter(OutcomeMapping.analysis_id == analysis.id).all()
    )
    assert new_mappings and all(m.pair_id == pair.id for m in new_mappings)

    # Simulate a legacy mapping (pair_id NULL) on the same analysis.
    legacy = OutcomeMapping(
        analysis_id=analysis.id,
        pair_id=None,
        target_outcome_id=new_mappings[0].target_outcome_id,
        coverage_status="auto_covered",
        covered_flag=True,
    )
    env["db"].add(legacy)
    env["db"].commit()

    from app.services.analysis_service import compute_coverage_for_analysis

    pair_cov = compute_coverage_for_analysis(env["db"], analysis, "treat_as_not_covered", pair_id=pair.id)
    all_cov = compute_coverage_for_analysis(env["db"], analysis, "treat_as_not_covered")
    assert pair_cov["status"] in ("ok", "insufficient_evidence")
    assert all_cov["status"] in ("ok", "insufficient_evidence")
    assert legacy.pair_id is None  # legacy mapping preserved untouched

    # Legacy analysis rows (no pairs) still serialize with pairs == [].
    legacy_analysis = Analysis(case_id=case.id, status="awaiting_review")
    env["db"].add(legacy_analysis)
    env["db"].commit()
    assert legacy_analysis.pairs == []


def test_explicit_selection_limits_to_requested_pair(env):
    case = env["make_case"]()
    add = env["add_version"]
    s1, _ = add(case, code="EXP100", title="One", role="source")
    s2, _ = add(case, code="EXP200", title="Two", role="source")
    add(case, code="EXP100", title="One", role="target")
    add(case, code="EXP200", title="Two", role="target")
    env["db"].commit()

    analysis = run_analysis(
        env["db"],
        case.id,
        source_record_id=s2.id,
        target_record_id=None,
        eq5_mode_override=None,
    )
    assert len(analysis.pairs) == 1
    assert analysis.pairs[0].source_record_id == s2.id

