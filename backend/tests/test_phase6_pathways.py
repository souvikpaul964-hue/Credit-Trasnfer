"""Phase 6 pathway recommendations: categories, policy gate, ranking,
pre-submission, graph/evolution integration, isolation."""
from __future__ import annotations

import json
import uuid

import pytest

from app.models import (
    AcademicRecord,
    Analysis,
    Competency,
    CompetencyRequirement,
    Course,
    CourseVersion,
    CurriculumCourse,
    LearningOutcome,
    PolicyRule,
    PreliminaryGrade,
    RecoveryResource,
    Semester,
    Setting,
    StudentCase,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusOutcome,
)
from app.services.pathway_service import _dominates, _policy_state, build_pathway_recommendations
from tests.test_phase5_graph import _chain, _outcome, _snap  # noqa: F401


@pytest.fixture(autouse=True)
def _restore_pathway_settings():
    """Keep authorized pathway configuration isolated between module tests."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        before = {
            key: db.query(Setting).filter(Setting.key == key).first()
            for key in ("alternative_pathways", "competency_assessment_mechanisms")
        }
        snapshots = {
            key: (row.value_json if row is not None else None)
            for key, row in before.items()
        }
        yield
    finally:
        for key, value in snapshots.items():
            row = db.query(Setting).filter(Setting.key == key).first()
            if value is None:
                if row is not None:
                    db.delete(row)
            elif row is None:
                db.add(Setting(key=key, value_json=value, is_illustrative_default=False))
            else:
                row.value_json = value
        db.commit()
        db.close()


def _case_with_source(db, uni_name, prog_name="B.Tech", grade="A"):
    case = StudentCase(
        case_code=f"P6-{uuid.uuid4().hex[:6]}", name_or_alias="S",
        previous_institution=uni_name, target_institution=uni_name,
        programme=prog_name, status="draft",
    )
    db.add(case); db.flush()
    return case


def _source(db, case, cv, code, grade="A"):
    rec = AcademicRecord(case_id=case.id, course_version_id=cv.id, role="source")
    db.add(rec); db.flush()
    if grade is not None:
        db.add(PreliminaryGrade(case_id=case.id, academic_record_id=rec.id, course_code=code,
                                grade=grade, source="office_entry", printed_credit=4, semester_number=1))
        db.flush()
    return rec


def _pin(db, case, cv_s, cv_t):
    case.source_curriculum_version_id = cv_s.id
    case.target_curriculum_version_id = cv_t.id
    case.curriculum_pin_status = "pinned"
    db.flush()


def _set_list_setting(db, key, value):
    row = db.query(Setting).filter(Setting.key == key).first()
    if row is None:
        row = Setting(key=key, value_json="[]", is_illustrative_default=False)
        db.add(row)
    row.value_json = json.dumps(value)
    row.is_illustrative_default = False
    db.flush()
    return row


def _two_version_chain(db):
    """Source 2093 (CS101) -> target 2094 (CS101 + CS999)."""
    tag = uuid.uuid4().hex[:6]
    from app.models import Course, CourseVersion, CurriculumCourse, CurriculumVersion, Programme, Semester, University

    uni = University(name=f"P6 Uni {tag}")
    db.add(uni); db.flush()
    prog = Programme(university_id=uni.id, track_code=f"P6{tag}", name="P6 Prog")
    db.add(prog); db.flush()
    cv_s = CurriculumVersion(programme_id=prog.id, year=2093, title_original="Src", format="legacy", marks_scheme="total_only")
    cv_t = CurriculumVersion(programme_id=prog.id, year=2094, title_original="Tgt", format="modern", marks_scheme="cia_tee")
    db.add_all([cv_s, cv_t]); db.flush()
    sem_s = Semester(curriculum_version_id=cv_s.id, number=1, label="SEMESTER-I")
    sem_t = Semester(curriculum_version_id=cv_t.id, number=1, label="SEMESTER-I")
    db.add_all([sem_s, sem_t]); db.flush()
    off_s = CurriculumCourse(curriculum_version_id=cv_s.id, semester_id=sem_s.id, course_code="CS101", course_name="Prog", credits=4)
    off_t = CurriculumCourse(curriculum_version_id=cv_t.id, semester_id=sem_t.id, course_code="CS101", course_name="Prog", credits=4)
    off_new = CurriculumCourse(curriculum_version_id=cv_t.id, semester_id=sem_t.id, course_code="CS999", course_name="New Subject", credits=3)
    db.add_all([off_s, off_t, off_new]); db.flush()
    course = Course(course_code="CS101", title="Prog", institution="P6")
    db.add(course); db.flush()
    sv = CourseVersion(course_id=course.id, version_label="2093", curriculum_offering_id=off_s.id, credits=4, total_workload_hours=60, syllabus_text="variables, loops", prerequisites_text="None", prerequisite_status="confirmed_none")
    tv = CourseVersion(course_id=course.id, version_label="2094", curriculum_offering_id=off_t.id, credits=4, total_workload_hours=60, syllabus_text="variables, loops, lists", prerequisites_text="None", prerequisite_status="confirmed_none", practical_components="Lab + project")
    db.add_all([sv, tv]); db.flush()
    _outcome(db, sv, "CO1", 2)
    _outcome(db, tv, "CO1", 4)
    return uni, prog, cv_s, cv_t, sv, tv


def test_policy_state_mapping():
    assert _policy_state({"policy": {"overall_status": "not_eligible", "blocking_failures": ["G"]}})["state"] == "blocked_policy"
    assert _policy_state({"policy": {"overall_status": "eligible", "blocking_failures": []}})["state"] == "clear"
    assert _policy_state({"policy": {"overall_status": "insufficient_information"}})["state"] == "insufficient_information"
    assert _policy_state({})["state"] == "insufficient_information"


def test_dominance_ranking():
    base = {
        "policy_clear": 1,
        "credits_at_stake": 4,
        "prerequisite_satisfied": 1,
        "competency_evidence_configured": 1,
        "recovery_resources_available": 1,
        "learning_savings": 1,
    }
    a = {**base, "credits_at_stake": 5}
    b = dict(base)
    trade_a = {**base, "credits_at_stake": 5, "learning_savings": 0}
    trade_b = {**base, "credits_at_stake": 4, "learning_savings": 1}
    assert _dominates(a, b) is True
    assert _dominates(trade_a, trade_b) is False and _dominates(trade_b, trade_a) is False
    assert _dominates(b, b) is False  # tie is not dominance
    unknown = {**base, "prerequisite_satisfied": None}
    assert _dominates(unknown, b) is False
    assert _dominates(b, unknown) is False  # unknown is not zero


def test_presubmission_direct_and_full_course(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    n_analysis = db.query(Analysis).filter_by(case_id=case.id).count()
    rec = build_pathway_recommendations(db, case)
    assert rec["confirmed"] is False and rec["requires_faculty_review"] is True
    assert rec["status"] == "preliminary"
    assert db.query(Analysis).filter_by(case_id=case.id).count() == n_analysis == 0
    by_code = {s["course_code"]: s for s in rec["subjects"]}
    cs101 = by_code["CS101"]
    kinds = {o["pathway"]: o for o in cs101["pathway_options"]}
    # direct (matched pass, content may differ -> potential) present and not blocked
    assert "direct_reentry" in kinds or cs101["canonical_status"] in ("matched_pass_pending_review", "partial_coverage")
    # alternative always honestly unavailable (no authorized config invented)
    assert kinds["alternative_pathway"]["feasibility"] == "unavailable_missing_configuration"
    # new subject CS999 -> full course completion
    assert "full_course_completion" in {o["pathway"] for o in by_code["CS999"]["pathway_options"]}
    # every option carries ranking notes, no composite score invented
    for s in rec["subjects"]:
        for o in s["pathway_options"]:
            assert "rank_note" in o and "score" not in o
    assert rec["fingerprint"]


def test_policy_blocked_overrides_equivalence(env, _snap, established_grading_scale):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    # Mandatory prerequisite policy: source course requires CS999, which the
    # student has not completed as verified evidence -> blocked (min_grade
    # semantics are deliberately insufficient in production context).
    sv.prerequisites_text = "CS999"
    sv.prerequisite_status = "listed"
    db.flush()
    case = _case_with_source(db, uni.name, prog_name="B.Tech P6")
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    db.add(PolicyRule(rule_code=f"P6-{uuid.uuid4().hex[:6]}", name="prereq gate", rule_type="prerequisite",
                      institution=uni.name, programme="B.Tech P6", mandatory=True,
                      config_json=json.dumps({}), enabled=True))
    db.flush()
    db.commit()
    rec = build_pathway_recommendations(db, case)
    assert rec["policy"]["state"] == "blocked_policy", rec["policy"]
    for s in rec["subjects"]:
        for o in s["pathway_options"]:
            if o["pathway"] != "alternative_pathway":
                assert o["feasibility"] == "blocked_policy", o


def test_bridge_and_assessment_when_configured(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    # A production requirement alone is not an assessment route. The route
    # requires an authorized mechanism that covers the competency.
    comp = Competency(code=f"P6B-{uuid.uuid4().hex[:6]}", name="Bridge Comp")
    db.add(comp); db.flush()
    out1 = tv.outcomes[0]
    db.add(CompetencyRequirement(competency_id=comp.id, course_version_id=tv.id, outcome_id=out1.id, required_level=3.0, criticality=3, urgency=3))
    db.add(RecoveryResource(code=f"P6R-{uuid.uuid4().hex[:6]}", title="Bridge resource", activity_type="reading", competency_codes=comp.code, is_illustrative_demo=False, is_active=True))
    _set_list_setting(db, "competency_assessment_mechanisms", [{
        "code": "P6-MECH",
        "title": "Authorized practical assessment",
        "assessment_type": "practical",
        "competency_codes": [comp.code],
        "rubric": "Authorized practical rubric v1",
        "required_score": 60,
        "active": True,
    }])
    db.flush()
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    rec = build_pathway_recommendations(db, case)
    cs101 = {s["course_code"]: s for s in rec["subjects"]}["CS101"]
    assert cs101["competency_requirements"], cs101
    assert any(o["pathway"] == "competency_assessment" and o["feasibility"] == "potentially_feasible_pending_evidence"
               for o in cs101["pathway_options"])


def test_pathway_api_isolation(env, _snap, client, admin_token):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    db.commit()
    r = client.get(f"/api/pathways/cases/{case.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["case_id"] == case.id and body["subjects"]
    assert body["confirmed"] is False


def test_illustrative_requirements_marked_provisional_in_pathways(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    comp = Competency(code=f"P6I-{uuid.uuid4().hex[:6]}", name="Illus", is_illustrative_demo=True)
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(competency_id=comp.id, course_version_id=tv.id, outcome_id=tv.outcomes[0].id, required_level=4.0, criticality=5, urgency=5))
    db.flush()
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    rec = build_pathway_recommendations(db, case)
    cs101 = {s["course_code"]: s for s in rec["subjects"]}["CS101"]
    auths = {r["authority"] for r in cs101["competency_requirements"]}
    assert auths == {"provisional"}
    # Illustrative/demo requirements never create a production assessment
    # route, even when the requirement row itself is active.
    ca = [o for o in cs101["pathway_options"] if o["pathway"] == "competency_assessment"][0]
    assert ca["feasibility"] == "unavailable_missing_configuration"


def test_case_pathway_coherence(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    # _two_version_chain creates target version with CS101 and CS999 offerings
    # Find the CS999 offering and create a CourseVersion for it
    off999 = db.query(CurriculumCourse).filter(
        CurriculumCourse.curriculum_version_id == cv_t.id,
        CurriculumCourse.course_code == "CS999"
    ).first()
    # Create a CourseVersion for CS999 if it doesn't exist
    course999 = db.query(Course).filter(Course.course_code == "CS999").first()
    if not course999:
        course999 = Course(course_code="CS999", title="New Subject", institution="Test")
        db.add(course999); db.flush()
    tv999 = CourseVersion(
        course_id=course999.id,
        version_label="2094",
        curriculum_offering_id=off999.id,
        credits=3,
        total_workload_hours=60,
        syllabus_text="topics, advanced concepts",
        prerequisites_text="CS101",
        prerequisite_status="listed"
    )
    db.add(tv999); db.flush()

    # Add competency requirement for CS999 to make multi-subject case interesting
    comp = Competency(code=f"P6C-{uuid.uuid4().hex[:6]}", name="New Subject Comp")
    db.add(comp); db.flush()
    out999 = _outcome(db, tv999, "CO1", 3)
    db.add(CompetencyRequirement(competency_id=comp.id, course_version_id=tv999.id, outcome_id=out999.id,
                                 required_level=3.0, criticality=3, urgency=3))
    db.flush()

    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    db.flush()

    rec = build_pathway_recommendations(db, case)
    assert "case_pathway" in rec
    cp = rec["case_pathway"]
    assert "candidate_pathways" in cp
    assert "feasibility_distribution" in cp
    assert "shared_source_conflicts" in cp
    # Should have at least one candidate pathway
    assert len(cp["candidate_pathways"]) >= 1
    # Each candidate pathway should have additional_learning sum
    for pw in cp["candidate_pathways"]:
        assert "additional_learning" in pw
        assert isinstance(pw["additional_learning"], int)
        assert pw["additional_learning"] >= 0


def test_alternative_pathway_configured(env, _snap):
    db = env["db"]
    _set_list_setting(db, "alternative_pathways", [{
        "code": "SUMMER_INTENSIVE",
        "title": "Summer Intensive Bridge",
        "description": "Approved 8-week summer program for credit gaps",
        "required_additional_learning": True,
        "active": True
    }])
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    rec = build_pathway_recommendations(db, case)
    cs101 = {s["course_code"]: s for s in rec["subjects"]}["CS101"]
    alt = [o for o in cs101["pathway_options"] if o["pathway"] == "alternative_pathway"][0]
    # With recognized prior-learning evidence (CS101 direct_transfer from grade A),
    # the authorized alternative becomes potentially feasible.
    assert alt["feasibility"] in ("potentially_feasible_pending_evidence", "academically_feasible")
    assert "Summer Intensive" in alt["explanation"]


def test_ranking_dominance_comprehensive(env, _snap):
    # Test ranking with tied, incomparable, and dominated options
    from app.services.pathway_service import _dominates
    a = {"policy_clear": 1, "credits_at_stake": 4, "prerequisite_satisfied": 1,
         "competency_evidence_configured": 1, "recovery_resources_available": 1,
         "learning_savings": 1}  # higher = better (no additional learning needed)
    b = {"policy_clear": 1, "credits_at_stake": 4, "prerequisite_satisfied": 1,
         "competency_evidence_configured": 1, "recovery_resources_available": 1,
         "learning_savings": 0}  # needs additional learning
    c = {"policy_clear": 1, "credits_at_stake": 3, "prerequisite_satisfied": 1,
         "competency_evidence_configured": 1, "recovery_resources_available": 1,
         "learning_savings": 1}
    # a dominates b (strictly better on learning_savings)
    assert _dominates(a, b) is True
    assert _dominates(b, a) is False
    # a dominates c (strictly better on credits_at_stake)
    assert _dominates(a, c) is True
    assert _dominates(c, a) is False
    # Tie (same criteria)
    assert _dominates(a, a) is False
    # Missing criteria (None) -> not comparable
    d = {"policy_clear": 1, "credits_at_stake": 4, "prerequisite_satisfied": None,
         "competency_evidence_configured": 1, "recovery_resources_available": 1,
         "learning_savings": 1}
    assert _dominates(a, d) is False
    assert _dominates(d, a) is False


def test_assessment_requires_authorized_mechanism(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    comp = Competency(code=f"P6M-{uuid.uuid4().hex[:6]}", name="Production competency")
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(
        competency_id=comp.id,
        course_version_id=tv.id,
        outcome_id=tv.outcomes[0].id,
        required_level=3.0,
        criticality=3,
        urgency=3,
    ))
    db.flush()
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)

    rec = build_pathway_recommendations(db, case)
    cs101 = {row["course_code"]: row for row in rec["subjects"]}["CS101"]
    assessment = [
        option for option in cs101["pathway_options"]
        if option["pathway"] == "competency_assessment"
    ][0]
    assert assessment["feasibility"] == "unavailable_missing_authorized_mechanism"
    assert assessment["assessment_mechanisms"] == []


def test_alternative_configuration_alone_has_no_academic_basis(env, _snap):
    db = env["db"]
    _set_list_setting(db, "alternative_pathways", [{
        "code": "SUMMER",
        "title": "Authorized summer bridge",
        "description": "Institution-authorized route",
        "required_additional_learning": True,
        "active": True,
    }])
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)

    rec = build_pathway_recommendations(db, case)
    by_code = {row["course_code"]: row for row in rec["subjects"]}
    alternative = [
        option for option in by_code["CS999"]["pathway_options"]
        if option["pathway"] == "alternative_pathway"
    ][0]
    # Authorization alone is not academic feasibility: CS999 has no recognized
    # prior-learning evidence or competency configuration in this scenario.
    assert alternative["feasibility"] == "unavailable_missing_configuration"
    assert alternative["alternatives"]


def test_recovery_resource_scope_provenance_and_active_state(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    comp = Competency(code=f"P6S-{uuid.uuid4().hex[:6]}", name="Scoped competency")
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(
        competency_id=comp.id,
        course_version_id=tv.id,
        outcome_id=tv.outcomes[0].id,
        required_level=3.0,
        criticality=3,
        urgency=3,
    ))
    correct = RecoveryResource(
        code=f"P6S-OK-{uuid.uuid4().hex[:6]}",
        title="Applicable resource",
        activity_type="reading",
        competency_codes=comp.code,
        institution=uni.name,
        authority_class="institution_configured",
        is_active=True,
        is_illustrative_demo=False,
    )
    wrong_institution = RecoveryResource(
        code=f"P6S-WRONG-{uuid.uuid4().hex[:6]}",
        title="Wrong institution",
        activity_type="reading",
        competency_codes=comp.code,
        institution="Another University",
        authority_class="institution_configured",
        is_active=True,
        is_illustrative_demo=False,
    )
    demo = RecoveryResource(
        code=f"P6S-DEMO-{uuid.uuid4().hex[:6]}",
        title="Demo resource",
        activity_type="reading",
        competency_codes=comp.code,
        institution=uni.name,
        authority_class="institution_configured",
        is_active=True,
        is_illustrative_demo=True,
    )
    provisional = RecoveryResource(
        code=f"P6S-PROV-{uuid.uuid4().hex[:6]}",
        title="Provisional resource",
        activity_type="reading",
        competency_codes=comp.code,
        institution=uni.name,
        authority_class="ai_reconstructed_provisional",
        is_active=True,
        is_illustrative_demo=False,
    )
    retired = RecoveryResource(
        code=f"P6S-RET-{uuid.uuid4().hex[:6]}",
        title="Retired resource",
        activity_type="reading",
        competency_codes=comp.code,
        institution=uni.name,
        authority_class="institution_configured",
        is_active=False,
        is_illustrative_demo=False,
    )
    db.add_all([correct, wrong_institution, demo, provisional, retired]); db.flush()
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)

    rec = build_pathway_recommendations(db, case)
    cs101 = {row["course_code"]: row for row in rec["subjects"]}["CS101"]
    assert cs101["applicable_recovery_resources"] == [correct.code]


def test_unavailable_and_blocked_options_never_dominate_feasible_option():
    from app.services.pathway_service import _rank_dominates

    feasible = {
        "feasibility": "academically_feasible",
        "criteria": {
            "policy_clear": 1,
            "credits_at_stake": 4,
            "prerequisite_satisfied": 1,
            "competency_evidence_configured": 1,
            "recovery_resources_available": 1,
            "learning_savings": 1,
        },
    }
    unavailable = {**feasible, "feasibility": "unavailable_missing_configuration"}
    blocked = {**feasible, "feasibility": "blocked_policy"}
    assert _rank_dominates(unavailable, feasible) is False
    assert _rank_dominates(blocked, feasible) is False
    assert _rank_dominates(feasible, unavailable) is False
    assert _rank_dominates(feasible, blocked) is False


def test_pathway_fingerprint_covers_advisory_note_configuration_and_resources(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    comp = Competency(code=f"P6F-{uuid.uuid4().hex[:6]}", name="Fingerprint competency")
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(
        competency_id=comp.id,
        course_version_id=tv.id,
        outcome_id=tv.outcomes[0].id,
        required_level=3.0,
        criticality=3,
        urgency=3,
    ))
    db.flush()
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)

    first = build_pathway_recommendations(db, case)
    case.pathway_preference_note = "Prefer a summer bridge"
    db.flush()
    second = build_pathway_recommendations(db, case)
    assert first["fingerprint"] != second["fingerprint"]
    assert [
        option["criteria"]
        for row in first["subjects"]
        for option in row["pathway_options"]
    ] == [
        option["criteria"]
        for row in second["subjects"]
        for option in row["pathway_options"]
    ]

    case.pathway_preference_note = None
    _set_list_setting(db, "alternative_pathways", [{
        "code": "ALT-FP",
        "title": "Configured alternative",
        "active": True,
    }])
    db.flush()
    third = build_pathway_recommendations(db, case)
    assert second["fingerprint"] != third["fingerprint"]

    _set_list_setting(db, "alternative_pathways", [])
    resource = RecoveryResource(
        code=f"P6F-R-{uuid.uuid4().hex[:6]}",
        title="Fingerprint resource",
        activity_type="reading",
        competency_codes=comp.code,
        institution=uni.name,
        authority_class="institution_configured",
        is_active=True,
        is_illustrative_demo=False,
    )
    db.add(resource); db.flush()
    fourth = build_pathway_recommendations(db, case)
    assert third["fingerprint"] != fourth["fingerprint"]


def test_guest_pathway_endpoint_is_ephemeral(env, _snap, client):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    before = {
        "cases": db.query(StudentCase).count(),
        "analyses": db.query(Analysis).count(),
    }
    db.commit()
    response = client.post("/api/public/curriculum/guest-pathways", json={
        "source_version_id": cv_s.id,
        "target_version_id": cv_t.id,
        "completed_semester": 1,
        "grades": [{"course_code": "CS101", "grade": "A"}],
        "semantic": False,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    pathways = body["pathways"]
    assert pathways["audience"] == "guest"
    assert pathways["case_id"] is None
    assert pathways["confirmed"] is False
    assert pathways["requires_faculty_review"] is True
    assert pathways["subjects"]
    assert db.query(StudentCase).count() == before["cases"]
    assert db.query(Analysis).count() == before["analyses"]


def test_guest_pathways_validation_error_is_not_masked_as_500(client):
    response = client.post("/api/public/curriculum/guest-pathways", json={
        "source_version_id": 999999999,
        "target_version_id": 999999998,
        "completed_semester": 1,
        "grades": [],
        "semantic": False,
    })
    assert response.status_code == 400, response.text


def test_settings_api_validates_authorized_pathway_configuration(client):
    valid = [{
        "code": "ALT-API",
        "title": "API configured alternative",
        "description": "Authorized by an administrator",
        "required_additional_learning": False,
        "applicable_course_codes": ["CS101"],
        "active": True,
    }]
    response = client.post("/api/settings/alternative_pathways", json={"value": valid})
    assert response.status_code == 200, response.text
    assert response.json()["value"] == valid

    invalid = client.post(
        "/api/settings/alternative_pathways",
        json={"value": [{"code": "MISSING-TITLE", "active": True}]},
    )
    assert invalid.status_code == 422

    mechanism = [{
        "code": "MECH-API",
        "title": "Authorized practical assessment",
        "assessment_type": "practical",
        "competency_codes": ["COMP-API"],
        "rubric": "Authorized rubric",
        "required_score": 50,
        "active": True,
    }]
    response = client.post(
        "/api/settings/competency_assessment_mechanisms",
        json={"value": mechanism},
    )
    assert response.status_code == 200, response.text

    # A mechanism without authorized criteria is not an assessment pathway.
    no_criteria = client.post(
        "/api/settings/competency_assessment_mechanisms",
        json={"value": [{**mechanism[0], "code": "MECH-NOCRIT", "rubric": None, "required_score": None}]},
    )
    assert no_criteria.status_code == 422

    # `active` must be explicit; omission must not silently mean live.
    no_active = client.post(
        "/api/settings/alternative_pathways",
        json={"value": [{k: v for k, v in valid[0].items() if k != "active"}]},
    )
    assert no_active.status_code == 422


def test_pathway_configuration_combined_save_is_atomic(client, env):
    """Combined pathway save: invalid second list leaves the first unchanged."""
    db = env["db"]
    _set_list_setting(db, "alternative_pathways", [{
        "code": "ALT-BEFORE", "title": "Before", "active": True,
    }])
    _set_list_setting(db, "competency_assessment_mechanisms", [])
    db.commit()

    response = client.post("/api/settings/pathway-configuration", json={
        "alternative_pathways": [
            {"code": "ALT-AFTER", "title": "After", "active": True}
        ],
        "competency_assessment_mechanisms": [
            {"code": "BAD", "title": "No criteria", "assessment_type": "practical",
             "competency_codes": ["X"], "active": True}
        ],
    })
    assert response.status_code == 422
    db.expire_all()
    row = db.query(Setting).filter(Setting.key == "alternative_pathways").first()
    assert '"ALT-BEFORE"' in row.value_json
    assert "ALT-AFTER" not in row.value_json

    ok = client.post("/api/settings/pathway-configuration", json={
        "alternative_pathways": [
            {"code": "ALT-AFTER", "title": "After", "active": True}
        ],
        "competency_assessment_mechanisms": [
            {"code": "MECH-OK", "title": "Ok", "assessment_type": "theoretical",
             "competency_codes": ["X"], "required_score": 40, "active": True}
        ],
    })
    assert ok.status_code == 200, ok.text
    db.expire_all()
    row = db.query(Setting).filter(Setting.key == "alternative_pathways").first()
    assert '"ALT-AFTER"' in row.value_json


def test_graph_partial_materialization_deduplicates_with_stable_provenance(env, _snap):
    from app.services.competency_graph import build_graph

    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    document = SyllabusDocument(
        file_path=f"test/{uuid.uuid4().hex}.pdf",
        file_name="partial-materialization.pdf",
        sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        year=cv_t.year,
        authority_class="university_provided",
        status="imported",
        curriculum_version_id=cv_t.id,
    )
    db.add(document); db.flush()
    syllabus_course = SyllabusCourse(
        syllabus_document_id=document.id,
        curriculum_version_id=cv_t.id,
        curriculum_course_id=tv.curriculum_offering_id,
        course_code="CS101",
        course_name="Prog",
        authority_class="university_provided",
        structure_match_status="matched",
    )
    db.add(syllabus_course); db.flush()
    first = SyllabusOutcome(
        syllabus_course_id=syllabus_course.id,
        outcome_code="CO1",
        description="Already materialized outcome",
        bloom_level=3,
    )
    second = SyllabusOutcome(
        syllabus_course_id=syllabus_course.id,
        outcome_code="CO2",
        description="Outcome not yet materialized",
        bloom_level=3,
    )
    db.add_all([first, second]); db.flush()
    tv.syllabus_course_id = syllabus_course.id
    for existing in list(tv.outcomes):
        if (existing.outcome_code or "").strip().upper() == "CO1":
            db.delete(existing)
    db.flush()
    db.add(LearningOutcome(
        course_version_id=tv.id,
        outcome_code="CO1",
        description=first.description,
        bloom_level=3,
        syllabus_outcome_id=first.id,
    ))
    db.flush()

    graph = build_graph(db, curriculum_version_id=cv_t.id)
    outcome_edges = [
        edge for edge in graph["edges"]
        if edge["type"] == "has_outcome"
        and edge["source"] == f"course_version_row:{tv.id}"
    ]
    assert len(outcome_edges) == 2
    assert sum(1 for edge in outcome_edges if edge.get("syllabus_outcome_id") == first.id) == 1
    assert sum(1 for edge in outcome_edges if edge.get("syllabus_outcome_id") == second.id) == 1
    assert all(edge.get("source_kind") for edge in outcome_edges)
    assert graph["fingerprint"]

    db.delete(document)
    db.flush()


def _synthetic_option(pathway, feasibility, learning_savings=1, **extra):
    return {
        "pathway": pathway,
        "feasibility": feasibility,
        "explanation": "synthetic",
        "criteria": {
            "policy_clear": 1,
            "credits_at_stake": 4,
            "prerequisite_satisfied": 1,
            "competency_evidence_configured": 1,
            "recovery_resources_available": 1,
            "learning_savings": learning_savings,
        },
        **extra,
    }


def _synthetic_subject(code, options, **extra):
    # One mutually exclusive group per subject, as the service emits.
    for option in options:
        option.setdefault("mutually_exclusive_group", f"subject:{code}")
    return {
        "course_code": code,
        "credits": extra.pop("credits", 4),
        "category": extra.pop("category", "direct_transfer"),
        "pathway_options": options,
        "prerequisite_satisfied": extra.pop("prerequisite_satisfied", True),
        "prerequisite_codes": extra.pop("prerequisite_codes", []),
        "prerequisite_dependencies": extra.pop("prerequisite_dependencies", []),
        "competency_requirements": extra.pop("competency_requirements", []),
        "applicable_recovery_resources": extra.pop("applicable_recovery_resources", []),
        "unresolved": extra.pop("unresolved", []),
        **extra,
    }


def test_case_pathway_additional_learning_never_sums_alternatives():
    from app.services.pathway_service import _build_case_pathway

    subjects = [_synthetic_subject("AAA101", [
        _synthetic_option("direct_reentry", "academically_feasible", 1),
        _synthetic_option("partial_bridge", "potentially_feasible_pending_evidence", 0),
    ])]
    result = _build_case_pathway(subjects)
    values = {pw["additional_learning"] for pw in result["candidate_pathways"]}
    # Each candidate counts only its selected option: 0 or 1, never 0+1 summed
    # as a requirement total across mutually exclusive alternatives.
    assert values == {0, 1}
    for pw in result["candidate_pathways"]:
        assert len(pw["selected_options"]) == 1
        assert pw["selection_status"] == "candidate_unselected"


def test_case_pathway_shared_source_conflict_flagged_and_conditional():
    from app.services.pathway_service import _build_case_pathway

    subjects = [
        _synthetic_subject(
            "AAA101", [_synthetic_option("direct_reentry", "academically_feasible", 1)],
            shared_source_match=True, shared_source_use_count=2,
        ),
        _synthetic_subject(
            "AAA102", [_synthetic_option("direct_reentry", "academically_feasible", 1)],
            shared_source_match=True, shared_source_use_count=2,
        ),
    ]
    result = _build_case_pathway(subjects)
    assert result["shared_source_conflicts"] == ["AAA101", "AAA102"]
    [pw] = result["candidate_pathways"]
    assert pw["conditional"] is True
    assert pw["shared_source_conflicts"] == ["AAA101", "AAA102"]
    assert pw["shared_source_pending_credits"] == 8
    assert any("shared-source" in reason for reason in pw["conditional_reasons"])


def test_case_pathway_conditional_inpathway_prerequisite_preserved():
    from app.services.pathway_service import _build_case_pathway

    subjects = [
        _synthetic_subject(
            "CS101", [_synthetic_option("full_course_completion", "academically_feasible", 0)],
            category="new_subject_needed",
        ),
        _synthetic_subject(
            "CS999",
            [_synthetic_option("full_course_completion", "blocked_missing_prerequisites", 0)],
            category="new_subject_needed",
            prerequisite_satisfied=False,
            prerequisite_codes=["CS101"],
            prerequisite_dependencies=["CS101"],
        ),
    ]
    result = _build_case_pathway(subjects)
    assert result["incomplete_subjects"] == []
    [pw] = result["candidate_pathways"]
    assert pw["conditional"] is True
    assert pw["selected_options"]["CS999"]["conditional_prerequisite_dependency"] is True
    statuses = {
        (row["course_code"], row["dependency_code"]): row["status"]
        for row in pw["prerequisite_dependencies_preserved"]
    }
    assert statuses[("CS999", "CS101")] == "in_pathway_unconfirmed"
    assert any(
        "in-pathway" in reason or "same pathway" in reason
        for reason in pw["conditional_reasons"]
    )


def test_case_pathway_truncation_is_disclosed():
    from app.services.pathway_service import _build_case_pathway

    subjects = [
        _synthetic_subject(f"S{i}", [
            _synthetic_option("direct_reentry", "academically_feasible", 1),
            _synthetic_option("partial_bridge", "potentially_feasible_pending_evidence", 0),
        ])
        for i in range(6)
    ]
    result = _build_case_pathway(subjects)
    assert len(result["candidate_pathways"]) == 50
    assert result["candidate_generation_truncated"] is True
    # No subject is omitted from any retained candidate.
    assert all(len(pw["selected_options"]) == 6 for pw in result["candidate_pathways"])


def test_mechanism_without_criteria_establishes_no_assessment_route(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    comp = Competency(code=f"P6C-{uuid.uuid4().hex[:6]}", name="Crit Comp")
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(
        competency_id=comp.id, course_version_id=tv.id,
        outcome_id=tv.outcomes[0].id, required_level=3.0,
        criticality=3, urgency=3,
    ))
    # Active, scope-matching, competency-covering — but no criteria at all.
    _set_list_setting(db, "competency_assessment_mechanisms", [{
        "code": "P6-NOCRIT",
        "title": "Label only mechanism",
        "assessment_type": "practical",
        "competency_codes": [comp.code],
        "active": True,
    }])
    db.flush()
    case = _case_with_source(db, uni.name)
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)
    rec = build_pathway_recommendations(db, case)
    cs101 = {s["course_code"]: s for s in rec["subjects"]}["CS101"]
    assessment = [o for o in cs101["pathway_options"] if o["pathway"] == "competency_assessment"][0]
    assert assessment["feasibility"] == "unavailable_missing_authorized_mechanism"


def test_graph_partial_materialization_keeps_distinct_same_code_outcomes(env, _snap):
    from app.services.competency_graph import build_graph

    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)
    document = SyllabusDocument(
        file_path=f"test/{uuid.uuid4().hex}.pdf",
        file_name="same-code-distinct.pdf",
        sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        year=cv_t.year,
        authority_class="university_provided",
        status="imported",
        curriculum_version_id=cv_t.id,
    )
    db.add(document); db.flush()
    syllabus_course = SyllabusCourse(
        syllabus_document_id=document.id,
        curriculum_version_id=cv_t.id,
        curriculum_course_id=tv.curriculum_offering_id,
        course_code="CS101",
        course_name="Prog",
        authority_class="university_provided",
        structure_match_status="matched",
    )
    db.add(syllabus_course); db.flush()
    # DB constrains (syllabus_course, outcome_code), so the realistic
    # same-code hazard is a legacy materialized row with no provenance link
    # and different wording. It must not hide the syllabus outcome.
    first = SyllabusOutcome(
        syllabus_course_id=syllabus_course.id, outcome_code="CO1",
        description="Syllabus wording of the outcome", bloom_level=3,
    )
    db.add(first); db.flush()
    tv.syllabus_course_id = syllabus_course.id
    for existing in list(tv.outcomes):
        if (existing.outcome_code or "").strip().upper() == "CO1":
            db.delete(existing)
    db.flush()
    db.add(LearningOutcome(
        course_version_id=tv.id, outcome_code="CO1",
        description="Differently worded legacy materialization",
        bloom_level=3,
        syllabus_outcome_id=None,
    ))
    db.flush()

    graph = build_graph(db, curriculum_version_id=cv_t.id)
    outcome_edges = [
        edge for edge in graph["edges"]
        if edge["type"] == "has_outcome"
        and edge["source"] == f"course_version_row:{tv.id}"
    ]
    syllabus_ids = {edge.get("syllabus_outcome_id") for edge in outcome_edges}
    # Unmatched valid syllabus outcome remains visible alongside the legacy row.
    assert first.id in syllabus_ids
    assert len(outcome_edges) == 2

    db.delete(document)
    db.flush()
