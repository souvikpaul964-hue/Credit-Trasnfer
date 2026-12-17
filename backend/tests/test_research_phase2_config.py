"""Research Phase 2: dynamic institutional configuration regressions.

Covers the fail-closed grading gate in credit_metrics (mirroring
eligibility), policy rule-type validation + illustrative-flag persistence +
server version bump, syllabus prerequisite status persistence, recovery
resource defaults, and the assessment self-validation block. All
institutions/programmes/scales here are synthetic test fixtures in the
isolated test DB — never the live database.
"""
from __future__ import annotations

import json
import uuid

import pytest


def _set_grading_scale(payload):
    """Set (payload dict) or delete (None) grading_scale; return restore fn."""
    from app.database import SessionLocal
    from app.models import Setting

    db = SessionLocal()
    try:
        row = db.get(Setting, "grading_scale")
        prev = row.value_json if row is not None else None
        prev_flag = row.is_illustrative_default if row is not None else None
        if payload is None:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(Setting(key="grading_scale", value_json=json.dumps(payload),
                           is_illustrative_default=False))
        else:
            row.value_json = json.dumps(payload)
            row.is_illustrative_default = False
        db.commit()
    finally:
        db.close()

    def _restore():
        db2 = SessionLocal()
        try:
            row = db2.get(Setting, "grading_scale")
            if prev is None:
                if row is not None:
                    db2.delete(row)
            elif row is None:
                db2.add(Setting(key="grading_scale", value_json=prev,
                                is_illustrative_default=prev_flag))
            else:
                row.value_json = prev
                row.is_illustrative_default = prev_flag
            db2.commit()
        finally:
            db2.close()

    return _restore


def test_credit_metrics_verified_credits_require_established_scale(env):
    from app.models import AcademicResultEvidence
    from app.services.credit_metrics import compute_case_credit_metrics

    case = env["make_case"]()
    rec, _ = env["add_version"](
        case, code="P2G01", title="Phase Two Gate", role="source",
        credits=3.0, component_kind="theory", lecture_hours=3, verified=True,
    )
    env["db"].add(AcademicResultEvidence(
        academic_record_id=rec.id, course_code="P2G01", letter_grade="A",
        pass_status="pass", credit_earned=3.0,
    ))
    env["db"].commit()

    restore = _set_grading_scale(None)
    try:
        env["db"].expire_all()
        m = compute_case_credit_metrics(env["db"], case.id)
        assert m["metrics"]["verified_earned_credits"]["value"] == 0.0
        assert m["supporting"]["credits_recorded_scale_unavailable"] == 3.0
        assert m["supporting"]["grading_scale_status"] == "unverified_prototype_scale"

        restore2 = _set_grading_scale({
            "established": True,
            "points": {"O": 10, "A+": 9, "A": 8, "B+": 7, "B": 6, "C": 5, "P": 4, "F": 0},
            "fail_grades": ["F"],
        })
        try:
            env["db"].expire_all()
            m2 = compute_case_credit_metrics(env["db"], case.id)
            assert m2["metrics"]["verified_earned_credits"]["value"] == 3.0
            assert m2["supporting"]["credits_recorded_scale_unavailable"] == 0.0
        finally:
            restore2()
            restore()
    except Exception:
        restore()
        raise


def test_policy_unknown_rule_type_rejected_and_patch_persists(client):
    bad = client.post("/api/policies", json={
        "rule_code": f"P2-BAD-{uuid.uuid4().hex[:6]}", "name": "Bad",
        "rule_type": "made_up_type", "config": {}, "version": "1",
    })
    assert bad.status_code == 400, bad.text

    code = f"P2-TEST-{uuid.uuid4().hex[:6]}"
    created = client.post("/api/policies", json={
        "rule_code": code, "name": "Synthetic min grade",
        "rule_type": "min_grade", "config": {"min_grade": "P"},
        "version": "1", "mandatory": True, "enabled": True,
    })
    assert created.status_code == 201, created.text
    rule = created.json()
    try:
        patched = client.patch(f"/api/policies/{rule['id']}", json={
            "rule_code": code, "name": "Synthetic min grade (revised)",
            "rule_type": "min_grade", "config": {"min_grade": "C"},
            "version": "1", "mandatory": True, "enabled": True,
            "is_illustrative_demo": True,
        })
        assert patched.status_code == 200, patched.text
        body = patched.json()
        assert body["is_illustrative_demo"] is True
        # Substantive change under the same client version -> server bump.
        assert body["version"] == "2"
    finally:
        client.delete(f"/api/policies/{rule['id']}")


