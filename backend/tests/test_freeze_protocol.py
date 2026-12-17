"""Freeze protocol: split isolation, calibration prerequisite, hard freeze.

Covers the approved 'hard freeze + identical re-runs' semantics:
- calibration may never touch held-out splits (400)
- held-out requires a prior successful calibration with matching fingerprint (409)
- held-out must match the frozen calibration configuration (409 with diff)
- identical held-out re-runs are allowed
- after a held-out run, further calibration is frozen (409)
- dataset versions are immutable once any run exists (409 / row errors)
"""
from __future__ import annotations

import json
import uuid

TH = {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55}


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


FULL_COMPONENTS = {
    "source_workload": 120.0,
    "target_workload": 130.0,
    "coverage": 0.9,
    "source_bloom": 3,
    "target_bloom": 3,
    "prereq_ratio": 1.0,
}


def _case(dataset_id, version, split, st, tt, label, sd="source text", td="target text"):
    return {
        "dataset_id": dataset_id,
        "dataset_version": version,
        "split": split,
        "source_title": st,
        "target_title": tt,
        "source_description": sd,
        "target_description": td,
        "expert_label": label,
        "components_json": json.dumps(FULL_COMPONENTS),
    }


def _make_full_dataset(client, dataset_id):
    """One case per split; unique titles => unique group keys (no leakage)."""
    specs = [
        ("development", "Algorithms I", "Algorithms II", "equivalent"),
        ("validation", "Compiler Design", "Compiler Construction", "equivalent"),
        ("heldout_test", "Machine Learning", "Deep Learning", "partial_bridge_needed"),
    ]
    ids = []
    for split, st, tt, label in specs:
        r = client.post("/api/evaluation/cases", json=_case(dataset_id, "v1", split, st, tt, label))
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    return ids


def test_heldout_requires_calibration_first(client):
    dataset_id = _unique("frz-prereq")
    _make_full_dataset(client, dataset_id)
    r = client.post(
        "/api/evaluation/runs",
        json={"name": "early heldout", "dataset_id": dataset_id, "purpose": "heldout_test"},
    )
    assert r.status_code == 409, r.text
    assert "Calibration prerequisite not met" in r.json()["detail"]


def test_calibration_cannot_use_heldout_split(client):
    dataset_id = _unique("frz-calsplit")
    _make_full_dataset(client, dataset_id)
    r = client.post(
        "/api/evaluation/runs",
        json={
            "name": "leaky calibration",
            "dataset_id": dataset_id,
            "purpose": "calibration",
            "splits": ["heldout_test"],
        },
    )
    assert r.status_code == 400, r.text
    assert "Held-out test data must never enter tuning" in r.json()["detail"]


def test_heldout_must_use_heldout_split_only(client):
    dataset_id = _unique("frz-holdsplit")
    _make_full_dataset(client, dataset_id)
    r = client.post(
        "/api/evaluation/runs",
        json={
            "name": "wrong split heldout",
            "dataset_id": dataset_id,
            "purpose": "heldout_test",
            "splits": ["development"],
        },
    )
    assert r.status_code == 400, r.text
    assert "exactly ['heldout_test']" in r.json()["detail"]


def _calibrate(client, dataset_id, **over):
    body = {
        "name": "calibration run",
        "dataset_id": dataset_id,
        "purpose": "calibration",
        "thresholds": dict(TH),
        "eq5_mode": "strict",
    }
    body.update(over)
    return client.post("/api/evaluation/runs", json=body)


def _heldout(client, dataset_id, **over):
    body = {
        "name": "heldout run",
        "dataset_id": dataset_id,
        "purpose": "heldout_test",
        "thresholds": dict(TH),
        "eq5_mode": "strict",
    }
    body.update(over)
    return client.post("/api/evaluation/runs", json=body)


