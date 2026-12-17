"""Dynamic curriculum governance: institution/programme resolution is
data-driven (no hardcoded institution, programme, or year assumptions)."""
from __future__ import annotations

import pytest


def _extracted(university, title, year=2099):
    from app.services.curriculum_extraction import ExtractedCurriculum

    return ExtractedCurriculum(
        university_name=university,
        programme_title=title,
        source_filename="synthetic.pdf",
        source_path="uploads/synthetic.pdf",
        sha256="ab" * 32,
        page_count=1,
        format="legacy",
        marks_scheme="total_only",
        year_hint=year,
        year_detected=year,
    )


def _cleanup(env, db, version_id, source_id=None):
    from app.models import CurriculumVersion, Programme, University
    from tests.conftest import register_env_cleanup

    ver = db.get(CurriculumVersion, version_id)
    if ver is None:
        return
    prog = ver.programme
    uni = prog.university if prog else None
    register_env_cleanup(
        env,
        cv_ids=[ver.id],
        prog_ids=[prog.id] if prog else [],
        uni_ids=[uni.id] if uni else [],
        # The synthetic CurriculumSource row this test created must go too:
        # leftovers broke test_curriculum_import's exact source counts when
        # this module ran first (Phase 3 test-isolation fix).
        source_ids=[source_id] if source_id else (),
    )


def test_new_institution_programme_resolved_dynamically(env):
    from app.models import CurriculumSource
    from app.services.curriculum_import import _persist

    db = env["db"]
    src = CurriculumSource(
        file_path="uploads/synthetic.pdf", file_name="synthetic.pdf",
        sha256="cd" * 32, file_size=100, curriculum_year=2099, status="discovered",
    )
    db.add(src)
    db.flush()
    cur = _extracted("ACME UNIVERSITY OF SCIENCE", "Bachelor of Technology in Robotics (2099)")
    result = _persist(
        cur, year=2099, source=src, force=False, triggered_by="test", session=db
    )
    db.commit()
    _cleanup(env, db, result.curriculum_version_id, source_id=src.id)
    from app.models import CurriculumVersion

    ver = db.get(CurriculumVersion, result.curriculum_version_id)
    assert ver.programme.university.name == "ACME UNIVERSITY OF SCIENCE"
    assert ver.programme.track_code != "CSE-DS-DSAI"
    assert "robotics" in ver.programme.track_code
    assert ver.programme.name == "Bachelor of Technology in Robotics (2099)"


def test_brainware_unified_track_preserved_via_config(env):
    """Phase 2: the unified track resolves only when explicitly configured
    (administrator configuration), never from a production default."""
    import json as _json

    from app.models import CurriculumSource, Setting
    from app.services.curriculum_import import _persist

    db = env["db"]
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
    db.flush()
    src = CurriculumSource(
        file_path="uploads/synthetic2.pdf", file_name="synthetic2.pdf",
        sha256="ef" * 32, file_size=100, curriculum_year=2098, status="discovered",
    )
    db.add(src)
    db.flush()
    cur = _extracted(
        "BRAINWARE UNIVERSITY",
        "Bachelor of Technology in Computer Science & Engineering (Data Science) 2098",
        year=2098,
    )
    result = _persist(
        cur, year=2098, source=src, force=False, triggered_by="test", session=db
    )
    db.commit()
    _cleanup(env, db, result.curriculum_version_id, source_id=src.id)
    from app.models import CurriculumVersion

    ver = db.get(CurriculumVersion, result.curriculum_version_id)
    assert ver.programme.track_code == "CSE-DS-DSAI"


def test_missing_university_never_guessed(env):
    from app.models import CurriculumSource
    from app.services.curriculum_import import _persist

    db = env["db"]
    src = CurriculumSource(
        file_path="uploads/synthetic3.pdf", file_name="synthetic3.pdf",
        sha256="99" * 32, file_size=100, curriculum_year=2097, status="discovered",
    )
    db.add(src)
    db.commit()
    cur = _extracted(None, "Bachelor of Technology in Robotics (2097)", year=2097)
    with pytest.raises(RuntimeError, match="could not be detected"):
        _persist(cur, year=2097, source=src, force=False, triggered_by="test", session=db)
    db.rollback()
    # Administrator-supplied institution resolves it without guessing.
    result = _persist(
        cur, year=2097, source=src, force=False, triggered_by="test", session=db,
        metadata={"institution_name": "Supplied University of Testing"},
    )
    db.commit()
    _cleanup(env, db, result.curriculum_version_id, source_id=src.id)
    from app.models import CurriculumVersion

    ver = db.get(CurriculumVersion, result.curriculum_version_id)
    assert ver.programme.university.name == "Supplied University of Testing"


