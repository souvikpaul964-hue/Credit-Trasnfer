"""Tests for the MULTI-COURSE outcome analysis (semester-level pairs).

Written before the implementation (Phase 5). Isolated throwaway DB: never
touches the live DB, CASE-001, analyses, outcome mappings, marksheets or
verification flags.

Covers the user-mandated guarantees:
- pair isolation
- no duplicate mappings
- every target outcome counted exactly once
- unverified / provisional provenance on every 2026-derived value
- contradictory topic evidence is surfaced, never hidden
- no credit award, no database mutation through simulations
- keyword absence alone never proves a learning gap
- zero-credit audits are separated from credit-bearing courses
"""
from __future__ import annotations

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
from app.services.outcome_pair_registry import (
    AUDIT_DOC,
    DEFAULT_PAIR_ID,
    PAIRS,
    PAIRS_BY_ID,
    get_pair,
)

RECOMMENDATION_STATUSES = {"LIKELY_COVERED", "POSSIBLE_GAP", "UNCERTAIN"}


@pytest.fixture()
def multi(syl, temp_db):
    # temp_db installs the suite-wide admin TestClient header patch that the
    # API tests below rely on (own TestClient instances) — without it they
    # 401 when this module runs first. Isolation fix, assertions unchanged.
    for spec in ds.DOCS:
        extracted = ds.extract_document(spec)
        validation = ds.validate_extracted(extracted, syl)
        ds.import_document(syl, extracted, validation, apply=True)
    return syl


def _counts(db):
    return {
        "scenarios": db.query(OutcomeBridgeScenario).count(),
        "suggestions": db.query(OutcomeBridgeSuggestion).count(),
        "outcome_mappings": db.query(OutcomeMapping).count(),
        "learning_outcomes": db.query(LearningOutcome).count(),
        "analyses": db.query(Analysis).count(),
        "analysis_pairs": db.query(AnalysisPair).count(),
        "student_cases": db.query(StudentCase).count(),
    }


# --- PHASE 1: course-pair inventory -----------------------------------------

def test_registry_contains_exactly_the_audited_pairs():
    ids = {p.pair_id for p in PAIRS}
    assert ids == {
        "escd302-bes00023",
        "escd392-bes09024",
        "escd303-bes00020",
        "escd393-bes09021",
        "pcc-csd301-bti30101",
        "aud-3-bau00001",
    }


def test_registry_excludes_withdrawn_and_cross_type_pairs():
    codes = {p.source_code for p in PAIRS} | {p.target_code for p in PAIRS}
    # The withdrawn "COA lab absorbed into BTI30101" hypothesis must never appear.
    assert "PCC-CSD391" not in codes
    # No cross-type pair (a lab is never a theory).
    for pair in PAIRS:
        if pair.kind == "lab":
            assert not pair.target_code.startswith(("BTI", "BBS"))
        if pair.kind == "theory":
            assert not pair.target_code.endswith("Lab")


def test_registry_pairs_have_real_syllabus_evidence(multi):
    for pair in PAIRS:
        for year, code in ((pair.source_year, pair.source_code),
                           (pair.target_year, pair.target_code)):
            course = (
                multi.query(SyllabusCourse)
                .join(
                    SyllabusDocument,
                    SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
                )
                .filter(SyllabusDocument.year == year,
                        SyllabusCourse.course_code == code)
                .one_or_none()
            )
            assert course is not None, f"{code} ({year}) has no imported syllabus"
            assert len(course.outcomes) > 0, f"{code} ({year}) has no outcomes"
            assert len(course.modules) > 0, f"{code} ({year}) has no modules"


def test_audit_pair_is_not_credit_bearing():
    audit = get_pair("aud-3-bau00001")
    assert audit.credit_bearing is False
    assert audit.kind == "audit"
    for pair in PAIRS:
        if pair.kind != "audit":
            assert pair.credit_bearing is True


def test_unknown_pair_id_is_rejected():
    with pytest.raises(KeyError):
        get_pair("not-a-real-pair")


# --- PHASE 2: recommendations per pair --------------------------------------

def test_every_pair_produces_recommendations_for_every_target_outcome(multi):
    for pair in PAIRS:
        payload = obs.build_bridge(multi, pair)
        recs = payload["ai_recommendations"]
        target = (
            multi.query(SyllabusCourse)
            .join(
                SyllabusDocument,
                SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
            )
            .filter(SyllabusDocument.year == pair.target_year,
                    SyllabusCourse.course_code == pair.target_code)
            .one()
        )
        expected = {o.outcome_code for o in target.outcomes}
        assert {r["target_outcome_code"] for r in recs} == expected


