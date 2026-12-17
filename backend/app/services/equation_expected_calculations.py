"""Independent expected-value calculations for the Equation Verification Demo.

This module exists to make the supervisor-facing demo a genuine cross-check
rather than a function compared with itself. It therefore contains NO import
from ``app.engines`` or any other production module: every expected value is
derived here from the formulas in the research paper using plain arithmetic
(``fractions.Fraction`` for exact rational arithmetic where the inputs are
decimal, ``math`` for the cosine).

The formulas implemented here are transcribed from the research paper
"Design and Development of an AI-Driven Academic Recovery and Credit Transfer
Management System for a Flexible Education System under NEP 2020":

  Eq.1  S_work = 1 - |W_s - W_t| / max(W_s, W_t)
  Eq.2  S_sem  = (e_s . e_t) / (||e_s|| * ||e_t||)
  Eq.3  Coverage = sum(alpha_o * I(o covered)) / sum(alpha_o)
  Eq.4  Gap = 1 - Coverage
  Eq.5  S_eq = w_s*S_sem + w_lo*S_lo + w_c*S_cog + w_w*S_work + w_p*S_pre
  Eq.6  G_i = max(0, C_i^t - C_i^s)
  Eq.7  P_r = G * C * U

The bounded cosine transform used to feed Eq. 5 is an implementation
extension documented in the production engine, not a paper equation:
S_sem_bounded = clip((cosine + 1) / 2, 0, 1).
"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Any, Optional, Sequence


def _fraction(value: Any) -> Fraction:
    """Exact Fraction from a decimal string/number (0.25 -> 1/4)."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    return Fraction(str(value))


def _fmt(value: Optional[float]) -> str:
    if value is None:
        return "not computable"
    return f"{value:.10g}"


def expected_eq1(w_source: Any, w_target: Any) -> dict[str, Any]:
    """Eq. 1 — S_work = 1 - |W_s - W_t| / max(W_s, W_t)."""
    try:
        ws = float(w_source)
        wt = float(w_target)
    except (TypeError, ValueError):
        return {
            "value": None,
            "exact": None,
            "substitution": "S_work = 1 - |W_s - W_t| / max(W_s, W_t)",
            "derivation": "Workload inputs are not finite numbers; no value is computed.",
        }
    if ws < 0 or wt < 0:
        return {
            "value": None,
            "exact": None,
            "substitution": "S_work = 1 - |W_s - W_t| / max(W_s, W_t)",
            "derivation": "Workloads must be non-negative; no value is computed.",
        }
    denom = max(ws, wt)
    if denom <= 0:
        return {
            "value": None,
            "exact": None,
            "substitution": "S_work = 1 - |W_s - W_t| / max(W_s, W_t)",
            "derivation": "max(W_s, W_t) = 0, so the fraction is undefined.",
        }
    diff = abs(ws - wt)
    ratio = diff / denom
    value = 1.0 - ratio
    value = max(0.0, min(1.0, value))
    exact = Fraction(1) - _fraction(diff) / _fraction(denom)
    return {
        "value": value,
        "exact": str(exact),
        "substitution": (
            f"S_work = 1 - |{ws} - {wt}| / max({ws}, {wt}) "
            f"= 1 - {diff} / {denom} = 1 - {ratio} = {value}"
        ),
        "derivation": (
            f"|W_s - W_t| = {diff}; max(W_s, W_t) = {denom}; "
            f"S_work = 1 - {diff}/{denom} = {value} (exact {exact})."
        ),
    }


def expected_eq2_cosine(
    vector_source: Sequence[Any], vector_target: Sequence[Any]
) -> dict[str, Any]:
    """Eq. 2 — S_sem = (e_s . e_t) / (||e_s|| * ||e_t||)."""
    try:
        es = [float(x) for x in vector_source]
        et = [float(x) for x in vector_target]
    except (TypeError, ValueError):
        return {
            "value": None,
            "exact": None,
            "substitution": "S_sem = (e_s . e_t) / (||e_s|| * ||e_t||)",
            "derivation": "Embedding vectors must be numeric sequences.",
            "dot": None,
            "norm_source": None,
            "norm_target": None,
        }
    if not es or not et or len(es) != len(et):
        return {
            "value": None,
            "exact": None,
            "substitution": "S_sem = (e_s . e_t) / (||e_s|| * ||e_t||)",
            "derivation": "Vectors must be non-empty and of equal dimension.",
            "dot": None,
            "norm_source": None,
            "norm_target": None,
        }
    dot = math.fsum(a * b for a, b in zip(es, et))
    norm_s = math.sqrt(math.fsum(a * a for a in es))
    norm_t = math.sqrt(math.fsum(b * b for b in et))
    if norm_s == 0.0 or norm_t == 0.0:
        return {
            "value": None,
            "exact": None,
            "substitution": "S_sem = (e_s . e_t) / (||e_s|| * ||e_t||)",
            "derivation": "A zero-norm vector makes the cosine undefined.",
            "dot": dot,
            "norm_source": norm_s,
            "norm_target": norm_t,
        }
    cosine = max(-1.0, min(1.0, dot / (norm_s * norm_t)))
    return {
        "value": cosine,
        "exact": None,
        "substitution": (
            f"S_sem = {dot:.10g} / ({norm_s:.10g} * {norm_t:.10g}) = {cosine:.10g}"
        ),
        "derivation": (
            f"dot(e_s, e_t) = {dot:.10g}; ||e_s|| = {norm_s:.10g}; "
            f"||e_t|| = {norm_t:.10g}; S_sem = dot / (||e_s|| * ||e_t||) = {cosine:.10g}."
        ),
        "dot": dot,
        "norm_source": norm_s,
        "norm_target": norm_t,
        "dimension": len(es),
    }


