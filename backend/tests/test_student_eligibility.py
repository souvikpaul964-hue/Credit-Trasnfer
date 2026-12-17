"""Student self-signup, ABC ID, eligibility summary and reviewer packet.

Covers the student+admin v1 flow (faculty paused, admin interim reviewer):
- register creates student-only accounts (role forced, auto-login session);
- ABC ID validation on case create;
- eligibility derives completed semester + target join, categorises
  direct / partial+bridge / bridge / insufficient subjects;
- other students are denied; the review packet is reviewer-only.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest


def _mkuser(client, role: str) -> tuple[dict, str]:
    tag = uuid.uuid4().hex[:8]
    username = f"{role}_{tag}"
    password = f"pw-{tag}-long"
    r = client.post(
        "/api/auth/users",
        json={"username": username, "password": password, "role": role,
              "full_name": f"Elig Test {role} {tag}"},
    )
    assert r.status_code == 201, r.text
    # Phase 6: admin-issued credentials are temporary — test actors are
    # treated as having completed their forced change.
    from app.database import SessionLocal as _SL
    from app.models import User as _U

    _db = _SL()
    try:
        _u = _db.get(_U, r.json()["id"])
        _u.must_change_password = False
        _db.commit()
    finally:
        _db.close()
    return r.json(), password


def _login(client, username: str, password: str) -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _as(client, token: str) -> None:
    client.headers["Authorization"] = f"Bearer {token}"


@pytest.fixture()
def built(env, client):
    """2023 source (Sem1-2) + 2026 target (Sem1-2) chains + owned case."""
    from app.models import (
        AcademicRecord,
        Course,
        CourseVersion,
        CurriculumCourse,
        CurriculumVersion,
        PreliminaryGrade,
        Programme,
        Semester,
        StudentCase,
        University,
    )

    db = env["db"]
    stu, pw = _mkuser(client, "student")
    tag = uuid.uuid4().hex[:8]
    uni = University(name=f"Elig Uni {tag}")
    prog = Programme(university=uni, track_code=f"ELIG-{tag}", name="B.Tech CSE DS")
    v2023 = CurriculumVersion(programme=prog, year=2023, title_original="DS 2023")
    v2026 = CurriculumVersion(programme=prog, year=2026, title_original="DSAI 2026")
    db.add_all([uni, prog, v2023, v2026])
    db.flush()
    sems = {}
    for ver, nums in ((v2023, (1, 2)), (v2026, (1, 2))):
        for n in nums:
            s = Semester(curriculum_version=ver, number=n, label=f"SEMESTER-{n}")
            db.add(s)
            db.flush()
            sems[(ver.year, n)] = s

    course_ids: list[int] = []
    version_ids: list[int] = []
    offering_ids: list[int] = []

    def offering(year, sem_no, code, credits):
        ver = v2023 if year == 2023 else v2026
        off = CurriculumCourse(
            curriculum_version_id=ver.id,
            semester_id=sems[(year, sem_no)].id,
            course_code=code,
            course_name=f"Subject {code}",
            credits=credits,
        )
        db.add(off)
        db.flush()
        offering_ids.append(off.id)
        return off

    def source_record(case_id, off, code, credits, grade):
        course = Course(course_code=code, title=f"Subject {code}", institution=uni.name)
        db.add(course)
        db.flush()
        course_ids.append(course.id)
        cv = CourseVersion(
            course_id=course.id,
            version_label=str(off.curriculum_version.year),
            credits=credits,
            total_workload_hours=90.0,
            curriculum_version=f"BW-{off.curriculum_version.year}",
            curriculum_offering_id=off.id,
            prerequisite_status="unknown",
        )
        db.add(cv)
        db.flush()
        version_ids.append(cv.id)
        rec = AcademicRecord(case_id=case_id, course_version_id=cv.id, role="source", verified=False)
        db.add(rec)
        db.flush()
        if grade:
            db.add(
                PreliminaryGrade(
                    case_id=case_id,
                    academic_record_id=rec.id,
                    course_code=code,
                    grade=grade,
                    source="office_entry",
                    printed_credit=credits,
                    semester_number=off.semester.number if off.semester else None,
                )
            )
            db.flush()
        return rec

    case = StudentCase(
        case_code=f"ELIG-{tag}",
        name_or_alias="Elig Student",
        previous_institution=uni.name,
        target_institution=uni.name,
        programme="B.Tech Computer Science",
        target_curriculum_version="BW-2026",
        status="draft",
        user_id=stu["id"],
    )
    db.add(case)
    db.flush()
    # target offerings
    offering(2026, 1, "AAA101", 3)   # exact match
    offering(2026, 1, "BBB101", 3)   # credits differ (source 4) -> partial
    offering(2026, 1, "DDD101", 4)   # missing in source -> bridge
    offering(2026, 2, "CCC201", 3)   # ungraded -> insufficient
    # source records (2023 offerings + records)
    source_record(case.id, offering(2023, 1, "AAA101", 3), "AAA101", 3, "A")
    source_record(case.id, offering(2023, 1, "BBB101", 4), "BBB101", 4, "B")
    source_record(case.id, offering(2023, 2, "CCC201", 3), "CCC201", 3, None)
    from tests.conftest import register_env_cleanup

    register_env_cleanup(
        env,
        case_id=case.id,
        course_ids=course_ids,
        version_ids=version_ids,
        offering_ids=offering_ids,
        semester_ids=[s.id for s in sems.values()],
        cv_ids=[v2023.id, v2026.id],
        prog_ids=[prog.id],
        uni_ids=[uni.id],
    )
    db.commit()
    return {"case": case, "student": stu, "password": pw}


# ----- register ---------------------------------------------------------------


def test_register_creates_student_and_logs_in(client):
    tag = uuid.uuid4().hex[:8]
    r = client.post(
        "/api/auth/register",
        json={"username": f"newstu_{tag}", "password": "long-enough-pw",
              "full_name": "New Student", "role": "admin"},  # role must be ignored
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["user"]["role"] == "student"
    _as(client, body["token"])
    me = client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["role"] == "student"


def test_register_rejects_duplicate_and_short_password(client):
    tag = uuid.uuid4().hex[:8]
    name = f"dup_{tag}"
    assert client.post("/api/auth/register", json={
        "username": name, "password": "long-enough-pw"}).status_code == 201
    assert client.post("/api/auth/register", json={
        "username": name, "password": "long-enough-pw"}).status_code == 400
    r = client.post("/api/auth/register", json={
        "username": f"short_{tag}", "password": "short"})
    assert r.status_code == 422


# ----- ABC ID -----------------------------------------------------------------


def test_abc_id_validation(client, env):
    stu, pw = _mkuser(client, "student")
    _as(client, _login(client, stu["username"], pw))
    tag = uuid.uuid4().hex[:8]
    base = {
        "case_code": f"ABC-{tag}",
        "name_or_alias": "Abc Student",
        "previous_institution": "Brainware University",
        "target_institution": "Brainware University",
        "programme": "B.Tech Computer Science",
    }
    ok = client.post("/api/students", json={**base, "abc_id": "123456789012"})
    assert ok.status_code == 201, ok.text
    assert ok.json()["abc_id"] == "123456789012"
    bad = client.post("/api/students", json={
        **base, "case_code": f"ABC2-{tag}", "abc_id": "12345"})
    assert bad.status_code == 422


# ----- eligibility ------------------------------------------------------------


def test_eligibility_categories_and_totals(client, built, admin_token):
    _as(client, _login(client, built["student"]["username"], built["password"]))
    r = client.get(f"/api/students/{built['case'].id}/eligibility")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["completed_semester"] == 2
    assert body["join_semester"] == 3
    assert body["target_year"] == 2026
    assert body["source_year"] == 2023
    cats = {s["course_code"]: s["category"] for s in body["subjects"]}
    assert cats["AAA101"] == "direct_transfer", cats
    # Credits differ (source 4 vs target 3) but subject matched + passed:
    # likely transferable pending reviewer confirmation, NOT a bridge course.
    assert cats["BBB101"] == "potential_transfer", cats
    assert cats["DDD101"] == "new_subject_needed", cats
    assert cats["CCC201"] == "insufficient_evidence", cats
    assert body["totals"]["transferable_credits"] == 3
    # DDD101 is unmatched: a new subject to study, NOT bridge learning.
    assert body["totals"]["bridge_credits"] == 0
    assert body["totals"]["new_subject_credits"] == 4  # DDD only
    assert body["totals"]["pending_credits"] == 6  # BBB 3 (potential) + CCC 3
    # AAA/BBB grades come from course-version grades (no evidence rows), so
    # verified earned is 0 and preliminary earned carries them separately.
    assert body["totals"]["credits_earned"] == 0
    assert body["totals"]["credits_earned_verified"] == 0
    assert body["totals"]["credits_earned_preliminary"] == 7  # AAA 3 + BBB 4
    assert body["overall_status"] == "preliminary"


def test_eligibility_denied_to_other_student(client, built):
    other, pw = _mkuser(client, "student")
    _as(client, _login(client, other["username"], pw))
    r = client.get(f"/api/students/{built['case'].id}/eligibility")
    assert r.status_code == 403


def test_review_packet_reviewer_only(client, built, admin_token):
    _as(client, _login(client, built["student"]["username"], built["password"]))
    assert client.get(
        f"/api/students/{built['case'].id}/review-packet").status_code == 403
    _as(client, admin_token)
    r = client.get(f"/api/students/{built['case'].id}/review-packet")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["case"]["case_code"] == built["case"].case_code
    assert body["eligibility"]["overall_status"] == "preliminary"
    assert any(f["code"] == "CCC201" for f in body["flags"])


def test_preliminary_grades_drive_eligibility(client, built):
    """Student taps grades from their marksheet -> instant expected result;
    verified evidence still absent so overall stays preliminary."""
    _as(client, _login(client, built["student"]["username"], built["password"]))
    cid = built["case"].id
    # CCC201 was ungraded (insufficient). Tap grade A for it.
    r = client.put(f"/api/students/{cid}/preliminary-grades", json={
        "grades": [{"course_code": "CCC201", "grade": "A"}]})
    assert r.status_code == 200, r.text
    assert {"course_code": "CCC201", "grade": "A"} in r.json()["saved"]

    body = client.get(f"/api/students/{cid}/eligibility").json()
    cats = {s["course_code"]: s for s in body["subjects"]}
    assert cats["CCC201"]["category"] == "direct_transfer", cats
    assert cats["CCC201"]["grade_source"] == "preliminary"
    assert body["totals"]["credits_earned_verified"] == 0
    assert body["totals"]["credits_earned_preliminary"] == 10  # AAA3 + BBB4 + CCC3 taps/cv
    assert body["overall_status"] == "preliminary"  # pending flags remain

    # Phase 3A dynamic entry: a recorded grade outside any established
    # scale is transcribed as recorded (never rejected, never invented as
    # a pass) — eligibility must NOT count it as a preliminary pass.
    bad = client.put(f"/api/students/{cid}/preliminary-grades", json={
        "grades": [{"course_code": "CCC201", "grade": "Z9"}]})
    assert bad.status_code == 200, bad.text
    assert {"course_code": "CCC201", "grade": "Z9"} in bad.json()["saved"]
    body = client.get(f"/api/students/{cid}/eligibility").json()
    cats = {s["course_code"]: s for s in body["subjects"]}
    assert cats["CCC201"]["category"] != "direct_transfer"
    assert body["totals"]["credits_earned_preliminary"] == 7  # AAA3 + BBB4 only

    # Clearing with grade=None removes the tap.
    cleared = client.put(f"/api/students/{cid}/preliminary-grades", json={
        "grades": [{"course_code": "CCC201", "grade": None}]})
    assert cleared.status_code == 200
    assert all(g["course_code"] != "CCC201" for g in cleared.json()["saved"])


def test_preliminary_grades_denied_to_other_student(client, built):
    other, pw = _mkuser(client, "student")
    _as(client, _login(client, other["username"], pw))
    r = client.put(f"/api/students/{built['case'].id}/preliminary-grades", json={
        "grades": [{"course_code": "AAA101", "grade": "O"}]})
    assert r.status_code == 403


def test_verify_preliminary_promotes_to_verified(client, built, admin_token):
    cid = built["case"].id
    _as(client, _login(client, built["student"]["username"], built["password"]))
    r = client.put(f"/api/students/{cid}/preliminary-grades", json={
        "grades": [{"course_code": "CCC201", "grade": "A"}]})
    assert r.status_code == 200, r.text
    # Student cannot verify own grades.
    assert client.post(f"/api/students/{cid}/preliminary-grades/verify", json={}).status_code == 403
    # Admin (interim reviewer) verifies against the marksheet.
    _as(client, admin_token)
    v = client.post(f"/api/students/{cid}/preliminary-grades/verify",
                    json={"course_codes": ["CCC201"]})
    assert v.status_code == 200, v.text
    assert v.json()["verified"] == ["CCC201"]
    # Second verify is a no-op skip (evidence exists, never overwritten).
    v2 = client.post(f"/api/students/{cid}/preliminary-grades/verify",
                     json={"course_codes": ["CCC201"]})
    assert v2.json()["verified"] == [] and v2.json()["skipped"] == ["CCC201"]
    # Eligibility now counts CCC as verified evidence — but verified
    # EARNED credits additionally require an established grading scale
    # (Phase 2). Without one they are reported separately, never counted.
    _as(client, _login(client, built["student"]["username"], built["password"]))
    body = client.get(f"/api/students/{cid}/eligibility").json()
    ccc = {s["course_code"]: s for s in body["subjects"]}["CCC201"]
    assert ccc["grade_source"] == "verified_evidence"
    assert body["totals"]["credits_earned_verified"] == 0
    assert body["totals"]["credits_recorded_scale_unavailable"] == 3

    # Establish a synthetic scale (isolated test DB only), then the same
    # verified evidence counts as verified earned credits. Restore the
    # previous setting afterwards (session-shared DB).
    from app.database import SessionLocal as _SL2
    from app.models import Setting as _Setting

    _db = _SL2()
    try:
        _row = _db.get(_Setting, "grading_scale")
        _prev = _row.value_json if _row is not None else None
        _prev_flag = _row.is_illustrative_default if _row is not None else None
        payload = {
            "established": True,
            "points": {"O": 10, "A+": 9, "A": 8, "B+": 7, "B": 6, "C": 5, "P": 4, "F": 0},
            "fail_grades": ["F"],
        }
        if _row is None:
            _db.add(_Setting(key="grading_scale", value_json=json.dumps(payload), is_illustrative_default=False))
        else:
            _row.value_json = json.dumps(payload)
            _row.is_illustrative_default = False
        _db.commit()
    finally:
        _db.close()
    try:
        body = client.get(f"/api/students/{cid}/eligibility").json()
        assert body["totals"]["credits_earned_verified"] == 3
        assert body["totals"]["credits_recorded_scale_unavailable"] == 0
    finally:
        _db = _SL2()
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


def _mini_case(env, client):
    """2023 source titles vs recoded 2026 titles (matcher regression)."""
    from app.models import (
        AcademicRecord,
        Course,
        CourseVersion,
        CurriculumCourse,
        CurriculumVersion,
        PreliminaryGrade,
        Programme,
        Semester,
        StudentCase,
        SyllabusCourse,
        SyllabusDocument,
        SyllabusModule,
        University,
    )

    db = env["db"]
    stu, pw = _mkuser(client, "student")
    tag = uuid.uuid4().hex[:8]
    uni = University(name=f"Mini Uni {tag}")
    prog = Programme(university=uni, track_code=f"MINI-{tag}", name="B.Tech CSE DS")
    v23 = CurriculumVersion(programme=prog, year=2023, title_original="DS 2023")
    v26 = CurriculumVersion(programme=prog, year=2026, title_original="DSAI 2026")
    db.add_all([uni, prog, v23, v26])
    db.flush()
    course_ids: list[int] = []
    version_ids: list[int] = []
    offering_ids: list[int] = []
    s23 = Semester(curriculum_version=v23, number=1, label="SEMESTER-1")
    s26 = Semester(curriculum_version=v26, number=1, label="SEMESTER-1")
    db.add_all([s23, s26])
    db.flush()
    case = StudentCase(
        case_code=f"MINI-{tag}", name_or_alias="Mini Student",
        previous_institution=uni.name, target_institution=uni.name,
        programme="B.Tech Computer Science", target_curriculum_version="BW-2026",
        status="draft", user_id=stu["id"],
    )
    db.add(case)
    db.flush()

    def offering(ver, sem, code, name, credits, kind="theory"):
        off = CurriculumCourse(
            curriculum_version_id=ver.id, semester_id=sem.id,
            course_code=code, course_name=name, credits=credits, component_kind=kind,
        )
        db.add(off)
        db.flush()
        offering_ids.append(off.id)
        return off

    def source(code, name, credits, grade):
        off = offering(v23, s23, code, name, credits)
        course = Course(course_code=code, title=name, institution=uni.name)
        db.add(course)
        db.flush()
        course_ids.append(course.id)
        cv = CourseVersion(
            course_id=course.id, version_label="2023", credits=credits,
            total_workload_hours=90.0, curriculum_version="BW-2023",
            curriculum_offering_id=off.id, prerequisite_status="unknown",
        )
        db.add(cv)
        db.flush()
        version_ids.append(cv.id)
        rec = AcademicRecord(case_id=case.id, course_version_id=cv.id, role="source", verified=False)
        db.add(rec)
        db.flush()
        if grade:
            db.add(
                PreliminaryGrade(
                    case_id=case.id,
                    academic_record_id=rec.id,
                    course_code=code,
                    grade=grade,
                    source="office_entry",
                    printed_credit=credits,
                    semester_number=off.semester.number if off.semester else None,
                )
            )
            db.flush()

    source("GRPH101", "Graphics & Design Lab", 2, "A")
    source("COMM101", "Effective Communication Skills", 3, "B")
    source("MATH101", "Calculus & Linear Algebra", 4, "A")
    offering(v26, s26, "GRPH201", "Graphics and Design Lab", 2)
    offering(v26, s26, "COMM201", "Effective Communication and Soft Skills", 3)
    offering(v26, s26, "CALC201", "Calculus", 3)
    offering(v26, s26, "GPC111", "Foundations of Professional Communication", 0, kind="gpc")
    offering(v26, s26, "NEW101", "Understanding Harmony", 2)
    # Slot candidate: same semester + same credits + shared token, titles
    # otherwise dissimilar (Dice 0.5), no syllabus rows.
    source("WRIT101", "Professional Writing", 3, "B")
    offering(v26, s26, "WRIT201", "Technical Writing", 3)
    # Syllabus content rows: MATH101 modules fully cover CALC201 tokens.
    doc23 = SyllabusDocument(
        file_path="mini/2023.pdf", file_name="mini23.pdf",
        sha256=uuid.uuid4().hex * 2, year=2023, authority_class="probe",
        curriculum_version_id=v23.id, status="imported",
    )
    doc26 = SyllabusDocument(
        file_path="mini/2026.pdf", file_name="mini26.pdf",
        sha256=uuid.uuid4().hex * 2, year=2026, authority_class="probe",
        curriculum_version_id=v26.id, status="imported",
    )
    db.add_all([doc23, doc26])
    db.flush()
    sc23 = SyllabusCourse(
        syllabus_document_id=doc23.id, curriculum_version_id=v23.id,
        course_code="MATH101", course_name="Calculus & Linear Algebra",
        authority_class="probe",
    )
    sc26 = SyllabusCourse(
        syllabus_document_id=doc26.id, curriculum_version_id=v26.id,
        course_code="CALC201", course_name="Calculus", authority_class="probe",
    )
    db.add_all([sc23, sc26])
    db.flush()
    db.add_all([
        SyllabusModule(syllabus_course_id=sc23.id, module_index=1, module_type="module",
                       title="Calculus core",
                       content="derivatives integration limits matrices eigenvalues"),
        SyllabusModule(syllabus_course_id=sc26.id, module_index=1, module_type="module",
                       title="Calculus",
                       content="derivatives integration limits"),
    ])
    from tests.conftest import register_env_cleanup

    register_env_cleanup(
        env,
        case_id=case.id,
        course_ids=course_ids,
        version_ids=version_ids,
        offering_ids=offering_ids,
        semester_ids=[s23.id, s26.id],
        cv_ids=[v23.id, v26.id],
        prog_ids=[prog.id],
        uni_ids=[uni.id],
        syllabus_document_ids=[doc23.id, doc26.id],
    )
    db.commit()
    return case, stu, pw


def test_matcher_normalization_similarity_and_gpc(client, env):
    case, stu, pw = _mini_case(env, client)
    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    cats = {s["course_code"]: s["category"] for s in body["subjects"]}
    # & vs and: exact after normalization, credits equal, pass grade -> direct
    assert cats["GRPH201"] == "direct_transfer", cats
    # Similar title (Dice high) with an added topic area (soft skills):
    # partial coverage pending faculty — never the full-bridge category.
    assert cats["COMM201"] == "partial_bridge", cats
    # Subset title (Calculus inside Calculus & Linear Algebra): covered-partial
    assert cats["CALC201"] in ("potential_transfer", "partial_bridge"), cats
    # GPC keeps its own category (never audit-by-zero-credit)
    assert cats["GPC111"] == "gpc", cats
    # Genuinely new subject stays bridge
    assert cats["NEW101"] == "new_subject_needed", cats
    # Slot match (same sem + credits + shared token, no syllabus): potential
    assert cats["WRIT201"] == "potential_transfer", cats
    # Content match: CALC201 syllabus tokens fully covered by MATH101 syllabus
    assert cats["CALC201"] == "potential_transfer", cats
    # Matched sources must not also appear as extra subjects.
    extra_codes = {x["course_code"] for x in body["extra_subjects"]}
    assert "WRIT101" not in extra_codes and "MATH101" not in extra_codes


def test_expanded_docs_extract_clean():
    from app.services import detailed_syllabus as ds

    assert len(ds.EXPANDED_DOCS) == 4
    assert ds.ALL_DOCS[:2] == ds.DOCS  # legacy Sem3 specs keep indices 0/1
    for spec in ds.EXPANDED_DOCS:
        ex = ds.extract_document(spec)
        assert ex["sections"], spec["path"]
        for s in ex["sections"]:
            assert s["course_code"] and "|" not in s["course_code"], s
            assert s["course_name"], s
            assert len(s["modules"]) >= 3 and len(s["outcomes"]) >= 4, s["course_code"]


def test_draft_bulk_reads_all_uploaded_files(client, built):
    """Fill-from-upload must read EVERY semester file, not only the latest."""
    import pymupdf

    _as(client, _login(client, built["student"]["username"], built["password"]))
    cid = built["case"].id
    for fname, line in (
        ("sem1.pdf", "CCC201 Subject CCC201 A (8) 3"),
        ("sem2.pdf", "CCC201 Subject CCC201 B (6) 3"),
    ):
        doc = pymupdf.open()
        doc.new_page().insert_text((100, 150), line)
        up = client.post(
            f"/api/cases/{cid}/documents",
            files={"file": (fname, doc.tobytes(), "application/pdf")},
            data={"doc_type": "marksheet"},
        )
        assert up.status_code == 201, up.text
    r = client.post(f"/api/students/{cid}/marksheet-drafts")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True
    assert len(body["results"]) == 2
    # Both files were read: CCC201 saved from file 1 (A). File 2 reports a
    # conflicting grade (B) for the same subject — automation must not
    # silently pick a winner; the conflict is surfaced for the student to
    # confirm, and the first extracted grade stands until then.
    assert set(body["saved"]) == {"CCC201"}
    assert body["conflicts"] and body["conflicts"][0]["course_code"] == "CCC201"
    assert body["conflicts"][0]["existing_grade"] == "A"
    assert body["conflicts"][0]["extracted_grade"] == "B"
    assert "CCC201" in body["needs_confirmation"]
    prelim = client.get(f"/api/students/{cid}/preliminary-grades").json()
    grades = {g["course_code"]: g["grade"] for g in prelim["grades"]}
    assert grades["CCC201"] == "A"


def test_public_curriculum_subjects(client):
    client.headers.pop("Authorization", None)
    r = client.get("/api/public/curriculum/years")
    assert r.status_code == 200, r.text
    assert 2023 in r.json()["years"] or r.json()["years"] == []  # env DB may be empty of imports
    r = client.get("/api/public/curriculum/subjects", params={"year": 2099})
    assert r.status_code == 404


def test_policy_mandatory_failure_blocks_preliminary(client, built, env):
    """High matching cannot override a failed mandatory policy gate."""
    from app.models import PolicyRule

    db = env["db"]
    rule = PolicyRule(
        rule_code=f"TEST-POL-{uuid.uuid4().hex[:8]}",
        name="Compulsory test rule",
        rule_type="compulsory_courses",
        config_json=json.dumps({"compulsory_course_codes": ["ZZZ999"]}),
        mandatory=True,
        enabled=True,
    )
    db.add(rule)
    db.commit()
    try:
        _as(client, _login(client, built["student"]["username"], built["password"]))
        body = client.get(f"/api/students/{built['case'].id}/eligibility").json()
        assert body["policy"]["overall_status"] == "not_eligible"
        assert body["overall_status"] == "not_eligible_yet"
    finally:
        db.delete(rule)
        db.commit()


def test_divergent_syllabus_content_blocks_direct(client, env):
    """Same title, fabricated divergent syllabus -> not direct equivalence."""
    from app.models import (
        CurriculumCourse,
        SyllabusCourse,
        SyllabusDocument,
        SyllabusModule,
    )

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    src_off = (
        db.query(CurriculumCourse)
        .filter_by(course_code="GRPH101")
        .order_by(CurriculumCourse.id.desc())
        .first()
    )
    tgt_off = (
        db.query(CurriculumCourse)
        .filter_by(course_code="GRPH201")
        .order_by(CurriculumCourse.id.desc())
        .first()
    )
    doc = SyllabusDocument(
        file_path="mini/divergent.pdf", file_name="divergent.pdf",
        sha256=uuid.uuid4().hex * 2, year=2023, authority_class="probe",
        curriculum_version_id=src_off.curriculum_version_id, status="imported",
    )
    db.add(doc)
    db.flush()
    sc_src = SyllabusCourse(
        syllabus_document_id=doc.id,
        curriculum_version_id=src_off.curriculum_version_id,
        course_code="GRPH101", course_name="Graphics & Design Lab", authority_class="probe",
    )
    sc_tgt = SyllabusCourse(
        syllabus_document_id=doc.id,
        curriculum_version_id=tgt_off.curriculum_version_id,
        course_code="GRPH201", course_name="Graphics and Design Lab", authority_class="probe",
    )
    db.add_all([sc_src, sc_tgt])
    db.flush()
    db.add_all([
        SyllabusModule(syllabus_course_id=sc_src.id, module_index=1, module_type="module",
                       title="Drawing", content="graphics drawing projection solids cad"),
        SyllabusModule(syllabus_course_id=sc_tgt.id, module_index=1, module_type="module",
                       title="Cooking", content="culinary nutrition cooking recipes kitchen"),
    ])
    db.commit()
    from tests.conftest import register_env_cleanup as _reg

    _reg(env, syllabus_document_ids=[doc.id])

    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    cats = {s["course_code"]: s["category"] for s in body["subjects"]}
    assert cats["GRPH201"] == "partial_bridge", cats
    # Phase 2B: canonical status + exploratory-only token overlap; Eq.3 is
    # unavailable without a validity-checked analysis run (never faked
    # from token overlap), and nothing counts as confirmed.
    grph = {s["course_code"]: s for s in body["subjects"]}["GRPH201"]
    assert grph["canonical_status"] == "partial_coverage"
    assert grph["exploratory_token_overlap"] is not None
    assert grph["exploratory_token_overlap"] < 0.35
    assert grph["eq3_coverage"] is None
    assert grph["eq3_status"] == "unavailable_no_valid_analysis_run"
    assert grph["confirmed"] is False and grph["requires_faculty_review"] is True


def _pinned_analysis(db, case, src_rec, *, pair_kw=None, with_weights=False):
    """Create a stored Analysis+pair pinned like a real analyse_case run.

    Phase 2B eligibility surfacing only reuses runs whose evidence
    fingerprint, policy version, curriculum versions and semantic method
    still match current inputs — this helper pins all of them.
    """
    from app.models import Analysis, AnalysisPair
    from app.engines.policy_engine import evaluate_rules
    from app.engines.semantic_engine import model_status
    from app.services.analysis_service import applicable_policy_rules, build_policy_context
    from app.services.analysis_state import evidence_fingerprint

    rules_now = applicable_policy_rules(db, case)
    policy_now = evaluate_rules(rules_now, build_policy_context(db, case))
    method_now = model_status()["semantic_method"]
    # Phase 3 deterministic fingerprints (versions from this case's chain).
    from app.models import CurriculumCourse as _CC
    from app.models import CurriculumVersion as _CV
    from app.services.analysis_state import (
        analysis_input_fingerprint,
        load_settings,
        settings_fingerprint,
    )

    _src_off = db.get(_CC, src_rec.course_version.curriculum_offering_id)
    _v23 = _src_off.curriculum_version
    _v26 = db.query(_CV).filter_by(programme_id=_v23.programme_id, year=2026).one()
    _settings_now = load_settings(db)
    analysis = Analysis(
        case_id=case.id, status="awaiting_review",
        evidence_fingerprint=evidence_fingerprint(db, case),
        policy_version=policy_now.get("policy_version"),
        source_curriculum_version="BW-2023",
        target_curriculum_version="BW-2026",
        source_curriculum_version_id=_v23.id,
        target_curriculum_version_id=_v26.id,
        settings_fingerprint=settings_fingerprint(_settings_now),
        input_fingerprint=analysis_input_fingerprint(
            db, case,
            source_version_id=_v23.id, target_version_id=_v26.id,
            settings=_settings_now, policy_rules=rules_now,
        ),
        active_semantic_method=method_now,
        stale=False,
    )
    db.add(analysis)
    db.flush()
    kw = dict(
        analysis_id=analysis.id,
        source_record_id=src_rec.id,
        source_code="GRPH101",
        target_code="GRPH201",
        tier="exact_title",
        eq5_score=0.81,
        eq5_status="ok",
        recommendation_category="equivalent_review_required",
        pair_status="evidence_supported",
        workload_json=json.dumps({"status": "ok", "value": 0.5}),
        semantic_json=json.dumps({"status": "ok", "method": method_now, "bounded_score": 0.9}),
        coverage_json=json.dumps({
            "status": "ok",
            "equation3": {"status": "ok", "value": 0.75},
            "equation4": {"status": "ok", "value": 0.25},
        }),
    )
    if with_weights:
        from app.config import DEFAULT_SETTINGS
        from app.engines.equations import normalize_weights

        eff = normalize_weights(DEFAULT_SETTINGS["equivalence_weights"]).inputs[
            "effective_weights"
        ]
        kw["equivalence_json"] = json.dumps({
            "equation5": {
                "status": "ok", "value": 0.81,
                "inputs": {"effective_weights": eff},
            }
        })
    kw.update(pair_kw or {})
    pair = AnalysisPair(**kw)
    db.add(pair)
    db.commit()
    return analysis, pair


def _src_rec(db, case_id, code):
    from app.models import AcademicRecord, Course, CourseVersion

    return (
        db.query(AcademicRecord)
        .join(CourseVersion, AcademicRecord.course_version_id == CourseVersion.id)
        .join(Course, CourseVersion.course_id == Course.id)
        .filter(AcademicRecord.case_id == case_id, Course.course_code == code)
        .first()
    )


def test_workload_eq1_and_eq5_from_analysis(client, env):
    """Eq.1 computed from stored hours; Eq.5 surfaced from the latest run."""
    from app.models import (
        AcademicRecord,
        Analysis,
        AnalysisPair,
        Course,
        CourseVersion,
        CurriculumCourse,
    )

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    tgt_off = (
        db.query(CurriculumCourse)
        .filter_by(course_code="GRPH201")
        .order_by(CurriculumCourse.id.desc())
        .first()
    )
    tcourse = Course(
        course_code="GRPH201", title="Graphics and Design Lab",
        institution=tgt_off.curriculum_version.programme.university.name,
    )
    db.add(tcourse)
    db.flush()
    db.add(
        CourseVersion(
            course_id=tcourse.id, version_label="2026", credits=2,
            total_workload_hours=45.0, curriculum_version="BW-2026",
            curriculum_offering_id=tgt_off.id, prerequisite_status="unknown",
        )
    )
    db.commit()

    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    grph = {s["course_code"]: s for s in body["subjects"]}["GRPH201"]
    # Source CV total workload 90h vs target 45h -> Eq.1 = 1 - 45/90 = 0.5
    assert grph["workload_compatibility"] == 0.5
    assert grph["eq5_score"] is None  # no analysis run yet: never fabricated

    src_rec = _src_rec(db, case.id, "GRPH101")
    _pinned_analysis(db, case, src_rec)

    body2 = client.get(f"/api/students/{case.id}/eligibility").json()
    grph2 = {s["course_code"]: s for s in body2["subjects"]}["GRPH201"]
    assert grph2["eq5_score"] == 0.81
    assert body2["analysis_summary"]["available"] is True
    # Eq.3/Eq.4 surfaced from the same validity-checked run (never from
    # the exploratory token overlap, which stays separately labelled).
    assert grph2["eq3_coverage"] == 0.75 and grph2["eq3_status"] == "ok"
    assert grph2["eq4_gap"] == 0.25 and grph2["eq4_status"] == "ok"
    assert grph2["analysis_canonical_status"] == "matched_pass_pending_review"
    assert grph["eq3_coverage"] is None and grph["eq3_status"] == "unavailable_no_valid_analysis_run"


def test_sync_creates_pending_not_verified_evidence(client, built, env):
    """Sync from preliminary rows stays marksheet_transcribed (unverified)."""
    from app.services.grade_evidence import (
        sync_from_preliminary_grades,
        verified_pass_state,
    )

    _as(client, _login(client, built["student"]["username"], built["password"]))
    cid = built["case"].id
    r = client.put(f"/api/students/{cid}/preliminary-grades", json={
        "grades": [{"course_code": "CCC201", "grade": "A"}]})
    assert r.status_code == 200, r.text

    db = env["db"]
    res = sync_from_preliminary_grades(db, cid)
    assert res["created"] >= 1
    from app.models import AcademicRecord

    rec = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == cid, AcademicRecord.role == "source")
        .all()
    )
    ccc = next(
        r for r in rec if r.course_version.course.course_code == "CCC201"
    )
    assert ccc.evidence is not None
    assert ccc.evidence.verification_state == "marksheet_transcribed"
    assert ccc.verified is False
    passed, basis = verified_pass_state(ccc, ccc.course_version, ccc.evidence)
    assert passed is False and basis == "record unverified"


def test_parse_boxes_row_isolation_and_o_fallback():
    from app.services.marksheet_ocr import parse_boxes

    boxes = [
        {"x": 100, "y": 100, "x1": 220, "y1": 130, "text": "BSCD101", "score": 0.99},
        {"x": 1400, "y": 105, "x1": 1460, "y1": 135, "text": "A+", "score": 0.99},
        {"x": 100, "y": 200, "x1": 220, "y1": 230, "text": "ESCD191", "score": 0.99},
        {"x": 1400, "y": 205, "x1": 1440, "y1": 235, "text": "0", "score": 0.6},
        {"x": 1500, "y": 205, "x1": 1560, "y1": 235, "text": "10", "score": 0.99},
        {"x": 1400, "y": 265, "x1": 1460, "y1": 295, "text": "F", "score": 0.99},
    ]
    drafts = {d["course_code"]: d["grade"] for d in parse_boxes(boxes, ["BSCD101", "ESCD191"])}
    assert drafts == {"BSCD101": "A+", "ESCD191": "O"}


def test_draft_endpoint_from_text_pdf(client, built):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    # CCC201 has no fixture-seeded preliminary row (AAA/BBB do), so the
    # draft endpoint must save it as upload_extract.
    page.insert_text((100, 150), "CCC201 Subject CCC201 B (6) 3")
    pdf_bytes = doc.tobytes()

    _as(client, _login(client, built["student"]["username"], built["password"]))
    cid = built["case"].id
    up = client.post(
        f"/api/cases/{cid}/documents",
        files={"file": ("marks.pdf", pdf_bytes, "application/pdf")},
        data={"doc_type": "marksheet"},
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    r = client.post(f"/api/students/{cid}/marksheet-drafts/{doc_id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True and body["method"] == "text"
    assert set(body["saved"]) == {"CCC201"}
    prelim = client.get(f"/api/students/{cid}/preliminary-grades").json()
    sources = {g["course_code"]: g["source"] for g in prelim["grades"]}
    assert sources["CCC201"] == "upload_extract"


def test_ocr_draft_from_synthetic_scan(tmp_path):
    """Synthetic scanned-style PDF (image only) through the real OCR path."""
    import pymupdf

    pytest.importorskip("rapidocr_onnxruntime")
    from app.services.marksheet_ocr import extract_draft

    src = pymupdf.open()
    page = src.new_page(width=1200, height=700)
    for (code, grade, pts, cr), y in (
        (("SYN101", "A", "8", "3"), 150),
        (("SYN102", "O", "10", "2"), 230),
    ):
        page.insert_text((80, y), code, fontsize=20)
        page.insert_text((300, y), f"Synthetic {code}", fontsize=20)
        page.insert_text((900, y), grade, fontsize=20)
        page.insert_text((980, y), pts, fontsize=20)
        page.insert_text((1060, y), cr, fontsize=20)
    pix = page.get_pixmap(dpi=200)
    doc = pymupdf.open()
    p2 = doc.new_page(width=1200, height=700)
    p2.insert_image(p2.rect, pixmap=pix)
    pdf_path = tmp_path / "scan.pdf"
    doc.save(pdf_path)

    result = extract_draft(pdf_path, ["SYN101", "SYN102"])
    assert result["available"] is True and result["method"] == "ocr"
    drafts = {d["course_code"]: d["grade"] for d in result["drafts"]}
    assert drafts.get("SYN101") == "A"
    assert drafts.get("SYN102") == "O"


def test_draft_endpoint_rejects_cross_case_document(client, built):
    """A student cannot extract drafts from another student's document."""
    import pymupdf

    other, pw = _mkuser(client, "student")  # client still admin-authenticated here
    _as(client, _login(client, built["student"]["username"], built["password"]))
    cid = built["case"].id
    doc = pymupdf.open()
    doc.new_page().insert_text((100, 150), "AAA101 Subject AAA101 A (8) 3")
    up = client.post(
        f"/api/cases/{cid}/documents",
        files={"file": ("marks.pdf", doc.tobytes(), "application/pdf")},
        data={"doc_type": "marksheet"},
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]

    _as(client, _login(client, other["username"], pw))
    r = client.post(f"/api/students/{cid}/marksheet-drafts/{doc_id}")
    assert r.status_code == 403

    _as(client, _login(client, built["student"]["username"], built["password"]))
    missing = client.post(f"/api/students/{cid}/marksheet-drafts/{doc_id + 9999}")
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# Phase 2B convergence regressions
# ---------------------------------------------------------------------------