def test_full_freeze_sequence(client):
    dataset_id = _unique("frz-seq")
    _make_full_dataset(client, dataset_id)

    # 1. calibration first -> allowed
    r = _calibrate(client, dataset_id)
    assert r.status_code == 201, r.text
    cal_id = r.json()["id"]
    cal_cfg = client.get(f"/api/evaluation/runs/{cal_id}").json()["config"]
    assert cal_cfg["dataset_identity"]["content_fingerprint"]

    # 2. held-out with identical configuration -> allowed
    r = _heldout(client, dataset_id)
    assert r.status_code == 201, r.text
    ho_id = r.json()["id"]

    # 3. identical held-out re-run -> allowed (hard freeze + identical re-runs)
    r = _heldout(client, dataset_id, name="heldout rerun")
    assert r.status_code == 201, r.text
    assert r.json()["id"] != ho_id

    # 4. held-out with drifted configuration -> 409 with field diff
    r = _heldout(
        client,
        dataset_id,
        name="drifted heldout",
        thresholds={"equivalent_threshold": 0.85, "not_equivalent_threshold": 0.55},
    )
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert "Configuration drift" in detail
    assert "thresholds" in detail

    # 5. further calibration after held-out -> hard freeze 409
    r = _calibrate(client, dataset_id, name="post-freeze calibration")
    assert r.status_code == 409, r.text
    assert "Configuration frozen" in r.json()["detail"]


def test_dataset_version_immutable_after_run(client):
    dataset_id = _unique("frz-imm")
    _make_full_dataset(client, dataset_id)
    r = _calibrate(client, dataset_id)
    assert r.status_code == 201, r.text

    # direct case creation rejected
    r = client.post(
        "/api/evaluation/cases",
        json=_case(dataset_id, "v1", "development", "New Course A", "New Course B", "equivalent"),
    )
    assert r.status_code == 409, r.text
    assert "immutable" in r.json()["detail"]

    # CSV import into the locked version -> row error, nothing imported
    csv_body = (
        "dataset_id,dataset_version,split,source_title,target_title,expert_label\n"
        f"{dataset_id},v1,development,Imported A,Imported B,equivalent\n"
    ).encode()
    r = client.post(
        "/api/evaluation/import-cases",
        files={"file": ("locked.csv", csv_body, "text/csv")},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["imported"] == 0
    assert any("immutable" in e["message"] for e in data["row_errors"])


def test_identical_re_runs_share_fingerprint(client):
    dataset_id = _unique("frz-fp")
    _make_full_dataset(client, dataset_id)
    r1 = _calibrate(client, dataset_id)
    r2 = _calibrate(client, dataset_id, name="calibration rerun")
    assert r1.status_code == 201 and r2.status_code == 201
    c1 = client.get(f"/api/evaluation/runs/{r1.json()['id']}").json()["config"]
    c2 = client.get(f"/api/evaluation/runs/{r2.json()['id']}").json()["config"]
    assert (
        c1["dataset_identity"]["content_fingerprint"]
        == c2["dataset_identity"]["content_fingerprint"]
    )


def test_per_split_metrics_in_stored_run(client):
    dataset_id = _unique("frz-metrics")
    _make_full_dataset(client, dataset_id)
    r = _calibrate(client, dataset_id)
    assert r.status_code == 201, r.text
    results = client.get(f"/api/evaluation/runs/{r.json()['id']}").json()["results"]
    assert results["status"] == "ok"
    # calibration ran only development+validation, reported separately
    assert set(results["splits_included"]) == {"development", "validation"}
    for name, m in results["methods"].items():
        assert set(m["by_split"].keys()) == {"development", "validation"}, name
        assert "metrics" not in m
    # common-subset comparison present per split
    assert set(results["common_subset_by_split"].keys()) == {
        "development",
        "validation",
    }
    for comp in results["common_subset_by_split"].values():
        assert comp["n_common"] >= 1
        assert set(comp["per_method"].keys()) == {
            "baseline_title",
            "baseline_semantic",
            "proposed_multifactor",
        }
