"""Research Evaluation Lab engine.

Three methods on identical cases/splits:
- baseline_title: lexical similarity on titles
- baseline_semantic: bounded semantic score on title+description
- proposed_multifactor: simplified Eq.5 composition of available signals

Distinguishes expert 'insufficient_evidence' labels from model abstentions.
Group keys prevent institution/course-pair leakage across splits.

Metrics are computed SEPARATELY per split for every method; splits are never
combined into a single metric set. A common-subset comparison is additionally
reported on the identical cases where every requested method produced a valid
prediction.

Dataset identity (content fingerprint, case-set identity, split-assignment
identity) is computed over ALL cases of the immutable dataset version across
every split, and is independent of any run's split selection.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Optional

from app.engines.equations import cognitive_pair_compatibility, workload_compatibility
from app.engines.equivalence_engine import build_equivalence
from app.engines.semantic_engine import compare_texts

CLASS_LABELS = ["equivalent", "partial_bridge_needed", "not_equivalent"]
EXPERT_EXTRA = "insufficient_evidence"
ABSTAIN = "abstain_missing_input"
VALID_SPLITS = ("development", "validation", "heldout_test")
CALIBRATION_SPLITS = ("development", "validation")

# Configuration fields whose equality defines "identical configuration" for
# held-out freeze comparison. Dataset identity fields are compared separately.
FREEZE_CONFIG_KEYS = (
    "thresholds",
    "weights",
    "eq5_mode",
    "semantic_method",
    "model_name",
)


def make_group_key(
    source_title: str,
    target_title: str,
    source_institution: Optional[str] = None,
    target_institution: Optional[str] = None,
) -> str:
    def norm(s: Optional[str]) -> str:
        return re.sub(r"[^a-z0-9]+", "", (s or "").lower())

    raw = "|".join(
        [norm(source_institution), norm(target_institution), norm(source_title), norm(target_title)]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def assert_no_group_leakage(cases: list[dict[str, Any]]) -> list[str]:
    """Return list of violation messages (empty if clean)."""
    group_splits: dict[str, set[str]] = {}
    for c in cases:
        g = c.get("group_key") or ""
        group_splits.setdefault(g, set()).add(c.get("split") or "")
    violations = []
    for g, splits in group_splits.items():
        real = {s for s in splits if s}
        if len(real) > 1:
            violations.append(f"group {g} spans splits {sorted(real)}")
    return violations


def validate_score_thresholds(thresholds: Any) -> tuple[Optional[dict[str, float]], str]:
    """Validate decision thresholds: finite, in [0,1], not_equivalent < equivalent.

    Equal or inverted thresholds are rejected — they would create overlapping
    or ambiguous decision bands.
    """
    if not isinstance(thresholds, dict):
        return None, "thresholds must be an object"
    missing = [k for k in ("equivalent_threshold", "not_equivalent_threshold") if k not in thresholds]
    if missing:
        return None, f"missing threshold key(s): {', '.join(missing)}"
    vals: dict[str, float] = {}
    for k in ("equivalent_threshold", "not_equivalent_threshold"):
        v = thresholds[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None, f"threshold {k} must be a number"
        fv = float(v)
        if not math.isfinite(fv):
            return None, f"threshold {k} must be finite"
        if not (0.0 <= fv <= 1.0):
            return None, f"threshold {k} must lie in [0, 1]"
        vals[k] = fv
    if not (vals["not_equivalent_threshold"] < vals["equivalent_threshold"]):
        return None, (
            "not_equivalent_threshold must be strictly less than "
            "equivalent_threshold (overlapping/equal bands are rejected)"
        )
    return vals, ""


def classify_from_score(score: float, thresholds: dict[str, float]) -> str:
    vals, err = validate_score_thresholds(thresholds)
    if vals is None:
        raise ValueError(f"invalid thresholds: {err}")
    eq = vals["equivalent_threshold"]
    ne = vals["not_equivalent_threshold"]
    if score >= eq:
        return "equivalent"
    if score <= ne:
        return "not_equivalent"
    return "partial_bridge_needed"


def score_baseline_title(case: dict[str, Any], **_: Any) -> dict[str, Any]:
    st, tt = case.get("source_title"), case.get("target_title")
    if not st or not tt:
        return {"prediction": ABSTAIN, "score": None, "reason": "missing title text"}
    detail = compare_texts(st, tt, force_method="lexical")
    if detail.get("status") != "ok":
        return {"prediction": ABSTAIN, "score": None, "reason": detail.get("explanation")}
    return {
        "prediction": None,  # filled by caller with thresholds
        "score": detail.get("bounded_score"),
        "method": "lexical_baseline",
        "reason": None,
    }


def score_baseline_semantic(case: dict[str, Any], **_: Any) -> dict[str, Any]:
    src = " ".join(x for x in [case.get("source_title"), case.get("source_description")] if x)
    tgt = " ".join(x for x in [case.get("target_title"), case.get("target_description")] if x)
    if not src.strip() or not tgt.strip():
        return {"prediction": ABSTAIN, "score": None, "reason": "missing text for semantic comparison"}
    detail = compare_texts(src, tgt)
    if detail.get("status") != "ok":
        return {"prediction": ABSTAIN, "score": None, "reason": detail.get("explanation")}
    return {
        "prediction": None,
        "score": detail.get("bounded_score"),
        "method": detail.get("method"),
        "raw_cosine": detail.get("raw_cosine"),
        "reason": None,
    }


def _num(x: Any) -> Optional[float]:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    v = float(x)
    return v if v == v else None  # reject NaN


def components_from_case(case: dict[str, Any]) -> dict[str, Optional[float]]:
    """Map optional pair-level component inputs to Eq.5 component slots.

    Absent/invalid inputs yield None (missing), never 0.
    """
    comp = case.get("components") or {}
    if not isinstance(comp, dict):
        comp = {}

    s_work = None
    w_s = _num(comp.get("source_workload"))
    w_t = _num(comp.get("target_workload"))
    if w_s is not None and w_t is not None and w_s > 0 and w_t > 0:
        r = workload_compatibility(w_s, w_t)
        if r.status.value == "ok" and r.value is not None:
            s_work = float(r.value)

    s_lo = None
    cov = _num(comp.get("coverage"))
    if cov is not None and 0.0 <= cov <= 1.0:
        s_lo = cov

    s_cog = None
    b_s = _num(comp.get("source_bloom"))
    b_t = _num(comp.get("target_bloom"))
    if b_s is not None and b_t is not None:
        r = cognitive_pair_compatibility(b_s, b_t)
        if r.status.value == "ok" and r.value is not None:
            s_cog = float(r.value)

    s_pre = None
    pre = _num(comp.get("prereq_ratio"))
    if pre is not None and 0.0 <= pre <= 1.0:
        s_pre = pre

    return {"S_work": s_work, "S_lo": s_lo, "S_cog": s_cog, "S_pre": s_pre}


def score_proposed(case: dict[str, Any], *, weights: dict[str, float], eq5_mode: str = "strict", **_: Any) -> dict[str, Any]:
    """Proposed multi-factor signal on evaluation pairs.

    S_sem comes from text; S_lo/S_cog/S_work/S_pre come from optional
    pair-level component inputs. Strict mode => abstain when any component
    is missing (honest abstention, never zero-fill). Partial mode =>
    provisional score over available components with renormalised weights
    ONLY when some components are missing; with all five present the score
    is complete in both modes (provisional flag = genuinely incomplete
    component set, not a mode label).
    """
    src = " ".join(x for x in [case.get("source_title"), case.get("source_description")] if x)
    tgt = " ".join(x for x in [case.get("target_title"), case.get("target_description")] if x)
    if not src.strip() or not tgt.strip():
        return {"prediction": ABSTAIN, "score": None, "reason": "missing text inputs"}
    detail = compare_texts(src, tgt)
    if detail.get("status") != "ok":
        return {"prediction": ABSTAIN, "score": None, "reason": detail.get("explanation")}
    s_sem = detail.get("bounded_score")

    comps = components_from_case(case)
    eq = build_equivalence(
        s_sem=s_sem,
        s_lo=comps["S_lo"],
        s_cog=comps["S_cog"],
        s_work=comps["S_work"],
        s_pre=comps["S_pre"],
        weights=weights,
        mode=eq5_mode,
    )
    e5 = eq["equation5"]
    if e5["status"] == "incomplete":
        missing = (e5.get("inputs") or {}).get("missing_components") or []
        return {
            "prediction": ABSTAIN,
            "score": None,
            "method": "proposed_multifactor",
            "reason": (
                f"Strict mode: required Eq.5 component(s) unavailable for this "
                f"evaluation pair {missing} — abstained, not zero-filled."
            ),
            "equation5": e5,
        }
    provisional = e5["status"] == "provisional_incomplete"
    return {
        "prediction": None,
        "score": e5.get("value"),
        "method": "proposed_multifactor",
        "eq5_status": e5.get("status"),
        "reason": e5.get("explanation"),
        "provisional": provisional,
        "equation5": e5,
    }


METHODS = {
    "baseline_title": score_baseline_title,
    "baseline_semantic": score_baseline_semantic,
    "proposed_multifactor": score_proposed,
}


def _metrics_from_predictions(
    y_true: list[str], y_pred: list[str]
) -> dict[str, Any]:
    from sklearn.metrics import (
        accuracy_score,
        classification_report,
        confusion_matrix,
    )

    labels = CLASS_LABELS
    cm = confusion_matrix(y_true, y_pred, labels=labels)
    report = classification_report(
        y_true, y_pred, labels=labels, output_dict=True, zero_division=0
    )
    acc = accuracy_score(y_true, y_pred)
    per_class = {
        lab: {
            "precision": report.get(lab, {}).get("precision", 0.0),
            "recall": report.get(lab, {}).get("recall", 0.0),
            "f1": report.get(lab, {}).get("f1-score", 0.0),
            "support": int(report.get(lab, {}).get("support", 0)),
        }
        for lab in labels
    }
    macro_f1 = report.get("macro avg", {}).get("f1-score", 0.0)
    weighted_f1 = report.get("weighted avg", {}).get("f1-score", 0.0)
    return {
        "confusion_matrix": {
            "labels": labels,
            "matrix": cm.tolist(),
        },
        "accuracy": float(acc),
        "per_class": per_class,
        "macro_f1": float(macro_f1),
        "weighted_f1": float(weighted_f1),
        "n_evaluated": len(y_true),
    }


def _empty_metrics() -> dict[str, Any]:
    return {
        "confusion_matrix": {"labels": CLASS_LABELS, "matrix": [[0] * 3 for _ in range(3)]},
        "accuracy": None,
        "per_class": {},
        "macro_f1": None,
        "weighted_f1": None,
        "n_evaluated": 0,
    }


def run_method_on_cases(
    method: str,
    cases: list[dict[str, Any]],
    thresholds: dict[str, float],
    weights: dict[str, float],
    eq5_mode: str,
) -> dict[str, Any]:
    """Run one method over one split's cases (caller guarantees a single split)."""
    fn = METHODS[method]
    y_true: list[str] = []
    y_pred: list[str] = []
    rows: list[dict[str, Any]] = []
    abstained = 0
    expert_insufficient = 0
    excluded_insufficient = 0
    provisional = 0

    for c in cases:
        label = c.get("expert_label")
        if label == EXPERT_EXTRA:
            expert_insufficient += 1
            excluded_insufficient += 1
            rows.append(
                {
                    "case_id": c.get("id"),
                    "expert_label": label,
                    "prediction": None,
                    "score": None,
                    "note": "excluded: expert insufficient_evidence ground truth",
                }
            )
            continue
        out = fn(c, weights=weights, eq5_mode=eq5_mode)
        if out.get("prediction") == ABSTAIN:
            abstained += 1
            rows.append(
                {
                    "case_id": c.get("id"),
                    "expert_label": label,
                    "prediction": ABSTAIN,
                    "score": None,
                    "reason": out.get("reason"),
                }
            )
            continue
        score = out.get("score")
        if score is None:
            abstained += 1
            rows.append(
                {
                    "case_id": c.get("id"),
                    "expert_label": label,
                    "prediction": ABSTAIN,
                    "score": None,
                    "reason": out.get("reason") or "no score",
                }
            )
            continue
        pred = classify_from_score(float(score), thresholds)
        is_provisional = bool(out.get("provisional"))
        if is_provisional:
            provisional += 1
        y_true.append(label)
        y_pred.append(pred)
        rows.append(
            {
                "case_id": c.get("id"),
                "expert_label": label,
                "prediction": pred,
                "score": round(float(score), 6),
                "provisional": is_provisional,
                "method_meta": {
                    "method": out.get("method"),
                    "eq5_status": out.get("eq5_status"),
                    "reason": out.get("reason"),
                    "provisional": is_provisional,
                },
            }
        )

    eligible_n = len(cases) - excluded_insufficient
    metrics = _metrics_from_predictions(y_true, y_pred) if y_true else _empty_metrics()
    coverage = (len(y_true) / eligible_n) if eligible_n else None
    errors = [
        r for r in rows if r.get("prediction") not in (None, ABSTAIN) and r["prediction"] != r["expert_label"]
    ]
    # case_id -> expert_label/prediction for common-subset computation
    predictions_by_case = {
        r["case_id"]: {
            "prediction": r.get("prediction"),
            "expert_label": r.get("expert_label"),
            "provisional": bool(r.get("provisional")),
        }
        for r in rows
        if r.get("prediction") not in (None, ABSTAIN)
    }
    # n_cases_in_split == n_evaluated + n_abstained + n_expert_insufficient_evidence
    return {
        "metrics": metrics,
        "n_cases_in_split": len(cases),
        "n_expert_insufficient_evidence": expert_insufficient,
        "n_abstained": abstained,
        "n_evaluated": len(y_true),
        "n_provisional": provisional,
        "prediction_coverage": round(coverage, 4) if coverage is not None else None,
        "errors": errors[:50],
        "rows": rows,
        "predictions_by_case": predictions_by_case,
    }


