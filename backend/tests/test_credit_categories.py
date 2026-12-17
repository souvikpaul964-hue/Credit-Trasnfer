"""Credit-category separation tests (read-only, advisory).

Covers the approved rules:
  * positive-credit theory/lab courses stay credit-bearing;
  * zero-credit audit courses stay audit, GPC stays GPC (never reclassified);
  * a zero-credit course with workload hours is still zero-credit;
  * credit totals exclude zero-credit courses;
  * unverified records never count as verified earned credits;
  * target requirements are never counted as earned credits;
  * audit completion is tracked without transferring credit;
  * GPC completion never triggers automatic approval;
  * audit<->audit matching is allowed, GPC<->credit matching is not;
  * missing syllabus evidence is flagged instead of guessed;
  * theory<->lab mismatches stay excluded;
  * a combined-course restructuring stays ONE group-level candidate;
  * nothing is ever auto-approved;
  * a target claimed by several candidates is counted once;
  * a zero-credit course without an explicit marker is flagged, not assumed audit.
"""
from __future__ import annotations

import json

import pytest

from app.services.analysis_service import run_analysis
from app.services.course_classification import (
    CREDIT_BEARING,
    GPC,
    UNCLASSIFIED_ZERO_CREDIT,
    ZERO_CREDIT_AUDIT,
    classify_course,
    classify_record,
)
from app.services.credit_metrics import compute_case_credit_metrics
from app.services.curriculum_matching import RESTRUCTURE_TIER, generate_candidate_plan
from app.services.records_summary import compute_records_summary

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _Offering:
    def __init__(self, **kw):
        self.component_kind = kw.get("component_kind", "theory")
        self.course_type = kw.get("course_type")
        self.is_audit = kw.get("is_audit", False)
        self.is_elective_group = kw.get("is_elective_group", False)
        self.credits = kw.get("credits", 0.0)


class _Version:
    def __init__(self, **kw):
        self.credits = kw.get("credits", 0.0)
        self.total_workload_hours = kw.get("total_workload_hours", 0.0)
        self.lecture_hours = kw.get("lecture_hours")
        self.tutorial_hours = kw.get("tutorial_hours")
        self.lab_hours = kw.get("lab_hours")
        self.practical_project_hours = kw.get("practical_project_hours")
        self.practical_components = kw.get("practical_components")
        self.title = kw.get("title")
        self.course = None


def _evidence(db, record, **kw):
    from app.models import AcademicResultEvidence

    ev = AcademicResultEvidence(academic_record_id=record.id, **kw)
    db.add(ev)
    db.flush()
    return ev


def _metrics(env, case):
    return compute_case_credit_metrics(env["db"], case.id)


def _metric_values(env, case):
    return {k: v["value"] for k, v in _metrics(env, case)["metrics"].items()}


def _adjudicate_all(db, analysis, covered=True):
    """Explicit reviewer decisions over EVERY mapping, then a coverage/Eq.5/
    summary recompute — the only path that qualifies Eq. 3 (automatic matches
    are suggestions, never decisions)."""
    from app.models import OutcomeMapping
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


# ---------------------------------------------------------------------------
# 1. Classification: positive-credit theory / lab stay credit-bearing
# ---------------------------------------------------------------------------


def test_positive_credit_theory_is_credit_bearing():
    info = classify_course(
        _Version(credits=3.0, total_workload_hours=90.0, lecture_hours=3.0),
        _Offering(component_kind="theory", course_type="HSMC", credits=3.0),
    )
    assert info["category"] == CREDIT_BEARING
    assert info["counts_toward_credit_totals"] is True
    assert info["needs_manual_review"] is False


def test_positive_credit_lab_is_credit_bearing():
    info = classify_course(
        _Version(credits=1.5, total_workload_hours=45.0, lab_hours=3.0),
        _Offering(component_kind="lab", course_type="BSC", credits=1.5),
    )
    assert info["category"] == CREDIT_BEARING
    assert info["counts_toward_credit_totals"] is True


