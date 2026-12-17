"""Hand-verifiable unit tests for research Equations 1-7."""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engines.equations import (  # noqa: E402
    Status,
    cognitive_compatibility,
    cognitive_pair_compatibility,
    competency_gap,
    cosine_similarity,
    learning_gap,
    multi_factor_equivalence,
    normalize_cosine,
    normalize_weights,
    recovery_priority,
    weighted_coverage,
    workload_compatibility,
)


class TestEq1Workload:
    def test_identical_workloads(self):
        r = workload_compatibility(120, 120)
        assert r.status == Status.OK and r.value == 1.0

    def test_documented_example(self):
        # |120-150|/150 = 0.2 -> S = 0.8
        r = workload_compatibility(120, 150)
        assert r.status == Status.OK and abs(r.value - 0.8) < 1e-9

    def test_unequal_workloads_asymmetric(self):
        # max=200, diff=100 -> 1 - 0.5 = 0.5
        r = workload_compatibility(100, 200)
        assert r.status == Status.OK and abs(r.value - 0.5) < 1e-9

    def test_one_zero_workload(self):
        # max=50, diff=50 -> 0
        r = workload_compatibility(0, 50)
        assert r.status == Status.OK and r.value == 0.0

    def test_both_zero_invalid(self):
        r = workload_compatibility(0, 0)
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_negative_invalid(self):
        r = workload_compatibility(-1, 10)
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_non_numeric_invalid(self):
        r = workload_compatibility("abc", 10)
        assert r.status == Status.INSUFFICIENT_EVIDENCE


class TestEq2Semantic:
    def test_identical_vectors(self):
        r = cosine_similarity([1, 0, 0], [1, 0, 0])
        assert r.status == Status.OK and abs(r.value - 1.0) < 1e-9

    def test_orthogonal_vectors(self):
        r = cosine_similarity([1, 0], [0, 1])
        assert r.status == Status.OK and abs(r.value - 0.0) < 1e-9

    def test_opposite_vectors(self):
        r = cosine_similarity([1, 0], [-1, 0])
        assert r.status == Status.OK and abs(r.value - (-1.0)) < 1e-9

    def test_documented_3vec(self):
        # es=[1,2,3], et=[4,5,6]: dot=32, |es|=sqrt14, |et|=sqrt77
        r = cosine_similarity([1, 2, 3], [4, 5, 6])
        expected = 32 / (math.sqrt(14) * math.sqrt(77))
        assert r.status == Status.OK and abs(r.value - expected) < 1e-6

    def test_empty_vectors(self):
        assert cosine_similarity([], []).status == Status.INSUFFICIENT_EVIDENCE

    def test_zero_norm(self):
        assert cosine_similarity([0, 0], [1, 2]).status == Status.INSUFFICIENT_EVIDENCE

    def test_dim_mismatch(self):
        assert cosine_similarity([1, 2], [1, 2, 3]).status == Status.INSUFFICIENT_EVIDENCE

    def test_normalize_cosine_documented(self):
        # (0.6+1)/2 = 0.8
        r = normalize_cosine(0.6)
        assert r.status == Status.OK and abs(r.value - 0.8) < 1e-9

    def test_normalize_cosine_bounds(self):
        assert normalize_cosine(-1).value == 0.0
        assert normalize_cosine(1).value == 1.0
        assert normalize_cosine(5).value == 1.0  # clipped

    def test_normalize_cosine_invalid(self):
        assert normalize_cosine(None).status == Status.INSUFFICIENT_EVIDENCE


