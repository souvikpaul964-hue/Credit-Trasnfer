"""Student-specific academic gap analysis tests (read-only analytics).

Covers: case validation, version-pair validation, source/target role
separation, cross-case isolation, verified-vs-completion semantics, fail and
missing grade evidence, zero-credit audit classification, target-only
classification, target exclusion from earned credits, faculty-review flags,
no automatic approval, and regression of the curriculum-level transfer gaps.
"""
from __future__ import annotations

import pytest

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def imported(temp_db):
    """Import the four curriculum PDFs once for this module."""
    from app.database import SessionLocal
    from app.services.curriculum_import import import_all

    db = SessionLocal()
    try:
        yield import_all(triggered_by="test", session=db)
    finally:
        db.close()


@pytest.fixture(scope="module")
def versions(imported):
    from app.database import SessionLocal
    from app.models import CurriculumVersion

    db = SessionLocal()
    try:
        by_year = {v.year: v.id for v in db.query(CurriculumVersion).all()}
        return by_year
    finally:
        db.close()


@pytest.fixture(autouse=True)
def build_mappings(client, versions):
    """Existing advisory mapping algorithm for the 2023 -> 2026 pair."""
    r = client.post(
        "/api/curriculum/equivalence/build",
        json={"source_version_id": versions[2023], "target_version_id": versions[2026]},
    )
    assert r.status_code == 200


@pytest.fixture()
def session(imported):
    from app.database import SessionLocal

    db = SessionLocal()
    yield db
    db.close()


def _offering_by_code(db, year, code):
    from app.models import CurriculumCourse, CurriculumVersion

    v = db.query(CurriculumVersion).filter_by(year=year).one()
    for sem in v.semesters:
        for c in sem.offerings:
            if c.course_code == code:
                return c
    raise AssertionError(f"offering {code} not found in {year}")


def _version_of(db, offering):
    from app.models import CourseVersion

    cv = (
        db.query(CourseVersion)
        .filter(CourseVersion.curriculum_offering_id == offering.id)
        .one()
    )
    return cv


def _make_case(db, code):
    import uuid

    from app.models import AcademicRecord, StudentCase

    case = StudentCase(
        case_code=f"{code}-{uuid.uuid4().hex[:8]}",  # unique across tests
        name_or_alias="G. Tester",
        previous_institution="Old University",
        target_institution="Brainware University",
        programme="B.Tech",
    )
    db.add(case)
    db.flush()
    return case


def _attach(db, case, offering, role, verified=False):
    from app.models import AcademicRecord

    rec = AcademicRecord(
        case_id=case.id,
        course_version_id=_version_of(db, offering).id,
        role=role,
        verified=verified,
    )
    db.add(rec)
    db.flush()
    return rec


def _evidence(db, record, **kw):
    from app.models import AcademicResultEvidence

    ev = AcademicResultEvidence(academic_record_id=record.id, **kw)
    db.add(ev)
    db.flush()
    return ev


def _get(client, case_id, versions):
    return client.get(
        "/api/curriculum/student-gaps",
        params={
            "case_id": case_id,
            "source": versions[2023],
            "target": versions[2026],
        },
    )


