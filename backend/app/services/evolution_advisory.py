"""Student-friendly advisory summaries from curriculum evolution evidence.

Phase 4: extracts concise, non-decision summaries from AnalysisPair.evolution_json
for the Student Result eligibility payload. No semantic computation; purely
reformatting of already-computed evidence.
"""
from __future__ import annotations

import json
from typing import Any, Optional


_AUTHORITY_LABELS = {
    "university_provided": "University-provided",
    "reconstructed_provisional": "Reconstructed (provisional)",
    "unknown": "Unknown authority",
}


def _authority_label(raw: Optional[str]) -> str:
    if not raw:
        return "Unknown authority"
    return _AUTHORITY_LABELS.get(raw, "Unknown authority")


def _summarize_topics(evo: dict[str, Any]) -> str:
    topics = evo.get("topics", {})
    added = len(topics.get("added", []))
    removed = len(topics.get("removed", []))
    equiv = len(topics.get("potentially_equivalent", []))
    parts = []
    if added:
        parts.append(f"{added} topic(s) added")
    if removed:
        parts.append(f"{removed} topic(s) removed")
    if equiv:
        parts.append(f"{equiv} potentially equivalent")
    return "; ".join(parts) if parts else "No topic changes detected"


def _summarize_outcomes(evo: dict[str, Any]) -> str:
    outcomes = evo.get("outcomes", {})
    modified = len(outcomes.get("modified", []))
    added = len(outcomes.get("added", []))
    removed = len(outcomes.get("removed", []))
    equiv = len(outcomes.get("potentially_equivalent", []))
    review = len(outcomes.get("requires_faculty_review", []))
    parts = []
    if modified:
        parts.append(f"{modified} outcome(s) modified")
    if added:
        parts.append(f"{added} outcome(s) added")
    if removed:
        parts.append(f"{removed} outcome(s) removed")
    if equiv:
        parts.append(f"{equiv} potentially equivalent")
    if review:
        parts.append(f"{review} require faculty review")
    return "; ".join(parts) if parts else "No outcome changes detected"


def _summarize_prerequisites(evo: dict[str, Any]) -> str:
    pre = evo.get("prerequisites", {})
    note = pre.get("note")
    if note:
        return note
    added = pre.get("added") or []
    removed = pre.get("removed") or []
    parts = []
    if added:
        parts.append(f"Prerequisites added: {', '.join(added)}")
    if removed:
        parts.append(f"Prerequisites removed: {', '.join(removed)}")
    return "; ".join(parts) if parts else "No prerequisite changes"


def _summarize_cognitive(evo: dict[str, Any]) -> str:
    cog = evo.get("cognitive") or {}
    counts = cog.get("counts") or {}
    parts = []
    for key, label in (("increased", "increased"), ("decreased", "decreased"), ("unchanged", "unchanged"), ("unavailable", "unavailable")):
        n = counts.get(key) or 0
        if n:
            parts.append(f"{n} cognitive ({label})")
    return "; ".join(parts) if parts else "Cognitive evolution unavailable"


def _summarize_workload_practical_assessment(evo: dict[str, Any]) -> str:
    parts = []
    workload = evo.get("workload", {})
    if workload.get("changed"):
        src = workload.get("source")
        tgt = workload.get("target")
        if src is not None and tgt is not None:
            parts.append(f"Workload: {src}h → {tgt}h")
    if evo.get("practical_components_changed"):
        parts.append("Practical components changed")
    if evo.get("assessment_description_changed"):
        parts.append("Assessment description changed")
    return "; ".join(parts) if parts else "No workload/practical/assessment changes"


def _extract_provenance(payload: dict[str, Any], evo: dict[str, Any], side: str) -> dict[str, Any]:
    """Extract provenance info for source or target side from top-level payload."""
    side_data = payload.get(side, {})
    return {
        "authority": _authority_label(side_data.get("authority_class")),
        "source_document": side_data.get("source_document"),
        "source_page": side_data.get("source_page"),
        "curriculum_version_id": side_data.get("curriculum_version_id"),
    }


