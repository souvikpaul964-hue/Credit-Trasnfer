"""Eq.5 prerequisite workflow with marksheet-backed evidence.

Focused tests for the connection between course-wise evidence review and the
Eq.5 prerequisite workflow: evidence-backed source records are exposed to the
reviewer, selecting one records an explicit decision only, and the strict
pass-state gate still decides whether the evidence counts.
"""
from __future__ import annotations

import pytest

from app.services.evidence_review import STATE_HUMAN, human_review
from app.services.grade_evidence import verified_pass_state


def _case_with_pair(env, *, record_verified=False, human_reviewed=True):
    from app.models import (
        AcademicRecord,
        AcademicResultEvidence,
        Analysis,
        AnalysisPair,
        Course,
        CourseVersion,
        CurriculumCourse,
        CurriculumVersion,
        Programme,
        Semester,
        StudentCase,
        University,
    )

    db = env["db"]
    import uuid

    tag = uuid.uuid4().hex[:8]
    case = StudentCase(
        case_code=f"PRQ-{tag}",
        name_or_alias="Prereq Evidence Test",
        previous_institution="PR Previous",
        target_institution="PR Target",
        programme="B.Tech CS",
        is_illustrative_demo=True,
    )
    db.add(case)
    db.flush()

    uni = University(name=f"PR Uni {tag}")
    prog = Programme(university=uni, track_code=f"PR-{tag}", name="B.Tech CS")
    curr = CurriculumVersion(programme=prog, year=2023, title_original=f"PR 2023 {tag}")
    db.add_all([uni, prog, curr])
    db.flush()
    sem = Semester(curriculum_version=curr, number=1, label="SEMESTER-1")
    db.add(sem)
    db.flush()

    src_course = Course(course_code="PR101", title="Programming Fundamentals", institution="PR Previous")
    tgt_course = Course(course_code="PR200", title="Applied Algorithms", institution="PR Target")
    db.add_all([src_course, tgt_course])
    db.flush()

    src_off = CurriculumCourse(
        curriculum_version_id=curr.id,
        semester_id=sem.id,
        course_code="PR101",
        course_name="Programming Fundamentals",
        credits=3.0,
    )
    db.add(src_off)
    db.flush()
    src_cv = CourseVersion(
        course_id=src_course.id,
        version_label="2023",
        credits=3.0,
        total_workload_hours=90.0,
        curriculum_version="BW-2023",
        curriculum_offering_id=src_off.id,
        prerequisite_status="confirmed_none",
    )
    tgt_cv = CourseVersion(
        course_id=tgt_course.id,
        version_label="2026",
        credits=3.0,
        total_workload_hours=90.0,
        curriculum_version="BW-2026",
        prerequisites_text="Programming fundamentals",
        prerequisite_status="listed",
    )
    db.add_all([src_cv, tgt_cv])
    db.flush()
    src_rec = AcademicRecord(
        case_id=case.id,
        course_version_id=src_cv.id,
        role="source",
        verified=record_verified,
    )
    tgt_rec = AcademicRecord(
        case_id=case.id,
        course_version_id=tgt_cv.id,
        role="target",
        verified=False,
    )
    db.add_all([src_rec, tgt_rec])
    db.flush()
    ev = AcademicResultEvidence(
        academic_record_id=src_rec.id,
        course_code="PR101",
        course_name="Programming Fundamentals",
        semester_number=1,
        academic_year="2023-2024",
        letter_grade="A",
        grade_point=8,
        credit_earned=3.0,
        pass_status="pass",
        provenance="marksheet-transcribed",
        verification_state="marksheet_transcribed",
        source_pdf_path="data/marksheet/2023_sem1/marksheet_2023_sem1.pdf",
        imported_by="pytest importer",
    )
    db.add(ev)
    analysis = Analysis(case_id=case.id, policy_status="evaluated")
    db.add(analysis)
    db.flush()
    pair = AnalysisPair(
        analysis_id=analysis.id,
        source_record_id=src_rec.id,
        target_record_id=tgt_rec.id,
        source_code="PR101",
        source_title="Programming Fundamentals",
        target_code="PR200",
        target_title="Applied Algorithms",
        pair_status="insufficient_evidence",
        tier="candidate",
        requires_faculty_review=True,
        auto_approved=False,
    )
    db.add(pair)
    db.commit()
    if human_reviewed:
        human_review(db, src_rec.id, "Dr Reviewer")
    db.expire_all()
    # Phase 4: this helper commits its own curriculum chain — register it for
    # env teardown so no PR 2023 CurriculumVersion survives into later modules.
    from tests.conftest import register_env_cleanup

    register_env_cleanup(
        env,
        case_id=case.id,
        course_ids=[src_course.id, tgt_course.id],
        version_ids=[src_cv.id, tgt_cv.id],
        offering_ids=[src_off.id],
        semester_ids=[sem.id],
        cv_ids=[curr.id],
        prog_ids=[prog.id],
        uni_ids=[uni.id],
    )
    return case, src_rec, pair


def test_evidence_backed_records_exposed_with_states(env, client):
    case, src_rec, pair = _case_with_pair(env)
    r = client.get(f"/api/analysis/pairs/{pair.id}/prerequisites")
    assert r.status_code == 200, r.text
    data = r.json()
    backed = data["evidence_backed_records"]
    assert len(backed) == 1
    row = backed[0]
    assert row["course_code"] == "PR101"
    assert row["letter_grade"] == "A"
    assert row["pass_status"] == "pass"
    assert row["evidence_state"] == STATE_HUMAN
    assert row["provenance"] == "marksheet-transcribed"
    # the record is still unverified -> the existing gate does not count it
    assert row["record_verified"] is False
    assert row["pass_state"] is False
    assert row["counts_toward_s_pre"] is False
    assert row["pass_basis"] == "record unverified"


def test_selecting_evidence_backed_record_is_a_decision_not_satisfaction(env, client):
    case, src_rec, pair = _case_with_pair(env)
    r = client.post(
        f"/api/analysis/pairs/{pair.id}/prerequisites/assess",
        json={
            "criterion": "Programming fundamentals",
            "satisfied": True,
            "source_record_id": src_rec.id,
            "reviewer": "Dr Reviewer",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()
    crit = data["criteria"][0]
    assert crit["status"] == "provisional"  # unverified record -> provisional only
    assert data["S_pre"]["value"] is None
    assert data["S_pre"]["status"] == "insufficient_evidence"
    assert data["stored_eq5"]["auto_approved"] is False


def test_verified_record_with_reviewed_evidence_can_be_counted(env, client):
    case, src_rec, pair = _case_with_pair(env, record_verified=True)
    db = env["db"]
    db.refresh(src_rec)
    passed, basis = verified_pass_state(src_rec, src_rec.course_version, src_rec.evidence)
    assert passed is True
    r = client.post(
        f"/api/analysis/pairs/{pair.id}/prerequisites/assess",
        json={
            "criterion": "Programming fundamentals",
            "satisfied": True,
            "source_record_id": src_rec.id,
            "reviewer": "Dr Reviewer",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["criteria"][0]["status"] == "matched"
    assert data["S_pre"]["value"] == 1.0
    assert data["stored_eq5"]["auto_approved"] is False  # no credit auto-approved
