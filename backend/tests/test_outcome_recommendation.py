"""Tests for the AI-assisted learning-outcome coverage recommendation layer.

Regression tests written BEFORE the implementation (Phase 5 requirement).

Scope guarantees asserted here:
- Recommendations are ADVISORY. They never approve an outcome, never award
  credit, never write to the database, and never become an Eq.3/Eq.4 value.
- Unknown/uncertain/possible-gap recommendations are never silently turned
  into "not covered".
- Provenance (document sha256, authority class, provisional warnings) is
  carried on every recommendation.
"""
from __future__ import annotations

import pytest

from app.models import (
    Analysis,
    LearningOutcome,
    OutcomeBridgeScenario,
    OutcomeBridgeSuggestion,
    OutcomeMapping,
    StudentCase,
    SyllabusCourse,
    SyllabusDocument,
)
from app.services import detailed_syllabus as ds
from app.services import outcome_bridge_service as obs

RECOMMENDATION_STATUSES = {"LIKELY_COVERED", "POSSIBLE_GAP", "UNCERTAIN"}


@pytest.fixture()
def bridge(syl):
    for spec in ds.DOCS:
        extracted = ds.extract_document(spec)
        validation = ds.validate_extracted(extracted, syl)
        ds.import_document(syl, extracted, validation, apply=True)
    return syl


def _counts(db) -> dict[str, int]:
    return {
        "scenarios": db.query(OutcomeBridgeScenario).count(),
        "suggestions": db.query(OutcomeBridgeSuggestion).count(),
        "outcome_mappings": db.query(OutcomeMapping).count(),
        "learning_outcomes": db.query(LearningOutcome).count(),
        "analyses": db.query(Analysis).count(),
        "student_cases": db.query(StudentCase).count(),
    }


def _recs(db):
    from app.services import outcome_recommendation_service as rec

    return rec.generate_recommendations(db)


def _by_code(recs, code):
    return next(r for r in recs if r["target_outcome_code"] == code)


def test_recommendation_payload_shape_and_provenance(bridge):
    recs = _recs(bridge)
    assert len(recs) == 5
    for r in recs:
        assert r["recommendation"] in RECOMMENDATION_STATUSES
        assert r["target_outcome_code"].startswith("CO")
        assert r["target_description"]
        assert r["source_provenance"] == obs.PROVENANCE_2023
        assert r["target_provenance"] == obs.PROVENANCE_2026
        assert len(r["source_sha256"]) == 64
        assert len(r["target_sha256"]) == 64
        assert r["provisional_warning"]
        assert "PROVISIONAL EXPERIMENTAL RECOMMENDATION" in r["label"]
        assert r["rationale"]
        assert r["uncertainty"]
        assert isinstance(r["supporting_source_outcomes"], list)
        assert isinstance(r["supporting_source_modules"], list)
        assert isinstance(r["target_modules"], list)


def test_co4_prefers_topic_aligned_source_over_cosine_best(bridge):
    """CO4 regression: the embedding best match (source CO1) is a false best.

    Target CO4 is about trees/graphs/traversal; source CO4 + source module M5
    carry that content. The recommendation must align on topic/module
    evidence, and must still expose the cosine-best alternative.
    """
    recs = _recs(bridge)
    r = _by_code(recs, "CO4")
    assert r["recommendation"] == "LIKELY_COVERED"
    assert r["primary_source_outcome_code"] == "CO4"
    codes = [s["source_outcome_code"] for s in r["supporting_source_outcomes"]]
    assert "CO4" in codes
    assert "CO1" in codes  # cosine-best alternative is NOT excluded
    cosine_best = max(
        r["supporting_source_outcomes"], key=lambda s: s["similarity"]
    )
    assert cosine_best["source_outcome_code"] == "CO1"
    assert r["primary_source_outcome_code"] != cosine_best["source_outcome_code"]
    # the source module carrying trees/graphs must be cited as evidence
    module_texts = " ".join(
        (m.get("content") or "") + " " + (m.get("title") or "")
        for m in r["supporting_source_modules"]
    ).lower()
    assert "tree" in module_texts or "graph" in module_texts
    # rationale must disclose the discrepancy, not hide it
    assert "cosine" in r["rationale"].lower()