def build_evolution_advisory(evolution_json: Optional[str]) -> dict[str, Any]:
    """Transform full evolution_json into student-facing advisory payload.

    Returns a dict with keys:
      - available: bool
      - skipped_reason: str | None
      - curriculum_changes: str (concise summary)
      - potential_learning_requirements: str (what a student might need to cover)
      - provenance: {source: {...}, target: {...}}
      - detail_available: bool (whether expandable detail exists)
    """
    if not evolution_json:
        return {
            "available": False,
            "skipped_reason": "No evolution evidence for this pair (same curriculum version).",
            "curriculum_changes": "",
            "potential_learning_requirements": "",
            "provenance": {"source": {}, "target": {}},
            "detail_available": False,
        }

    try:
        payload = json.loads(evolution_json)
    except json.JSONDecodeError:
        return {
            "available": False,
            "skipped_reason": "Evolution evidence could not be parsed.",
            "curriculum_changes": "",
            "potential_learning_requirements": "",
            "provenance": {"source": {}, "target": {}},
            "detail_available": False,
        }

    # The stored payload nests the engine output under "evolution" key.
    # Unwrap it for summarizers, but keep provenance/fingerprint at top level.
    evo = payload.get("evolution", payload)
    skipped = evo.get("skipped_reason")
    if skipped:
        reason_map = {
            "no_offering_linkage": "Evolution evidence not available: missing curriculum offering linkage.",
            "cross_university": "Evolution evidence not available: cross-university comparison not supported.",
            "insufficient_data": "Evolution evidence not available: insufficient syllabus data.",
            "aggregate_source": "Evolution evidence not available: restructured course group comparison.",
            "computation_error": f"Evolution evidence unavailable: {evo.get('detail', 'computation error')}",
        }
        return {
            "available": False,
            "skipped_reason": reason_map.get(skipped, f"Evolution evidence not available: {skipped}"),
            "curriculum_changes": "",
            "potential_learning_requirements": "",
            "provenance": {"source": {}, "target": {}},
            "detail_available": False,
        }

    # Full evidence available — build advisory summaries
    curriculum_changes = (
        _summarize_topics(evo) + " | " + _summarize_outcomes(evo)
    )
    preq_summary = _summarize_prerequisites(evo)
    workload_summary = _summarize_workload_practical_assessment(evo)
    if preq_summary != "No prerequisite changes":
        curriculum_changes += " | " + preq_summary
    if workload_summary != "No workload/practical/assessment changes":
        curriculum_changes += " | " + workload_summary
    cog_summary = _summarize_cognitive(evo)
    if cog_summary != "Cognitive evolution unavailable":
        curriculum_changes += " | " + cog_summary

    # Potential learning requirements: derived from added/modified outcomes and topics
    outcomes = evo.get("outcomes", {})
    topics = evo.get("topics", {})
    learning_parts = []
    if topics.get("added"):
        learning_parts.append(f"New topics to cover: {', '.join(topics['added'])}")
    if outcomes.get("added"):
        learning_parts.append(f"New learning outcomes: {', '.join(outcomes['added'])}")
    if outcomes.get("modified"):
        codes = [m["code"] for m in outcomes["modified"]]
        learning_parts.append(f"Modified outcomes: {', '.join(codes)}")
    if outcomes.get("requires_faculty_review"):
        learning_parts.append(
            f"Outcomes requiring faculty clarification: {', '.join(outcomes['requires_faculty_review'])}"
        )
    if evo.get("prerequisites", {}).get("added"):
        learning_parts.append(
            f"New prerequisites: {', '.join(evo['prerequisites']['added'])}"
        )
    potential_learning = "; ".join(learning_parts) if learning_parts else "No additional learning requirements identified from curriculum changes."

    return {
        "available": True,
        "skipped_reason": None,
        "curriculum_changes": curriculum_changes,
        "potential_learning_requirements": potential_learning,
        "provenance": {
            "source": _extract_provenance(payload, evo, "source"),
            "target": _extract_provenance(payload, evo, "target"),
        },
        "detail_available": True,
        "semantic_method": payload.get("semantic_method") or evo.get("semantic_method"),
        "evidence_fingerprint": payload.get("evidence_fingerprint") or evo.get("evidence_fingerprint"),
        "cognitive": evo.get("cognitive"),
    }


def build_preliminary_evolution_advisory(payload: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Advisory from an ephemeral (non-persisted) evolution payload.

    Used only by the explicit pre-submission detailed comparison. The
    payload is computed by the canonical ``_compute_evolution_evidence``
    helper and formatted here; nothing is persisted, so it can never
    become a privileged analysis, verified gap, or official recognition.
    """
    if payload is None:
        return build_evolution_advisory(None)
    out = build_evolution_advisory(json.dumps(payload))
    out["preliminary"] = True
    out["persisted"] = False
    return out


def evolution_context_for_pair(evolution_json: Optional[str]) -> Optional[dict[str, Any]]:
    """Compact advisory context for competency/recovery consumers.

    Read-only reformatting of stored pair evidence. Callers must not use
    this to create gaps, obligations, or scores — it is context only.
    """
    advisory = build_evolution_advisory(evolution_json)
    if not advisory.get("available"):
        return None
    return {
        "advisory_only": True,
        "curriculum_changes": advisory.get("curriculum_changes", ""),
        "cognitive": advisory.get("cognitive"),
        "provenance": advisory.get("provenance"),
        "evidence_fingerprint": advisory.get("evidence_fingerprint"),
        "semantic_method": advisory.get("semantic_method"),
    }


def build_case_evolution_advisory(analyses: list[Any]) -> dict[str, Any]:
    """Build evolution_advisory payload for a case's eligibility summary.

    Iterates the case's latest valid (non-stale) analysis and aggregates
    pair-level advisories. Returns a structure suitable for the eligibility
    endpoint response.
    """
    if not analyses:
        return {"status": "no_analysis", "pairs": []}

    # Use the latest non-stale analysis
    valid_analyses = [a for a in analyses if not getattr(a, "stale", False)]
    if not valid_analyses:
        return {"status": "stale", "pairs": []}

    analysis = valid_analyses[-1]  # latest
    pairs_out = []
    for pair in getattr(analysis, "pairs", []) or []:
        evo_json = getattr(pair, "evolution_json", None)
        advisory = build_evolution_advisory(evo_json)
        pairs_out.append({
            "pair_id": pair.id,
            "source_code": pair.source_code,
            "source_title": pair.source_title,
            "target_code": pair.target_code,
            "target_title": pair.target_title,
            "advisory": advisory,
        })

    return {
        "status": "available",
        "analysis_id": analysis.id,
        "pairs": pairs_out,
    }