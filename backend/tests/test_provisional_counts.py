"""Provisional prediction counts (include + disclose policy).

`provisional` means the Eq.5 score genuinely relies on an INCOMPLETE set of
components (weights renormalised over available evidence). Complete-component
scores in partial mode are NOT provisional. Provisional predictions stay IN
accuracy/F1 denominators and are disclosed per split via n_provisional /
row-level flags / n_provisional_on_common.
Invariants: n_cases_in_split == n_evaluated + n_abstained + n_expert_insufficient_evidence.
"""
from __future__ import annotations

import json
import uuid

TH = {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55}

FULL = {
    "source_workload": 120.0,
    "target_workload": 130.0,
    "coverage": 0.9,
    "source_bloom": 3,
    "target_bloom": 3,
    "prereq_ratio": 1.0,
}
# partial evidence: only workload + coverage available (bloom/prereq missing)
PARTIAL = {
    "source_workload": 110.0,
    "target_workload": 115.0,
    "coverage": 0.85,
}


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _post_case(client, dataset_id, split, st, tt, label, components):
    payload = {
        "dataset_id": dataset_id,
        "dataset_version": "v1",
        "split": split,
        "source_title": st,
        "target_title": tt,
        "source_description": "source text",
        "target_description": "target text",
        "expert_label": label,
    }
    if components is not None:
        payload["components_json"] = json.dumps(components)
    r = client.post("/api/evaluation/cases", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _run(client, dataset_id, mode):
    r = client.post(
        "/api/evaluation/runs",
        json={
            "name": f"prov {mode}",
            "dataset_id": dataset_id,
            "purpose": "calibration",
            "eq5_mode": mode,
            "thresholds": TH,
        },
    )
    assert r.status_code == 201, r.text
    detail = client.get(f"/api/evaluation/runs/{r.json()['id']}").json()
    return detail["results"]


def _identity_holds(block) -> None:
    assert block["n_cases_in_split"] == (
        block["n_evaluated"] + block["n_abstained"] + block["n_expert_insufficient_evidence"]
    ), block


def test_partial_mode_discloses_provisional_counts(client):
    ds = _unique("prov-partial")
    id_full = _post_case(client, ds, "development", "Prov Full Source", "Prov Full Target", "equivalent", FULL)
    id_part = _post_case(client, ds, "development", "Prov Partial Source", "Prov Partial Target", "equivalent", PARTIAL)
    _post_case(client, ds, "development", "Prov Excluded Source", "Prov Excluded Target", "insufficient_evidence", FULL)
    id_val = _post_case(client, ds, "validation", "Prov Empty Source", "Prov Empty Target", "equivalent", None)

    results = _run(client, ds, "partial")
    assert results["status"] == "ok"
    assert "provisional" in results["metrics_scope"].lower()

    prop = results["methods"]["proposed_multifactor"]
    dev = prop["by_split"]["development"]
    val = prop["by_split"]["validation"]

    # development: 2 evaluated — only the genuinely incomplete-component case
    # is provisional; the full-component score is complete in partial mode too.
    # + 0 abstained + 1 expert-excluded.
    assert dev["n_cases_in_split"] == 3
    assert dev["n_evaluated"] == 2
    assert dev["n_abstained"] == 0
    assert dev["n_expert_insufficient_evidence"] == 1
    assert dev["n_provisional"] == 1
    _identity_holds(dev)
    # provisional predictions are INCLUDED in metric denominators: the status
    # change (complete vs provisional) does NOT move the evaluated denominator
    assert dev["metrics"]["n_evaluated"] == 2
    assert dev["prediction_coverage"] is not None

    # validation: no components, but text similarity (S_sem) is always
    # available -> partial mode scores provisionally over the available
    # evidence (weights renormalised, never zero-filled), never abstains.
    assert val["n_cases_in_split"] == 1
    assert val["n_evaluated"] == 1
    assert val["n_abstained"] == 0
    assert val["n_provisional"] == 1
    _identity_holds(val)

    # row-level disclosure
    rows_by_id = {r["case_id"]: r for r in dev["rows"]}
    part_row = rows_by_id[id_part]
    assert part_row["provisional"] is True
    assert part_row["method_meta"]["provisional"] is True
    assert part_row["prediction"] in ("equivalent", "not_equivalent", "partial_bridge_needed")
    # full-component score in partial mode: complete, NOT provisional
    assert rows_by_id[id_full]["provisional"] is False
    assert rows_by_id[id_full]["method_meta"]["provisional"] is False
    assert rows_by_id[id_full]["method_meta"]["eq5_status"] in ("ok", "complete")

    # baselines never emit provisional scores
    for m in ("baseline_title", "baseline_semantic"):
        assert results["methods"][m]["by_split"]["development"]["n_provisional"] == 0
        assert results["methods"][m]["by_split"]["validation"]["n_provisional"] == 0

    # val row-level: provisional flag present there too
    val_rows = {r["case_id"]: r for r in val["rows"]}
    assert val_rows[id_val]["provisional"] is True
    assert val_rows[id_val]["method_meta"]["provisional"] is True

    # split identity invariant for every method
    for m, block in results["methods"].items():
        for split, b in block["by_split"].items():
            assert b["n_cases_in_split"] == (
                b["n_evaluated"] + b["n_abstained"] + b["n_expert_insufficient_evidence"]
            ), (m, split)

    # common-subset provisional disclosure ties to membership of the ONE
    # genuinely incomplete-component case
    common = results["common_subset_by_split"]["development"]
    common_ids = set(common["common_case_ids"])
    n_common_prov = common["per_method"]["proposed_multifactor"]["n_provisional_on_common"]
    assert n_common_prov == (1 if id_part in common_ids else 0)


def test_strict_mode_has_no_provisional(client):
    ds = _unique("prov-strict")
    _post_case(client, ds, "development", "Strict Full Source", "Strict Full Target", "equivalent", FULL)
    id_part = _post_case(client, ds, "development", "Strict Partial Source", "Strict Partial Target", "equivalent", PARTIAL)
    _post_case(client, ds, "validation", "Strict Empty Source", "Strict Empty Target", "equivalent", None)

    results = _run(client, ds, "strict")
    prop = results["methods"]["proposed_multifactor"]
    dev = prop["by_split"]["development"]
    val = prop["by_split"]["validation"]

    # strict mode: missing components abstain — never provisional
    assert dev["n_provisional"] == 0
    assert dev["n_abstained"] == 1
    assert dev["n_evaluated"] == 1
    assert dev["n_cases_in_split"] == 2
    _identity_holds(dev)
    assert val["n_provisional"] == 0
    assert val["n_abstained"] == 1
    _identity_holds(val)

    rows_by_id = {r["case_id"]: r for r in dev["rows"]}
    assert rows_by_id[id_part]["prediction"].startswith("abstain")
    assert "strict" in rows_by_id[id_part]["reason"].lower()

    common = results["common_subset_by_split"]["development"]
    assert common["per_method"]["proposed_multifactor"]["n_provisional_on_common"] == 0


def test_partial_mode_complete_evidence_reports_zero_provisional(client):
    """All components present: partial mode == strict mode end-to-end.

    The mode label alone never makes a score provisional — n_provisional is 0
    in both modes and metric denominators/scores are identical.
    """
    ds = _unique("prov-complete")
    for split, tag in (("development", "Dev"), ("validation", "Val")):
        _post_case(client, ds, split, f"ProvOK {tag} Source", f"ProvOK {tag} Target", "equivalent", FULL)

    partial = _run(client, ds, "partial")
    strict = _run(client, ds, "strict")

    for results in (partial, strict):
        assert results["status"] == "ok"
        prop = results["methods"]["proposed_multifactor"]
        for split in ("development", "validation"):
            block = prop["by_split"][split]
            assert block["n_provisional"] == 0, (split, block["n_provisional"])
            assert block["n_abstained"] == 0
            assert block["n_evaluated"] == block["n_cases_in_split"] == 1
            _identity_holds(block)
        common = results["common_subset_by_split"]["development"]
        assert common["per_method"]["proposed_multifactor"]["n_provisional_on_common"] == 0

    # denominators and scores identical across modes: status never moves metrics
    for split in ("development", "validation"):
        p = partial["methods"]["proposed_multifactor"]["by_split"][split]["metrics"]
        s = strict["methods"]["proposed_multifactor"]["by_split"][split]["metrics"]
        assert p["n_evaluated"] == s["n_evaluated"] == 1
        assert p["accuracy"] == s["accuracy"]