def test_multiple_supporting_source_outcomes_and_single_count(bridge):
    recs = _recs(bridge)
    for r in recs:
        assert len(r["supporting_source_outcomes"]) >= 1
        # each target outcome is counted exactly once in the recommendation set
        codes = [x["target_outcome_code"] for x in recs]
        assert len(codes) == len(set(codes))
    r4 = _by_code(recs, "CO4")
    assert len(r4["supporting_source_outcomes"]) >= 2


def test_missing_topic_evidence_is_possible_gap_not_not_covered(bridge):
    """Target CO5 (select/justify design choices).

    The target's TOPIC concepts are present in the source, so keyword absence
    ("algorithmic", "choice", "given", "justify", "select") must NOT prove a
    gap. The status is UNCERTAIN with the absent lexical words disclosed only
    as a diagnostic, and never "not covered".

    (Before the concept layer this outcome was POSSIBLE_GAP on keyword
    absence alone; the concept rule required by the multi-course analysis
    changed it.)
    """
    recs = _recs(bridge)
    r = _by_code(recs, "CO5")
    assert r["recommendation"] in ("UNCERTAIN", "POSSIBLE_GAP")
    assert r["recommendation"] != "LIKELY_COVERED"
    assert r["suggested_simulation_state"] == "unresolved"
    assert r["suggested_simulation_state"] != "not_covered"
    # the lexical words are disclosed as a diagnostic only
    assert r["concept_support"]["absent_words"]
    # ... and the decision is made on concepts, not on those words
    assert r["concept_support"]["corpus_concept_support_ratio"] > 0.0


def test_keyword_absence_alone_is_never_a_gap(bridge):
    """A target outcome whose words are missing but whose concepts are
    covered must not be reported as a gap."""
    recs = _recs(bridge)
    for r in recs:
        cs = r["concept_support"]
        if r["recommendation"] == "POSSIBLE_GAP":
            assert cs["absent_concepts"], (
                "a possible gap must name absent academic concepts"
            )
        if cs["corpus_concept_support_ratio"] >= 0.75 and not cs["absent_concepts"]:
            assert r["recommendation"] != "POSSIBLE_GAP"


def test_contradicted_cognitive_evidence_is_uncertain(bridge):
    """Target CO1: strong topic/module evidence but inferred Bloom depth
    contradicts (source B0 'define' vs target B4 'estimate') -> UNCERTAIN."""
    recs = _recs(bridge)
    r = _by_code(recs, "CO1")
    assert r["recommendation"] == "UNCERTAIN"
    assert r["suggested_simulation_state"] == "unresolved"
    assert r["cognitive_evidence"]["compatible"] is False
    assert "cognitive" in r["rationale"].lower() or "bloom" in r["rationale"].lower()


def test_similarity_above_threshold_is_not_coverage_decision(bridge):
    """Both directions of the rule are asserted:
    - CO1 cosine > 0.75 but UNCERTAIN (cosine alone never confirms coverage)
    - CO4 cosine-best < 0.75 yet LIKELY_COVERED (cosine below 0.75 is never
      proof of a gap)
    """
    recs = _recs(bridge)
    c1 = _by_code(recs, "CO1")
    c4 = _by_code(recs, "CO4")
    assert max(s["similarity"] for s in c1["supporting_source_outcomes"]) > 0.75
    assert c1["recommendation"] == "UNCERTAIN"
    assert max(s["similarity"] for s in c4["supporting_source_outcomes"]) < 0.75
    assert c4["recommendation"] == "LIKELY_COVERED"


def test_uncertain_and_gap_never_suggest_not_covered(bridge):
    for r in _recs(bridge):
        if r["recommendation"] in ("UNCERTAIN", "POSSIBLE_GAP"):
            assert r["suggested_simulation_state"] == "unresolved"
        else:
            assert r["suggested_simulation_state"] == "covered"


def test_suggested_simulation_state_is_never_not_covered(bridge):
    """The pre-fill value the UI consumes may only be 'covered' or
    'unresolved'. 'not_covered' is never emitted for any recommendation."""
    for r in _recs(bridge):
        assert r["suggested_simulation_state"] in ("covered", "unresolved")
        assert r["suggested_simulation_state"] != "not_covered"


