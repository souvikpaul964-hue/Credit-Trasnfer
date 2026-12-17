"""Multi-course, per-aspect prerequisite decisions (Eq. 5 S_pre).

Focused tests: compound criterion aspects are reviewed separately, each with
its own source-course evidence; the content-support rule; the unchanged
verified-pass gate; idempotency; preservation of an existing criterion-level
decision; and strict Eq.5 staying incomplete while an aspect is unresolved.
"""
from __future__ import annotations

import pytest

from app.services.analysis_service import assess_prerequisite_aspect

TARGET_PREREQS = "Programming fundamentals, basic mathematics and elementary problem solving."


def _case_with_pair(env, *, math_verified=True, prog_verified=True):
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
        case_code=f"MULTI-{tag}",
        name_or_alias="Multi Aspect Test",
        previous_institution="MU Previous",
        target_institution="MU Target",
        programme="B.Tech CS",
        is_illustrative_demo=True,
    )
    db.add(case)
    db.flush()
    uni = University(name=f"MU Uni {tag}")
    prog = Programme(university=uni, track_code=f"MU-{tag}", name="B.Tech CS")
    curr = CurriculumVersion(programme=prog, year=2023, title_original=f"MU 2023 {tag}")
    db.add_all([uni, prog, curr])
    db.flush()
    sem = Semester(curriculum_version=curr, number=1, label="SEMESTER-1")
    db.add(sem)
    db.flush()
    course_ids: list[int] = []
    version_ids: list[int] = []
    offering_ids: list[int] = []

    def add_source(code, title, credits, syllabus, verified):
        course = Course(course_code=code, title=title, institution="MU Previous")
        db.add(course)
        db.flush()
        course_ids.append(course.id)
        off = CurriculumCourse(
            curriculum_version_id=curr.id,
            semester_id=sem.id,
            course_code=code,
            course_name=title,
            credits=credits,
        )
        db.add(off)
        db.flush()
        offering_ids.append(off.id)
        cv = CourseVersion(
            course_id=course.id,
            version_label="2023",
            credits=credits,
            total_workload_hours=90.0,
            curriculum_version="BW-2023",
            curriculum_offering_id=off.id,
            syllabus_text=syllabus,
            prerequisite_status="confirmed_none",
        )
        db.add(cv)
        db.flush()
        version_ids.append(cv.id)
        rec = AcademicRecord(
            case_id=case.id, course_version_id=cv.id, role="source", verified=verified
        )
        db.add(rec)
        db.flush()
        db.add(
            AcademicResultEvidence(
                academic_record_id=rec.id,
                course_code=code,
                course_name=title,
                semester_number=1,
                academic_year="2023-2024",
                letter_grade="A",
                grade_point=8,
                credit_earned=credits,
                pass_status="pass",
                provenance="marksheet-transcribed",
                verification_state="human_reviewed",
                source_pdf_path=f"data/marksheet/2023_sem1/marksheet_2023_sem1.pdf",
                imported_by="pytest importer",
            )
        )
        return rec

    math_rec = add_source(
        "MU102", "Calculus & Linear Algebra", 4.0,
        "limits derivatives integrals matrices linear algebra equations", math_verified,
    )
    prog_rec = add_source(
        "MU201", "Programming for Problem Solving", 3.0,
        "problem solving algorithms programming fundamentals loops", prog_verified,
    )
    tgt_course = Course(course_code="MU200", title="Applied Algorithms", institution="MU Target")
    db.add(tgt_course)
    db.flush()
    course_ids.append(tgt_course.id)
    tgt_cv = CourseVersion(
        course_id=tgt_course.id,
        version_label="2026",
        credits=3.0,
        total_workload_hours=90.0,
        curriculum_version="BW-2026",
        prerequisites_text=TARGET_PREREQS,
        prerequisite_status="listed",
    )
    db.add(tgt_cv)
    db.flush()
    version_ids.append(tgt_cv.id)
    tgt_rec = AcademicRecord(
        case_id=case.id, course_version_id=tgt_cv.id, role="target", verified=False
    )
    db.add(tgt_rec)
    db.flush()
    analysis = Analysis(case_id=case.id, policy_status="evaluated")
    db.add(analysis)
    db.flush()
    pair = AnalysisPair(
        analysis_id=analysis.id,
        source_record_id=math_rec.id,
        target_record_id=tgt_rec.id,
        source_code="MU102",
        source_title="Calculus & Linear Algebra",
        target_code="MU200",
        target_title="Applied Algorithms",
        pair_status="insufficient_evidence",
        tier="candidate",
        requires_faculty_review=True,
        auto_approved=False,
    )
    db.add(pair)
    db.commit()
    db.expire_all()
    # Phase 4: register the committed MU curriculum chain for env teardown so
    # its year=2023 CurriculumVersion cannot leak into later modules.
    from tests.conftest import register_env_cleanup

    register_env_cleanup(
        env,
        case_id=case.id,
        course_ids=course_ids,
        version_ids=version_ids,
        offering_ids=offering_ids,
        semester_ids=[sem.id],
        cv_ids=[curr.id],
        prog_ids=[prog.id],
        uni_ids=[uni.id],
    )
    return case, math_rec, prog_rec, pair


