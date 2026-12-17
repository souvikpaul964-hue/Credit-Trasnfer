"""Independent verification of research Equations 1-7.

Expected values in this file are computed independently from the formulas in
the research paper ("Design and Development of an AI-Driven Academic Recovery
and Credit Transfer Management System for a Flexible Education System under
NEP 2020") and from docs/EQUATIONS.md — NOT by re-running the implementation.

Paper formulas under test:
  Eq.1  S_work = 1 - |W_s - W_t| / max(W_s, W_t)
  Eq.2  S_sem  = (e_s . e_t) / (||e_s|| * ||e_t||)
  Eq.3  Coverage = sum(alpha_o * I(o covered)) / sum(alpha_o)
  Eq.4  Gap = 1 - Coverage
  Eq.5  S_eq = w_s*S_sem + w_lo*S_lo + w_c*S_cog + w_w*S_work + w_p*S_pre
  Eq.6  G_i = max(0, C_i^t - C_i^s)
  Eq.7  P_r = G * C * U

Documented implementation extensions (not in the paper):
  * normalize_cosine  — bounded (cosine+1)/2 transform used to feed Eq. 5
  * cognitive_compatibility / cognitive_pair_compatibility — Bloom 0-5 S_cog
  * competency_gap normalised severity G/max(1, C_t) used by Eq. 7
  * normalize_priority_factors — criticality/urgency 1-5 -> (x-1)/4

This file does NOT modify production code. Tests that expose defects are
marked `# KNOWN DEFECT` so the verification report can reference them.
"""
from __future__ import annotations

import math
import sys
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engines.equations import (  # noqa: E402
    EQ5_COMPONENT_KEYS,
    EQ5_WEIGHT_KEYS,
    PRIORITY_SCALE_MAX,
    Status,
    cognitive_compatibility,
    cognitive_pair_compatibility,
    competency_gap,
    cosine_similarity,
    learning_gap,
    multi_factor_equivalence,
    normalize_cosine,
    normalize_priority_factors,
    normalize_weights,
    recovery_priority,
    weighted_coverage,
    workload_compatibility,
)

TOL = 1e-6  # implementation rounds results to 6 decimal places


def ok_value(result):
    assert result.status == Status.OK, (
        f"expected status ok, got {result.status.value}: {result.explanation}"
    )
    assert result.value is not None
    return result.value


def expect_status(result, expected: str):
    assert result.status == Status(expected), (
        f"expected status {expected}, got {result.status.value}: {result.explanation}"
    )


def close(actual, expected, tol=TOL):
    assert actual == pytest.approx(expected, abs=tol), (
        f"expected {expected!r}, got {actual!r}"
    )


def rounded_six(x: float) -> float:
    return round(float(x), 6)


# ===========================================================================
# Equation 1 — Workload compatibility
# ===========================================================================

class TestEq1Workload:
    def test_identical_workloads(self):
        close(ok_value(workload_compatibility(120, 120)), 1.0)

    def test_paper_worked_example(self):
        # |120-150| = 30 ; max = 150 ; 1 - 30/150 = 0.8
        close(ok_value(workload_compatibility(120, 150)), 0.8)

    def test_asymmetric_pair(self):
        # |100-200| = 100 ; max = 200 ; 1 - 0.5 = 0.5
        close(ok_value(workload_compatibility(100, 200)), 0.5)

    def test_one_zero_workload_boundary(self):
        # |0-50| = 50 ; max = 50 ; 1 - 1 = 0
        close(ok_value(workload_compatibility(0, 50)), 0.0)
        close(ok_value(workload_compatibility(50, 0)), 0.0)

    def test_both_zero_is_undefined_not_zero(self):
        # max(W_s, W_t) = 0 -> denominator zero; must not fabricate 0 or 1
        expect_status(workload_compatibility(0, 0), "insufficient_evidence")

    def test_negative_workload_rejected(self):
        expect_status(workload_compatibility(-1, 10), "insufficient_evidence")
        expect_status(workload_compatibility(10, -1), "insufficient_evidence")

    def test_nan_rejected(self):
        expect_status(workload_compatibility(float("nan"), 10), "insufficient_evidence")
        expect_status(workload_compatibility(10, float("nan")), "insufficient_evidence")

    def test_infinity_rejected(self):
        expect_status(workload_compatibility(float("inf"), 10), "insufficient_evidence")
        expect_status(workload_compatibility(10, float("-inf")), "insufficient_evidence")

    def test_missing_rejected(self):
        expect_status(workload_compatibility(None, 10), "insufficient_evidence")
        expect_status(workload_compatibility(10, None), "insufficient_evidence")

    def test_non_numeric_rejected(self):
        expect_status(workload_compatibility("abc", 10), "insufficient_evidence")

    def test_numeric_string_accepted_extension(self):
        # _is_finite_number coerces numeric strings; documented behaviour of the
        # shared validator, not of the paper formula.
        close(ok_value(workload_compatibility("120", "150")), 0.8)

    def test_symmetry(self):
        for a, b in ((120, 150), (30, 90), (7, 3), (0, 5)):
            close(
                ok_value(workload_compatibility(a, b)),
                ok_value(workload_compatibility(b, a)),
            )

    def test_output_within_unit_interval(self):
        for a, b in ((1, 1000), (999, 1), (13, 17), (250, 250)):
            v = ok_value(workload_compatibility(a, b))
            assert 0.0 <= v <= 1.0

    def test_six_decimal_rounding(self):
        v = ok_value(workload_compatibility(120, 150))
        assert v == rounded_six(v)


