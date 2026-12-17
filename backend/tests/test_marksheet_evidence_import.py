"""Grade-card evidence import: matching, conflicts, idempotency, boundaries.

Focused tests for the controlled marksheet->AcademicRecord evidence workflow:
exact matching (code + curriculum year + semester + printed credits), conflict
detection, zero-credit audit exclusion, insert-only/idempotent import,
transcription-vs-verification separation, and the untouched pass-state gate.
"""
from __future__ import annotations

import pytest

from app.services.marksheet_evidence import (
    import_marksheet_evidence,
    preview_marksheet_evidence,
)


def _fixture(env, *, printed, case_code="MS-TEST", prelim_grades=None):
    """Build a case whose SOURCE records mirror the printed grade cards.

    Also seeds this case's per-case preliminary transcription rows (the
    runtime source for preview/import) from ``prelim_grades`` merged over
    the synthetic defaults for the MS101/MS102 fixture codes.
    """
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
    import uuid

    tag = uuid.uuid4().hex[:8]
    uni = University(name=f"MS Uni {tag}")
    prog = Programme(university=uni, track_code=f"MS-{tag}", name="B.Tech CS")
    curr = CurriculumVersion(programme=prog, year=2023, title_original=f"MS 2023 {tag}")
    db.add_all([uni, prog, curr])
    db.flush()
    semesters = {}
    for n in (1, 2, 3):
        sem = Semester(curriculum_version=curr, number=n, label=f"SEMESTER-{n}")
        db.add(sem)
        db.flush()
        semesters[n] = sem
    tgt_uni = University(name=f"MS Target Uni {tag}")
    tgt_prog = Programme(university=tgt_uni, track_code=f"MS-T-{tag}", name="B.Tech CS")
    tgt_curr = CurriculumVersion(
        programme=tgt_prog, year=2026, title_original=f"MS 2026 {tag}"
    )
    db.add_all([tgt_uni, tgt_prog, tgt_curr])
    db.flush()
    tgt_sem = Semester(curriculum_version=tgt_curr, number=1, label="SEMESTER-1")
    db.add(tgt_sem)
    db.flush()
    case = StudentCase(
        case_code=f"{case_code}-{tag}",
        name_or_alias="Marksheet Test",
        previous_institution="MS Previous",
        target_institution="MS Target",
        programme="B.Tech CS",
        is_illustrative_demo=True,
    )
    db.add(case)
    db.flush()

    records = {}
    course_ids: list[int] = []
    version_ids: list[int] = []
    offering_ids: list[int] = []
    for item in printed:
        code = item["code"]
        role = item.get("role", "source")
        course = Course(
            course_code=code,
            title=item.get("name") or code,
            institution="MS Previous" if role == "source" else "MS Target",
        )
        db.add(course)
        db.flush()
        course_ids.append(course.id)
        if role == "source":
            sem_id = semesters[item["semester"]].id
            curr_id = curr.id
            cv_label = "2023"
            curr_str = "BW-2023"
        else:
            sem_id = tgt_sem.id
            curr_id = tgt_curr.id
            cv_label = "2026"
            curr_str = "BW-2026"
        off = CurriculumCourse(
            curriculum_version_id=curr_id,
            semester_id=sem_id,
            course_code=code,
            course_name=item.get("name") or code,
            credits=item.get("record_credits", item.get("credit")),
        )
        db.add(off)
        db.flush()
        offering_ids.append(off.id)
        cv = CourseVersion(
            course_id=course.id,
            version_label=cv_label,
            credits=item.get("record_credits", item.get("credit")),
            total_workload_hours=90.0,
            curriculum_version=curr_str,
            curriculum_offering_id=off.id,
            prerequisite_status="unknown",
        )
        db.add(cv)
        db.flush()
        version_ids.append(cv.id)
        rec = AcademicRecord(
            case_id=case.id,
            course_version_id=cv.id,
            role=role,
            verified=False,
        )
        db.add(rec)
        db.flush()
        records[f"{code}|{role}"] = rec
    # Per-case transcription rows (office entry) for credit-bearing source
    # subjects named in the grade map. Audit/zero-credit items get none,
    # mirroring subjects not printed on a grade card.
    grade_map = {"MS101": "A", "MS102": "B+"}
    if prelim_grades:
        grade_map.update(prelim_grades)
    for item in printed:
        if item.get("role", "source") != "source":
            continue
        code = item["code"]
        if code not in grade_map:
            continue
        if (item.get("record_credits", item.get("credit")) or 0) <= 0:
            continue
        db.add(
            PreliminaryGrade(
                case_id=case.id,
                academic_record_id=records[f"{code}|source"].id,
                course_code=code,
                grade=grade_map[code],
                source="office_entry",
                printed_credit=item["credit"],
                semester_number=item.get("printed_semester", item["semester"]),
            )
        )
    db.commit()
    # Phase 4: register the committed MS curriculum chains (2023 + 2026) for
    # env teardown so they cannot leak into later modules' year lookups.
    from tests.conftest import register_env_cleanup

    register_env_cleanup(
        env,
        case_id=case.id,
        course_ids=course_ids,
        version_ids=version_ids,
        offering_ids=offering_ids,
        semester_ids=[s.id for s in semesters.values()] + [tgt_sem.id],
        cv_ids=[curr.id, tgt_curr.id],
        prog_ids=[prog.id, tgt_prog.id],
        uni_ids=[uni.id, tgt_uni.id],
    )
    return case, records


