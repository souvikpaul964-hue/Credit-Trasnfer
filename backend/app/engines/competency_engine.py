"""Competency gap engine (Equation 6) and priority (Equation 7 helpers)."""
from __future__ import annotations

from typing import Any, Optional

from app.engines.equations import competency_gap, recovery_priority


def compute_gap_row(
    competency: dict[str, Any],
    requirement: dict[str, Any],
    demonstrated_level: Optional[float],
    evidence_source: Optional[str] = None,
    potential_signal: bool = False,
    scale_max: float = 4.0,
) -> dict[str, Any]:
    """Build one competency-gap row with status distinction.

    Levels are validated against the configured proficiency scale
    [0, scale_max] (prototype default 0-4). A confirmed gap with a zero
    recovery-priority score (e.g. criticality=1 or urgency=1) is still a
    real gap: it remains visible for recovery planning and authorised
    review — zero priority never removes a gap.
    """
    required = requirement.get("required_level")
    result = competency_gap(required, demonstrated_level, scale_max=scale_max)
    criticality = int(requirement.get("criticality") or 3)
    urgency = int(requirement.get("urgency") or 3)

    if demonstrated_level is None:
        gap_status = "potential_gap" if potential_signal else "unassessed"
        priority = None
        if potential_signal and result.inputs.get("normalized_severity") is None:
            # potential gaps have no numeric severity; priority blocked (not zero)
            priority_result = None
        else:
            priority_result = None
    elif result.status.value == "insufficient_evidence":
        gap_status = "insufficient_evidence"
        priority_result = None
    else:
        gap_status = result.inputs.get("gap_status", "assessed_gap")
        sev = result.inputs.get("normalized_severity")
        priority_result = recovery_priority(sev, criticality, urgency)

    return {
        "competency_id": competency.get("id"),
        "competency_code": competency.get("code"),
        "competency_name": competency.get("name"),
        "subject_area": competency.get("subject_area"),
        "required_level": required,
        "demonstrated_level": demonstrated_level,
        "gap_status": gap_status,
        "raw_gap": result.value if result.status.value == "ok" else None,
        "normalized_severity": result.inputs.get("normalized_severity"),
        "criticality": criticality,
        "urgency": urgency,
        "priority_score": priority_result.value if priority_result and priority_result.status.value == "ok" else None,
        "priority_detail": priority_result.to_dict() if priority_result else None,
        "equation6": result.to_dict(),
        "evidence_source": evidence_source,
    }


def latest_demonstrated_level(assessments: list[dict[str, Any]], competency_id: int) -> tuple[Optional[float], Optional[str]]:
    """Most recent VALIDATED assessment of a competency.

    D6: only an assessment whose ``validation_outcome`` is ``"sufficient"``
    demonstrates proficiency. A pending or insufficient assessment carries no
    usable demonstration, so it never supplies a demonstrated level and can
    never erase a recovery gap. When every assessment of the competency is
    unvalidated the level stays ``None`` (unassessed — never invented) and the
    returned note records why.
    """
    rows = [
        a
        for a in assessments
        if a.get("competency_id") == competency_id and a.get("demonstrated_proficiency") is not None
    ]
    if not rows:
        return None, None

    def _key(a: dict[str, Any]) -> str:
        return str(a.get("assessment_date") or "")

    validated = [
        a for a in rows if (a.get("validation_outcome") or "pending") == "sufficient"
    ]
    if not validated:
        last = sorted(rows, key=_key)[-1]
        outcome = last.get("validation_outcome") or "pending"
        return None, (
            "assessment recorded but validation_outcome="
            f"{outcome}; not counted as demonstrated proficiency"
        )
    validated.sort(key=_key)
    last = validated[-1]
    return last.get("demonstrated_proficiency"), last.get("evidence_notes") or last.get("assessment_type")