# ===========================================================================
# Equation 2 — Semantic similarity (raw cosine) + bounded normalisation
# ===========================================================================

class TestEq2RawCosine:
    def test_identical_vectors(self):
        close(ok_value(cosine_similarity([1, 0, 0], [1, 0, 0])), 1.0)

    def test_parallel_vectors_scale_invariant(self):
        # cos(2*es, 3*et) == cos(es, et)
        es, et = [1, 2, 3], [4, 5, 6]
        close(
            ok_value(cosine_similarity([2 * x for x in es], [3 * x for x in et])),
            ok_value(cosine_similarity(es, et)),
        )

    def test_orthogonal_vectors(self):
        close(ok_value(cosine_similarity([1, 0], [0, 1])), 0.0)

    def test_opposite_vectors(self):
        close(ok_value(cosine_similarity([1, 0], [-1, 0])), -1.0)

    def test_3d_example_independent_formula(self):
        # dot = 1*4 + 2*5 + 3*6 = 32
        # |es| = sqrt(1+4+9) = sqrt(14) ; |et| = sqrt(16+25+36) = sqrt(77)
        expected = 32.0 / (math.sqrt(14.0) * math.sqrt(77.0))
        close(ok_value(cosine_similarity([1, 2, 3], [4, 5, 6])), expected)

    def test_known_value_one_over_root_two(self):
        # [1,0].[1,1] = 1 ; |es|=1 ; |et|=sqrt(2) -> 1/sqrt(2)
        close(ok_value(cosine_similarity([1, 0], [1, 1])), 1.0 / math.sqrt(2.0))

    def test_output_within_minus_one_one(self):
        for es, et in (([1, 2], [2, 1]), ([5, 5], [5, -5]), ([0.1, 0.9], [0.9, 0.1])):
            v = ok_value(cosine_similarity(es, et))
            assert -1.0 <= v <= 1.0

    def test_empty_vectors_rejected(self):
        expect_status(cosine_similarity([], []), "insufficient_evidence")

    def test_dimension_mismatch_rejected(self):
        expect_status(cosine_similarity([1, 2], [1, 2, 3]), "insufficient_evidence")

    def test_zero_norm_rejected(self):
        expect_status(cosine_similarity([0, 0], [1, 2]), "insufficient_evidence")
        expect_status(cosine_similarity([1, 2], [0, 0]), "insufficient_evidence")

    def test_nan_element_rejected(self):
        expect_status(cosine_similarity([1, float("nan")], [1, 2]), "insufficient_evidence")

    def test_infinity_element_rejected(self):
        expect_status(cosine_similarity([1, float("inf")], [1, 2]), "insufficient_evidence")

    def test_non_numeric_element_rejected(self):
        expect_status(cosine_similarity([1, "x"], [1, 2]), "insufficient_evidence")

    def test_numeric_string_elements_accepted_extension(self):
        close(ok_value(cosine_similarity(["1", "0"], ["1", "0"])), 1.0)

    # ---- KNOWN DEFECT: overflow to inf/nan is silently clipped -------------
    def test_overflow_orthogonal_vectors_expected_zero(self):
        # dot = 1e308*1e308 + 1e308*(-1e308) = 0 exactly (mathematically)
        # Implementation overflows squares to inf, dot to nan, then clips nan
        # to +1.0. Expected 0.0 per Eq. 2.
        close(ok_value(cosine_similarity([1e308, 1e308], [1e308, -1e308])), 0.0)

    def test_overflow_parallel_opposite_expected_minus_one(self):
        # True cosine = -1.0; implementation returns +1.0 after nan clipping.
        close(ok_value(cosine_similarity([1e308, 1e308], [-1e308, -1e308])), -1.0)

    def test_overflow_smaller_magnitude_expected_zero(self):
        close(ok_value(cosine_similarity([1e200, 1e200], [1e200, -1e200])), 0.0)


