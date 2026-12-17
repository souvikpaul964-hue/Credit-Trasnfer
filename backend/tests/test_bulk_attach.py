"""Bulk semester attachment: duplicate protection + data-safety tests.

Covers: empty semester attach, partial duplicates, duplicate submission,
source vs target roles, unchanged grades/evidence/verification, unlinked
offerings, and request validation.
"""
from __future__ import annotations

import uuid

import pytest


def _build_semester(n_linked: int = 3, n_unlinked: int = 0):
    """Create University -> Programme -> CurriculumVersion -> Semester.

    Returns (semester_id, [course_version_ids]) with n_linked offerings each
    linked to a fresh CourseVersion, plus n_unlinked offerings without one.
    All names are uuid-suffixed so the session-scoped test DB stays isolated.
    """
    from app.database import SessionLocal
    from app.models import (
        Course,
        CourseVersion,
        CurriculumCourse,
        CurriculumVersion,
        Programme,
        Semester,
        University,
    )

    tag = uuid.uuid4().hex[:8]
    db = SessionLocal()
    try:
        uni = University(name=f"Bulk Test Uni {tag}")
        prog = Programme(university=uni, track_code=f"BT-{tag}", name="B.Tech CS")
        cv = CurriculumVersion(programme=prog, year=2026, title_original=f"Bulk {tag}")
        sem = Semester(curriculum_version=cv, number=3, label="SEMESTER-III")
        db.add_all([uni, prog, cv, sem])
        db.flush()

        version_ids = []
        for i in range(n_linked):
            off = CurriculumCourse(
                curriculum_version_id=cv.id,
                semester_id=sem.id,
                course_code=f"BT{tag}{i}",
                course_name=f"Bulk Course {i}",
                credits=3.0,
            )
            db.add(off)
            db.flush()
            course = Course(
                course_code=f"BT{tag}{i}",
                title=f"Bulk Course {i}",
                institution=f"Bulk Test Uni {tag}",
            )
            db.add(course)
            db.flush()
            ver = CourseVersion(
                course=course,
                version_label="v1",
                credits=3.0,
                total_workload_hours=45.0,
                curriculum_offering_id=off.id,
            )
            db.add(ver)
            db.flush()
            version_ids.append(ver.id)
        for i in range(n_unlinked):
            db.add(
                CurriculumCourse(
                    curriculum_version_id=cv.id,
                    semester_id=sem.id,
                    course_code=f"BT{tag}x{i}",
                    course_name=f"Unlinked {i}",
                    credits=0.0,
                )
            )
        db.commit()
        return sem.id, version_ids
    finally:
        db.close()


@pytest.fixture()
def build():
    """Build-semester factory that removes every created row on teardown.

    The test DB is session-scoped and shared with exact-count tests
    (curriculum import, student gaps) — created curriculum/records must not
    leak past this test file.
    """
    created: list[tuple[int, list[int]]] = []

    def _build(n_linked: int = 3, n_unlinked: int = 0):
        sem_id, version_ids = _build_semester(n_linked, n_unlinked)
        created.append((sem_id, version_ids))
        return sem_id, version_ids

    yield _build

    from app.database import SessionLocal
    from app.models import (
        AcademicRecord,
        AcademicResultEvidence,
        Course,
        CourseVersion,
        CurriculumCourse,
        CurriculumVersion,
        Programme,
        Semester,
        University,
    )

    db = SessionLocal()
    try:
        for sem_id, version_ids in created:
            if version_ids:
                recs = (
                    db.query(AcademicRecord)
                    .filter(AcademicRecord.course_version_id.in_(version_ids))
                    .all()
                )
                rec_ids = [r.id for r in recs]
                if rec_ids:
                    db.query(AcademicResultEvidence).filter(
                        AcademicResultEvidence.academic_record_id.in_(rec_ids)
                    ).delete(synchronize_session=False)
                for r in recs:
                    db.delete(r)
                vers = (
                    db.query(CourseVersion)
                    .filter(CourseVersion.id.in_(version_ids))
                    .all()
                )
                course_ids = [v.course_id for v in vers]
                for v in vers:
                    db.delete(v)
                if course_ids:
                    db.query(Course).filter(Course.id.in_(course_ids)).delete(
                        synchronize_session=False
                    )
            sem = db.get(Semester, sem_id)
            cv_id = sem.curriculum_version_id if sem else None
            db.query(CurriculumCourse).filter(
                CurriculumCourse.semester_id == sem_id
            ).delete(synchronize_session=False)
            if sem:
                db.delete(sem)
            if cv_id:
                cv = db.get(CurriculumVersion, cv_id)
                prog_id = cv.programme_id if cv else None
                if cv:
                    db.delete(cv)
                if prog_id:
                    prog = db.get(Programme, prog_id)
                    uni_id = prog.university_id if prog else None
                    if prog:
                        db.delete(prog)
                    if uni_id:
                        uni = db.get(University, uni_id)
                        if uni:
                            db.delete(uni)
        db.commit()
    finally:
        db.close()