def expected_eq2_bounded(cosine: Any) -> dict[str, Any]:
    """Bounded transform: clip((cosine + 1) / 2, 0, 1)."""
    try:
        c = float(cosine)
    except (TypeError, ValueError):
        return {
            "value": None,
            "exact": None,
            "substitution": "S_sem_bounded = clip((cosine + 1) / 2, 0, 1)",
            "derivation": "Cosine must be a finite number.",
        }
    clipped = max(-1.0, min(1.0, c))
    bounded = (clipped + 1.0) / 2.0
    bounded = max(0.0, min(1.0, bounded))
    return {
        "value": bounded,
        "exact": str(_fraction(bounded)),
        "substitution": (
            f"S_sem_bounded = clip(({clipped} + 1) / 2, 0, 1) "
            f"= ({clipped} + 1) / 2 = {bounded}"
        ),
        "derivation": (
            f"clip(cosine, -1, 1) = {clipped}; bounded = (cosine + 1) / 2 = {bounded}."
        ),
    }


def expected_eq3(outcomes: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Eq. 3 — Coverage = sum(alpha_o * I(o covered)) / sum(alpha_o)."""
    numerator = Fraction(0)
    denominator = Fraction(0)
    lines: list[str] = []
    for o in outcomes:
        alpha = _fraction(o.get("weight"))
        indicator = Fraction(1) if o.get("covered") is True else Fraction(0)
        numerator += alpha * indicator
        denominator += alpha
        lines.append(
            f"{o.get('id')}: alpha={alpha} * I={int(indicator)} = {alpha * indicator}"
        )
    if denominator == 0:
        return {
            "value": None,
            "exact": None,
            "substitution": "Coverage = sum(alpha_o * I(o covered)) / sum(alpha_o)",
            "derivation": "Total importance weight is zero; coverage is undefined.",
            "numerator": None,
            "denominator": None,
        }
    coverage = numerator / denominator
    value = float(coverage)
    return {
        "value": value,
        "exact": str(coverage),
        "substitution": (
            f"Coverage = ({numerator}) / ({denominator}) = {value}"
        ),
        "derivation": (
            "Numerator = "
            + " + ".join(lines)
            + f" = {numerator}; denominator = sum(alpha_o) = {denominator}; "
            f"Coverage = {numerator}/{denominator} = {value} (exact {coverage})."
        ),
        "numerator": float(numerator),
        "denominator": float(denominator),
    }


def expected_eq4(coverage: Any) -> dict[str, Any]:
    """Eq. 4 — Gap = 1 - Coverage."""
    try:
        c = float(coverage)
    except (TypeError, ValueError):
        return {
            "value": None,
            "exact": None,
            "substitution": "Gap = 1 - Coverage",
            "derivation": "Coverage must be a finite number.",
        }
    if c < 0.0 or c > 1.0:
        return {
            "value": None,
            "exact": None,
            "substitution": "Gap = 1 - Coverage",
            "derivation": "Coverage must lie in [0, 1].",
        }
    gap = 1.0 - c
    exact = Fraction(1) - _fraction(c)
    return {
        "value": gap,
        "exact": str(exact),
        "substitution": f"Gap = 1 - {c} = {gap}",
        "derivation": f"Gap = 1 - Coverage = 1 - {c} = {gap} (exact {exact}).",
    }


def expected_eq5(
    components: dict[str, Any], weights: dict[str, Any]
) -> dict[str, Any]:
    """Eq. 5 — S_eq = w_s*S_sem + w_lo*S_lo + w_c*S_cog + w_w*S_work + w_p*S_pre."""
    pairs = (
        ("S_sem", "w_s"),
        ("S_lo", "w_lo"),
        ("S_cog", "w_c"),
        ("S_work", "w_w"),
        ("S_pre", "w_p"),
    )
    total = Fraction(0)
    terms: list[str] = []
    missing: list[str] = []
    for comp_key, weight_key in pairs:
        if components.get(comp_key) is None:
            missing.append(comp_key)
            continue
        term = _fraction(weights[weight_key]) * _fraction(components[comp_key])
        total += term
        terms.append(f"{weight_key}*{comp_key} = {_fraction(weights[weight_key])} * {_fraction(components[comp_key])} = {term}")
    if missing:
        return {
            "value": None,
            "exact": None,
            "substitution": "S_eq = w_s*S_sem + w_lo*S_lo + w_c*S_cog + w_w*S_work + w_p*S_pre",
            "derivation": (
                f"Missing required components {missing}; strict mode produces no "
                "unqualified score and never zero-fills a missing component."
            ),
            "terms": terms,
            "missing_components": missing,
        }
    value = float(total)
    return {
        "value": value,
        "exact": str(total),
        "substitution": (
            "S_eq = " + " + ".join(terms) + f" = {value}"
        ),
        "derivation": (
            "Weighted sum: " + "; ".join(terms) + f"; S_eq = {value} (exact {total})."
        ),
        "terms": terms,
        "missing_components": [],
    }


def expected_eq6(required_level: Any, demonstrated_level: Any) -> dict[str, Any]:
    """Eq. 6 — G_i = max(0, C_i^t - C_i^s), plus the documented severity ratio."""
    try:
        ct = float(required_level)
        cs = float(demonstrated_level)
    except (TypeError, ValueError):
        return {
            "value": None,
            "exact": None,
            "substitution": "G_i = max(0, C_i^t - C_i^s)",
            "derivation": "Both levels must be numeric.",
            "severity": None,
            "severity_exact": None,
        }
    gap = max(0.0, ct - cs)
    exact_gap = max(Fraction(0), _fraction(ct) - _fraction(cs))
    severity = gap / max(1.0, ct) if ct > 0 else (0.0 if gap == 0 else 1.0)
    severity = max(0.0, min(1.0, severity))
    severity_exact = exact_gap / max(Fraction(1), _fraction(ct)) if ct > 0 else None
    return {
        "value": gap,
        "exact": str(exact_gap),
        "substitution": (
            f"G_i = max(0, {ct} - {cs}) = max(0, {ct - cs}) = {gap}"
        ),
        "derivation": (
            f"C_i^t - C_i^s = {ct} - {cs} = {ct - cs}; G_i = max(0, {ct - cs}) = {gap} "
            f"(exact {exact_gap})."
        ),
        "severity": severity,
        "severity_exact": str(severity_exact) if severity_exact is not None else None,
        "severity_substitution": (
            f"severity = G_i / max(1, C_i^t) = {gap} / max(1, {ct}) = {severity}"
        ),
    }


def expected_eq7(
    gap_severity: Any, criticality: Any, urgency: Any, scale_max: float = 5.0
) -> dict[str, Any]:
    """Eq. 7 — P_r = G * C * U, with the documented (x-1)/(scale_max-1) scaling."""
    try:
        g = float(gap_severity)
        c_raw = float(criticality)
        u_raw = float(urgency)
    except (TypeError, ValueError):
        return {
            "value": None,
            "exact": None,
            "substitution": "P_r = G * C * U",
            "derivation": "Gap severity, criticality and urgency must be numeric.",
            "criticality_normalized": None,
            "urgency_normalized": None,
        }
    c_norm = (c_raw - 1.0) / (scale_max - 1.0)
    u_norm = (u_raw - 1.0) / (scale_max - 1.0)
    priority = g * c_norm * u_norm
    exact_c = (_fraction(c_raw) - Fraction(1)) / (_fraction(scale_max) - Fraction(1))
    exact_u = (_fraction(u_raw) - Fraction(1)) / (_fraction(scale_max) - Fraction(1))
    exact = _fraction(g) * exact_c * exact_u
    return {
        "value": priority,
        "exact": str(exact),
        "substitution": (
            f"P_r = {g} * {c_norm} * {u_norm} = {priority}"
        ),
        "derivation": (
            f"C_norm = ({c_raw} - 1) / ({scale_max} - 1) = {c_norm}; "
            f"U_norm = ({u_raw} - 1) / ({scale_max} - 1) = {u_norm}; "
            f"P_r = {g} * {c_norm} * {u_norm} = {priority} (exact {exact})."
        ),
        "criticality_normalized": c_norm,
        "urgency_normalized": u_norm,
    }


def expected_eq5_weight_sum(weights: dict[str, Any]) -> float:
    """Sum of the five Eq. 5 weights (disclosure helper)."""
    return float(
        sum(_fraction(weights[k]) for k in ("w_s", "w_lo", "w_c", "w_w", "w_p"))
    )
