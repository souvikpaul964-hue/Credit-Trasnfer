"""Regression tests for false-positive course candidates.

Each reported false positive is pinned here so it can never silently return.
The suite also covers the legitimate cases that must keep working:
theory-theory, lab-lab, theory+lab -> combined-course restructuring,
same-type-but-unrelated courses, missing syllabus/outcome evidence,
one-to-many / many-to-one conflicts and the no-auto-approval invariants.
"""
from __future__ import annotations

import json

from app.models import AnalysisPairExclusion, CourseEquivalenceMapping, OutcomeMapping
from app.services.analysis_service import run_analysis
from app.services.curriculum_matching import (
    RESTRUCTURE_TIER,
    generate_candidate_plan,
    subject_overlap,
    subject_terms,
)


def _plan(env, case):
    return generate_candidate_plan(env["db"], case)


def _pairs(plan):
    return {(c["source"]["code"], c["target"]["code"]) for c in plan["candidates"]}


def _needs_data(plan):
    return {
        (e["source_code"], e["target_code"]): e
        for e in plan["exclusions"]
        if e["bucket"] == "needs_data"
    }


def _rejected(plan):
    return {
        (e["source_code"], e["target_code"]): e
        for e in plan["exclusions"]
        if e["bucket"] == "rejected"
    }


# ---------------------------------------------------------------------------
# Reported false positives: same component type, unrelated subject
# ---------------------------------------------------------------------------

FALSE_POSITIVES = [
    ("BSCD203", "BES00020"),  # Biology for Engineers -> Python for Engineering Essentials
    ("BSCD201", "BES00002"),  # Engineering Chemistry -> Basic Electrical and Electronics Eng.
    ("ESCD192", "BES09024"),  # Engineering Graphics & Design Lab -> Applied DSA Lab
    ("BSCD291", "BES09008"),  # Engineering Chemistry Lab -> Basic EEE Lab
    ("ESCD201", "BHS00001"),  # Programming for Problem Solving -> English for Technical Comm.
    ("ESCD303", "BES00006"),  # Introduction to Python Programming -> Programming for Problem Solving
]


def _case_with_pairs(env, pairs, *, title_suffix=""):
    """Build a case with one source and one target record per pair."""
    case = env["make_case"]()
    add = env["add_version"]
    for s_code, t_code in pairs:
        add(
            case,
            code=s_code,
            title=_title_for(s_code) + title_suffix,
            role="source",
            component_kind="theory",
            lecture_hours=3,
        )
        add(
            case,
            code=t_code,
            title=_title_for(t_code) + title_suffix,
            role="target",
            component_kind="theory",
            lecture_hours=3,
        )
    env["db"].commit()
    return case


TITLES = {
    "BSCD203": "Biology for Engineers",
    "BES00020": "Python for Engineering Essentials",
    "BSCD201": "Engineering Chemistry",
    "BES00002": "Basic Electrical and Electronics Engineering",
    "ESCD192": "Engineering Graphics & Design Lab",
    "BES09024": "Applied Data Structure and Algorithm Lab",
    "BSCD291": "Engineering Chemistry Lab",
    "BES09008": "Basic Electrical and Electronics Engineering Lab",
    "ESCD201": "Programming for Problem Solving",
    "BHS00001": "English for Technical Communication",
    "ESCD303": "Introduction to Python Programming",
    "BES00006": "Programming for Problem Solving",
}


def _title_for(code: str) -> str:
    return TITLES[code]


def test_subject_terms_drop_generic_academic_words():
    assert subject_terms("Engineering Chemistry") == {"chemistry"}
    assert subject_terms("Basic Electrical and Electronics Engineering") == {
        "electrical",
        "electronics",
    }
    assert subject_terms("Engineering Graphics & Design Lab") == {"graphics"}
    assert "engineering" not in subject_terms("Engineering Chemistry")
    assert "lab" not in subject_terms("Engineering Graphics & Design Lab")


def test_reported_false_positives_are_never_candidates(env):
    """Each reported false positive must be rejected with a reason."""
    for s_code, t_code in FALSE_POSITIVES:
        case = env["make_case"]()
        add = env["add_version"]
        is_lab = "Lab" in _title_for(s_code) or "Lab" in _title_for(t_code)
        kind = "lab" if is_lab else "theory"
        hours = {"lab_hours": 3} if kind == "lab" else {"lecture_hours": 3}
        add(
            case, code=s_code, title=_title_for(s_code), role="source",
            component_kind=kind, **hours,
        )
        add(
            case, code=t_code, title=_title_for(t_code), role="target",
            component_kind=kind, **hours,
        )
        env["db"].commit()

        plan = _plan(env, case)
        assert (s_code, t_code) not in _pairs(plan), (s_code, t_code)

        rejected = _rejected(plan)
        needs_data = _needs_data(plan)
        assert (s_code, t_code) in rejected or (s_code, t_code) in needs_data
        entry = rejected.get((s_code, t_code)) or needs_data[(s_code, t_code)]
        assert entry["reason"] in (
            "insufficient_subject_term_overlap",
            "title_only_similarity_no_course_text",
            "below_conservative_semantic_threshold",
        )
        detail = entry["detail"]
        assert detail["content_available"] is False
        assert detail["outcome_evidence_available"] is False


