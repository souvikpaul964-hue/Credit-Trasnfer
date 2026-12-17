"""Full-version group-leakage validation.

The leakage check runs over ALL splits of the resolved dataset version
BEFORE split selection, so a group straddling two splits can never hide
from a run that selects only one side of the straddle.

Note: cases carry unique (dataset_id, source_title, target_title) rows, so
cross-split groups are expressed via explicit group_key values — the same
way real datasets group related-but-distinct pairs.
"""
from __future__ import annotations

import json
import uuid

import pytest


@pytest.fixture(autouse=True)
def _cleanup_eval_rows(client):
    """Remove cases/runs created by this module's leak fixtures.

    The global /api/evaluation/summary leak check asserts a clean baseline,
    so intentionally-leaky fixture data must not persist after these tests.
    """
    from app.database import SessionLocal
    from app.models import EvaluationCase, EvaluationRun

    s = SessionLocal()
    base_cases = {row[0] for row in s.query(EvaluationCase.id).all()}
    base_runs = {row[0] for row in s.query(EvaluationRun.id).all()}
    yield
    s.rollback()
    s.query(EvaluationRun).filter(EvaluationRun.id.notin_(base_runs)).delete(
        synchronize_session=False
    )
    s.query(EvaluationCase).filter(EvaluationCase.id.notin_(base_cases)).delete(
        synchronize_session=False
    )
    s.commit()
    s.close()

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