class TestEq2BoundedNormalisation:
    """Separate verification of the bounded transform (implementation extension)."""

    def test_paper_worked_example(self):
        # (0.6 + 1)/2 = 0.8
        close(ok_value(normalize_cosine(0.6)), 0.8)

    def test_lower_bound(self):
        close(ok_value(normalize_cosine(-1.0)), 0.0)

    def test_upper_bound(self):
        close(ok_value(normalize_cosine(1.0)), 1.0)

    def test_zero_maps_to_half(self):
        close(ok_value(normalize_cosine(0.0)), 0.5)

    def test_input_clipping(self):
        close(ok_value(normalize_cosine(5.0)), 1.0)
        close(ok_value(normalize_cosine(-5.0)), 0.0)

    def test_nan_rejected(self):
        expect_status(normalize_cosine(float("nan")), "insufficient_evidence")

    def test_infinity_rejected(self):
        expect_status(normalize_cosine(float("inf")), "insufficient_evidence")

    def test_missing_rejected(self):
        expect_status(normalize_cosine(None), "insufficient_evidence")

    def test_raw_and_bounded_are_distinct(self):
        raw = ok_value(cosine_similarity([1, 2, 3], [4, 5, 6]))
        bounded = ok_value(normalize_cosine(raw))
        assert raw != bounded
        close(bounded, (raw + 1.0) / 2.0)


# ===========================================================================
# Equation 3 — Weighted binary learning-outcome coverage
# ===========================================================================

class TestEq3WeightedCoverage:
    def test_all_covered(self):
        r = weighted_coverage(
            [{"id": "T1", "weight": 2, "covered": True},
             {"id": "T2", "weight": 1, "covered": True}]
        )
        close(ok_value(r), 1.0)

    def test_none_covered(self):
        r = weighted_coverage(
            [{"id": "T1", "weight": 2, "covered": False},
             {"id": "T2", "weight": 1, "covered": False}]
        )
        close(ok_value(r), 0.0)

    def test_paper_worked_example(self):
        # (2*1 + 1*0 + 3*1) / (2+1+3) = 5/6
        r = weighted_coverage(
            [{"id": "T1", "weight": 2, "covered": True},
             {"id": "T2", "weight": 1, "covered": False},
             {"id": "T3", "weight": 3, "covered": True}]
        )
        close(ok_value(r), float(Fraction(5, 6)))
        assert r.inputs["uncovered_outcome_ids"] == ["T2"]

    def test_unequal_weights(self):
        # (1*0 + 3*1)/4 = 0.75
        r = weighted_coverage(
            [{"id": "A", "weight": 1, "covered": False},
             {"id": "B", "weight": 3, "covered": True}]
        )
        close(ok_value(r), 0.75)

    def test_fractional_weights(self):
        # (0.5*1 + 0.25*0)/0.75 = 2/3
        r = weighted_coverage(
            [{"id": "A", "weight": 0.5, "covered": True},
             {"id": "B", "weight": 0.25, "covered": False}]
        )
        close(ok_value(r), float(Fraction(2, 3)))

    def test_single_outcome_covered_and_uncovered(self):
        close(ok_value(weighted_coverage([{"id": "T1", "weight": 1, "covered": True}])), 1.0)
        close(ok_value(weighted_coverage([{"id": "T1", "weight": 1, "covered": False}])), 0.0)

    def test_empty_outcomes_rejected(self):
        expect_status(weighted_coverage([]), "insufficient_evidence")

    def test_none_input_rejected(self):
        expect_status(weighted_coverage(None), "insufficient_evidence")

    # ---- unresolved evidence handling (task item 6) ------------------------
    def test_unresolved_covered_none_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": 1, "covered": None}])
        expect_status(r, "insufficient_evidence")
        assert r.value is None
        assert r.inputs.get("unresolved_outcome") == "T1"

    def test_unresolved_among_resolved_still_rejected(self):
        # One unresolved outcome blocks the whole calculation (never counted 0)
        r = weighted_coverage(
            [{"id": "T1", "weight": 1, "covered": True},
             {"id": "T2", "weight": 1, "covered": None}]
        )
        expect_status(r, "insufficient_evidence")

    # ---- weight validation -------------------------------------------------
    def test_missing_weight_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": None, "covered": True}])
        expect_status(r, "insufficient_evidence")
        assert r.inputs["problem"] == "missing_weight"

    def test_zero_weight_rejected_not_defaulted(self):
        r = weighted_coverage([{"id": "T1", "weight": 0, "covered": True}])
        expect_status(r, "insufficient_evidence")
        assert r.inputs["problem"] == "zero_weight"

    def test_negative_weight_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": -2, "covered": True}])
        expect_status(r, "insufficient_evidence")
        assert r.inputs["problem"] == "negative_weight"

    def test_non_numeric_weight_rejected(self):
        r = weighted_coverage([{"id": "T1", "weight": "heavy", "covered": True}])
        expect_status(r, "insufficient_evidence")
        assert r.inputs["problem"] == "non_numeric_weight"

    def test_boolean_weight_rejected(self):
        for w in (True, False):
            r = weighted_coverage([{"id": "T1", "weight": w, "covered": True}])
            expect_status(r, "insufficient_evidence")

    def test_nan_weight_rejected(self):
        expect_status(
            weighted_coverage([{"id": "T1", "weight": float("nan"), "covered": True}]),
            "insufficient_evidence",
        )

    def test_infinity_weight_rejected(self):
        expect_status(
            weighted_coverage([{"id": "T1", "weight": float("inf"), "covered": True}]),
            "insufficient_evidence",
        )

    # ---- covered flag validation ------------------------------------------
    def test_non_boolean_covered_rejected(self):
        for v in (1, 0, "true", "false", 1.0):
            r = weighted_coverage([{"id": "T1", "weight": 1, "covered": v}])
            expect_status(r, "insufficient_evidence")
            assert r.inputs["problem"] == "non_boolean_covered"

    def test_genuine_booleans_accepted(self):
        r = weighted_coverage(
            [{"id": "T1", "weight": 1, "covered": True},
             {"id": "T2", "weight": 1, "covered": False}]
        )
        close(ok_value(r), 0.5)

    def test_numeric_string_weight_accepted_extension(self):
        # Shared validator coerces numeric strings.
        close(ok_value(weighted_coverage([{"id": "T1", "weight": "2", "covered": True}])), 1.0)

    # ---- KNOWN DEFECT: non-dict outcome crashes ---------------------------
    def test_non_dict_outcome_should_be_insufficient_not_crash(self):
        expect_status(weighted_coverage(["x"]), "insufficient_evidence")

    def test_list_of_ints_outcome_should_be_insufficient_not_crash(self):
        expect_status(weighted_coverage([1, 2]), "insufficient_evidence")

    def test_six_decimal_rounding(self):
        r = weighted_coverage(
            [{"id": "T1", "weight": 1, "covered": True},
             {"id": "T2", "weight": 2, "covered": False}]
        )
        assert ok_value(r) == rounded_six(ok_value(r))


