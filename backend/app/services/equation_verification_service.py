"""Equation Verification Demo — supervisor-facing check of Eq.1-Eq.7.

READ-ONLY. This module never writes to the database and does not change
CASE-001, grades, verification flags, analyses, credit approvals, research
formulas, or thresholds.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import DEFAULT_SETTINGS
from app.engines.equations import (
    cosine_similarity,
    learning_gap,
    multi_factor_equivalence,
    normalize_cosine,
    normalize_priority_factors,
    recovery_priority,
    weighted_coverage,
    workload_compatibility,
)
from app.engines.equivalence_engine import build_equivalence
from app.engines.learning_outcome_engine import compute_coverage_from_mappings
from app.engines.semantic_engine import compare_texts, embed_texts
from app.engines.workload_engine import compute_workload_compatibility
from app.services.outcome_bridge_service import semantic_text
from app.services.outcome_pair_registry import get_pair
from app.services.equation_expected_calculations import (
    expected_eq1,
    expected_eq2_bounded,
    expected_eq2_cosine,
    expected_eq3,
    expected_eq4,
    expected_eq5,
    expected_eq5_weight_sum,
    expected_eq6,
    expected_eq7,
)

DEMO_PAIR_ID = "escd302-bes00023"

PAPER_TITLE = "Design and Development of an AI-Driven Academic Recovery and Credit Transfer Management System for a Flexible Education System under NEP 2020"
PAPER_FILE = "Design and Development of an AI-Driven Academic Recovery and Credit Transfer Management System for a Flexible Education System under NEP 2020.md"

REAL_DATA_PROVENANCE = (
    "Real imported syllabus data (read-only): 2023 university-provided document "
    "(doc_id 1, sha 5e1cc4fab1c3...); 2026 AI-reconstructed provisional document "
    "(doc_id 3, sha ac0f4d8d7f00...). Weekly L/T/P from the detailed syllabus tables."
)

ILLUSTRATIVE_PROVENANCE = (
    "ILLUSTRATIVE EXAMPLE — synthetic inputs chosen to exercise the formula. "
    "NOT authentic student data and NOT a real academic record."
)

SIMULATED_PROVENANCE = (
    "SIMULATED FACULTY DECISION — demonstration only, NOT a real adjudication. "
    "Outcomes explicitly marked covered/not-covered for the purpose of the calculation."
)

TOLERANCE = 1e-6

EVIDENCE_PATH = Path(__file__).resolve().parents[2] / "evidence" / "equation_verification_terminal_evidence.json"


def _load_evidence() -> dict[str, Any]:
    if not EVIDENCE_PATH.exists():
        return {"available": False, "note": "Evidence artifact not found. Run the capture script."}
    import json
    with EVIDENCE_PATH.open("r", encoding="utf-8") as f:
        return {"available": True, "data": json.load(f)}


def _verdict(expected: Any, actual: Any, tolerance: float = TOLERANCE) -> str:
    if expected is None or actual is None:
        return "FAIL"
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return "PASS" if abs(float(expected) - float(actual)) <= tolerance else "FAIL"
    return "PASS" if expected == actual else "FAIL"


def _card(
    eq_id: str,
    number: int,
    title: str,
    paper_section: str,
    paper_formula: str,
    paper_formula_latex: str,
    variables: list[dict[str, Any]],
    sample_input: dict[str, Any],
    provenance: str,
    substitution: str,
    expected: dict[str, Any],
    actual_value: Any,
    actual_status: str,
    production_function: str,
    production_result: dict[str, Any],
    explanation: str,
    notes: list[str],
    secondary_checks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "equation_id": eq_id,
        "number": number,
        "title": title,
        "paper_section": paper_section,
        "paper_formula": paper_formula,
        "paper_formula_latex": paper_formula_latex,
        "input_variables": variables,
        "sample_input": sample_input,
        "sample_input_provenance": provenance,
        "substitution": substitution,
        "expected_value": expected.get("value"),
        "expected_exact": expected.get("exact"),
        "expected_derivation": expected.get("derivation"),
        "actual_value": actual_value,
        "actual_status": actual_status,
        "production_function": production_function,
        "production_result": production_result,
        "tolerance": TOLERANCE,
        "verdict": _verdict(expected.get("value"), actual_value),
        "explanation": explanation,
        "notes": notes,
        "secondary_checks": secondary_checks or [],
    }


def build_verification_demo(db: Session) -> dict[str, Any]:
    pair = get_pair(DEMO_PAIR_ID)
    src_course = db.query(__import__("app.models", fromlist=["SyllabusCourse"]).SyllabusCourse).join(
        __import__("app.models", fromlist=["SyllabusDocument"]).SyllabusDocument,
        __import__("app.models", fromlist=["SyllabusDocument"]).SyllabusDocument.id == __import__("app.models", fromlist=["SyllabusCourse"]).SyllabusCourse.syllabus_document_id,
    ).filter(
        __import__("app.models", fromlist=["SyllabusDocument"]).SyllabusDocument.year == pair.source_year,
        __import__("app.models", fromlist=["SyllabusCourse"]).SyllabusCourse.course_code == pair.source_code,
    ).one()
    tgt_course = db.query(__import__("app.models", fromlist=["SyllabusCourse"]).SyllabusCourse).join(
        __import__("app.models", fromlist=["SyllabusDocument"]).SyllabusDocument,
        __import__("app.models", fromlist=["SyllabusDocument"]).SyllabusDocument.id == __import__("app.models", fromlist=["SyllabusCourse"]).SyllabusCourse.syllabus_document_id,
    ).filter(
        __import__("app.models", fromlist=["SyllabusDocument"]).SyllabusDocument.year == pair.target_year,
        __import__("app.models", fromlist=["SyllabusCourse"]).SyllabusCourse.course_code == pair.target_code,
    ).one()

    # --- Eq.1: Workload compatibility ---
    src_ltp = {
        "lecture_hours": src_course.lecture_hours,
        "tutorial_hours": src_course.tutorial_hours,
        "practical_hours": src_course.practical_hours,
    }
    tgt_ltp = {
        "lecture_hours": tgt_course.lecture_hours,
        "tutorial_hours": tgt_course.tutorial_hours,
        "practical_hours": tgt_course.practical_hours,
    }
    ws = sum(v or 0.0 for v in src_ltp.values())
    wt = sum(v or 0.0 for v in tgt_ltp.values())
    eq1_prod = compute_workload_compatibility({"total_workload_hours": ws}, {"total_workload_hours": wt})
    eq1_exp = expected_eq1(ws, wt)
    eq1_vars = [
        {"symbol": "W_s", "meaning": "Normalised workload of the source course (weekly L+T+P contact hours from the imported syllabus)", "value": ws},
        {"symbol": "W_t", "meaning": "Normalised workload of the target course (weekly L+T+P contact hours from the imported syllabus)", "value": wt},
    ]
    card1 = _card(
        eq_id="eq1", number=1, title="Workload compatibility",
        paper_section="Section III.C — Credit and Workload Normalization",
        paper_formula="S_work = 1 - |W_s - W_t| / max(W_s, W_t)",
        paper_formula_latex="S_{work} = 1 - \\frac{|W_s - W_t|}{\\max(W_s, W_t)}",
        variables=eq1_vars,
        sample_input={"W_s": ws, "W_t": wt},
        provenance=REAL_DATA_PROVENANCE,
        substitution=eq1_exp["substitution"],
        expected=eq1_exp,
        actual_value=eq1_prod.get("value"),
        actual_status=eq1_prod.get("status"),
        production_function="app.engines.workload_engine.compute_workload_compatibility (calls equations.workload_compatibility)",
        production_result=eq1_prod,
        explanation="Values closer to 1 indicate greater workload similarity. This is an analytical signal, not proof of academic equivalence.",
        notes=["Both sides declare weekly L/T/P (3/1/0) in the imported syllabus; workloads are equal so S_work = 1.0."],
    )

    # --- Eq.2: Semantic similarity ---
    src_text = semantic_text(src_course)
    tgt_text = semantic_text(tgt_course)
    emb = embed_texts([src_text, tgt_text])
    if emb.get("status") != "ok" or emb.get("vectors") is None:
        eq2_cosine_prod = {"status": "insufficient_evidence", "value": None}
        eq2_bounded_prod = {"status": "insufficient_evidence", "value": None}
        vectors = None
    else:
        v0, v1 = emb["vectors"]
        cos_res = cosine_similarity(v0, v1)
        eq2_cosine_prod = cos_res.to_dict()
        if cos_res.status.value == "ok":
            bound_res = normalize_cosine(cos_res.value)
            eq2_bounded_prod = bound_res.to_dict()
        else:
            eq2_bounded_prod = {"status": "insufficient_evidence", "value": None}
        vectors = [v0, v1]
    eq2_exp_cos = expected_eq2_cosine(v0, v1) if vectors else {"value": None, "exact": None, "substitution": "", "derivation": "Embedding unavailable."}
    eq2_exp_bound = expected_eq2_bounded(eq2_exp_cos.get("value")) if vectors and eq2_exp_cos.get("value") is not None else {"value": None, "exact": None, "substitution": "", "derivation": "Cosine unavailable."}
    compare_res = compare_texts(src_text, tgt_text)
    eq2_vars = [
        {"symbol": "e_s", "meaning": f"Source course embedding vector ({emb.get('dimensions', [None, None])[0]} dim)", "value": "vector (not shown)"},
        {"symbol": "e_t", "meaning": f"Target course embedding vector ({emb.get('dimensions', [None, None])[1]} dim)", "value": "vector (not shown)"},
    ]
    sec2 = []
    if vectors:
        sec2.append({
            "name": "bounded cosine transform",
            "expected": eq2_exp_bound.get("value"),
            "actual": eq2_bounded_prod.get("value"),
            "verdict": _verdict(eq2_exp_bound.get("value"), eq2_bounded_prod.get("value")),
            "note": "Bounded transform S_sem_bounded = clip((cosine+1)/2, 0, 1) — not a probability.",
        })
    if compare_res.get("status") == "ok" and eq2_cosine_prod.get("status") == "ok":
        sec2.append({
            "name": "compare_texts raw_cosine matches cosine_similarity",
            "expected": eq2_cosine_prod.get("value"),
            "actual": compare_res.get("raw_cosine"),
            "verdict": _verdict(eq2_cosine_prod.get("value"), compare_res.get("raw_cosine")),
            "note": "The semantic engine's compare_texts uses the same cosine_similarity internally; this cross-check confirms consistency.",
        })
    card2 = _card(
        eq_id="eq2", number=2, title="Semantic similarity (cosine)",
        paper_section="Section III.D — Course and Learning-Outcome Comparison",
        paper_formula="S_sem = (e_s · e_t) / (||e_s|| * ||e_t||)",
        paper_formula_latex="S_{sem} = \\frac{e_s \\cdot e_t}{\\|e_s\\| \\|e_t\\|}",
        variables=eq2_vars,
        sample_input={"method": emb.get("method"), "model": emb.get("model_name")},
        provenance=REAL_DATA_PROVENANCE,
        substitution=eq2_exp_cos.get("substitution", "Embedding unavailable — cannot compute."),
        expected=eq2_exp_cos,
        actual_value=eq2_cosine_prod.get("value"),
        actual_status=eq2_cosine_prod.get("status"),
        production_function="app.engines.equations.cosine_similarity",
        production_result=eq2_cosine_prod,
        explanation="Raw cosine similarity in [-1, 1]. The bounded 0-1 transform is a convenience for the composite scale and is NOT a calibrated equivalence percentage.",
        notes=[f"Semantic method: {emb.get('method')}; model: {emb.get('model_name')}"],
        secondary_checks=sec2,
    )

    # --- Eq.3: Weighted coverage ---
    eq3_outcomes = [
        {"id": "CO1", "weight": 0.25, "covered": True},
        {"id": "CO2", "weight": 0.25, "covered": True},
        {"id": "CO3", "weight": 0.25, "covered": True},
        {"id": "CO4", "weight": 0.25, "covered": True},
        {"id": "CO5", "weight": 0.25, "covered": False},
    ]
    eq3_prod = weighted_coverage(eq3_outcomes)
    eq3_exp = expected_eq3(eq3_outcomes)
    # Cross-check via learning_outcome_engine
    mappings_for_lo = [
        {"target_outcome_id": o["id"], "covered_flag": o["covered"], "importance_weight": o["weight"], "source_outcome_id": None, "similarity": 0.9}
        for o in eq3_outcomes
    ]
    eq3_lo = compute_coverage_from_mappings(mappings_for_lo, partial_policy="treat_as_not_covered")
    eq3_vars = [
        {"symbol": "O_T", "meaning": "Set of target learning outcomes", "value": "5 outcomes (CO1..CO5)"},
        {"symbol": "alpha_o", "meaning": "Importance weight of outcome o", "value": "0.25 (equal weights)"},
        {"symbol": "I(o covered)", "meaning": "Binary indicator: 1 if covered, 0 if not", "value": "1 for CO1..CO4, 0 for CO5"},
    ]
    sec3 = [{
        "name": "learning_outcome_engine.compute_coverage_from_mappings",
        "expected": eq3_exp.get("value"),
        "actual": eq3_lo.get("equation3", {}).get("value"),
        "verdict": _verdict(eq3_exp.get("value"), eq3_lo.get("equation3", {}).get("value")),
        "note": "Production wrapper that resolves importance weights and passes to Eq. 3.",
    }]
    card3 = _card(
        eq_id="eq3", number=3, title="Weighted learning-outcome coverage",
        paper_section="Section III.D — Course and Learning-Outcome Comparison",
        paper_formula="Coverage = sum(alpha_o * I(o covered)) / sum(alpha_o)",
        paper_formula_latex="Coverage = \\frac{\\sum_{o \\in O_T} \\alpha_o I(o \\text{ is covered})}{\\sum_{o \\in O_T} \\alpha_o}",
        variables=eq3_vars,
        sample_input=eq3_outcomes,
        provenance=SIMULATED_PROVENANCE,
        substitution=eq3_exp["substitution"],
        expected=eq3_exp,
        actual_value=eq3_prod.value,
        actual_status=eq3_prod.status.value,
        production_function="app.engines.equations.weighted_coverage",
        production_result=eq3_prod.to_dict(),
        explanation="Binary coverage indicator per the research paper. A similarity score alone is not proof of mastery.",
        notes=["4 of 5 target outcomes explicitly adjudicated covered; CO5 explicitly not covered. Equal weights (0.25 each)."],
        secondary_checks=sec3,
    )

    # --- Eq.4: Learning gap ---
    coverage_val = eq3_prod.value
    eq4_prod = learning_gap(coverage_val)
    eq4_exp = expected_eq4(coverage_val)
    # Cross-check via learning_outcome_engine
    eq4_lo_val = eq3_lo.get("equation4", {}).get("value")
    eq4_vars = [
        {"symbol": "Coverage", "meaning": "Weighted outcome coverage from Eq. 3", "value": coverage_val},
    ]
    sec4 = [{
        "name": "learning_outcome_engine.compute_coverage_from_mappings (Eq. 4)",
        "expected": eq4_exp.get("value"),
        "actual": eq4_lo_val,
        "verdict": _verdict(eq4_exp.get("value"), eq4_lo_val),
        "note": "Derived from the same coverage value.",
    }]
    card4 = _card(
        eq_id="eq4", number=4, title="Learning gap",
        paper_section="Section III.D — Course and Learning-Outcome Comparison",
        paper_formula="Gap = 1 - Coverage",
        paper_formula_latex="Gap = 1 - Coverage",
        variables=eq4_vars,
        sample_input={"Coverage": coverage_val},
        provenance=SIMULATED_PROVENANCE,
        substitution=eq4_exp["substitution"],
        expected=eq4_exp,
        actual_value=eq4_prod.value,
        actual_status=eq4_prod.status.value,
        production_function="app.engines.equations.learning_gap",
        production_result=eq4_prod.to_dict(),
        explanation="Outcome-coverage estimate of remaining difference, not a complete measurement of missing knowledge.",
        notes=["Directly derived from Eq. 3 coverage (0.8) → Gap = 0.2."],
        secondary_checks=sec4,
    )

    # --- Eq.5: Multi-factor academic equivalence ---
    eq5_weights = DEFAULT_SETTINGS["equivalence_weights"]
    eq5_components = {"S_sem": 0.80, "S_lo": 0.75, "S_cog": 0.60, "S_work": 1.00, "S_pre": 0.50}
    eq5_prod = build_equivalence(
        eq5_components["S_sem"], eq5_components["S_lo"], eq5_components["S_cog"],
        eq5_components["S_work"], eq5_components["S_pre"], eq5_weights, mode="strict"
    )
    eq5_exp = expected_eq5(eq5_components, eq5_weights)
    # Strict-mode incomplete: omit S_pre
    eq5_strict_incomplete = build_equivalence(
        eq5_components["S_sem"], eq5_components["S_lo"], eq5_components["S_cog"],
        eq5_components["S_work"], None, eq5_weights, mode="strict"
    )
    eq5_vars = [
        {"symbol": "w_s", "meaning": "Semantic weight", "value": eq5_weights["w_s"]},
        {"symbol": "w_lo", "meaning": "Learning-outcome weight", "value": eq5_weights["w_lo"]},
        {"symbol": "w_c", "meaning": "Cognitive weight", "value": eq5_weights["w_c"]},
        {"symbol": "w_w", "meaning": "Workload weight", "value": eq5_weights["w_w"]},
        {"symbol": "w_p", "meaning": "Prerequisite weight", "value": eq5_weights["w_p"]},
        {"symbol": "S_sem", "meaning": "Semantic similarity (bounded)", "value": eq5_components["S_sem"]},
        {"symbol": "S_lo", "meaning": "Learning-outcome similarity", "value": eq5_components["S_lo"]},
        {"symbol": "S_cog", "meaning": "Cognitive-level compatibility", "value": eq5_components["S_cog"]},
        {"symbol": "S_work", "meaning": "Workload compatibility", "value": eq5_components["S_work"]},
        {"symbol": "S_pre", "meaning": "Prerequisite compatibility", "value": eq5_components["S_pre"]},
    ]
    sec5 = [
        {
            "name": "strict mode with missing S_pre",
            "expected": "status=incomplete, value=None",
            "actual": f"status={eq5_strict_incomplete['equation5']['status']}, value={eq5_strict_incomplete['equation5']['value']}",
            "verdict": "PASS" if eq5_strict_incomplete["equation5"]["status"] == "incomplete" and eq5_strict_incomplete["equation5"]["value"] is None else "FAIL",
            "note": "Strict Eq. 5 requires all five components; missing evidence is never zero-filled.",
        },
        {
            "name": "weight normalization sum",
            "expected": 1.0,
            "actual": eq5_prod.get("weight_normalization", {}).get("value"),
            "verdict": _verdict(1.0, eq5_prod.get("weight_normalization", {}).get("value")),
            "note": "Effective weights are non-negative and sum to 1.",
        },
    ]
    card5 = _card(
        eq_id="eq5", number=5, title="Multi-factor academic equivalence",
        paper_section="Section III.E — Multi-Factor Academic Equivalence",
        paper_formula="S_eq = w_s*S_sem + w_lo*S_lo + w_c*S_cog + w_w*S_work + w_p*S_pre",
        paper_formula_latex="S_{eq} = w_s S_{sem} + w_{lo} S_{lo} + w_c S_{cog} + w_w S_{work} + w_p S_{pre}",
        variables=eq5_vars,
        sample_input={"weights": eq5_weights, "components": eq5_components},
        provenance=ILLUSTRATIVE_PROVENANCE,
        substitution=eq5_exp["substitution"],
        expected=eq5_exp,
        actual_value=eq5_prod.get("equation5", {}).get("value"),
        actual_status=eq5_prod.get("equation5", {}).get("status"),
        production_function="app.engines.equivalence_engine.build_equivalence (calls equations.multi_factor_equivalence)",
        production_result=eq5_prod,
        explanation="Analytical signal only — not an automatic credit decision. Weights are unvalidated prototype defaults; calibrate on dev/validation data only.",
        notes=[f"Default weights from config: {eq5_weights}. Sum = {expected_eq5_weight_sum(eq5_weights)}."],
        secondary_checks=sec5,
    )

    # --- Eq.6: Competency gap ---
    eq6_prod = __import__("app.engines.equations", fromlist=["competency_gap"]).competency_gap(3, 1, 4.0)
    eq6_exp = expected_eq6(3, 1)
    eq6_vars = [
        {"symbol": "C_i^t", "meaning": "Required competency level (target programme)", "value": 3},
        {"symbol": "C_i^s", "meaning": "Demonstrated competency level (verified prior learning)", "value": 1},
        {"symbol": "scale_max", "meaning": "Configured proficiency scale maximum", "value": 4.0},
    ]
    sec6 = [{
        "name": "normalized severity",
        "expected": eq6_exp.get("severity"),
        "actual": eq6_prod.to_dict().get("inputs", {}).get("normalized_severity"),
        "verdict": _verdict(eq6_exp.get("severity"), eq6_prod.to_dict().get("inputs", {}).get("normalized_severity")),
        "note": "Severity = G_i / max(1, C_i^t) — documented normalisation for Eq. 7.",
    }]
    card6 = _card(
        eq_id="eq6", number=6, title="Competency gap",
        paper_section="Section IV.C — Competency Representation",
        paper_formula="G_i = max(0, C_i^t - C_i^s)",
        paper_formula_latex="G_i = \\max\\left(0,\\ C_i^t - C_i^s\\right)",
        variables=eq6_vars,
        sample_input={"C_i^t": 3, "C_i^s": 1},
        provenance=ILLUSTRATIVE_PROVENANCE,
        substitution=eq6_exp["substitution"],
        expected=eq6_exp,
        actual_value=eq6_prod.to_dict().get("value"),
        actual_status=eq6_prod.to_dict().get("status"),
        production_function="app.engines.equations.competency_gap",
        production_result=eq6_prod.to_dict(),
        explanation="Raw gap preserved; severity is a documented normalisation for Eq. 7. Unassessed demonstrated proficiency stays distinct from zero.",
        notes=["Required level 3, demonstrated level 1 → raw gap = 2; normalized severity = 2/3 ≈ 0.666667."],
        secondary_checks=sec6,
    )

    # --- Eq.7: Recovery priority ---
    g_norm = 2.0 / 3.0
    eq7_prod = recovery_priority(g_norm, 5, 4)
    eq7_exp = expected_eq7(g_norm, 5, 4)
    norm_prod = normalize_priority_factors(5, 4)
    eq7_vars = [
        {"symbol": "G", "meaning": "Normalised gap severity (from Eq. 6 severity)", "value": g_norm},
        {"symbol": "C", "meaning": "Competency criticality (1-5 scale)", "value": 5},
        {"symbol": "U", "meaning": "Intervention urgency (1-5 scale)", "value": 4},
    ]
    sec7 = [{
        "name": "priority factor normalization",
        "expected": {"C_norm": 1.0, "U_norm": 0.75},
        "actual": {"C_norm": norm_prod.to_dict().get("inputs", {}).get("C_norm"), "U_norm": norm_prod.to_dict().get("inputs", {}).get("U_norm")},
        "verdict": (
            "PASS" if _verdict(1.0, norm_prod.to_dict().get("inputs", {}).get("C_norm")) == "PASS"
            and _verdict(0.75, norm_prod.to_dict().get("inputs", {}).get("U_norm")) == "PASS"
            else "FAIL"
        ),
        "note": "Criticality/urgency on 1-5 scale normalised via (x-1)/4.",
    }]
    card7 = _card(
        eq_id="eq7", number=7, title="Recovery priority",
        paper_section="Section V.A — Adaptive Recovery",
        paper_formula="P_r = G * C * U",
        paper_formula_latex="P_r = G \\times C \\times U",
        variables=eq7_vars,
        sample_input={"G": g_norm, "C": 5, "U": 4},
        provenance=ILLUSTRATIVE_PROVENANCE,
        substitution=eq7_exp["substitution"],
        expected=eq7_exp,
        actual_value=eq7_prod.to_dict().get("value"),
        actual_status=eq7_prod.to_dict().get("status"),
        production_function="app.engines.equations.recovery_priority (calls normalize_priority_factors)",
        production_result=eq7_prod.to_dict(),
        explanation="Multiplicative priority: a zero factor yields zero priority (requires human triage). Missing factors block scoring — unassessed is not zero.",
        notes=["Gap severity supplied explicitly as 2/3; criticality 5 (max) → C_norm = 1.0; urgency 4 → U_norm = 0.75; P_r = (2/3)*1.0*0.75 = 0.5."],
        secondary_checks=sec7,
    )

    cards = [card1, card2, card3, card4, card5, card6, card7]
    passed = sum(1 for c in cards if c["verdict"] == "PASS")

    evidence = _load_evidence()

    return {
        "demo_name": "Equation Verification Demo (Eq.1-Eq.7)",
        "paper": {"title": PAPER_TITLE, "file": PAPER_FILE},
        "pair_used": pair.as_dict(),
        "read_only": True,
        "db_writes": False,
        "changes_nothing": [
            "CASE-001", "grades", "verification flags", "analyses",
            "credit approvals", "research formulas", "thresholds"
        ],
        "cards": cards,
        "summary": {"total": len(cards), "passed": passed, "failed": len(cards) - passed, "all_passed": passed == len(cards)},
        "test_evidence": evidence,
    }