def _post_case(client, dataset_id, split, st, tt, group_key=None, label="equivalent", version="v1"):
    payload = {
        "dataset_id": dataset_id,
        "dataset_version": version,
        "split": split,
        "source_title": st,
        "target_title": tt,
        "source_description": "source text",
        "target_description": "target text",
        "expert_label": label,
        "components_json": json.dumps(FULL_COMPONENTS),
    }
    if group_key is not None:
        payload["group_key"] = group_key
    r = client.post("/api/evaluation/cases", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _cal(client, dataset_id, splits=None):
    payload = {"name": "leak probe", "dataset_id": dataset_id, "purpose": "calibration"}
    if splits is not None:
        payload["splits"] = splits
    return client.post("/api/evaluation/runs", json=payload)


def test_group_straddling_dev_heldout_blocks_dev_only_calibration(client):
    """The defect: dev+heldout group was invisible to a dev-only calibration run."""
    ds = _unique("leak-dh")
    _post_case(client, ds, "development", "Straddle Dev Source", "Straddle Dev Target", group_key="g-straddle")
    _post_case(client, ds, "heldout_test", "Straddle Held Source", "Straddle Held Target", group_key="g-straddle")

    r = _cal(client, ds, splits=["development"])  # only the development side
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "Group leakage detected" in detail
    assert "group g-straddle spans splits ['development', 'heldout_test']" in detail
    assert "exactly one split" in detail


def test_leakage_between_unselected_splits_still_detected(client):
    ds = _unique("leak-vh")
    _post_case(client, ds, "development", "Calm Source Course", "Calm Target Course")
    _post_case(client, ds, "validation", "Hidden Val Source", "Hidden Val Target", group_key="g-hidden")
    _post_case(client, ds, "heldout_test", "Hidden Held Source", "Hidden Held Target", group_key="g-hidden")

    # neither side of the validation/heldout leak is selected here
    r = _cal(client, ds, splits=["development"])
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "Group leakage detected" in detail
    assert "group g-hidden spans splits ['heldout_test', 'validation']" in detail


def test_leakage_message_deterministic_and_sorted(client):
    ds = _unique("leak-det")
    for g, tag in (("g-zulu", "Zulu"), ("g-alpha", "Alpha")):
        _post_case(client, ds, "development", f"{tag} Dev Source", f"{tag} Dev Target", group_key=g)
        _post_case(client, ds, "heldout_test", f"{tag} Held Source", f"{tag} Held Target", group_key=g)

    first = _cal(client, ds, splits=["development"])
    second = _cal(client, ds, splits=["development"])
    assert first.status_code == 400 and second.status_code == 400
    assert first.json()["detail"] == second.json()["detail"]  # deterministic
    detail = first.json()["detail"]
    assert detail.count("spans splits") == 2
    # violations are sorted by group_key: g-alpha before g-zulu
    assert detail.index("g-alpha") < detail.index("g-zulu")


def test_clean_dataset_passes_leakage_check(client):
    ds = _unique("leak-clean")
    specs = [
        ("development", "Clean Dev Source", "Clean Dev Target"),
        ("validation", "Clean Val Source", "Clean Val Target"),
        ("heldout_test", "Clean Held Source", "Clean Held Target"),
    ]
    for split, st, tt in specs:
        _post_case(client, ds, split, st, tt)

    r = _cal(client, ds)
    assert r.status_code == 201, r.text
    cfg = json.loads(r.json()["config_json"])
    assert cfg["splits_used"] == ["development", "validation"]
    assert len(cfg["selected_case_ids"]) == 2


def test_summary_ignores_identical_group_labels_across_datasets(client):
    """Leakage is per dataset; the same label elsewhere is unrelated data.

    Each dataset is internally clean — a naive global group->splits map
    would report a false leak here (g-echo spans development + validation
    only across two unrelated datasets).
    """
    ds1 = _unique("sum-x")
    ds2 = _unique("sum-y")
    _post_case(client, ds1, "development", "Sum X Dev Source", "Sum X Dev Target", group_key="g-echo")
    _post_case(client, ds2, "validation", "Sum Y Val Source", "Sum Y Val Target", group_key="g-echo")

    violations = client.get("/api/evaluation/summary").json()["leakage_violations"]
    assert not any("g-echo" in entry for entry in violations), violations


def test_summary_ignores_identical_group_labels_across_versions(client):
    """Same dataset, different versions: each version is its own population."""
    ds = _unique("sum-cv")
    _post_case(client, ds, "development", "Sum CV V1 Dev Source", "Sum CV V1 Dev Target", group_key="g-cv", version="v1")
    _post_case(client, ds, "heldout_test", "Sum CV V2 Held Source", "Sum CV V2 Held Target", group_key="g-cv", version="v2")

    violations = client.get("/api/evaluation/summary").json()["leakage_violations"]
    assert not any("g-cv" in entry for entry in violations), violations


def test_summary_reports_real_leak_scoped_to_dataset_version(client):
    ds = _unique("sum-real")
    _post_case(client, ds, "development", "Sum Real Dev Source", "Sum Real Dev Target", group_key="g-real")
    _post_case(client, ds, "heldout_test", "Sum Real Held Source", "Sum Real Held Target", group_key="g-real")

    violations = client.get("/api/evaluation/summary").json()["leakage_violations"]
    # deterministic, unambiguous: which dataset@version, which group
    assert violations == [f"{ds}@v1: g-real"]


def test_run_leakage_check_is_version_scoped(client):
    """A straddle in v2 must not poison v1's check — nor hide from v2's."""
    ds = _unique("run-cv")
    _post_case(client, ds, "development", "R V1 Dev Source", "R V1 Dev Target", group_key="g-cross", version="v1")
    _post_case(client, ds, "development", "R V2 Dev Source", "R V2 Dev Target", group_key="g-cross", version="v2")
    _post_case(client, ds, "heldout_test", "R V2 Held Source", "R V2 Held Target", group_key="g-cross", version="v2")

    v1 = client.post(
        "/api/evaluation/runs",
        json={"name": "cv v1 cal", "dataset_id": ds, "purpose": "calibration", "dataset_version": "v1"},
    )
    assert v1.status_code == 201, v1.text

    v2 = client.post(
        "/api/evaluation/runs",
        json={"name": "cv v2 cal", "dataset_id": ds, "purpose": "calibration", "dataset_version": "v2"},
    )
    assert v2.status_code == 400, v2.text
    detail = v2.json()["detail"]
    assert "Group leakage detected" in detail
    assert "group g-cross spans splits ['development', 'heldout_test']" in detail