class TestEq3Coverage:
    def test_all_covered(self):
        r = weighted_coverage(
            [
                {"id": "T1", "weight": 2, "covered": True},
                {"id": "T2", "weight": 1, "covered": True},
            ]
        )
        assert r.status == Status.OK and r.value == 1.0

    def test_none_covered(self):
        r = weighted_coverage(
            [
                {"id": "T1", "weight": 2, "covered": False},
                {"id": "T2", "weight": 1, "covered": False},
            ]
        )
        assert r.status == Status.OK and r.value == 0.0

    def test_documented_example(self):
        # (2*1 + 1*0 + 3*1) / 6 = 5/6
        r = weighted_coverage(
            [
                {"id": "T1", "weight": 2, "covered": True},
                {"id": "T2", "weight": 1, "covered": False},
                {"id": "T3", "weight": 3, "covered": True},
            ]
        )
        assert r.status == Status.OK and abs(r.value - 5 / 6) < 1e-5
        assert r.inputs["uncovered_outcome_ids"] == ["T2"]

    def test_unequal_weights(self):
        # (1*0 + 3*1)/4 = 0.75
        r = weighted_coverage(
            [
                {"id": "A", "weight": 1, "covered": False},
                {"id": "B", "weight": 3, "covered": True},
            ]
        )
        assert abs(r.value - 0.75) < 1e-9

    def test_empty_outcomes(self):
        assert weighted_coverage([]).status == Status.INSUFFICIENT_EVIDENCE

    def test_unresolved_outcome(self):
        r = weighted_coverage([{"id": "T1", "weight": 1, "covered": None}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_zero_weight_invalid(self):
        r = weighted_coverage([{"id": "T1", "weight": 0, "covered": True}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE


class TestEq4Gap:
    def test_zero_gap(self):
        r = learning_gap(1.0)
        assert r.status == Status.OK and r.value == 0.0

    def test_partial_gap(self):
        # 1 - 5/6 = 1/6
        r = learning_gap(5 / 6)
        assert r.status == Status.OK and abs(r.value - 1 / 6) < 1e-5

    def test_full_gap(self):
        r = learning_gap(0.0)
        assert r.status == Status.OK and r.value == 1.0

    def test_invalid_coverage(self):
        assert learning_gap(1.5).status == Status.INSUFFICIENT_EVIDENCE
        assert learning_gap(None).status == Status.INSUFFICIENT_EVIDENCE


class TestEq5Equivalence:
    DEFAULT_W = {"w_s": 0.3, "w_lo": 0.3, "w_c": 0.1, "w_w": 0.1, "w_p": 0.2}

    def test_documented_full_example(self):
        comps = {
            "S_sem": 0.8,
            "S_lo": 5 / 6,
            "S_cog": 0.8,
            "S_work": 0.9,
            "S_pre": 1.0,
        }
        r = multi_factor_equivalence(comps, self.DEFAULT_W, mode="strict")
        # 0.3*0.8 + 0.3*(5/6) + 0.1*0.8 + 0.1*0.9 + 0.2*1.0
        # = 0.24 + 0.25 + 0.08 + 0.09 + 0.20 = 0.86
        assert r.status == Status.OK and abs(r.value - 0.86) < 1e-9

    def test_strict_missing_component_no_score(self):
        comps = {"S_sem": 0.8, "S_lo": 0.5, "S_cog": None, "S_work": 0.9, "S_pre": 1.0}
        r = multi_factor_equivalence(comps, self.DEFAULT_W, mode="strict")
        assert r.status == Status.INCOMPLETE and r.value is None
        assert "S_cog" in r.inputs["missing_components"]

    def test_partial_mode_provisional_renormalised(self):
        # Only S_sem (w=0.3) and S_work (w=0.1) available.
        # Effective over available: 0.3/0.4=0.75, 0.1/0.4=0.25
        # Score = 0.75*1.0 + 0.25*0.5 = 0.875
        comps = {"S_sem": 1.0, "S_lo": None, "S_cog": None, "S_work": 0.5, "S_pre": None}
        r = multi_factor_equivalence(comps, self.DEFAULT_W, mode="partial")
        assert r.status == Status.PROVISIONAL_INCOMPLETE
        assert abs(r.value - 0.875) < 1e-5
        # Missing never zero-filled: no S_lo contribution
        assert r.inputs["missing_components"] == ["S_lo", "S_cog", "S_pre"]

    def test_partial_mode_complete_components_is_ok_not_provisional(self):
        """Partial mode with ALL components present is a complete score.

        PROVISIONAL_INCOMPLETE means genuinely incomplete evidence — never
        merely that partial mode was requested. Score and status must match
        strict mode exactly.
        """
        comps = {
            "S_sem": 0.8,
            "S_lo": 5 / 6,
            "S_cog": 0.8,
            "S_work": 0.9,
            "S_pre": 1.0,
        }
        strict = multi_factor_equivalence(comps, self.DEFAULT_W, mode="strict")
        partial = multi_factor_equivalence(comps, self.DEFAULT_W, mode="partial")
        assert strict.status == Status.OK
        assert partial.status == Status.OK
        assert partial.value == strict.value
        assert abs(partial.value - 0.86) < 1e-9
        assert partial.inputs["missing_components"] == []
        assert "complete Eq.5 score" in partial.explanation
        assert "Do NOT interpret as a complete" not in partial.explanation

    def test_invalid_negative_weight(self):
        w = dict(self.DEFAULT_W, w_s=-0.1)
        r = multi_factor_equivalence({"S_sem": 0.5}, w)
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_weight_normalization_disclosure(self):
        w = {"w_s": 3, "w_lo": 3, "w_c": 1, "w_w": 1, "w_p": 2}  # sum 10
        r = normalize_weights(w)
        assert r.status == Status.OK
        eff = r.inputs["effective_weights"]
        assert abs(sum(eff.values()) - 1.0) < 1e-5
        assert abs(eff["w_s"] - 0.3) < 1e-6

    def test_boundary_scores(self):
        comps = {k: 1.0 for k in ("S_sem", "S_lo", "S_cog", "S_work", "S_pre")}
        r = multi_factor_equivalence(comps, self.DEFAULT_W)
        assert abs(r.value - 1.0) < 1e-9
        comps0 = {k: 0.0 for k in comps}
        r0 = multi_factor_equivalence(comps0, self.DEFAULT_W)
        assert abs(r0.value - 0.0) < 1e-9

    def test_component_out_of_range(self):
        comps = {"S_sem": 1.5, "S_lo": 0.5, "S_cog": 0.5, "S_work": 0.5, "S_pre": 0.5}
        r = multi_factor_equivalence(comps, self.DEFAULT_W)
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_zero_sum_weights(self):
        w = {k: 0.0 for k in self.DEFAULT_W}
        r = multi_factor_equivalence({"S_sem": 0.5}, w)
        assert r.status == Status.INSUFFICIENT_EVIDENCE


class TestCognitive:
    def test_pair_identical_level(self):
        r = cognitive_pair_compatibility(3, 3)
        assert r.status == Status.OK and r.value == 1.0

    def test_pair_max_distance(self):
        r = cognitive_pair_compatibility(0, 5)
        assert r.status == Status.OK and r.value == 0.0

    def test_pair_documented(self):
        # 1 - |4-2|/5 = 0.6
        r = cognitive_pair_compatibility(4, 2)
        assert abs(r.value - 0.6) < 1e-9

    def test_out_of_range(self):
        assert cognitive_pair_compatibility(6, 2).status == Status.INSUFFICIENT_EVIDENCE

    def test_average_valid_pairs(self):
        # (1.0 + 0.6)/2 = 0.8 ; invalid pair skipped — incompleteness is EXPLICIT
        r = cognitive_compatibility([(3, 3), (4, 2), (99, 1)])
        assert r.status == Status.PROVISIONAL_INCOMPLETE and abs(r.value - 0.8) < 1e-9
        assert r.inputs["skipped"] == 1
        assert r.inputs["partial"] is True
        assert "PARTIAL" in r.explanation

    def test_all_pairs_valid_is_ok(self):
        r = cognitive_compatibility([(3, 3), (4, 2)])
        assert r.status == Status.OK and abs(r.value - 0.8) < 1e-9
        assert r.inputs["skipped"] == 0

    def test_no_valid_pairs(self):
        assert cognitive_compatibility([]).status == Status.INSUFFICIENT_EVIDENCE

    def test_all_pairs_invalid_insufficient(self):
        r = cognitive_compatibility([(99, 1), (None, 3)])
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.value is None


class TestEq6Competency:
    def test_gap_below_required(self):
        # max(0, 3-1) = 2 ; severity 2/3
        r = competency_gap(3, 1)
        assert r.status == Status.OK and r.value == 2.0
        assert abs(r.inputs["normalized_severity"] - 2 / 3) < 1e-5
        assert r.inputs["gap_status"] == "assessed_gap"

    def test_gap_equal(self):
        r = competency_gap(2, 2)
        assert r.status == Status.OK and r.value == 0.0
        assert r.inputs["gap_status"] == "no_gap_assessed"

    def test_demonstrated_above_required(self):
        r = competency_gap(2, 4)
        assert r.status == Status.OK and r.value == 0.0

    def test_unknown_demonstrated(self):
        r = competency_gap(3, None)
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.value is None

    def test_missing_required(self):
        r = competency_gap(None, 2)
        assert r.status == Status.INSUFFICIENT_EVIDENCE


class TestEq7Priority:
    def test_documented_example(self):
        # G=2/3, crit=5 -> C=1, urg=3 -> U=0.5 ; P = 1/3
        r = recovery_priority(2 / 3, 5, 3)
        assert r.status == Status.OK and abs(r.value - 1 / 3) < 1e-5

    def test_zero_gap_zero_priority(self):
        r = recovery_priority(0.0, 5, 5)
        assert r.status == Status.OK and r.value == 0.0

    def test_zero_criticality_zero_priority(self):
        r = recovery_priority(1.0, 1, 5)  # C_norm = 0
        assert r.status == Status.OK and r.value == 0.0

    def test_zero_urgency_zero_priority(self):
        r = recovery_priority(1.0, 5, 1)  # U_norm = 0
        assert r.status == Status.OK and r.value == 0.0

    def test_maximum_inputs(self):
        # G=1, C=1, U=1 -> P=1
        r = recovery_priority(1.0, 5, 5)
        assert abs(r.value - 1.0) < 1e-9

    def test_minimum_inputs(self):
        r = recovery_priority(0.0, 1, 1)
        assert r.value == 0.0

    def test_missing_severity_blocks(self):
        r = recovery_priority(None, 5, 5)
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_out_of_scale_criticality(self):
        r = recovery_priority(0.5, 9, 3)
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_priority_ordering(self):
        high = recovery_priority(0.8, 5, 5)
        low = recovery_priority(0.8, 2, 2)
        assert high.value > low.value


class TestEq3CoverageInputValidation:
    """Regression: genuine Booleans only; supplied weights never silently defaulted."""

    def test_string_true_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": 1, "covered": "true"}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.inputs["problem"] == "non_boolean_covered"

    def test_string_false_rejected(self):
        # bool("false") is truthy in Python — must NOT become covered
        r = weighted_coverage([{"id": "T1", "weight": 1, "covered": "false"}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_int_flags_rejected(self):
        for v in (1, 0):
            r = weighted_coverage([{"id": "T1", "weight": 1, "covered": v}])
            assert r.status == Status.INSUFFICIENT_EVIDENCE, v

    def test_none_stays_unresolved(self):
        r = weighted_coverage([{"id": "T1", "weight": 1, "covered": None}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.inputs.get("unresolved_outcome") == "T1"

    def test_genuine_bools_accepted(self):
        r = weighted_coverage(
            [
                {"id": "T1", "weight": 1, "covered": True},
                {"id": "T2", "weight": 1, "covered": False},
            ]
        )
        assert r.status == Status.OK and r.value == 0.5

    def test_missing_weight_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": None, "covered": True}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.inputs["problem"] == "missing_weight"

    def test_zero_weight_rejected_not_defaulted(self):
        r = weighted_coverage([{"id": "T1", "weight": 0, "covered": True}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.inputs["problem"] == "zero_weight"

    def test_negative_weight_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": -2, "covered": True}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.inputs["problem"] == "negative_weight"

    def test_non_numeric_weight_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": "heavy", "covered": True}])
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert r.inputs["problem"] == "non_numeric_weight"


class TestEq6ScaleValidation:
    """Regression: levels validated against configured 0-4 scale (default)."""

    def test_out_of_range_required_rejected(self):
        r = competency_gap(5, 2)  # 5 > scale_max 4
        assert r.status == Status.INSUFFICIENT_EVIDENCE
        assert "outside" in r.explanation

    def test_out_of_range_demonstrated_rejected(self):
        r = competency_gap(3, 4.5)
        assert r.status == Status.INSUFFICIENT_EVIDENCE

    def test_negative_required_rejected(self):
        assert competency_gap(-1, 2).status == Status.INSUFFICIENT_EVIDENCE

    def test_boundary_values_ok(self):
        r = competency_gap(4, 0)
        assert r.status == Status.OK and r.value == 4.0

    def test_zero_demonstrated_distinct_from_unassessed(self):
        assessed_zero = competency_gap(2, 0)
        assert assessed_zero.status == Status.OK and assessed_zero.value == 2.0
        unassessed = competency_gap(2, None)
        assert unassessed.status == Status.INSUFFICIENT_EVIDENCE and unassessed.value is None

    def test_custom_scale_max_respected(self):
        ok = competency_gap(6, 4, scale_max=6)
        assert ok.status == Status.OK and ok.value == 2.0
        rejected = competency_gap(7, 4, scale_max=6)
        assert rejected.status == Status.INSUFFICIENT_EVIDENCE

    def test_invalid_scale_max_rejected(self):
        assert competency_gap(2, 1, scale_max=0).status == Status.INSUFFICIENT_EVIDENCE
        assert competency_gap(2, 1, scale_max="x").status == Status.INSUFFICIENT_EVIDENCE


class TestZeroPriorityGapVisibility:
    """Regression: a confirmed gap with priority 0 stays in recovery planning."""

    def test_select_items_keeps_zero_priority_gap(self):
        from app.engines.recovery_engine import select_items

        gaps = [
            {
                "id": 1,
                "competency_id": 10,
                "competency_code": "COMP-TEST",
                "competency_name": "Test competency",
                "gap_status": "assessed_gap",
                "priority_score": 0.0,
                "normalized_severity": 0.5,
            }
        ]
        resources = [
            {
                "id": 99,
                "code": "RES-TEST",
                "activity_type": "reading",
                "competency_codes": "COMP-TEST",
            }
        ]
        items = select_items(gaps, resources)
        assert len(items) == 1
        item = items[0]
        assert item["priority_score"] == 0.0
        assert "zero" in item["rationale"] or "0" in item["rationale"]
        assert "remains visible" in item["rationale"]