def _target_cv(db, case, code, title, credits=3.0, workload=90.0):
    """Create target Course+CourseVersion for an existing target offering."""
    from app.models import Course, CourseVersion, CurriculumCourse

    off = (
        db.query(CurriculumCourse)
        .filter_by(course_code=code)
        .order_by(CurriculumCourse.id.desc())
        .first()
    )
    course = Course(
        course_code=code, title=title,
        institution=off.curriculum_version.programme.university.name,
    )
    db.add(course)
    db.flush()
    cv = CourseVersion(
        course_id=course.id, version_label="2026", credits=credits,
        total_workload_hours=workload, curriculum_version="BW-2026",
        curriculum_offering_id=off.id, prerequisite_status="unknown",
    )
    db.add(cv)
    db.commit()
    return off, course, cv


def _manual_mapping(db, src_off_id, tgt_off_id, classification="strong_match"):
    from app.models import CourseEquivalenceMapping

    m = CourseEquivalenceMapping(
        source_offering_id=src_off_id,
        target_offering_id=tgt_off_id,
        classification=classification,
        requires_faculty_review=True,
        content_status="pending_detailed_syllabus",
        method="phase2b-test",
    )
    db.add(m)
    db.commit()
    return m


def test_phase2b_classification_parity_eligibility_and_student_gaps(client, env):
    """Same verified input -> same canonical class in eligibility + gaps."""
    from app.models import (
        AcademicRecord,
        AcademicResultEvidence,
        CurriculumCourse,
        CurriculumVersion,
    )
    from app.services.student_gap_service import compute_student_gaps
    from tests.conftest import register_env_cleanup

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    src_rec = _src_rec(db, case.id, "GRPH101")
    src_rec.verified = True
    db.add(AcademicResultEvidence(
        academic_record_id=src_rec.id, course_code="GRPH101",
        letter_grade="A", pass_status="pass", credit_earned=2.0,
        verification_state="human_reviewed"))
    tgt_off, tcourse, tcv = _target_cv(db, case, "GRPH201", "Graphics and Design Lab", credits=2)
    tgt_rec = AcademicRecord(case_id=case.id, course_version_id=tcv.id, role="target", verified=False)
    db.add(tgt_rec)
    src_off = db.get(CurriculumCourse, src_rec.course_version.curriculum_offering_id)
    mapping = _manual_mapping(db, src_off.id, tgt_off.id)
    register_env_cleanup(env, course_ids=[tcourse.id], version_ids=[tcv.id])
    db.commit()
    try:
        _as(client, _login(client, stu["username"], pw))
        body = client.get(f"/api/students/{case.id}/eligibility").json()
        subj = {s["course_code"]: s for s in body["subjects"]}["GRPH201"]
        assert subj["grade_source"] == "verified_evidence"
        assert subj["canonical_status"] == "matched_pass_pending_review"
        assert subj["confirmed"] is False

        v23 = src_off.curriculum_version
        v26 = (
            db.query(CurriculumVersion)
            .filter_by(programme_id=v23.programme_id, year=2026).one()
        )
        gaps = compute_student_gaps(db, case.id, v23.id, v26.id)
        a_rows = [r for r in gaps["potentially_equivalent"] if r["course_code"] == "GRPH101"]
        assert a_rows, gaps["summary"]
        assert a_rows[0]["canonical_status"] == subj["canonical_status"]
        assert a_rows[0]["grade_tier"] == "verified_pass"
        assert any(t["course_code"] == "GRPH201" for t in a_rows[0]["targets"])
        # Analysis recommendation mapping agrees at the canonical level.
        from app.services.course_classification import canonical_from_analysis_recommendation

        assert canonical_from_analysis_recommendation(
            "equivalent_review_required", "evidence_supported"
        ) == subj["canonical_status"]
    finally:
        db.delete(mapping)
        db.commit()


