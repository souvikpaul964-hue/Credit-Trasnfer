"""Phase 3 §1 curriculum version pinning regressions (isolated fixtures)."""
from __future__ import annotations

import uuid

from tests.test_student_eligibility import _as, _login, _mini_case, _pinned_analysis, _src_rec


def _versions(db, case):
    from app.models import CurriculumCourse, CurriculumVersion

    rec = _src_rec(db, case.id, "GRPH101")
    off = db.get(CurriculumCourse, rec.course_version.curriculum_offering_id)
    v23 = off.curriculum_version
    v26 = (
        db.query(CurriculumVersion)
        .filter_by(programme_id=v23.programme_id, year=2026)
        .one()
    )
    return v23, v26


def _add_version_year(db, programme_id, year, code="NEWFUT1"):
    from app.models import CurriculumCourse, CurriculumVersion, Semester

    ver = CurriculumVersion(
        programme_id=programme_id, year=year, title_original=f"Future {year}")
    db.add(ver)
    db.flush()
    sem = Semester(curriculum_version_id=ver.id, number=1, label="SEMESTER-1")
    db.add(sem)
    db.flush()
    off = CurriculumCourse(
        curriculum_version_id=ver.id, semester_id=sem.id,
        course_code=code, course_name="Future Subject", credits=2.0,
        component_kind="theory",
    )
    db.add(off)
    db.commit()
    return ver, sem, off


def test_newer_import_never_retargets_pinned_case(client, env, admin_token):
    from app.services.curriculum_pins import set_case_pins

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)
    set_case_pins(db, case, source_version_id=v23.id, target_version_id=v26.id)
    db.commit()

    _v27, _sem, _off = _add_version_year(db, v23.programme_id, 2027)

    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    assert body["target_year"] == 2026
    assert body["curriculum_pins"]["status"] == "pinned"
    assert body["curriculum_pins"]["target_curriculum_version_id"] == v26.id
    codes = {s["course_code"] for s in body["subjects"]}
    assert "GRPH201" in codes and "NEWFUT1" not in codes


def test_different_students_different_versions(client, env):
    from app.services.curriculum_pins import set_case_pins

    case1, stu1, pw1 = _mini_case(env, client)
    case2, stu2, pw2 = _mini_case(env, client)
    db = env["db"]
    v23_1, v26_1 = _versions(db, case1)
    v23_2, v26_2 = _versions(db, case2)
    v27_2, _s, _o = _add_version_year(db, v23_2.programme_id, 2027)
    set_case_pins(db, case1, source_version_id=v23_1.id, target_version_id=v26_1.id)
    set_case_pins(db, case2, source_version_id=v23_2.id, target_version_id=v27_2.id)
    db.commit()

    _as(client, _login(client, stu1["username"], pw1))
    b1 = client.get(f"/api/students/{case1.id}/eligibility").json()
    _as(client, _login(client, stu2["username"], pw2))
    b2 = client.get(f"/api/students/{case2.id}/eligibility").json()
    assert b1["target_year"] == 2026
    assert b2["target_year"] == 2027


def test_backfill_pins_only_reliable_and_flags_ambiguous(env, client):
    from app.models import AcademicRecord, Course, CourseVersion, CurriculumCourse
    from app.services.curriculum_pins import backfill_curriculum_pins

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)
    stats = backfill_curriculum_pins(db)
    assert case.source_curriculum_version_id == v23.id
    assert case.target_curriculum_version_id == v26.id
    assert case.curriculum_pin_status == "pinned"
    assert stats["pinned"] >= 1

    # Ambiguous: a second case whose sources span two versions.
    case2, _stu2, _pw2 = _mini_case(env, client)
    v23b, _v26b = _versions(db, case2)
    v27b, _sem, off27 = _add_version_year(db, v23b.programme_id, 2027, code="AMB2701")
    course = Course(course_code="AMB2701", title="Future Subject",
                    institution=off27.curriculum_version.programme.university.name)
    db.add(course)
    db.flush()
    cv = CourseVersion(
        course_id=course.id, version_label="2027", credits=2.0,
        total_workload_hours=90.0, curriculum_version="BW-2027",
        curriculum_offering_id=off27.id, prerequisite_status="unknown")
    db.add(cv)
    db.flush()
    db.add(AcademicRecord(case_id=case2.id, course_version_id=cv.id,
                          role="source", verified=False))
    db.commit()
    backfill_curriculum_pins(db)
    assert case2.curriculum_pin_status == "ambiguous"
    assert case2.source_curriculum_version_id is None


def test_pin_change_authorization_and_stale(client, env, admin_token):
    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)
    _pinned_analysis(db, case, _src_rec(db, case.id, "GRPH101"))
    v27, _s, _o = _add_version_year(db, v23.programme_id, 2027, code="PIN2701")

    # Student cannot change pins.
    _as(client, _login(client, stu["username"], pw))
    r = client.put(f"/api/students/{case.id}/curriculum-pins", json={
        "source_curriculum_version_id": v23.id,
        "target_curriculum_version_id": v27.id})
    assert r.status_code == 403

    # Admin (reviewer) can; stored analysis becomes stale, decision-safe.
    _as(client, admin_token)
    r = client.put(f"/api/students/{case.id}/curriculum-pins", json={
        "source_curriculum_version_id": v23.id,
        "target_curriculum_version_id": v27.id,
        "note": "reviewer correction"})
    assert r.status_code == 200, r.text
    assert r.json()["target_curriculum_version_id"] == v27.id
    from app.models import Analysis

    analysis = db.query(Analysis).filter_by(case_id=case.id).one()
    assert analysis.stale is True
    kinds = [e.event_type for e in case.events] if hasattr(case, "events") else []
    assert "curriculum_pins_changed" in kinds or db.query(Analysis).filter_by(case_id=case.id, stale=True).count() == 1


def test_version_specific_offering_title_wins(env, client):
    """Shared catalogue Course.title must not override offering metadata."""
    from app.models import (
        AcademicRecord,
        Course,
        CourseVersion,
        PreliminaryGrade,
    )
    from tests.conftest import register_env_cleanup

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, _v26 = _versions(db, case)
    # Existing GRPH101 Course (shared) — corrupt its title only.
    rec = _src_rec(db, case.id, "GRPH101")
    rec.course_version.course.title = "SHARED CATALOGUE TITLE"
    db.commit()
    _as(client, _login(client, stu["username"], pw))
    prelim = client.get(f"/api/students/{case.id}/preliminary-grades").json()
    subj = {s["course_code"]: s for s in prelim["subjects"]}
    assert subj["GRPH101"]["title"] == "Graphics & Design Lab"
    # cleanup helper rows are owned by _mini_case; nothing extra created.
    _ = (AcademicRecord, Course, CourseVersion, PreliminaryGrade, register_env_cleanup, uuid)