@pytest.fixture()
def gap_case(session):
    """A case with: mapped pass source, unmatched pass source, fail source,
    missing-evidence source, audit source, and one uncovered target record."""
    db = session
    case = _make_case(db, "CASE-GAP-FIXTURE")
    mapped_src = _attach(db, case, _offering_by_code(db, 2023, "BSCD101"), "source", verified=True)
    _evidence(
        db,
        mapped_src,
        course_code="BSCD101",
        letter_grade="A+",
        pass_status="pass",
        credit_earned=3.0,
        source_filename="card.pdf",
        source_page=1,
    )
    # Passed but unmatched (category B).
    unmatched_src = _attach(db, case, _offering_by_code(db, 2023, "HSMCD101"), "source", verified=True)
    _evidence(
        db,
        unmatched_src,
        course_code="HSMCD101",
        letter_grade="A",
        pass_status="pass",
        credit_earned=3.0,
        source_filename="card.pdf",
        source_page=1,
    )
    fail_src = _attach(db, case, _offering_by_code(db, 2023, "BSCD102"), "source", verified=True)
    _evidence(db, fail_src, course_code="BSCD102", letter_grade="F", pass_status="fail", credit_earned=0.0)
    # Verified but no grade evidence (category E).
    _attach(db, case, _offering_by_code(db, 2023, "ESCD101"), "source", verified=True)
    _attach(db, case, _offering_by_code(db, 2023, "AUD-1"), "source", verified=True)  # zero-credit audit
    _attach(db, case, _offering_by_code(db, 2026, "BHS00001"), "target", verified=False)
    db.commit()
    return case


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_unknown_student_case(client, versions):
    r = client.get(
        "/api/curriculum/student-gaps",
        params={"case_id": 999999, "source": versions[2023], "target": versions[2026]},
    )
    assert r.status_code == 404


def test_invalid_version_pair_same(client, versions):
    r = client.get(
        "/api/curriculum/student-gaps",
        params={"case_id": 1, "source": versions[2023], "target": versions[2023]},
    )
    assert r.status_code == 400


def test_unknown_version(client):
    r = client.get(
        "/api/curriculum/student-gaps",
        params={"case_id": 1, "source": 999999, "target": 1},
    )
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Categories & role separation
# ---------------------------------------------------------------------------


def test_source_target_role_separation(client, versions, gap_case):
    r = _get(client, gap_case.id, versions)
    assert r.status_code == 200
    data = r.json()
    assert data["summary"]["source_records"] == 5
    assert data["summary"]["target_records"] == 1
    # Source-side categories never contain the target role.
    for key in (
        "potentially_equivalent",
        "unmatched_previous_courses",
        "failed_incomplete",
        "insufficient_evidence",
        "non_credit_audit",
    ):
        assert all(row["role"] == "source" for row in data[key]), key
    assert all(row["role"] == "target" for row in data["new_target_requirements"])


def test_category_membership(client, versions, gap_case):
    data = _get(client, gap_case.id, versions).json()
    assert [r["course_code"] for r in data["potentially_equivalent"]] == ["BSCD101"]
    assert [r["course_code"] for r in data["failed_incomplete"]] == ["BSCD102"]
    assert [r["course_code"] for r in data["non_credit_audit"]] == ["AUD-1"]
    assert [r["course_code"] for r in data["new_target_requirements"]] == ["BHS00001"]
    # Verified-but-no-evidence source lands in E (verified does not imply passed).
    assert [r["course_code"] for r in data["insufficient_evidence"]] == ["ESCD101"]
    e_row = data["insufficient_evidence"][0]
    assert e_row["verified"] is True
    assert e_row["pass_status"] is None
    # The passed-but-unmatched source is B, not E.
    assert [r["course_code"] for r in data["unmatched_previous_courses"]] == ["HSMCD101"]


def test_cross_case_isolation(client, versions, session, gap_case):
    other = _make_case(session, "CASE-GAP-OTHER")
    _attach(session, other, _offering_by_code(session, 2023, "BSCD201"), "source", verified=True)
    session.commit()
    data = _get(client, gap_case.id, versions).json()
    codes = [
        row["course_code"]
        for key in (
            "potentially_equivalent",
            "unmatched_previous_courses",
            "new_target_requirements",
            "failed_incomplete",
            "insufficient_evidence",
            "non_credit_audit",
        )
        for row in data[key]
    ]
    assert "BSCD201" not in codes
    assert data["summary"]["source_records"] == 5
    # The other case analyses independently.
    data2 = _get(client, other.id, versions).json()
    assert data2["summary"]["source_records"] == 1