# ===========================================================================
# Equation 4 — Learning gap
# ===========================================================================

class TestEq4LearningGap:
    def test_full_coverage_zero_gap(self):
        close(ok_value(learning_gap(1.0)), 0.0)

    def test_zero_coverage_full_gap(self):
        close(ok_value(learning_gap(0.0)), 1.0)

    def test_paper_worked_example(self):
        # 1 - 5/6 = 1/6
        close(ok_value(learning_gap(float(Fraction(5, 6)))), float(Fraction(1, 6)))

    def test_half_coverage(self):
        close(ok_value(learning_gap(0.5)), 0.5)

    def test_complement_of_equation_three(self):
        cov = ok_value(
            weighted_coverage(
                [{"id": "T1", "weight": 2, "covered": True},
                 {"id": "T2", "weight": 1, "covered": False},
                 {"id": "T3", "weight": 3, "covered": True}]
            )
        )
        close(ok_value(learning_gap(cov)), 1.0 - cov)

    def test_nan_rejected(self):
        expect_status(learning_gap(float("nan")), "insufficient_evidence")

    def test_infinity_rejected(self):
        expect_status(learning_gap(float("inf")), "insufficient_evidence")

    def test_missing_rejected(self):
        expect_status(learning_gap(None), "insufficient_evidence")

    def test_negative_coverage_rejected(self):
        expect_status(learning_gap(-0.1), "insufficient_evidence")

    def test_coverage_above_one_rejected(self):
        expect_status(learning_gap(1.5), "insufficient_evidence")

    def test_non_numeric_rejected(self):
        expect_status(learning_gap("abc"), "insufficient_evidence")

    def test_numeric_string_accepted_extension(self):
        close(ok_value(learning_gap("0.5")), 0.5)


# ===========================================================================
# Equation 5 — Multi-factor academic equivalence
# ===========================================================================

DEFAULT_W = {"w_s": 0.3, "w_lo": 0.3, "w_c": 0.1, "w_w": 0.1, "w_p": 0.2}
FULL_COMPONENTS = {"S_sem": 0.8, "S_lo": 5 / 6, "S_cog": 0.8, "S_work": 0.9, "S_pre": 1.0}