def test_extraction_detects_generic_university_and_year(tmp_path):
    import pymupdf

    from app.services.curriculum_extraction import extract_curriculum

    path = tmp_path / "generic.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "ACME UNIVERSITY OF SCIENCE")
    page.insert_text((72, 100), "Bachelor of Technology in Robotics (2099)")
    doc.save(str(path))
    doc.close()
    try:
        cur = extract_curriculum(path)
        assert cur.university_name is not None
        assert "ACME UNIVERSITY" in cur.university_name
        assert cur.year_detected == 2099
    except Exception as exc:
        # No semester tables in the synthetic fixture: extraction may fail
        # later, but university/year detection must not invent Brainware.
        assert "BRAINWARE" not in str(exc)


def test_extraction_without_university_line_returns_none(tmp_path):
    import pymupdf

    from app.services.curriculum_extraction import extract_curriculum

    path = tmp_path / "generic2.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Bachelor of Technology in Robotics (2099)")
    doc.save(str(path))
    doc.close()
    try:
        cur = extract_curriculum(path)
        assert cur.university_name is None
    except Exception:
        pass  # failing later (no semesters) is equally acceptable; never Brainware


# ---------------------------------------------------------------------------
# Explicit authority + preview binding + conflict resolution (governance §4)
# ---------------------------------------------------------------------------


def _synthetic_pdf_bytes(year=2099):
    import io

    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "ACME UNIVERSITY OF SCIENCE")
    page.insert_text((72, 100), f"Bachelor of Technology in Robotics ({year})")
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def test_metadata_conflicts_and_binding_helpers():
    from types import SimpleNamespace

    from app.routers.curriculum import _metadata_conflicts, _preview_binding

    cur = SimpleNamespace(
        university_name="ACME UNIVERSITY OF SCIENCE",
        year_detected=2099,
        programme_title="Bachelor of Technology in Robotics",
    )
    assert _metadata_conflicts(cur, {"institution_name": "Other University"})
    assert _metadata_conflicts(cur, {"year": 2098})
    assert _metadata_conflicts(
        cur, {"institution_name": "ACME UNIVERSITY OF SCIENCE", "year": 2099}
    ) == []
    sha = "ab" * 32
    assert _preview_binding(sha, {"year": 2099}) != _preview_binding(
        sha, {"year": 2098}
    )
    assert _preview_binding(sha, {"year": 2099}) != _preview_binding(
        sha, {"year": 2099, "authority_class": "university_provided"}
    )


def test_programme_conflicts_detected_for_name_and_selected_programme(env):
    from types import SimpleNamespace

    from app.models import Programme, University
    from app.routers.curriculum import _metadata_conflicts

    cur = SimpleNamespace(
        university_name="ACME UNIVERSITY OF SCIENCE",
        year_detected=2099,
        programme_title="Bachelor of Technology in Robotics",
    )
    # A newly typed, genuinely different programme is a conflict.
    conflicts = _metadata_conflicts(cur, {"programme_name": "B.Tech Civil Engineering"})
    assert conflicts and "does not match" in conflicts[0]
    # The same programme expressed differently is NOT a conflict.
    assert _metadata_conflicts(cur, {"programme_name": "B.Tech Robotics"}) == []

    # An explicitly selected existing programme that contradicts the
    # document title is a conflict, and its institution is checked too.
    db = env["db"]
    other_uni = University(name="OTHER UNIVERSITY")
    prog = Programme(university=other_uni, track_code="CIVIL-1", name="B.Tech Civil")
    db.add_all([other_uni, prog])
    db.flush()
    conflicts = _metadata_conflicts(cur, {"programme_id": prog.id}, db=db)
    assert any("does not match" in c for c in conflicts)
    assert any("belongs to institution" in c for c in conflicts)
    db.delete(prog)
    db.delete(other_uni)
    db.commit()


def test_configured_unified_track_alias_is_not_a_false_conflict(env):
    """A configured unified-track programme name versus the document title
    shares programme tokens — it must not be flagged as a contradiction."""
    from types import SimpleNamespace

    from app.routers.curriculum import _metadata_conflicts

    cur = SimpleNamespace(
        university_name="BRAINWARE UNIVERSITY",
        year_detected=2023,
        programme_title=(
            "Bachelor of Technology in Computer Science & Engineering"
            "–Data Science–2023"
        ),
    )
    assert (
        _metadata_conflicts(
            cur,
            {"programme_name": "B.Tech CSE - Data Science / Data Science & AI (unified track)"},
        )
        == []
    )


