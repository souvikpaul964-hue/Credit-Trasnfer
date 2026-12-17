"""Shared pytest fixtures — isolated temp DB.

The temp database path is set at IMPORT time (before any app module is
imported) so that `app.database` can never bind to the live development
database during a test run.
"""
from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# --- Point the app at an isolated temp DB before anything imports it. ---
_TEST_DB_DIR = tempfile.mkdtemp(prefix="credit_tests_")
os.environ["ACADEMIC_DB_PATH"] = os.path.join(_TEST_DB_DIR, "test_academic.db")

# --- Isolate curriculum discovery/upload/snapshot paths in the committed
# test-fixture tree (backend/tests/fixtures/curriculum). Tests must never
# read the runtime data/curriculum tree or write uploads/snapshots there.
# A developer may point this at an external research-fixture checkout via
# the same env var instead of the in-repo fixtures.
_FIXTURE_CURRICULUM_ROOT = Path(__file__).resolve().parent / "fixtures" / "curriculum"
os.environ.setdefault("ACADEMIC_CURRICULUM_ROOT", str(_FIXTURE_CURRICULUM_ROOT))

# Phase 2: there is no fixed default admin password. Tests provision the
# bootstrap admin explicitly through this env var (isolated fixture only).
os.environ.setdefault("ACADEMIC_ADMIN_PASSWORD", "test-only-admin-pw")

# Admin bearer token for the whole session (Phase 1). Installed into every
# TestClient via a one-time __init__ patch so the 785 pre-auth Phase 0 tests
# keep passing unchanged; tests that need no/other auth clear or override the
# header themselves.
_ADMIN_TOKEN: str | None = None


def _install_admin_header(token: str) -> None:
    global _ADMIN_TOKEN
    _ADMIN_TOKEN = token
    from fastapi.testclient import TestClient

    if getattr(TestClient.__init__, "_credit_patched", False):
        return
    _orig_init = TestClient.__init__

    def _patched_init(self, app, *args, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("Authorization", f"Bearer {token}")
        kwargs["headers"] = headers
        _orig_init(self, app, *args, **kwargs)

    _patched_init._credit_patched = True  # type: ignore[attr-defined]
    TestClient.__init__ = _patched_init  # type: ignore[method-assign]


@pytest.fixture(scope="session")
def temp_db(tmp_path_factory):
    from app.database import init_db

    init_db()
    from app.seed import seed

    seed()

    # Phase 1: bootstrap the admin account and a session token for tests.
    from app import auth as auth_lib
    from app.database import SessionLocal
    from app.models import User

    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.role == "admin").first()
        if admin is None:
            admin = auth_lib.ensure_bootstrap_admin(db)
        if admin is None:
            raise RuntimeError("test DB has no admin user")
        token = auth_lib.create_session(db, admin)
    finally:
        db.close()
    _install_admin_header(token)

    return os.environ["ACADEMIC_DB_PATH"]


@pytest.fixture(scope="session")
def admin_token(temp_db) -> str:
    """Session-wide admin bearer token (also injected into TestClient)."""
    return _ADMIN_TOKEN


@pytest.fixture()
def client(temp_db):
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as c:
        yield c


