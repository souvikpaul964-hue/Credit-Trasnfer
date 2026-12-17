"""Phase 4 comprehensive validation scenarios (synthetic, isolated).

Covers gaps not already pinned by earlier suites: theory/practical gate
parity, conflicting grade precedence, incomplete/moved semesters,
repeated-attempt credit dedupe, grading-config invalidation, semantic
method authoritative staleness, Eq.1-7 production trace, and a full
guest->registration->case->marksheet->submit->verify->analysis workflow.
"""
from __future__ import annotations

import json
import uuid

import pytest

from tests.test_phase3_pins import _versions
from tests.test_student_eligibility import _as, _login, _mini_case, _pinned_analysis, _src_rec


def test_theory_practical_gate_in_ephemeral_matcher(env):
    from app.models import CurriculumCourse
    from app.services.ephemeral_matching import match_targets

    db = env["db"]
    case = env["make_case"]()

    def _side(code, title, kind):
        rec, cv = env["add_version"](
            case, code=code, title=title, role="source", credits=3.0,
            component_kind=kind, verified=True)
        off = db.get(CurriculumCourse, cv.curriculum_offering_id)
        return rec, cv, off

    _r1, cv_theory, off_theory = _side("TH101", "Optics", "theory")
    _r2, cv_lab, off_lab = _side("LB101", "Optics Lab", "lab")
    _r3, cv_lab_t, off_lab_t = _side("LB201", "Optics Lab", "lab")
    db.commit()

    def _src(cv, off):
        return {"offering": off, "offering_id": off.id, "code": off.course_code,
                "title": off.course_name, "credits": 3.0, "semester": 1, "cv": cv}

    # Theory source must NOT match lab target (same-ish title).
    out = match_targets(
        db, sources=[_src(cv_theory, off_theory)], target_offerings=[off_lab_t],
        target_cv_by_offering={off_lab_t.id: cv_lab_t})
    assert out[0]["src"] is None
    # Lab source matches lab target exactly.
    out2 = match_targets(
        db, sources=[_src(cv_lab, off_lab)], target_offerings=[off_lab_t],
        target_cv_by_offering={off_lab_t.id: cv_lab_t})
    assert out2[0]["src"] is not None and out2[0]["matched_by"] == "exact_title"


def test_conflicting_grades_verified_evidence_wins(client, env):
    from app.models import AcademicResultEvidence

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    _as(client, _login(client, stu["username"], pw))
    # Student tap says F (preliminary), verified evidence says A.
    r = client.put(f"/api/students/{case.id}/preliminary-grades", json={
        "grades": [{"course_code": "GRPH101", "grade": "F"}]})
    assert r.status_code == 200, r.text
    rec = _src_rec(db, case.id, "GRPH101")
    rec.verified = True
    db.add(AcademicResultEvidence(
        academic_record_id=rec.id, course_code="GRPH101", letter_grade="A",
        pass_status="pass", credit_earned=2.0, verification_state="human_reviewed"))
    db.commit()

    body = client.get(f"/api/students/{case.id}/eligibility").json()
    grph = {s["course_code"]: s for s in body["subjects"]}["GRPH201"]
    assert grph["source_grade"] == "A"
    assert grph["grade_source"] == "verified_evidence"
    assert grph["category"] == "direct_transfer"
    # Phase 2: verified earned credits require an established scale.
    assert body["totals"]["credits_earned_verified"] == 0
    assert body["totals"]["credits_recorded_scale_unavailable"] == 2.0

    import json as _json

    from app.database import SessionLocal as _SL
    from app.models import Setting as _Setting

    _db = _SL()
    _row = _db.get(_Setting, "grading_scale")
    _prev = _row.value_json if _row is not None else None
    _prev_flag = _row.is_illustrative_default if _row is not None else None
    _payload = {
        "established": True,
        "points": {"O": 10, "A+": 9, "A": 8, "B+": 7, "B": 6, "C": 5, "P": 4, "F": 0},
        "fail_grades": ["F"],
    }
    if _row is None:
        _db.add(_Setting(key="grading_scale", value_json=_json.dumps(_payload), is_illustrative_default=False))
    else:
        _row.value_json = _json.dumps(_payload)
        _row.is_illustrative_default = False
    _db.commit()
    _db.close()
    try:
        body = client.get(f"/api/students/{case.id}/eligibility").json()
        assert body["totals"]["credits_earned_verified"] == 2.0
    finally:
        _db = _SL()
        try:
            _row = _db.get(_Setting, "grading_scale")
            if _prev is None:
                if _row is not None:
                    _db.delete(_row)
            else:
                _row.value_json = _prev
                _row.is_illustrative_default = _prev_flag
            _db.commit()
        finally:
            _db.close()


