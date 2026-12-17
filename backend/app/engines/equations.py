"""Research equations 1-7 — SINGLE SOURCE OF TRUTH.

Formulas follow the research paper:
"Design and Development of an AI-Driven Academic Recovery and Credit Transfer
Management System for a Flexible Education System under NEP 2020."

Implementation extensions (documented, not from the paper):
- normalize_cosine: bounded 0-1 transform of raw cosine for Eq. 5 composite scale.
- cognitive_compatibility: Bloom levels 0-5 operationalisation of S_cog.
- competency_severity: normalised gap severity for Eq. 7.
- normalize_priority_factors: criticality/urgency 1-5 -> [0,1].

Statuses used across the system:
- "ok": valid numeric result
- "insufficient_evidence": required inputs missing/invalid — no fabricated number
- "provisional_incomplete": partial evidence retained but explicitly flagged
  (e.g. cognitive compatibility averaged over a valid subset only)
Never substitute 0 for missing evidence.
Equation 3 accepts only genuine Booleans (or None = unresolved) for the
binary coverage flag and never silently defaults supplied weights.
Equation 6 validates levels against the configured proficiency scale
(prototype default 0-4) and keeps unassessed distinct from zero.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional, Sequence


class Status(str, Enum):
    OK = "ok"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    INCOMPLETE = "incomplete"
    PROVISIONAL_INCOMPLETE = "provisional_incomplete"


def _is_finite_number(x: Any) -> bool:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return False
    return math.isfinite(v)


@dataclass
class EquationResult:
    """Uniform result envelope for all equations."""

    equation: str
    status: Status
    value: Optional[float] = None
    steps: list[str] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)
    explanation: str = ""
    formula: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "equation": self.equation,
            "status": self.status.value,
            "value": self.value,
            "steps": self.steps,
            "inputs": self.inputs,
            "explanation": self.explanation,
            "formula": self.formula,
        }


# ---------------------------------------------------------------------------
# Equation 1 — Workload compatibility
# ---------------------------------------------------------------------------

EQ1_FORMULA = "S_work = 1 - |W_s - W_t| / max(W_s, W_t)"


def workload_compatibility(w_source: Any, w_target: Any) -> EquationResult:
    """Eq. 1. Returns S_work in [0, 1] or insufficient_evidence."""
    inputs = {"W_s": w_source, "W_t": w_target}
    if not (_is_finite_number(w_source) and _is_finite_number(w_target)):
        return EquationResult(
            equation="eq1_workload",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ1_FORMULA,
            explanation="Workload values must be finite numbers.",
        )
    ws, wt = float(w_source), float(w_target)
    if ws < 0 or wt < 0:
        return EquationResult(
            equation="eq1_workload",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ1_FORMULA,
            explanation="Workloads must be non-negative.",
        )
    denom = max(ws, wt)
    if denom <= 0:
        return EquationResult(
            equation="eq1_workload",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ1_FORMULA,
            explanation="Both workloads are zero; denominator max(W_s, W_t) = 0.",
        )
    diff = abs(ws - wt)
    s_work = 1.0 - diff / denom
    s_work = max(0.0, min(1.0, s_work))
    return EquationResult(
        equation="eq1_workload",
        status=Status.OK,
        value=round(s_work, 6),
        inputs=inputs,
        formula=EQ1_FORMULA,
        steps=[
            f"|W_s - W_t| = |{ws} - {wt}| = {diff}",
            f"max(W_s, W_t) = max({ws}, {wt}) = {denom}",
            f"S_work = 1 - {diff}/{denom} = 1 - {diff / denom} = {s_work}",
        ],
        explanation="Values closer to 1 indicate greater workload similarity. "
        "This is an analytical signal, not proof of academic equivalence.",
    )


# ---------------------------------------------------------------------------
# Equation 2 — Semantic similarity (cosine) + bounded normalisation
# ---------------------------------------------------------------------------

EQ2_FORMULA = "S_sem = (e_s . e_t) / (||e_s|| * ||e_t||)"
EQ2_NORM_FORMULA = "S_sem_bounded = clip((cosine + 1) / 2, 0, 1)"


def cosine_similarity(es: Sequence[Any], et: Sequence[Any]) -> EquationResult:
    """Eq. 2 raw cosine similarity between embedding vectors."""
    inputs = {"vector_dim_source": None, "vector_dim_target": None}
    try:
        es_list = [float(x) for x in es]
        et_list = [float(x) for x in et]
    except (TypeError, ValueError):
        return EquationResult(
            equation="eq2_semantic",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_FORMULA,
            explanation="Embedding vectors must be numeric sequences.",
        )
    inputs["vector_dim_source"] = len(es_list)
    inputs["vector_dim_target"] = len(et_list)
    if len(es_list) == 0 or len(et_list) == 0:
        return EquationResult(
            equation="eq2_semantic",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_FORMULA,
            explanation="Empty embedding vector.",
        )
    if len(es_list) != len(et_list):
        return EquationResult(
            equation="eq2_semantic",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_FORMULA,
            explanation="Embedding vectors must have the same dimension.",
        )
    if not all(math.isfinite(x) for x in es_list + et_list):
        return EquationResult(
            equation="eq2_semantic",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_FORMULA,
            explanation="Embedding vector contains non-finite values.",
        )
    # Numerically stable evaluation: scale each vector by its largest absolute
    # component before squaring. Cosine is invariant to independent positive
    # scaling, and scaled components lie in [-1, 1], so finite inputs (e.g.
    # 1e308) cannot overflow to inf/nan. The reported dot/norms are the scaled
    # intermediates; the cosine itself is the true Eq. 2 value.
    scale_s = max(abs(a) for a in es_list)
    scale_t = max(abs(b) for b in et_list)
    if scale_s == 0.0 or scale_t == 0.0:
        return EquationResult(
            equation="eq2_semantic",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_FORMULA,
            explanation="Zero-norm embedding vector; cosine similarity undefined.",
        )
    scaled_s = [a / scale_s for a in es_list]
    scaled_t = [b / scale_t for b in et_list]
    dot = sum(a * b for a, b in zip(scaled_s, scaled_t))
    norm_s = math.sqrt(sum(a * a for a in scaled_s))
    norm_t = math.sqrt(sum(b * b for b in scaled_t))
    if norm_s == 0.0 or norm_t == 0.0 or not math.isfinite(dot):
        return EquationResult(
            equation="eq2_semantic",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_FORMULA,
            explanation="Zero-norm embedding vector; cosine similarity undefined.",
        )
    cos = dot / (norm_s * norm_t)
    if not math.isfinite(cos):
        return EquationResult(
            equation="eq2_semantic",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_FORMULA,
            explanation="Cosine similarity could not be computed for these vectors.",
        )
    cos = max(-1.0, min(1.0, cos))
    return EquationResult(
        equation="eq2_semantic",
        status=Status.OK,
        value=round(cos, 6),
        inputs={
            **inputs,
            "dot": dot,
            "norm_s": norm_s,
            "norm_t": norm_t,
            "scale_source": scale_s,
            "scale_target": scale_t,
        },
        formula=EQ2_FORMULA,
        steps=[
            f"max|e_s| = {scale_s}, max|e_t| = {scale_t} (overflow-safe scaling)",
            f"e_s . e_t = {dot} (scaled)",
            f"||e_s|| = {norm_s}, ||e_t|| = {norm_t} (scaled)",
            f"cosine = {dot} / ({norm_s} * {norm_t}) = {cos}",
        ],
        explanation="Raw cosine similarity in [-1, 1].",
    )


def normalize_cosine(cosine: Any) -> EquationResult:
    """Bounded 0-1 transform used by Eq. 5 (implementation extension).

    Normalising to [0,1] does NOT calibrate the value as a probability or as an
    academic-equivalence percentage.
    """
    inputs = {"cosine": cosine}
    if not _is_finite_number(cosine):
        return EquationResult(
            equation="eq2_semantic_bounded",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ2_NORM_FORMULA,
            explanation="Cosine similarity must be a finite number.",
        )
    c = max(-1.0, min(1.0, float(cosine)))
    bounded = (c + 1.0) / 2.0
    bounded = max(0.0, min(1.0, bounded))
    return EquationResult(
        equation="eq2_semantic_bounded",
        status=Status.OK,
        value=round(bounded, 6),
        inputs=inputs,
        formula=EQ2_NORM_FORMULA,
        steps=[
            f"clip(cosine, -1, 1) = {c}",
            f"S_sem_bounded = ({c} + 1) / 2 = {bounded}",
        ],
        explanation="Convenience transform onto [0,1] for the composite scale. "
        "Not a probability and not a calibrated equivalence percentage.",
    )


# ---------------------------------------------------------------------------
# Equation 3 — Weighted learning-outcome coverage (binary indicator)
# ---------------------------------------------------------------------------

EQ3_FORMULA = (
    "Coverage = sum(alpha_o * I(o is covered)) / sum(alpha_o)  for o in O_T"
)


def weighted_coverage(
    outcomes: Sequence[dict[str, Any]],
) -> EquationResult:
    """Eq. 3. outcomes: [{id, weight, covered: bool|None, ...}].

    covered must be a resolved binary flag (True/False). None => unresolved.
    Unresolved outcomes cannot enter the calculation (insufficient_evidence).
    """
    inputs = {"n_outcomes": len(outcomes) if outcomes is not None else 0}
    if not outcomes:
        return EquationResult(
            equation="eq3_coverage",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ3_FORMULA,
            explanation="No target learning outcomes provided.",
        )
    total_w = 0.0
    num = 0.0
    steps: list[str] = []
    uncovered: list[str] = []
    for o in outcomes:
        if not isinstance(o, Mapping):
            return EquationResult(
                equation="eq3_coverage",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={
                    **inputs,
                    "problem_outcome": repr(o)[:80],
                    "problem": "non_dict_outcome",
                },
                formula=EQ3_FORMULA,
                explanation=(
                    f"Outcome entry must be a mapping with 'weight' and 'covered' "
                    f"(got {type(o).__name__}: {o!r}). Non-mapping entries are never "
                    "interpreted as covered or not covered."
                ),
            )
        oid = str(o.get("id", "?"))
        weight = o.get("weight")
        covered = o.get("covered")
        if weight is None:
            return EquationResult(
                equation="eq3_coverage",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={**inputs, "problem_outcome": oid, "problem": "missing_weight"},
                formula=EQ3_FORMULA,
                explanation=(
                    f"Outcome {oid}: importance weight is missing. "
                    "Missing weights are never silently defaulted inside Equation 3."
                ),
            )
        if isinstance(weight, bool) or not _is_finite_number(weight):
            return EquationResult(
                equation="eq3_coverage",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={**inputs, "problem_outcome": oid, "problem": "non_numeric_weight"},
                formula=EQ3_FORMULA,
                explanation=f"Outcome {oid}: weight must be a finite number (got {weight!r}).",
            )
        w = float(weight)
        if w == 0.0:
            return EquationResult(
                equation="eq3_coverage",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={**inputs, "problem_outcome": oid, "problem": "zero_weight"},
                formula=EQ3_FORMULA,
                explanation=(
                    f"Outcome {oid}: supplied weight is 0. A supplied zero weight is never "
                    "silently replaced with a default; supply a positive weight or remove "
                    "the outcome from the calculation explicitly."
                ),
            )
        if w < 0.0:
            return EquationResult(
                equation="eq3_coverage",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={**inputs, "problem_outcome": oid, "problem": "negative_weight"},
                formula=EQ3_FORMULA,
                explanation=f"Outcome {oid}: weight {w} is negative; weights must be > 0.",
            )
        if covered is None:
            return EquationResult(
                equation="eq3_coverage",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={**inputs, "unresolved_outcome": oid},
                formula=EQ3_FORMULA,
                explanation=(
                    f"Outcome {oid} has no resolved binary covered/not-covered status. "
                    "Resolve via coverage threshold or reviewer decision."
                ),
            )
        if not isinstance(covered, bool):
            return EquationResult(
                equation="eq3_coverage",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={**inputs, "problem_outcome": oid, "problem": "non_boolean_covered"},
                formula=EQ3_FORMULA,
                explanation=(
                    f"Outcome {oid}: 'covered' must be a genuine Boolean (True/False) or "
                    f"explicitly unresolved None (got {type(covered).__name__}: {covered!r}). "
                    "Strings and arbitrary values are never coerced into coverage decisions."
                ),
            )
        flag = 1.0 if covered else 0.0
        total_w += w
        num += w * flag
        if flag == 0.0:
            uncovered.append(oid)
        steps.append(f"outcome {oid}: alpha={w}, I={int(flag)}, contribution={w * flag}")
    if total_w <= 0:
        return EquationResult(
            equation="eq3_coverage",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ3_FORMULA,
            explanation="Total importance weight is zero.",
        )
    coverage = num / total_w
    steps.append(f"sum(alpha*I) = {num}")
    steps.append(f"sum(alpha) = {total_w}")
    steps.append(f"Coverage = {num}/{total_w} = {coverage}")
    return EquationResult(
        equation="eq3_coverage",
        status=Status.OK,
        value=round(coverage, 6),
        inputs={
            **inputs,
            "numerator": num,
            "denominator": total_w,
            "uncovered_outcome_ids": uncovered,
        },
        formula=EQ3_FORMULA,
        steps=steps,
        explanation="Binary coverage indicator per the research paper. "
        "A similarity score alone is not proof of mastery.",
    )


# ---------------------------------------------------------------------------
# Equation 4 — Learning gap
# ---------------------------------------------------------------------------

EQ4_FORMULA = "Gap = 1 - Coverage"


def learning_gap(coverage: Any) -> EquationResult:
    inputs = {"coverage": coverage}
    if not _is_finite_number(coverage):
        return EquationResult(
            equation="eq4_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ4_FORMULA,
            explanation="Coverage must be a finite number from Equation 3.",
        )
    c = float(coverage)
    if c < 0.0 or c > 1.0:
        return EquationResult(
            equation="eq4_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ4_FORMULA,
            explanation="Coverage must lie in [0, 1].",
        )
    gap = 1.0 - c
    return EquationResult(
        equation="eq4_gap",
        status=Status.OK,
        value=round(gap, 6),
        inputs=inputs,
        formula=EQ4_FORMULA,
        steps=[f"Gap = 1 - {c} = {gap}"],
        explanation="Outcome-coverage estimate of remaining difference, "
        "not a complete measurement of missing knowledge.",
    )


# ---------------------------------------------------------------------------
# Bloom cognitive compatibility (documented prototype extension for Eq. 5 S_cog)
# ---------------------------------------------------------------------------

EQ5_COG_FORMULA = "S_cog = 1 - |b_s - b_t| / 5   (Bloom levels 0..5, averaged over pairs)"


def cognitive_pair_compatibility(b_source: Any, b_target: Any) -> EquationResult:
    inputs = {"b_s": b_source, "b_t": b_target}
    if not (_is_finite_number(b_source) and _is_finite_number(b_target)):
        return EquationResult(
            equation="eq5_cog_pair",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ5_COG_FORMULA,
            explanation="Bloom levels must be finite numbers in [0, 5].",
        )
    bs, bt = float(b_source), float(b_target)
    if not (0 <= bs <= 5 and 0 <= bt <= 5):
        return EquationResult(
            equation="eq5_cog_pair",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ5_COG_FORMULA,
            explanation="Bloom levels must lie in [0, 5].",
        )
    score = 1.0 - abs(bs - bt) / 5.0
    return EquationResult(
        equation="eq5_cog_pair",
        status=Status.OK,
        value=round(score, 6),
        inputs=inputs,
        formula=EQ5_COG_FORMULA,
        steps=[
            f"|b_s - b_t| = |{bs} - {bt}| = {abs(bs - bt)}",
            f"S_cog = 1 - {abs(bs - bt)}/5 = {score}",
        ],
        explanation="Prototype operationalisation of cognitive-level compatibility "
        "(not an equation stated in the research paper).",
    )


def cognitive_compatibility(pairs: Sequence[tuple[Any, Any]]) -> EquationResult:
    """Average valid pair scores; incompleteness is explicit, never silent.

    - All pairs valid -> OK.
    - Some pairs valid, some skipped (missing/invalid Bloom data) ->
      PROVISIONAL_INCOMPLETE with the partial mean retained but flagged; strict
      Equation 5 treats any non-ok component as missing.
    - No valid pairs -> INSUFFICIENT_EVIDENCE.
    """
    if not pairs:
        return EquationResult(
            equation="eq5_cog",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs={"n_pairs": 0},
            formula=EQ5_COG_FORMULA,
            explanation="No comparable outcome-level pairs provided.",
        )
    scores: list[float] = []
    steps: list[str] = []
    skipped = 0
    for bs, bt in pairs:
        r = cognitive_pair_compatibility(bs, bt)
        if r.status == Status.OK and r.value is not None:
            scores.append(r.value)
            steps.append(f"pair ({bs}, {bt}) -> {r.value}")
        else:
            skipped += 1
            steps.append(f"pair ({bs}, {bt}) skipped: {r.explanation}")
    if not scores:
        return EquationResult(
            equation="eq5_cog",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs={"n_pairs": len(pairs), "n_valid": 0, "skipped": skipped},
            formula=EQ5_COG_FORMULA,
            explanation="No valid comparable outcome-level pairs.",
        )
    avg = sum(scores) / len(scores)
    steps.append(f"mean of {len(scores)} valid pair score(s) = {avg}")
    if skipped:
        return EquationResult(
            equation="eq5_cog",
            status=Status.PROVISIONAL_INCOMPLETE,
            value=round(avg, 6),
            inputs={
                "n_pairs": len(pairs),
                "n_valid": len(scores),
                "skipped": skipped,
                "partial": True,
            },
            formula=EQ5_COG_FORMULA,
            steps=steps,
            explanation=(
                f"PARTIAL cognitive evidence: {skipped} of {len(pairs)} outcome pair(s) "
                "lacked usable Bloom-level data and were excluded from the mean. The "
                "retained value averages only the valid subset and must NOT be treated "
                "as a fully complete S_cog component; strict Equation 5 requires all "
                "five components, so this partial result is treated as missing there."
            ),
        )
    return EquationResult(
        equation="eq5_cog",
        status=Status.OK,
        value=round(avg, 6),
        inputs={"n_pairs": len(pairs), "n_valid": len(scores), "skipped": 0},
        formula=EQ5_COG_FORMULA,
        steps=steps,
        explanation="Prototype operationalisation; averaged over all provided pairs "
        "(all pairs carried valid Bloom-level data).",
    )


# ---------------------------------------------------------------------------
# Equation 5 — Multi-factor academic equivalence
# ---------------------------------------------------------------------------

EQ5_FORMULA = (
    "S_eq = w_s*S_sem + w_lo*S_lo + w_c*S_cog + w_w*S_work + w_p*S_pre"
)

EQ5_COMPONENT_KEYS = ("S_sem", "S_lo", "S_cog", "S_work", "S_pre")
EQ5_WEIGHT_KEYS = ("w_s", "w_lo", "w_c", "w_w", "w_p")


def _validate_weights(weights: dict[str, Any]) -> tuple[Optional[dict[str, float]], str]:
    if not isinstance(weights, Mapping):
        return None, f"Weights must be a mapping (got {type(weights).__name__})."
    missing = [k for k in EQ5_WEIGHT_KEYS if k not in weights or weights[k] is None]
    if missing:
        return None, f"Missing weights: {', '.join(missing)}"
    vals: dict[str, float] = {}
    for k in EQ5_WEIGHT_KEYS:
        if not _is_finite_number(weights[k]):
            return None, f"Weight {k} must be a finite number."
        v = float(weights[k])
        if v < 0:
            return None, f"Weight {k} must be non-negative."
        vals[k] = v
    total = sum(vals.values())
    if total <= 0:
        return None, "Sum of weights must be positive."
    return vals, ""


def normalize_weights(weights: dict[str, Any]) -> EquationResult:
    """Return effective weights renormalised to sum 1 (disclosure helper)."""
    vals, err = _validate_weights(weights)
    if vals is None:
        return EquationResult(
            equation="eq5_weights",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs={"weights": weights},
            explanation=err,
        )
    total = sum(vals.values())
    effective = {k: round(v / total, 6) for k, v in vals.items()}
    return EquationResult(
        equation="eq5_weights",
        status=Status.OK,
        value=1.0,
        inputs={"raw_weights": vals, "effective_weights": effective, "raw_sum": total},
        steps=[
            f"raw sum = {total}",
            f"effective = raw / {total} -> {effective}",
        ],
        explanation="Effective weights are non-negative and sum to 1.",
    )


def multi_factor_equivalence(
    components: dict[str, Any],
    weights: dict[str, Any],
    mode: str = "strict",
) -> EquationResult:
    """Eq. 5.

    mode="strict" (default): all five components required; missing => INCOMPLETE,
        no unqualified score.
    mode="partial": when components are missing, a provisional score over the
        available components with renormalised effective weights
        (PROVISIONAL_INCOMPLETE); when all five are available the score is
        complete (OK) exactly as in strict mode.
    PROVISIONAL_INCOMPLETE therefore always means the score genuinely relies on
    an incomplete set of components — never merely that partial mode was asked
    for. Missing components are NEVER treated as zero.
    """
    if not isinstance(components, Mapping):
        return EquationResult(
            equation="eq5_equivalence",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs={"components": components, "weights": weights, "mode": mode},
            formula=EQ5_FORMULA,
            explanation=(
                f"Components must be a mapping (got {type(components).__name__})."
            ),
        )
    raw_w, err = _validate_weights(weights)
    if raw_w is None:
        return EquationResult(
            equation="eq5_equivalence",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs={"weights": weights, "components": components},
            formula=EQ5_FORMULA,
            explanation=err,
        )
    total_w = sum(raw_w.values())
    effective_w = {k: raw_w[k] / total_w for k in EQ5_WEIGHT_KEYS}

    comp_map = {
        "S_sem": components.get("S_sem"),
        "S_lo": components.get("S_lo"),
        "S_cog": components.get("S_cog"),
        "S_work": components.get("S_work"),
        "S_pre": components.get("S_pre"),
    }
    weight_for = {
        "S_sem": "w_s",
        "S_lo": "w_lo",
        "S_cog": "w_c",
        "S_work": "w_w",
        "S_pre": "w_p",
    }

    available: dict[str, float] = {}
    missing: list[str] = []
    for k, v in comp_map.items():
        # A component may be a plain number or an EquationResult-shaped mapping
        # {"status": ..., "value": ...}. Only an explicit status "ok" with a
        # finite numeric value is usable; anything else is missing evidence and
        # is never zero-filled.
        if isinstance(v, Mapping):
            if v.get("status") != "ok":
                missing.append(k)
                continue
            v = v.get("value")
        if v is None or not _is_finite_number(v):
            missing.append(k)
            continue
        fv = float(v)
        if fv < 0.0 or fv > 1.0:
            return EquationResult(
                equation="eq5_equivalence",
                status=Status.INSUFFICIENT_EVIDENCE,
                inputs={"components": components},
                formula=EQ5_FORMULA,
                explanation=f"Component {k}={fv} outside [0, 1].",
            )
        available[k] = fv

    steps: list[str] = [
        f"raw weights = {raw_w}",
        f"effective weights (sum=1) = {{{', '.join(f'{k}: {effective_w[k]:.4f}' for k in EQ5_WEIGHT_KEYS)}}}",
    ]

    if missing and mode == "strict":
        steps.append(f"missing components (not zero-filled): {missing}")
        return EquationResult(
            equation="eq5_equivalence",
            status=Status.INCOMPLETE,
            value=None,
            inputs={
                "components": comp_map,
                "raw_weights": raw_w,
                "effective_weights": {k: round(v, 6) for k, v in effective_w.items()},
                "missing_components": missing,
                "mode": mode,
            },
            formula=EQ5_FORMULA,
            steps=steps,
            explanation=(
                f"Strict mode: missing components {missing} prevent an unqualified "
                "equivalence score. Missing evidence is never substituted with zero."
            ),
        )

    if not available:
        return EquationResult(
            equation="eq5_equivalence",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs={"components": comp_map, "missing_components": missing, "mode": mode},
            formula=EQ5_FORMULA,
            steps=steps,
            explanation="No components available.",
        )

    avail_weight_total = sum(effective_w[weight_for[k]] for k in available)
    if avail_weight_total <= 0:
        return EquationResult(
            equation="eq5_equivalence",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs={"components": comp_map},
            formula=EQ5_FORMULA,
            explanation="Available components carry zero effective weight.",
        )
    provisional_eff = {
        weight_for[k]: effective_w[weight_for[k]] / avail_weight_total for k in available
    }
    score = 0.0
    contributions: dict[str, float] = {}
    for k, v in available.items():
        wk = weight_for[k]
        contrib = provisional_eff[wk] * v
        contributions[k] = contrib
        score += contrib
        steps.append(
            f"{k}={v:.4f} × eff_w[{wk}]={provisional_eff[wk]:.4f} -> {contrib:.4f}"
        )
    steps.append(f"S_eq = {score:.6f}")

    if missing:
        status = Status.PROVISIONAL_INCOMPLETE
        explanation = (
            f"Partial mode: provisional score over available components {list(available)}. "
            f"Missing (not zero): {missing}. Effective weights renormalised over "
            "available components. Do NOT interpret as a complete equivalence score."
        )
    else:
        status = Status.OK
        explanation = (
            "All components available; complete Eq.5 score (identical in strict and "
            "partial mode). Analytical signal only — not an automatic credit decision."
        )

    return EquationResult(
        equation="eq5_equivalence",
        status=status,
        value=round(score, 6),
        inputs={
            "components": comp_map,
            "raw_weights": raw_w,
            "effective_weights": {k: round(v, 6) for k, v in effective_w.items()},
            "effective_weights_over_available": {
                k: round(v, 6) for k, v in provisional_eff.items()
            },
            "contributions": {k: round(v, 6) for k, v in contributions.items()},
            "missing_components": missing,
            "mode": mode,
        },
        formula=EQ5_FORMULA,
        steps=steps,
        explanation=explanation,
    )


# ---------------------------------------------------------------------------
# Equation 6 — Competency gap
# ---------------------------------------------------------------------------

EQ6_FORMULA = "G_i = max(0, C_i^t - C_i^s)"


def competency_gap(
    required_level: Any,
    demonstrated_level: Any,
    scale_max: Any = 4.0,
) -> EquationResult:
    """Eq. 6. Demonstrated None => insufficient (unassessed — never invent 0).

    Both levels are validated against the configured proficiency scale
    [0, scale_max]. The prototype default is the documented 0-4 scale unless
    configuration explicitly states otherwise. Out-of-range values are
    rejected; an unassessed (None) demonstrated level stays distinct from a
    demonstrated 0.
    """
    inputs = {"C_t": required_level, "C_s": demonstrated_level, "scale_max": scale_max}
    if not _is_finite_number(scale_max):
        return EquationResult(
            equation="eq6_competency_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ6_FORMULA,
            explanation="Configured proficiency scale maximum must be a finite number.",
        )
    smax = float(scale_max)
    if smax <= 0:
        return EquationResult(
            equation="eq6_competency_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ6_FORMULA,
            explanation="Configured proficiency scale maximum must be > 0.",
        )
    if not _is_finite_number(required_level):
        return EquationResult(
            equation="eq6_competency_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ6_FORMULA,
            explanation="Required proficiency level missing or invalid.",
        )
    ct = float(required_level)
    if ct < 0.0 or ct > smax:
        return EquationResult(
            equation="eq6_competency_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ6_FORMULA,
            explanation=(
                f"Required proficiency {ct} lies outside the configured "
                f"[0, {smax}] scale; out-of-range values are rejected."
            ),
        )
    if demonstrated_level is None:
        return EquationResult(
            equation="eq6_competency_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ6_FORMULA,
            explanation=(
                "Demonstrated proficiency unknown (unassessed). "
                "No gap value is produced; unassessed is not treated as zero."
            ),
        )
    if not _is_finite_number(demonstrated_level):
        return EquationResult(
            equation="eq6_competency_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ6_FORMULA,
            explanation="Demonstrated proficiency must be numeric or explicitly unknown.",
        )
    cs = float(demonstrated_level)
    if cs < 0.0 or cs > smax:
        return EquationResult(
            equation="eq6_competency_gap",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ6_FORMULA,
            explanation=(
                f"Demonstrated proficiency {cs} lies outside the configured "
                f"[0, {smax}] scale; out-of-range values are rejected."
            ),
        )
    gap = max(0.0, ct - cs)
    severity = gap / max(1.0, ct) if ct > 0 else (0.0 if gap == 0 else 1.0)
    severity = max(0.0, min(1.0, severity))
    return EquationResult(
        equation="eq6_competency_gap",
        status=Status.OK,
        value=round(gap, 6),
        inputs={
            **inputs,
            "normalized_severity": round(severity, 6),
            "gap_status": "assessed_gap" if gap > 0 else "no_gap_assessed",
        },
        formula=EQ6_FORMULA,
        steps=[
            f"C_t - C_s = {ct} - {cs} = {ct - cs}",
            f"G_i = max(0, {ct - cs}) = {gap}",
            f"severity = {gap} / max(1, {ct}) = {severity}",
        ],
        explanation="Raw gap preserved; severity is a documented normalisation for Eq. 7.",
    )


# ---------------------------------------------------------------------------
# Equation 7 — Recovery priority
# ---------------------------------------------------------------------------

EQ7_FORMULA = "P_r = G * C * U"

PRIORITY_SCALE_MAX = 5.0


def normalize_priority_factors(
    criticality: Any, urgency: Any
) -> EquationResult:
    """Configured 1-5 integers -> [0,1] via (x-1)/4. Documented normalisation."""
    inputs = {"criticality_raw": criticality, "urgency_raw": urgency}
    if not (_is_finite_number(criticality) and _is_finite_number(urgency)):
        return EquationResult(
            equation="eq7_normalize",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            explanation="Criticality and urgency must be finite numbers (scale 1-5).",
        )
    c_raw, u_raw = float(criticality), float(urgency)
    if not (1 <= c_raw <= PRIORITY_SCALE_MAX and 1 <= u_raw <= PRIORITY_SCALE_MAX):
        return EquationResult(
            equation="eq7_normalize",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            explanation="Criticality and urgency must lie on the configured 1-5 scale.",
        )
    c = (c_raw - 1.0) / (PRIORITY_SCALE_MAX - 1.0)
    u = (u_raw - 1.0) / (PRIORITY_SCALE_MAX - 1.0)
    return EquationResult(
        equation="eq7_normalize",
        status=Status.OK,
        value=round(c * u, 6),
        inputs={**inputs, "C_norm": round(c, 6), "U_norm": round(u, 6)},
        steps=[
            f"C = ({c_raw} - 1) / 4 = {c}",
            f"U = ({u_raw} - 1) / 4 = {u}",
        ],
        explanation="Documented 1-5 to [0,1] normalisation for Equation 7 inputs.",
    )


def recovery_priority(g_norm: Any, criticality: Any, urgency: Any) -> EquationResult:
    """Eq. 7. g_norm in [0,1]; criticality/urgency on 1-5 scale (normalised here).

    Any zero factor => priority 0. Missing factor => insufficient_evidence.
    """
    inputs = {"G_norm": g_norm, "criticality": criticality, "urgency": urgency}
    if not _is_finite_number(g_norm):
        return EquationResult(
            equation="eq7_priority",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ7_FORMULA,
            explanation="Gap severity G must be a finite number in [0, 1] "
            "(missing severity blocks priority — unassessed is not zero).",
        )
    g = float(g_norm)
    if g < 0.0 or g > 1.0:
        return EquationResult(
            equation="eq7_priority",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ7_FORMULA,
            explanation="G_norm must lie in [0, 1].",
        )
    norm = normalize_priority_factors(criticality, urgency)
    if norm.status != Status.OK or norm.inputs.get("C_norm") is None:
        return EquationResult(
            equation="eq7_priority",
            status=Status.INSUFFICIENT_EVIDENCE,
            inputs=inputs,
            formula=EQ7_FORMULA,
            explanation=norm.explanation or "Invalid criticality/urgency.",
        )
    c = float(norm.inputs["C_norm"])
    u = float(norm.inputs["U_norm"])
    pr = g * c * u
    return EquationResult(
        equation="eq7_priority",
        status=Status.OK,
        value=round(pr, 6),
        inputs={**inputs, "C_norm": round(c, 6), "U_norm": round(u, 6)},
        formula=EQ7_FORMULA,
        steps=[
            f"G_norm = {g}",
            f"C_norm = ({criticality} - 1)/4 = {c}",
            f"U_norm = ({urgency} - 1)/4 = {u}",
            f"P_r = {g} * {c} * {u} = {pr}",
        ],
        explanation="Multiplicative priority: a zero factor yields zero priority "
        "(requires human triage). Documented limitation of the multiplicative form.",
    )