def test_prefill_only_covers_likely_covered_outcomes(bridge):
    """Exactly the LIKELY_COVERED recommendations may pre-fill as covered;
    UNCERTAIN and POSSIBLE_GAP stay unresolved for faculty adjudication."""
    recs = _recs(bridge)
    prefill_covered = {
        r["target_outcome_id"]
        for r in recs
        if r["suggested_simulation_state"] == "covered"
    }
    likely = {
        r["target_outcome_id"]
        for r in recs
        if r["recommendation"] == "LIKELY_COVERED"
    }
    assert prefill_covered == likely


def test_summary_counts_match_recommendations(bridge):
    payload = obs.build_bridge(bridge)
    recs = payload["ai_recommendations"]
    summary = payload["ai_recommendation_summary"]
    assert summary["likely_covered"] == sum(
        1 for r in recs if r["recommendation"] == "LIKELY_COVERED"
    )
    assert summary["possible_gap"] == sum(
        1 for r in recs if r["recommendation"] == "POSSIBLE_GAP"
    )
    assert summary["uncertain"] == sum(
        1 for r in recs if r["recommendation"] == "UNCERTAIN"
    )
    assert summary["likely_covered"] + summary["possible_gap"] + summary["uncertain"] == len(
        recs
    )


def test_recommendations_cannot_approve_outcomes_or_award_credit(bridge):
    payload = obs.build_bridge(bridge)
    recs = payload["ai_recommendations"]
    assert recs
    for r in recs:
        assert "covered_flag" not in r
        assert "approved" not in r
        assert r.get("approves_outcome") is False
        assert r.get("awards_credit") is False
        assert r.get("faculty_adjudication_pending") is True
    assert payload["ai_recommendation_credit_awarded"] is False
    assert payload["ai_recommendation_approves_outcomes"] is False


def test_recommendations_write_nothing_to_the_database(bridge):
    before = _counts(bridge)
    _recs(bridge)
    _recs(bridge)
    # The recommendation layer never creates or updates a single row.
    assert _counts(bridge) == before
    # The bridge service only touches its own isolated tables; analysis-facing
    # tables stay untouched.
    obs.build_bridge(bridge)
    after = _counts(bridge)
    assert after["outcome_mappings"] == before["outcome_mappings"]
    assert after["learning_outcomes"] == before["learning_outcomes"]
    assert after["analyses"] == before["analyses"]
    assert after["student_cases"] == before["student_cases"]


def test_bloom_levels_marked_inferred_and_uncertain(bridge):
    recs = _recs(bridge)
    for r in recs:
        cog = r["cognitive_evidence"]
        assert cog["bloom_status"] == "inferred_not_faculty_approved"
        assert cog["target_bloom_inferred"] is True
        assert cog["source_bloom_inferred"] is True
        assert "not faculty-approved" in cog["note"].lower()


def test_provenance_documents_match_the_stored_syllabus(bridge):
    recs = _recs(bridge)
    src = bridge.query(SyllabusDocument).filter(SyllabusDocument.year == 2023).one()
    tgt = bridge.query(SyllabusDocument).filter(SyllabusDocument.year == 2026).one()
    for r in recs:
        assert r["source_sha256"] == src.sha256
        assert r["target_sha256"] == tgt.sha256
        assert r["source_authority_class"] == "university_provided"
        assert r["target_authority_class"] == "ai_reconstructed_provisional_2026"
        assert r["source_page_count"] == src.page_count
        assert r["target_page_count"] == tgt.page_count


def test_api_exposes_ai_recommendations(bridge):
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
            recs = body["ai_recommendations"]
            assert len(recs) == 5
            assert {x["recommendation"] for x in recs} <= RECOMMENDATION_STATUSES
            assert body["ai_recommendation_credit_awarded"] is False
            # Eq.3 stays evidence-driven, never AI-driven
            assert body["equations"]["equation3"] is None
            assert body["equations"]["equation3_status"] == "insufficient_evidence"
    finally:
        app.dependency_overrides.pop(get_db, None)