def test_phase2b_cv_grade_never_supplies_student_grade(client, env):
    """CourseVersion.grade='A' with no case evidence stays missing."""
    from app.models import PreliminaryGrade

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    src_rec = _src_rec(db, case.id, "MATH101")
    # Curriculum field populated, case-specific grade removed entirely.
    src_rec.course_version.grade = "A"
    prelim = (
        db.query(PreliminaryGrade)
        .filter_by(case_id=case.id, course_code="MATH101").one()
    )
    db.delete(prelim)
    db.commit()

    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    calc = {s["course_code"]: s for s in body["subjects"]}["CALC201"]
    assert calc["category"] == "insufficient_evidence", calc
    assert calc["canonical_status"] == "insufficient_evidence"
    assert calc["source_grade"] is None
    # MATH101's 4 credits must not appear in either earned total.
    assert body["totals"]["credits_earned_verified"] == 0.0
    assert body["totals"]["credits_earned_preliminary"] == 8.0  # GRPH2+COMM3+WRIT3


def test_phase2b_identical_codes_different_students_isolated(client, env):
    """Same course codes, different students: grades never cross cases."""
    from app.services.grade_evidence import sync_from_preliminary_grades

    case1, stu1, pw1 = _mini_case(env, client)
    case2, stu2, pw2 = _mini_case(env, client)
    db = env["db"]

    _as(client, _login(client, stu1["username"], pw1))
    b1 = client.get(f"/api/students/{case1.id}/eligibility").json()
    assert {s["course_code"]: s for s in b1["subjects"]}["GRPH201"]["category"] == "direct_transfer"

    _as(client, _login(client, stu2["username"], pw2))
    r = client.put(f"/api/students/{case2.id}/preliminary-grades", json={
        "grades": [{"course_code": "GRPH101", "grade": "F"}]})
    assert r.status_code == 200, r.text
    b2 = client.get(f"/api/students/{case2.id}/eligibility").json()
    assert {s["course_code"]: s for s in b2["subjects"]}["GRPH201"]["category"] == "not_equivalent"

    # Case 1 unchanged by case 2's tap or sync (Phase 1 isolation).
    _as(client, _login(client, stu1["username"], pw1))
    b1b = client.get(f"/api/students/{case1.id}/eligibility").json()
    assert {s["course_code"]: s for s in b1b["subjects"]}["GRPH201"]["category"] == "direct_transfer"
    sync_from_preliminary_grades(db, case2.id)
    rec2 = _src_rec(db, case2.id, "GRPH101")
    assert rec2.evidence is not None  # sync acted on case 2 only
    rec1 = _src_rec(db, case1.id, "GRPH101")
    assert rec1.evidence is None