# Synthetic fixtures only — no real student transcription file is read.


# Per-case transcription is seeded by _fixture (preliminary_grades);
# there is no global extraction fixture anymore (M7).


def test_preview_matches_exactly_and_excludes_zero_credit_audits(env):
    case, records = _fixture(
        env,
        printed=[
            {"code": "MS101", "name": "Programming Fundamentals", "credit": 3.0, "semester": 1},
            {"code": "MS102", "name": "Calculus", "credit": 4.0, "semester": 1},
            {
                "code": "AUD-1",
                "name": "Yoga and Sports",
                "credit": 0.0,
                "record_credits": 0.0,
                "semester": 1,
            },
        ],
    )
    db = env["db"]
    p = preview_marksheet_evidence(db, case.id)
    assert p["available"] is True
    assert p["expected_matches"] == 2
    assert p["totals"]["importable_count"] == 2
    assert p["totals"]["matchable_credit_total"] == 7.0
    assert p["totals"]["excluded_audit_count"] == 1
    audit = p["excluded_audits"][0]
    assert audit["course_code"] == "AUD-1"
    assert "zero-credit" in audit["reason"]
    # the audit record never appears as a match and has no evidence
    assert all(m["course_code"] != "AUD-1" for m in p["matches"])
    assert records["AUD-1|source"].evidence is None


def test_credit_and_semester_conflicts_are_not_importable(env):
    case, records = _fixture(
        env,
        printed=[
            {
                "code": "MS101",
                "name": "Programming Fundamentals",
                "credit": 3.0,
                "record_credits": 2.0,
                "semester": 1,
            },
            {
                "code": "MS102",
                "name": "Calculus",
                "credit": 4.0,
                "semester": 2,
                "printed_semester": 1,
            },
        ],
    )
    db = env["db"]
    p = preview_marksheet_evidence(db, case.id)
    by_code = {m["course_code"]: m for m in p["matches"]}
    assert by_code["MS101"]["status"] == "conflict"
    assert any("credit mismatch" in i for i in by_code["MS101"]["issues"])
    assert by_code["MS101"]["importable"] is False
    assert by_code["MS102"]["status"] == "conflict"
    assert any("semester mismatch" in i for i in by_code["MS102"]["issues"])
    # even an explicit confirmation cannot import a conflict
    result = import_marksheet_evidence(db, case.id, ["MS101", "MS102"], "pytest reviewer")
    assert result["imported"] == 0
    assert result["blocked"] == 2
    assert records["MS101|source"].evidence is None


def test_import_is_insert_only_idempotent_and_keeps_records_unverified(env):
    case, records = _fixture(
        env,
        printed=[
            {"code": "MS101", "name": "Programming Fundamentals", "credit": 3.0, "semester": 1},
            {"code": "MS102", "name": "Calculus", "credit": 4.0, "semester": 1},
        ],
    )
    db = env["db"]
    result = import_marksheet_evidence(db, case.id, ["MS101", "MS102"], "pytest reviewer")
    assert result["imported"] == 2
    ev = records["MS101|source"].evidence
    assert ev is not None
    assert ev.letter_grade == "A"
    assert ev.grade_point == 8
    assert ev.credit_earned == 3.0
    assert ev.pass_status == "pass"
    assert ev.provenance == "marksheet-transcribed"
    assert ev.verification_state == "marksheet_transcribed"
    assert ev.imported_by == "pytest reviewer"
    assert ev.source_pdf_path is None and ev.source_filename is None
    # transcription is not verification
    assert records["MS101|source"].verified is False

    # repeat import -> no duplicates, no overwrite
    result2 = import_marksheet_evidence(db, case.id, ["MS101", "MS102"], "pytest reviewer")
    assert result2["imported"] == 0
    assert result2["skipped_existing"] == 2
    db.expire_all()
    ev2 = db.get(type(ev), ev.id)
    assert ev2.letter_grade == "A"
    assert ev2.imported_by == "pytest reviewer"
    assert db.query(type(ev)).filter(type(ev).academic_record_id == records["MS101|source"].id).count() == 1