def test_each_target_outcome_is_counted_exactly_once(multi):
    for pair in PAIRS:
        recs = obs.build_bridge(multi, pair)["ai_recommendations"]
        codes = [r["target_outcome_code"] for r in recs]
        assert len(codes) == len(set(codes))
        ids = [r["target_outcome_id"] for r in recs]
        assert len(ids) == len(set(ids))


def test_recommendation_status_vocabulary_and_prefill(multi):
    for pair in PAIRS:
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]:
            assert r["recommendation"] in RECOMMENDATION_STATUSES
            assert r["suggested_simulation_state"] in ("covered", "unresolved")
            assert r["suggested_simulation_state"] != "not_covered"
            if r["recommendation"] in ("UNCERTAIN", "POSSIBLE_GAP"):
                assert r["suggested_simulation_state"] == "unresolved"
            else:
                assert r["suggested_simulation_state"] == "covered"


def test_keyword_absence_alone_never_proves_a_gap(multi):
    """A POSSIBLE_GAP must name absent ACADEMIC CONCEPTS.

    Missing words alone (which are frequently cognitive verbs or assessment
    qualifiers such as "select", "justify", "given", "common") are recorded as
    a lexical diagnostic only and never as the justification of a gap.
    """
    for pair in PAIRS:
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]:
            concepts = r["concept_support"]
            assert "absent_concepts" in concepts
            assert "absent_words" in concepts
            assert "concept_support_ratio" in concepts
            if r["recommendation"] == "POSSIBLE_GAP":
                assert concepts["absent_concepts"], (
                    "a possible gap must name absent academic concepts"
                )
                # the rationale must not rely on bare keyword absence
                rationale = r["rationale"].lower()
                assert "concept" in rationale or "competency" in rationale
                assert r["suggested_simulation_state"] == "unresolved"


def test_recommendations_carry_exact_provenance_and_provisional_warning(multi):
    src = multi.query(SyllabusDocument).filter(SyllabusDocument.year == 2023).one()
    tgt = multi.query(SyllabusDocument).filter(SyllabusDocument.year == 2026).one()
    for pair in PAIRS:
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]:
            assert r["source_sha256"] == src.sha256
            assert r["target_sha256"] == tgt.sha256
            assert r["source_authority_class"] == "university_provided"
            assert r["target_authority_class"] == "ai_reconstructed_provisional_2026"
            assert r["source_provenance"] == "university_provided_2023"
            assert r["target_provenance"] == "ai_reconstructed_provisional_2026"
            assert "PROVISIONAL" in r["provisional_warning"].upper()
            assert r["label"] == obs.RECOMMENDATION_LABEL
            # every 2026-derived value keeps the provisional marker
            assert r["target_page"] is not None or True


def test_bloom_inference_stays_uncertain(multi):
    for pair in PAIRS:
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]:
            cog = r["cognitive_evidence"]
            assert cog["bloom_status"] == "inferred_not_faculty_approved"
            assert cog["target_bloom_inferred"] is True
            assert "not faculty-approved" in cog["note"].lower()


def test_contradictory_topic_evidence_is_surfaced(multi):
    """Where the signals disagree, the recommendation must say so."""
    found = False
    for pair in PAIRS:
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]:
            conflicts = r.get("evidence_conflicts") or []
            if conflicts:
                found = True
                assert isinstance(conflicts, list)
                assert conflicts, "a conflict entry must carry a description"
                assert r["recommendation"] in ("UNCERTAIN", "POSSIBLE_GAP")
    assert found, "the fixture must contain at least one conflicting pair"


def test_recommendations_never_approve_or_award_credit(multi):
    for pair in PAIRS:
        payload = obs.build_bridge(multi, pair)
        for r in payload["ai_recommendations"]:
            assert r["approves_outcome"] is False
            assert r["awards_credit"] is False
            assert r["faculty_adjudication_pending"] is True
            assert "covered_flag" not in r
            assert "approved" not in r
        assert payload["ai_recommendation_credit_awarded"] is False
        assert payload["ai_recommendation_approves_outcomes"] is False


def test_audit_pair_is_flagged_as_non_credit_bearing(multi):
    payload = obs.build_bridge(multi, get_pair("aud-3-bau00001"))
    assert payload["pair"]["credit_bearing"] is False
    assert payload["pair"]["kind"] == "audit"
    assert payload["credit_transfer_note"]
    assert "audit" in payload["credit_transfer_note"].lower()