def test_phase2b_unqualified_eq5_and_unverified_evidence_not_recognized(client, env):
    """Unqualified Eq.5 stays None; transcribed evidence earns nothing verified."""
    from app.services.grade_evidence import sync_from_preliminary_grades

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    # Sync FIRST so the pinned fingerprint is computed over current inputs.
    sync_from_preliminary_grades(db, case.id)
    db.expire_all()
    src_rec = _src_rec(db, case.id, "GRPH101")
    _pinned_analysis(db, case, src_rec, pair_kw={
        "eq5_score": None,
        "eq5_status": "incomplete",
        "recommendation_category": "insufficient_evidence",
        "pair_status": "insufficient_evidence",
        "coverage_json": json.dumps({"status": "insufficient_evidence", "equation3": None, "equation4": None}),
    })

    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    grph = {s["course_code"]: s for s in body["subjects"]}["GRPH201"]
    assert grph["eq5_score"] is None and grph["eq5_status"] == "incomplete"
    assert grph["eq3_coverage"] is None and grph["eq3_status"] == "insufficient_evidence"
    # Synced transcription is pending-tier, never verified earned credit.
    assert grph["grade_source"] == "transcribed_evidence"
    assert body["totals"]["credits_earned_verified"] == 0.0
    assert body["totals"]["credits_officially_recognized"] == 0.0
    assert grph["confirmed"] is False