def test_incomplete_semester_and_moved_course(client, env):
    from app.models import (
        AcademicRecord,
        Course,
        CourseVersion,
        CurriculumCourse,
        PreliminaryGrade,
        Semester,
    )
    from tests.conftest import register_env_cleanup

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)
    # Sem2 source (incomplete: record exists, no grade) + moved target course.
    sem23_2 = Semester(curriculum_version_id=v23.id, number=2, label="SEMESTER-2")
    sem26_2 = Semester(curriculum_version_id=v26.id, number=2, label="SEMESTER-2")
    db.add_all([sem23_2, sem26_2])
    db.flush()
    off_src = CurriculumCourse(
        curriculum_version_id=v23.id, semester_id=sem23_2.id,
        course_code="HIST201", course_name="World History", credits=3.0,
        component_kind="theory")
    off_tgt = CurriculumCourse(
        curriculum_version_id=v26.id, semester_id=sem26_2.id,
        course_code="HIST301", course_name="World History", credits=3.0,
        component_kind="theory")
    db.add_all([off_src, off_tgt])
    db.flush()
    course = Course(course_code="HIST201", title="World History",
                    institution=off_src.curriculum_version.programme.university.name)
    db.add(course)
    db.flush()
    cv = CourseVersion(
        course_id=course.id, version_label="2023", credits=3.0,
        total_workload_hours=90.0, curriculum_version="BW-2023",
        curriculum_offering_id=off_src.id, prerequisite_status="unknown")
    db.add(cv)
    db.flush()
    db.add(AcademicRecord(case_id=case.id, course_version_id=cv.id,
                          role="source", verified=False))
    db.commit()
    register_env_cleanup(
        env, course_ids=[course.id], version_ids=[cv.id],
        offering_ids=[off_src.id, off_tgt.id],
        semester_ids=[sem23_2.id, sem26_2.id])
    _ = PreliminaryGrade  # no grade rows: incomplete by construction

    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    assert body["completed_semester"] == 2
    hist = {s["course_code"]: s for s in body["subjects"]}["HIST301"]
    assert hist["category"] == "insufficient_evidence"
    assert hist["canonical_status"] == "insufficient_evidence"


def test_repeated_attempt_credits_counted_once(client, env):
    # The (case, course_version, role) unique constraint makes a duplicate
    # attempt record impossible; the service-level dedupe is defense in
    # depth for any legacy/imported rows. Baseline earned stays 12.
    from app.models import AcademicRecord, PreliminaryGrade
    from sqlalchemy.exc import IntegrityError

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    rec1 = _src_rec(db, case.id, "GRPH101")
    rec2 = AcademicRecord(case_id=case.id, course_version_id=rec1.course_version_id,
                          role="source", verified=False)
    db.add(rec2)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()

    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    # Baseline mini passes: GRPH101(2)+COMM101(3)+MATH101(4)+WRIT101(3)=12.
    assert body["totals"]["credits_earned_preliminary"] == 12.0
    _ = PreliminaryGrade


def test_grading_config_change_invalidates_stored_analysis(client, env):
    from app.models import Setting

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    _pinned_analysis(db, case, _src_rec(db, case.id, "GRPH101"))
    _as(client, _login(client, stu["username"], pw))
    ok = client.get(f"/api/students/{case.id}/eligibility").json()
    assert ok["analysis_summary"]["available"] is True

    row = db.get(Setting, "grading_scale")
    orig_value, orig_flag = row.value_json, row.is_illustrative_default
    row.value_json = json.dumps({"established": True, "points": {"A": 8},
                                  "fail_grades": ["F"]})
    row.is_illustrative_default = False
    db.commit()
    try:
        body = client.get(f"/api/students/{case.id}/eligibility").json()
        assert body["analysis_summary"]["available"] is False
        assert (
            "input_fingerprint_changed" in body["analysis_summary"]["reasons"]
            or "settings_changed" in body["analysis_summary"]["reasons"]
        )
    finally:
        row.value_json = orig_value
        row.is_illustrative_default = orig_flag
        db.commit()