class TestEq5MultiFactor:
    def test_paper_worked_example(self):
        # 0.3*0.8 + 0.3*(5/6) + 0.1*0.8 + 0.1*0.9 + 0.2*1.0 = 0.86
        r = multi_factor_equivalence(dict(FULL_COMPONENTS), dict(DEFAULT_W))
        close(ok_value(r), 0.86)

    def test_all_components_one(self):
        comps = {k: 1.0 for k in EQ5_COMPONENT_KEYS}
        close(ok_value(multi_factor_equivalence(comps, dict(DEFAULT_W))), 1.0)

    def test_all_components_zero(self):
        comps = {k: 0.0 for k in EQ5_COMPONENT_KEYS}
        close(ok_value(multi_factor_equivalence(comps, dict(DEFAULT_W))), 0.0)

    def test_weights_renormalised_when_not_unit_sum(self):
        # raw weights (3,3,1,1,2) sum 10 -> effective (0.3,0.3,0.1,0.1,0.2)
        w = {"w_s": 3, "w_lo": 3, "w_c": 1, "w_w": 1, "w_p": 2}
        r = multi_factor_equivalence(dict(FULL_COMPONENTS), w)
        close(ok_value(r), 0.86)

    def test_each_factor_contributes_linearly(self):
        base = {k: 0.5 for k in EQ5_COMPONENT_KEYS}
        base_score = ok_value(multi_factor_equivalence(dict(base), dict(DEFAULT_W)))
        # Raising S_sem from 0.5 to 1.0 must add w_s * (1.0 - 0.5) = 0.3 * 0.5
        raised = dict(base, S_sem=1.0)
        raised_score = ok_value(multi_factor_equivalence(raised, dict(DEFAULT_W)))
        close(raised_score - base_score, 0.15)

    def test_strict_mode_missing_component_abstains(self):
        comps = dict(FULL_COMPONENTS, S_cog=None)
        r = multi_factor_equivalence(comps, dict(DEFAULT_W), mode="strict")
        expect_status(r, "incomplete")
        assert r.value is None
        assert "S_cog" in r.inputs["missing_components"]

    def test_strict_mode_missing_all_components_abstains(self):
        comps = {k: None for k in EQ5_COMPONENT_KEYS}
        r = multi_factor_equivalence(comps, dict(DEFAULT_W), mode="strict")
        expect_status(r, "incomplete")
        assert r.value is None

    def test_partial_mode_provisional_renormalised(self):
        # Available: S_sem (w=0.3), S_work (w=0.1) -> effective 0.75 / 0.25
        # score = 0.75*1.0 + 0.25*0.5 = 0.875
        comps = {"S_sem": 1.0, "S_lo": None, "S_cog": None, "S_work": 0.5, "S_pre": None}
        r = multi_factor_equivalence(comps, dict(DEFAULT_W), mode="partial")
        expect_status(r, "provisional_incomplete")
        close(r.value, 0.875)
        assert r.inputs["missing_components"] == ["S_lo", "S_cog", "S_pre"]

    def test_partial_mode_missing_never_zero_filled(self):
        # If missing components were zero-filled the score would be
        # 0.3*1.0 + 0.1*0.5 = 0.35; correct renormalised score is 0.875.
        comps = {"S_sem": 1.0, "S_lo": None, "S_cog": None, "S_work": 0.5, "S_pre": None}
        r = multi_factor_equivalence(comps, dict(DEFAULT_W), mode="partial")
        assert r.value != pytest.approx(0.35, abs=TOL)

    def test_partial_mode_complete_components_is_ok(self):
        strict = multi_factor_equivalence(dict(FULL_COMPONENTS), dict(DEFAULT_W), mode="strict")
        partial = multi_factor_equivalence(dict(FULL_COMPONENTS), dict(DEFAULT_W), mode="partial")
        assert strict.status == Status.OK
        assert partial.status == Status.OK
        assert partial.value == strict.value
        assert partial.inputs["missing_components"] == []

    def test_negative_weight_rejected(self):
        w = dict(DEFAULT_W, w_s=-0.1)
        expect_status(multi_factor_equivalence(dict(FULL_COMPONENTS), w), "insufficient_evidence")

    def test_zero_sum_weights_rejected(self):
        w = {k: 0.0 for k in EQ5_WEIGHT_KEYS}
        expect_status(multi_factor_equivalence({"S_sem": 0.5}, w), "insufficient_evidence")

    def test_nan_weight_rejected(self):
        w = dict(DEFAULT_W, w_s=float("nan"))
        expect_status(multi_factor_equivalence(dict(FULL_COMPONENTS), w), "insufficient_evidence")

    def test_missing_weight_key_rejected(self):
        w = {k: v for k, v in DEFAULT_W.items() if k != "w_p"}
        expect_status(multi_factor_equivalence(dict(FULL_COMPONENTS), w), "insufficient_evidence")

    def test_component_out_of_range_rejected(self):
        comps = dict(FULL_COMPONENTS, S_sem=1.5)
        expect_status(multi_factor_equivalence(comps, dict(DEFAULT_W)), "insufficient_evidence")

    def test_component_negative_rejected(self):
        comps = dict(FULL_COMPONENTS, S_sem=-0.01)
        expect_status(multi_factor_equivalence(comps, dict(DEFAULT_W)), "insufficient_evidence")

    def test_nan_component_treated_as_missing(self):
        comps = dict(FULL_COMPONENTS, S_sem=float("nan"))
        r = multi_factor_equivalence(comps, dict(DEFAULT_W), mode="strict")
        expect_status(r, "incomplete")
        assert "S_sem" in r.inputs["missing_components"]

    def test_non_numeric_component_treated_as_missing(self):
        comps = dict(FULL_COMPONENTS, S_sem="high")
        r = multi_factor_equivalence(comps, dict(DEFAULT_W), mode="strict")
        expect_status(r, "incomplete")

    def test_perfect_score_is_not_an_approval(self):
        # A mathematically perfect Eq.5 score must not carry any approval flag;
        # approval is a separate policy layer (auto_approved is False in all writers).
        comps = {k: 1.0 for k in EQ5_COMPONENT_KEYS}
        r = multi_factor_equivalence(comps, dict(DEFAULT_W))
        assert r.status == Status.OK
        close(r.value, 1.0)
        payload = r.to_dict()
        assert "approved" not in payload
        assert "auto_approved" not in payload
        assert "not an automatic credit decision" in r.explanation

    def test_weight_normalisation_helper(self):
        w = {"w_s": 3, "w_lo": 3, "w_c": 1, "w_w": 1, "w_p": 2}
        r = normalize_weights(w)
        assert r.status == Status.OK
        eff = r.inputs["effective_weights"]
        close(sum(eff.values()), 1.0)
        close(eff["w_s"], 0.3)

    # ---- KNOWN DEFECT: dict components with status ok are treated as missing
    def test_ok_status_dict_component_should_contribute_its_value(self):
        comps = {
            "S_sem": {"status": "ok", "value": 0.8},
            "S_lo": {"status": "ok", "value": 5 / 6},
            "S_cog": {"status": "ok", "value": 0.8},
            "S_work": {"status": "ok", "value": 0.9},
            "S_pre": {"status": "ok", "value": 1.0},
        }
        r = multi_factor_equivalence(comps, dict(DEFAULT_W))
        close(ok_value(r), 0.86)

    # ---- KNOWN DEFECT: invalid container types crash ----------------------
    def test_none_components_should_be_insufficient_not_crash(self):
        expect_status(multi_factor_equivalence(None, dict(DEFAULT_W)), "insufficient_evidence")

    def test_none_weights_should_be_insufficient_not_crash(self):
        expect_status(
            multi_factor_equivalence(dict(FULL_COMPONENTS), None), "insufficient_evidence"
        )

    def test_list_components_should_be_insufficient_not_crash(self):
        expect_status(multi_factor_equivalence([0.5], dict(DEFAULT_W)), "insufficient_evidence")