def register_env_cleanup(
    env,
    *,
    case_id=None,
    course_ids=(),
    version_ids=(),
    offering_ids=(),
    semester_ids=(),
    cv_ids=(),
    prog_ids=(),
    uni_ids=(),
    syllabus_document_ids=(),
    source_ids=(),
):
    """Remove helper-created rows when the ``env`` fixture tears down.

    Phase 4 fix for the order-dependent ``test_student_gaps`` failures: test
    helpers that build their OWN curriculum chain and commit it (bypassing
    ``make_case``/``add_version`` tracking) used to leave rows behind in the
    shared session database. A leftover ``CurriculumVersion`` with
    ``year=2023``/``2026`` then made ``_offering_by_code``'s ``.one()`` raise
    ``MultipleResultsFound`` in later modules. Registering the ids here makes
    teardown delete them in dependency order (child rows first).
    """

    def _clean(db):
        from app.models import (
            Course,
            CourseVersion,
            CurriculumCourse,
            CurriculumVersion,
            Programme,
            Semester,
            StudentCase,
            SyllabusDocument,
            University,
        )

        # Syllabus documents first (cascade removes their courses): leaked
        # docs otherwise poison year-based .one() lookups in later suites.
        for _did in syllabus_document_ids:
            _doc = db.get(SyllabusDocument, _did)
            if _doc is not None:
                db.delete(_doc)
        if syllabus_document_ids:
            db.flush()

        # Curriculum sources last-created by this test (synthetic imports):
        # leftover source rows break exact-count assertions in the import
        # module regardless of run order (Phase 3 test-isolation fix).
        if source_ids:
            from app.models import CurriculumSource

            for _sid in source_ids:
                _src = db.get(CurriculumSource, _sid)
                if _src is not None:
                    db.delete(_src)  # cascades its import runs
            db.flush()

        if case_id is not None:
            case = db.get(StudentCase, case_id)
            if case is not None:
                db.delete(case)  # cascades records/evidence/analyses
            db.flush()
        groups = (
            (version_ids, CourseVersion),
            (course_ids, Course),
            (offering_ids, CurriculumCourse),
            (semester_ids, Semester),
            (cv_ids, CurriculumVersion),
            (prog_ids, Programme),
            (uni_ids, University),
        )
        for ids, model in groups:
            for i in ids:
                row = db.get(model, i)
                if row is not None:
                    db.delete(row)
        db.flush()

    env["created"].setdefault("finalizers", []).append(_clean)


# --- Lab registry cleanup (Phase 3 test-isolation fix) ----------------------------
# ``Lab`` (tests/test_phase3_end_to_end.py) registers every scenario it builds
# so teardown removes its rows from the shared session DB. That cleanup used
# to live in an autouse fixture DEFINED in test_phase3_end_to_end.py, which
# pytest only applies to that module — other modules importing ``Lab``
# (test_eq6_reconciliation) leaked curriculum/case rows into later modules.
# The registry and this session-wide autouse fixture now live here, so Lab
# cleanup applies in EVERY module and run order no longer matters.
LAB_REGISTRY: list = []


@pytest.fixture(autouse=True)
def _lab_registry_cleanup(temp_db):
    yield
    if not LAB_REGISTRY:
        return
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        for lab in list(LAB_REGISTRY):
            lab.cleanup(db)
        db.commit()
    finally:
        db.close()
        LAB_REGISTRY.clear()


