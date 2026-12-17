"""Deterministic recovery-plan generation from competency gaps + local catalogue."""
from __future__ import annotations

from typing import Any, Optional


ACTIVITY_PREFERENCE = {
    "assessed_gap": ["bridge_module", "lab", "practical", "programming", "project", "assessment", "reading"],
    "potential_gap": ["reading", "assessment", "review"],
    "unassessed": ["assessment", "review"],
    "no_gap_assessed": [],
    "insufficient_evidence": ["review"],
}


def _codes(resource: dict[str, Any]) -> set[str]:
    raw = resource.get("competency_codes") or ""
    return {c.strip().upper() for c in raw.split(",") if c.strip()}


def select_items(
    gaps: list[dict[str, Any]],
    resources: list[dict[str, Any]],
    max_items: int = 12,
    *,
    allow_unmatched_fallback: bool = False,
) -> list[dict[str, Any]]:
    """Map gaps to catalogue resources; explain every selection.

    Production callers keep ``allow_unmatched_fallback=False`` so a resource
    for a different competency can never be attached to a gap. The explicit
    opt-in is retained only for isolated illustrative/demo workflows.
    """
    items: list[dict[str, Any]] = []
    for g in sorted(
        gaps,
        key=lambda x: (
            x.get("priority_score") is None,
            -(x.get("priority_score") or 0.0),
            -(x.get("normalized_severity") or 0.0),
        ),
    ):
        status = g.get("gap_status")
        if status == "no_gap_assessed":
            continue
        code = (g.get("competency_code") or "").upper()
        prefs = ACTIVITY_PREFERENCE.get(status, ["review"])
        match = next((r for r in resources if code and code in _codes(r)), None)
        # Prefer resource whose activity_type is in preference order
        candidates = [match] if match else []
        if allow_unmatched_fallback:
            candidates += [
                r
                for r in resources
                if r.get("activity_type") in prefs and r not in candidates
            ]
        chosen = None
        for pref in prefs:
            for r in candidates:
                if r.get("activity_type") == pref:
                    chosen = r
                    break
            if chosen:
                break
        if chosen is None:
            name = g.get("competency_name") or g.get("competency_code")
            if status == "unassessed":
                # An UNASSESSED competency has no demonstrated proficiency, so
                # no gap magnitude exists: the first required step is a
                # DIAGNOSTIC ASSESSMENT that establishes the demonstrated
                # level — not a remediation claim and never proof of competence.
                items.append(
                    {
                        "competency_id": g.get("competency_id"),
                        "competency_code": g.get("competency_code"),
                        "gap_id": g.get("id"),
                        "resource_id": None,
                        "activity_type": "assessment",
                        "title": f"Diagnostic assessment for {name}",
                        "rationale": (
                            f"Competency {g.get('competency_code')} is UNASSESSED: "
                            "no demonstrated proficiency is recorded, so no gap "
                            "magnitude can be computed. This activity establishes "
                            "the demonstrated level through authorised assessment; "
                            "it is NOT a remediation claim and never counts as "
                            "competence until the assessment result is validated."
                        ),
                        "estimated_hours": None,
                        "learning_objective": None,
                        "validation_method": "Authorised assessment result recorded and validated",
                        "prerequisites": None,
                        "priority_score": g.get("priority_score"),
                    }
                )
            else:
                items.append(
                    {
                        "competency_id": g.get("competency_id"),
                        "competency_code": g.get("competency_code"),
                        "gap_id": g.get("id"),
                        "resource_id": None,
                        "activity_type": "review",
                        "title": f"Faculty review for {name}",
                        "rationale": (
                            f"No catalogue resource matched competency {g.get('competency_code')} "
                            f"for status '{status}'; human review required."
                        ),
                        "estimated_hours": None,
                        "learning_objective": None,
                        "validation_method": "Academic reviewer decision",
                        "prerequisites": None,
                        "priority_score": g.get("priority_score"),
                    }
                )
            continue
        why = (
            f"Gap status '{status}' (priority={g.get('priority_score')}, "
            f"severity={g.get('normalized_severity')}); catalogue resource "
            f"{chosen.get('code')} selected as {chosen.get('activity_type')} for "
            f"competency {code}. Completing this activity is NOT proof of competence "
            "until assessment validation is recorded."
        )
        if g.get("priority_score") == 0 and status != "no_gap_assessed":
            why += (
                " Note: recovery priority is 0 (a confirmed gap with a zero "
                "multiplicative priority factor); the gap remains visible for "
                "recovery planning and authorised review — zero priority never "
                "removes a gap."
            )
        items.append(
            {
                "competency_id": g.get("competency_id"),
                "competency_code": g.get("competency_code"),
                "gap_id": g.get("id"),
                "resource_id": chosen.get("id"),
                "activity_type": chosen.get("activity_type"),
                "title": chosen.get("title"),
                "rationale": why,
                "estimated_hours": chosen.get("estimated_hours"),
                "learning_objective": chosen.get("learning_objective"),
                "validation_method": chosen.get("validation_method"),
                "prerequisites": chosen.get("prerequisites"),
                "priority_score": g.get("priority_score"),
            }
        )
        if len(items) >= max_items:
            break
    return items


def plan_summary(items: list[dict[str, Any]], gaps: list[dict[str, Any]]) -> str:
    assessed = sum(1 for g in gaps if g.get("gap_status") == "assessed_gap")
    unassessed = sum(1 for g in gaps if g.get("gap_status") in ("unassessed", "potential_gap"))
    return (
        f"Generated {len(items)} recovery item(s) for {assessed} assessed gap(s) "
        f"and {unassessed} unassessed/potential gap(s). "
        "Recommendations are decision-support only; competence requires authorised assessment."
    )
