"""Tests for detailed-syllabus extraction, validation and idempotent import.

These tests build their own throwaway SQLite database so they never touch the
shared test DB, the live DB, or any analysis-facing tables.
"""
from __future__ import annotations

import json

import pytest

from app.models import (
    Course,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    LearningOutcome,
    Programme,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusModule,
    SyllabusOutcome,
    University,
)
from app.services import detailed_syllabus as ds


def test_extraction_structure_and_provenance():
    ex2023 = ds.extract_document(ds.DOCS[0])
    ex2026 = ds.extract_document(ds.DOCS[1])

    assert ex2023["authority_class"] == "university_provided"
    assert ex2023["format"] == "legacy2023"
    assert ex2023["sha256"] == (
        "5e1cc4fab1c383106abf37d62e87219dc9c157e48712bd6705911b0ec716e831"
    )
    assert ex2023["page_count"] == 22
    assert len(ex2023["sections"]) == 9
    # 9 (was 8): the AUD-3 summary-table row is now parsed (AUD-<digit> codes).
    assert len(ex2023["structure_rows"]) == 9

    assert ex2026["authority_class"] == "ai_reconstructed_provisional_2026"
    assert ex2026["format"] == "provisional2026"
    assert ex2026["sha256"] == (
        "ac0f4d8d7f000b5313fd6b6d5e288446dbbd4d4dd02c83a3060022c85004b1c3"
    )
    assert ex2026["page_count"] == 18
    assert len(ex2026["sections"]) == 9
    assert len(ex2026["structure_rows"]) == 9

    codes = {s["course_code"] for s in ex2023["sections"]}
    assert "BSCD301" in codes
    assert "AUD-3" in codes
    assert any(s["objectives_text"] for s in ex2023["sections"])
    assert any(s["modules"] for s in ex2023["sections"])
    assert any(s["outcomes"] for s in ex2023["sections"])

    bes = next(s for s in ex2026["sections"] if s["course_code"] == "BES00023")
    assert len(bes["modules"]) == 5
    assert all(m["module_type"] == "Module" for m in bes["modules"])


def test_infer_bloom_is_inference_only():
    assert ds.infer_bloom("Define the fundamental of IoT")[0] == 0
    assert ds.infer_bloom("Analyze resource management")[0] == 3
    assert ds.infer_bloom("Design a scalable system")[0] == 5
    level, method = ds.infer_bloom("Zzz unknown token")
    assert level is None
    assert "verb_lexicon" in method


_BOILERPLATE = [
    "BRAINWARE UNIVERSITY",
    "SCHOOL OF ENGINEERING",
    "DEPARTMENT OF COMPUTER SCIENCE",
    "Bachelor of Technology in Computer Science",
    "PROVISIONAL PROJECT RECONSTRUCTION",
    "2026 subject structure supplied by requester",
]


def _all_text_fields(ex):
    for s in ex["sections"]:
        yield s["course_code"], s.get("objectives_text") or ""
        yield s["course_code"], s.get("prerequisites_text") or ""
        yield s["course_code"], s.get("textbooks_text") or ""
        yield s["course_code"], s.get("references_text") or ""
        yield s["course_code"], s.get("reconstruction_note") or ""
        for o in s["outcomes"]:
            yield s["course_code"], o["description"]
        for m in s["modules"]:
            yield s["course_code"], (m.get("title") or "") + " " + (m.get("content") or "")


def test_no_running_header_footer_or_page_number_contamination():
    for spec in ds.DOCS:
        ex = ds.extract_document(spec)
        for code, text in _all_text_fields(ex):
            low = text.lower()
            for bad in _BOILERPLATE:
                assert bad.lower() not in low, (spec["year"], code, bad, text)
            for line in text.splitlines():
                assert not line.strip().isdigit(), (spec["year"], code, line)


