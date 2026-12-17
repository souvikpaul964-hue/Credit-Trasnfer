"""Research Phase 3: shared intelligence + Phase 2 stabilization regressions.

Covers: dynamic grade entry (established scale vs free transcription,
recorded-unclassified handling), guest Eq.1/provenance sharing, competency
requirement & recovery resource lifecycle (retire/reactivate, audit,
staleness, exclusion from new computations), and illustrative-competency
isolation through the advisory AI pipeline on a NON-demo case. All data is
synthetic in the isolated test DB.
"""
from __future__ import annotations

import uuid

from app.models import Competency
from tests.test_phase3_end_to_end import Lab
from tests.test_research_phase2_config import _set_grading_scale

COS = [
    "Describe stack and queue operations.",
    "Implement linked list traversal.",
    "Analyse binary tree traversal costs.",
]


def _lab(env, tag):
    lab = Lab(env, tag)
    lab.add_course(
        "source", "P3DSA101", "Data Structures & Algorithms", year=2023,
        verified=True, grade="A",
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting",
        outcomes=list(COS), prereq_status="confirmed_none",
    )
    lab.add_course(
        "target", "P3DSA101", "Data Structures & Algorithms", year=2026,
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting",
        outcomes=list(COS), prereq_status="confirmed_none",
    )
    return lab


def _version_id_of(lab, key):
    from app.models import CurriculumCourse

    cv = lab.courses[key]["cv"]
    offering = lab.db.get(CurriculumCourse, cv.curriculum_offering_id)
    return offering.curriculum_version_id


def _target_version_id(lab):
    return _version_id_of(lab, "target:P3DSA101:2026")


def _source_version_id(lab):
    return _version_id_of(lab, "source:P3DSA101:2023")


# ---------------------------------------------------------------------------
# 3A-A Dynamic grade entry
# ---------------------------------------------------------------------------

def test_grading_entry_endpoint_dynamic(client):
    restore = _set_grading_scale(None)
    try:
        r = client.get("/api/public/curriculum/grading-entry")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["established"] is False
        assert body["symbols"] == []          # nothing invented
        assert body["free_text_allowed"] is True

        restore2 = _set_grading_scale({
            "established": True,
            "points": {"X1": 9, "Y2": 5, "Z0": 0},
            "fail_grades": ["Z0"],
        })
        try:
            body = client.get("/api/public/curriculum/grading-entry").json()
            assert body["established"] is True
            # Ordered by configured points descending — from configuration,
            # never a hardcoded ordering.
            assert [s["symbol"] for s in body["symbols"]] == ["X1", "Y2", "Z0"]
            assert body["symbols"][2]["is_fail"] is True
        finally:
            restore2()
    finally:
        restore()


def _guest_versions(env):
    """Same-programme source/target versions, each with a workload-bearing
    course version linked to its offering (for shared Eq.1)."""
    from app.models import Course, CourseVersion

    off_s, off_t = env["add_curriculum_pair"]("P3DSA101", "P3DSA101")
    db = env["db"]
    for off, hours in ((off_s, 120.0), (off_t, 120.0)):
        course = Course(course_code="P3DSA101", title=off.course_name,
                        institution="P3 Synthetic", programme="P3 Programme")
        db.add(course)
        db.flush()
        cv = CourseVersion(
            course_id=course.id, version_label="v", credits=3.0,
            total_workload_hours=hours, lecture_hours=3,
            curriculum_offering_id=off.id,
        )
        db.add(cv)
        db.flush()
        off.course_version_id = cv.id if hasattr(off, "course_version_id") else None
        env["created"]["courses"].add(course.id)
        env["created"]["versions"].add(cv.id)
    db.commit()
    return off_s.curriculum_version_id, off_t.curriculum_version_id