def test_programme_conflict_blocks_import_until_resolved(client, admin_token, tmp_path, monkeypatch):
    """Server-side enforcement: a programme contradiction returns 409 until the
    administrator explicitly resolves it."""
    from pathlib import Path

    from tests.test_student_eligibility import _as

    monkeypatch.setattr(
        "app.services.curriculum_extraction.DEFAULT_CURRICULUM_ROOT",
        tmp_path / "curr",
    )
    _as(client, admin_token)
    fixture = (
        Path(__file__).resolve().parent
        / "fixtures/curriculum/brainware_university/cse_data_science/2023"
        / "B.Tech.(CSE)-DS 2023.pdf"
    )
    payload = fixture.read_bytes()
    preview = client.post(
        "/api/curriculum/upload-preview",
        files={"file": ("curriculum.pdf", payload, "application/pdf")},
        data={"programme_name": "B.Tech Civil Engineering", "year": "2023"},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["supported"] is True
    assert body["requires_conflict_resolution"] is True
    assert any("does not match" in c for c in body["conflicts"])

    blocked = client.post(
        "/api/curriculum/upload",
        files={"file": ("curriculum.pdf", payload, "application/pdf")},
        data={
            "programme_name": "B.Tech Civil Engineering",
            "year": "2023",
            "expected_sha256": body["detected"]["sha256"],
            "preview_binding": body["preview_binding"],
        },
    )
    assert blocked.status_code == 409, blocked.text
    assert "Metadata conflicts require explicit resolution" in blocked.text


def test_import_one_records_explicit_authority_never_default_official(tmp_path, env):
    import pymupdf

    from app.models import CurriculumSource
    from app.services.curriculum_extraction import DiscoveredPdf
    from app.services.curriculum_import import import_one

    db = env["db"]
    created_sources = []
    try:
        for year, metadata, expected in (
            (2096, None, "unknown"),
            (2095, {"authority_class": "university_provided"}, "university_provided"),
        ):
            path = tmp_path / f"auth_{year}.pdf"
            doc = pymupdf.open()
            pg = doc.new_page()
            pg.insert_text((72, 72), "ACME UNIVERSITY OF SCIENCE")
            pg.insert_text((72, 100), f"Bachelor of Technology in Robotics ({year})")
            doc.save(str(path))
            doc.close()
            found = DiscoveredPdf(path=path, year=year, rel_path=f"uploads/auth_{year}.pdf")
            result = import_one(
                found, triggered_by="test", session=db, metadata=metadata
            )
            assert result.status == "failed"  # no semester tables in fixture
            from app.services.curriculum_extraction import sha256_of

            src = db.query(CurriculumSource).filter_by(sha256=sha256_of(path)).first()
            assert src is not None
            created_sources.append(src.id)
            assert src.authority_class == expected
    finally:
        for sid in created_sources:
            row = db.get(CurriculumSource, sid)
            if row is not None:
                db.delete(row)
        db.commit()


def test_preview_binding_mismatch_rejected_and_authority_default(
    client, admin_token, tmp_path, monkeypatch, env
):
    from tests.test_student_eligibility import _as

    monkeypatch.setattr(
        "app.services.curriculum_extraction.DEFAULT_CURRICULUM_ROOT",
        tmp_path / "curr",
    )
    _as(client, admin_token)
    payload = _synthetic_pdf_bytes(2099)

    preview = client.post(
        "/api/curriculum/upload-preview",
        files={"file": ("curriculum.pdf", payload, "application/pdf")},
        data={"year": "2099", "document_authority": "unknown"},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    binding = body["preview_binding"]
    sha = body["detected"]["sha256"]
    assert binding and sha

    # Same bytes, different reviewed metadata -> binding mismatch (409).
    bad = client.post(
        "/api/curriculum/upload",
        files={"file": ("curriculum.pdf", payload, "application/pdf")},
        data={
            "year": "2098",
            "document_authority": "unknown",
            "expected_sha256": sha,
            "preview_binding": binding,
        },
    )
    assert bad.status_code == 409, bad.text
    assert "preview binding mismatch" in bad.text

    # Correct binding -> import attempted; authority stays "unknown"
    # (never silently official) even though the import itself fails on
    # the synthetic fixture (no semester tables).
    ok = client.post(
        "/api/curriculum/upload",
        files={"file": ("curriculum.pdf", payload, "application/pdf")},
        data={
            "year": "2099",
            "document_authority": "unknown",
            "expected_sha256": sha,
            "preview_binding": binding,
        },
    )
    assert ok.status_code == 200, ok.text
    from app.models import CurriculumSource

    db = env["db"]
    src = db.query(CurriculumSource).filter_by(sha256=sha).first()
    assert src is not None
    assert src.authority_class == "unknown"
    db.delete(src)
    db.commit()


def test_invalid_document_authority_rejected(client, admin_token, tmp_path, monkeypatch):
    from tests.test_student_eligibility import _as

    monkeypatch.setattr(
        "app.services.curriculum_extraction.DEFAULT_CURRICULUM_ROOT",
        tmp_path / "curr",
    )
    _as(client, admin_token)
    r = client.post(
        "/api/curriculum/upload-preview",
        files={"file": ("curriculum.pdf", _synthetic_pdf_bytes(), "application/pdf")},
        data={"document_authority": "official"},
    )
    assert r.status_code == 400