def test_bes00023_is_clean_and_complete():
    ex = ds.extract_document(ds.DOCS[1])
    bes = next(s for s in ex["sections"] if s["course_code"] == "BES00023")
    assert bes["source_page"] == 7
    assert len(bes["outcomes"]) == 5
    assert [o["outcome_code"] for o in bes["outcomes"]] == [
        "CO1", "CO2", "CO3", "CO4", "CO5"
    ]
    assert len(bes["modules"]) == 5
    assert all(m["module_type"] == "Module" for m in bes["modules"])
    assert [m["title"] for m in bes["modules"]] == [
        "Introduction and Complexity Analysis",
        "Arrays, Stacks and Queues",
        "Linked Lists",
        "Searching, Sorting and Hashing",
        "Trees and Graphs",
    ]
    assert [m["hours"] for m in bes["modules"]] == [5.0, 9.0, 7.0, 12.0, 12.0]
    assert bes["references_text"] == (
        "1. Mark Allen Weiss, Data Structures and Algorithm Analysis in C.\n"
        "2. Thomas H. Cormen et al., Introduction to Algorithms."
    )
    assert bes["textbooks_text"] == (
        "1. Ellis Horowitz, Sartaj Sahni and Susan Anderson-Freed, "
        "Fundamentals of Data Structures in C.\n"
        "2. Yashavant Kanetkar, Data Structures Through C."
    )
    assert "BRAINWARE" not in bes["modules"][3]["content"]


def test_escd302_co_texts_and_books_are_complete():
    ex = ds.extract_document(ds.DOCS[0])
    esc = next(s for s in ex["sections"] if s["course_code"] == "ESCD302")
    assert esc["outcomes"][0]["description"] == (
        "Define and illustrate the time and space complexities to analyze "
        "the algorithms."
    )
    assert esc["outcomes"][3]["description"] == (
        "State and Illustrate the various kinds of non linear data structure "
        "to write the program on non linear data structure."
    )
    assert esc["modules"][4]["content"] == (
        "Trees: Basic Tree Terminologies, Different types of Trees: Binary "
        "Tree, Threaded Binary Tree, Binary Search Tree, AVL Tree, B Tree, "
        "B+ Tree. Graph: Basic Terminologies and Representations, Graph "
        "search and traversal algorithms: BFS and DFS."
    )
    assert "Text books" not in esc["modules"][4]["content"]
    assert esc["references_text"] == (
        "1.\nData Structures, and Algorithm Analysis in C, Mark Allen Weiss, "
        "Pearson, 2nd Edition,1996.\n2.\nData Structures and Program Design "
        "in C, Robert Kruse, C.L.Tondo, “Bruce Leung, Shashi Mogalla”,\n"
        "Pearson, 2nd Edition."
    )
    assert [m["hours"] for m in esc["modules"]] == [5.0, 9.0, 7.0, 12.0, 12.0]


def test_co_text_continues_across_page_break():
    ex = ds.extract_document(ds.DOCS[0])
    bscd = next(s for s in ex["sections"] if s["course_code"] == "BSCD301")
    assert bscd["outcomes"][0]["description"] == (
        "Remember and understand the concept of differentiation of vector "
        "functions and definite integral for evaluating surface areas and "
        "volumes and solve and evaluate related problems."
    )


def test_all_eighteen_courses_have_content():
    for spec in ds.DOCS:
        ex = ds.extract_document(spec)
        assert len(ex["sections"]) == 9
        for s in ex["sections"]:
            assert s["course_code"]
            assert len(s["outcomes"]) >= 4
            for o in s["outcomes"]:
                assert o["description"].strip()
            assert len(s["modules"]) >= 3
            for m in s["modules"]:
                assert m["content"] or m["title"]


def test_validation_matches_official_structure(syl):
    for spec in ds.DOCS:
        extracted = ds.extract_document(spec)
        validation = ds.validate_extracted(extracted, syl)
        statuses = {v["status"] for v in validation}
        assert "unmatched" not in statuses, validation
        assert "mismatch" not in statuses, validation
        assert statuses == {"matched"}


