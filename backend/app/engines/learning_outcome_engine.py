"""Learning-outcome mapping and Equations 3-4 (+ cognitive pairs for Eq. 5)."""
from __future__ import annotations

from typing import Any, Optional

from app.engines.equations import (
    cognitive_compatibility,
    learning_gap,
    weighted_coverage,
)
from app.engines.semantic_engine import compare_texts

DEFAULT_IMPORTANCE_WEIGHT = 1.0
"""Documented default applied only when an importance weight is absent (None).

A supplied weight — including zero, negative, or non-numeric values — is never
replaced with this default; it is passed through and rejected by Equation 3.
"""


def resolve_importance_weight(raw: Any, outcome_id: Any) -> tuple[Optional[float], Optional[str]]:
    """Return (weight_for_eq3, default_applied_note).

    None -> documented default 1.0 with a disclosure note.
    Any supplied value (0, negative, non-numeric) -> passed through untouched
    so Equation 3 can reject it explicitly.
    """
    if raw is None:
        return DEFAULT_IMPORTANCE_WEIGHT, (
            f"Outcome {outcome_id}: importance weight missing; documented default "
            f"{DEFAULT_IMPORTANCE_WEIGHT} applied."
        )
    return raw, None


def match_outcomes(
    source_outcomes: list[dict[str, Any]],
    target_outcomes: list[dict[str, Any]],
    coverage_threshold: float,
) -> list[dict[str, Any]]:
    """Auto-match each target outcome to best source outcome (semantic/lexical).

    When no comparable source outcome exists (empty source list, or every
    comparison failed), the mapping is UNRESOLVED (auto_covered=None) — it is
    never silently recorded as not covered. Only an adequate comparison whose
    score failed the documented threshold yields auto_covered=False.
    """
    mappings: list[dict[str, Any]] = []
    for t in target_outcomes:
        best_score = -1.0
        best_src: Optional[dict[str, Any]] = None
        best_detail: dict[str, Any] = {}
        for s in source_outcomes:
            detail = compare_texts(s.get("description"), t.get("description"))
            if detail.get("status") != "ok":
                continue
            score = float(detail.get("bounded_score") or 0.0)
            if score > best_score:
                best_score = score
                best_src = s
                best_detail = detail
        if best_src is None:
            mappings.append(
                {
                    "target_outcome": t,
                    "source_outcome_id": None,
                    "similarity": None,
                    "method": None,
                    "auto_covered": None,
                    "resolution": "unresolved_no_source_evidence",
                    "evidence": (
                        "Unresolved: no comparable source outcome evidence "
                        "(source outcome list empty or no valid comparison). "
                        "Not counted as covered or not covered."
                    ),
                }
            )
            continue
        covered = best_score >= coverage_threshold
        mappings.append(
            {
                "target_outcome": t,
                "source_outcome_id": best_src.get("id"),
                "similarity": round(best_score, 6),
                "method": best_detail.get("method"),
                "auto_covered": covered,
                "resolution": "auto_threshold",
                "evidence": (
                    f"Best match to {best_src.get('outcome_code')} "
                    f"(score={best_score:.4f}, threshold={coverage_threshold}, "
                    f"method={best_detail.get('method')})"
                ),
            }
        )
    return mappings


def resolve_binary_flag(
    auto_covered: Optional[bool],
    reviewer_covered: Optional[bool],
    partial_support: Optional[float],
    partial_policy: str,
) -> tuple[Optional[bool], str]:
    """Reviewer override > partial policy extension > auto threshold result.

    auto_covered=None means the automatic evidence is unresolved; without a
    reviewer decision or a partial-policy resolution the result stays None.
    """
    if reviewer_covered is not None:
        return reviewer_covered, "reviewer_decision"
    if partial_support is not None and partial_policy != "treat_as_not_covered":
        if partial_policy == "treat_as_covered":
            return True, "partial_extension_treated_as_covered"
        if partial_policy == "require_review":
            return None, "partial_extension_requires_review"
    if auto_covered is None:
        return None, "unresolved_no_source_evidence"
    return auto_covered, "auto_threshold"


def compute_coverage_from_mappings(
    mappings: list[dict[str, Any]],
    partial_policy: str = "treat_as_not_covered",
) -> dict[str, Any]:
    """Equations 3 & 4 from stored mappings (each with covered_flag resolution).

    Any unresolved mapping (covered_flag=None) makes Equation 3 return
    insufficient_evidence. Importance weights are resolved explicitly:
    missing -> documented default 1.0 (disclosed); supplied zero/negative/
    non-numeric weights are passed to Equation 3, which rejects them.
    """
    outcome_rows = []
    drivers = []
    default_weight_notes = []
    unresolved_ids = []
    for m in mappings:
        flag = m.get("covered_flag")
        if flag is None:
            unresolved_ids.append(m.get("target_outcome_id"))
            continue
        weight, note = resolve_importance_weight(
            m.get("importance_weight"), m.get("target_outcome_id")
        )
        if note:
            default_weight_notes.append(note)
        outcome_rows.append(
            {
                "id": m.get("target_outcome_id"),
                "weight": weight,
                "covered": flag if isinstance(flag, bool) else None,
            }
        )
        if flag is False:
            drivers.append(
                {
                    "target_outcome_id": m.get("target_outcome_id"),
                    "similarity": m.get("similarity"),
                    "coverage_status": m.get("coverage_status"),
                }
            )
    if unresolved_ids:
        return {
            "status": "insufficient_evidence",
            "equation3": None,
            "equation4": None,
            "unresolved_outcome_ids": unresolved_ids,
            "explanation": (
                "One or more outcomes lack a resolved binary covered/not-covered "
                "status (set coverage threshold result or reviewer decision). "
                "Unresolved mappings are never treated as not covered."
            ),
        }
    cov = weighted_coverage(outcome_rows)
    gap = learning_gap(cov.value) if cov.status.value == "ok" else None
    out: dict[str, Any] = {
        "status": cov.status.value,
        "equation3": cov.to_dict(),
        "equation4": gap.to_dict() if gap else None,
        "uncovered_drivers": drivers,
        "partial_policy": partial_policy,
    }
    if default_weight_notes:
        out["default_weight_notes"] = default_weight_notes
    return out


def cognitive_from_outcomes(
    source_outcomes: list[dict[str, Any]],
    mappings: list[dict[str, Any]],
) -> dict[str, Any]:
    """Bloom pair compatibility over matched target outcomes.

    Every mapping contributes one pair attempt: missing source outcome or
    missing/invalid Bloom data on either side is recorded as a skipped pair
    (never silently dropped), so incompleteness is explicit.
    """
    src_by_id = {s.get("id"): s for s in source_outcomes}
    pairs: list[tuple[Any, Any]] = []
    for m in mappings:
        s = src_by_id.get(m.get("source_outcome_id"))
        t = m.get("target_outcome") or {}
        sb = s.get("bloom_level") if s else None
        tb = t.get("bloom_level")
        pairs.append((sb, tb))
    r = cognitive_compatibility(pairs)
    return r.to_dict()
