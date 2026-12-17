"""Curriculum-aware candidate matching tests.

Covers the approved rules:
  * theory-theory / lab-lab / project-project stay ordinary direct candidates;
  * theory<->lab, project<->theory/lab and credit<->non-credit pairs are NOT
    ordinary candidates (they are recorded as transparent exclusions);
  * a legitimate restructuring (previous theory+lab -> combined target) becomes
    a separate curriculum-restructuring candidate with structural evidence;
  * combined theory-practical courses are flagged, never silently reclassified;
  * one-to-many / many-to-one relationships survive, unique counts hold;
  * Eq. 5 abstains without evidence; faculty review is mandatory; nothing is
    auto-approved; mappings and academic records are preserved.
"""
from __future__ import annotations

import json

from app.models import (
    AcademicResultEvidence,
    AnalysisPairExclusion,
    CourseEquivalenceMapping,
    OutcomeMapping,
)
from app.services.analysis_service import run_analysis
from app.services.curriculum_matching import (
    RESTRUCTURE_TIER,
    base_title,
    direct_type_decision,
    generate_candidate_plan,
)


def _plan(env, case):
    return generate_candidate_plan(env["db"], case)


def _tiers(plan):
    return {c["tier"] for c in plan["candidates"]}


def _codes(plan):
    return {(c["source"]["code"], c["target"]["code"]) for c in plan["candidates"]}


# ---------------------------------------------------------------------------
# Type decision matrix (pure)
# ---------------------------------------------------------------------------

def test_direct_type_decision_matrix():
    def t(kind):
        return {"family": kind, "kind": kind}

    assert direct_type_decision(t("theory"), t("theory")) == ("allow", None)
    assert direct_type_decision(t("lab"), t("lab")) == ("allow", None)
    assert direct_type_decision(t("project"), t("project")) == ("allow", None)
    assert direct_type_decision(t("audit"), t("audit")) == ("allow", None)
    assert direct_type_decision(t("elective_group"), t("elective_group")) == ("allow", None)

    decision, reason = direct_type_decision(t("theory"), t("lab"))
    assert decision == "exclude" and reason == "cross_type_theory_lab"
    decision, reason = direct_type_decision(t("lab"), t("theory"))
    assert decision == "exclude" and reason == "cross_type_theory_lab"
    decision, reason = direct_type_decision(t("project"), t("theory"))
    assert decision == "exclude" and reason == "cross_type_project"
    decision, reason = direct_type_decision(t("theory"), t("audit"))
    assert decision == "exclude" and reason == "type_inappropriate"
    # Unknown type: never guessed — the pair may stay a candidate.
    assert direct_type_decision(t("unknown"), t("theory")) == ("allow", None)


def test_base_title_strips_role_suffix_only():
    assert base_title("Effective Communication Skills Lab") == "effective communication skills"
    assert base_title("Effective Communication Skills") == "effective communication skills"
    assert base_title("Data Structures Laboratory") == "data structures"


# ---------------------------------------------------------------------------
# Direct candidates
# ---------------------------------------------------------------------------

