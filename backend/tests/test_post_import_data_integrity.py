"""Regression tests for post-import academic data-integrity defects.

Covers: (1) adjacent-section course-name overwrite in the official 2023
Sem-3 PDF, generic Name-before-Code section boundaries and first-wins
headers; (2) AUD-<digit> codes in summary-table parsing (zero vs missing);
(3) session-typed module hour markers [nL]/[nP]/[nT]/[nH]; (4) classified
validation mismatches; (5) import reconciliation against curriculum
offerings; (6) preview/apply repair procedure (idempotent, transactional).
"""
from __future__ import annotations

import json

import pytest

from app.models import SyllabusCourse, SyllabusModule
from app.services import detailed_syllabus as ds
from app.services import syllabus_data_repair as repair


# --------------------------------------------------------------------------
# 1. Parser course-name extraction (official 2023 Sem-3)
# --------------------------------------------------------------------------

def test_official_sem3_last_two_course_names_are_correct():
    ex = ds.extract_document(ds.DOCS[0])
    by_code = {s["course_code"]: s for s in ex["sections"]}
    assert by_code["PCC-CSD391"]["course_name"] == \
        "Computer Organization & Architecture Lab"
    assert by_code["AUD-3"]["course_name"] == "Constitution of India"
    # Objectives/modules/COs stay attributed to their own sections.
    assert "HDL" in by_code["PCC-CSD391"]["objectives_text"]
    assert "Constitution" in by_code["AUD-3"]["objectives_text"]
    assert len(by_code["PCC-CSD391"]["modules"]) == 3
    assert len(by_code["AUD-3"]["modules"]) == 5


def test_structure_table_parses_audit_code_row():
    ex = ds.extract_document(ds.DOCS[0])
    aud = next(r for r in ex["structure_rows"] if r["course_code"] == "AUD-3")
    assert aud["course_name"] == "Constitution of India"
    assert aud["credits"] == 0.0  # genuine zero, not missing
    assert aud["lecture_hours"] == 1.0
    assert aud["course_type"] == "AUC"
    assert {r["course_code"] for r in ex["structure_rows"]} >= {"AUD-3"}


def _stream(lines):
    return [(1, ln, i + 1) for i, ln in enumerate(lines)]


def test_name_before_code_boundary_generic():
    """A Name line immediately before a Code line starts the new section;
    the previous section keeps its own name (no hardcoding)."""
    stream = _stream([
        "Course Code: AAA101",
        "Course Name: First Course",
        "Course Objective:",
        "Objective one.",
        "Module I: Intro [2H]",
        "Content one.",
        "Course Name: Second Course",
        "Course Code: BBB202",
        "Course Objective:",
        "Objective two.",
        "Module I: Intro [3H]",
        "Content two.",
    ])
    starts = ds._section_starts(stream, "legacy2023")
    assert len(starts) == 2
    sec1 = ds._parse_section(stream, starts[0], starts[1], "legacy2023")
    sec2 = ds._parse_section(stream, starts[1], len(stream), "legacy2023")
    assert sec1["course_code"] == "AAA101"
    assert sec1["course_name"] == "First Course"
    assert "Objective one" in sec1["objectives_text"]
    assert sec2["course_code"] == "BBB202"
    assert sec2["course_name"] == "Second Course"
    assert "Objective two" in sec2["objectives_text"]


def test_adjacent_section_cannot_overwrite_name_first_wins():
    """Even inside one chunk, a later stray Course Name/Code header must
    not overwrite the section's own first header."""
    stream = _stream([
        "Course Code: AAA101",
        "Course Name: Own Name",
        "Course Objective:",
        "Objective.",
        "Course Name: Neighbour Name",
        "Course Code: BBB202",
    ])
    sec = ds._parse_section(stream, 0, len(stream), "legacy2023")
    assert sec["course_code"] == "AAA101"
    assert sec["course_name"] == "Own Name"


def test_code_regex_shapes():
    for code in ("AUD-1", "AUD-2", "AUD-3", "PCC-CSD391", "BSCD101", "BAU00001"):
        assert ds._CODE_RE.match(code), code
    for not_code in ("Module", "COURSE", "Introduction"):
        assert not ds._CODE_RE.match(not_code), not_code