def test_all_reported_false_positives_together_are_not_candidates(env):
    case = _case_with_pairs(env, FALSE_POSITIVES)
    plan = _plan(env, case)
    for s_code, t_code in FALSE_POSITIVES:
        assert (s_code, t_code) not in _pairs(plan), (s_code, t_code)
    # The only surviving candidate is the genuinely identical-title pair
    # ("Programming for Problem Solving" -> "Programming for Problem Solving"),
    # which the report did NOT list as a false positive.
    assert _pairs(plan) == {("ESCD201", "BES00006")}


def test_same_type_but_unrelated_courses_are_rejected(env):
    """Component-type compatibility alone never creates a candidate."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="ST100", title="Engineering Chemistry", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="ST900", title="Basic Electrical and Electronics Engineering",
        role="target", component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    entry = _rejected(plan)[("ST100", "ST900")]
    assert entry["reason"] == "insufficient_subject_term_overlap"
    assert entry["detail"]["shared_subject_terms"] == []


def test_shared_generic_words_do_not_create_overlap():
    ov = subject_overlap(
        "Engineering Chemistry", "Basic Electrical and Electronics Engineering"
    )
    assert ov["shared_terms"] == []
    ov = subject_overlap(
        "Engineering Graphics & Design Lab", "Applied Data Structure and Algorithm Lab"
    )
    assert ov["shared_terms"] == []


# ---------------------------------------------------------------------------
# Legitimate matches still work
# ---------------------------------------------------------------------------

def test_legitimate_theory_to_theory_match(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="LT100", title="Thermodynamics", role="source",
        component_kind="theory", lecture_hours=3, description="Thermodynamics course.")
    add(case, code="LT900", title="Thermodynamics", role="target",
        component_kind="theory", lecture_hours=3, description="Thermodynamics course.")
    env["db"].commit()

    plan = _plan(env, case)
    assert ("LT100", "LT900") in _pairs(plan)
    assert plan["candidates"][0]["tier"] == "exact_title"


def test_legitimate_lab_to_lab_match(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="LL100", title="Thermodynamics Lab", role="source",
        component_kind="lab", lab_hours=3, description="Thermodynamics laboratory.")
    add(case, code="LL900", title="Thermodynamics Lab", role="target",
        component_kind="lab", lab_hours=3, description="Thermodynamics laboratory.")
    env["db"].commit()

    plan = _plan(env, case)
    assert ("LL100", "LL900") in _pairs(plan)
    assert plan["candidates"][0]["tier"] == "exact_title"


def test_legitimate_theory_plus_lab_to_combined_course_restructuring(env):
    """HSMCD201 + HSMCD291 -> BHS07008 stays a restructuring candidate."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="HSMCD201", title="Effective Communication Skills", role="source",
        component_kind="theory", lecture_hours=3, credits=3.0)
    add(case, code="HSMCD291", title="Effective Communication Skills Lab",
        role="source", component_kind="lab", lab_hours=3, credits=1.5)
    add(case, code="BHS07008", title="Effective Communication and Soft Skills",
        role="target", component_kind="theory", lecture_hours=2, lab_hours=2,
        credits=3.0)
    env["db"].commit()

    plan = _plan(env, case)
    assert len(plan["restructuring_groups"]) == 1
    group = plan["restructuring_groups"][0]
    assert sorted(group["source_codes"]) == ["HSMCD201", "HSMCD291"]
    assert group["evidence"]["target_combined_course"] is True

    assert len(plan["candidates"]) == 2
    assert all(c["tier"] == RESTRUCTURE_TIER for c in plan["candidates"])

    analysis = run_analysis(env["db"], case.id)
    assert len(analysis.pairs) == 2
    assert all(p.tier == RESTRUCTURE_TIER for p in analysis.pairs)
    assert all(p.requires_faculty_review is True for p in analysis.pairs)
    assert all(p.auto_approved is False for p in analysis.pairs)
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["restructuring_candidates"] == 2
    assert summary["counts"]["direct_candidates"] == 0