# ===========================================================================
# Equation 5 extension — Bloom cognitive compatibility (S_cog)
# ===========================================================================

class TestEq5CognitiveExtension:
    def test_identical_levels(self):
        close(ok_value(cognitive_pair_compatibility(3, 3)), 1.0)

    def test_max_distance(self):
        close(ok_value(cognitive_pair_compatibility(0, 5)), 0.0)

    def test_documented_example(self):
        # 1 - |4-2|/5 = 0.6
        close(ok_value(cognitive_pair_compatibility(4, 2)), 0.6)

    def test_out_of_range_rejected(self):
        expect_status(cognitive_pair_compatibility(6, 2), "insufficient_evidence")
        expect_status(cognitive_pair_compatibility(2, -1), "insufficient_evidence")

    def test_nan_rejected(self):
        expect_status(cognitive_pair_compatibility(float("nan"), 2), "insufficient_evidence")

    def test_missing_rejected(self):
        expect_status(cognitive_pair_compatibility(None, 2), "insufficient_evidence")

    def test_average_of_valid_pairs(self):
        # (1.0 + 0.6)/2 = 0.8
        r = cognitive_compatibility([(3, 3), (4, 2)])
        close(ok_value(r), 0.8)

    def test_skipped_pairs_flagged_provisional(self):
        r = cognitive_compatibility([(3, 3), (4, 2), (99, 1)])
        expect_status(r, "provisional_incomplete")
        close(r.value, 0.8)
        assert r.inputs["skipped"] == 1
        assert r.inputs["partial"] is True

    def test_no_valid_pairs_rejected(self):
        expect_status(cognitive_compatibility([(99, 1), (None, 3)]), "insufficient_evidence")

    def test_empty_pairs_rejected(self):
        expect_status(cognitive_compatibility([]), "insufficient_evidence")


# ===========================================================================
# Equation 6 — Competency gap
# ===========================================================================

