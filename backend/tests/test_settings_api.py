"""Settings API: whitelist, validation, persistence."""
from __future__ import annotations

import json

EDITABLE = {
    "equivalence_weights",
    "equivalence_mode",
    "decision_bands",
    "coverage_threshold",
    "partial_policy",
    "evaluation_thresholds",
}


def test_settings_list_contains_defaults(client):
    r = client.get("/api/settings")
    assert r.status_code == 200
    data = r.json()
    keys = {s["key"] for s in data}
    assert EDITABLE <= keys
    assert all("value" in s and "source" in s for s in data)
    assert all(s["source"] in ("default", "stored") for s in data)


def test_settings_update_valid_and_persisted(client):
    original = next(s for s in client.get("/api/settings").json() if s["key"] == "coverage_threshold")
    try:
        r = client.post("/api/settings/coverage_threshold", json={"value": 0.9})
        assert r.status_code == 200
        body = r.json()
        assert body["value"] == 0.9 and body["source"] == "stored"
        assert body["is_illustrative_default"] is False

        again = client.get("/api/settings").json()
        stored = next(s for s in again if s["key"] == "coverage_threshold")
        assert stored["value"] == 0.9 and stored["source"] == "stored"
    finally:
        client.post("/api/settings/coverage_threshold", json={"value": original["value"]})


def test_settings_reject_invalid_values(client):
    assert client.post("/api/settings/coverage_threshold", json={"value": 1.5}).status_code == 422
    assert client.post("/api/settings/coverage_threshold", json={"value": -0.1}).status_code == 422
    assert (
        client.post("/api/settings/equivalence_mode", json={"value": "lenient"}).status_code == 422
    )
    assert (
        client.post(
            "/api/settings/equivalence_weights", json={"value": {"w_s": -1, "w_lo": 1}}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/settings/equivalence_weights", json={"value": {"w_s": 0, "w_lo": 0}}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/settings/decision_bands",
            json={"value": {"equivalent_threshold": 0.4, "partial_threshold": 0.9}},
        ).status_code
        == 422
    )


def test_settings_equal_bands_rejected(client):
    """Regression: equal (overlapping) bands are not silently accepted."""
    r = client.post(
        "/api/settings/decision_bands",
        json={"value": {"equivalent_threshold": 0.5, "partial_threshold": 0.5}},
    )
    assert r.status_code == 422 and "strictly greater" in r.json()["detail"]

    r = client.post(
        "/api/settings/evaluation_thresholds",
        json={"value": {"equivalent_threshold": 0.5, "not_equivalent_threshold": 0.5}},
    )
    assert r.status_code == 422 and "strictly greater" in r.json()["detail"]