def test_communication_skills_cannot_bypass_the_restructuring_logic(env):
    """HSMCD101 -> BHS07008 must not become an ordinary direct match."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="HSMCD101", title="Communication Skills", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="HSMCD201", title="Effective Communication Skills", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="HSMCD291", title="Effective Communication Skills Lab",
        role="source", component_kind="lab", lab_hours=3)
    add(case, code="BHS07008", title="Effective Communication and Soft Skills",
        role="target", component_kind="theory", lecture_hours=2, lab_hours=2)
    env["db"].commit()

    plan = _plan(env, case)
    # HSMCD101 is NOT a direct candidate against the combined course.
    assert ("HSMCD101", "BHS07008") not in _pairs(plan)
    entry = _needs_data(plan)[("HSMCD101", "BHS07008")]
    assert entry["reason"] == "combined_target_requires_restructuring_evidence"
    # The genuine group members remain restructuring candidates.
    restructuring = [
        (c["source"]["code"], c["target"]["code"])
        for c in plan["candidates"]
        if c["tier"] == RESTRUCTURE_TIER
    ]
    assert set(restructuring) == {
        ("HSMCD201", "BHS07008"),
        ("HSMCD291", "BHS07008"),
    }


def test_missing_syllabus_and_outcome_evidence_abstains(env):
    """A plausible subject match without course text stays a hypothesis."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="NE100", title="Data Structure and Algorithms", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="NE900", title="Applied Data Structure and Algorithm",
        role="target", component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    entry = _needs_data(plan)[("NE100", "NE900")]
    assert entry["reason"] == "title_only_similarity_no_course_text"
    assert entry["detail"]["shared_subject_term_count"] >= 2
    assert entry["detail"]["outcome_evidence_available"] is False

    analysis = run_analysis(env["db"], case.id)
    assert analysis.pairs == []
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["needs_data_pairs"] == 1
    assert summary["counts"]["candidate_pairs"] == 0


def test_content_evidence_allows_a_semantic_candidate(env):
    """With real course text the same pair becomes a candidate."""
    case = env["make_case"]()
    add = env["add_version"]
    add(
        case, code="CE100", title="Data Structure and Algorithms", role="source",
        component_kind="theory", lecture_hours=3,
        description="Trees, graphs, sorting and searching implementation.",
    )
    add(
        case, code="CE900", title="Applied Data Structure and Algorithm",
        role="target", component_kind="theory", lecture_hours=3,
        description="Trees, graphs, sorting and searching implementation.",
    )
    env["db"].commit()

    plan = _plan(env, case)
    assert ("CE100", "CE900") in _pairs(plan)
    cand = [c for c in plan["candidates"] if c["source"]["code"] == "CE100"][0]
    assert cand["candidate_scores"]["content_available"] is True
    assert cand["signals"]["evidence_note"].startswith("Semantic match on course text")


def test_one_to_many_and_many_to_one_conflicts_are_detected(env):
    case = env["make_case"]()
    add = env["add_version"]
    for code in ("CF100", "CF101"):
        add(case, code=code, title="Shared Subject Title", role="source",
            component_kind="theory", lecture_hours=3)
    for code in ("CF900", "CF901"):
        add(case, code=code, title="Shared Subject Title", role="target",
            component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = json.loads(analysis.summary_json)
    conflicts = summary["conflicts"]
    assert len(conflicts["many_to_one_targets"]) == 2
    assert len(conflicts["one_to_many_sources"]) == 2
    # Targets are counted once each, even with multiple candidate sources.
    assert summary["counts"]["target_records_total"] == 2
    assert summary["counts"]["candidate_pairs"] == 4
    # A conflicting pair is flagged on the pair itself.
    flagged = [
        p for p in analysis.pairs
        if json.loads(p.signals_json or "{}").get("conflict")
    ]
    assert flagged


def test_no_automatic_approval_anywhere(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="NA100", title="Thermodynamics", role="source",
        component_kind="theory", lecture_hours=3, verified=True, with_outcome=True)
    add(case, code="NA900", title="Thermodynamics", role="target",
        component_kind="theory", lecture_hours=3, prereq_status="confirmed_none",
        with_outcome=True)
    add(case, code="NA200", title="Thermodynamics Lab", role="target",
        component_kind="lab", lab_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    assert analysis.pairs
    assert all(p.requires_faculty_review is True for p in analysis.pairs)
    assert all(p.auto_approved is False for p in analysis.pairs)
    exclusions = env["db"].query(AnalysisPairExclusion).filter_by(
        analysis_id=analysis.id
    ).all()
    assert exclusions
    assert all(e.bucket in ("rejected", "needs_data") for e in exclusions)


def test_official_mappings_and_records_are_preserved(env):
    case = env["make_case"]()
    off_s, off_t = env["add_curriculum_pair"]("PR900", "PR901")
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
    rec_s, cv_s = add(case, code="PR900", title="Old Course", role="source",
                       component_kind="theory", lecture_hours=3, verified=True)
    rec_t, cv_t = add(case, code="PR901", title="New Course", role="target",
                       component_kind="theory", lecture_hours=3)
    cv_s.curriculum_offering_id = off_s.id
    cv_t.curriculum_offering_id = off_t.id
    env["db"].flush()
    env["db"].commit()

    mappings_before = env["db"].query(CourseEquivalenceMapping).count()
    records_before = env["db"].query(type(rec_s)).count()

    analysis = run_analysis(env["db"], case.id)
    assert analysis.pairs
    assert analysis.pairs[0].tier == "mapping"
    assert env["db"].query(CourseEquivalenceMapping).count() == mappings_before
    assert env["db"].query(type(rec_s)).count() == records_before
    assert env["db"].query(OutcomeMapping).filter_by(
        analysis_id=analysis.id
    ).count() == len(analysis.pairs) * 0  # no outcomes in this fixture
    for m in env["db"].query(CourseEquivalenceMapping).all():
        assert m.requires_faculty_review is True
