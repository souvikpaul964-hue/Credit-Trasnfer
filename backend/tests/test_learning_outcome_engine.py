"""Learning-outcome engine: unresolved mappings, weights, cognitive pairs."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engines.equations import Status  # noqa: E402
from app.engines.learning_outcome_engine import (  # noqa: E402
    cognitive_from_outcomes,
    compute_coverage_from_mappings,
    match_outcomes,
    resolve_binary_flag,
    resolve_importance_weight,
)

SRC = [
    {"id": 1, "outcome_code": "S1", "description": "implement stacks queues linked lists", "bloom_level": 3},
    {"id": 2, "outcome_code": "S2", "description": "design normalised database schemas", "bloom_level": 4},
]
TGT = [
    {"id": 10, "outcome_code": "T1", "description": "implement stacks queues linked lists", "bloom_level": 3},
    {"id": 11, "outcome_code": "T2", "description": "quantum chromodynamics lattice gauge theory", "bloom_level": 5},
]


class TestMatchOutcomesUnresolved:
    def test_empty_source_is_unresolved_not_false(self):
        mappings = match_outcomes([], TGT, coverage_threshold=0.75)
        assert len(mappings) == 2
        for m in mappings:
            assert m["auto_covered"] is None
            assert m["resolution"] == "unresolved_no_source_evidence"
            assert "Unresolved" in m["evidence"]

    def test_threshold_met_is_true(self):
        mappings = match_outcomes(SRC, [TGT[0]], coverage_threshold=0.75)
        assert mappings[0]["auto_covered"] is True
        assert mappings[0]["source_outcome_id"] == 1

    def test_threshold_not_met_with_valid_match_is_false(self):
        # Best (weak) match exists but scores below the threshold -> False,
        # because adequate comparable evidence WAS evaluated.
        mappings = match_outcomes([SRC[1]], [TGT[0]], coverage_threshold=0.99)
        assert mappings[0]["auto_covered"] is False
        assert mappings[0]["source_outcome_id"] == 2


class TestResolveBinaryFlag:
    def test_reviewer_wins(self):
        assert resolve_binary_flag(None, True, None, "treat_as_not_covered") == (
            True,
            "reviewer_decision",
        )

    def test_unresolved_stays_none(self):
        flag, source = resolve_binary_flag(None, None, None, "treat_as_not_covered")
        assert flag is None
        assert source == "unresolved_no_source_evidence"

    def test_auto_false_passes_through(self):
        flag, source = resolve_binary_flag(False, None, None, "treat_as_not_covered")
        assert flag is False and source == "auto_threshold"


class TestCoverageFromMappings:
    def test_unresolved_mapping_blocks_equation3(self):
        mappings = [
            {"target_outcome_id": 10, "covered_flag": True, "importance_weight": 1.0},
            {"target_outcome_id": 11, "covered_flag": None, "importance_weight": 1.0},
        ]
        out = compute_coverage_from_mappings(mappings)
        assert out["status"] == "insufficient_evidence"
        assert out["equation3"] is None
        assert out["equation4"] is None
        assert 11 in out["unresolved_outcome_ids"]

    def test_all_unresolved_ids_collected(self):
        mappings = [
            {"target_outcome_id": 1, "covered_flag": None, "importance_weight": 1.0},
            {"target_outcome_id": 2, "covered_flag": None, "importance_weight": 1.0},
            {"target_outcome_id": 3, "covered_flag": None, "importance_weight": 1.0},
        ]
        out = compute_coverage_from_mappings(mappings)
        assert set(out["unresolved_outcome_ids"]) == {1, 2, 3}

    def test_resolved_mappings_compute(self):
        mappings = [
            {"target_outcome_id": 10, "covered_flag": True, "importance_weight": 2.0},
            {"target_outcome_id": 11, "covered_flag": False, "importance_weight": 1.0},
        ]
        out = compute_coverage_from_mappings(mappings)
        assert out["status"] == "ok"
        assert abs(out["equation3"]["value"] - 2 / 3) < 1e-5

    def test_missing_weight_gets_documented_default(self):
        mappings = [
            {"target_outcome_id": 10, "covered_flag": True, "importance_weight": None},
        ]
        out = compute_coverage_from_mappings(mappings)
        assert out["status"] == "ok"
        assert out["equation3"]["value"] == 1.0
        assert out.get("default_weight_notes")

    def test_supplied_zero_weight_not_defaulted(self):
        mappings = [
            {"target_outcome_id": 10, "covered_flag": True, "importance_weight": 0},
        ]
        out = compute_coverage_from_mappings(mappings)
        assert out["status"] == "insufficient_evidence"

    def test_supplied_negative_weight_not_defaulted(self):
        mappings = [
            {"target_outcome_id": 10, "covered_flag": True, "importance_weight": -1},
        ]
        out = compute_coverage_from_mappings(mappings)
        assert out["status"] == "insufficient_evidence"

    def test_false_flag_is_not_driver(self):
        mappings = [
            {"target_outcome_id": 10, "covered_flag": True, "importance_weight": 1.0},
        ]
        out = compute_coverage_from_mappings(mappings)
        assert out["uncovered_drivers"] == []


class TestResolveImportanceWeight:
    def test_none_gets_default_with_note(self):
        w, note = resolve_importance_weight(None, 7)
        assert w == 1.0 and note is not None

    def test_zero_passes_through_untouched(self):
        w, note = resolve_importance_weight(0, 7)
        assert w == 0 and note is None

    def test_negative_passes_through_untouched(self):
        w, note = resolve_importance_weight(-2, 7)
        assert w == -2 and note is None

    def test_valid_positive_passes_through(self):
        w, note = resolve_importance_weight(2.5, 7)
        assert w == 2.5 and note is None


class TestCognitiveFromOutcomes:
    def test_all_valid_pairs_ok(self):
        mappings = [
            {"source_outcome_id": 1, "target_outcome": TGT[0]},
            {"source_outcome_id": 2, "target_outcome": {"id": 12, "bloom_level": 4}},
        ]
        out = cognitive_from_outcomes(SRC, mappings)
        assert out["status"] == "ok"
        assert out["value"] == 1.0

    def test_missing_bloom_is_explicit_partial(self):
        mappings = [
            {"source_outcome_id": 1, "target_outcome": TGT[0]},
            {"source_outcome_id": 2, "target_outcome": {"id": 12, "bloom_level": None}},
        ]
        out = cognitive_from_outcomes(SRC, mappings)
        assert out["status"] == "provisional_incomplete"
        assert out["inputs"]["skipped"] == 1
        assert out["value"] == 1.0

    def test_unresolved_mapping_counts_as_skipped(self):
        mappings = [
            {"source_outcome_id": 1, "target_outcome": TGT[0]},
            {"source_outcome_id": None, "target_outcome": TGT[1]},
        ]
        out = cognitive_from_outcomes(SRC, mappings)
        assert out["status"] == "provisional_incomplete"
        assert out["inputs"]["skipped"] == 1
        assert out["inputs"]["n_valid"] == 1

    def test_no_valid_pairs_insufficient(self):
        mappings = [{"source_outcome_id": None, "target_outcome": TGT[0]}]
        out = cognitive_from_outcomes(SRC, mappings)
        assert out["status"] == "insufficient_evidence"
        assert out["value"] is None