def test_theory_theory_is_direct_candidate(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="TT200", title="Thermodynamics", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="TT200", title="Thermodynamics", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert len(plan["candidates"]) == 1
    cand = plan["candidates"][0]
    assert cand["tier"] == "same_code"
    assert cand["signals"]["course_type"]["compatibility"] == "compatible"
    assert plan["exclusions"] == []


def test_lab_lab_is_direct_candidate(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="LL200", title="Thermodynamics Lab", role="source",
        component_kind="lab", lab_hours=3)
    add(case, code="LL200", title="Thermodynamics Lab", role="target",
        component_kind="lab", lab_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert len(plan["candidates"]) == 1
    assert plan["candidates"][0]["tier"] == "same_code"
    assert plan["exclusions"] == []


def test_theory_lab_is_excluded_from_direct_candidates(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="TL300", title="Thermodynamics", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="TL300", title="Thermodynamics", role="target",
        component_kind="lab", lab_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    assert len(plan["exclusions"]) == 1
    exc = plan["exclusions"][0]
    assert exc["reason"] == "cross_type_theory_lab"
    assert exc["source_kind"] == "theory" and exc["target_kind"] == "lab"

    analysis = run_analysis(env["db"], case.id)
    assert analysis.pairs == []
    stored = env["db"].query(AnalysisPairExclusion).filter_by(analysis_id=analysis.id).all()
    assert len(stored) == 1 and stored[0].reason == "cross_type_theory_lab"
    # No equation ran, no outcome mapping was written for the rejected pair.
    assert env["db"].query(OutcomeMapping).filter_by(analysis_id=analysis.id).count() == 0
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["direct_candidates"] == 0
    assert summary["counts"]["excluded_cross_type_pairs"] == 1


def test_lab_theory_is_excluded_from_direct_candidates(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="LT300", title="Thermodynamics Lab", role="source",
        component_kind="lab", lab_hours=3)
    add(case, code="LT300", title="Thermodynamics Lab", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    assert plan["exclusions"][0]["reason"] == "cross_type_theory_lab"


def test_title_only_cross_type_match_is_not_a_restructuring_candidate(env):
    """Identical titles across types are NOT enough for a restructuring."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="XO400", title="Network Programming", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="XO400", title="Network Programming", role="target",
        component_kind="lab", lab_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["restructuring_groups"] == []
    assert plan["candidates"] == []
    assert plan["exclusions"][0]["reason"] == "cross_type_theory_lab"


def test_project_to_theory_or_lab_is_excluded(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="PJ500", title="Mini Project", role="source",
        component_kind="project", credits=2.0)
    add(case, code="PJ500", title="Mini Project", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    assert plan["exclusions"][0]["reason"] == "cross_type_project"


def test_audit_matches_only_same_type(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="AU600", title="Yoga", role="source",
        credits=0.0, component_kind="audit", is_audit=True, course_type="AUC")
    add(case, code="AU600", title="Yoga", role="target",
        credits=0.0, component_kind="audit", is_audit=True, course_type="AUC")
    add(case, code="TH601", title="Yoga", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    # audit <-> theory is type-inappropriate; audit <-> audit is fine.
    assert ("AU600", "AU600") in _codes(plan)
    assert ("AU600", "TH601") not in _codes(plan)
    assert any(e["reason"] == "type_inappropriate" for e in plan["exclusions"])


# ---------------------------------------------------------------------------
# Combined theory-practical courses
# ---------------------------------------------------------------------------

def test_combined_course_is_flagged_not_reclassified(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="CB700", title="Integrated Electronics", role="source",
        component_kind="theory", lecture_hours=2, lab_hours=2)
    add(case, code="CB700", title="Integrated Electronics", role="target",
        component_kind="theory", lecture_hours=2, lab_hours=2)
    env["db"].commit()

    plan = _plan(env, case)
    assert len(plan["candidates"]) == 1
    ct = plan["candidates"][0]["signals"]["course_type"]
    assert ct["source_is_combined"] is True and ct["target_is_combined"] is True
    # Stored classification is preserved (not rewritten to a pure lab).
    assert ct["source_kind"] == "theory" and ct["target_kind"] == "theory"


def test_stored_kind_conflict_is_flagged_for_classification_review(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="CF800", title="Workshop Practice", role="source",
        component_kind="theory", lecture_hours=0, lab_hours=3)
    add(case, code="CF800", title="Workshop Practice", role="target",
        component_kind="lab", lab_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = json.loads(analysis.summary_json)
    flagged = summary["classification_review"]
    assert any(r["code"] == "CF800" for r in flagged)
    entry = [r for r in flagged if r["code"] == "CF800"][0]
    assert entry["kind"] == "theory"  # stored kind not overridden
    assert entry["hours_conflict"] is True


# ---------------------------------------------------------------------------
# Curriculum restructuring
# ---------------------------------------------------------------------------

def test_evidence_supported_curriculum_restructuring(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="RS900", title="Applied Physics", role="source",
        component_kind="theory", lecture_hours=3, credits=3.0)
    add(case, code="RS991", title="Applied Physics Lab", role="source",
        component_kind="lab", lab_hours=3, credits=1.5)
    add(case, code="RS900", title="Applied Physics Integrated", role="target",
        component_kind="theory", lecture_hours=2, lab_hours=2, credits=4.5)
    env["db"].commit()

    plan = _plan(env, case)
    assert len(plan["restructuring_groups"]) == 1
    group = plan["restructuring_groups"][0]
    assert sorted(group["source_codes"]) == ["RS900", "RS991"]
    assert group["evidence"]["target_combined_course"] is True
    assert group["evidence"]["official_mapping_support"] is False

    # Both group members become restructuring candidates, never direct ones.
    assert _tiers(plan) == {RESTRUCTURE_TIER}
    assert len(plan["candidates"]) == 2

    analysis = run_analysis(env["db"], case.id)
    assert len(analysis.pairs) == 2
    assert all(p.tier == RESTRUCTURE_TIER for p in analysis.pairs)
    assert all(p.requires_faculty_review is True for p in analysis.pairs)
    assert all(p.auto_approved is False for p in analysis.pairs)

    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["restructuring_candidates"] == 2
    assert summary["counts"]["direct_candidates"] == 0
    assert summary["counts"]["potential_equivalence_pairs"] == 0

    # The evaluation uses the aggregated previous group (credits 3.0 + 1.5).
    signals = json.loads(analysis.pairs[0].signals_json)
    assert signals["restructuring"]["evidence"]["target_combined_course"] is True
    assert "Mandatory faculty review" in signals["restructuring_note"]


def test_restructuring_requires_structure_not_only_title(env):
    """A combined target with NO previous theory+lab group is not a candidate."""
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="RS950", title="Applied Physics", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="RS950", title="Applied Physics Integrated", role="target",
        component_kind="theory", lecture_hours=2, lab_hours=2)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["restructuring_groups"] == []
    # A theory-only source can only partially cover a combined course, so the
    # pair is never an ordinary direct candidate.
    assert plan["candidates"] == []
    reasons = {e["reason"] for e in plan["exclusions"]}
    assert "combined_target_requires_restructuring_evidence" in reasons


# ---------------------------------------------------------------------------
# Relationships, summaries, invariants
# ---------------------------------------------------------------------------

def test_one_to_many_and_many_to_one_are_preserved(env):
    case = env["make_case"]()
    add = env["add_version"]
    for code in ("OM100", "OM101"):
        add(case, code=code, title="Shared Subject Title", role="source",
            component_kind="theory", lecture_hours=3)
    for code in ("OM100", "OM101"):
        add(case, code=code, title="Shared Subject Title", role="target",
            component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert len(plan["candidates"]) == 4
    analysis = run_analysis(env["db"], case.id)
    counts = json.loads(analysis.summary_json)["counts"]
    assert counts["candidate_pairs"] == 4
    assert counts["source_records_total"] == 2
    assert counts["target_records_total"] == 2
    keys = {(p.source_record_id, p.target_record_id) for p in analysis.pairs}
    assert len(keys) == len(analysis.pairs) == 4

    # 1:M and M:1 multiplicity is detected and flagged (never auto-resolved).
    summary = json.loads(analysis.summary_json)
    conflicts = summary["conflicts"]
    assert len(conflicts["many_to_one_targets"]) == 2
    assert len(conflicts["one_to_many_sources"]) == 2
    assert summary["counts"]["many_to_one_target_conflicts"] == 2
    assert summary["counts"]["one_to_many_source_conflicts"] == 2
    # No target is double-counted in the unique counts.
    assert counts["potential_equivalence_target_records"] == 0


def test_unmatched_previous_courses_and_new_target_requirements(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="UM100", title="Matched Theory", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="UM100", title="Matched Theory", role="target",
        component_kind="theory", lecture_hours=3)
    add(case, code="UM200", title="Unmatched Previous Course", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="UM300", title="Brand New Requirement", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = json.loads(analysis.summary_json)
    assert [r["code"] for r in summary["unmatched_source_records"]] == ["UM200"]
    # New target requirements = targets without sufficient previous-learning
    # coverage: the never-matched one AND the one whose only candidate lacks
    # evidence.
    uncovered = [r["code"] for r in summary["uncovered_target_requirements"]]
    assert "UM300" in uncovered
    assert set(uncovered) == {"UM100", "UM300"}
    assert summary["counts"]["unmatched_source_records"] == 1
    assert summary["counts"]["uncovered_target_requirements"] == 2


def test_missing_evidence_makes_eq5_abstain(env):
    case = env["make_case"]()
    add = env["add_version"]
    src_rec, _src_cv = add(case, code="ME100", title="Evidence Course", role="source",
        component_kind="theory", lecture_hours=3, verified=True)
    # Phase 2B: verified pass comes from this case's evidence row; Eq.5 must
    # still abstain because outcome/coverage components are missing.
    env["db"].add(AcademicResultEvidence(
        academic_record_id=src_rec.id, course_code="ME100",
        letter_grade="A", pass_status="pass", credit_earned=3.0))
    add(case, code="ME100", title="Evidence Course", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    pair = analysis.pairs[0]
    assert pair.eq5_status != "ok"
    assert pair.eq5_score is None
    assert pair.pair_status == "insufficient_evidence"
    assert "missing components" in (pair.insufficient_reason or "")
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["potential_equivalence_pairs"] == 0


def test_faculty_review_and_no_auto_approval_invariants(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="FA100", title="Faculty Review", role="source",
        component_kind="theory", lecture_hours=3, verified=True,
        with_outcome=True)
    add(case, code="FA100", title="Faculty Review", role="target",
        component_kind="theory", lecture_hours=3, prereq_status="confirmed_none",
        with_outcome=True)
    add(case, code="FA200", title="Faculty Review Lab", role="target",
        component_kind="lab", lab_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    assert analysis.pairs
    assert all(p.requires_faculty_review is True for p in analysis.pairs)
    assert all(p.auto_approved is False for p in analysis.pairs)
    summary = json.loads(analysis.summary_json)
    assert all(p["requires_faculty_review"] for p in summary["faculty_review_pending_pairs"])
    assert all(not p["auto_approved"] for p in summary["faculty_review_pending_pairs"])


def test_existing_mappings_and_academic_records_are_preserved(env):
    case = env["make_case"]()
    off_s, off_t = env["add_curriculum_pair"]("MP900", "MP901")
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
    rec_s, cv_s = add(case, code="MP900", title="Old Course", role="source",
                       component_kind="theory", lecture_hours=3, verified=True)
    rec_t, cv_t = add(case, code="MP901", title="New Course", role="target",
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
    # Official mappings are read-only: count unchanged, nothing approved.
    assert env["db"].query(CourseEquivalenceMapping).count() == mappings_before
    assert env["db"].query(type(rec_s)).count() == records_before
    for m in env["db"].query(CourseEquivalenceMapping).all():
        assert m.requires_faculty_review is True
