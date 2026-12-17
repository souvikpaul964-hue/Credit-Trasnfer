"""Multi-version datasets: explicit dataset_version resolution.

- single-version datasets keep working with no explicit version
- multi-version datasets require an explicit dataset_version (400 lists options)
- unknown versions are rejected (400)
- each version has its own immutable identity/fingerprint
- runs select only cases of their version; other versions stay untouched
- freeze/prerequisite logic is scoped per dataset version
"""
from __future__ import annotations

import json
import uuid

TH = {"equivalent_threshold": 0.8, "not_equivalent_threshold": 0.55}

FULL_COMPONENTS = {
    "source_workload": 120.0,
    "target_workload": 130.0,
    "coverage": 0.9,
    "source_bloom": 3,
    "target_bloom": 3,
    "prereq_ratio": 1.0,
}


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _post_case(client, dataset_id, version, split, st, tt, label="equivalent"):
    r = client.post(
        "/api/evaluation/cases",
        json={
            "dataset_id": dataset_id,
            "dataset_version": version,
            "split": split,
            "source_title": st,
            "target_title": tt,
            "source_description": "source text",
            "target_description": "target text",
            "expert_label": label,
            "components_json": json.dumps(FULL_COMPONENTS),
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _make_version(client, dataset_id, version, tag):
    """Three leak-free cases (one per split), titles unique per version."""
    ids = []
    for split, suffix in (("development", "Dev"), ("validation", "Val"), ("heldout_test", "Held")):
        ids.append(
            _post_case(
                client,
                dataset_id,
                version,
                split,
                f"{tag} {suffix} Source",
                f"{tag} {suffix} Target",
            )
        )
    return ids


def _run(client, payload):
    return client.post("/api/evaluation/runs", json=payload)


def _cfg(run_json: dict) -> dict:
    """POST /runs returns config_json (str); GET /runs/{id} returns config (dict)."""
    if "config_json" in run_json:
        return json.loads(run_json["config_json"])
    return run_json["config"]


def _fingerprint(run_json) -> str:
    return _cfg(run_json)["dataset_identity"]["content_fingerprint"]


def _selected_ids(run_json) -> set[int]:
    return set(_cfg(run_json)["selected_case_ids"])


def test_single_version_needs_no_explicit_version(client):
    ds = _unique("mv-single")
    _make_version(client, ds, "v5", "Solo")
    r = _run(client, {"name": "mv single", "dataset_id": ds, "purpose": "calibration"})
    assert r.status_code == 201, r.text
    assert r.json()["dataset_version"] == "v5"


def test_multi_version_requires_explicit_version(client):
    ds = _unique("mv-req")
    _make_version(client, ds, "v1", "First")
    _make_version(client, ds, "v2", "Second")

    r = _run(client, {"name": "no version", "dataset_id": ds, "purpose": "calibration"})
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "dataset_version required" in detail
    assert "v1" in detail and "v2" in detail  # options are listed

    r = _run(
        client,
        {"name": "unknown version", "dataset_id": ds, "purpose": "calibration", "dataset_version": "v9"},
    )
    assert r.status_code == 400, r.text
    assert "Unknown dataset_version 'v9'" in r.json()["detail"]

    r = _run(
        client,
        {"name": "explicit v1", "dataset_id": ds, "purpose": "calibration", "dataset_version": "v1"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["dataset_version"] == "v1"


def test_versions_have_independent_identities_and_selection(client):
    ds = _unique("mv-id")
    v1_ids = _make_version(client, ds, "v1", "Alpha")
    v2_ids = _make_version(client, ds, "v2", "Beta")

    r1 = _run(
        client,
        {"name": "cal v1", "dataset_id": ds, "purpose": "calibration", "dataset_version": "v1"},
    )
    assert r1.status_code == 201, r1.text
    run1 = r1.json()

    r2 = _run(
        client,
        {"name": "cal v2", "dataset_id": ds, "purpose": "calibration", "dataset_version": "v2"},
    )
    assert r2.status_code == 201, r2.text
    run2 = r2.json()

    # distinct content -> distinct immutable identity
    assert _fingerprint(run1) != _fingerprint(run2)

    # each run selects only its own version's calibration splits
    # (heldout row stays unselected until a heldout run)
    assert _selected_ids(run1) == set(v1_ids[:2])
    assert _selected_ids(run2) == set(v2_ids[:2])
    assert not (_selected_ids(run1) & _selected_ids(run2))

    # v1 run remains intact after v2 runs exist
    got = client.get(f"/api/evaluation/runs/{run1['id']}").json()
    assert got["dataset_version"] == "v1"
    assert got["results"] == json.loads(run1["results_json"])
    assert _fingerprint(got) == _fingerprint(run1)


def test_freeze_is_scoped_per_dataset_version(client):
    ds = _unique("mv-freeze")
    _make_version(client, ds, "v1", "Gamma")
    _make_version(client, ds, "v2", "Delta")

    cal = _run(
        client,
        {
            "name": "cal v1",
            "dataset_id": ds,
            "purpose": "calibration",
            "dataset_version": "v1",
            "thresholds": TH,
        },
    )
    assert cal.status_code == 201, cal.text

    # heldout on v1 works: calibration exists for THIS version
    held_v1 = _run(
        client,
        {
            "name": "held v1",
            "dataset_id": ds,
            "purpose": "heldout_test",
            "dataset_version": "v1",
            "thresholds": TH,
        },
    )
    assert held_v1.status_code == 201, held_v1.text
    assert held_v1.json()["dataset_version"] == "v1"

    # heldout on v2 must NOT ride on v1's calibration
    held_v2 = _run(
        client,
        {
            "name": "held v2",
            "dataset_id": ds,
            "purpose": "heldout_test",
            "dataset_version": "v2",
            "thresholds": TH,
        },
    )
    assert held_v2.status_code == 409, held_v2.text
    assert "Calibration prerequisite not met" in held_v2.json()["detail"]
    assert "v2" in held_v2.json()["detail"]