def test_settings_non_finite_rejected(client):
    # NaN/Infinity sent as raw JSON tokens (standard json.dumps forbids them)
    r = client.post(
        "/api/settings/evaluation_thresholds",
        content='{"value": {"equivalent_threshold": NaN, "not_equivalent_threshold": 0.4}}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422
    r = client.post(
        "/api/settings/decision_bands",
        content='{"value": {"equivalent_threshold": 0.8, "partial_threshold": Infinity}}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422


def test_settings_unknown_key_404(client):
    assert client.post("/api/settings/not_a_setting", json={"value": 1}).status_code == 404
    assert client.post("/api/settings/semantic_model_name", json={"value": "x"}).status_code == 404


def _make_dataset(client, dataset_id, cases):
    created = []
    for c in cases:
        r = client.post("/api/evaluation/cases", json={"dataset_id": dataset_id, **c})
        assert r.status_code == 201, r.text
        created.append(r.json())
    return created


def test_evaluation_run_proposed_partial_coverage(client):
    """Own dataset: some pairs carry Eq.5 components, some do not."""
    dataset_id = "pytest-partial-v1"
    _make_dataset(
        client,
        dataset_id,
        [
            {
                "dataset_version": "v1",
                "split": "development",
                "source_title": "Data Structures and Algorithms",
                "target_title": "Data Structures and Algorithms Honours",
                "source_description": "trees graphs sorting",
                "target_description": "trees graphs sorting algorithms",
                "expert_label": "equivalent",
                "components_json": json.dumps(
                    {
                        "source_workload": 120.0,
                        "target_workload": 130.0,
                        "coverage": 0.95,
                        "source_bloom": 3,
                        "target_bloom": 3,
                        "prereq_ratio": 1.0,
                    }
                ),
            },
            {
                "dataset_version": "v1",
                "split": "development",
                "source_title": "Operating Systems",
                "target_title": "Web Technologies",
                "source_description": "scheduling memory",
                "target_description": "html css javascript",
                "expert_label": "not_equivalent",
            },
            {
                "dataset_version": "v1",
                "split": "validation",
                "source_title": "Database Systems",
                "target_title": "Database Administration",
                "source_description": "sql joins",
                "target_description": "sql joins indexes transactions",
                "expert_label": "equivalent",
            },
        ],
    )
    r = client.post(
        "/api/evaluation/runs",
        json={
            "name": "pytest calibration",
            "dataset_id": dataset_id,
            "purpose": "calibration",
            "eq5_mode": "strict",
            "thresholds": {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55},
        },
    )
    assert r.status_code in (200, 201), r.text
    run_id = r.json()["id"]

    detail = client.get(f"/api/evaluation/runs/{run_id}").json()
    results = detail["results"]
    assert results["status"] == "ok"
    prop = results["methods"]["proposed_multifactor"]
    # per-split blocks, never combined metrics
    assert set(prop["by_split"].keys()) == {"development", "validation"}
    assert "metrics" not in prop and "n_abstained" not in prop
    dev = prop["by_split"]["development"]
    assert dev["n_evaluated"] >= 1
    assert dev["n_abstained"] >= 1
    assert 0 < dev["prediction_coverage"] < 1
    # expert insufficient label handled separately from abstentions
    assert dev["n_expert_insufficient_evidence"] == 0  # calibration splits have none
    # config snapshot stored with dataset identity
    cfg = detail["config"]
    assert cfg["eq5_mode"] == "strict"
    assert "thresholds" in cfg and "weights" in cfg
    assert cfg["dataset_identity"]["content_fingerprint"]
    assert cfg["selected_case_ids"]
    # component-carrying rows were scored, not zero-filled
    scored = [row for row in dev["rows"] if row.get("score") is not None]
    assert scored and all(row["score"] > 0 for row in scored)


def test_evaluation_summary_no_leakage(client):
    s = client.get("/api/evaluation/summary").json()
    assert s["leakage_violations"] == []
    assert s["n_cases"] >= 8
    # every seeded demo case is flagged illustrative; datasets created by
    # other tests are intentionally non-illustrative
    assert s["illustrative_count"] >= 8
    assert s["illustrative_count"] <= s["n_cases"]


def test_coverage_settings_never_enter_evaluation_run_config(client):
    """coverage_threshold/partial_policy are main-analysis-only settings.

    They must not appear in evaluation run config snapshots, must not be
    injectable via the run payload, and changing them must not alter the
    stored evaluation configuration.
    """
    import uuid

    dataset_id = f"pytest-inert-{uuid.uuid4().hex[:8]}"
    _make_dataset(
        client,
        dataset_id,
        [
            {
                "dataset_version": "v1",
                "split": "development",
                "source_title": "Inert Probe Source",
                "target_title": "Inert Probe Target",
                "source_description": "aaa",
                "target_description": "bbb",
                "expert_label": "equivalent",
            },
            {
                "dataset_version": "v1",
                "split": "validation",
                "source_title": "Inert Probe Val Source",
                "target_title": "Inert Probe Val Target",
                "source_description": "ccc",
                "target_description": "ddd",
                "expert_label": "equivalent",
            },
        ],
    )

    settings_list = client.get("/api/settings").json()
    orig_cov = next(s for s in settings_list if s["key"] == "coverage_threshold")
    orig_pol = next(s for s in settings_list if s["key"] == "partial_policy")
    payload = {
        "name": "inert probe",
        "dataset_id": dataset_id,
        "purpose": "calibration",
        "thresholds": {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55},
        # inject attempt: these must never reach the stored config
        "coverage_threshold": 0.1,
        "partial_policy": "require_review",
    }
    live_keys = (
        "thresholds",
        "weights",
        "eq5_mode",
        "semantic_method",
        "model_name",
        "dataset_identity",
        "selected_case_ids",
        "splits_used",
    )
    try:
        client.post("/api/settings/coverage_threshold", json={"value": 0.95})
        client.post("/api/settings/partial_policy", json={"value": "treat_as_covered"})

        r1 = client.post("/api/evaluation/runs", json={**payload, "name": "inert probe 1"})
        assert r1.status_code == 201, r1.text
        snap1 = json.loads(r1.json()["config_json"])
        assert "coverage_threshold" not in snap1
        assert "partial_policy" not in snap1

        # move the settings after run1; run2's config must be identical
        client.post("/api/settings/coverage_threshold", json={"value": 0.5})
        client.post("/api/settings/partial_policy", json={"value": "require_review"})

        r2 = client.post("/api/evaluation/runs", json={**payload, "name": "inert probe 2"})
        assert r2.status_code == 201, r2.text
        snap2 = json.loads(r2.json()["config_json"])
        assert "coverage_threshold" not in snap2
        assert "partial_policy" not in snap2
        for k in live_keys:
            assert snap1[k] == snap2[k], k
    finally:
        client.post("/api/settings/coverage_threshold", json={"value": orig_cov["value"]})
        client.post("/api/settings/partial_policy", json={"value": orig_pol["value"]})