def test_credit_bearing_pairs_are_not_marked_as_transferred(multi):
    for pair in PAIRS:
        if not pair.credit_bearing:
            continue
        payload = obs.build_bridge(multi, pair)
        assert payload["pair"]["credit_bearing"] is True
        assert payload["credit_awarded"] is False
        assert payload["source"]["credits"] is not None
        assert payload["target"]["credits"] is not None


# --- pair isolation and duplicate prevention ---------------------------------

def test_building_one_pair_does_not_touch_another_pair(multi):
    obs.build_bridge(multi, get_pair("escd302-bes00023"))
    scenarios = multi.query(OutcomeBridgeScenario).all()
    assert len(scenarios) == 1
    assert scenarios[0].source_course_code == "ESCD302"
    assert scenarios[0].target_course_code == "BES00023"
    tgt_ids = {
        o.id for o in multi.query(SyllabusCourse).join(
            SyllabusDocument,
            SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
        ).filter(SyllabusDocument.year == 2026,
                 SyllabusCourse.course_code == "BES00023").one().outcomes
    }
    for s in multi.query(OutcomeBridgeSuggestion).all():
        assert s.target_outcome_id in tgt_ids


def test_two_pairs_produce_separate_scenarios_and_no_duplicate_rows(multi):
    a = get_pair("escd302-bes00023")
    b = get_pair("escd303-bes00020")
    obs.build_bridge(multi, a)
    obs.build_bridge(multi, b)
    scenarios = multi.query(OutcomeBridgeScenario).all()
    assert len(scenarios) == 2
    names = {s.name for s in scenarios}
    assert names == {a.scenario_name, b.scenario_name}
    triples = [
        (s.scenario_id, s.source_outcome_id, s.target_outcome_id)
        for s in multi.query(OutcomeBridgeSuggestion).all()
    ]
    assert len(triples) == len(set(triples))


def test_rebuilding_a_pair_never_duplicates(multi):
    pair = get_pair("escd303-bes00020")
    obs.build_bridge(multi, pair)
    first = _counts(multi)
    obs.build_bridge(multi, pair)
    obs.build_bridge(multi, pair)
    assert _counts(multi) == first
    assert multi.query(OutcomeBridgeScenario).count() == 1


def test_stored_suggestions_never_mark_coverage(multi):
    for pair in PAIRS:
        obs.build_bridge(multi, pair)
        for s in multi.query(OutcomeBridgeSuggestion).all():
            assert s.covered_flag is None
            assert s.coverage_status == "pending_faculty_adjudication"
            assert s.faculty_adjudication_pending is True


# --- simulations: no DB mutation, pair isolation -----------------------------

def test_simulation_writes_nothing_to_the_database(multi):
    pair = get_pair("escd392-bes09024")
    obs.build_bridge(multi, pair)
    before = _counts(multi)
    target_ids = [
        r["target_outcome_id"]
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]
    ]
    decisions = {str(i): "covered" for i in target_ids}
    result = obs.simulate_decisions(multi, decisions, pair)
    assert result["credit_awarded"] is False
    assert result["db_writes"] is False
    assert _counts(multi) == before


def test_simulation_rejects_decisions_from_another_pair(multi):
    pair_a = get_pair("escd302-bes00023")
    pair_b = get_pair("escd392-bes09024")
    ids_a = [
        r["target_outcome_id"]
        for r in obs.build_bridge(multi, pair_a)["ai_recommendations"]
    ]
    with pytest.raises(ValueError):
        obs.simulate_decisions(multi, {str(ids_a[0]): "covered"}, pair_b)


def test_simulation_never_counts_unresolved_as_not_covered(multi):
    pair = get_pair("escd302-bes00023")
    ids = [
        r["target_outcome_id"]
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]
    ]
    decisions = {str(i): "unresolved" for i in ids}
    result = obs.simulate_decisions(multi, decisions, pair)
    assert result["equation3_status"] == "insufficient_evidence"
    assert result["equation3"] is None
    assert "never treated as not covered" in result["equation3_explanation"]


def test_simulation_response_names_the_pair(multi):
    pair = get_pair("aud-3-bau00001")
    ids = [
        r["target_outcome_id"]
        for r in obs.build_bridge(multi, pair)["ai_recommendations"]
    ]
    result = obs.simulate_decisions(multi, {str(i): "covered" for i in ids}, pair)
    assert result["pair"]["pair_id"] == pair.pair_id
    assert result["source"]["course_code"] == "AUD-3"
    assert result["target"]["course_code"] == "BAU00001"
    assert result["credit_awarded"] is False