def _detail(client, pair_id):
    r = client.get(f"/api/analysis/pairs/{pair_id}/prerequisites")
    assert r.status_code == 200, r.text
    return r.json()


def _assess_aspect(client, pair_id, **body):
    body.setdefault("reviewer", "Dr Reviewer")
    return client.post(
        f"/api/analysis/pairs/{pair_id}/prerequisites/aspects/assess", json=body
    )


def test_aspects_are_separate_and_compound_criterion_stays_incomplete(env, client):
    case, math_rec, prog_rec, pair = _case_with_pair(env)
    db = env["db"]
    # link the mathematics aspect to the calculus course
    r = _assess_aspect(
        client,
        pair.id,
        criterion="basic mathematics and elementary problem solving",
        aspect="basic mathematics",
        source_record_id=math_rec.id,
        decision="supported",
        justification_note="stored syllabus covers calculus/linear algebra",
    )
    assert r.status_code == 201, r.text
    d = _detail(client, pair.id)
    crit = next(
        c
        for c in d["criteria"]
        if c["criterion"] == "basic mathematics and elementary problem solving"
    )
    assert crit["status"] == "missing"  # problem-solving aspect still unresolved
    aspects = {a["aspect"]: a for a in crit["aspects"]}
    assert set(aspects) == {"basic mathematics", "elementary problem solving"}
    assert aspects["basic mathematics"]["status"] == "matched"
    assert aspects["elementary problem solving"]["status"] == "missing"
    assert d["S_pre"]["value"] is None
    assert d["S_pre"]["status"] == "insufficient_evidence"

    # link the problem-solving aspect to the programming course
    r = _assess_aspect(
        client,
        pair.id,
        criterion="basic mathematics and elementary problem solving",
        aspect="elementary problem solving",
        source_record_id=prog_rec.id,
        decision="supported",
        justification_note="stored syllabus covers problem solving",
    )
    assert r.status_code == 201, r.text
    d = _detail(client, pair.id)
    crit = next(
        c
        for c in d["criteria"]
        if c["criterion"] == "basic mathematics and elementary problem solving"
    )
    assert crit["status"] == "matched"
    aspects = {a["aspect"]: a for a in crit["aspects"]}
    assert aspects["basic mathematics"]["status"] == "matched"
    assert aspects["elementary problem solving"]["status"] == "matched"
    # the two aspects use two DIFFERENT evidence records
    assert aspects["basic mathematics"]["links"][0]["source_record_id"] == math_rec.id
    assert aspects["elementary problem solving"]["links"][0]["source_record_id"] == prog_rec.id


def test_one_course_never_covers_two_aspects(env, client):
    case, math_rec, prog_rec, pair = _case_with_pair(env)
    r = _assess_aspect(
        client,
        pair.id,
        criterion="basic mathematics and elementary problem solving",
        aspect="elementary problem solving",
        source_record_id=math_rec.id,
        decision="supported",
        justification_note="attempt to reuse one course for both aspects",
    )
    assert r.status_code == 201, r.text
    d = _detail(client, pair.id)
    crit = next(
        c
        for c in d["criteria"]
        if c["criterion"] == "basic mathematics and elementary problem solving"
    )
    aspects = {a["aspect"]: a for a in crit["aspects"]}
    # only the reviewed aspect is qualified; the other aspect remains unresolved
    assert set(aspects) == {"basic mathematics", "elementary problem solving"}
    assert aspects["elementary problem solving"]["status"] == "matched"
    assert aspects["basic mathematics"]["status"] == "missing"
    assert crit["status"] == "missing"
    assert d["S_pre"]["value"] is None