def _first_case_id(client) -> int:
    cases = client.get("/api/students").json()
    return cases[0]["id"]


def _records_for(case_id: int, client) -> list[dict]:
    return client.get("/api/records", params={"case_id": case_id}).json()


def test_attach_empty_semester_creates_all(client, build):
    sem_id, version_ids = build(3)
    case_id = _first_case_id(client)
    before = {r["id"] for r in _records_for(case_id, client)}

    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "source"},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["attached"] == 3 and out["existed"] == 0 and out["failed"] == 0
    assert out["total"] == 3
    assert "Semester 3" in out["semester"]

    after = _records_for(case_id, client)
    new_rows = [x for x in after if x["id"] not in before]
    assert len(new_rows) == 3
    assert {x["course_version_id"] for x in new_rows} == set(version_ids)
    # Data safety: new records are unverified source claims, nothing else.
    assert all(x["role"] == "source" and x["verified"] is False for x in after if x["id"] not in before)


def test_attach_partial_duplicates_and_duplicate_submission(client, build):
    sem_id, version_ids = build(3)
    case_id = _first_case_id(client)

    # One course already attached manually.
    pre = client.post(
        "/api/records",
        json={
            "case_id": case_id,
            "course_version_id": version_ids[0],
            "role": "source",
            "verified": True,
        },
    )
    assert pre.status_code == 201, pre.text
    pre_id = pre.json()["id"]

    r1 = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "source"},
    )
    assert r1.status_code == 200
    out1 = r1.json()
    assert out1["attached"] == 2 and out1["existed"] == 1 and out1["failed"] == 0

    # Duplicate submission: everything already exists -> nothing changes.
    r2 = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "source"},
    )
    assert r2.status_code == 200
    out2 = r2.json()
    assert out2["attached"] == 0 and out2["existed"] == 3 and out2["failed"] == 0

    rows = _records_for(case_id, client)
    assert len([x for x in rows if x["course_version_id"] in set(version_ids)]) == 3
    # Pre-existing record untouched (verified flag not overwritten).
    assert next(x for x in rows if x["id"] == pre_id)["verified"] is True


def test_attach_source_and_target_roles_separately(client, build):
    sem_id, version_ids = build(2)
    case_id = _first_case_id(client)

    r_src = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "source"},
    )
    assert r_src.status_code == 200 and r_src.json()["attached"] == 2

    r_tgt = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "target"},
    )
    assert r_tgt.status_code == 200 and r_tgt.json()["attached"] == 2

    rows = [x for x in _records_for(case_id, client) if x["course_version_id"] in set(version_ids)]
    assert len(rows) == 4
    assert len([x for x in rows if x["role"] == "source"]) == 2
    assert len([x for x in rows if x["role"] == "target"]) == 2
    # Unique (case, course_version, role) preserved — no duplicates.
    keys = [(x["course_version_id"], x["role"]) for x in rows]
    assert len(keys) == len(set(keys))