def test_prerequisite_status_persists_on_syllabus_course(client, env):
    from app.models import SyllabusCourse, SyllabusDocument
    from tests.conftest import register_env_cleanup

    db = env["db"]
    tag = uuid.uuid4().hex[:8]
    off_s, _off_t = env["add_curriculum_pair"](f"P2S{tag[:4]}", f"P2T{tag[:4]}")
    doc = SyllabusDocument(
        file_path=f"p2/{tag}.pdf", file_name=f"p2-{tag}.pdf",
        sha256=uuid.uuid4().hex * 2, year=2099, authority_class="probe",
        curriculum_version_id=off_s.curriculum_version_id, status="imported",
    )
    db.add(doc)
    db.flush()
    course = SyllabusCourse(
        syllabus_document_id=doc.id, curriculum_version_id=off_s.curriculum_version_id,
        course_code=f"P2PR{tag[:4]}",
        course_name="Phase Two Prerequisites", authority_class="probe",
    )
    db.add(course)
    db.commit()
    register_env_cleanup(env, syllabus_document_ids=[doc.id])
    try:
        r = client.patch(f"/api/syllabus/courses/{course.id}/prerequisites", json={
            "prerequisites_text": "", "prerequisite_status": "confirmed_none",
        })
        assert r.status_code == 200, r.text
        detail = client.get(f"/api/syllabus/courses/{course.id}").json()
        assert detail["prerequisite_status"] == "confirmed_none"

        r = client.patch(f"/api/syllabus/courses/{course.id}/prerequisites", json={
            "prerequisites_text": "", "prerequisite_status": "listed",
        })
        assert r.status_code == 400, r.text

        r = client.patch(f"/api/syllabus/courses/{course.id}/prerequisites", json={
            "prerequisites_text": "Some documented prerequisite",
            "prerequisite_status": "unknown",
        })
        assert r.status_code == 400, r.text

        r = client.patch(f"/api/syllabus/courses/{course.id}/prerequisites", json={
            "prerequisites_text": "Prior synthetic course P2PR1001",
            "prerequisite_status": "listed",
        })
        assert r.status_code == 200, r.text
        detail = client.get(f"/api/syllabus/courses/{course.id}").json()
        assert detail["prerequisite_status"] == "listed"
        assert detail["prerequisites_text"] == "Prior synthetic course P2PR1001"
    finally:
        db.expire_all()
        db.delete(db.get(SyllabusDocument, doc.id))  # cascades to the course
        db.commit()


def test_recovery_resource_defaults_to_production(client, env):
    from app.models import RecoveryResource

    code = f"P2RES-{uuid.uuid4().hex[:6]}"
    r = client.post("/api/recovery/resources", json={
        "code": code, "title": "Synthetic Phase 2 bridge module",
        "activity_type": "bridge_module",
    })
    assert r.status_code == 201, r.text
    assert r.json()["is_illustrative_demo"] is False
    db = env["db"]
    row = db.query(RecoveryResource).filter_by(code=code).first()
    assert row is not None
    db.delete(row)
    db.commit()


def test_student_cannot_self_validate_assessment(client, env):
    from app.models import Competency
    from tests.test_student_eligibility import _as, _login, _mini_case

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    comp = Competency(code=f"P2C-{uuid.uuid4().hex[:6]}", name="Synthetic competency")
    db.add(comp)
    db.commit()
    try:
        _as(client, _login(client, stu["username"], pw))
        r = client.post("/api/competencies/assessments", json={
            "case_id": case.id, "competency_id": comp.id,
            "assessment_type": "practical", "demonstrated_proficiency": 3.0,
            "validation_outcome": "sufficient",
        })
        assert r.status_code == 201, r.text
        # Student-submitted evidence is downgraded to pending — never
        # self-authorized as sufficient.
        assert r.json()["validation_outcome"] == "pending"
    finally:
        db.delete(comp)
        db.commit()


def test_ocr_ladder_derives_from_single_grading_source():
    from app.services.grading_policy import PROTOTYPE_POINTS
    from app.services.marksheet_ocr import GRADE_LETTERS, POINT_TO_LETTER

    assert GRADE_LETTERS == {g for g in PROTOTYPE_POINTS if "(" not in g}
    assert POINT_TO_LETTER[10] == "O"
    assert POINT_TO_LETTER[0] == "F"