@pytest.fixture()
def env(temp_db):
    """Isolated case/course factory with full teardown.

    Creates its own curriculum chain (University -> Programme ->
    CurriculumVersion -> Semester -> CurriculumCourse) when a course type is
    requested, so stored component_kind can be exercised.
    """
    from app.database import SessionLocal
    from app.models import (
        AcademicRecord,
        Analysis,
        AnalysisPair,
        AnalysisPairExclusion,
        Course,
        CourseVersion,
        CourseEquivalenceMapping,
        CurriculumCourse,
        CurriculumVersion,
        LearningOutcome,
        OutcomeMapping,
        Programme,
        Semester,
        StudentCase,
        University,
    )

    created = {
        "records": set(),
        "versions": set(),
        "courses": set(),
        "cases": [],
        "curriculum": [],
        "finalizers": [],
    }
    db = SessionLocal()
    tag = uuid.uuid4().hex[:8]
    case_seq = {"n": 0}
    offering_seq = {"n": 0}

    def make_case():
        case_seq["n"] += 1
        case = StudentCase(
            case_code=f"PAIR-{tag}-{case_seq['n']}",
            name_or_alias="Pairing Test",
            previous_institution="PT Source",
            target_institution="PT Target",
            programme="B.Tech Computer Science",
            is_illustrative_demo=True,
        )
        db.add(case)
        db.flush()
        created["cases"].append(case.id)
        return case

    def add_version(
        case,
        *,
        code,
        title,
        role,
        credits=3.0,
        workload=90.0,
        description=None,
        syllabus=None,
        prereq_status="unknown",
        prereq_text=None,
        verified=False,
        with_outcome=False,
        bloom=3,
        component_kind=None,
        is_audit=False,
        is_elective=False,
        course_type=None,
        lecture_hours=None,
        lab_hours=None,
        practical_hours=None,
        grade=None,
    ):
        course = Course(course_code=code, title=title, institution=f"PTI-{tag}")
        db.add(course)
        db.flush()
        created["courses"].add(course.id)
        cv = CourseVersion(
            course_id=course.id,
            version_label="t1",
            credits=credits,
            total_workload_hours=workload,
            description=description,
            syllabus_text=syllabus,
            prerequisites_text=prereq_text,
            prerequisite_status=prereq_status,
            lecture_hours=lecture_hours,
            lab_hours=lab_hours,
            practical_project_hours=practical_hours,
            grade=grade,
        )
        db.add(cv)
        db.flush()
        created["versions"].add(cv.id)

        if component_kind is not None or is_audit or course_type is not None:
            offering_seq["n"] += 1
            seq = offering_seq["n"]
            uni = University(name=f"PT Uni {tag}-{seq}")
            prog = Programme(
                university=uni, track_code=f"PT-{tag}-{seq}", name="B.Tech CS"
            )
            curr = CurriculumVersion(
                programme=prog, year=2026, title_original=f"PT Type {tag}-{seq}"
            )
            db.add_all([uni, prog, curr])
            db.flush()
            offering = CurriculumCourse(
                curriculum_version_id=curr.id,
                course_code=code,
                course_name=title,
                credits=credits,
                lecture_hours=lecture_hours,
                practical_hours=lab_hours,
                component_kind=component_kind or "theory",
                course_type=course_type,
                is_audit=is_audit,
                is_elective_group=is_elective,
            )
            db.add(offering)
            db.flush()
            cv.curriculum_offering_id = offering.id
            db.flush()
            created["curriculum"].append(
                (uni.id, prog.id, curr.id, None, offering.id, None)
            )
        if with_outcome:
            db.add(
                LearningOutcome(
                    course_version_id=cv.id,
                    outcome_code="CLO1",
                    description="Apply core concepts.",
                    bloom_level=bloom,
                    importance_weight=1.0,
                )
            )
        rec = AcademicRecord(
            case_id=case.id,
            course_version_id=cv.id,
            role=role,
            verified=verified,
        )
        db.add(rec)
        db.flush()
        created["records"].add(rec.id)
        return rec, cv

    def add_curriculum_pair(code_src, code_tgt):
        """University->Programme->2 CurriculumVersions->Semesters->Offerings."""
        uni = University(name=f"PT Uni {tag}-map")
        prog = Programme(university=uni, track_code=f"PT-{tag}-map", name="B.Tech CS")
        cv_src = CurriculumVersion(programme=prog, year=2019, title_original=f"PTS {tag}")
        cv_tgt = CurriculumVersion(programme=prog, year=2026, title_original=f"PTT {tag}")
        db.add_all([uni, prog, cv_src, cv_tgt])
        db.flush()
        sem_s = Semester(curriculum_version=cv_src, number=1, label="S1")
        sem_t = Semester(curriculum_version=cv_tgt, number=1, label="S1")
        db.add_all([sem_s, sem_t])
        db.flush()
        off_s = CurriculumCourse(
            curriculum_version_id=cv_src.id, semester_id=sem_s.id,
            course_code=code_src, course_name="Old Course", credits=3.0,
        )
        off_t = CurriculumCourse(
            curriculum_version_id=cv_tgt.id, semester_id=sem_t.id,
            course_code=code_tgt, course_name="New Course", credits=3.0,
        )
        db.add_all([off_s, off_t])
        db.flush()
        created["curriculum"].append(
            (uni.id, prog.id, cv_src.id, cv_tgt.id, off_s.id, off_t.id)
        )
        return off_s, off_t

    yield {
        "db": db,
        "tag": tag,
        "make_case": make_case,
        "add_version": add_version,
        "add_curriculum_pair": add_curriculum_pair,
        "created": created,
    }

    db.rollback()
    try:
        # Phase 4: rows registered by test helpers (see register_env_cleanup)
        # are removed first so no helper-built curriculum survives its test.
        for fn in list(created.get("finalizers", [])):
            fn(db)
        for case_id in created["cases"]:
            case = db.get(StudentCase, case_id)
            if case is not None:
                db.delete(case)
                db.flush()
        for vid in list(created["versions"]):
            row = db.get(CourseVersion, vid)
            if row is not None:
                db.delete(row)
        for cid in list(created["courses"]):
            row = db.get(Course, cid)
            if row is not None:
                db.delete(row)
        for uni_id, prog_id, cv_s, cv_t, off_s, off_t in created["curriculum"]:
            for oid in (off_s, off_t):
                if oid is None:
                    continue
                row = db.get(CurriculumCourse, oid)
                if row is not None:
                    db.delete(row)
            for cvid in (cv_s, cv_t):
                if cvid is None:
                    continue
                row = db.get(CurriculumVersion, cvid)
                if row is not None:
                    db.delete(row)
            row = db.get(Programme, prog_id)
            if row is not None:
                db.delete(row)
            row = db.get(University, uni_id)
            if row is not None:
                db.delete(row)
        db.commit()
    finally:
        db.close()