def test_verified_does_not_imply_passed(client, versions, session):
    case = _make_case(session, "CASE-GAP-VERIFIED")
    _attach(session, case, _offering_by_code(session, 2023, "BSCD201"), "source", verified=True)
    session.commit()
    data = _get(client, case.id, versions).json()
    assert data["summary"]["potentially_equivalent"] == 0
    assert data["summary"]["unmatched_previous_courses"] == 0
    assert data["summary"]["failed_incomplete"] == 0
    assert data["summary"]["insufficient_evidence"] == 1


def test_failed_grade_evidence(client, versions, session):
    case = _make_case(session, "CASE-GAP-FAIL")
    rec = _attach(session, case, _offering_by_code(session, 2023, "ESCD101"), "source", verified=True)
    _evidence(session, rec, course_code="ESCD101", letter_grade="F(T)", pass_status="fail")
    session.commit()
    data = _get(client, case.id, versions).json()
    assert data["summary"]["failed_incomplete"] == 1
    assert data["failed_incomplete"][0]["letter_grade"] == "F(T)"
    assert data["failed_incomplete"][0]["pass_status"] == "fail"


def test_missing_grade_evidence_row(client, versions, session):
    case = _make_case(session, "CASE-GAP-NOEVIDENCE")
    rec = _attach(session, case, _offering_by_code(session, 2023, "ESCD201"), "source", verified=False)
    _evidence(session, rec, course_code="ESCD201", letter_grade=None, pass_status=None)
    session.commit()
    data = _get(client, case.id, versions).json()
    assert data["summary"]["insufficient_evidence"] == 1
    assert data["insufficient_evidence"][0]["pass_status"] is None
    assert data["summary"]["earned_credits_pass_evidence"] == 0.0


def test_zero_credit_audit_not_failed(client, versions, gap_case):
    data = _get(client, gap_case.id, versions).json()
    audit = data["non_credit_audit"][0]
    assert audit["course_code"] == "AUD-1"
    assert audit["credits"] == 0
    assert audit["pass_status"] is None
    # Never counted as failed or incomplete.
    assert all(r["course_code"] != "AUD-1" for r in data["failed_incomplete"])
    assert all(r["course_code"] != "AUD-1" for r in data["insufficient_evidence"])


def test_target_only_is_advisory_not_deficiency(client, versions, gap_case):
    data = _get(client, gap_case.id, versions).json()
    row = data["new_target_requirements"][0]
    assert row["course_code"] == "BHS00001"
    assert row["advisory"] is True
    assert row["confirmed_deficiency"] is False
    assert row["requires_faculty_review"] is True
    assert row["auto_approved"] is False


def test_target_records_excluded_from_earned_credits(client, versions, gap_case, session):
    before = _get(client, gap_case.id, versions).json()["summary"]["earned_credits_pass_evidence"]
    # Even if a target record had evidence, it must never count as earned.
    tgt_rec = next(r for r in gap_case.records if r.role == "target")
    _evidence(
        session,
        tgt_rec,
        course_code="BHS00001",
        letter_grade="A",
        pass_status="pass",
        credit_earned=99.0,
    )
    session.commit()
    data = _get(client, gap_case.id, versions).json()
    assert data["summary"]["earned_credits_pass_evidence"] == before
    assert before == 6.0  # BSCD101 3.0 + HSMCD101 3.0; F/audit/no-evidence excluded
    assert data["summary"]["target_credits_not_counted"] > 0


def test_faculty_review_required_no_auto_approval(client, versions, gap_case):
    data = _get(client, gap_case.id, versions).json()
    assert data["faculty_approval_required"] is True
    assert data["auto_approved"] is False
    assert data["content_status"] == "pending_detailed_syllabus"
    assert data["potentially_equivalent"], "expected at least one A row"
    for row in data["potentially_equivalent"]:
        assert row["requires_faculty_review"] is True
        assert row["auto_approved"] is False
        assert row["content_status"] == "pending_detailed_syllabus"
        assert row["targets"], "A row must carry its potential targets"
        for t in row["targets"]:
            assert t["requires_faculty_review"] is True
            assert t["auto_approved"] is False
            assert t["content_status"] == "pending_detailed_syllabus"