def test_semantic_method_authoritative_staleness(env, client):
    from app.models import Analysis
    from app.services.analysis_state import stored_analysis_validity

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    analysis, _pair = _pinned_analysis(db, case, _src_rec(db, case.id, "GRPH101"))
    analysis.active_semantic_method = "sentence-transformers"
    db.commit()
    v = stored_analysis_validity(
        db, case, analysis,
        current_semantic_method="lexical_baseline",
        current_semantic_authoritative=True,
    )
    assert not v["valid"]
    assert "semantic_method_changed" in v["reasons"]


def test_eq_trace_in_production_analysis(env):
    """Eq.1/2/3/5 blobs + Eq.6/7 gaps are produced by the real pipeline."""
    from app.models import (
        AcademicResultEvidence,
        Competency,
        CompetencyAssessment,
        CompetencyGap,
        CompetencyRequirement,
    )
    from app.services.analysis_service import run_analysis
    from tests.test_pairing_service import _adjudicate_all

    db = env["db"]
    case = env["make_case"]()
    src_rec, src_cv = env["add_version"](
        case, code="TRC101", title="Trace Course", role="source",
        verified=True, with_outcome=True, bloom=3, workload=90.0,
        description="core trace content", syllabus="core trace content")
    db.add(AcademicResultEvidence(
        academic_record_id=src_rec.id, course_code="TRC101", letter_grade="A",
        pass_status="pass", credit_earned=3.0))
    tgt_rec, tgt_cv = env["add_version"](
        case, code="TRC201", title="Trace Course", role="target",
        with_outcome=True, bloom=3, workload=45.0,
        description="core trace content", syllabus="core trace content",
        prereq_status="confirmed_none")
    code = f"P4-{uuid.uuid4().hex[:6]}"
    comp = Competency(code=code, name="Trace Competency")
    db.add(comp)
    db.flush()
    req = CompetencyRequirement(
        course_version_id=tgt_cv.id, competency_id=comp.id,
        required_level=4, criticality=5, urgency=5)
    db.add(req)
    db.flush()
    db.add(CompetencyAssessment(
        case_id=case.id, competency_id=comp.id, demonstrated_proficiency=1,
        assessment_type="theoretical", validation_outcome="sufficient"))
    db.commit()
    try:
        analysis = run_analysis(db, case.id)
        _adjudicate_all(db, analysis)
        db.expire_all()
        pair = analysis.pairs[0]
        work = json.loads(pair.workload_json)
        sem = json.loads(pair.semantic_json)
        cov = json.loads(pair.coverage_json)
        eq5 = json.loads(pair.equivalence_json)
        assert work["status"] == "ok" and work["value"] == 0.5  # Eq.1 90h->45h
        assert sem["method"] in ("lexical_baseline", "sentence-transformers")
        assert cov["status"] == "ok" and cov["equation3"]["value"] == 1.0  # Eq.3
        assert cov["equation4"]["value"] == 0.0  # Eq.4 = 1 - Eq.3
        assert "equation5" in eq5  # Eq.5 pack stored (status may abstain on S_pre)
        gaps = db.query(CompetencyGap).filter_by(case_id=case.id).all()
        assert gaps and gaps[0].raw_gap == 3.0  # Eq.6: 4 required - 1 demonstrated
        assert gaps[0].priority_score is not None and gaps[0].priority_score > 0  # Eq.7
    finally:
        db.query(CompetencyAssessment).filter_by(case_id=case.id).delete()
        db.query(CompetencyGap).filter_by(case_id=case.id).delete()
        db.commit()
        db.delete(req)
        db.commit()
        db.delete(comp)
        db.commit()