@pytest.fixture()
def established_grading_scale(temp_db):
    """Establish a synthetic grading scale for one test, then restore.

    Phase 2 gate: verified earned credits (eligibility + credit_metrics)
    and SGPA count only under an established (authorized) scale. Tests
    that assert verified-earned totals opt in here; tests asserting the
    unverified_scale state simply don't request it. The prior setting
    (session-shared DB) is restored afterwards.
    """
    import json as _json

    from app.database import SessionLocal
    from app.models import Setting

    db = SessionLocal()
    try:
        row = db.get(Setting, "grading_scale")
        prev = row.value_json if row is not None else None
        prev_flag = row.is_illustrative_default if row is not None else None
        payload = {
            "established": True,
            "points": {"O": 10, "A+": 9, "A": 8, "B+": 7, "B": 6, "C": 5, "P": 4, "F": 0},
            "fail_grades": ["F"],
        }
        if row is None:
            db.add(Setting(key="grading_scale", value_json=_json.dumps(payload),
                           is_illustrative_default=False))
        else:
            row.value_json = _json.dumps(payload)
            row.is_illustrative_default = False
        db.commit()
    finally:
        db.close()
    yield
    db = SessionLocal()
    try:
        row = db.get(Setting, "grading_scale")
        if prev is None:
            if row is not None:
                db.delete(row)
        else:
            row.value_json = prev
            row.is_illustrative_default = prev_flag
        db.commit()
    finally:
        db.close()


@pytest.fixture()
def syl(tmp_path):
    """Throwaway SQLite seeded with both detailed-syllabus years.

    Shared by the syllabus-import tests and the outcome-bridge demo tests so
    neither ever touches the shared test DB or the live development DB.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base
    from app.models import (
        CurriculumCourse,
        CurriculumVersion,
        Programme,
        University,
    )
    from app.services import detailed_syllabus as ds

    engine = create_engine(
        f"sqlite:///{tmp_path / 'syllabus_test.db'}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    db = Session()

    # Build the authoritative curriculum structure from the same PDFs so the
    # Phase-C validation has something real to compare against.
    for spec in ds.DOCS:
        extracted = ds.extract_document(spec)
        uni = University(name=f"Syllabus Test Uni {spec['year']}")
        prog = Programme(
            university=uni, track_code=f"SYL-{spec['year']}", name="B.Tech CS"
        )
        cv = CurriculumVersion(
            programme=prog, year=spec["year"],
            title_original=f"Syllabus Test {spec['year']}",
        )
        db.add_all([uni, prog, cv])
        db.flush()
        for row in extracted["structure_rows"]:
            db.add(CurriculumCourse(
                curriculum_version_id=cv.id,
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
        # Audit course appears as a detail section but not in the structure table.
        # (Only add it manually when the structure parse did not already
        # supply it — the AUD-n code shape is parsed since the integrity fix.)
        if "AUD-3" not in {row["course_code"] for row in extracted["structure_rows"]}:
            db.add(CurriculumCourse(
                curriculum_version_id=cv.id,
                course_code="AUD-3",
                course_name="Constitution of India",
                credits=0.0,
                course_type="AUC",
            ))
            db.flush()

    yield db
    db.close()