def test_existing_grades_evidence_verification_unchanged(client, build):
    sem_id, version_ids = build(2)
    case_id = _first_case_id(client)

    # Pre-existing VERIFIED record with grade evidence on version 0.
    pre = client.post(
        "/api/records",
        json={
            "case_id": case_id,
            "course_version_id": version_ids[0],
            "role": "source",
            "verified": True,
            "verification_note": "transcript checked manually",
        },
    )
    assert pre.status_code == 201
    pre_id = pre.json()["id"]

    from app.database import SessionLocal
    from app.models import AcademicRecord, AcademicResultEvidence, CourseVersion

    db = SessionLocal()
    try:
        ev = AcademicResultEvidence(
            academic_record_id=pre_id,
            course_code="PRE101",
            letter_grade="A",
            credit_earned=3.0,
            pass_status="pass",
            source_filename="marksheet_2023_sem1.pdf",
            source_page=1,
        )
        db.add(ev)
        # Snapshot grades on the course versions.
        grades_before = {
            vid: db.get(CourseVersion, vid).grade for vid in version_ids
        }
        db.commit()

        snapshot = {
            (x["id"], x["verified"], x.get("verification_note"))
            for x in _records_for(case_id, client)
        }
        evidence_before = db.query(AcademicResultEvidence).count()
    finally:
        db.close()

    # Bulk attach (both already-existing and new records involved).
    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "source"},
    )
    assert r.status_code == 200
    out = r.json()
    assert out["attached"] == 1 and out["existed"] == 1

    db = SessionLocal()
    try:
        # Existing record untouched: verified flag, note, evidence row intact.
        pre_row = db.get(AcademicRecord, pre_id)
        assert pre_row.verified is True
        assert pre_row.verification_note == "transcript checked manually"
        assert pre_row.evidence is not None
        assert pre_row.evidence.letter_grade == "A"
        assert pre_row.evidence.pass_status == "pass"
        assert pre_row.evidence.source_filename == "marksheet_2023_sem1.pdf"

        # No new evidence created; no grades invented on any version.
        assert db.query(AcademicResultEvidence).count() == evidence_before
        for vid, g in grades_before.items():
            assert db.get(CourseVersion, vid).grade == g

        # The NEW record is unverified with no evidence attached.
        new_row = (
            db.query(AcademicRecord)
            .filter(
                AcademicRecord.case_id == case_id,
                AcademicRecord.course_version_id == version_ids[1],
            )
            .one()
        )
        assert new_row.verified is False
        assert new_row.evidence is None
        assert new_row.verification_note is None
    finally:
        db.close()

    # Snapshot of pre-existing rows (id, verified, note) is unchanged.
    after_snapshot = {
        (x["id"], x["verified"], x.get("verification_note"))
        for x in _records_for(case_id, client)
        if x["id"] in {s[0] for s in snapshot}
    }
    assert after_snapshot == snapshot


def test_unlinked_offering_counts_as_failed(client, build):
    sem_id, version_ids = build(n_linked=2, n_unlinked=1)
    case_id = _first_case_id(client)

    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "target"},
    )
    assert r.status_code == 200
    out = r.json()
    assert out["total"] == 3
    assert out["attached"] == 2 and out["failed"] == 1 and out["existed"] == 0
    # Target rows stay requirements: unverified, role target.
    rows = [x for x in _records_for(case_id, client) if x["course_version_id"] in set(version_ids)]
    assert len(rows) == 2
    assert all(x["role"] == "target" and x["verified"] is False for x in rows)


def test_opt_in_verified_marks_new_records(client, build):
    sem_id, version_ids = build(2)
    case_id = _first_case_id(client)

    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "source", "verified": True},
    )
    assert r.status_code == 200
    assert r.json()["attached"] == 2

    rows = [x for x in _records_for(case_id, client) if x["course_version_id"] in set(version_ids)]
    assert len(rows) == 2
    # Explicit opt-in: every newly attached record carries verified=True.
    assert all(x["verified"] is True for x in rows)

    # Re-attach with verified=False must not downgrade existing records.
    r2 = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "source", "verified": False},
    )
    assert r2.status_code == 200
    assert r2.json()["attached"] == 0 and r2.json()["existed"] == 2
    rows2 = [x for x in _records_for(case_id, client) if x["course_version_id"] in set(version_ids)]
    assert all(x["verified"] is True for x in rows2)


def test_validation_errors(client, build):
    sem_id, _ = build(1)
    empty_sem_id, _ = build(0, 0)
    case_id = _first_case_id(client)

    # Unknown case
    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": 999999, "semester_id": sem_id, "role": "source"},
    )
    assert r.status_code == 404

    # Unknown semester
    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": 999999, "role": "source"},
    )
    assert r.status_code == 404

    # Invalid role rejected by schema
    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": sem_id, "role": "graduate"},
    )
    assert r.status_code == 422

    # Semester with no courses
    r = client.post(
        "/api/records/attach-semester",
        json={"case_id": case_id, "semester_id": empty_sem_id, "role": "source"},
    )
    assert r.status_code == 400
