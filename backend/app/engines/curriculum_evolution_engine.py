"""Curriculum evolution: compare two versions of a course."""
from __future__ import annotations

from typing import Any

from app.engines.semantic_engine import compare_texts, compare_texts_batch
from app.engines.equivalence_engine import parse_prereq_codes


def _norm_set(items: list[str]) -> set[str]:
    return {i.strip().lower() for i in items if i and i.strip()}


def _valid_bloom(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= float(v) <= 5


def compare_versions(
    source: dict[str, Any],
    target: dict[str, Any],
    source_outcomes: list[dict[str, Any]],
    target_outcomes: list[dict[str, Any]],
    synonym_threshold: float = 0.75,
) -> dict[str, Any]:
    """Diff curriculum versions across topics, outcomes, preqs, workload, etc.

    Phase 4: uses compare_texts_batch for topic equivalence and outcome
    description similarity to avoid per-item model loads. Output shape
    unchanged; existing callers unaffected.
    """
    src_topics = [t.strip() for t in (source.get("syllabus_text") or "").split(",") if t.strip()]
    tgt_topics = [t.strip() for t in (target.get("syllabus_text") or "").split(",") if t.strip()]
    if len(src_topics) <= 1 and source.get("syllabus_text") and "\n" in (source.get("syllabus_text") or ""):
        src_topics = [t.strip() for t in source["syllabus_text"].splitlines() if t.strip()]
    if len(tgt_topics) <= 1 and target.get("syllabus_text") and "\n" in (target.get("syllabus_text") or ""):
        tgt_topics = [t.strip() for t in target["syllabus_text"].splitlines() if t.strip()]

    src_set, tgt_set = _norm_set(src_topics), _norm_set(tgt_topics)
    unchanged = sorted(src_set & tgt_set)
    removed = sorted(src_set - tgt_set)
    added = sorted(tgt_set - src_set)

    # --- Batched topic equivalence (Phase 4) ---
    # Collect all (removed, added) pairs, batch-compare, then filter by threshold.
    equivalent_pairs = []
    if removed and added:
        topic_pairs = [(a, b) for a in removed for b in added]
        batch_results = compare_texts_batch(topic_pairs)
        # Map results back to (a, b) pairs
        result_map = {topic_pairs[i]: batch_results[i] for i in range(len(topic_pairs))}
        for a in list(removed):
            best, best_score = None, 0.0
            for b in added:
                d = result_map.get((a, b))
                if d and d.get("status") == "ok" and (d.get("bounded_score") or 0) > best_score:
                    best, best_score = b, float(d.get("bounded_score") or 0)
            if best and best_score >= synonym_threshold:
                equivalent_pairs.append({"source": a, "target": best, "score": best_score})
                removed.remove(a)
                added.remove(best)

    # --- Batched outcome description similarity (Phase 4) ---
    src_o = {str(o.get("outcome_code")): o for o in source_outcomes}
    tgt_o = {str(o.get("outcome_code")): o for o in target_outcomes}
    o_unchanged, o_modified, o_added, o_removed, o_equiv, o_review = [], [], [], [], [], []

    # Collect outcome pairs that need semantic comparison (same code, different description)
    outcome_pairs = []
    outcome_pair_codes = []  # parallel list of (code, src_outcome, tgt_outcome)
    for code, s in src_o.items():
        if code not in tgt_o:
            o_removed.append(code)
            continue
        t = tgt_o[code]
        if (s.get("description") or "").strip() == (t.get("description") or "").strip():
            o_unchanged.append(code)
            continue
        outcome_pairs.append((s.get("description"), t.get("description")))
        outcome_pair_codes.append((code, s, t))

    # Batch compare all outcome description pairs at once
    outcome_batch_results = compare_texts_batch(outcome_pairs) if outcome_pairs else []

    for i, (code, s, t) in enumerate(outcome_pair_codes):
        d = outcome_batch_results[i]
        score = float(d.get("bounded_score") or 0) if d and d.get("status") == "ok" else None
        if score is not None and score >= synonym_threshold:
            o_equiv.append({"code": code, "score": score})
        elif score is not None and score >= 0.4:
            o_modified.append({"code": code, "score": score})
        else:
            o_modified.append({"code": code, "score": score})
            o_review.append(code)

    for code in tgt_o:
        if code not in src_o:
            o_added.append(code)

    # --- Cognitive evolution (Phase 4 final gate): reuse canonical engine ---
    # Pairs are outcomes present under the same code on both sides. Direction
    # is purely comparative on stored Bloom levels; missing/invalid levels
    # are "unavailable", never invented. Aggregate compatibility reuses
    # equations.cognitive_compatibility (Eq.5 S_cog operationalisation).
    from app.engines.equations import cognitive_compatibility

    cog_pairs: list[tuple[Any, Any]] = []
    cog_per: list[dict[str, Any]] = []
    for code, s in src_o.items():
        if code not in tgt_o:
            continue
        t = tgt_o[code]
        sb, tb = s.get("bloom_level"), t.get("bloom_level")
        cog_pairs.append((sb, tb))
        if sb is None or tb is None or not _valid_bloom(sb) or not _valid_bloom(tb):
            direction, score = "unavailable", None
        elif float(tb) > float(sb):
            direction = "increased"
            score = round(1.0 - abs(float(sb) - float(tb)) / 5.0, 6)
        elif float(tb) < float(sb):
            direction = "decreased"
            score = round(1.0 - abs(float(sb) - float(tb)) / 5.0, 6)
        else:
            direction = "unchanged"
            score = 1.0
        cog_per.append({
            "code": code,
            "source_bloom_level": sb,
            "target_bloom_level": tb,
            "direction": direction,
            "score": score,
        })
    _cog_res = cognitive_compatibility(cog_pairs) if cog_pairs else None
    cognitive = {
        "status": _cog_res.status.value if _cog_res else "insufficient_evidence",
        "value": _cog_res.value if _cog_res else None,
        "n_pairs": len(cog_pairs),
        "n_valid": (_cog_res.inputs or {}).get("n_valid") if _cog_res else 0,
        "skipped": (_cog_res.inputs or {}).get("skipped") if _cog_res else len(cog_pairs),
        "per_outcome": cog_per,
        "counts": {
            "unchanged": sum(1 for c in cog_per if c["direction"] == "unchanged"),
            "increased": sum(1 for c in cog_per if c["direction"] == "increased"),
            "decreased": sum(1 for c in cog_per if c["direction"] == "decreased"),
            "unavailable": sum(1 for c in cog_per if c["direction"] == "unavailable"),
        },
        "explanation": (
            _cog_res.explanation if _cog_res else
            "No comparable outcome pairs — cognitive evolution unavailable."
        ),
        "disclaimer": (
            "Cognitive direction compares stored Bloom levels for matched "
            "outcomes only; missing levels stay unavailable and are never "
            "inferred here."
        ),
    }

    src_pre_status = source.get("prerequisite_status") or "unknown"
    tgt_pre_status = target.get("prerequisite_status") or "unknown"
    preq_s = (
        set(parse_prereq_codes(source.get("prerequisites_text")))
        if src_pre_status == "listed"
        else set()
    )
    preq_t = (
        set(parse_prereq_codes(target.get("prerequisites_text")))
        if tgt_pre_status == "listed"
        else set()
    )

    work_s, work_t = source.get("total_workload_hours"), target.get("total_workload_hours")
    workload_changed = None
    if work_s is not None and work_t is not None:
        workload_changed = abs(float(work_s) - float(work_t)) > 1e-9

    practical_changed = (source.get("practical_components") or "") != (target.get("practical_components") or "")
    assessment_changed = (source.get("assessment_description") or "") != (target.get("assessment_description") or "")

    return {
        "source_version": source.get("version_label"),
        "target_version": target.get("version_label"),
        "topics": {
            "unchanged": unchanged,
            "added": added,
            "removed": removed,
            "potentially_equivalent": equivalent_pairs,
        },
        "outcomes": {
            "unchanged": o_unchanged,
            "modified": o_modified,
            "added": o_added,
            "removed": o_removed,
            "potentially_equivalent": o_equiv,
            "requires_faculty_review": o_review,
        },
        "prerequisites": {
            "source_status": src_pre_status,
            "target_status": tgt_pre_status,
            "added": sorted(preq_t - preq_s) if (src_pre_status == "listed" and tgt_pre_status == "listed") else None,
            "removed": sorted(preq_s - preq_t) if (src_pre_status == "listed" and tgt_pre_status == "listed") else None,
            "unchanged": sorted(preq_s & preq_t) if (src_pre_status == "listed" and tgt_pre_status == "listed") else None,
            "note": (
                None
                if (src_pre_status == "listed" and tgt_pre_status == "listed")
                else "Prerequisite comparison unavailable: at least one version has "
                "unknown or confirmed_none prerequisite status (unknown is missing "
                "information, never treated as an empty set)."
            ),
        },
        "workload": {
            "source": work_s,
            "target": work_t,
            "changed": workload_changed,
        },
        "practical_components_changed": practical_changed,
        "assessment_description_changed": assessment_changed,
        "cognitive": cognitive,
        "disclaimer": (
            "Automatically identified changes are candidate matches/differences "
            "requiring evidence — not definitive judgements of equivalence."
        ),
    }