def test_unmatched_source_is_not_backlog(client, versions, gap_case):
    data = _get(client, gap_case.id, versions).json()
    row = next(r for r in data["unmatched_previous_courses"] if r["course_code"] == "HSMCD101")
    assert row["classification"] == "B"
    assert "not a student backlog" in row["reason"].lower()
    assert row["targets"] == []


def test_earned_credits_match_pass_evidence_only(client, versions, gap_case):
    data = _get(client, gap_case.id, versions).json()
    # Source pass evidence: BSCD101 3.0 + HSMCD101 3.0 (F, audit, no-evidence excluded).
    assert data["summary"]["earned_credits_pass_evidence"] == 6.0


# ---------------------------------------------------------------------------
# Regression: curriculum-level transfer gaps unchanged
# ---------------------------------------------------------------------------


def test_curriculum_transfer_gaps_regression(client, versions):
    r = client.get(
        "/api/curriculum/transfer-gaps",
        params={"source": versions[2023], "target": versions[2026]},
    )
    assert r.status_code == 200
    data = r.json()
    assert "faculty review" in data["disclaimer"]
    assert data["summary"]["gaps"] >= 0
    for row in data["gaps"]:
        assert row["credits"] > 0
    # The curriculum-level payload has NO case/student fields at all.
    assert "case" not in data and "case_id" not in data


def test_equivalence_build_still_idempotent(client, versions):
    r = client.post(
        "/api/curriculum/equivalence/build",
        json={"source_version_id": versions[2023], "target_version_id": versions[2026]},
    )
    assert r.status_code == 200
    assert r.json()["created"] == 0


# ---------------------------------------------------------------------------
# Section G — zero-credit target non-credit / audit / GPC courses
# ---------------------------------------------------------------------------


def test_zero_credit_target_in_g_not_c(client, versions, session, gap_case):
    """Zero-credit target offerings belong to G, never to C."""
    baum = _offering_by_code(session, 2026, "BAU00004")  # Yoga and Sports, 0 cr, audit
    assert baum.credits == 0 or baum.is_audit
    _attach(session, gap_case, baum, "target", verified=False)
    session.commit()

    data = _get(client, gap_case.id, versions).json()
    g_codes = [r["course_code"] for r in data["target_non_credit_audit"]]
    c_codes = [r["course_code"] for r in data["new_target_requirements"]]

    assert "BAU00004" in g_codes
    assert "BAU00004" not in c_codes
    # Positive-credit target-only course stays in C.
    assert "BHS00001" in c_codes
    assert "BHS00001" not in g_codes

    g_row = next(r for r in data["target_non_credit_audit"] if r["course_code"] == "BAU00004")
    assert g_row["classification"] == "G"
    assert g_row["role"] == "target"
    assert g_row["semester"] == 1
    assert g_row["credits"] == 0
    assert g_row["course_type"] == "audit"
    # Never failed, incomplete or a confirmed deficiency.
    assert g_row["advisory"] is True
    assert g_row["confirmed_deficiency"] is False
    assert all(r["course_code"] != "BAU00004" for r in data["failed_incomplete"])
    assert all(r["course_code"] != "BAU00004" for r in data["insufficient_evidence"])
    # Summary counts update dynamically (no hardcoded totals).
    assert data["summary"]["target_non_credit_audit"] == len(
        data["target_non_credit_audit"]
    )
    assert data["summary"]["new_target_requirements"] == len(
        data["new_target_requirements"]
    )


def test_positive_credit_target_only_remains_in_c(client, versions, gap_case):
    data = _get(client, gap_case.id, versions).json()
    c_row = next(
        r for r in data["new_target_requirements"] if r["course_code"] == "BHS00001"
    )
    assert c_row["credits"] > 0
    assert c_row["classification"] == "C"
    assert c_row["advisory"] is True
    assert c_row["confirmed_deficiency"] is False
    assert c_row["requires_faculty_review"] is True
    assert c_row["auto_approved"] is False
    assert all(r["course_code"] != "BHS00001" for r in data["target_non_credit_audit"])


