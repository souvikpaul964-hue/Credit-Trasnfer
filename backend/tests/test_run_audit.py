"""Run audit metadata exposed by GET /api/evaluation/runs/{id}.

The audit block is computed from immutable stored state only: it describes
what the run actually did (identity, splits, selected cases, thresholds),
its relationship to the frozen calibration, and honest held-out readiness.
"""
from __future__ import annotations

import json
import uuid

TH = {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55}

COMPONENTS = {
    "source_workload": 120.0,
    "target_workload": 130.0,
    "coverage": 0.9,
    "source_bloom": 3,
    "target_bloom": 3,
    "prereq_ratio": 1.0,
}


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _make_full_dataset(client, dataset_id):
    """One case per split; unique titles => unique groups (no leakage)."""
    specs = [
        ("development", "Audit Dev Source", "Audit Dev Target"),
        ("validation", "Audit Val Source", "Audit Val Target"),
        ("heldout_test", "Audit Held Source", "Audit Held Target"),
    ]
    ids = []
    for split, st, tt in specs:
        r = client.post(
            "/api/evaluation/cases",
            json={
                "dataset_id": dataset_id,
                "dataset_version": "v1",
                "split": split,
                "source_title": st,
                "target_title": tt,
                "source_description": "source text",
                "target_description": "target text",
                "expert_label": "equivalent",
                "components_json": json.dumps(COMPONENTS),
            },
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    return ids


def _run(client, payload):
    r = client.post("/api/evaluation/runs", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _audit(client, run_id) -> dict:
    detail = client.get(f"/api/evaluation/runs/{run_id}").json()
    assert "audit" in detail, detail
    return detail["audit"], detail


def test_calibration_run_audit_block(client):
    ds = _unique("audit-cal")
    _make_full_dataset(client, ds)
    run = _run(
        client,
        {
            "name": "audit calibration",
            "dataset_id": ds,
            "purpose": "calibration",
            "thresholds": TH,
        },
    )
    audit, detail = _audit(client, run["id"])

    assert audit["dataset_id"] == ds
    assert audit["dataset_version"] == "v1"
    assert audit["content_fingerprint"] == detail["config"]["dataset_identity"]["content_fingerprint"]
    assert audit["purpose"] == "calibration"
    assert audit["splits_used"] == ["development", "validation"]
    assert audit["n_selected_cases"] == len(audit["selected_case_ids"]) == 2
    assert audit["n_dataset_cases"] == 3
    # thresholds/config come from the stored snapshot, not live settings
    assert audit["thresholds"] == TH == detail["config"]["thresholds"]
    assert audit["weights"] == detail["config"]["weights"]
    assert audit["eq5_mode"] == detail["config"]["eq5_mode"]
    assert audit["semantic_method"] == detail["config"]["semantic_method"]
    assert audit["model_name"] == detail["config"]["model_name"]
    # calibration run: it IS the calibration, not a follower of one
    assert audit["calibration_run_id"] is None
    assert audit["is_frozen"] is False
    assert audit["tuning_permitted"] is True
    readiness = audit["heldout_readiness"]
    assert readiness["ready"] is True
    assert "establishes the frozen configuration" in readiness["reason"]


def test_heldout_run_audit_links_frozen_calibration(client):
    ds = _unique("audit-held")
    case_ids = _make_full_dataset(client, ds)
    cal = _run(
        client,
        {
            "name": "audit cal",
            "dataset_id": ds,
            "purpose": "calibration",
            "thresholds": TH,
        },
    )
    held = _run(
        client,
        {
            "name": "audit held",
            "dataset_id": ds,
            "purpose": "heldout_test",
            "thresholds": TH,
        },
    )
    audit, detail = _audit(client, held["id"])

    assert audit["purpose"] == "heldout_test"
    assert audit["splits_used"] == ["heldout_test"]
    assert audit["n_selected_cases"] == 1
    assert audit["selected_case_ids"] == [case_ids[2]]
    assert audit["n_dataset_cases"] == 3
    assert audit["calibration_run_id"] == cal["id"]
    assert audit["is_frozen"] is True
    assert audit["tuning_permitted"] is False
    readiness = audit["heldout_readiness"]
    assert readiness["ready"] is True
    assert "identical re-runs only" in readiness["reason"]
    assert detail["results"]["status"] == "ok"


def test_calibration_views_become_frozen_after_heldout(client):
    ds = _unique("audit-frz")
    _make_full_dataset(client, ds)
    cal1 = _run(
        client,
        {"name": "audit cal1", "dataset_id": ds, "purpose": "calibration", "thresholds": TH},
    )
    cal2 = _run(
        client,
        {"name": "audit cal2", "dataset_id": ds, "purpose": "calibration", "thresholds": TH},
    )
    held = _run(
        client,
        {"name": "audit held", "dataset_id": ds, "purpose": "heldout_test", "thresholds": TH},
    )

    for cal in (cal1, cal2):
        audit, _ = _audit(client, cal["id"])
        assert audit["is_frozen"] is True, cal["id"]
        assert audit["tuning_permitted"] is False
        assert audit["calibration_run_id"] is None  # it is a calibration run itself
        assert "identical re-runs only" in audit["heldout_readiness"]["reason"]

    held_audit, _ = _audit(client, held["id"])
    # newest matching calibration run is the frozen one
    assert held_audit["calibration_run_id"] == cal2["id"]


def test_legacy_run_without_identity_gets_honest_audit(client):
    from app.database import SessionLocal
    from app.models import EvaluationRun

    s = SessionLocal()
    run = EvaluationRun(
        name="legacy audit probe",
        dataset_id="audit-legacy-none",
        dataset_version="v1",
        purpose="calibration",
        config_json=json.dumps({"splits_used": ["development"]}),
        results_json=json.dumps({"status": "ok"}),
    )
    s.add(run)
    s.commit()
    run_id = run.id
    s.close()

    audit, _ = _audit(client, run_id)
    assert audit["content_fingerprint"] is None
    assert audit["n_dataset_cases"] == 0
    assert audit["n_selected_cases"] == 0
    assert audit["selected_case_ids"] == []
    assert audit["is_frozen"] is False
    readiness = audit["heldout_readiness"]
    assert readiness["ready"] is False
    assert "no dataset identity" in readiness["reason"]