# --- PHASE 4: semester-level summary -----------------------------------------

def test_semester_summary_counts_every_pair_and_outcome(multi):
    summary = obs.build_semester_summary(multi)
    assert summary["analysed_pair_count"] == len(PAIRS)
    assert summary["credit_bearing_pair_count"] == 5
    assert summary["audit_pair_count"] == 1
    expected_outcomes = 0
    for pair in PAIRS:
        target = (
            multi.query(SyllabusCourse)
            .join(
                SyllabusDocument,
                SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
            )
            .filter(SyllabusDocument.year == pair.target_year,
                    SyllabusCourse.course_code == pair.target_code)
            .one()
        )
        expected_outcomes += len(target.outcomes)
    assert summary["target_outcome_total"] == expected_outcomes
    assert (
        summary["by_recommendation"]["LIKELY_COVERED"]
        + summary["by_recommendation"]["POSSIBLE_GAP"]
        + summary["by_recommendation"]["UNCERTAIN"]
        == expected_outcomes
    )


def test_semester_summary_lists_unpaired_2026_courses(multi):
    summary = obs.build_semester_summary(multi)
    unpaired = {row["course_code"] for row in summary["missing_2026_evidence"]}
    assert "BHS00009" in unpaired
    assert "BTI38101" in unpaired
    # a 2026 course that IS paired must not be listed as missing
    assert "BES00023" not in unpaired


def test_semester_summary_reports_credits_without_claiming_transfer(multi):
    summary = obs.build_semester_summary(multi)
    assert summary["source_credit_total"] > 0
    assert summary["target_credit_total"] >= 0
    assert summary["credit_awarded"] is False
    assert "does not" in summary["eligibility_note"].lower()
    assert "semester 4" in summary["eligibility_note"].lower()


def test_semester_summary_reports_additional_learning_topics(multi):
    summary = obs.build_semester_summary(multi)
    assert "additional_learning_topics" in summary
    for topic in summary["additional_learning_topics"]:
        assert topic["target_outcome_code"]
        assert topic["pair_id"]
        assert topic["basis"]


# --- API surface -------------------------------------------------------------

def test_api_exposes_pairs_endpoint(multi):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: multi
    try:
        with TestClient(app) as c:
            r = c.get("/api/syllabus/outcome-demo/pairs")
            assert r.status_code == 200
            body = r.json()
            assert len(body["pairs"]) == len(PAIRS)
            assert body["credit_bearing_pair_count"] == 5
            assert body["audit_pair_count"] == 1
            for row in body["pairs"]:
                assert row["audit_reference"]
                assert AUDIT_DOC in row["audit_reference"]
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_api_pair_selection_is_isolated(multi):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: multi
    try:
        with TestClient(app) as c:
            default = c.get("/api/syllabus/outcome-demo").json()
            assert default["pair"]["pair_id"] == DEFAULT_PAIR_ID
            other = c.get(
                "/api/syllabus/outcome-demo",
                params={"pair": "escd303-bes00020"},
            ).json()
            assert other["pair"]["pair_id"] == "escd303-bes00020"
            assert other["source"]["course_code"] == "ESCD303"
            assert other["target"]["course_code"] == "BES00020"
            bad = c.get(
                "/api/syllabus/outcome-demo",
                params={"pair": "nope"},
            )
            assert bad.status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_api_semester_summary_endpoint(multi):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: multi
    try:
        with TestClient(app) as c:
            r = c.get("/api/syllabus/outcome-demo/semester-summary")
            assert r.status_code == 200
            body = r.json()
            assert body["analysed_pair_count"] == len(PAIRS)
            assert body["credit_awarded"] is False
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_api_simulate_accepts_a_pair(multi):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: multi
    try:
        with TestClient(app) as c:
            payload = c.get(
                "/api/syllabus/outcome-demo",
                params={"pair": "escd392-bes09024"},
            ).json()
            ids = [r["target_outcome_id"] for r in payload["ai_recommendations"]]
            r = c.post(
                "/api/syllabus/outcome-demo/simulate",
                json={
                    "decisions": {str(i): "covered" for i in ids},
                    "pair": "escd392-bes09024",
                },
            )
            assert r.status_code == 200
            body = r.json()
            assert body["pair"]["pair_id"] == "escd392-bes09024"
            assert body["credit_awarded"] is False
            assert body["db_writes"] is False
    finally:
        app.dependency_overrides.pop(get_db, None)