def test_import_is_idempotent_and_isolated(syl):
    # Baseline: no analysis-facing rows.
    assert syl.query(CourseVersion).count() == 0
    assert syl.query(LearningOutcome).count() == 0

    for spec in ds.DOCS:
        extracted = ds.extract_document(spec)
        validation = ds.validate_extracted(extracted, syl)
        stats = ds.import_document(syl, extracted, validation, apply=True)
        assert stats["document_inserted"] == 1
        assert stats["unmatched"] == []
        assert stats["mismatched"] == []

    assert syl.query(SyllabusDocument).count() == 2
    assert syl.query(SyllabusCourse).count() == 18
    assert syl.query(SyllabusOutcome).count() > 0
    assert syl.query(SyllabusModule).count() > 0

    docs = syl.query(SyllabusDocument).all()
    assert {d.year for d in docs} == {2023, 2026}
    assert {d.authority_class for d in docs} == {
        "university_provided",
        "ai_reconstructed_provisional_2026",
    }

    # Every outcome keeps the provenance authority class via its course.
    for course in syl.query(SyllabusCourse).all():
        assert course.authority_class in {
            "university_provided",
            "ai_reconstructed_provisional_2026",
        }
        assert course.structure_match_status in {"matched", "unchecked"}

    # Idempotency: re-import updates, never duplicates.
    counts_before = (
        syl.query(SyllabusCourse).count(),
        syl.query(SyllabusOutcome).count(),
        syl.query(SyllabusModule).count(),
    )
    for spec in ds.DOCS:
        extracted = ds.extract_document(spec)
        validation = ds.validate_extracted(extracted, syl)
        stats = ds.import_document(syl, extracted, validation, apply=True)
        assert stats["courses_inserted"] == 0
        assert stats["courses_updated"] == 9
    counts_after = (
        syl.query(SyllabusCourse).count(),
        syl.query(SyllabusOutcome).count(),
        syl.query(SyllabusModule).count(),
    )
    assert counts_before == counts_after

    # Isolation: no analysis-facing rows were created.
    assert syl.query(Course).count() == 0
    assert syl.query(CourseVersion).count() == 0
    assert syl.query(LearningOutcome).count() == 0


def test_syllabus_api(monkeypatch, syl):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    def override():
        yield syl

    app.dependency_overrides[get_db] = override
    try:
        with TestClient(app) as c:
            empty = c.get("/api/syllabus/documents")
            assert empty.status_code == 200
            assert empty.json() == []

            courses = c.get("/api/syllabus/courses?year=2023")
            assert courses.status_code == 200
            assert courses.json() == []

        # Import then re-check via the API.
        for spec in ds.DOCS:
            extracted = ds.extract_document(spec)
            validation = ds.validate_extracted(extracted, syl)
            ds.import_document(syl, extracted, validation, apply=True)

        with TestClient(app) as c:
            docs = c.get("/api/syllabus/documents").json()
            assert {d["course_count"] for d in docs} == {9}

            course_id = c.get("/api/syllabus/courses?year=2023").json()[0]["id"]
            detail = c.get(f"/api/syllabus/courses/{course_id}")
            assert detail.status_code == 200
            body = detail.json()
            assert "outcomes" in body and "modules" in body
            assert isinstance(json.loads(body["header_json"] or "{}"), dict)

            cmp_resp = c.get("/api/syllabus/experimental/compare")
            assert cmp_resp.status_code == 200
            cmp_body = cmp_resp.json()
            assert cmp_body["experimental"] is True
            assert set(cmp_body["years"].keys()) == {"2023", "2026"}
            assert (
                cmp_body["years"]["2026"]["authority_class"]
                == "ai_reconstructed_provisional_2026"
            )

            missing = c.get("/api/syllabus/courses/999999")
            assert missing.status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)