class TestEq6CompetencyGap:
    def test_paper_worked_example(self):
        # max(0, 3-1) = 2 ; severity = 2 / max(1, 3) = 2/3
        r = competency_gap(3, 1)
        close(ok_value(r), 2.0)
        close(r.inputs["normalized_severity"], float(Fraction(2, 3)))
        assert r.inputs["gap_status"] == "assessed_gap"

    def test_equal_levels_no_gap(self):
        r = competency_gap(2, 2)
        close(ok_value(r), 0.0)
        assert r.inputs["gap_status"] == "no_gap_assessed"

    def test_demonstrated_above_required(self):
        close(ok_value(competency_gap(2, 4)), 0.0)

    def test_max_gap_boundary(self):
        r = competency_gap(4, 0)
        close(ok_value(r), 4.0)
        close(r.inputs["normalized_severity"], 1.0)

    def test_zero_required_zero_demonstrated(self):
        r = competency_gap(0, 0)
        close(ok_value(r), 0.0)
        close(r.inputs["normalized_severity"], 0.0)

    def test_fractional_levels_and_severity(self):
        # gap = 1 - 0 = 1 ; severity = 1 / max(1, 1) = 1
        close(ok_value(competency_gap(1, 0)), 1.0)
        # gap = 0.5 ; severity = 0.5 / max(1, 0.5) = 0.5
        r = competency_gap(0.5, 0)
        close(ok_value(r), 0.5)
        close(r.inputs["normalized_severity"], 0.5)

    def test_raw_gap_not_normalised(self):
        # Raw gap can exceed 1 on the 0-4 scale; only severity is normalised.
        assert ok_value(competency_gap(4, 0)) > 1.0

    def test_unassessed_demonstrated_rejected(self):
        r = competency_gap(3, None)
        expect_status(r, "insufficient_evidence")
        assert r.value is None

    def test_missing_required_rejected(self):
        expect_status(competency_gap(None, 2), "insufficient_evidence")

    def test_required_out_of_default_scale_rejected(self):
        expect_status(competency_gap(5, 2), "insufficient_evidence")

    def test_demonstrated_out_of_default_scale_rejected(self):
        expect_status(competency_gap(3, 4.5), "insufficient_evidence")

    def test_negative_levels_rejected(self):
        expect_status(competency_gap(-1, 2), "insufficient_evidence")
        expect_status(competency_gap(2, -1), "insufficient_evidence")

    def test_nan_rejected(self):
        expect_status(competency_gap(float("nan"), 2), "insufficient_evidence")
        expect_status(competency_gap(2, float("nan")), "insufficient_evidence")

    def test_infinity_rejected(self):
        expect_status(competency_gap(float("inf"), 2), "insufficient_evidence")
        expect_status(competency_gap(2, float("inf")), "insufficient_evidence")

    def test_invalid_scale_max_rejected(self):
        expect_status(competency_gap(2, 1, scale_max=0), "insufficient_evidence")
        expect_status(competency_gap(2, 1, scale_max=-2), "insufficient_evidence")
        expect_status(competency_gap(2, 1, scale_max="x"), "insufficient_evidence")
        expect_status(competency_gap(2, 1, scale_max=None), "insufficient_evidence")

    def test_custom_scale_max_respected(self):
        close(ok_value(competency_gap(6, 4, scale_max=6)), 2.0)
        expect_status(competency_gap(7, 4, scale_max=6), "insufficient_evidence")

    def test_unassessed_distinct_from_demonstrated_zero(self):
        assessed_zero = competency_gap(2, 0)
        unassessed = competency_gap(2, None)
        assert assessed_zero.status == Status.OK and assessed_zero.value == 2.0
        assert unassessed.status == Status.INSUFFICIENT_EVIDENCE and unassessed.value is None


# ===========================================================================
# Equation 7 — Recovery priority
# ===========================================================================