def _common_subset_comparison(
    per_method_rows: dict[str, dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Comparative metrics on the identical case set where every requested
    method produced a valid (non-abstained, expert-eligible) prediction."""
    if len(per_method_rows) < 2:
        return None
    common_ids: Optional[set[int]] = None
    for block in per_method_rows.values():
        ids = set(block["predictions_by_case"].keys())
        common_ids = ids if common_ids is None else (common_ids & ids)
    common_ids = common_ids or set()
    ordered_ids = sorted(common_ids)
    per_method: dict[str, Any] = {}
    for m, block in per_method_rows.items():
        y_true: list[str] = []
        y_pred: list[str] = []
        for cid in ordered_ids:
            info = block["predictions_by_case"].get(cid)
            if not info:
                continue
            label = info.get("expert_label")
            if label == EXPERT_EXTRA or label not in CLASS_LABELS:
                continue
            y_true.append(label)
            y_pred.append(info["prediction"])
        per_method[m] = {
            "metrics": _metrics_from_predictions(y_true, y_pred) if y_true else _empty_metrics(),
            "n_evaluated_on_common": len(y_true),
            "n_provisional_on_common": sum(
                1
                for cid in ordered_ids
                if (block["predictions_by_case"].get(cid) or {}).get("provisional")
            ),
        }
    return {
        "description": (
            "Metrics on the identical subset of cases where EVERY requested "
            "method produced a valid class prediction (abstentions excluded). "
            "Distinct from the per-method full-subset metrics."
        ),
        "n_common": len(ordered_ids),
        "common_case_ids": ordered_ids,
        "per_method": per_method,
    }


def run_evaluation(
    cases: list[dict[str, Any]],
    thresholds: dict[str, float],
    weights: dict[str, float],
    eq5_mode: str = "strict",
    methods: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Evaluate methods with strictly separated per-split metrics."""
    methods = methods or list(METHODS.keys())
    tvals, terr = validate_score_thresholds(thresholds)
    if tvals is None:
        return {"status": "rejected", "reason": f"invalid thresholds: {terr}"}
    unknown = [m for m in methods if m not in METHODS]
    if unknown:
        return {"status": "rejected", "reason": f"unknown method(s): {unknown}"}
    leakage = assert_no_group_leakage(cases)
    if leakage:
        return {
            "status": "rejected",
            "reason": "group leakage detected across splits",
            "violations": leakage,
        }
    by_split: dict[str, list[dict[str, Any]]] = {}
    for c in cases:
        split = c.get("split") or ""
        by_split.setdefault(split, []).append(c)
    all_splits = sorted(by_split.keys())

    # One deterministic run per method per split.
    raw: dict[str, dict[str, Any]] = {
        m: {split: run_method_on_cases(m, by_split[split], tvals, weights, eq5_mode) for split in all_splits}
        for m in methods
    }

    per_method: dict[str, Any] = {}
    for m in methods:
        split_blocks: dict[str, Any] = {}
        for split in all_splits:
            block = dict(raw[m][split])
            block.pop("predictions_by_case", None)
            split_blocks[split] = block
        per_method[m] = {
            "n_total_cases": len(cases),
            "by_split": split_blocks,
        }

    # Common-subset comparison per split (identical cases where every
    # requested method produced a valid prediction).
    common_by_split: dict[str, Any] = {}
    if len(methods) >= 2:
        for split in all_splits:
            per_method_rows = {m: raw[m][split] for m in methods}
            comp = _common_subset_comparison(per_method_rows)
            if comp is not None:
                common_by_split[split] = comp

    evaluated_case_ids_by_split = {
        split: [c.get("id") for c in by_split[split]] for split in all_splits
    }
    return {
        "status": "ok",
        "n_cases": len(cases),
        "splits_included": all_splits,
        "methods": per_method,
        "common_subset_by_split": common_by_split,
        "evaluated_case_ids_by_split": evaluated_case_ids_by_split,
        "metrics_scope": (
            "Metrics are computed separately for each split; splits are never "
            "combined into a single metric set. Common-subset metrics (where "
            "applicable) are additionally reported per split. Provisional "
            "predictions — scores computed over an INCOMPLETE set of Eq.5 "
            "components — are INCLUDED in accuracy/F1 denominators and "
            "disclosed per split via n_provisional."
        ),
        "disclaimer": (
            "Metrics reflect only the supplied labelled cases. Illustrative demo "
            "pairs demonstrate the workflow and do not establish scientific validity."
        ),
    }


# ---------------------------------------------------------------------------
# Dataset identity & configuration freeze
# ---------------------------------------------------------------------------


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_dataset_identity(cases: list[dict[str, Any]]) -> dict[str, str]:
    """Immutable dataset identity over ALL cases of the dataset version.

    The fingerprint covers every case across all splits (development,
    validation, held-out) — independent of any run's split selection.
    """
    ordered = sorted(
        cases,
        key=lambda c: (
            str(c.get("id")),
            str(c.get("source_title") or ""),
            str(c.get("target_title") or ""),
        ),
    )
    content_rows = [
        _canon(
            {
                "id": c.get("id"),
                "split": c.get("split"),
                "group_key": c.get("group_key"),
                "source_title": c.get("source_title"),
                "target_title": c.get("target_title"),
                "source_description": c.get("source_description"),
                "target_description": c.get("target_description"),
                "expert_label": c.get("expert_label"),
                "components": c.get("components"),
            }
        )
        for c in ordered
    ]
    split_rows = [
        _canon({"id": c.get("id"), "split": c.get("split")}) for c in ordered
    ]
    case_ids = sorted(int(c["id"]) for c in ordered if c.get("id") is not None)
    return {
        "content_fingerprint": _sha("\n".join(content_rows)),
        "case_set_identity": _sha(_canon(case_ids)),
        "split_assignments_identity": _sha("\n".join(split_rows)),
        "n_cases_total": str(len(ordered)),
    }


def canonical_config(
    thresholds: dict[str, float],
    weights: dict[str, float],
    eq5_mode: str,
    semantic_method: str,
    model_name: Optional[str],
) -> dict[str, Any]:
    """Canonical (deterministic) evaluation configuration for freeze comparison.

    Only settings that actually influence evaluation scoring are included.
    coverage_threshold/partial_policy belong to the main analysis pipeline
    and are deliberately not part of evaluation-run freeze comparison.
    """
    tvals, terr = validate_score_thresholds(thresholds)
    if tvals is None:
        raise ValueError(terr)  # pragma: no cover - callers validate first
    return {
        "thresholds": {
            "equivalent_threshold": tvals["equivalent_threshold"],
            "not_equivalent_threshold": tvals["not_equivalent_threshold"],
        },
        "weights": {k: float(weights[k]) for k in sorted(weights)},
        "eq5_mode": eq5_mode,
        "semantic_method": semantic_method,
        "model_name": model_name,
    }


def config_diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Field-level diff of two canonical configs (for error reporting)."""
    diff: dict[str, Any] = {}
    for k in FREEZE_CONFIG_KEYS:
        if a.get(k) != b.get(k):
            diff[k] = {"frozen": a.get(k), "requested": b.get(k)}
    return diff


def config_snapshot(
    dataset_id: str,
    dataset_version: str,
    purpose: str,
    thresholds: dict[str, float],
    weights: dict[str, float],
    eq5_mode: str,
    semantic_method: str,
    model_name: Optional[str],
    splits: list[str],
    *,
    dataset_identity: Optional[dict[str, str]] = None,
    selected_case_ids: Optional[list[int]] = None,
) -> str:
    """Full audit snapshot for a stored run.

    Contains the immutable dataset identity (computed over the whole dataset
    version) AND the run-specific selections (splits + evaluated case ids)
    as separate sections.
    """
    snap: dict[str, Any] = {
        "dataset_id": dataset_id,
        "dataset_version": dataset_version,
        "purpose": purpose,
        "splits_used": splits,
        "selected_case_ids": selected_case_ids or [],
        "thresholds": thresholds,
        "weights": weights,
        "eq5_mode": eq5_mode,
        "semantic_method": semantic_method,
        "model_name": model_name,
        "dataset_identity": dataset_identity or {},
    }
    return json.dumps(snap, indent=2, sort_keys=True)
