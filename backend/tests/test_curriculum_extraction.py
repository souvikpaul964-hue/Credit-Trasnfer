"""Phase B: curriculum extraction tests against the real Brainware PDFs.

These tests are read-only with respect to the source PDFs: they verify that
extraction is faithful (declared == computed totals, footer totals, zero
warnings), deterministic, and that every extracted fact carries provenance.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.services.curriculum_extraction import (
    ExtractionError,
    discover_pdfs,
    extract_curriculum,
    normalize_course_code,
    parse_number,
)

# Stated footer totals in the PDFs (credits, marks). 2023's semester marks
# sum to 6100 while its footer states 6200 — a source discrepancy that must
# be reported as-is, never "fixed".
FOOTER_TOTALS = {
    2023: (160.5, 6200.0),
    2024: (162.0, 5700.0),
    2025: (172.5, 6200.0),
    2026: (172.5, 6200.0),
}
SEMESTER_MARKS_SUM = {
    2023: 6100.0,  # source discrepancy vs footer 6200 — preserved verbatim
    2024: 5700.0,
    2025: 6200.0,
    2026: 6200.0,
}

_cache: dict[int, object] = {}


def _extract(year: int):
    if year not in _cache:
        found = [d for d in discover_pdfs() if d.year == year]
        assert len(found) == 1, f"expected exactly one PDF for {year}, got {len(found)}"
        _cache[year] = extract_curriculum(found[0].path, year_hint=year)
    return _cache[year]


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_discovery_finds_all_pdfs_without_hardcoded_years():
    pdfs = discover_pdfs()
    years = sorted(d.year for d in pdfs)
    assert years == [2023, 2024, 2025, 2026]
    for d in pdfs:
        assert d.path.is_file()
        assert d.path.suffix.lower() == ".pdf"
        assert d.rel_path.startswith(
            ("data/curriculum/", "backend/tests/fixtures/curriculum/")
        )


# ---------------------------------------------------------------------------
# Per-year structure & totals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("year", [2023, 2024, 2025, 2026])
def test_eight_semesters_and_zero_warnings(year):
    cur = _extract(year)
    assert [s.number for s in cur.semesters] == list(range(1, 9))
    assert cur.warnings == []
    assert all(s.courses for s in cur.semesters)


@pytest.mark.parametrize("year", [2023, 2024, 2025, 2026])
def test_footer_totals_match_source(year):
    cur = _extract(year)
    assert (cur.declared_total_credits, cur.declared_total_marks) == FOOTER_TOTALS[year]


@pytest.mark.parametrize("year", [2023, 2024, 2025, 2026])
def test_declared_equals_computed_per_semester(year):
    cur = _extract(year)
    for sem in cur.semesters:
        assert sem.declared_total_credits == sem.computed_total_credits, sem.number
        assert sem.declared_total_marks == sem.computed_total_marks, sem.number


@pytest.mark.parametrize("year", [2023, 2024, 2025, 2026])
def test_semester_marks_sum(year):
    cur = _extract(year)
    total = sum(s.declared_total_marks or 0 for s in cur.semesters)
    assert total == SEMESTER_MARKS_SUM[year]


@pytest.mark.parametrize("year", [2023, 2024, 2025, 2026])
def test_semester_credits_sum_to_footer(year):
    cur = _extract(year)
    total = round(sum(s.declared_total_credits or 0 for s in cur.semesters), 3)
    assert total == FOOTER_TOTALS[year][0]


# ---------------------------------------------------------------------------
# Format detection & marks scheme
# ---------------------------------------------------------------------------


def test_2023_is_legacy_total_only():
    cur = _extract(2023)
    assert cur.format == "legacy"
    assert cur.marks_scheme == "total_only"
    # Legacy courses carry no CIA/TEE breakdown.
    for sem in cur.semesters:
        for course in sem.courses:
            assert course.cia_marks is None
            assert course.tee_marks is None
            assert course.total_marks is not None


@pytest.mark.parametrize("year", [2024, 2025, 2026])
def test_modern_years_are_cia_tee(year):
    cur = _extract(year)
    assert cur.format == "modern"
    assert cur.marks_scheme == "cia_tee"
    for sem in cur.semesters:
        for course in sem.courses:
            if course.component_kind == "gpc":
                continue
            assert course.cia_marks is not None or course.total_marks == 0
            assert course.tee_marks is not None or course.total_marks == 0


@pytest.mark.parametrize("year", [2025, 2026])
def test_non_numeric_declared_hours_preserved_verbatim(year):
    cur = _extract(year)
    # e.g. "15+2*" must never be coerced into a number.
    raw = cur.semesters[0].declared_l_hours_raw
    assert raw is not None
    assert "*" in raw or raw.isdigit()


# ---------------------------------------------------------------------------
# Provenance & identity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("year", [2023, 2024, 2025, 2026])
def test_every_course_has_provenance_and_unique_code(year):
    cur = _extract(year)
    seen: set[str] = set()
    for sem in cur.semesters:
        for course in sem.courses:
            assert course.course_code
            assert course.course_code not in seen, course.course_code
            seen.add(course.course_code)
            assert course.source_page >= 1
            assert course.source_row_index >= 0
            assert course.source_page <= cur.page_count
            assert course.course_name


@pytest.mark.parametrize("year", [2023, 2024, 2025, 2026])
def test_title_department_and_filename_preserved(year):
    cur = _extract(year)
    assert cur.programme_title.startswith("Bachelor of Technology")
    assert str(year) in cur.programme_title
    assert cur.department_original and cur.department_original.startswith("DEPARTMENT OF")
    assert cur.source_filename.endswith(".pdf")
    assert cur.year_detected == year
    assert cur.year_hint == year


def test_2026_uses_btI_codes_and_dsai_title():
    cur = _extract(2026)
    assert "Data Science & Artificial Intelligence" in cur.programme_title
    codes = [c.course_code for s in cur.semesters for c in s.courses]
    assert any(code.startswith("BTI") for code in codes)
    assert not any(code.startswith("BTD") for code in codes)


# ---------------------------------------------------------------------------
# Elective groups & options
# ---------------------------------------------------------------------------


def test_2023_inline_elective_groups():
    cur = _extract(2023)
    groups = {g.course_code: g for g in cur.elective_groups}
    assert len(groups) == 11
    g = groups["PEC-CSD501"]
    assert g.label == "Elective-I"
    assert [o.option_label for o in g.options] == ["A", "B", "C"]
    assert [o.title for o in g.options] == [
        "Image Processing",
        "Artificial Intelligence",
        "Cloud Computing",
    ]
    assert all(o.source_page >= 1 for o in g.options)


@pytest.mark.parametrize("year", [2024, 2025, 2026])
def test_modern_option_tables(year):
    cur = _extract(year)
    assert len(cur.elective_groups) == 6
    for g in cur.elective_groups:
        assert g.options, g.course_code
        assert all(o.option_label in "ABCD" for o in g.options)
        assert all(o.credits is None or o.credits > 0 for o in g.options)


# ---------------------------------------------------------------------------
# Components, audits, GPC handling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("year", [2024, 2025, 2026])
def test_induction_program_captured(year):
    cur = _extract(year)
    kinds = {c["kind"] for c in cur.components}
    assert "induction_program" in kinds
    induction = next(c for c in cur.components if c["kind"] == "induction_program")
    assert "Mandatory Induction Program" in induction["text"]
    assert induction["page"] >= 1


def test_2023_audit_rows_have_zero_credits():
    cur = _extract(2023)
    audits = [
        c for s in cur.semesters for c in s.courses if c.is_audit
    ]
    assert {a.course_code for a in audits} >= {"AUD-1", "AUD-2", "AUD-3"}
    assert all(a.credits == 0 for a in audits)
    assert all(a.component_kind == "audit" for a in audits)


def test_2026_gpc_rows_excluded_from_totals():
    cur = _extract(2026)
    gpcs = [c for s in cur.semesters for c in s.courses if c.component_kind == "gpc"]
    assert gpcs, "expected UGPC000x project-communication rows"
    assert all(g.credits == 0 for g in gpcs)
    # Including their 100 marks would break declared == computed.
    for sem in cur.semesters:
        raw_sum = sum(c.total_marks or 0 for c in sem.courses)
        if any(c.component_kind == "gpc" for c in sem.courses):
            assert raw_sum != sem.declared_total_marks


# ---------------------------------------------------------------------------
# Non-fabrication, determinism, read-only guarantees
# ---------------------------------------------------------------------------


def test_no_syllabus_fields_are_fabricated():
    cur = _extract(2026)
    course = cur.semesters[0].courses[0]
    # The extraction model must not carry syllabus/outcome fields at all —
    # the source PDFs contain no unit-wise syllabus or learning outcomes.
    for forbidden in ("syllabus", "outcome", "description", "objectives"):
        assert forbidden not in course.__dataclass_fields__


def test_extraction_is_deterministic():
    found = [d for d in discover_pdfs() if d.year == 2025][0]
    a = extract_curriculum(found.path, year_hint=2025).to_dict()
    b = extract_curriculum(found.path, year_hint=2025).to_dict()
    assert a == b


def test_source_pdfs_never_modified():
    for d in discover_pdfs():
        before = hashlib.sha256(d.path.read_bytes()).hexdigest()
        extract_curriculum(d.path, year_hint=d.year)
        after = hashlib.sha256(d.path.read_bytes()).hexdigest()
        assert before == after == _extract(d.year).sha256


def test_missing_pdf_raises():
    with pytest.raises(ExtractionError):
        extract_curriculum(Path("does/not/exist.pdf"))


# ---------------------------------------------------------------------------
# Cell-level helpers
# ---------------------------------------------------------------------------


def test_parse_number_keeps_non_numeric_raw():
    assert parse_number("15+2*") == (None, "15+2*")
    assert parse_number("20.5") == (20.5, None)
    assert parse_number("-") == (None, None)
    assert parse_number(None) == (None, None)
    assert parse_number("3*") == (3.0, "value marked with '*' in source")


def test_normalize_course_code():
    assert normalize_course_code("UGPC0001 F")[0] == "UGPC0001"
    assert normalize_course_code("BTD50115")[0] == "BTD50115"
    assert normalize_course_code("") == (None, None)
    code, note = normalize_course_code("UGPC0001 F")
    assert code == "UGPC0001" and "stray" in note
