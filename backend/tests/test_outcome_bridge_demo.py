"""Tests for the provisional outcome-bridge demonstration (DSA pair).

Isolated throwaway DB: never touches the live DB or analysis-facing tables.
"""
from __future__ import annotations

import json

import pytest

from app.models import (
    Analysis,
    AnalysisPair,
    LearningOutcome,
    OutcomeBridgeScenario,
    OutcomeBridgeSuggestion,
    OutcomeMapping,
    StudentCase,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusOutcome,
)
from app.services import detailed_syllabus as ds
from app.services import outcome_bridge_service as obs


@pytest.fixture()
def bridge(syl):
    for spec in ds.DOCS:
        extracted = ds.extract_document(spec)
        validation = ds.validate_extracted(extracted, syl)
        ds.import_document(syl, extracted, validation, apply=True)
    return syl


def test_payload_provenance_and_shape(bridge):
    p = obs.build_bridge(bridge)
    assert p["experimental"] is True
    assert p["provisional_label"] == obs.PROVISIONAL_LABEL
    assert p["source"]["provenance"] == obs.PROVENANCE_2023
    assert p["target"]["provenance"] == obs.PROVENANCE_2026
    assert p["source"]["course_code"] == "ESCD302"
    assert p["target"]["course_code"] == "BES00023"
    src = bridge.query(SyllabusDocument).filter(SyllabusDocument.year == 2023).one()
    tgt = bridge.query(SyllabusDocument).filter(SyllabusDocument.year == 2026).one()
    assert p["source"]["sha256"] == src.sha256
    assert p["target"]["sha256"] == tgt.sha256
    assert p["source"]["page_count"] == src.page_count
    assert p["target"]["page_count"] == tgt.page_count == 18
    assert p["source"]["outcome_count"] == 4
    assert p["target"]["outcome_count"] == 5
    assert p["scenario"]["status"] == "provisional_research_demo"
    assert p["adjudication"]["pending"] is True


def test_upsert_is_idempotent(bridge):
    p1 = obs.build_bridge(bridge)
    n1 = bridge.query(OutcomeBridgeSuggestion).count()
    p2 = obs.build_bridge(bridge)
    assert bridge.query(OutcomeBridgeScenario).count() == 1
    assert bridge.query(OutcomeBridgeSuggestion).count() == n1
    assert p1["scenario"]["id"] == p2["scenario"]["id"]
    assert p1["stored_suggestions"] == p2["stored_suggestions"]


def test_target_counted_once_multiple_sources_ok(bridge):
    p = obs.build_bridge(bridge)
    rows = bridge.query(OutcomeBridgeSuggestion).all()
    counted = [r for r in rows if r.counts_toward_coverage]
    assert len(counted) == 5
    assert len({r.target_outcome_id for r in counted}) == 5
    assert len([r for r in rows if r.is_best_match]) == 5
    for block in p["target_outcomes"]:
        assert len(block["suggested_source_outcomes"]) >= 1


def test_suggestions_never_covered_and_isolation(bridge):
    obs.build_bridge(bridge)
    rows = bridge.query(OutcomeBridgeSuggestion).all()
    assert rows
    assert all(r.covered_flag is None for r in rows)
    assert all(r.faculty_adjudication_pending for r in rows)
    assert all(r.coverage_status == "pending_faculty_adjudication" for r in rows)
    assert all(r.bloom_uncertainty_note for r in rows)
    for model in (OutcomeMapping, LearningOutcome, Analysis, AnalysisPair, StudentCase):
        assert bridge.query(model).count() == 0


def test_texts_pages_and_modules_preserved(bridge):
    p = obs.build_bridge(bridge)
    for block in p["target_outcomes"]:
        t = bridge.get(SyllabusOutcome, block["outcome_id"])
        assert block["description"] == t.description
        assert block["source_page"] == t.source_page
        assert block["bloom_inferred"] is True
        assert block["bloom_uncertainty_note"]
        for s in block["suggested_source_outcomes"]:
            src = bridge.get(SyllabusOutcome, s["source_outcome_id"])
            assert s["source_description"] == src.description
            assert s["source_page"] == src.source_page
        assert block["supporting_modules"]
        for m in block["supporting_modules"]:
            assert 1 <= m["module_index"] <= 5
            assert m["module_type"] == "Module"
            assert "suggestion only" in m["method"]


