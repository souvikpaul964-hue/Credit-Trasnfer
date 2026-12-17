"""Phase C: curriculum import tests (real PDFs -> temp DB -> bridge).

Verifies idempotency (sha256), force re-import, bridge rows for analysis,
provenance, the 2023 source discrepancy report, and that nothing is
fabricated (no syllabus/outcomes, no equivalence claims, PDFs untouched).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.services.curriculum_extraction import discover_pdfs
from app.services.curriculum_import import SNAPSHOT_DIR, import_all

EXPECTED_COURSES = {2023: 65, 2024: 60, 2025: 66, 2026: 69}
EXPECTED_OPTIONS = {2023: 39, 2024: 18, 2025: 18, 2026: 18}


@pytest.fixture(scope="module")
def imported(temp_db):
    """Import all four PDFs once for this module (session temp DB).

    Phase 2: the unified track is administrator configuration, not a
    production default — this synthetic fixture configures it explicitly
    (test-only institution data) before importing.
    """
    import json as _json

    from app.database import SessionLocal
    from app.models import Setting

    db = SessionLocal()
    try:
        entry = [
            {
                "track_code": "CSE-DS-DSAI",
                "name": "B.Tech CSE - Data Science / Data Science & AI (unified track)",
                "university_contains": "brainware",
                "title_contains_any": ["data science"],
            }
        ]
        row = db.query(Setting).filter_by(key="unified_tracks").first()
        if row is None:
            row = Setting(key="unified_tracks", value_json=_json.dumps(entry), is_illustrative_default=False)
            db.add(row)
        else:
            row.value_json = _json.dumps(entry)
            row.is_illustrative_default = False
        db.commit()
        results = import_all(triggered_by="test", session=db)
        yield results
    finally:
        db.close()


@pytest.fixture(scope="module")
def db(imported):
    from app.database import SessionLocal

    session = SessionLocal()
    yield session
    session.close()


def _version(db, year):
    from app.models import CurriculumVersion

    return db.query(CurriculumVersion).filter_by(year=year).one()


# ---------------------------------------------------------------------------
# First import
# ---------------------------------------------------------------------------


def test_all_pdfs_imported(imported):
    assert len(imported) == 4
    assert all(r.status == "imported" for r in imported), [
        (r.source_path, r.status, r.message) for r in imported
    ]
    by_year = {int(p.split("/")[-2]): r for p, r in ((r.source_path, r) for r in imported)}
    for year, count in EXPECTED_COURSES.items():
        assert by_year[year].courses_imported == count
        assert by_year[year].semesters_imported == 8
        assert by_year[year].options_imported == EXPECTED_OPTIONS[year]


def test_structure_row_counts(db, imported):
    from app.models import (
        CurriculumCourse,
        CurriculumVersion,
        ElectiveGroup,
        ElectiveOption,
        Semester,
    )

    assert db.query(CurriculumVersion).count() == 4
    assert db.query(Semester).count() == 32
    assert db.query(CurriculumCourse).count() == sum(EXPECTED_COURSES.values())
    assert db.query(ElectiveGroup).count() == 11 + 6 + 6 + 6
    assert db.query(ElectiveOption).count() == sum(EXPECTED_OPTIONS.values())


def test_university_programme_versions(db):
    from app.models import Programme, University

    uni = db.query(University).one()
    assert uni.name == "BRAINWARE UNIVERSITY"
    assert uni.address_text
    prog = db.query(Programme).one()
    assert prog.track_code == "CSE-DS-DSAI"
    titles = {
        v.year: v.title_original
        for v in prog.curriculum_versions
    }
    assert sorted(titles) == [2023, 2024, 2025, 2026]
    for year, title in titles.items():
        assert title.startswith("Bachelor of Technology")
        assert str(year) in title
    assert "Data Science & Artificial Intelligence" in titles[2026]


def test_validation_json_per_version(db):
    for year in (2023, 2024, 2025, 2026):
        v = _version(db, year)
        val = json.loads(v.validation_json)
        assert all(row["match"] for row in val["per_semester"]), year
        assert val["warnings"] == []
        assert val["footer_matches_semester_credits"] is True
        assert val["footer_declared_credits"] == v.declared_total_credits
    # 2023: source discrepancy reported, never "fixed".
    v23 = json.loads(_version(db, 2023).validation_json)
    assert v23["footer_declared_marks"] == 6200.0
    assert v23["semester_sum_marks"] == 6100.0
    assert v23["footer_matches_semester_marks"] is False
    # The other years agree.
    for year in (2024, 2025, 2026):
        val = json.loads(_version(db, year).validation_json)
        assert val["footer_matches_semester_marks"] is True


def test_source_and_run_records(db):
    from app.models import CurriculumImportRun, CurriculumSource

    sources = db.query(CurriculumSource).all()
    assert len(sources) == 4
    assert len({s.sha256 for s in sources}) == 4
    for s in sources:
        assert s.status == "imported"
        assert s.curriculum_version_id is not None
        assert s.file_path.startswith(
            ("data/curriculum/", "backend/tests/fixtures/curriculum/")
        )
        assert s.file_name.endswith(".pdf")
        assert s.last_imported_at is not None
    successes = [
        r for r in db.query(CurriculumImportRun).all() if r.status == "success"
    ]
    assert len(successes) >= 4
    assert all(r.triggered_by == "test" for r in successes)


def test_snapshots_written(db):
    from app.models import CurriculumSource

    sha_by_stem = {
        Path(s.file_name).stem: s.sha256
        for s in db.query(CurriculumSource).all()
    }
    # The snapshot dir is shared with synthetic-fixture tests; verify the
    # snapshots belonging to the imported research sources specifically.
    files = [
        p
        for p in sorted(SNAPSHOT_DIR.glob("*.json"))
        if "_" in p.stem and p.stem.split("_", 1)[1] in sha_by_stem
    ]
    assert len(files) == 4
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        stem = path.stem.split("_", 1)[1]  # strip "<year>_" prefix
        assert payload["sha256"] == sha_by_stem[stem]
        assert len(payload["semesters"]) == 8
        assert payload["warnings"] == []


# ---------------------------------------------------------------------------
# Elective groups / audits / GPC persisted faithfully
# ---------------------------------------------------------------------------


def test_2023_elective_options_persisted(db):
    from app.models import CurriculumCourse, ElectiveGroup

    offering = (
        db.query(CurriculumCourse)
        .join(ElectiveGroup)
        .filter(CurriculumCourse.course_code == "PEC-CSD501")
        .one()
    )
    group = offering.elective_group
    assert group.label == "Elective-I"
    assert group.group_kind == "PEC"
    opts = sorted(group.options, key=lambda o: o.option_label)
    assert [o.option_label for o in opts] == ["A", "B", "C"]
    assert [o.title for o in opts] == [
        "Image Processing",
        "Artificial Intelligence",
        "Cloud Computing",
    ]
    assert all(o.source_page >= 1 for o in opts)


def test_audit_and_gpc_rows_persisted(db):
    from app.models import CurriculumCourse

    aud = db.query(CurriculumCourse).filter_by(course_code="AUD-1").one()
    assert aud.is_audit and aud.credits == 0.0 and aud.component_kind == "audit"

    gpc = (
        db.query(CurriculumCourse)
        .filter_by(course_code="UGPC0001", curriculum_version_id=_version(db, 2026).id)
        .one()
    )
    assert gpc.component_kind == "gpc" and gpc.credits == 0.0


def test_every_offering_has_provenance(db):
    from app.models import CurriculumCourse

    for o in db.query(CurriculumCourse).all():
        assert o.source_document and o.source_document.endswith(".pdf")
        assert o.source_page is not None and o.source_page >= 1
        assert o.source_row_index is not None
        assert o.course_name and o.course_code


# ---------------------------------------------------------------------------
# Bridge rows for analysis
# ---------------------------------------------------------------------------


def test_bridge_creates_courses_and_versions(db):
    from app.models import Course, CourseVersion

    demo = db.query(Course).filter(Course.is_illustrative_demo.is_(True)).all()
    assert len(demo) >= 7, "seed demo courses must remain untouched"

    bridged_versions = (
        db.query(CourseVersion)
        .filter(CourseVersion.curriculum_offering_id.isnot(None))
        .all()
    )
    assert len(bridged_versions) == sum(EXPECTED_COURSES.values())
    for v in bridged_versions:
        assert v.source_document and v.source_document.endswith(".pdf")
        assert v.source_page is not None and v.source_page >= 1
        # Phase 2: the label is derived from the explicitly configured
        # unified track (CSE-DS-DSAI in this synthetic fixture), never a
        # production-code institution prefix.
        assert v.title and v.curriculum_version.startswith("CSE-DS-DSAI-")
        assert v.credits >= 0
        course = v.course
        assert not course.is_illustrative_demo
        assert course.institution == "BRAINWARE UNIVERSITY"
        assert course.programme == (
            "B.Tech CSE - Data Science / Data Science & AI (unified track)"
        )


def test_bridge_course_identity_is_per_year(db):
    """Same code across years = distinct versions with distinct titles."""
    from app.models import Course

    course = db.query(Course).filter_by(course_code="BTD50115").one()
    assert not course.is_illustrative_demo
    by_label = {v.version_label: v for v in course.versions}
    assert set(by_label) == {"2024", "2025"}
    assert by_label["2024"].title == "Professional Ethics"
    assert by_label["2025"].title == "Blockchain Technology"
    assert by_label["2024"].source_document != by_label["2025"].source_document


def test_bridge_no_fabricated_content(db):
    from app.models import CourseVersion

    bridged = (
        db.query(CourseVersion)
        .filter(CourseVersion.curriculum_offering_id.isnot(None))
        .all()
    )
    assert bridged
    for v in bridged:
        assert v.syllabus_text is None
        assert v.objectives_text is None
        assert v.prerequisites_text is None
        assert v.description is None
        assert v.prerequisite_status == "unknown"
        assert v.grade is None
        assert v.completion_date is None


def test_bridge_workload_is_declared_contact_hours(db):
    from app.models import CourseVersion

    rows = (
        db.query(CourseVersion)
        .filter(CourseVersion.curriculum_offering_id.isnot(None))
        .all()
    )
    assert rows
    for v in rows:
        expected = sum(
            h
            for h in (v.lecture_hours, v.tutorial_hours, v.lab_hours)
            if h is not None
        )
        assert abs(v.total_workload_hours - expected) < 1e-9, v.id


def test_import_makes_no_equivalence_claims(db):
    from app.models import CourseEquivalenceMapping

    # Equivalence mapping belongs to a later phase; import must not claim any.
    assert db.query(CourseEquivalenceMapping).count() == 0


# ---------------------------------------------------------------------------
# Idempotency & force re-import
# ---------------------------------------------------------------------------


def test_second_run_skips_duplicates(db):
    db.rollback()  # release any read txn before the import session writes
    results = import_all(triggered_by="test")
    assert len(results) == 4
    assert all(r.status == "skipped_duplicate" for r in results)
    from app.models import CurriculumCourse, CurriculumVersion

    assert db.query(CurriculumVersion).count() == 4
    assert db.query(CurriculumCourse).count() == sum(EXPECTED_COURSES.values())


def test_force_reimport_replaces_rows_without_duplicates(db):
    db.rollback()  # release any read txn before the import session writes
    results = import_all(triggered_by="test", force=True)
    assert all(r.status == "imported" for r in results), [
        (r.source_path, r.status, r.message) for r in results
    ]
    from app.models import (
        CurriculumCourse,
        CurriculumImportRun,
        CurriculumVersion,
        ElectiveGroup,
        ElectiveOption,
        Semester,
    )

    assert db.query(CurriculumVersion).count() == 4
    assert db.query(Semester).count() == 32
    assert db.query(CurriculumCourse).count() == sum(EXPECTED_COURSES.values())
    assert db.query(ElectiveGroup).count() == 29
    assert db.query(ElectiveOption).count() == sum(EXPECTED_OPTIONS.values())
    failures = [
        r for r in db.query(CurriculumImportRun).all() if r.status == "failed"
    ]
    assert failures == [], "force re-import must not leave failed runs"


def test_source_pdfs_untouched_after_import():
    for d in discover_pdfs():
        assert hashlib.sha256(d.path.read_bytes()).hexdigest()
        # byte-identical to the recorded snapshot hash
        payload = json.loads(
            (SNAPSHOT_DIR / f"{d.year}_{Path(d.rel_path).stem}.json").read_text(
                encoding="utf-8"
            )
        )
        assert payload["sha256"] == hashlib.sha256(d.path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# API endpoints (Curriculum hub backend)
# ---------------------------------------------------------------------------


def test_api_versions_list(client, imported):
    resp = client.get("/api/curriculum/versions")
    assert resp.status_code == 200
    rows = resp.json()
    assert [r["year"] for r in rows] == [2023, 2024, 2025, 2026]
    by_year = {r["year"]: r for r in rows}
    assert by_year[2026]["title_original"].startswith("Bachelor of Technology")
    assert "Data Science & Artificial Intelligence" in by_year[2026]["title_original"]
    assert by_year[2023]["declared_total_marks"] == 6200.0
    assert by_year[2023]["computed_total_marks"] == 6100.0
    assert by_year[2023]["validation"]["footer_matches_semester_marks"] is False
    assert by_year[2024]["validation"]["footer_matches_semester_marks"] is True
    assert all(r["semester_count"] == 8 for r in rows)
    assert by_year[2026]["university"] == "BRAINWARE UNIVERSITY"
    assert by_year[2026]["track_code"] == "CSE-DS-DSAI"


def test_api_version_detail(client, imported):
    versions = client.get("/api/curriculum/versions").json()
    v2026 = next(v for v in versions if v["year"] == 2026)
    resp = client.get(f"/api/curriculum/versions/{v2026['id']}")
    assert resp.status_code == 200
    detail = resp.json()
    assert len(detail["semesters"]) == 8
    sem1 = detail["semesters"][0]
    assert sem1["number"] == 1
    assert sem1["declared_total_credits"] == sem1["computed_total_credits"]
    course = sem1["courses"][0]
    assert course["source_document"].endswith(".pdf")
    assert course["source_page"] >= 1
    # elective group nested with its options
    groups = [
        c["elective_group"]
        for s in detail["semesters"]
        for c in s["courses"]
        if c["elective_group"]
    ]
    assert groups, "expected elective groups in 2026 detail"
    assert any(g["options"] for g in groups)
    assert client.get("/api/curriculum/versions/999999").status_code == 404


def test_api_courses_explorer_filters(client, imported):
    all_rows = client.get("/api/curriculum/courses").json()
    assert len(all_rows) == sum(EXPECTED_COURSES.values())

    only_2026 = client.get("/api/curriculum/courses", params={"year": 2026}).json()
    assert len(only_2026) == EXPECTED_COURSES[2026]
    assert all(r["year"] == 2026 for r in only_2026)

    sem1 = client.get(
        "/api/curriculum/courses", params={"year": 2026, "semester": 1}
    ).json()
    assert sem1 and all(r["semester"] == 1 for r in sem1)

    gpc = client.get("/api/curriculum/courses", params={"component": "gpc"}).json()
    assert gpc and all(r["component_kind"] == "gpc" for r in gpc)

    search = client.get("/api/curriculum/courses", params={"q": "Blockchain"}).json()
    assert any(r["course_code"] == "BTD50115" and r["year"] == 2025 for r in search)

    typed = client.get(
        "/api/curriculum/courses", params={"course_type": "HSMC"}
    ).json()
    assert typed and all(r["course_type"] == "HSMC" for r in typed)


def test_api_sources_list(client, imported):
    rows = client.get("/api/curriculum/sources").json()
    assert len(rows) == 4
    assert sorted(r["curriculum_year"] for r in rows) == [2023, 2024, 2025, 2026]
    for r in rows:
        assert r["status"] == "imported"
        assert r["sha256"] and len(r["sha256"]) == 64
        assert r["file_path"].startswith(
            ("data/curriculum/", "backend/tests/fixtures/curriculum/")
        )
        assert r["last_imported_at"]
        assert any(run["status"] in ("success", "skipped_duplicate") for run in r["runs"])


def test_api_import_endpoint_is_idempotent(client, imported):
    resp = client.post("/api/curriculum/import", json={"force": False})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) == 4
    assert all(r["status"] == "skipped_duplicate" for r in results)

    one = client.post("/api/curriculum/import", json={"force": False, "year": 2026})
    assert one.status_code == 200
    results = one.json()["results"]
    assert len(results) == 1
    assert results[0]["source_path"].endswith("2026/B.Tech.(CSE)-DSAI 2026.pdf")


def test_api_compare_years(client, imported):
    versions = client.get("/api/curriculum/versions").json()
    by_year = {v["year"]: v for v in versions}

    resp = client.get(
        "/api/curriculum/compare-years",
        params={"source": by_year[2024]["id"], "target": by_year[2025]["id"]},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["cached"] is False
    assert data["source"]["year"] == 2024 and data["target"]["year"] == 2025
    assert data["content_status"] == "title_level_only_pending_detailed_syllabus"
    # 2024->2025: BTD50115 changes meaning (Professional Ethics -> Blockchain)
    conflicts = {c["course_code"]: c for c in data["code_reuse_conflicts"]}
    assert "BTD50115" in conflicts
    assert conflicts["BTD50115"]["source_name"] == "Professional Ethics"
    assert conflicts["BTD50115"]["target_name"] == "Blockchain Technology"
    assert data["counts"]["unchanged"] > 0

    # cached second call
    again = client.get(
        "/api/curriculum/compare-years",
        params={"source": by_year[2024]["id"], "target": by_year[2025]["id"]},
    )
    assert again.json()["cached"] is True

    # 2025->2026 wholesale code change: BTD -> BTI
    r2 = client.get(
        "/api/curriculum/compare-years",
        params={"source": by_year[2025]["id"], "target": by_year[2026]["id"]},
    ).json()
    assert r2["counts"]["recoded"] + r2["counts"]["added"] > 0
    assert r2["counts"]["removed"] > 0  # BTD* codes vanish in 2026
    assert client.get(
        "/api/curriculum/compare-years", params={"source": 1, "target": 1}
    ).status_code in (400, 404)


def test_api_equivalence_and_transfer_gaps(client, imported):
    versions = client.get("/api/curriculum/versions").json()
    by_year = {v["year"]: v for v in versions}
    src, tgt = by_year[2024]["id"], by_year[2025]["id"]

    built = client.post(
        "/api/curriculum/equivalence/build",
        json={"source_version_id": src, "target_version_id": tgt},
    )
    assert built.status_code == 200
    payload = built.json()
    assert payload["created"] > 0

    listed = client.get(
        "/api/curriculum/equivalence", params={"source": src, "target": tgt}
    )
    assert listed.status_code == 200
    data = listed.json()
    assert data["count"] == payload["created"]
    assert data["all_require_faculty_review"] is True
    for m in data["mappings"]:
        assert m["requires_faculty_review"] is True
        assert m["content_status"] == "pending_detailed_syllabus"
        assert m["classification"] in (
            "exact_match", "strong_match", "partial_match", "weak_match",
        )
    # same-code+same-title pairs classify as exact_match
    exacts = [m for m in data["mappings"] if m["classification"] == "exact_match"]
    assert exacts

    gaps = client.get(
        "/api/curriculum/transfer-gaps", params={"source": src, "target": tgt}
    )
    assert gaps.status_code == 200
    g = gaps.json()
    assert g["summary"]["mapped"] == data["count"]
    assert g["summary"]["gaps"] >= 0
    assert "faculty review" in g["disclaimer"]
    for row in g["gaps"]:
        assert row["credits"] > 0
        assert row["course_code"]

    # idempotent build (no refresh) creates nothing new
    again = client.post(
        "/api/curriculum/equivalence/build",
        json={"source_version_id": src, "target_version_id": tgt},
    )
    assert again.json()["created"] == 0
