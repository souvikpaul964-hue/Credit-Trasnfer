"""Evaluation engine: per-split metrics, abstention, leakage, thresholds, freeze."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app.engines.evaluation_engine import (  # noqa: E402
    assert_no_group_leakage,
    canonical_config,
    classify_from_score,
    compute_dataset_identity,
    config_diff,
    config_snapshot,
    make_group_key,
    run_evaluation,
    validate_score_thresholds,
)

W = {"w_s": 0.3, "w_lo": 0.3, "w_c": 0.1, "w_w": 0.1, "w_p": 0.2}


def _case(i, label, split="development", st="A", tt="B", sd="x", td="y", gk="g1", components=None):
    return {
        "id": i,
        "group_key": gk,
        "split": split,
        "source_title": st,
        "target_title": tt,
        "source_description": sd,
        "target_description": td,
        "expert_label": label,
        "components": components,
    }


def test_classify_bands():
    th = {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55}
    assert classify_from_score(0.9, th) == "equivalent"
    assert classify_from_score(0.2, th) == "not_equivalent"
    assert classify_from_score(0.65, th) == "partial_bridge_needed"


def test_classify_rejects_invalid_thresholds():
    with pytest.raises(ValueError):
        classify_from_score(0.9, {"equivalent_threshold": 0.5, "not_equivalent_threshold": 0.5})
    with pytest.raises(ValueError):
        classify_from_score(0.9, {"equivalent_threshold": 0.4, "not_equivalent_threshold": 0.6})


class TestValidateThresholds:
    def test_valid_passes(self):
        vals, err = validate_score_thresholds(
            {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55}
        )
        assert err == "" and vals["equivalent_threshold"] == 0.8

    def test_equal_thresholds_rejected(self):
        vals, err = validate_score_thresholds(
            {"equivalent_threshold": 0.5, "not_equivalent_threshold": 0.5}
        )
        assert vals is None and "strictly less" in err

    def test_inverted_thresholds_rejected(self):
        vals, err = validate_score_thresholds(
            {"equivalent_threshold": 0.4, "not_equivalent_threshold": 0.6}
        )
        assert vals is None and "strictly less" in err

    @pytest.mark.parametrize("bad", [1.5, -0.1])
    def test_out_of_range_rejected(self, bad):
        vals, err = validate_score_thresholds(
            {"equivalent_threshold": bad, "not_equivalent_threshold": 0.3}
        )
        assert vals is None and "[0, 1]" in err

    @pytest.mark.parametrize("bad", ["0.8", True, None, float("nan"), float("inf")])
    def test_non_finite_or_non_numeric_rejected(self, bad):
        vals, err = validate_score_thresholds(
            {"equivalent_threshold": bad, "not_equivalent_threshold": 0.3}
        )
        assert vals is None, bad

    def test_missing_key_rejected(self):
        vals, err = validate_score_thresholds({"equivalent_threshold": 0.8})
        assert vals is None and "missing threshold key" in err

    def test_non_dict_rejected(self):
        vals, err = validate_score_thresholds([0.8, 0.3])
        assert vals is None


def test_group_key_stable_and_sensitive():
    a = make_group_key("Data Structures", "Algorithms", "X", "Y")
    b = make_group_key("Data Structures", "Algorithms", "X", "Y")
    c = make_group_key("Data Structures", "Algorithms", "X", "Z")
    assert a == b and a != c


def test_leakage_detected():
    cases = [
        _case(1, "equivalent", "development", gk="same"),
        _case(2, "equivalent", "heldout_test", gk="same"),
    ]
    assert assert_no_group_leakage(cases)


TH = {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.5}


class TestPerSplitMetrics:
    """Regression: metrics are computed per split and never combined."""

    def _cases(self):
        return [
            _case(1, "equivalent", sd="trees graphs sorting", td="trees graphs sorting algorithms"),
            _case(2, "not_equivalent", sd="operating systems scheduling", td="html css javascript"),
            _case(3, "partial_bridge_needed", sd="sql joins", td="sql joins indexes transactions"),
            _case(4, "insufficient_evidence", sd=None, td=None),
            _case(
                5,
                "equivalent",
                split="validation",
                gk="g5",
                sd="linear algebra vectors",
                td="linear algebra matrices vectors",
            ),
        ]

    def test_by_split_structure_exists(self):
        result = run_evaluation(self._cases(), TH, W, eq5_mode="partial")
        assert result["status"] == "ok"
        assert result["splits_included"] == ["development", "validation"]
        for name, m in result["methods"].items():
            assert set(m["by_split"].keys()) == {"development", "validation"}, name
            assert m["n_total_cases"] == 5
            # no combined top-level metrics
            assert "metrics" not in m
            assert "n_abstained" not in m

    def test_split_blocks_carry_counts(self):
        result = run_evaluation(self._cases(), TH, W, eq5_mode="partial")
        dev = result["methods"]["baseline_title"]["by_split"]["development"]
        assert dev["n_cases_in_split"] == 4
        assert dev["n_expert_insufficient_evidence"] == 1
        assert dev["n_evaluated"] == 3
        assert dev["prediction_coverage"] == 1.0
        val = result["methods"]["baseline_title"]["by_split"]["validation"]
        assert val["n_cases_in_split"] == 1 and val["n_evaluated"] == 1

    def test_metrics_not_mixed_across_splits(self):
        # Each split's metrics reflect only its own cases.
        result = run_evaluation(self._cases(), TH, W, eq5_mode="partial")
        dev = result["methods"]["baseline_title"]["by_split"]["development"]
        val = result["methods"]["baseline_title"]["by_split"]["validation"]
        assert dev["metrics"]["n_evaluated"] == 3
        assert val["metrics"]["n_evaluated"] == 1

    def test_evaluated_case_ids_by_split(self):
        result = run_evaluation(self._cases(), TH, W, eq5_mode="partial")
        assert result["evaluated_case_ids_by_split"]["development"] == [1, 2, 3, 4]
        assert result["evaluated_case_ids_by_split"]["validation"] == [5]

    def test_metrics_scope_disclosed(self):
        result = run_evaluation(self._cases(), TH, W, eq5_mode="partial")
        assert "separately for each split" in result["metrics_scope"]


class TestAbstention:
    def test_strict_mode_abstains_on_missing_components(self):
        cases = [
            _case(1, "equivalent", gk="gA"),
            _case(2, "not_equivalent", split="validation", gk="gB"),
        ]
        result = run_evaluation(cases, TH, W, eq5_mode="strict")
        dev = result["methods"]["proposed_multifactor"]["by_split"]["development"]
        assert dev["n_abstained"] == 1
        assert dev["n_evaluated"] == 0
        val = result["methods"]["proposed_multifactor"]["by_split"]["validation"]
        assert val["n_abstained"] == 1

    def test_partial_mode_scores_when_components_present(self):
        cases = [
            _case(1, "equivalent", gk="gA", components=FULL_COMPONENTS),
            _case(2, "not_equivalent", split="validation", gk="gB"),
        ]
        result = run_evaluation(cases, TH, W, eq5_mode="partial")
        dev = result["methods"]["proposed_multifactor"]["by_split"]["development"]
        assert dev["n_evaluated"] == 1 and dev["n_abstained"] == 0
        val = result["methods"]["proposed_multifactor"]["by_split"]["validation"]
        assert val["n_evaluated"] == 1


def test_leakage_rejects_run():
    cases = [
        _case(1, "equivalent", "development", gk="dup"),
        _case(2, "not_equivalent", "heldout_test", gk="dup"),
    ]
    result = run_evaluation(cases, TH, W)
    assert result["status"] == "rejected"
    assert result["violations"]


def test_invalid_thresholds_reject_run():
    cases = [_case(1, "equivalent")]
    result = run_evaluation(
        cases, {"equivalent_threshold": 0.5, "not_equivalent_threshold": 0.5}, W
    )
    assert result["status"] == "rejected"
    assert "invalid thresholds" in result["reason"]


FULL_COMPONENTS = {
    "source_workload": 120.0,
    "target_workload": 150.0,
    "coverage": 1.0,
    "source_bloom": 3,
    "target_bloom": 3,
    "prereq_ratio": 1.0,
}


def test_components_from_case_missing_is_none_not_zero():
    from app.engines.evaluation_engine import components_from_case

    empty = components_from_case({})
    assert all(v is None for v in empty.values())
    bad = components_from_case({"components": {"coverage": -1, "prereq_ratio": 2}})
    assert bad["S_lo"] is None and bad["S_pre"] is None
    good = components_from_case({"components": FULL_COMPONENTS})
    assert good["S_work"] is not None and 0 <= good["S_work"] <= 1
    assert good["S_lo"] == 1.0 and good["S_cog"] == 1.0 and good["S_pre"] == 1.0


class TestCommonSubset:
    def test_common_subset_present_per_split(self):
        cases = [
            _case(1, "equivalent", sd="trees graphs sorting", td="trees graphs sorting algorithms"),
            _case(2, "not_equivalent", sd="operating systems", td="html css"),
            _case(
                5,
                "equivalent",
                split="validation",
                gk="g5",
                sd="linear algebra vectors",
                td="linear algebra matrices vectors",
            ),
        ]
        result = run_evaluation(cases, TH, W, eq5_mode="partial")
        common = result["common_subset_by_split"]
        assert set(common.keys()) == {"development", "validation"}
        for split, comp in common.items():
            assert set(comp["per_method"].keys()) == {
                "baseline_title",
                "baseline_semantic",
                "proposed_multifactor",
            }
            for pm in comp["per_method"].values():
                assert "metrics" in pm and "n_evaluated_on_common" in pm

    def test_common_subset_excludes_abstained_cases(self):
        # Case 1 carries full components -> proposed predicts; case 2 does not
        # -> proposed abstains in strict mode and must drop out of the common
        # subset (only baselines predict there).
        cases = [
            _case(
                1,
                "equivalent",
                sd="trees graphs sorting",
                td="trees graphs sorting algorithms",
                components=FULL_COMPONENTS,
            ),
            _case(2, "not_equivalent", sd="operating systems", td="html css"),
        ]
        strict = run_evaluation(cases, TH, W, eq5_mode="strict")
        comp = strict["common_subset_by_split"]["development"]
        assert comp["n_common"] == 1
        assert comp["common_case_ids"] == [1]

    def test_common_subset_ids_identical_for_all_methods(self):
        cases = [
            _case(1, "equivalent", sd="a b c", td="a b c d"),
            _case(2, "not_equivalent", sd="x y z", td="p q r"),
        ]
        result = run_evaluation(cases, TH, W, eq5_mode="partial")
        comp = result["common_subset_by_split"]["development"]
        assert comp["n_common"] == 2
        # same case ids used for every method's comparison
        for pm in comp["per_method"].values():
            assert pm["n_evaluated_on_common"] == 2


class TestDatasetIdentity:
    def _cases(self, split="development"):
        return [
            _case(1, "equivalent", split=split, gk="a"),
            _case(2, "not_equivalent", split=split, gk="b"),
        ]

    def test_identity_deterministic(self):
        a = compute_dataset_identity(self._cases())
        b = compute_dataset_identity(self._cases())
        assert a == b

    def test_identity_covers_all_splits(self):
        dev = compute_dataset_identity(self._cases("development"))
        held = compute_dataset_identity(
            self._cases("development") + [_case(3, "equivalent", split="heldout_test", gk="c")]
        )
        assert dev["content_fingerprint"] != held["content_fingerprint"]
        assert dev["n_cases_total"] == "2" and held["n_cases_total"] == "3"

    def test_split_assignment_change_changes_fingerprint(self):
        base = self._cases()
        moved = [
            dict(base[0], split="validation"),
            base[1],
        ]
        assert (
            compute_dataset_identity(base)["content_fingerprint"]
            != compute_dataset_identity(moved)["content_fingerprint"]
        )

    def test_label_change_changes_fingerprint(self):
        base = self._cases()
        relabeled = [base[0], dict(base[1], expert_label="equivalent")]
        assert (
            compute_dataset_identity(base)["content_fingerprint"]
            != compute_dataset_identity(relabeled)["content_fingerprint"]
        )


class TestFreezeConfig:
    def _cfg(self, **over):
        args = dict(
            thresholds=TH,
            weights=W,
            eq5_mode="strict",
            semantic_method="lexical_baseline",
            model_name=None,
        )
        args.update(over)
        return canonical_config(**args)

    def test_identical_configs_diff_empty(self):
        assert config_diff(self._cfg(), self._cfg()) == {}

    def test_weight_change_diff_reported(self):
        a = self._cfg()
        b = self._cfg(weights={**W, "w_s": 0.4})
        diff = config_diff(a, b)
        assert set(diff.keys()) == {"weights"}
        assert diff["weights"]["frozen"]["w_s"] == 0.3
        assert diff["weights"]["requested"]["w_s"] == 0.4

    def test_threshold_change_diff_reported(self):
        diff = config_diff(
            self._cfg(),
            self._cfg(thresholds={"equivalent_threshold": 0.9, "not_equivalent_threshold": 0.5}),
        )
        assert "thresholds" in diff

    def test_canonical_config_rejects_invalid_thresholds(self):
        with pytest.raises(ValueError):
            self._cfg(thresholds={"equivalent_threshold": 0.4, "not_equivalent_threshold": 0.6})

    def test_config_snapshot_contains_identity_and_selection(self):
        snap = config_snapshot(
            "demo",
            "v1",
            "calibration",
            TH,
            W,
            "strict",
            "lexical_baseline",
            None,
            ["development", "validation"],
            dataset_identity={"content_fingerprint": "abc"},
            selected_case_ids=[1, 2],
        )
        import json

        parsed = json.loads(snap)
        assert parsed["dataset_identity"] == {"content_fingerprint": "abc"}
        assert parsed["selected_case_ids"] == [1, 2]
        assert parsed["splits_used"] == ["development", "validation"]
        assert parsed["thresholds"] == TH