def test_equations_honour_evidence_rules(bridge):
    p = obs.build_bridge(bridge)
    eqs = p["equations"]
    assert eqs["equation1"]["status"] == "ok"
    assert eqs["equation1"]["source_weekly_ltp"]
    assert eqs["equation1"]["target_weekly_ltp"]
    assert eqs["equation2"]["status"] == "ok"
    assert eqs["equation3"] is None
    assert eqs["equation4"] is None
    assert eqs["equation3_status"] == "insufficient_evidence"
    assert len(eqs["unresolved_outcome_ids"]) == 5
    strict = eqs["equation5_strict"]["equation5"]
    partial = eqs["equation5_partial"]["equation5"]
    assert strict["status"] == "incomplete"
    assert strict["value"] is None
    assert partial["status"] == "provisional_incomplete"
    assert partial["value"] is not None
    assert eqs["missing_eq5_components"] == ["S_lo", "S_cog", "S_pre"]
    sim = eqs["simulated_faculty_decision_demo"]
    assert "SIMULATED" in sim["label"]
    assert sim["status"] == "ok"
    assert sim["equation3"]["value"] == 1.0


def test_api_endpoints(bridge):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    def override():
        yield bridge

    app.dependency_overrides[get_db] = override
    try:
        with TestClient(app) as c:
            r = c.get("/api/syllabus/outcome-demo")
            assert r.status_code == 200
            body = r.json()
            assert body["experimental"] is True
            assert body["target"]["course_code"] == "BES00023"
            assert body["equations"]["equation3_status"] == "insufficient_evidence"
            n = len(body["stored_suggestions"])
            r2 = c.post("/api/syllabus/outcome-demo/rebuild")
            assert r2.status_code == 200
            assert r2.json()["scenario"]["id"] == body["scenario"]["id"]
            assert len(r2.json()["stored_suggestions"]) == n
    finally:
        app.dependency_overrides.pop(get_db, None)


# --- interactive simulation: unknowns, invariants, alternatives, formulas ---


def _target_ids(bridge) -> list[int]:
    doc = bridge.query(SyllabusDocument).filter(SyllabusDocument.year == 2026).one()
    course = (
        bridge.query(SyllabusCourse)
        .filter(
            SyllabusCourse.syllabus_document_id == doc.id,
            SyllabusCourse.course_code == "BES00023",
        )
        .one()
    )
    return [o.id for o in sorted(course.outcomes, key=lambda x: x.outcome_code)]


def _counts(bridge) -> dict[str, int]:
    return {
        "scenarios": bridge.query(OutcomeBridgeScenario).count(),
        "suggestions": bridge.query(OutcomeBridgeSuggestion).count(),
        "outcome_mappings": bridge.query(OutcomeMapping).count(),
        "learning_outcomes": bridge.query(LearningOutcome).count(),
        "analyses": bridge.query(Analysis).count(),
        "student_cases": bridge.query(StudentCase).count(),
    }


def test_simulate_unknowns_all_unresolved(bridge):
    obs.build_bridge(bridge)
    ids = _target_ids(bridge)
    r = obs.simulate_decisions(bridge, {str(i): "unresolved" for i in ids})
    assert r["equation3_status"] == "insufficient_evidence"
    assert r["equation3"] is None
    assert r["equation4"] is None
    assert sorted(r["unresolved_outcome_ids"]) == sorted(ids)
    assert r["all_resolved"] is False
    assert "never treated as not covered" in r["equation3_explanation"]


def test_simulate_partial_resolution_never_counts_unresolved(bridge):
    obs.build_bridge(bridge)
    ids = _target_ids(bridge)
    # Explicit states on 3 of 5; 2 left missing (default unresolved).
    r = obs.simulate_decisions(
        bridge,
        {str(ids[0]): "covered", str(ids[1]): "not_covered", str(ids[2]): "covered"},
    )
    assert r["equation3_status"] == "insufficient_evidence"
    assert r["equation3"] is None
    assert r["equation4"] is None
    assert sorted(r["unresolved_outcome_ids"]) == sorted([ids[3], ids[4]])
    assert r["resolved_count"] == 3
    assert r["unresolved_count"] == 2


def test_simulate_rejects_invalid_input(bridge):
    obs.build_bridge(bridge)
    ids = _target_ids(bridge)
    with pytest.raises(ValueError, match="Invalid decision value"):
        obs.simulate_decisions(bridge, {str(ids[0]): "maybe"})
    with pytest.raises(ValueError, match="Unknown target outcome id"):
        obs.simulate_decisions(bridge, {"999999": "covered"})


def test_simulate_no_credit_award_invariants(bridge):
    obs.build_bridge(bridge)
    ids = _target_ids(bridge)
    before = _counts(bridge)
    for decisions in (
        {str(i): "unresolved" for i in ids},
        {str(i): "covered" for i in ids},
        {str(i): "not_covered" for i in ids},
    ):
        r = obs.simulate_decisions(bridge, decisions)
        assert r["credit_awarded"] is False
        assert r["db_writes"] is False
        assert "no academic credit" in r["simulation_label"]
        assert r["provisional_label"] == obs.PROVISIONAL_LABEL
    bridge.rollback()  # read-only path leaves nothing to keep
    assert _counts(bridge) == before
    # Stored suggestions untouched: still all unresolved / pending.
    rows = bridge.query(OutcomeBridgeSuggestion).all()
    assert rows and all(r.covered_flag is None for r in rows)