# ---------------------------------------------------------------------------
# 2. Zero-credit audit stays audit
# ---------------------------------------------------------------------------


def test_zero_credit_audit_course_is_audit():
    info = classify_course(
        _Version(credits=0.0, total_workload_hours=2.0),
        _Offering(component_kind="audit", course_type="AUC", is_audit=True, credits=0.0),
    )
    assert info["category"] == ZERO_CREDIT_AUDIT
    assert info["credits"] == 0
    assert info["counts_toward_credit_totals"] is False
    assert info["needs_manual_review"] is False


def test_audit_marker_without_credit_value_is_still_audit():
    """An explicit audit marker wins even when the credit value is missing."""
    info = classify_course(
        _Version(credits=None, total_workload_hours=0.0),
        _Offering(component_kind="audit", course_type="AUC", is_audit=True, credits=None),
    )
    assert info["category"] == ZERO_CREDIT_AUDIT


# ---------------------------------------------------------------------------
# 3. Zero-credit GPC stays GPC — never moved to audit
# ---------------------------------------------------------------------------


def test_zero_credit_gpc_course_is_gpc_not_audit():
    info = classify_course(
        _Version(credits=0.0, total_workload_hours=0.0),
        _Offering(component_kind="gpc", course_type="GPC", credits=0.0),
    )
    assert info["category"] == GPC
    assert info["category"] != ZERO_CREDIT_AUDIT
    assert info["counts_toward_credit_totals"] is False
    assert info["needs_manual_review"] is False


def test_gpc_with_positive_credits_is_flagged_not_silently_recategorised():
    info = classify_course(
        _Version(credits=2.0, total_workload_hours=30.0),
        _Offering(component_kind="gpc", course_type="GPC", credits=2.0),
    )
    assert info["category"] == GPC
    assert info["needs_manual_review"] is True
    assert info["review_reasons"]


# ---------------------------------------------------------------------------
# 4. Zero-credit with / without workload hours
# ---------------------------------------------------------------------------


def test_zero_credit_with_positive_workload_stays_zero_credit():
    info = classify_course(
        _Version(credits=0.0, total_workload_hours=45.0),
        _Offering(component_kind="audit", course_type="AUC", is_audit=True, credits=0.0),
    )
    assert info["credits"] == 0
    assert info["workload_hours"] == 45.0
    assert info["counts_toward_credit_totals"] is False
    assert any("workload" in n for n in info["notes"])


def test_zero_credit_without_workload_stays_zero_credit():
    info = classify_course(
        _Version(credits=0.0, total_workload_hours=0.0),
        _Offering(component_kind="gpc", course_type="GPC", credits=0.0),
    )
    assert info["credits"] == 0
    assert info["workload_hours"] == 0.0
    assert info["counts_toward_credit_totals"] is False


# ---------------------------------------------------------------------------
# 5. Credit totals exclude zero-credit courses
# ---------------------------------------------------------------------------


def test_credit_totals_exclude_zero_credit_courses(env, established_grading_scale):
    case = env["make_case"]()
    add = env["add_version"]
    rec, _ = add(case, code="CB01", title="Thermodynamics", role="source",
                 credits=3.0, component_kind="theory", lecture_hours=3, verified=True)
    _evidence(env["db"], rec, course_code="CB01", letter_grade="A",
              pass_status="pass", credit_earned=3.0)
    add(case, code="AU01", title="Yoga and Sports", role="source",
        credits=0.0, workload=30.0, component_kind="audit", is_audit=True,
        course_type="AUC", verified=True)
    add(case, code="GP01", title="Professional Communication", role="source",
        credits=0.0, workload=0.0, component_kind="gpc", course_type="GPC",
        verified=True)
    add(case, code="TB01", title="Data Structures", role="target",
        credits=3.0, component_kind="theory", lecture_hours=3)
    env["db"].commit()

    values = _metric_values(env, case)
    assert values["source_curriculum_credits"] == 3.0
    assert values["verified_earned_credits"] == 3.0
    assert values["zero_credit_audit_requirements"] == 0
    assert values["gpc_requirements"] == 0