def test_phase2b_semantic_method_labels_not_interchangeable(client, env):
    """Ephemeral title match is labelled lexical; analysis method separate."""
    case, stu, pw = _mini_case(env, client)
    _as(client, _login(client, stu["username"], pw))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    subs = {s["course_code"]: s for s in body["subjects"]}
    comm = subs["COMM201"]
    assert comm["matched_by"] in ("similar_title", "partial_title", "semantic_strong")
    assert comm["title_semantic_method"] == "lexical_baseline"
    assert comm["title_semantic_score"] is not None
    # No analysis run: analysis semantic fields stay explicitly absent.
    assert comm["analysis_semantic_method"] is None


def test_phase2b_split_merge_credits_counted_once(client, env):
    """Split (1 src -> 2 targets) + merge mappings never double-count earned."""
    from app.models import CurriculumCourse

    case, stu, pw = _mini_case(env, client)
    db = env["db"]

    def _off(code):
        return (
            db.query(CurriculumCourse)
            .filter_by(course_code=code)
            .order_by(CurriculumCourse.id.desc())
            .first()
        )

    mappings = [
        _manual_mapping(db, _off("GRPH101").id, _off("COMM201").id),   # split GRPH101
        _manual_mapping(db, _off("MATH101").id, _off("CALC201").id),   # merge into CALC201
        _manual_mapping(db, _off("GRPH101").id, _off("CALC201").id),   # merge into CALC201
    ]
    try:
        _as(client, _login(client, stu["username"], pw))
        body = client.get(f"/api/students/{case.id}/eligibility").json()
        # Earned (source-side) counted once per source record: 2+3+4+3.
        assert body["totals"]["credits_earned_preliminary"] == 12.0
        assert body["totals"]["credits_earned_verified"] == 0.0
        codes = [s["course_code"] for s in body["subjects"]]
        assert codes.count("CALC201") == 1 and codes.count("COMM201") == 1
        assert body["totals"]["potential_credits_is_estimate"] is True
        assert body["totals"]["credits_officially_recognized"] == 0.0
    finally:
        for m in mappings:
            db.delete(m)
        db.commit()


def test_phase2b_stale_after_evidence_change(client, env):
    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    _pinned_analysis(db, case, _src_rec(db, case.id, "GRPH101"))
    _as(client, _login(client, stu["username"], pw))
    ok = client.get(f"/api/students/{case.id}/eligibility").json()
    assert ok["analysis_summary"]["available"] is True

    # Evidence-input change:flip a record's verified flag (in fingerprint).
    rec = _src_rec(db, case.id, "GRPH101")
    rec.verified = True
    db.commit()
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    assert body["analysis_summary"]["available"] is False
    assert body["analysis_summary"]["valid"] is False
    assert "evidence_inputs_changed" in body["analysis_summary"]["reasons"]
    grph = {s["course_code"]: s for s in body["subjects"]}["GRPH201"]
    assert grph["eq5_score"] is None and grph["eq5_status"] is None
    assert grph["eq3_status"] == "unavailable_no_valid_analysis_run"


def test_phase2b_stale_after_syllabus_change(client, env):
    from app.models import SyllabusCourse, SyllabusModule

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    _pinned_analysis(db, case, _src_rec(db, case.id, "GRPH101"))
    _as(client, _login(client, stu["username"], pw))
    ok = client.get(f"/api/students/{case.id}/eligibility").json()
    assert ok["analysis_summary"]["available"] is True

    sc = (
        db.query(SyllabusCourse)
        .filter_by(course_code="CALC201")
        .order_by(SyllabusCourse.id.desc())
        .first()
    )
    module = sc.modules[0]
    module.content = "completely changed syllabus content after the run"
    db.commit()
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    assert body["analysis_summary"]["available"] is False
    assert (
        "input_fingerprint_changed" in body["analysis_summary"]["reasons"]
        or "syllabus_or_course_inputs_changed_after_run" in body["analysis_summary"]["reasons"]
    )