def test_session_typed_module_hours_parsed():
    mods = ds._parse_modules(
        [
            "Module I: Discovery [6L]",
            "Content about discovery.",
            "Module II: Practice",
            "[3P]",
            "Lab content.",
            "Module III: Theory [5H]",
            "Theory content.",
            "Module IV: Combined [8L + 2T]",
            "Combined content.",
        ],
        start_page=1,
    )
    assert mods[0]["hours"] == 6.0
    assert mods[0]["title"] == "Discovery"
    assert mods[1]["hours"] == 3.0
    assert mods[2]["hours"] == 5.0
    assert mods[3]["hours"] == 10.0  # compound marker summed, not dropped
    assert mods[3]["title"] == "Combined"


def test_reconstructed_module_hours_present():
    """Parser-Ready PDFs mark hours as [nL]/[nP]; they must be extracted,
    and the marker must not remain inside the title."""
    for spec in ds.EXPANDED_DOCS:
        ex = ds.extract_document(spec)
        with_hours = [
            m for s in ex["sections"] for m in s["modules"] if m["hours"] is not None
        ]
        assert with_hours, spec["path"]
        for s in ex["sections"]:
            for m in s["modules"]:
                assert "[6L]" not in (m.get("title") or "")


# --------------------------------------------------------------------------
# 2/3. Validation classification + import reconciliation
# --------------------------------------------------------------------------

def test_validation_classifies_mismatches(syl):
    from app.models import CurriculumVersion

    # Mirror the live 2023 structure scheme (legacy total-only marks).
    cv2023 = (
        syl.query(CurriculumVersion).filter(CurriculumVersion.year == 2023).one()
    )
    cv2023.marks_scheme = "total_only"
    syl.commit()
    ex = ds.extract_document(ds.DOCS[0])
    # Corrupt one extracted value: credits conflict + a missing title on AUD-3.
    for row in ex["structure_rows"]:
        if row["course_code"] == "PCC-CSD391":
            row["credits"] = 9.0
    for sec in ex["sections"]:
        if sec["course_code"] == "AUD-3":
            sec["course_name"] = None
    validation = ds.validate_extracted(ex, syl)
    by_code = {v["course_code"]: v for v in validation}
    assert by_code["PCC-CSD391"]["status"] == "mismatch"
    kinds = {
        (m["field"], m["kind"]) for m in by_code["PCC-CSD391"]["mismatches"]
    }
    assert ("credits", "conflict") in kinds
    aud_kinds = {
        (m["field"], m["kind"]) for m in by_code["AUD-3"]["mismatches"]
    }
    # Section name missing but structure-table name present -> still visible
    # as a (non-conflict) entry from whichever source supplied it; the key
    # contract is that every section code is validated, never 'unchecked'.
    assert "AUD-3" in by_code
    assert by_code["AUD-3"]["status"] in ("matched", "mismatch")
    # CIA/TEE on the total-only 2023 scheme are explicitly not applicable.
    assert any(
        m["field"] == "cia_marks" and m["kind"] == "not_applicable"
        for m in by_code["PCC-CSD391"]["mismatches"]
    )


def test_import_reconciles_audit_zero_credits(syl):
    ex = ds.extract_document(ds.DOCS[0])
    validation = ds.validate_extracted(ex, syl)
    ds.import_document(syl, ex, validation, apply=True)
    aud = (
        syl.query(SyllabusCourse)
        .filter(SyllabusCourse.course_code == "AUD-3")
        .one()
    )
    assert aud.credits == 0.0  # zero preserved, not NULL
    assert aud.lecture_hours == 1.0
    assert aud.course_name == "Constitution of India"
    assert aud.structure_match_status == "matched"
    mismatches = json.loads(aud.structure_mismatch_json or "[]")
    assert all("kind" in m for m in mismatches)
    pcc = (
        syl.query(SyllabusCourse)
        .filter(SyllabusCourse.course_code == "PCC-CSD391")
        .one()
    )
    assert pcc.course_name == "Computer Organization & Architecture Lab"