def test_similarity_matrix_includes_alternatives(bridge):
    p = obs.build_bridge(bridge)
    matrix = p["similarity_matrix"]
    assert len(matrix) == 5
    assert all(len(entry["pairs"]) == 4 for entry in matrix)
    assert sum(len(e["pairs"]) for e in matrix) == 20
    tgt_co4 = next(
        e for e in matrix
        if e["target_outcome_code"] == "CO4"
    )
    # Alternative must be inspectable: source CO4 paired against target CO4.
    pair_co4 = next(
        pr for pr in tgt_co4["pairs"] if pr["source_outcome_code"] == "CO4"
    )
    assert isinstance(pair_co4["similarity"], float)
    assert 0.0 <= pair_co4["similarity"] <= 1.0
    assert pair_co4["is_best"] is False  # best for target CO4 is source CO1
    best = next(pr for pr in tgt_co4["pairs"] if pr["is_best"])
    assert best["source_outcome_code"] == "CO1"
    # Every pair carries the original source text.
    assert all(pr["source_description"] for pr in tgt_co4["pairs"])


def test_formula_correctness_simulated_equations(bridge):
    obs.build_bridge(bridge)
    ids = _target_ids(bridge)
    # All covered -> Eq.3 = 1.0 with equal default weights, Eq.4 = 1 - Eq.3.
    r = obs.simulate_decisions(bridge, {str(i): "covered" for i in ids})
    assert r["equation3_status"] == "ok"
    assert r["equation3"]["value"] == 1.0
    assert r["equation4"]["value"] == 0.0
    assert r["weights_assumption"]["value"] == 1.0
    assert r["weights_assumption"]["label"] == "assumption_default_not_university_weight"
    # S_lo mirrors Eq.3 when resolved.
    assert r["components"]["S_lo"]["value"] == 1.0

    # All not covered -> Eq.3 = 0.0, Eq.4 = 1.0.
    r = obs.simulate_decisions(bridge, {str(i): "not_covered" for i in ids})
    assert r["equation3"]["value"] == 0.0
    assert r["equation4"]["value"] == 1.0

    # Mixed: 2 of 5 covered, equal weights 1.0 -> 0.4; Eq.4 = 1 - Eq.3.
    r = obs.simulate_decisions(
        bridge,
        {str(ids[0]): "covered", str(ids[1]): "covered",
         str(ids[2]): "not_covered", str(ids[3]): "not_covered",
         str(ids[4]): "not_covered"},
    )
    assert r["equation3"]["value"] == pytest.approx(0.4, abs=1e-9)
    assert r["equation4"]["value"] == pytest.approx(1 - 0.4, abs=1e-6)
    assert r["equation4"]["value"] == pytest.approx(
        1 - r["equation3"]["value"], abs=1e-9
    )


def test_simulated_eq5_never_invents_missing_evidence(bridge):
    obs.build_bridge(bridge)
    ids = _target_ids(bridge)
    r = obs.simulate_decisions(bridge, {str(i): "covered" for i in ids})
    # S_pre has no genuine evidence for this pair -> Eq.5 simulated NOT shown.
    assert r["simulated_eq5"] is None
    assert "S_pre" in r["simulated_eq5_missing_components"]
    assert r["components"]["S_pre"]["value"] is None
    assert "never invented" in r["simulated_eq5_note"]
    # Bloom-derived S_cog (if present) is flagged as inferred/unapproved.
    cog = r["components"]["S_cog"]
    assert "NOT faculty-approved" in cog["source"]


def test_api_simulate_endpoint(bridge):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    def override():
        yield bridge

    app.dependency_overrides[get_db] = override
    try:
        with TestClient(app) as c:
            ids = _target_ids(bridge)
            before = _counts(bridge)
            r = c.post(
                "/api/syllabus/outcome-demo/simulate",
                json={"decisions": {str(i): "unresolved" for i in ids}},
            )
            assert r.status_code == 200
            body = r.json()
            assert body["credit_awarded"] is False
            assert body["db_writes"] is False
            assert body["equation3_status"] == "insufficient_evidence"

            r_ok = c.post(
                "/api/syllabus/outcome-demo/simulate",
                json={"decisions": {str(i): "covered" for i in ids}},
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["equation3"]["value"] == 1.0

            bad = c.post(
                "/api/syllabus/outcome-demo/simulate",
                json={"decisions": {str(ids[0]): "maybe"}},
            )
            assert bad.status_code == 400
            unknown = c.post(
                "/api/syllabus/outcome-demo/simulate",
                json={"decisions": {"999999": "covered"}},
            )
            assert unknown.status_code == 400
            assert _counts(bridge) == before
    finally:
        app.dependency_overrides.pop(get_db, None)