def test_phase2b_stale_after_settings_and_curriculum_change(client, env):
    import json as _json

    from app.models import CurriculumVersion, Setting

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    _pinned_analysis(db, case, _src_rec(db, case.id, "GRPH101"), with_weights=True)
    _as(client, _login(client, stu["username"], pw))
    ok = client.get(f"/api/students/{case.id}/eligibility").json()
    assert ok["analysis_summary"]["available"] is True, ok["analysis_summary"]

    # Settings change: Eq.5 weights edited after the run (seed row may exist).
    setting = db.get(Setting, "equivalence_weights")
    _created_setting = setting is None
    _orig_value = setting.value_json if setting is not None else None
    if setting is None:
        setting = Setting(key="equivalence_weights", value_json="")
        db.add(setting)
    setting.value_json = _json.dumps(
        {"w_s": 0.9, "w_lo": 0.02, "w_c": 0.02, "w_w": 0.02, "w_p": 0.04})
    db.commit()
    try:
        body = client.get(f"/api/students/{case.id}/eligibility").json()
        assert body["analysis_summary"]["available"] is False
        assert (
            "input_fingerprint_changed" in body["analysis_summary"]["reasons"]
            or "settings_changed" in body["analysis_summary"]["reasons"]
            or "pair_settings_or_method_changed" in body["analysis_summary"]["reasons"]
        )
    finally:
        if _created_setting:
            db.delete(setting)
        else:
            setting.value_json = _orig_value
        db.commit()

    # Curriculum change: target version moved to a newer programme version.
    v26 = (
        db.query(CurriculumVersion)
        .filter_by(year=2026)
        .order_by(CurriculumVersion.id.desc())
        .first()
    )
    db.add(CurriculumVersion(
        programme_id=v26.programme_id, year=2027, title_original="DSAI 2027"))
    case.target_curriculum_version = "BW-2027"
    db.commit()
    body2 = client.get(f"/api/students/{case.id}/eligibility").json()
    assert body2["analysis_summary"]["available"] is False
    assert "target_curriculum_version_changed" in body2["analysis_summary"]["reasons"]


def test_phase2b_competency_gaps_eq7_ordering(client, env):
    """Stored Eq.6 gaps from the valid run drive Eq.7 bridge ordering."""
    from app.models import Competency, CompetencyGap, CompetencyRequirement
    from tests.conftest import register_env_cleanup

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    _off_new, course_new, cv_new = _target_cv(db, case, "NEW101", "Understanding Harmony", credits=2)
    _off_comm, course_comm, cv_comm = _target_cv(db, case, "COMM201", "Effective Communication and Soft Skills", credits=3)
    # Pin AFTER target CVs exist so the input fingerprint covers them.
    analysis, _pair = _pinned_analysis(db, case, _src_rec(db, case.id, "GRPH101"))
    register_env_cleanup(env, course_ids=[course_new.id, course_comm.id], version_ids=[cv_new.id, cv_comm.id])
    comp = Competency(code=f"P2B-{uuid.uuid4().hex[:8]}", name="Bridge Competency")
    db.add(comp)
    db.flush()
    req_hi = CompetencyRequirement(course_version_id=cv_comm.id, competency_id=comp.id, required_level=4, criticality=5, urgency=5)
    req_lo = CompetencyRequirement(course_version_id=cv_new.id, competency_id=comp.id, required_level=4, criticality=2, urgency=2)
    db.add_all([req_hi, req_lo])
    db.flush()
    gap_hi = CompetencyGap(case_id=case.id, competency_id=comp.id, requirement_id=req_hi.id,
                           analysis_id=analysis.id, required_level=4, demonstrated_level=1,
                           gap_status="assessed_gap", raw_gap=3.0, normalized_severity=0.75,
                           criticality=5, urgency=5, priority_score=0.9)
    gap_lo = CompetencyGap(case_id=case.id, competency_id=comp.id, requirement_id=req_lo.id,
                           analysis_id=analysis.id, required_level=4, demonstrated_level=3,
                           gap_status="assessed_gap", raw_gap=1.0, normalized_severity=0.25,
                           criticality=2, urgency=2, priority_score=0.2)
    db.add_all([gap_hi, gap_lo])
    db.commit()
    try:
        _as(client, _login(client, stu["username"], pw))
        body = client.get(f"/api/students/{case.id}/eligibility").json()
        subs = {s["course_code"]: s for s in body["subjects"]}
        assert subs["COMM201"]["category"] == "partial_bridge"
        assert subs["COMM201"]["recovery_priority"] == 0.9
        assert subs["COMM201"]["bridge_priority_rank"] == 1
        assert subs["NEW101"]["category"] == "new_subject_needed"
        assert subs["NEW101"]["recovery_priority"] == 0.2
        assert subs["NEW101"]["bridge_priority_rank"] == 2
        assert body["competency_gaps"]["available"] is True
        assert body["competency_gaps"]["count"] == 2
        assert body["competency_gaps"]["max_priority"] == 0.9
        assert body["competency_gaps"]["eq6_status"] == "ok"
    finally:
        db.delete(gap_hi)
        db.delete(gap_lo)
        db.commit()
        db.delete(req_hi)
        db.delete(req_lo)
        db.commit()
        db.delete(comp)
        db.commit()


# ----- Guided student experience (v1.3.3): server-generated case codes,
# proposed curricula, duplicate documents, analysis gating, auto-attach ---

def test_student_create_generates_case_code_and_proposed_pin(client, built, env):
    from app.models import CurriculumVersion

    db = env["db"]
    stu, pw = built["student"], built["password"]
    _as(client, _login(client, stu["username"], pw))
    versions = {
        v.year: v.id
        for v in db.query(CurriculumVersion).filter(
            CurriculumVersion.programme_id.in_(
                db.query(CurriculumVersion.programme_id)
                .filter(CurriculumVersion.year == 2023).subquery().select()
            )
        ).all()
    }
    # Fallback: resolve via the built case's programme offerings indirectly.
    if 2023 not in versions or 2026 not in versions:
        from app.models import CurriculumCourse as _CC

        off2023 = db.query(_CC).filter_by(course_code="AAA101").order_by(_CC.id.desc()).first()
        src_id = off2023.curriculum_version_id
        off2026 = db.query(_CC).filter_by(course_code="AAA101").order_by(_CC.id.asc()).first()
        versions = {2023: src_id, 2026: off2026.curriculum_version_id}
    r = client.post("/api/students", json={
        "name_or_alias": "Gui Student",
        "previous_institution": "Elig Uni",
        "target_institution": "Elig Uni",
        "programme": "B.Tech CSE DS",
        "source_curriculum_version_id": versions[2023],
        "target_curriculum_version_id": versions[2026],
    })
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["case_code"].startswith("APP-") and len(body["case_code"]) > 4
    assert body["status"] == "draft"
    # Student selection is proposed, never a reviewer pin.
    assert body["curriculum_pin_status"] == "proposed"


def test_student_proposed_curriculum_rejects_invalid_pair_and_pinned(client, built, env):
    from app.models import CurriculumVersion

    db = env["db"]
    stu, pw = built["student"], built["password"]
    _as(client, _login(client, stu["username"], pw))
    cid = built["case"].id
    v2023 = db.query(CurriculumVersion).filter_by(year=2023).order_by(CurriculumVersion.id.desc()).first()
    # Same version for both ends is invalid.
    r = client.put(f"/api/students/{cid}/proposed-curriculum", json={
        "source_curriculum_version_id": v2023.id,
        "target_curriculum_version_id": v2023.id,
    })
    assert r.status_code == 400, r.text
    # Valid pair (2023 -> 2026 of same programme as built fixtures).
    v2026 = db.query(CurriculumVersion).filter_by(year=2026).order_by(CurriculumVersion.id.desc()).first()
    r = client.put(f"/api/students/{cid}/proposed-curriculum", json={
        "source_curriculum_version_id": v2023.id,
        "target_curriculum_version_id": v2026.id,
    })
    assert r.status_code == 200, r.text
    assert r.json()["curriculum_pin_status"] == "proposed"


def test_duplicate_document_upload_returns_existing(client, built):
    import pymupdf

    _as(client, _login(client, built["student"]["username"], built["password"]))
    cid = built["case"].id
    doc = pymupdf.open()
    doc.new_page().insert_text((100, 150), "CCC201 Subject CCC201 A (8) 3")
    payload = doc.tobytes()
    kw = {"files": {"file": ("m.pdf", payload, "application/pdf")},
          "data": {"doc_type": "marksheet"}}
    r1 = client.post(f"/api/cases/{cid}/documents", **kw)
    assert r1.status_code == 201, r1.text
    r2 = client.post(f"/api/cases/{cid}/documents", **kw)
    assert r2.status_code == 200, r2.text
    assert r2.json().get("duplicate") is True
    assert r2.json()["id"] == r1.json()["id"]
    docs = client.get(f"/api/cases/{cid}/documents").json()
    assert len([d for d in docs if d["sha256"] == r1.json()["sha256"]]) == 1


def test_student_cannot_run_full_analysis(client, built):
    _as(client, _login(client, built["student"]["username"], built["password"]))
    cid = built["case"].id
    assert client.post("/api/analysis/run", json={"case_id": cid}).status_code == 403
    assert client.post("/api/analysis/ai/run", json={"case_id": cid}).status_code == 403
    # Reviewer-decision endpoints are gated the same way (gate runs before
    # any lookup, so even a guessed id gets 403, never a student write).
    assert client.post("/api/analysis/999999/recompute-coverage").status_code == 403
    assert client.post("/api/analysis/mappings/999999/resolve", json={}).status_code == 403
    assert client.post("/api/analysis/pairs/999999/prerequisites/assess", json={
        "criterion": "x", "satisfied": True, "reviewer": "x"}).status_code == 403
    assert client.post("/api/analysis/pairs/999999/prerequisites/aspects/assess", json={
        "criterion": "x", "aspect": "y", "decision": "supported", "reviewer": "x"}).status_code == 403
    # Preliminary eligibility remains available to the owning student.
    assert client.get(f"/api/students/{cid}/eligibility").status_code == 200