def test_e2e_guest_to_blocked_decision_workflow(client, env, admin_token):
    """Guest -> register -> case(pins) -> attach -> marksheet draft -> submit
    -> verify -> eligibility -> analysis -> decision blocked (no policy)."""
    import pymupdf

    from app.models import StudentCase

    case0, _stu0, _pw0 = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case0)
    sem1_23 = [s for s in v23.semesters if s.number == 1][0]
    sem1_26 = [s for s in v26.semesters if s.number == 1][0]

    # 1) Guest preview (no auth header).
    client.headers.pop("Authorization", None)
    r = client.post("/api/public/curriculum/guest-assessment", json={
        "source_version_id": v23.id, "target_version_id": v26.id,
        "completed_semester": 1,
        "grades": [{"course_code": "GRPH101", "grade": "A"}]})
    assert r.status_code == 200, r.text
    assert r.json()["indicative"] is True

    # 2) Public registration (role forced student) + login.
    tag = uuid.uuid4().hex[:8]
    r = client.post("/api/auth/register", json={
        "username": f"e2e_{tag}", "password": f"pw-{tag}-long",
        "full_name": "E2E Student"})
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    _as(client, token)

    # 3) Case creation with explicit pins.
    r = client.post("/api/students", json={
        "case_code": f"E2E-{tag}", "name_or_alias": "E2E Student",
        "previous_institution": "Old Uni", "target_institution": "New Uni",
        "programme": "B.Tech CSE DS",
        "source_curriculum_version_id": v23.id,
        "target_curriculum_version_id": v26.id,
        "status": "draft"})
    assert r.status_code == 201, r.text
    case_id = r.json()["id"]
    # Guided-experience governance: a student's own curriculum selection is
    # PROPOSED for preliminary assessment — formal pinning remains a
    # reviewer action (students must never self-pin reviewer authority).
    assert r.json()["curriculum_pin_status"] == "proposed"

    # 4) Attach source + target semesters (target CVs first: attach needs
    # a CourseVersion per offering, as in real imported curricula).
    from tests.test_student_eligibility import _target_cv

    for _code, _title, _cr in (
        ("GRPH201", "Graphics and Design Lab", 2),
        ("COMM201", "Effective Communication and Soft Skills", 3),
        ("CALC201", "Calculus", 3),
        ("NEW101", "Understanding Harmony", 2),
        ("WRIT201", "Technical Writing", 3),
    ):
        _target_cv(db, case0, _code, _title, credits=_cr)
    r = client.post("/api/records/attach-semester", json={
        "case_id": case_id, "semester_id": sem1_23.id, "role": "source"})
    assert r.status_code == 200 and r.json()["attached"] >= 1, r.text
    r = client.post("/api/records/attach-semester", json={
        "case_id": case_id, "semester_id": sem1_26.id, "role": "target"})
    assert r.status_code == 200, r.text

    # 5) Marksheet upload (text PDF) + OCR/text draft extraction.
    doc = pymupdf.open()
    doc.new_page().insert_text((100, 150), "GRPH101 Graphics Design Lab A (8) 2")
    up = client.post(f"/api/cases/{case_id}/documents", files={
        "file": ("marks.pdf", doc.tobytes(), "application/pdf")},
        data={"doc_type": "marksheet"})
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    r = client.post(f"/api/students/{case_id}/marksheet-drafts/{doc_id}")
    assert r.status_code == 200, r.text
    assert "GRPH101" in r.json()["saved"]

    # 6) Tap remaining grades + submit.
    r = client.put(f"/api/students/{case_id}/preliminary-grades", json={"grades": [
        {"course_code": "COMM101", "grade": "B"},
        {"course_code": "MATH101", "grade": "A"},
        {"course_code": "WRIT101", "grade": "B"}]})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/students/{case_id}/submit", json={"notes": "ready"})
    assert r.status_code == 200 and r.json()["status"] == "submitted", r.text

    # 7) Reviewer verifies preliminary grades -> human_reviewed evidence.
    _as(client, admin_token)
    v = client.post(f"/api/students/{case_id}/preliminary-grades/verify", json={})
    assert v.status_code == 200 and "GRPH101" in v.json()["verified"], v.text

    # 8) Student dashboard agrees (verified tier, direct transfer).
    _as(client, token)
    body = client.get(f"/api/students/{case_id}/eligibility").json()
    grph = {s["course_code"]: s for s in body["subjects"]}["GRPH201"]
    assert grph["grade_source"] == "verified_evidence"
    assert grph["category"] == "direct_transfer"
    assert body["curriculum_pins"]["status"] == "proposed"

    # 9) Review packet + analysis run (reviewer surface).
    _as(client, admin_token)
    pkt = client.get(f"/api/students/{case_id}/review-packet")
    assert pkt.status_code == 200, pkt.text
    r = client.post("/api/analysis/run", json={"case_id": case_id})
    assert r.status_code == 201, r.text

    # 10) No institutional policy configured for this programme -> the
    # mandatory-policy gate blocks publication (never an implicit pass).
    from tests.test_phase3_decision import _approve, _setup_users, _assign_case

    users = _setup_users(client, admin_token)
    _assign_case(case_id, users["student"]["id"], users["faculty"]["id"])
    _as(client, users["approver"]["token"])
    r = _approve(client, case_id)
    assert r.status_code == 409, r.text
    codes = {b.get("code") for b in r.json()["detail"]["blocks"]}
    assert "policy_not_eligible" in codes
    db.expire_all()
    assert db.get(StudentCase, case_id) is not None
