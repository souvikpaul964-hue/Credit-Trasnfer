"""Workload normalisation engine (Equation 1).

Does not assume a universal credit-to-hour conversion; workloads are taken as
stored per institution. Missing/invalid data => insufficient_evidence.
"""
from __future__ import annotations

from typing import Any, Optional

from app.engines.equations import workload_compatibility


def extract_workload(version_row: dict[str, Any]) -> tuple[Optional[float], list[str]]:
    """Prefer explicit components sum when total missing; else use total."""
    notes: list[str] = []
    total = version_row.get("total_workload_hours")
    if total is not None:
        try:
            return float(total), [f"Using stored total_workload_hours = {total}"]
        except (TypeError, ValueError):
            notes.append("total_workload_hours not numeric.")
    parts = []
    for key in (
        "lecture_hours",
        "tutorial_hours",
        "lab_hours",
        "practical_project_hours",
        "independent_learning_hours",
    ):
        v = version_row.get(key)
        if v is not None:
            try:
                parts.append(float(v))
            except (TypeError, ValueError):
                notes.append(f"{key} not numeric.")
    if parts:
        s = sum(parts)
        notes.append(f"Total derived from components: {' + '.join(str(p) for p in parts)} = {s}")
        return s, notes
    return None, notes + ["No workload hours available."]


def compute_workload_compatibility(
    source_version: dict[str, Any], target_version: dict[str, Any]
) -> dict[str, Any]:
    ws, notes_s = extract_workload(source_version)
    wt, notes_t = extract_workload(target_version)
    result = workload_compatibility(ws, wt)
    d = result.to_dict()
    d["source_workload"] = ws
    d["target_workload"] = wt
    d["workload_notes"] = notes_s + notes_t
    d["credit_note"] = (
        "Credit values from different institutions are not assumed interchangeable; "
        "workload compatibility is an analytical signal only."
    )
    return d
