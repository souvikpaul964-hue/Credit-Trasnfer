"""eq5_mode is exactly strict|partial at every API boundary.

Invalid values are clear client validation errors (422) — never a silent
fallback to another mode. The same guarantee holds for the analysis-run
override, and for both paths when settings state itself is legacy/tampered:
the request is rejected instead of quietly evaluated under a different mode.
"""
from __future__ import annotations

import json
import uuid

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


def _post_case(client, dataset_id, split, st, tt):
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
            "components_json": json.dumps(FULL_COMPONENTS),
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _make_dataset(client, ds: str) -> None:
    _post_case(client, ds, "development", f"{ds} Dev Source", f"{ds} Dev Target")
    _post_case(client, ds, "validation", f"{ds} Val Source", f"{ds} Val Target")


class _TamperedMode:
    """Temporarily corrupt the stored equivalence_mode setting.

    The settings API refuses invalid values, so tampering goes straight to
    the DB to simulate legacy/desynchronized state. Restores exactly what
    was there before (row value, or absence of the row).
    """

    def __enter__(self):
        from app.database import SessionLocal
        from app.models import Setting

        self._session = SessionLocal()
        row = (
            self._session.query(Setting)
            .filter(Setting.key == "equivalence_mode")
            .first()
        )
        self._existed = row is not None
        self._prev = row.value_json if row else None
        if row:
            row.value_json = json.dumps("banana")
        else:
            self._session.add(
                Setting(key="equivalence_mode", value_json=json.dumps("banana"))
            )
        self._session.commit()
        return self

    def __exit__(self, *exc):
        from app.models import Setting

        row = (
            self._session.query(Setting)
            .filter(Setting.key == "equivalence_mode")
            .first()
        )
        if self._existed:
            assert row is not None
            row.value_json = self._prev
        elif row is not None:
            self._session.delete(row)
        self._session.commit()
        self._session.close()
        return False


def test_invalid_body_eq5_mode_is_client_error(client):
    r = client.post(
        "/api/evaluation/runs",
        json={
            "name": "bad mode probe",
            "dataset_id": "no-such-dataset",
            "purpose": "calibration",
            "eq5_mode": "lenient",
        },
    )
    assert r.status_code == 422, r.text
    assert "eq5_mode" in r.text  # pydantic loc points at the offending field
    # rejected before the endpoint ever ran: no run row, no evaluation
    names = {run["name"] for run in client.get("/api/evaluation/runs").json()}
    assert "bad mode probe" not in names


def test_eq5_mode_must_be_exact_literal(client):
    for bad in ("STRICT", "Partial", "", "strict "):
        r = client.post(
            "/api/evaluation/runs",
            json={
                "name": f"probe {bad!r}",
                "dataset_id": "no-such-dataset",
                "purpose": "calibration",
                "eq5_mode": bad,
            },
        )
        assert r.status_code == 422, f"{bad!r} must be rejected, got {r.status_code}"
        assert "eq5_mode" in r.text


def test_valid_eq5_modes_accepted_and_recorded(client):
    ds = _unique("mode-ok")
    _make_dataset(client, ds)

    strict = client.post(
        "/api/evaluation/runs",
        json={
            "name": "mode strict",
            "dataset_id": ds,
            "purpose": "calibration",
            "eq5_mode": "strict",
        },
    )
    assert strict.status_code == 201, strict.text
    partial = client.post(
        "/api/evaluation/runs",
        json={
            "name": "mode partial",
            "dataset_id": ds,
            "purpose": "calibration",
            "eq5_mode": "partial",
        },
    )
    assert partial.status_code == 201, partial.text

    got_strict = client.get(f"/api/evaluation/runs/{strict.json()['id']}").json()
    got_partial = client.get(f"/api/evaluation/runs/{partial.json()['id']}").json()
    assert got_strict["config"]["eq5_mode"] == "strict"
    assert got_partial["config"]["eq5_mode"] == "partial"


def test_tampered_settings_fallback_is_rejected_not_silent(client):
    """Without the guard, a garbage settings value would silently run strict."""
    ds = _unique("mode-tamper")
    _make_dataset(client, ds)

    with _TamperedMode():
        r = client.post(
            "/api/evaluation/runs",
            json={"name": "tampered mode", "dataset_id": ds, "purpose": "calibration"},
        )
        assert r.status_code == 422, r.text
        assert "must be 'strict' or 'partial'" in r.json()["detail"]
        # no run was created under a fallback mode
        names = {run["name"] for run in client.get("/api/evaluation/runs").json()}
        assert "tampered mode" not in names

    # settings restored -> the identical request now succeeds
    ok = client.post(
        "/api/evaluation/runs",
        json={"name": "restored mode", "dataset_id": ds, "purpose": "calibration"},
    )
    assert ok.status_code == 201, ok.text


def test_analysis_run_eq5_mode_rejected_by_schema(client):
    cases = client.get("/api/students").json()
    assert cases, "seeded cases required"
    r = client.post(
        "/api/analysis/run",
        json={"case_id": cases[0]["id"], "eq5_mode": "lenient"},
    )
    assert r.status_code == 422, r.text
    assert "eq5_mode" in r.text


def test_analysis_tampered_settings_fallback_rejected(client):
    """The analysis path raises a clear error instead of a silent mode swap."""
    cases = client.get("/api/students").json()
    assert cases, "seeded cases required"
    with _TamperedMode():
        r = client.post(
            "/api/analysis/run",
            json={"case_id": cases[0]["id"]},
        )
        assert r.status_code == 400, r.text
        assert "must be 'strict' or 'partial'" in r.json()["detail"]
        assert "No fallback mode is applied" in r.json()["detail"]