def test_pass_state_gate_is_unchanged_by_transcription(env):
    from app.services.grade_evidence import verified_pass_state

    case, records = _fixture(
        env,
        printed=[
            {"code": "MS101", "name": "Programming Fundamentals", "credit": 3.0, "semester": 1}
        ],
    )
    db = env["db"]
    import_marksheet_evidence(db, case.id, ["MS101"], "pytest reviewer")
    rec = records["MS101|source"]
    db.refresh(rec)
    passed, basis = verified_pass_state(rec, rec.course_version, rec.evidence)
    assert passed is False
    assert basis == "record unverified"
    # human verification unlocks the EXISTING gate (no gate change)
    rec.verified = True
    db.commit()
    db.refresh(rec)
    passed, basis = verified_pass_state(rec, rec.course_version, rec.evidence)
    assert passed is True
    assert "printed pass grade" in basis


def test_target_records_never_receive_evidence(env):
    case, records = _fixture(
        env,
        printed=[
            {"code": "MS101", "name": "Programming Fundamentals", "credit": 3.0, "semester": 1},
            {
                "code": "MS101",
                "name": "Programming Fundamentals",
                "credit": 3.0,
                "semester": 1,
                "role": "target",
            },
        ],
    )
    db = env["db"]
    p = preview_marksheet_evidence(db, case.id)
    # TARGET records are never match candidates (only SOURCE records are)
    assert p["matches"][0]["status"] == "exact_match"
    result = import_marksheet_evidence(db, case.id, ["MS101"], "pytest reviewer")
    assert result["imported"] == 1
    source_rec = next(r for r in records.values() if r.role == "source")
    target_rec = next(r for r in records.values() if r.role == "target")
    assert source_rec.evidence is not None
    assert target_rec.evidence is None


def test_per_case_transcription_isolated_between_students(env):
    """Same codes, different grades: each case previews/imports only its own.

    Regression for M7: preview/import must never borrow another student's
    transcription, and importing one case must not mark the other's rows.
    """
    printed = [
        {"code": "SYN101", "name": "Synthetic Biology", "credit": 3.0, "semester": 1},
        {"code": "SYN102", "name": "Synthetic Chemistry", "credit": 4.0, "semester": 1},
    ]
    case_a, records_a = _fixture(
        env, printed=printed, case_code="MS-A",
        prelim_grades={"SYN101": "A", "SYN102": "B+"},
    )
    case_b, records_b = _fixture(
        env, printed=printed, case_code="MS-B",
        prelim_grades={"SYN101": "F", "SYN102": "C"},
    )
    db = env["db"]

    pa = preview_marksheet_evidence(db, case_a.id)
    pb = preview_marksheet_evidence(db, case_b.id)
    assert pa["available"] is True and pb["available"] is True
    ga = {m["course_code"]: m["printed_grade"] for m in pa["matches"]}
    gb = {m["course_code"]: m["printed_grade"] for m in pb["matches"]}
    assert ga == {"SYN101": "A", "SYN102": "B+"}
    assert gb == {"SYN101": "F", "SYN102": "C"}
    assert pa["totals"]["importable_count"] == 2
    assert pb["totals"]["importable_count"] == 2

    ra = import_marksheet_evidence(db, case_a.id, ["SYN101", "SYN102"], "reviewer-a")
    assert ra["imported"] == 2

    # B is unaffected by A's import: still importable, own grades.
    pb2 = preview_marksheet_evidence(db, case_b.id)
    assert pb2["totals"]["already_imported_count"] == 0
    assert pb2["totals"]["importable_count"] == 2

    rb = import_marksheet_evidence(db, case_b.id, ["SYN101", "SYN102"], "reviewer-b")
    assert rb["imported"] == 2
    db.expire_all()
    assert records_a["SYN101|source"].evidence.letter_grade == "A"
    assert records_a["SYN102|source"].evidence.letter_grade == "B+"
    assert records_b["SYN101|source"].evidence.letter_grade == "F"
    assert records_b["SYN102|source"].evidence.letter_grade == "C"


def test_preview_unavailable_without_case_transcription(env):
    """No preliminary grades and no evidence -> explicit unavailable state."""
    case, _records = _fixture(
        env,
        printed=[
            {"code": "SYN101", "name": "Synthetic Biology", "credit": 3.0, "semester": 1},
        ],
        prelim_grades={},
    )
    # _fixture default map only seeds MS101/MS102, so SYN101 stays unseeded.
    p = preview_marksheet_evidence(env["db"], case.id)
    assert p["available"] is False
    assert "No marksheet grades added yet" in p["message"]
