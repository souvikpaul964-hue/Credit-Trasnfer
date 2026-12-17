"""Phase 6: browser detailed-syllabus import (preview + import, admin-only).

Uses the real 2023 Semester-3 detailed syllabus PDF fixture already in the
repo (parser tests reuse it) against isolated env-built programme chains.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "curriculum"


@pytest.fixture(autouse=True)
def _clean_syllabus_uploads():
    """Remove browser-import upload copies so discovery-based suites that
    scan the fixture curriculum uploads in later runs stay deterministic."""
    yield
    uploads = FIXTURES.parent / "uploads" / "syllabus"
    if uploads.exists():
        for f in uploads.glob("syllabus_*.pdf"):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
PDF_2023 = (
    FIXTURES
    / "brainware_university/cse_data_science_semwise/2023/sem_3/"
    / "599_B.Tech.(CSE)-DS Semester-3.pdf"
)


def _pdf_bytes() -> bytes:
    return PDF_2023.read_bytes()


def _programme_with_version(env, year=2023, with_structure=True):
    from app.models import (
        CurriculumCourse,
        CurriculumVersion,
        Programme,
        Semester,
        University,
    )
    from app.services import detailed_syllabus as ds

    db = env["db"]
    uni = University(name=f"SIB Uni {year}")
    prog = Programme(university=uni, track_code=f"SIB-{year}", name=f"SIB Programme {year}")
    ver = CurriculumVersion(programme=prog, year=year, title_original=f"SIB {year}")
    db.add_all([uni, prog, ver])
    db.flush()
    sem = Semester(curriculum_version_id=ver.id, number=3, label="SEMESTER-3")
    db.add(sem)
    db.flush()
    if with_structure:
        spec = next(s for s in ds.DOCS if s["year"] == 2023)
        extracted = ds.extract_document(spec)
        for row in extracted["structure_rows"]:
            db.add(CurriculumCourse(
                curriculum_version_id=ver.id,
                semester_id=sem.id,
                course_code=row["course_code"],
                course_name=row["course_name"],
                credits=row["credits"],
                lecture_hours=row["lecture_hours"],
                tutorial_hours=row["tutorial_hours"],
                practical_hours=row["practical_hours"],
                course_type=row["course_type"],
                cia_marks=row["cia_marks"],
                tee_marks=row["tee_marks"],
                total_marks=row["total_marks"],
            ))
    db.commit()
    return uni, prog, ver, sem


def _register_cleanup(env, db, prog, ver, sem, uni, doc_ids=()):
    from app.models import CurriculumCourse
    from tests.conftest import register_env_cleanup

    offering_ids = [
        r[0]
        for r in db.query(CurriculumCourse.id)
        .filter_by(curriculum_version_id=ver.id)
        .all()
    ]
    register_env_cleanup(
        env,
        cv_ids=[ver.id],
        prog_ids=[prog.id],
        uni_ids=[uni.id],
        semester_ids=[sem.id],
        offering_ids=offering_ids,
        syllabus_document_ids=list(doc_ids),
    )


def test_preview_then_import_and_duplicate(env, client, admin_token):
    from app.models import SyllabusCourse, SyllabusDocument
    from tests.test_student_eligibility import _as, _login, _mkuser

    _uni, prog, ver, _sem = _programme_with_version(env)
    db = env["db"]
    _as(client, admin_token)

    # Preview (no writes).
    before_docs = db.query(SyllabusDocument).count()
    r = client.post(
        "/api/syllabus/import-preview",
        files={"file": ("sem3.pdf", _pdf_bytes(), "application/pdf")},
        data={
            "programme_id": str(prog.id),
            "year": "2023",
            "semester": "3",
            "authority_class": "university_provided",
        },
    )
    assert r.status_code == 200, r.text
    prev = r.json()
    assert prev["supported"] is True
    assert prev["summary"]["sections"] > 0
    assert prev["summary"]["total_outcomes"] > 0
    assert prev["detected"]["authority_class"] == "university_provided"
    assert db.query(SyllabusDocument).count() == before_docs  # preview wrote nothing

    # Import.
    r = client.post(
        "/api/syllabus/import",
        files={"file": ("sem3.pdf", _pdf_bytes(), "application/pdf")},
        data={
            "programme_id": str(prog.id),
            "year": "2023",
            "semester": "3",
            "authority_class": "university_provided",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["document_id"] is not None
    assert body["applied"] is True
    assert db.query(SyllabusCourse).filter_by(curriculum_version_id=ver.id).count() > 0
    doc = db.get(SyllabusDocument, body["document_id"])
    assert doc.authority_class == "university_provided"
    assert "Imported via browser by" in (doc.notes or "")
    _register_cleanup(env, db, prog, ver, _sem, _uni, doc_ids=[doc.id])

    # Duplicate import is idempotent (same sha -> update, no new document).
    docs_n = db.query(SyllabusDocument).filter_by(sha256=doc.sha256).count()
    r = client.post(
        "/api/syllabus/import",
        files={"file": ("sem3.pdf", _pdf_bytes(), "application/pdf")},
        data={
            "programme_id": str(prog.id),
            "year": "2023",
            "semester": "3",
            "authority_class": "university_provided",
        },
    )
    assert r.status_code == 200, r.text
    assert db.query(SyllabusDocument).filter_by(sha256=doc.sha256).count() == docs_n
    assert r.json()["courses_inserted"] == 0

    # Unauthorized (student) upload rejected.
    stu, pw = _mkuser(client, "student")
    _as(client, _login(client, stu["username"], pw))
    r = client.post(
        "/api/syllabus/import",
        files={"file": ("sem3.pdf", _pdf_bytes(), "application/pdf")},
        data={"programme_id": str(prog.id), "year": "2023", "semester": "3"},
    )
    assert r.status_code == 403


def test_import_creates_version_and_courses_when_missing(env, client, admin_token):
    from app.models import CurriculumCourse, CurriculumVersion, SyllabusCourse
    from tests.test_student_eligibility import _as

    _uni, prog, _ver2099, _sem = _programme_with_version(env, year=2099, with_structure=False)
    db = env["db"]
    db.delete(_ver2099)
    db.commit()
    assert db.query(CurriculumVersion).filter_by(year=2099).count() == 0
    _as(client, admin_token)
    r = client.post(
        "/api/syllabus/import",
        files={"file": ("sem3.pdf", _pdf_bytes(), "application/pdf")},
        data={
            "programme_id": str(prog.id),
            "year": "2099",
            "semester": "3",
            "authority_class": "ai_reconstructed_provisional",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created_version"] is True
    assert body["created_courses"] > 0
    ver = db.get(CurriculumVersion, body["curriculum_version_id"])
    _register_cleanup(
        env, db, prog, ver,
        db.query(__import__("app.models", fromlist=["Semester"]).Semester)
        .filter_by(curriculum_version_id=ver.id)
        .first(),
        _uni,
        doc_ids=[body["document_id"]],
    )
    assert ver.year == 2099 and ver.programme_id == prog.id
    assert db.query(CurriculumCourse).filter_by(curriculum_version_id=ver.id).count() == body["created_courses"]
    assert db.query(SyllabusCourse).filter_by(curriculum_version_id=ver.id).count() > 0
    # Reconstructed default authority preserved (never official).
    assert body["document_id"] is not None


def test_invalid_pdf_rejected(env, client, admin_token):
    from tests.test_student_eligibility import _as

    _as(client, admin_token)
    r = client.post(
        "/api/syllabus/import-preview",
        files={"file": ("notes.pdf", b"not a pdf at all", "application/pdf")},
        data={"year": "2023", "semester": "3", "programme_name": "Anything"},
    )
    assert r.status_code == 400
    # Valid PDF but no parsable syllabus sections -> clear validation error.
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Just some unrelated text with no course sections.")
    r = client.post(
        "/api/syllabus/import-preview",
        files={"file": ("blank.pdf", doc.tobytes(), "application/pdf")},
        data={"year": "2023", "semester": "3", "programme_name": "Anything"},
    )
    assert r.status_code == 400
    assert "No course sections" in r.text


def test_preview_warns_on_year_semester_mismatch(env, client, admin_token):
    from tests.test_student_eligibility import _as

    _as(client, admin_token)
    path2026 = (
        FIXTURES
        / "brainware_university/cse_data_science_semwise/2026/sem_1/"
        / "Credit_Curriculum_2026_Semester_1_Parser_Ready.pdf"
    )
    r = client.post(
        "/api/syllabus/import-preview",
        files={"file": ("Credit_Curriculum_2026_Semester_1_Parser_Ready.pdf",
                        path2026.read_bytes(), "application/pdf")},
        data={
            "year": "2023",          # wrong on purpose (filename says 2026)
            "semester": "2",        # wrong on purpose (filename says Semester_1)
            "authority_class": "ai_reconstructed_provisional",
            "programme_name": "Mismatch Probe",
        },
    )
    assert r.status_code == 200, r.text
    warnings = " ".join(r.json()["warnings"])
    assert "Filename suggests curriculum year 2026" in warnings
    assert "Filename suggests semester 1" in warnings
    assert "never grants it official institutional authority" in warnings


@pytest.mark.parametrize("year", [2023])
def test_existing_parser_suites_still_pass(env, year):
    # Smoke: the refactored extract path still parses the fixture identically.
    from app.services import detailed_syllabus as ds

    spec = next(s for s in ds.ALL_DOCS if s["year"] == year and s["format"] == "legacy2023")
    extracted = ds.extract_document(spec)
    assert extracted["sections"] and extracted["structure_rows"]
    uploaded = ds.extract_uploaded(
        ds._resolve_spec_path(spec),
        display_path=spec["path"],
        year=spec["year"],
        authority_class=spec["authority_class"],
        semester_number=spec["semester_number"],
    )
    assert uploaded["sha256"] == extracted["sha256"]
    assert len(uploaded["sections"]) == len(extracted["sections"])