class TestEq7RecoveryPriority:
    def test_paper_worked_example(self):
        # G=2/3, C=(5-1)/4=1, U=(3-1)/4=0.5 -> P = 1/3
        close(ok_value(recovery_priority(float(Fraction(2, 3)), 5, 3)), float(Fraction(1, 3)))

    def test_maximum_inputs(self):
        close(ok_value(recovery_priority(1.0, 5, 5)), 1.0)

    def test_zero_gap_gives_zero_priority(self):
        r = recovery_priority(0.0, 5, 5)
        assert r.status == Status.OK
        close(r.value, 0.0)

    def test_zero_criticality_factor_gives_zero_priority(self):
        r = recovery_priority(1.0, 1, 5)
        assert r.status == Status.OK
        close(r.value, 0.0)

    def test_zero_urgency_factor_gives_zero_priority(self):
        r = recovery_priority(1.0, 5, 1)
        assert r.status == Status.OK
        close(r.value, 0.0)

    def test_mid_scale_factors(self):
        # G=0.5, C=(3-1)/4=0.5, U=(3-1)/4=0.5 -> 0.125
        close(ok_value(recovery_priority(0.5, 3, 3)), 0.125)

    def test_missing_gap_rejected(self):
        expect_status(recovery_priority(None, 5, 5), "insufficient_evidence")

    def test_gap_out_of_range_rejected(self):
        expect_status(recovery_priority(1.5, 5, 5), "insufficient_evidence")
        expect_status(recovery_priority(-0.1, 5, 5), "insufficient_evidence")

    def test_gap_nan_inf_rejected(self):
        expect_status(recovery_priority(float("nan"), 5, 5), "insufficient_evidence")
        expect_status(recovery_priority(float("inf"), 5, 5), "insufficient_evidence")

    def test_criticality_out_of_scale_rejected(self):
        expect_status(recovery_priority(0.5, 0, 3), "insufficient_evidence")
        expect_status(recovery_priority(0.5, 6, 3), "insufficient_evidence")

    def test_urgency_out_of_scale_rejected(self):
        expect_status(recovery_priority(0.5, 3, 0), "insufficient_evidence")
        expect_status(recovery_priority(0.5, 3, 6), "insufficient_evidence")

    def test_missing_criticality_or_urgency_rejected(self):
        expect_status(recovery_priority(0.5, None, 3), "insufficient_evidence")
        expect_status(recovery_priority(0.5, 3, None), "insufficient_evidence")

    def test_nan_criticality_rejected(self):
        expect_status(recovery_priority(0.5, float("nan"), 3), "insufficient_evidence")

    def test_normalised_priority_factors(self):
        # (x-1)/4 mapping
        r = normalize_priority_factors(1, 1)
        close(r.inputs["C_norm"], 0.0)
        close(r.inputs["U_norm"], 0.0)
        r = normalize_priority_factors(5, 5)
        close(r.inputs["C_norm"], 1.0)
        close(r.inputs["U_norm"], 1.0)
        r = normalize_priority_factors(3, 3)
        close(r.inputs["C_norm"], 0.5)
        close(r.inputs["U_norm"], 0.5)

    def test_priority_factor_bounds(self):
        assert PRIORITY_SCALE_MAX == 5.0
        for raw in (1, 2, 3, 4, 5):
            r = normalize_priority_factors(raw, raw)
            expected = ((raw - 1.0) / 4.0) ** 2
            close(r.value, expected)

    def test_non_integer_scale_value_accepted_extension(self):
        # Documented scale is 1-5 integers; the validator accepts any finite
        # in-range number (e.g. 2.5 -> C = 0.375).
        r = recovery_priority(0.5, 2.5, 3)
        close(ok_value(r), 0.5 * 0.375 * 0.5)

    def test_priority_ordering_monotonic_in_gap(self):
        low = ok_value(recovery_priority(0.2, 5, 5))
        high = ok_value(recovery_priority(0.8, 5, 5))
        assert high > low

    def test_six_decimal_rounding(self):
        v = ok_value(recovery_priority(float(Fraction(2, 3)), 5, 3))
        assert v == rounded_six(v)


# ===========================================================================
# Cross-equation consistency
# ===========================================================================

class TestCrossEquationConsistency:
    def test_eq3_to_eq4_to_eq5_chain(self):
        cov = ok_value(
            weighted_coverage(
                [{"id": "T1", "weight": 2, "covered": True},
                 {"id": "T2", "weight": 1, "covered": False},
                 {"id": "T3", "weight": 3, "covered": True}]
            )
        )
        gap = ok_value(learning_gap(cov))
        close(gap, 1.0 - cov)
        comps = {"S_sem": 0.8, "S_lo": cov, "S_cog": 0.8, "S_work": 0.9, "S_pre": 1.0}
        r = multi_factor_equivalence(comps, dict(DEFAULT_W))
        expected = 0.3 * 0.8 + 0.3 * cov + 0.1 * 0.8 + 0.1 * 0.9 + 0.2 * 1.0
        close(ok_value(r), expected)

    def test_eq6_severity_feeds_eq7(self):
        gap_result = competency_gap(3, 1)
        severity = gap_result.inputs["normalized_severity"]
        priority = recovery_priority(severity, 5, 3)
        close(ok_value(priority), severity * 1.0 * 0.5)

    def test_missing_evidence_propagates_no_fabricated_numbers(self):
        # Eq.3 unresolved -> Eq.4 must not be computed from a fabricated value
        cov = weighted_coverage([{"id": "T1", "weight": 1, "covered": None}])
        assert cov.status == Status.INSUFFICIENT_EVIDENCE
        assert cov.value is None
        gap = learning_gap(cov.value)
        assert gap.status == Status.INSUFFICIENT_EVIDENCE