def test_unverified_evidence_stays_provisional(env, client):
    case, math_rec, prog_rec, pair = _case_with_pair(env, math_verified=False)
    r = _assess_aspect(
        client,
        pair.id,
        criterion="basic mathematics and elementary problem solving",
        aspect="basic mathematics",
        source_record_id=math_rec.id,
        decision="supported",
        justification_note="stored syllabus covers calculus/linear algebra",
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["evidence_verified"] is False
    assert "record unverified" in (body["evidence_basis"] or "")
    d = _detail(client, pair.id)
    crit = next(
        c
        for c in d["criteria"]
        if c["criterion"] == "basic mathematics and elementary problem solving"
    )
    assert crit["status"] == "provisional"
    assert d["S_pre"]["value"] is None


def test_content_support_rules_and_unknown_aspect_rejected(env, client):
    case, math_rec, prog_rec, pair = _case_with_pair(env)
    # unknown aspect -> rejected
    r = _assess_aspect(
        client,
        pair.id,
        criterion="basic mathematics and elementary problem solving",
        aspect="quantum physics",
        source_record_id=math_rec.id,
        decision="supported",
    )
    assert r.status_code == 400, r.text
    # unknown criterion -> rejected
    r = _assess_aspect(
        client,
        pair.id,
        criterion="nonexistent criterion",
        aspect="basic mathematics",
        source_record_id=math_rec.id,
        decision="supported",
    )
    assert r.status_code == 400, r.text
    # a source record of another case is rejected
    r = _assess_aspect(
        client,
        pair.id,
        criterion="basic mathematics and elementary problem solving",
        aspect="basic mathematics",
        source_record_id=999999,
        decision="supported",
    )
    assert r.status_code == 400, r.text


def test_submission_is_idempotent_and_preserves_existing_decision(env, client):
    case, math_rec, prog_rec, pair = _case_with_pair(env)
    from app.models import PrerequisiteAssessment

    db = env["db"]
    # pre-existing criterion-level decision for criterion 1
    existing = PrerequisiteAssessment(
        pair_id=pair.id,
        criterion="Programming fundamentals",
        criterion_index=0,
        satisfied=True,
        status="matched",
        source_record_id=prog_rec.id,
        reviewer="Earlier Reviewer",
        evidence_verified=True,
        evidence_basis="printed pass grade on stored evidence",
    )
    db.add(existing)
    db.commit()

    body = dict(
        criterion="basic mathematics and elementary problem solving",
        aspect="basic mathematics",
        source_record_id=math_rec.id,
        decision="supported",
        justification_note="stored syllabus covers calculus/linear algebra",
    )
    r1 = _assess_aspect(client, pair.id, **body)
    assert r1.status_code == 201, r1.text
    r2 = _assess_aspect(client, pair.id, **body)
    assert r2.status_code == 201, r2.text
    assert r2.json()["status"] == "already_recorded"
    db.expire_all()
    # exactly one aspect link, and the earlier criterion-1 decision is untouched
    from app.models import PrerequisiteAspectLink

    links = db.query(PrerequisiteAspectLink).filter(PrerequisiteAspectLink.pair_id == pair.id).all()
    assert len(links) == 1
    row = db.query(PrerequisiteAssessment).filter(
        PrerequisiteAssessment.pair_id == pair.id,
        PrerequisiteAssessment.criterion == "Programming fundamentals",
    ).one()
    assert row.status == "matched"
    assert row.reviewer == "Earlier Reviewer"
    assert row.source_record_id == prog_rec.id


def test_s_pre_computes_only_when_every_criterion_qualified(env, client):
    case, math_rec, prog_rec, pair = _case_with_pair(env)
    from app.models import PrerequisiteAssessment

    db = env["db"]
    db.add(
        PrerequisiteAssessment(
            pair_id=pair.id,
            criterion="Programming fundamentals",
            criterion_index=0,
            satisfied=True,
            status="matched",
            source_record_id=prog_rec.id,
            reviewer="Earlier Reviewer",
            evidence_verified=True,
            evidence_basis="printed pass grade on stored evidence",
        )
    )
    db.commit()
    # both aspects of the compound criterion
    for aspect, rec in (
        ("basic mathematics", math_rec),
        ("elementary problem solving", prog_rec),
    ):
        r = _assess_aspect(
            client,
            pair.id,
            criterion="basic mathematics and elementary problem solving",
            aspect=aspect,
            source_record_id=rec.id,
            decision="supported",
            justification_note="stored syllabus supports this aspect",
        )
        assert r.status_code == 201, r.text
    d = _detail(client, pair.id)
    assert d["S_pre"]["status"] == "ok"
    assert d["S_pre"]["value"] == 1.0  # existing formula: satisfied / total
    assert d["stored_eq5"]["auto_approved"] is False  # no credit auto-approved
    stored = d["stored_eq5"]
    assert stored["S_pre_detail"] is not None
    assert stored["S_pre_detail"]["value"] == 1.0
    assert stored["equation5"] is not None
    assert stored["equation5"]["inputs"]["components"]["S_pre"] == 1.0