def test_draft_auto_attaches_detected_semester(client, built, env):
    """Extraction expands to the proposed source curriculum: subjects of a
    not-yet-attached semester are attached automatically, and unknown
    code-like subjects are preserved as unmatched for review."""
    import pymupdf

    from app.models import CurriculumVersion

    db = env["db"]
    stu, pw = built["student"], built["password"]
    _as(client, _login(client, stu["username"], pw))
    v2023 = db.query(CurriculumVersion).filter_by(year=2023).order_by(CurriculumVersion.id.desc()).first()
    v2026 = db.query(CurriculumVersion).filter_by(year=2026).order_by(CurriculumVersion.id.desc()).first()
    created = client.post("/api/students", json={
        "name_or_alias": "Auto Student",
        "previous_institution": "Elig Uni",
        "target_institution": "Elig Uni",
        "programme": "B.Tech CSE DS",
        "source_curriculum_version_id": v2023.id,
        "target_curriculum_version_id": v2026.id,
    })
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((100, 150), "CCC201 Subject CCC201 A (8) 3")
    page.insert_text((100, 220), "ZZZ999 Mystery ZZZ999 B (6) 3")
    up = client.post(
        f"/api/cases/{cid}/documents",
        files={"file": ("sem.pdf", doc.tobytes(), "application/pdf")},
        data={"doc_type": "marksheet"},
    )
    assert up.status_code == 201, up.text
    r = client.post(f"/api/students/{cid}/marksheet-drafts/{up.json()['id']}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert 2 in (body.get("auto_attached_semesters") or []), body
    assert "CCC201" in body["saved"], body
    assert any(u["course_code"] == "ZZZ999" for u in body["unmatched"]), body
    prelim = client.get(f"/api/students/{cid}/preliminary-grades").json()
    grades = {g["course_code"]: g["grade"] for g in prelim["grades"]}
    assert grades.get("CCC201") == "A"


# ----- Persistent diagnostics + printed-semester reconciliation -------------

def _proposed_case(client, built, env, name="Diag Student"):
    from app.models import CurriculumVersion

    db = env["db"]
    _as(client, _login(client, built["student"]["username"], built["password"]))
    v2023 = db.query(CurriculumVersion).filter_by(year=2023).order_by(CurriculumVersion.id.desc()).first()
    v2026 = db.query(CurriculumVersion).filter_by(year=2026).order_by(CurriculumVersion.id.desc()).first()
    created = client.post("/api/students", json={
        "name_or_alias": name,
        "previous_institution": "Elig Uni",
        "target_institution": "Elig Uni",
        "programme": "B.Tech CSE DS",
        "source_curriculum_version_id": v2023.id,
        "target_curriculum_version_id": v2026.id,
    })
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _upload_lines(client, cid, filename, lines):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    y = 120
    for line in lines:
        page.insert_text((100, y), line)
        y += 70
    up = client.post(
        f"/api/cases/{cid}/documents",
        files={"file": (filename, doc.tobytes(), "application/pdf")},
        data={"doc_type": "marksheet"},
    )
    assert up.status_code == 201, up.text
    return up.json()["id"]


def test_semester_label_parsing_variants():
    from app.services.marksheet_ocr import detect_printed_semester, parse_semester_label

    assert parse_semester_label("Semester 1")[0] == 1
    assert parse_semester_label("Semester I")[0] == 1
    assert parse_semester_label("Semester III")[0] == 3
    assert parse_semester_label("SEM-III")[0] == 3
    assert parse_semester_label("Third Semester")[0] == 3
    assert parse_semester_label("SEMESTER - 2")[0] == 2
    assert parse_semester_label("no label here") == (None, None)
    assert parse_semester_label("Session 2023-2024") == (None, None)
    boxes = [
        {"x": 10, "y": 10, "x1": 90, "y1": 24, "text": "Third"},
        {"x": 95, "y": 10, "x1": 170, "y1": 24, "text": "Semester"},
    ]
    found = detect_printed_semester(boxes)
    assert found["semester"] == 3 and found["page_number"] == 1


def test_persistent_diagnostics_and_conflict_blocks_bulk_confirm(client, built, env):
    cid = _proposed_case(client, built, env)
    d1 = _upload_lines(client, cid, "s2a.pdf", [
        "CCC201 Subject CCC201 A (8) 3",
        "ZZZ999 Mystery ZZZ999 B (6) 3",
    ])
    r1 = client.post(f"/api/students/{cid}/marksheet-drafts/{d1}").json()
    assert r1["saved"] == ["CCC201"]
    # Diagnostics are read back from durable storage (fresh GET == the
    # refresh / re-login / resume path; no session state involved).
    diag = client.get(f"/api/students/{cid}/preliminary-grades").json()["diagnostics"]
    assert any(u["course_code"] == "ZZZ999" for u in diag["unmatched"]), diag

    d2 = _upload_lines(client, cid, "s2b.pdf", ["CCC201 Subject CCC201 B (6) 3"])
    r2 = client.post(f"/api/students/{cid}/marksheet-drafts/{d2}").json()
    assert r2["conflicts"] and r2["conflicts"][0]["extracted_grade"] == "B"

    diag = client.get(f"/api/students/{cid}/preliminary-grades").json()["diagnostics"]
    assert any(c["course_code"] == "CCC201" for c in diag["conflicts"]), diag
    assert "CCC201" in diag["needs_confirmation"], diag

    # Implicit bulk confirmation (no deliberate tap) is refused and the
    # stored grade is untouched.
    blocked = client.put(f"/api/students/{cid}/preliminary-grades", json={
        "grades": [{"course_code": "CCC201", "grade": "A"}]})
    assert blocked.status_code == 409, blocked.text
    grades = {g["course_code"]: g["grade"] for g in
              client.get(f"/api/students/{cid}/preliminary-grades").json()["grades"]}
    assert grades["CCC201"] == "A"

    # A deliberate tap resolves the conflict durably.
    ok = client.put(f"/api/students/{cid}/preliminary-grades", json={
        "grades": [{"course_code": "CCC201", "grade": "B", "explicit": True}]})
    assert ok.status_code == 200, ok.text
    after = client.get(f"/api/students/{cid}/preliminary-grades").json()
    assert not [c for c in after["diagnostics"]["conflicts"] if c["course_code"] == "CCC201"]
    assert {g["course_code"]: g["grade"] for g in after["grades"]}["CCC201"] == "B"
    # Unmatched ZZZ999 is still preserved (not silently dropped).
    assert any(u["course_code"] == "ZZZ999" for u in after["diagnostics"]["unmatched"])


def test_printed_semester_conflict_holds_auto_attach(client, built, env):
    cid = _proposed_case(client, built, env, name="Sem Conflict")
    # CCC201 lives in Semester 2 of the 2023 curriculum, but the printed
    # label says Semester 1: contradiction must be surfaced, not guessed.
    d1 = _upload_lines(client, cid, "semlabel.pdf", [
        "Semester 1",
        "CCC201 Subject CCC201 A (8) 3",
    ])
    r = client.post(f"/api/students/{cid}/marksheet-drafts/{d1}").json()
    assert r["printed_semester"]["semester"] == 1, r
    assert r["semester_conflicts"], r
    assert r["semester_conflicts"][0]["evidence_semesters"] == [2]
    assert "CCC201" in r["needs_confirmation"]
    diag = client.get(f"/api/students/{cid}/preliminary-grades").json()
    codes = {s["course_code"] for s in diag["subjects"]}
    assert "CCC201" not in codes  # held: not attached to a guessed semester
    assert diag["diagnostics"]["semester_conflicts"], diag["diagnostics"]


def test_semester_detection_is_line_based_not_page_joined():
    from app.services.marksheet_ocr import detect_printed_semester

    # Examination-header line says SECOND SEMESTER; the next line starts
    # with an unrelated "8" (table/footer). Joining the whole page into
    # one string would invent "Semester 8"; line-based parsing must not.
    boxes = [
        {"x": 100, "y": 100, "x1": 700, "y1": 124, "text": "FIRST YEAR SECOND SEMESTER EXAMINATION 2023-2024"},
        {"x": 100, "y": 160, "x1": 130, "y1": 184, "text": "8"},
        {"x": 200, "y": 160, "x1": 320, "y1": 184, "text": "semesters in programme"},
    ]
    found = detect_printed_semester(boxes)
    assert found["semester"] == 2, found
    assert found["zone"] == "header"


def test_grading_legend_row_is_not_a_subject():
    from app.services.marksheet_ocr import _parse_boxes_full, parse_boxes

    # Legend-shaped row (generic token, not any specific document's text):
    # code-like token + word + fail letter + point value, but NO printed
    # credit and NO numeric marks -> not a result row.
    legend = [
        {"x": 100, "y": 100, "x1": 220, "y1": 124, "text": "UNDER40"},
        {"x": 400, "y": 100, "x1": 470, "y1": 124, "text": "Fail"},
        {"x": 600, "y": 100, "x1": 620, "y1": 124, "text": "F"},
        {"x": 800, "y": 100, "x1": 820, "y1": 124, "text": "0"},
    ]
    assert parse_boxes(legend, ["AAA101"]) == []
    # ...but the row is preserved as an ambiguous row for inspection,
    # never silently lost and never counted as a subject.
    _drafts, ambiguous = _parse_boxes_full(legend, ["AAA101"])
    assert _drafts == []
    assert ambiguous and ambiguous[0]["course_code"] == "UNDER40"
    assert ambiguous[0]["grade"] == "F"
    # A genuine unknown subject row (grade + point + credit) IS preserved.
    row = [
        {"x": 100, "y": 100, "x1": 220, "y1": 124, "text": "ZZZ999"},
        {"x": 240, "y": 100, "x1": 340, "y1": 124, "text": "Mystery"},
        {"x": 600, "y": 100, "x1": 620, "y1": 124, "text": "B"},
        {"x": 700, "y": 100, "x1": 720, "y1": 124, "text": "6"},
        {"x": 800, "y": 100, "x1": 820, "y1": 124, "text": "3"},
    ]
    drafts = parse_boxes(row, ["AAA101"])
    assert drafts and drafts[0]["course_code"] == "ZZZ999" and drafts[0]["credit"] == 3.0


def test_ambiguous_row_persists_in_diagnostics_not_subjects(client, built, env):
    # A code-like row with a grade but no credit/marks structure (e.g. an
    # unusual layout): preserved as an ambiguous row in durable
    # diagnostics, but never a subject and not an unmatched subject.
    cid = _proposed_case(client, built, env, name="Ambiguous Row")
    d1 = _upload_lines(client, cid, "amb.pdf", [
        "CCC201 Subject CCC201 A (8) 3",
        "QQQ999 Mystery QQQ999 B",
    ])
    r = client.post(f"/api/students/{cid}/marksheet-drafts/{d1}").json()
    assert r["saved"] == ["CCC201"], r
    assert any(a["course_code"] == "QQQ999" for a in r.get("ambiguous_rows") or []), r
    assert not any(u["course_code"] == "QQQ999" for u in r.get("unmatched") or []), r
    diag = client.get(f"/api/students/{cid}/preliminary-grades").json()
    assert any(a["course_code"] == "QQQ999" for a in diag["diagnostics"]["ambiguous_rows"]), diag
    assert "QQQ999" not in {s["course_code"] for s in diag["subjects"]}


def test_body_semester_mention_does_not_block_subject_evidence(client, built, env):
    import pymupdf

    cid = _proposed_case(client, built, env, name="Body Mention")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((100, 150), "CCC201 Subject CCC201 A (8) 3")
    # Unrelated mention near the foot of the page (summary/footer zone).
    page.insert_text((100, 750), "Semester 8")
    up = client.post(
        f"/api/cases/{cid}/documents",
        files={"file": ("body8.pdf", doc.tobytes(), "application/pdf")},
        data={"doc_type": "marksheet"},
    )
    assert up.status_code == 201, up.text
    r = client.post(f"/api/students/{cid}/marksheet-drafts/{up.json()['id']}").json()
    assert "CCC201" in r["saved"], r
    assert 2 in (r.get("auto_attached_semesters") or []), r
    assert not r.get("semester_conflicts"), r


def test_printed_semester_attaches_when_no_subject_evidence(client, built, env):
    cid = _proposed_case(client, built, env, name="Sem Label")
    d1 = _upload_lines(client, cid, "semonly.pdf", [
        "SEMESTER-2",
        "ZZZ999 Mystery ZZZ999 B (6) 3",
    ])
    r = client.post(f"/api/students/{cid}/marksheet-drafts/{d1}").json()
    assert r["printed_semester"]["semester"] == 2, r
    assert 2 in (r.get("auto_attached_semesters") or []), r
    diag = client.get(f"/api/students/{cid}/preliminary-grades").json()
    assert "CCC201" in {s["course_code"] for s in diag["subjects"]}


# ----- Phase 1 pipeline integration ------------------------------------------


def test_target_records_materialize_idempotently(built, env):
    """Student cases carry source records only; materialization creates the
    target scope once (idempotent), never promotes pins, never adds grades."""
    from app.models import AcademicRecord, Course, CourseVersion, CurriculumCourse
    from app.services.curriculum_pins import materialize_target_records
    from tests.conftest import register_env_cleanup

    db = env["db"]
    case = built["case"]
    assert db.query(AcademicRecord).filter_by(case_id=case.id, role="target").count() == 0
    # Target offerings need course versions to materialize records against.
    extra_courses, extra_versions = [], []
    for off in (
        db.query(CurriculumCourse)
        .filter(CurriculumCourse.curriculum_version_id.isnot(None))
        .all()
    ):
        ver = off.curriculum_version
        if ver is None or ver.year != 2026:
            continue
        course = Course(course_code=off.course_code, title=off.course_name, institution=case.target_institution)
        db.add(course)
        db.flush()
        extra_courses.append(course.id)
        cv = CourseVersion(
            course_id=course.id,
            version_label="2026",
            credits=off.credits,
            total_workload_hours=90.0,
            curriculum_version="BW-2026",
            curriculum_offering_id=off.id,
            prerequisite_status="unknown",
        )
        db.add(cv)
        db.flush()
        extra_versions.append(cv.id)
    register_env_cleanup(env, course_ids=extra_courses, version_ids=extra_versions)
    db.commit()

    pin_before = case.curriculum_pin_status
    first = materialize_target_records(db, case)
    db.commit()
    assert first["created"] == 4, first  # AAA101, BBB101, DDD101, CCC201 (sem <= 2)
    second = materialize_target_records(db, case)
    db.commit()
    assert second["created"] == 0 and second["skipped_existing"] == 4
    targets = db.query(AcademicRecord).filter_by(case_id=case.id, role="target").all()
    assert len(targets) == 4
    assert all(not t.verified for t in targets)
    assert case.curriculum_pin_status == pin_before  # never promoted


def test_shared_source_flag_and_zero_credit_evidence(client, built, env):
    """One source matching two targets is flagged shared (credits pending
    allocation, excluded from candidate carry-forward); zero-credit
    completion follows recorded evidence, never the credit value."""
    from app.models import CurriculumCourse, CurriculumVersion, Semester
    from tests.conftest import register_env_cleanup

    db = env["db"]
    case = built["case"]
    # Resolve THIS case's 2026 version via its source records' programme —
    # a bare year lookup can hit another module's imported 2026 version
    # (shared session DB), which was the order-dependent failure here.
    from app.models import AcademicRecord as _AR

    _src_rec = (
        db.query(_AR)
        .filter_by(case_id=case.id, role="source")
        .order_by(_AR.id)
        .first()
    )
    _prog_id = db.get(
        CurriculumCourse, _src_rec.course_version.curriculum_offering_id
    ).curriculum_version.programme_id
    v2026 = (
        db.query(CurriculumVersion)
        .filter_by(year=2026, programme_id=_prog_id)
        .one()
    )
    sem1 = db.query(Semester).filter_by(curriculum_version_id=v2026.id, number=1).first()

    def _offering(code, title, credits, **kw):
        off = CurriculumCourse(
            curriculum_version_id=v2026.id,
            semester_id=sem1.id,
            course_code=code,
            course_name=title,
            credits=credits,
            **kw,
        )
        db.add(off)
        db.flush()
        register_env_cleanup(env, offering_ids=[off.id])
        return off

    # Same title as the AAA101 source subject -> exact-title match on the
    # same source evidence as target AAA101.
    _offering("AAA102", "Subject AAA101", 2)
    # Matched audit target (source AUD101 exists in the built fixture? no —
    # add the source offering on the 2023 side via record-less offering is
    # not enough; instead assert the unmatched-audit evidence state here and
    # the matched state in the live-copy verification).
    _offering("AUD102", "Audit Seminar", 0, component_kind="audit", course_type="AUC", is_audit=True)
    db.commit()

    _as(client, _login(client, built["student"]["username"], built["password"]))
    body = client.get(f"/api/students/{case.id}/eligibility").json()
    subs = {s["course_code"]: s for s in body["subjects"]}
    assert subs["AAA101"]["shared_source_match"] is True
    assert subs["AAA102"]["shared_source_match"] is True
    assert subs["AAA102"]["shared_source_use_count"] == 2
    # AAA101 (3cr) + AAA102 (2cr) both pending allocation.
    assert body["totals"]["shared_source_pending_credits"] == 5
    assert body["totals"]["candidate_carry_forward_credits"] == (
        body["totals"]["transferable_credits"] + body["totals"]["potential_credits"] - 5
    )
    assert subs["AUD102"]["category"] == "audit"
    assert subs["AUD102"]["zero_credit_completion"] == "no_matched_previous_subject"


def _target_cvs_for_2026(db, case, env):
    """Create Course+CourseVersion rows for every 2026 offering (fixture)."""
    from app.models import Course, CourseVersion, CurriculumCourse
    from tests.conftest import register_env_cleanup

    courses, versions = [], []
    for off in db.query(CurriculumCourse).all():
        ver = off.curriculum_version
        if ver is None or ver.year != 2026:
            continue
        course = Course(course_code=off.course_code, title=off.course_name, institution=case.target_institution)
        db.add(course)
        db.flush()
        courses.append(course.id)
        cv = CourseVersion(
            course_id=course.id,
            version_label="2026",
            credits=off.credits,
            total_workload_hours=90.0,
            curriculum_version="BW-2026",
            curriculum_offering_id=off.id,
            prerequisite_status="unknown",
        )
        db.add(cv)
        db.flush()
        versions.append(cv.id)
    register_env_cleanup(env, course_ids=courses, version_ids=versions)
    db.commit()
    return versions


def test_materialize_reconciles_partial_target_scope(built, env):
    """Partial same-version target scope is completed, not silently kept."""
    from app.models import AcademicRecord
    from app.services.curriculum_pins import materialize_target_records

    db = env["db"]
    case = built["case"]
    cv_ids = _target_cvs_for_2026(db, case, env)
    assert len(cv_ids) == 4
    db.add(AcademicRecord(case_id=case.id, course_version_id=cv_ids[0], role="target", verified=False))
    db.commit()
    summary = materialize_target_records(db, case)
    db.commit()
    assert summary["created"] == 3, summary
    assert summary["scope_complete"] is True
    assert db.query(AcademicRecord).filter_by(case_id=case.id, role="target").count() == 4


def test_materialize_reports_stale_target_scope(built, env):
    """Target records from another curriculum version are preserved and the
    scope is explicitly reported inconsistent — nothing is added."""
    from app.models import AcademicRecord
    from app.services.curriculum_pins import materialize_target_records

    db = env["db"]
    case = built["case"]
    src = db.query(AcademicRecord).filter_by(case_id=case.id, role="source").first()
    db.add(AcademicRecord(case_id=case.id, course_version_id=src.course_version_id, role="target", verified=False))
    db.commit()
    summary = materialize_target_records(db, case)
    db.commit()
    assert summary["created"] == 0
    assert summary["inconsistent_scope"] is True
    assert summary["scope_complete"] is False
    assert db.query(AcademicRecord).filter_by(case_id=case.id, role="target").count() == 1


def test_proposed_pins_block_approval(built, env):
    """Student-proposed curricula may drive diagnostic analysis but can
    never silently become the authoritative scope of an approval."""
    from app.services.decision_service import approval_blockers

    db = env["db"]
    case = built["case"]
    case.curriculum_pin_status = "proposed"
    db.commit()
    codes = {b["code"] for b in approval_blockers(db, case, None)}
    assert "curriculum_not_confirmed" in codes
    case.curriculum_pin_status = "pinned"
    db.commit()
    codes = {b["code"] for b in approval_blockers(db, case, None)}
    assert "curriculum_not_confirmed" not in codes


def test_illustrative_competency_excluded_from_production_recovery(built, env):
    """Illustrative-demo competencies never enter production recovery
    plans unless a caller explicitly opts in (advisory pipeline only)."""
    from app.models import Competency, CompetencyGap
    from app.services.analysis_service import generate_recovery_plan

    db = env["db"]
    case = built["case"]
    tag = uuid.uuid4().hex[:8]
    comp = Competency(code=f"ILL-{tag}", name="Illustrative", is_illustrative_demo=True)
    db.add(comp)
    db.flush()
    db.add(
        CompetencyGap(
            case_id=case.id,
            competency_id=comp.id,
            required_level=4,
            demonstrated_level=1,
            gap_status="assessed_gap",
            raw_gap=3.0,
            normalized_severity=0.75,
            priority_score=0.9,
        )
    )
    db.commit()
    plan = generate_recovery_plan(db, case.id)
    assert all(item.competency_id != comp.id for item in plan.items)
    plan2 = generate_recovery_plan(db, case.id, include_illustrative=True)
    assert any(item.competency_id == comp.id for item in plan2.items)