# ---------------------------------------------------------------------------
# 6. Unverified records are excluded from verified earned credits
# ---------------------------------------------------------------------------


def test_unverified_record_excluded_from_verified_earned_credits(env):
    case = env["make_case"]()
    add = env["add_version"]
    rec, _ = add(case, code="UV01", title="Thermodynamics", role="source",
                 credits=3.0, component_kind="theory", lecture_hours=3, verified=False)
    _evidence(env["db"], rec, course_code="UV01", letter_grade="A",
              pass_status="pass", credit_earned=3.0)
    env["db"].commit()

    payload = _metrics(env, case)
    assert payload["metrics"]["verified_earned_credits"]["value"] == 0.0
    assert payload["supporting"]["earned_credits_on_unverified_records"] == 3.0


def test_verified_record_counts_as_earned_credit(env, established_grading_scale):
    case = env["make_case"]()
    add = env["add_version"]
    rec, _ = add(case, code="VF01", title="Thermodynamics", role="source",
                 credits=3.0, component_kind="theory", lecture_hours=3, verified=True)
    _evidence(env["db"], rec, course_code="VF01", letter_grade="A",
              pass_status="pass", credit_earned=3.0)
    env["db"].commit()

    payload = _metrics(env, case)
    assert payload["metrics"]["verified_earned_credits"]["value"] == 3.0
    assert payload["metrics"]["verified_earned_credits"]["counts_as_earned"] is True


def test_positive_credits_without_completion_evidence_are_not_earned(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="NE01", title="Thermodynamics", role="source",
        credits=3.0, component_kind="theory", lecture_hours=3, verified=True)
    env["db"].commit()

    payload = _metrics(env, case)
    assert payload["metrics"]["source_curriculum_credits"]["value"] == 3.0
    assert payload["metrics"]["verified_earned_credits"]["value"] == 0.0


# ---------------------------------------------------------------------------
# 7. Target requirements are never counted as student credits
# ---------------------------------------------------------------------------


def test_target_requirements_not_counted_as_earned_credits(env):
    case = env["make_case"]()
    add = env["add_version"]
    rec, _ = add(case, code="TR01", title="Thermodynamics", role="target",
                 credits=3.0, component_kind="theory", lecture_hours=3, verified=True)
    _evidence(env["db"], rec, course_code="TR01", letter_grade="A",
              pass_status="pass", credit_earned=3.0)
    env["db"].commit()

    values = _metric_values(env, case)
    assert values["verified_earned_credits"] == 0.0
    assert values["target_requirement_credits"] == 3.0


# ---------------------------------------------------------------------------
# 8. Audit completion is tracked without transferring credit
# ---------------------------------------------------------------------------


def test_audit_completion_tracked_without_credit_transfer(env):
    case = env["make_case"]()
    add = env["add_version"]
    rec, _ = add(case, code="AU10", title="Yoga and Sports", role="source",
                 credits=0.0, workload=30.0, component_kind="audit", is_audit=True,
                 course_type="AUC", verified=True)
    _evidence(env["db"], rec, course_code="AU10", letter_grade="P",
              pass_status="pass", credit_earned=0.0)
    add(case, code="AU11", title="Yoga and Sports", role="target",
        credits=0.0, workload=30.0, component_kind="audit", is_audit=True,
        course_type="AUC")
    env["db"].commit()

    values = _metric_values(env, case)
    assert values["verified_earned_credits"] == 0.0
    assert values["source_curriculum_credits"] == 0.0
    assert values["zero_credit_audit_requirements"] == 1

    payload = _metrics(env, case)
    assert payload["counts"]["source_zero_credit_audit"] == 1
    assert payload["counts"]["target_zero_credit_audit"] == 1


# ---------------------------------------------------------------------------
# 9. GPC completion never triggers automatic approval
# ---------------------------------------------------------------------------