def test_guest_unknown_recorded_grade_unclassified_with_eq1(client, env):
    src_v, tgt_v = _guest_versions(env)
    payload = {
        "source_version_id": src_v,
        "target_version_id": tgt_v,
        "completed_semester": 1,
        "grades": [{"course_code": "P3DSA101", "grade": "Z9"}],
    }
    r = client.post("/api/public/curriculum/guest-assessment", json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    subj = next(s for s in body["subjects"] if s["course_code"] == "P3DSA101")
    # Transcribed exactly as recorded; shared Eq.1 engine ran ephemerally;
    # Eq.3/Eq.5 stay honestly unavailable in a guest preview.
    assert subj["source_grade"] == "Z9"
    assert subj["eq1"] is not None and subj["eq1_status"] == "ok"
    assert subj["eq3_status"] == "unavailable_guest_preview"
    assert subj["eq5_status"] == "unavailable_guest_preview"
    assert body["totals"]["credits_officially_recognized"] == 0.0

    # With an established scale, a symbol outside it is refused at entry.
    restore = _set_grading_scale({
        "established": True,
        "points": {"X1": 9, "Z0": 0},
        "fail_grades": ["Z0"],
    })
    try:
        env["db"].expire_all()
        bad = client.post("/api/public/curriculum/guest-assessment", json=payload)
        assert bad.status_code == 400, bad.text
        assert "established grading scale" in bad.json()["detail"]
    finally:
        restore()


def test_recorded_pass_status_never_invents_pass():
    from app.services.grading_policy import recorded_pass_status

    established = {"established": True, "points": {"X1": 9, "Z0": 0}, "fail_grades": ["Z0"]}
    assert recorded_pass_status("X1", established) == "pass"
    assert recorded_pass_status("Z0", established) == "fail"
    assert recorded_pass_status("A", established) is None  # unclassified, not pass
    assert recorded_pass_status("", established) is None


# ---------------------------------------------------------------------------
# 3A-B Configuration lifecycle
# ---------------------------------------------------------------------------

def test_requirement_retire_reactivate_audit_and_stale(client, env):
    from app.models import SettingRevision

    lab = _lab(env, "P3-ReqLife")
    analysis = lab.run()
    comp = env["db"].query(Competency).order_by(Competency.id).first()
    cv = lab.courses["target:P3DSA101:2026"]["cv"]

    r1 = client.post("/api/competencies/requirements", json={
        "competency_id": comp.id, "course_version_id": cv.id,
        "required_level": 3, "criticality": 5, "urgency": 4,
    })
    assert r1.status_code == 201, r1.text
    req_id = r1.json()["id"]
    assert r1.json()["is_active"] is True

    gaps = client.post("/api/competencies/gaps/compute", json={
        "case_id": lab.case.id, "analysis_id": analysis.id}).json()
    assert len(gaps) == 1

    retired = client.patch(f"/api/competencies/requirements/{req_id}",
                           json={"is_active": False})
    assert retired.status_code == 200, retired.text
    assert retired.json()["is_active"] is False

    # Affected analysis marked stale; append-only revision recorded.
    env["db"].expire_all()
    assert env["db"].get(type(analysis), analysis.id).stale is True
    rev = (env["db"].query(SettingRevision)
           .filter_by(key=f"competency_requirement:{req_id}").first())
    assert rev is not None
    import json as _json

    assert _json.loads(rev.new_value_json)["is_active"] is False

    # Retired requirement yields no NEW gap rows (row itself preserved).
    gaps = client.post("/api/competencies/gaps/compute", json={
        "case_id": lab.case.id, "analysis_id": analysis.id}).json()
    assert gaps == []
    stored = client.get("/api/competencies/requirements",
                        params={"course_version_id": cv.id}).json()
    assert len(stored) == 1 and stored[0]["is_active"] is False

    # Reactivation restores inclusion on the next compute.
    back = client.patch(f"/api/competencies/requirements/{req_id}",
                        json={"is_active": True})
    assert back.status_code == 200
    gaps = client.post("/api/competencies/gaps/compute", json={
        "case_id": lab.case.id, "analysis_id": analysis.id}).json()
    assert len(gaps) == 1


def test_resource_retire_excludes_from_new_plans(client, env):
    from app.models import RecoveryResource
    from app.services.analysis_service import generate_recovery_plan

    lab = _lab(env, "P3-ResLife")
    analysis = lab.run()
    db = env["db"]
    # A unique production competency so catalogue selection is deterministic
    # (seeded illustrative resources never match its code).
    comp = Competency(code=f"P3COMP-{uuid.uuid4().hex[:6]}", name="Phase 3 synthetic competency")
    db.add(comp)
    db.commit()
    cv = lab.courses["target:P3DSA101:2026"]["cv"]
    client.post("/api/competencies/requirements", json={
        "competency_id": comp.id, "course_version_id": cv.id,
        "required_level": 3, "criticality": 5, "urgency": 4,
    })
    client.post("/api/competencies/assessments", json={
        "case_id": lab.case.id, "competency_id": comp.id,
        "assessment_type": "theoretical", "demonstrated_proficiency": 1.0,
        "validation_outcome": "sufficient",
    })
    client.post("/api/competencies/gaps/compute", json={
        "case_id": lab.case.id, "analysis_id": analysis.id})

    code = f"P3RES-{uuid.uuid4().hex[:6]}"
    res = client.post("/api/recovery/resources", json={
        "code": code, "title": "Phase 3 synthetic bridge resource",
        "activity_type": "bridge_module", "competency_codes": comp.code,
    })
    assert res.status_code == 201, res.text
    res_id = res.json()["id"]
    try:
        plan = generate_recovery_plan(db, lab.case.id, analysis_id=analysis.id)
        db.commit()
        assert any(i.resource_id == res_id for i in plan.items), [i.title for i in plan.items]

        patched = client.patch(f"/api/recovery/resources/{res_id}",
                               json={"is_active": False})
        assert patched.status_code == 200, patched.text
        assert patched.json()["is_active"] is False

        # After retiring a resource, a new plan should use fresh analysis (no analysis_id)
        # to avoid "stale analysis" error. The new plan should exclude the retired resource.
        plan2 = generate_recovery_plan(db, lab.case.id)
        db.commit()
        assert not any(i.resource_id == res_id for i in plan2.items)
    finally:
        row = db.get(RecoveryResource, res_id)
        if row is not None:
            db.delete(row)
        crow = db.get(Competency, comp.id)
        if crow is not None:
            db.delete(crow)
        db.commit()


# ---------------------------------------------------------------------------
# 3A-D Illustrative isolation through the advisory pipeline
# ---------------------------------------------------------------------------

def test_ai_pipeline_non_demo_case_gets_no_illustrative_requirements(client, env):
    lab = _lab(env, "P3-IsoDemo")
    lab.run()
    db = env["db"]
    # Ordinary production case (NOT an isolated research demonstration):
    # deriving illustrative requirements or storing illustrative-driven
    # gaps/plans through the advisory pipeline must not happen.
    lab.case.is_illustrative_demo = False
    db.commit()

    r = client.post("/api/analysis/ai/run", json={"case_id": lab.case.id})
    assert r.status_code == 200, r.text
    aid = r.json()["analysis_id"]

    from app.models import CompetencyGap, CompetencyRequirement

    cv = lab.courses["target:P3DSA101:2026"]["cv"]
    derived = (
        db.query(Competency)
        .filter(Competency.code == f"COMP-P3DSA101-{cv.id}")
        .first()
    )
    assert derived is None
    illus_ids = {
        c.id for c in db.query(Competency).filter_by(is_illustrative_demo=True).all()
    }
    leaked = (
        db.query(CompetencyGap)
        .filter(CompetencyGap.analysis_id == aid, CompetencyGap.competency_id.in_(illus_ids))
        .all()
    )
    assert leaked == []
    # No requirement rows were synthesized for this ordinary case either
    # (only administrator-configured requirements may drive Eq.6 here).
    reqs = db.query(CompetencyRequirement).filter_by(course_version_id=cv.id).all()
    assert reqs == []