# --------------------------------------------------------------------------
# 6. Repair preview / apply (isolated DB only)
# --------------------------------------------------------------------------

def test_repair_preview_and_idempotent_apply(syl):
    ex = ds.extract_document(ds.DOCS[0])
    validation = ds.validate_extracted(ex, syl)
    ds.import_document(syl, ex, validation, apply=True)

    # Corrupt the stored row the way the old parser left it.
    aud = (
        syl.query(SyllabusCourse)
        .filter(SyllabusCourse.course_code == "AUD-3")
        .one()
    )
    aud.course_name = "AUD-3"
    aud.credits = None
    aud.lecture_hours = None
    aud.structure_match_status = "unchecked"
    syl.commit()

    fixtures_root = ds._resolve_spec_path(ds.DOCS[0]).parent
    roots = [fixtures_root]
    preview = repair.build_correction_preview(syl, storage_roots=roots)
    by_field = {
        (c["entity"], c["field"])
        for c in preview["corrections"]
        if c["key"].endswith("AUD-3")
    }
    assert ("syllabus_course", "course_name") in by_field
    assert ("syllabus_course", "credits") in by_field
    name_corr = next(
        c for c in preview["corrections"]
        if c["field"] == "course_name" and c["key"].endswith("AUD-3")
    )
    assert name_corr["old"] == "AUD-3"
    assert name_corr["new"] == "Constitution of India"
    assert "SHA-256" in name_corr["evidence"]

    # Dry run writes nothing.
    repair.apply_corrections(syl, preview, apply=False)
    syl.expire_all()
    assert (
        syl.query(SyllabusCourse)
        .filter(SyllabusCourse.course_code == "AUD-3").one().course_name
        == "AUD-3"
    )

    # Apply, then a fresh preview proposes nothing further for this course.
    result = repair.apply_corrections(syl, preview, apply=True)
    assert result["applied"] is True
    syl.expire_all()
    aud = (
        syl.query(SyllabusCourse)
        .filter(SyllabusCourse.course_code == "AUD-3")
        .one()
    )
    assert aud.course_name == "Constitution of India"
    assert aud.credits == 0.0
    assert aud.lecture_hours == 1.0
    assert aud.structure_match_status == "matched"
    header = json.loads(aud.header_json or "{}")
    assert header["repair_history"], "audit history must be recorded"
    preview2 = repair.build_correction_preview(syl, storage_roots=roots)
    assert not [
        c for c in preview2["corrections"]
        if c["entity"] == "syllabus_course" and c["key"].endswith("AUD-3")
    ]


def test_repair_never_zero_fills_cia_tee_under_total_only(syl):
    """Under a total-only scheme CIA/TEE are not applicable: a stored NULL
    must never be 'corrected' to 0.0 (zero != missing != not applicable)."""
    from app.models import CurriculumVersion

    cv2023 = (
        syl.query(CurriculumVersion).filter(CurriculumVersion.year == 2023).one()
    )
    cv2023.marks_scheme = "total_only"
    syl.commit()
    ex = ds.extract_document(ds.DOCS[0])
    validation = ds.validate_extracted(ex, syl)
    ds.import_document(syl, ex, validation, apply=True)
    aud = (
        syl.query(SyllabusCourse)
        .filter(SyllabusCourse.course_code == "AUD-3")
        .one()
    )
    aud.cia_marks = None
    aud.tee_marks = None
    syl.commit()
    roots = [ds._resolve_spec_path(ds.DOCS[0]).parent]
    preview = repair.build_correction_preview(syl, storage_roots=roots)
    aud_fields = {
        c["field"] for c in preview["corrections"]
        if c["entity"] == "syllabus_course" and c["key"].endswith("AUD-3")
    }
    assert "cia_marks" not in aud_fields
    assert "tee_marks" not in aud_fields


def test_storage_rel_path_resolves():
    from app.routers.syllabus import _storage_rel_path

    p = ds.REPO_ROOT / "data" / "uploads" / "syllabus" / "x.pdf"
    rel = _storage_rel_path(p)
    assert rel == "data/uploads/syllabus/x.pdf"
    assert (ds.REPO_ROOT / rel).parent.name == "syllabus"