def test_gpc_completion_never_auto_approved(env):
    case = env["make_case"]()
    add = env["add_version"]
    rec, _ = add(case, code="GP10", title="Professional Communication", role="source",
                 credits=0.0, workload=0.0, component_kind="gpc", course_type="GPC",
                 verified=True)
    _evidence(env["db"], rec, course_code="GP10", letter_grade="P",
              pass_status="pass", credit_earned=0.0)
    env["db"].commit()

    payload = _metrics(env, case)
    assert payload["metrics"]["gpc_requirements"]["value"] == 0.0
    assert payload["metrics"]["verified_earned_credits"]["value"] == 0.0
    assert payload["metrics"]["potential_transferable_credits"]["value"] == 0.0
    assert payload["metrics"]["faculty_approved_transferable_credits"]["value"] == 0.0


# ---------------------------------------------------------------------------
# 10. Audit <-> audit matching is allowed; audit <-> credit is not
# ---------------------------------------------------------------------------


def test_audit_to_audit_matching_is_allowed(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="AU20", title="Yoga and Sports", role="source",
        credits=0.0, component_kind="audit", is_audit=True, course_type="AUC")
    add(case, code="AU20", title="Yoga and Sports", role="target",
        credits=0.0, component_kind="audit", is_audit=True, course_type="AUC")
    env["db"].commit()

    plan = generate_candidate_plan(env["db"], case)
    codes = {(c["source"]["code"], c["target"]["code"]) for c in plan["candidates"]}
    assert ("AU20", "AU20") in codes