def test_target_audit_never_increases_earned_credits(
    client, versions, session, gap_case
):
    before = _get(client, gap_case.id, versions).json()["summary"][
        "earned_credits_pass_evidence"
    ]
    baum = _offering_by_code(session, 2026, "BAU00004")
    tgt = _attach(session, gap_case, baum, "target", verified=False)
    _evidence(
        session,
        tgt,
        course_code="BAU00004",
        letter_grade="A",
        pass_status="pass",
        credit_earned=99.0,
    )
    session.commit()
    data = _get(client, gap_case.id, versions).json()
    # Even with pass evidence attached, a target record never adds earned credits.
    assert data["summary"]["earned_credits_pass_evidence"] == before
    assert before == 6.0
    assert data["summary"]["target_non_credit_audit"] >= 1


def test_source_audit_classification_unchanged(client, versions, gap_case):
    """Section F keeps source audits; Section G holds only target rows."""
    data = _get(client, gap_case.id, versions).json()
    f_codes = [r["course_code"] for r in data["non_credit_audit"]]
    assert f_codes == ["AUD-1"]
    assert all(r["role"] == "source" for r in data["non_credit_audit"])
    assert all(r["classification"] == "F" for r in data["non_credit_audit"])
    assert data["summary"]["non_credit_audit"] == len(f_codes)
    # G (when present) holds only target-role rows.
    for row in data["target_non_credit_audit"]:
        assert row["role"] == "target"
        assert row["classification"] == "G"
        assert row["confirmed_deficiency"] is False


# ---------------------------------------------------------------------------
# Section H — GPC / qualifying courses stay GPC (never reclassified as audit)
# ---------------------------------------------------------------------------


def test_gpc_course_lands_in_section_h_not_audit(client, versions, session, gap_case):
    """A zero-credit GPC course is tracked in H — never in F, G, C or E."""
    gpc = _offering_by_code(session, 2026, "UGPC0001")  # GPC, 0 cr
    assert gpc.credits == 0
    assert gpc.course_type == "GPC"
    assert not gpc.is_audit
    _attach(session, gap_case, gpc, "target", verified=False)
    session.commit()

    data = _get(client, gap_case.id, versions).json()
    h_codes = [r["course_code"] for r in data["gpc_courses"]]
    assert "UGPC0001" in h_codes

    h_row = next(r for r in data["gpc_courses"] if r["course_code"] == "UGPC0001")
    assert h_row["classification"] == "H"
    assert h_row["role"] == "target"
    assert h_row["credits"] == 0
    assert h_row["credit_category"] == "gpc"
    assert h_row["advisory"] is True
    assert h_row["confirmed_deficiency"] is False
    assert h_row["requires_faculty_review"] is True
    assert h_row["auto_approved"] is False

    # Never inside the audit lists, requirements, or the evidence sections.
    for key in (
        "non_credit_audit",
        "target_non_credit_audit",
        "new_target_requirements",
        "failed_incomplete",
        "insufficient_evidence",
    ):
        assert all(r["course_code"] != "UGPC0001" for r in data[key]), key

    assert data["summary"]["gpc_courses"] == len(data["gpc_courses"])


def test_gpc_never_adds_earned_credits(client, versions, session, gap_case):
    """Even with pass evidence a GPC course adds no earned credit."""
    before = _get(client, gap_case.id, versions).json()["summary"][
        "earned_credits_pass_evidence"
    ]
    gpc = _offering_by_code(session, 2026, "UGPC0001")
    tgt = _attach(session, gap_case, gpc, "target", verified=False)
    _evidence(
        session,
        tgt,
        course_code="UGPC0001",
        letter_grade="A",
        pass_status="pass",
        credit_earned=99.0,
    )
    session.commit()
    data = _get(client, gap_case.id, versions).json()
    assert data["summary"]["earned_credits_pass_evidence"] == before
    assert before == 6.0
    assert any(r["course_code"] == "UGPC0001" for r in data["gpc_courses"])