def test_gpc_to_credit_bearing_matching_is_excluded(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="GP20", title="Professional Communication", role="source",
        credits=0.0, component_kind="gpc", course_type="GPC")
    add(case, code="GP20", title="Professional Communication", role="target",
        credits=3.0, component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = generate_candidate_plan(env["db"], case)
    codes = {(c["source"]["code"], c["target"]["code"]) for c in plan["candidates"]}
    assert ("GP20", "GP20") not in codes


# ---------------------------------------------------------------------------
# 11. Missing syllabus evidence is flagged, never guessed
# ---------------------------------------------------------------------------


def test_missing_syllabus_evidence_is_flagged_not_guessed(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="MS01", title="Wireless Communication Systems", role="source",
        credits=3.0, component_kind="theory", lecture_hours=3)
    add(case, code="MS01", title="Wireless Communication Systems", role="target",
        credits=3.0, component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = json.loads(analysis.summary_json)
    # Same code + same title is a correspondence candidate, but the pair can
    # never become a potential equivalence without evidence.
    assert summary["counts"]["candidate_pairs"] == 1
    assert summary["counts"]["potential_equivalence_pairs"] == 0
    assert analysis.pairs[0].pair_status == "insufficient_evidence"
    assert analysis.pairs[0].auto_approved is False


# ---------------------------------------------------------------------------
# 12. Theory <-> lab mismatches stay excluded
# ---------------------------------------------------------------------------


def test_theory_to_lab_mismatch_stays_excluded(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="TL01", title="Thermodynamics", role="source",
        credits=3.0, component_kind="theory", lecture_hours=3)
    add(case, code="TL01", title="Thermodynamics", role="target",
        credits=1.5, component_kind="lab", lab_hours=3)
    env["db"].commit()

    plan = generate_candidate_plan(env["db"], case)
    assert plan["candidates"] == []
    assert plan["exclusions"][0]["reason"] == "cross_type_theory_lab"


# ---------------------------------------------------------------------------
# 13. A combined-course restructuring stays ONE group-level candidate
# ---------------------------------------------------------------------------


def test_combined_course_restructuring_is_one_group_level_candidate(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="RS01", title="Applied Physics", role="source",
        credits=3.0, component_kind="theory", lecture_hours=3)
    add(case, code="RS02", title="Applied Physics Lab", role="source",
        credits=1.5, component_kind="lab", lab_hours=3)
    add(case, code="RS03", title="Applied Physics Integrated", role="target",
        credits=4.5, component_kind="theory", lecture_hours=2, lab_hours=2)
    env["db"].commit()

    plan = generate_candidate_plan(env["db"], case)
    assert len(plan["restructuring_groups"]) == 1
    group = plan["restructuring_groups"][0]
    assert sorted(group["source_codes"]) == ["RS01", "RS02"]
    # One group -> one target course (the combined target is NOT duplicated).
    assert len({c["target"]["record_id"] for c in plan["candidates"]}) == 1
    assert all(c["tier"] == RESTRUCTURE_TIER for c in plan["candidates"])


# ---------------------------------------------------------------------------
# 14. Nothing is ever auto-approved
# ---------------------------------------------------------------------------


def test_no_automatic_equivalence_or_credit_approval(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="AP01", title="Thermodynamics", role="source",
        credits=3.0, component_kind="theory", lecture_hours=3, verified=True,
        description="Thermodynamics course description.", syllabus="Unit one. Unit two.")
    add(case, code="AP01", title="Thermodynamics", role="target",
        credits=3.0, component_kind="theory", lecture_hours=3, verified=True,
        description="Thermodynamics course description.", syllabus="Unit one. Unit two.")
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    for pair in analysis.pairs:
        assert pair.requires_faculty_review is True
        assert pair.auto_approved is False

    payload = _metrics(env, case)
    assert payload["metrics"]["faculty_approved_transferable_credits"]["value"] == 0.0


# ---------------------------------------------------------------------------
# 15. A target claimed by several candidates is counted once
# ---------------------------------------------------------------------------


def test_target_credit_counted_once_when_claimed_by_several_sources(env):
    case = env["make_case"]()
    add = env["add_version"]
    for code in ("MC01", "MC02"):
        src_rec, _src_cv = add(case, code=code, title="Thermodynamics", role="source",
            credits=3.0, component_kind="theory", lecture_hours=3, verified=True,
            description="Core thermodynamics description.", with_outcome=True)
        # Phase 2B: pass grade on this case's evidence (not cv.grade).
        _evidence(env["db"], src_rec, course_code=code, letter_grade="A",
                  pass_status="pass", credit_earned=3.0)
    add(case, code="MC03", title="Thermodynamics", role="target",
        credits=3.0, component_kind="theory", lecture_hours=3,
        description="Core thermodynamics description.", with_outcome=True,
        prereq_status="confirmed_none")
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = json.loads(analysis.summary_json)
    assert summary["counts"]["many_to_one_target_conflicts"] == 1

    # Explicit reviewer decisions qualify Eq. 3/Eq. 5; the many-to-one rule
    # still counts the shared target only once.
    _adjudicate_all(env["db"], analysis)
    values = _metric_values(env, case)
    # The 3-credit target is claimed twice but may only count once.
    assert values["potential_transferable_credits"] == 3.0


# ---------------------------------------------------------------------------
# 16. A zero-credit course without an explicit marker is flagged, not assumed audit
# ---------------------------------------------------------------------------


def test_unclassified_zero_credit_course_is_flagged_for_review(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="UC01", title="Orientation Course", role="source",
        credits=0.0, workload=10.0, component_kind="other")
    env["db"].commit()

    rec = env["db"].query(
        __import__("app.models", fromlist=["AcademicRecord"]).AcademicRecord
    ).filter_by(case_id=case.id).one()
    info = classify_record(env["db"], rec)
    assert info["category"] == UNCLASSIFIED_ZERO_CREDIT
    assert info["needs_manual_review"] is True
    assert info["review_reasons"]

    values = _metric_values(env, case)
    assert values["source_curriculum_credits"] == 0.0
    assert values["verified_earned_credits"] == 0.0
    assert values["zero_credit_audit_requirements"] == 0.0


# ---------------------------------------------------------------------------
# 17. GPC never becomes audit in the records / gap views
# ---------------------------------------------------------------------------


def test_gpc_never_becomes_audit_in_records_summary(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="GR01", title="Professional Communication", role="target",
        credits=0.0, workload=0.0, component_kind="gpc", course_type="GPC")
    add(case, code="GR02", title="Yoga and Sports", role="target",
        credits=0.0, workload=30.0, component_kind="audit", is_audit=True,
        course_type="AUC")
    env["db"].commit()

    payload = compute_records_summary(env["db"], case.id)
    assert payload["counts"]["gpc"] == 1
    assert payload["counts"]["zero_credit_audit"] == 1
    gpc_rows = payload["sections"]["gpc"]["rows"]
    audit_rows = payload["sections"]["zero_credit_audit"]["rows"]
    assert [r["course_code"] for r in gpc_rows] == ["GR01"]
    assert [r["course_code"] for r in audit_rows] == ["GR02"]
    assert gpc_rows[0]["credit_category"] == GPC
    assert audit_rows[0]["credit_category"] == ZERO_CREDIT_AUDIT
    # Zero credits in both categories; workload is reported separately.
    assert gpc_rows[0]["credits"] == 0
    assert audit_rows[0]["credits"] == 0
    assert audit_rows[0]["workload_hours"] == 30.0


def test_student_gap_sections_separate_audit_and_gpc(client, env):
    """The gap analysis keeps GPC in its own section, never inside audit."""
    from app.models import CurriculumVersion

    db = env["db"]
    versions = {v.year: v for v in db.query(CurriculumVersion).all()}
    if 2023 not in versions or 2026 not in versions:
        pytest.skip("curriculum versions not imported in this run")

    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="GAP01", title="Thermodynamics", role="source",
        credits=3.0, component_kind="theory", lecture_hours=3, verified=True)
    add(case, code="GAP02", title="Yoga and Sports", role="source",
        credits=0.0, workload=30.0, component_kind="audit", is_audit=True,
        course_type="AUC", verified=True)
    add(case, code="GAP03", title="Professional Communication", role="source",
        credits=0.0, workload=0.0, component_kind="gpc", course_type="GPC",
        verified=True)
    db.commit()

    r = client.get(
        "/api/curriculum/student-gaps",
        params={
            "case_id": case.id,
            "source": versions[2023].id,
            "target": versions[2026].id,
        },
    )
    assert r.status_code == 200
    data = r.json()
    audit_codes = [row["course_code"] for row in data["non_credit_audit"]]
    gpc_codes = [row["course_code"] for row in data["gpc_courses"]]
    assert "GAP02" in audit_codes
    assert "GAP03" not in audit_codes
    assert "GAP03" in gpc_codes
    assert data["summary"]["gpc_courses"] == len(data["gpc_courses"])
    # Audit and GPC never add earned credits.
    assert data["summary"]["earned_credits_pass_evidence"] == 0.0


def test_gap_service_places_gpc_and_audit_in_separate_sections(env):
    """Service-level check (no HTTP): GPC is never merged into the audit list."""
    from app.services.student_gap_service import compute_student_gaps

    db = env["db"]
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="SA01", title="Yoga and Sports", role="source",
        credits=0.0, workload=30.0, component_kind="audit", is_audit=True,
        course_type="AUC", verified=True)
    add(case, code="SG01", title="Professional Communication", role="source",
        credits=0.0, workload=0.0, component_kind="gpc", course_type="GPC",
        verified=True)
    db.commit()

    # The service needs two distinct curriculum versions; use the test chain.
    from app.models import CurriculumVersion

    versions = db.query(CurriculumVersion).order_by(CurriculumVersion.id).all()
    if len(versions) < 2:
        pytest.skip("need two curriculum versions")
    payload = compute_student_gaps(db, case.id, versions[0].id, versions[1].id)

    audit_codes = [row["course_code"] for row in payload["non_credit_audit"]]
    gpc_codes = [row["course_code"] for row in payload["gpc_courses"]]
    assert "SA01" in audit_codes
    assert "SG01" in gpc_codes
    assert "SG01" not in audit_codes
    assert payload["summary"]["non_credit_audit"] == len(audit_codes)
    assert payload["summary"]["gpc_courses"] == len(gpc_codes)
    assert payload["summary"]["earned_credits_pass_evidence"] == 0.0
