"""PDF (reportlab) and CSV report exports for academic review."""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any, Optional

from app.models import (
    AIPipelineRun,
    AISuggestion,
    Analysis,
    AnalysisPair,
    CompetencyRequirement,
    CourseVersion,
    CurriculumCourse,
    StudentCase,
)


def _loads(s: Optional[str]) -> Any:
    try:
        return json.loads(s) if s else None
    except json.JSONDecodeError:
        return None


def _display_institution(value: Optional[str]) -> Optional[str]:
    """Presentation-only correction of a typo in the stored institution name.

    The stored database value is left untouched; only the rendered string is
    corrected so a misspelt institution name is never shown in a report.
    """
    if value is None:
        return None
    return str(value).replace("Unversity", "University")


def _display_name(case: StudentCase) -> str:
    if case.anonymized:
        return f"Anonymised case {case.case_code}"
    return case.name_or_alias


def _eq_block(blob: Optional[dict]) -> dict[str, Any]:
    """Extract one equation's execution result from a stored engine blob."""
    if not isinstance(blob, dict):
        return {"status": "missing_evidence", "value": None, "reason": "No stored engine output for this analysis."}
    if blob.get("status") == "ok":
        value = blob.get("value")
        if value is None:
            # Eq. 2 stores its score under bounded_score, not value.
            value = blob.get("bounded_score")
        if value is not None:
            return {"status": "ok", "value": value, "reason": None}
        return {"status": "ok", "value": None, "reason": blob.get("explanation")}
    return {
        "status": blob.get("status") or "missing_evidence",
        "value": blob.get("value"),
        "reason": blob.get("explanation"),
    }


def _pair_blocks(p: AnalysisPair) -> dict[str, Any]:
    """Per-pair stored Eq.1–Eq.5 blocks (same fallbacks as _course_matches)."""
    wl = _loads(p.workload_json) or {}
    sem = _loads(p.semantic_json) or {}
    cov = _loads(p.coverage_json) or {}
    eq = _loads(p.equivalence_json) or {}
    eq3 = cov.get("equation3")
    if eq3 is None and cov:
        eq3 = {
            "status": cov.get("status") or "insufficient_evidence",
            "value": None,
            "explanation": cov.get("explanation"),
        }
    return {
        "eq1": wl,
        "eq2": sem,
        "eq3": eq3,
        "eq4": cov.get("equation4"),
        "eq5": eq.get("equation5"),
    }


def _block_value(block: Any) -> Optional[float]:
    if not isinstance(block, dict):
        return None
    value = block.get("value")
    if value is None and block.get("status") == "ok":
        value = block.get("bounded_score")
    return value


def _select_fully_qualified_pair(analysis: Optional[Analysis]) -> Optional[AnalysisPair]:
    """Dynamically pick a pair whose Eq.1–Eq.5 are all ok with stored values.

    Selection is data-driven from the analysis's own pairs — never a hardcoded
    pair id or course code. When no pair qualifies, callers fall back to the
    analysis headline blocks and label the scope accordingly.
    """
    if analysis is None:
        return None
    for p in analysis.pairs:
        blocks = _pair_blocks(p)
        if all(
            isinstance(blocks[key], dict)
            and blocks[key].get("status") == "ok"
            and _block_value(blocks[key]) is not None
            for key in ("eq1", "eq2", "eq3", "eq4", "eq5")
        ):
            return p
    return None


def _equations_scope(analysis: Optional[Analysis]) -> dict[str, Any]:
    """Scope label shared by the Eq.1–Eq.5 rows and the payload header."""
    analysis_cov = _loads(analysis.coverage_json) if analysis else None
    analysis_e3 = analysis_cov.get("equation3") if isinstance(analysis_cov, dict) else None
    if isinstance(analysis_e3, dict):
        analysis_e3_status = analysis_e3.get("status")
    else:
        analysis_e3_status = analysis_cov.get("status") if isinstance(analysis_cov, dict) else None
    a_tail = (
        f" Analysis-wide Eq.3 status={analysis_e3_status} — reported separately "
        "in the re-entry condition; a pair-scoped ok never substitutes for it."
    )
    selected = _select_fully_qualified_pair(analysis)
    if selected is not None:
        return {
            "type": "selected_pair",
            "pair_id": selected.id,
            "source_code": selected.source_code,
            "target_code": selected.target_code,
            "pair_status": selected.pair_status,
            "note": (
                "Eq.1–Eq.5 are scoped to the dynamically selected fully qualified "
                "pair (Eq.1–Eq.5 all ok with stored values for that pair). Every "
                "other pair keeps its own status in course_matches and remains "
                "explicitly incomplete where evidence is missing." + a_tail
            ),
        }
    rich = _select_evidence_rich_pair(analysis)
    if rich is not None:
        return {
            "type": "evidence_rich_pair",
            "pair_id": rich.id,
            "source_code": rich.source_code,
            "target_code": rich.target_code,
            "pair_status": rich.pair_status,
            "note": (
                "No pair has all Eq.1–Eq.5 ok — the equation rows show the "
                "analysis headline blocks and the pair below is shown as an "
                "evidence-rich EXAMPLE pair (most stored Eq.1–Eq.5 components). "
                "It is not a qualified, approved or transferable match; per-pair "
                "statuses are listed in course_matches." + a_tail
            ),
        }
    return {
        "type": "analysis_headline",
        "pair_id": None,
        "source_code": None,
        "target_code": None,
        "pair_status": None,
        "note": (
            "No pair has all Eq.1–Eq.5 ok — showing the analysis headline "
            "blocks; per-pair statuses are listed in course_matches." + a_tail
        ),
    }


def _select_evidence_rich_pair(analysis: Optional[Analysis]) -> Optional[AnalysisPair]:
    """Evidence-richest pair used ONLY as an illustrative example.

    Data-driven: the pair storing the most Eq.1–Eq.5 components wins; DSA or
    Python source courses are preferred on ties. The pair is never presented as
    qualified — it only exists so the report can show a real, stored example.
    """
    if analysis is None:
        return None

    def _component_count(p: AnalysisPair) -> int:
        blocks = _pair_blocks(p)
        count = 0
        for key in ("eq1", "eq2", "eq3", "eq4", "eq5"):
            block = blocks.get(key)
            if isinstance(block, dict) and _block_value(block) is not None:
                count += 1
        return count

    def _tie_break(p: AnalysisPair) -> int:
        code = (p.source_code or "").upper()
        if "DSA" in code or "302" in code:
            return 0
        if "PY" in code or "303" in code or "CSD301" in code:
            return 1
        return 2

    candidates = [p for p in analysis.pairs if _component_count(p) > 0]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (-_component_count(p), _tie_break(p), p.id))
    return candidates[0]


def _equation_rows(db, case: StudentCase, analysis: Optional[Analysis]) -> list[dict[str, Any]]:
    """Eq.1–Eq.7 execution points for ONE analysis, with missing-evidence reasons.

    Eq.1–Eq.5 are scoped to the dynamically selected fully qualified pair when
    one exists (pair-level stored results); otherwise the analysis headline
    blocks are shown and labelled as such. Eq.6/Eq.7 are scoped to this case's
    competency-gap and recovery-plan rows for this analysis.
    """
    selected = _select_fully_qualified_pair(analysis)
    scope = _equations_scope(analysis)
    if selected is not None:
        pb = _pair_blocks(selected)
        wl, sem = pb["eq1"], pb["eq2"]
        e3_raw, e4_raw, e5_raw = pb["eq3"], pb["eq4"], pb["eq5"]
        eq4_fallback_cov = None
    else:
        wl = _loads(analysis.workload_json) if analysis else None
        sem = _loads(analysis.semantic_json) if analysis else None
        cov = _loads(analysis.coverage_json) if analysis else None
        eqb = _loads(analysis.equivalence_json) if analysis else None
        e3_raw = (cov or {}).get("equation3")
        e4_raw = (cov or {}).get("equation4")
        e5_raw = (eqb or {}).get("equation5")
        eq4_fallback_cov = cov

    # Pair-scoped example: resolve the pair the scope points at and read ITS
    # OWN stored Eq.1–Eq.5 blocks — never another pair's or headline value.
    example_pair = selected
    if example_pair is None and analysis is not None and isinstance(scope.get("pair_id"), int):
        example_pair = next((p for p in analysis.pairs if p.id == scope["pair_id"]), None)
    ex_pb = _pair_blocks(example_pair) if example_pair is not None else {}
    ex_src = scope.get("source_code")
    ex_tgt = scope.get("target_code")
    ex_label = (
        f"{ex_src}→{ex_tgt}" if ex_src and ex_tgt else None
    )

    _pair_ai = _ai_provisional_pairs(db, analysis) or {}

    def _pair_extra(blob: Any, key: str = "") -> dict[str, Any]:
        """This pair's own stored value/status/bounds for one equation.

        Eq.3 bounds: the stored AI-provisional pair-specific S_lo factor.
        Eq.4 bounds: displayed over those stored Eq.3 bounds using the engine
        relation gap = 1 − coverage (display only — nothing is written back).
        Eq.5 bounds: the stored pairwise provisional score range.
        Eq.1/Eq.2: the pair's own stored blocks.
        """
        base = {"pair_value": None, "pair_status": None, "pair_scope": None,
                "pair_lower": None, "pair_upper": None}
        if ex_label is None:
            return base
        base["pair_scope"] = ex_label
        ai = _pair_ai.get(f"{ex_src}->{ex_tgt}", {})
        if key == "eq3" and ai.get("eq3_lower") is not None:
            base.update(pair_lower=ai.get("eq3_lower"),
                        pair_upper=ai.get("eq3_upper"),
                        pair_status="ai_provisional")
        elif key == "eq4" and ai.get("eq4_lower") is not None:
            base.update(pair_lower=ai.get("eq4_lower"),
                        pair_upper=ai.get("eq4_upper"),
                        pair_status="ai_provisional (from stored Eq.3)")
        elif key == "eq5" and ai.get("eq5_lower") is not None:
            base.update(pair_lower=ai.get("eq5_lower"),
                        pair_upper=ai.get("eq5_upper"),
                        pair_status=ai.get("eq5_state"))
        elif isinstance(blob, dict) and blob:
            b = _eq_block(blob)
            base["pair_value"] = b.get("value")
            base["pair_status"] = b.get("status")
        return base

    e1 = _eq_block(wl)
    e2 = _eq_block(sem)
    e3 = _eq_block(e3_raw)
    e4 = _eq_block(e4_raw)
    if e4_raw is None and isinstance(eq4_fallback_cov, dict):
        e4["reason"] = "Eq. 4 needs a qualified Eq. 3 coverage value; coverage is " + str(eq4_fallback_cov.get("status")) + " — no gap is fabricated."
    e5 = _eq_block(e5_raw)

    case_scope = {
        "type": "case_analysis",
        "pair_id": None,
        "source_code": None,
        "target_code": None,
        "note": "Case's competency gaps / recovery plan rows for this analysis.",
    }

    gaps = [g for g in case.competency_gaps if analysis is None or g.analysis_id == (analysis.id if analysis else None)]
    gap_rows = [
        {
            "competency_code": g.competency.code if g.competency else None,
            "competency": g.competency.name if g.competency else str(g.competency_id),
            "required": g.required_level,
            "demonstrated": g.demonstrated_level,
            "raw_gap": g.raw_gap,
            "severity": g.normalized_severity,
            "priority": g.priority_score,
            "gap_status": g.gap_status,
            "validation_status": g.validation_status,
        }
        for g in gaps
    ]
    if not gaps:
        e6 = {
            "status": "missing_evidence",
            "value": None,
            "severity": None,
            "reason": "No competency requirements / assessments recorded for this analysis; Eq. 6 is not scored (never inferred from grades).",
            "rows": [],
        }
    else:
        unassessed = sum(1 for g in gaps if g.demonstrated_level is None)
        assessed = len(gaps) - unassessed
        if len(gap_rows) == 1:
            e6_value = gap_rows[0]["raw_gap"]
            e6_severity = gap_rows[0]["severity"]
            e6_reason = (
                None
                if unassessed == 0
                else f"{unassessed} of {len(gaps)} competencies have no validated assessment; those rows stay unassessed (not zero). {assessed} row(s) carry evidence-backed levels."
            )
        else:
            e6_value = None
            e6_severity = None
            e6_reason = (
                f"{len(gap_rows)} competency rows — Eq. 6 is reported per row "
                "(never summed)."
                + ("" if unassessed == 0 else f" {unassessed} row(s) unassessed (not zero).")
            )
        e6 = {
            "status": "ok" if unassessed == 0 else "partial",
            "value": e6_value,
            "severity": e6_severity,
            "reason": e6_reason,
            "rows": gap_rows,
        }

    plan_items = []
    if analysis is not None:
        for p in case.recovery_plans:
            if p.analysis_id == analysis.id:
                plan_items.extend(p.items)
    priority_rows = []
    for g in gaps:
        item = next((i for i in plan_items if i.gap_id == g.id), None)
        priority_rows.append(
            {
                "competency": g.competency.name if g.competency else str(g.competency_id),
                "gap_priority": g.priority_score,
                "plan_item": item.title if item is not None else None,
                "plan_priority": item.priority_score if item is not None else None,
            }
        )
    if not gaps:
        e7 = {
            "status": "missing_evidence",
            "value": None,
            "reason": "Eq. 7 needs an assessed gap severity; no competency gaps exist for this analysis, so no priority is fabricated.",
            "rows": [],
        }
    else:
        scored = [i for i in plan_items if i.priority_score is not None]
        if not scored:
            e7_reason = "Recovery plan generated but no item carries a numeric priority (gap severity blocked)."
        elif len(scored) > 1:
            e7_reason = (
                f"{len(scored)} plan items carry priorities — value is the highest "
                "of them; see rows (never summed into a total)."
            )
        else:
            e7_reason = None
        e7 = {
            "status": "ok" if scored else "missing_evidence",
            "value": max((i.priority_score for i in scored), default=None),
            "reason": e7_reason,
            "rows": priority_rows,
        }

    return [
        {"equation": "eq1_workload", "label": "Equation 1 — workload compatibility", "execution_point": "workload_engine.compute_workload_compatibility via analysis_service._analyse_pair", "scope": scope, **e1, **_pair_extra(ex_pb.get("eq1"), "eq1")},
        {"equation": "eq2_semantic", "label": "Equation 2 — semantic similarity", "execution_point": "semantic_engine.compare_texts via analysis_service._analyse_pair", "scope": scope, **e2, **_pair_extra(ex_pb.get("eq2"), "eq2")},
        {"equation": "eq3_coverage", "label": "Equation 3 — weighted outcome coverage", "execution_point": "learning_outcome_engine.compute_coverage_from_mappings via analysis_service.compute_coverage_for_analysis", "scope": scope, **e3, **_pair_extra(ex_pb.get("eq3"), "eq3")},
        {"equation": "eq4_learning_gap", "label": "Equation 4 — learning gap", "execution_point": "equations.learning_gap via learning_outcome_engine.compute_coverage_from_mappings", "scope": scope, **e4, **_pair_extra(ex_pb.get("eq4"), "eq4")},
        {"equation": "eq5_equivalence", "label": "Equation 5 — multi-factor equivalence", "execution_point": "equivalence_engine.build_equivalence via analysis_service._analyse_pair", "scope": scope, **e5, **_pair_extra(ex_pb.get("eq5"), "eq5")},
        {"equation": "eq6_competency_gap", "label": "Equation 6 — competency gap", "execution_point": "competency_engine.compute_gap_row via analysis_service.compute_and_store_gaps", "scope": case_scope, **e6},
        {"equation": "eq7_recovery_priority", "label": "Equation 7 — recovery priority", "execution_point": "recovery_engine.select_items (priority from equations.recovery_priority) via analysis_service.generate_recovery_plan", "scope": case_scope, **e7},
    ]


def _course_matches(analysis: Optional[Analysis]) -> list[dict[str, Any]]:
    if analysis is None:
        return []
    out = []
    for p in analysis.pairs:
        wl = _loads(p.workload_json) or {}
        sem = _loads(p.semantic_json) or {}
        cov = _loads(p.coverage_json) or {}
        eq = _loads(p.equivalence_json) or {}
        maps = list(p.outcome_mappings)
        counts = {"total": len(maps), "covered": 0, "not_covered": 0, "unresolved": 0, "reviewer_decisions": 0}
        for m in maps:
            if m.covered_flag is True:
                counts["covered"] += 1
            elif m.covered_flag is False:
                counts["not_covered"] += 1
            else:
                counts["unresolved"] += 1
            if m.coverage_status.startswith("reviewer_"):
                counts["reviewer_decisions"] += 1
        # Pending/unresolved coverage stores equation3=None — report the
        # coverage block's real status (insufficient_evidence) instead of a
        # misleading "missing_evidence" for rows that exist but are not
        # adjudicated.
        eq3_block = cov.get("equation3")
        if eq3_block is None and cov:
            eq3_block = {
                "status": cov.get("status") or "insufficient_evidence",
                "value": None,
                "explanation": cov.get("explanation"),
            }
        out.append(
            {
                "pair_id": p.id,
                "source_code": p.source_code,
                "source_title": p.source_title,
                "target_code": p.target_code,
                "target_title": p.target_title,
                "tier": p.tier,
                "source_verified": p.source_verified,
                "target_verified": p.target_verified,
                "eq1": _eq_block(wl),
                "eq2": _eq_block(sem),
                "eq3": _eq_block(eq3_block),
                "eq5": _eq_block(eq.get("equation5")),
                "pair_status": p.pair_status,
                "recommendation_category": p.recommendation_category,
                "recommendation_rationale": p.recommendation_rationale,
                "insufficient_reason": p.insufficient_reason,
                "outcome_mappings": counts,
                "auto_approved": bool(p.auto_approved),
                "requires_faculty_review": bool(p.requires_faculty_review),
            }
        )
    return out


def _recovery_topics(db, case: StudentCase, analysis: Optional[Analysis]) -> list[dict[str, Any]]:
    if analysis is None:
        return []
    plan = next((p for p in case.recovery_plans if p.analysis_id == analysis.id), None)
    if plan is None:
        return []
    topics = []
    for it in plan.items:
        gap = next((g for g in case.competency_gaps if g.id == it.gap_id), None) if it.gap_id else None
        course_code = None
        course_title = None
        if gap is not None and gap.requirement_id:
            req = db.get(CompetencyRequirement, gap.requirement_id)
            if req is not None:
                cv = db.get(CourseVersion, req.course_version_id)
                if cv is not None:
                    course_code = getattr(cv.course, "course_code", None)
                    course_title = getattr(cv, "title", None) or getattr(cv.course, "title", None)
        topics.append(
            {
                "item_id": it.id,
                "competency": gap.competency.name if gap and gap.competency else None,
                "competency_code": gap.competency.code if gap and gap.competency else None,
                "course_code": course_code,
                "course_title": course_title,
                "gap_status": gap.gap_status if gap else None,
                "normalized_severity": gap.normalized_severity if gap else None,
                "priority_score": it.priority_score,
                "title": it.title,
                "activity_type": it.activity_type,
                "rationale": it.rationale,
                "learning_objective": it.learning_objective,
                "validation_method": it.validation_method,
                "estimated_hours": it.estimated_hours,
                "completion_status": it.completion_status,
            }
        )
    return topics


def _metric_value(metrics: dict[str, Any], key: str, default: Any = None) -> Any:
    """Numeric figure for one entry of the compute_case_credit_metrics metrics
    dict (each entry is a {key, label, value, ...} metric object)."""
    entry = metrics.get(key)
    if isinstance(entry, dict):
        return entry.get("value", default)
    return entry if entry is not None else default


def _reentry_assessment(db, case: StudentCase, analysis: Optional[Analysis], equations: list[dict[str, Any]], matches: list[dict[str, Any]]) -> dict[str, Any]:
    """Conditional semester re-entry assessment — decision support only.

    The project documents NO re-entry/readmission rule, so no rule is invented:
    every policy-level item is reported as `institutional confirmation required`
    while the evidenced academic position is stated with its data source.
    """
    from app.services.credit_metrics import compute_case_credit_metrics

    # compute_case_credit_metrics returns a {case, metrics, counts,
    # supporting} wrapper — unwrap it so every academic-position value is a
    # real figure instead of null.
    metrics = compute_case_credit_metrics(db, case.id)["metrics"]
    eq_by = {e["equation"]: e for e in equations}
    verified_pass = _metric_value(metrics, "verified_earned_credits", 0.0)
    evidence_supported = [m for m in matches if m["pair_status"] == "evidence_supported"]
    # Coverage condition runs on the ANALYSIS-WIDE coverage output plus the
    # analysis-wide unresolved-mapping count. The selected pair's Eq.3 (pair
    # scope) is reported as reference only and never drives this condition.
    analysis_cov = _loads(analysis.coverage_json) if analysis else None
    analysis_e3 = analysis_cov.get("equation3") if isinstance(analysis_cov, dict) else None
    if isinstance(analysis_e3, dict):
        analysis_e3_status = analysis_e3.get("status")
        analysis_e3_value = analysis_e3.get("value")
    else:
        analysis_e3_status = analysis_cov.get("status") if isinstance(analysis_cov, dict) else None
        analysis_e3_value = None
    cov_ok = analysis_e3_status == "ok"
    unresolved = sum(m["outcome_mappings"]["unresolved"] for m in matches)
    selected_pair = _select_fully_qualified_pair(analysis)
    pair_e3 = eq_by["eq3_coverage"]
    gaps = [g for g in case.competency_gaps if analysis is None or g.analysis_id == (analysis.id if analysis else None)]
    gaps_assessed = bool(gaps) and all(g.demonstrated_level is not None for g in gaps)
    has_plan = any(p.analysis_id == (analysis.id if analysis else None) for p in case.recovery_plans)

    # Provenance of the evidence behind each condition — labelled from stored
    # fields only; anything unrecorded stays unattested, never invented.
    auth_rows = sum(
        1
        for r in case.records
        if r.evidence is not None and r.evidence.verification_state == "institution_verified"
    )
    demo_verified = sum(1 for r in case.records if r.verified)
    test_only_assessments = sum(
        1
        for a in case.assessments
        if "test only" in (a.evidence_notes or "").casefold()
        or "simulat" in (a.reviewer or "").casefold()
    )
    verified_basis = (
        "institutional"
        if auth_rows > 0
        else ("research_demo" if demo_verified > 0 else "computed")
    )
    gaps_basis = "research_demo" if test_only_assessments > 0 else "computed"

    conditions = [
        {
            "id": "policy_gate",
            "label": "Policy gate passed for the case",
            "met": (analysis.policy_status == "eligible") if analysis else False,
            "evidence": f"analysis.policy_status={analysis.policy_status if analysis else None}",
            "basis": "institutional",
            "basis_note": "Stored institutional policy evaluation for this analysis.",
        },
        {
            "id": "verified_pass_evidence",
            "label": "Verified pass evidence exists for prior learning",
            "met": verified_pass > 0,
            "evidence": f"verified_earned_credits={_metric_value(metrics, 'verified_earned_credits')} (verified records with printed pass grades only)",
            "basis": verified_basis,
            "basis_note": (
                f"{auth_rows} institution-verified evidence row(s); "
                f"{demo_verified} record verified flag(s) (operational demo flag, "
                "not independent university authentication)."
            ),
        },
        {
            "id": "qualified_equivalence",
            "label": "At least one evidence-supported equivalence candidate (Eq. 5 ok on a verified source)",
            "met": bool(evidence_supported),
            "evidence": f"{len(evidence_supported)} evidence_supported pair(s)",
            "basis": "computed",
            "basis_note": "Stored Eq.5 results — analytical candidates only; faculty confirmation still required.",
        },
        {
            "id": "outcome_coverage_resolved",
            "label": "Outcome coverage resolved (analysis-wide Eq. 3 ok, no unresolved mappings)",
            "met": cov_ok and unresolved == 0,
            "evidence": (
                f"analysis-wide Eq.3 status={analysis_e3_status} value={analysis_e3_value}; "
                f"analysis-wide unresolved mappings={unresolved}"
                + (
                    f"; selected-pair Eq.3 ({selected_pair.source_code}->{selected_pair.target_code}) "
                    f"status={pair_e3['status']} value={pair_e3['value']} — pair scope only, "
                    "does not resolve analysis-wide coverage"
                    if selected_pair is not None
                    else ""
                )
            ),
            "basis": "computed",
            "basis_note": (
                "Analysis-wide stored coverage output plus the analysis-wide "
                "unresolved-mapping count; the selected pair's Eq.3 is shown "
                "separately and never substituted here."
            ),
            "analysis_eq3_status": analysis_e3_status,
            "analysis_eq3_value": analysis_e3_value,
            "pair_eq3_status": pair_e3["status"] if selected_pair is not None else None,
            "pair_eq3_value": pair_e3["value"] if selected_pair is not None else None,
            "selected_pair_id": selected_pair.id if selected_pair is not None else None,
            "unresolved_mappings": unresolved,
        },
        {
            "id": "competency_gaps_assessed",
            "label": "Competency gaps assessed with validated assessments (Eq. 6)",
            "met": gaps_assessed,
            "evidence": f"{len(gaps)} gap row(s); assessed rows require demonstrated_level from a validated assessment",
            "basis": gaps_basis,
            "basis_note": (
                f"{test_only_assessments} TEST ONLY / simulated assessment(s) — "
                "research demonstration of the equations, not institutional "
                "validation of a student's competency."
                if gaps_basis == "research_demo"
                else "Stored computed gap rows for this analysis."
            ),
        },
        {
            "id": "recovery_plan_generated",
            "label": "Recovery plan generated for THIS analysis (Eq. 7)",
            "met": has_plan,
            "evidence": "recovery_plans.analysis_id matches the selected analysis",
            "basis": "computed",
            "basis_note": "Stored recovery plan rows for this analysis.",
        },
    ]
    met = sum(1 for c in conditions if c["met"])
    total = len(conditions)
    all_met = met == total
    institutionally_confirmed_met = sum(
        1 for c in conditions if c["met"] and c["basis"] == "institutional"
    )
    research_demo_conditions = sum(1 for c in conditions if c["basis"] == "research_demo")
    if all_met:
        assessment = (
            "All evidenced conditions met — the selected semester is a plausible re-entry point "
            "on academic grounds, still subject to institutional confirmation."
        )
    else:
        assessment = (
            "Not yet evidenced: one or more conditions are unmet or lack evidence. See the condition list; no re-entry conclusion is drawn."
        )
    if met > 0 and institutionally_confirmed_met == 0:
        assessment += (
            " None of the met conditions are institutionally authenticated — "
            "they rest on research-demo / computed evidence only."
        )
    return {
        "status": "institutional confirmation required",
        "disclaimer": (
            "No re-entry, readmission, progression or session rule is documented anywhere in "
            "this project, so none is invented. This is a conditional academic-position "
            "assessment for decision support only — it is NOT an admission, re-admission, "
            "credit award or progression decision. Authorised institutional confirmation is "
            "required for every policy-level item."
        ),
        "conditions": conditions,
        "conditions_met": met,
        "conditions_total": total,
        "institutionally_confirmed_met": institutionally_confirmed_met,
        "research_demo_conditions": research_demo_conditions,
        "academic_position": {
            "recorded_source_curriculum_credits": _metric_value(metrics, "source_curriculum_credits"),
            "verified_earned_credits": _metric_value(metrics, "verified_earned_credits"),
            "potential_transferable_credits": _metric_value(metrics, "potential_transferable_credits"),
            "faculty_approved_transferable_credits": _metric_value(metrics, "faculty_approved_transferable_credits"),
            "target_requirement_credits": _metric_value(metrics, "target_requirement_credits"),
            # Two distinct remaining-credit figures (never one ambiguous number):
            # confirmed subtracts ONLY faculty-approved transfers; projected
            # additionally subtracts potential candidates AS IF approved.
            "target_credits_still_required_confirmed": round(
                max(
                    float(_metric_value(metrics, "target_requirement_credits") or 0.0)
                    - float(_metric_value(metrics, "faculty_approved_transferable_credits") or 0.0),
                    0.0,
                ),
                3,
            ),
            "target_credits_still_required_if_potential_approved": _metric_value(
                metrics, "target_credits_still_required"
            ),
            "note": (
                "Student-level figures for this case — separate from the "
                "full-programme curriculum totals in curriculum_comparison. "
                "Target-requirement and remaining-credit figures cover the "
                "evaluated Semesters 1–3 course requirements only — not the "
                "full degree programme. "
                "Remaining credits are reported twice on purpose: CONFIRMED "
                "subtracts only faculty-approved transfers; PROJECTED also "
                "subtracts evidence-supported potential candidates as if they "
                "were approved (a conditional projection, never a decision). "
                "Each target course is subtracted at most once, so potential "
                "and approved credits are never double-counted; "
                "faculty_approved stays 0 until an authorised faculty decision."
            ),
        },
        "assessment": assessment,
    }


def _case_curriculum_version_ids(
    db, case: StudentCase
) -> tuple[Optional[int], Optional[int]]:
    """Resolve (source, target) CurriculumVersion ids via linked offerings."""
    source_id: Optional[int] = None
    target_id: Optional[int] = None
    for record in case.records:
        version = record.course_version
        if version is None or version.curriculum_offering_id is None:
            continue
        offering = db.get(CurriculumCourse, version.curriculum_offering_id)
        if offering is None:
            continue
        if record.role == "source" and source_id is None:
            source_id = offering.curriculum_version_id
        elif record.role == "target" and target_id is None:
            target_id = offering.curriculum_version_id
    return source_id, target_id


def _curriculum_comparison(db, case: StudentCase) -> dict[str, Any]:
    """Semester-wise source→target curriculum comparison for the report."""
    source_id, target_id = _case_curriculum_version_ids(db, case)
    if source_id is None or target_id is None:
        return {
            "available": False,
            "reason": (
                "Curriculum versions could not be resolved from the case "
                "records (missing curriculum offerings)."
            ),
        }
    try:
        from app.services.curriculum_year_compare import get_or_compute

        comparison = get_or_compute(db, source_id, target_id)
    except Exception as exc:
        return {"available": False, "reason": f"Comparison unavailable: {exc}"}
    return {
        "available": True,
        **comparison,
        "basis": (
            "FULL-PROGRAMME curriculum totals computed from the curriculum "
            "structures (every semester, all courses) — these are curriculum "
            "requirement totals, NOT the student's credits. The student's "
            "recorded source credits, verified earned credits and "
            "faculty-approved transferable credits are reported separately "
            "in credit_context and never merge with these figures."
        ),
    }


def _credit_context(db, case: StudentCase) -> dict[str, Any]:
    """The student's OWN credit figures, explicitly separated from the
    full-programme curriculum totals in ``curriculum_comparison``."""
    from app.services.credit_metrics import compute_case_credit_metrics

    try:
        cm = compute_case_credit_metrics(db, case.id)
    except LookupError as exc:
        return {"available": False, "reason": str(exc)}
    metrics = dict(cm.get("metrics") or {})
    # Report layer replaces the single ambiguous "still required" figure with
    # two clearly separated ones (the underlying service metric is unchanged):
    # confirmed = requirement − faculty-approved only; projected = the
    # service's existing set-based remainder (requirement − potential −
    # approved, each target course subtracted at most once).
    req = float((metrics.get("target_requirement_credits") or {}).get("value") or 0.0)
    approved = float((metrics.get("faculty_approved_transferable_credits") or {}).get("value") or 0.0)
    projected = float((metrics.get("target_credits_still_required") or {}).get("value") or 0.0)
    metrics.pop("target_credits_still_required", None)
    # Credit-scope wording only — values are never touched: the requirement
    # covers the evaluated Semester 1–3 course requirements, not the full
    # degree programme.
    trm = metrics.get("target_requirement_credits")
    if isinstance(trm, dict):
        trm["label"] = "Target credits in evaluated Semesters 1–3"
    metrics["target_credits_still_required_confirmed"] = {
        "key": "target_credits_still_required_confirmed",
        "label": (
            "Target credits still required (confirmed — evaluated "
            "Semesters 1–3 scope, approved transfers only)"
        ),
        "value": round(max(req - approved, 0.0), 3),
        "unit": "credits",
        "definition": (
            "Evaluated Semesters 1–3 target requirement minus faculty-approved "
            "transfer credits only. Evidence-supported potential candidates are "
            "NOT subtracted because they are not approved."
        ),
        "basis": (
            "target_requirement_credits minus faculty_approved_transferable_credits, "
            "floored at 0; each target course counted once; evaluated Semesters 1–3 "
            "scope only (not the full degree programme)."
        ),
        "counts_as_earned": False,
    }
    metrics["target_credits_still_required_if_potential_approved"] = {
        "key": "target_credits_still_required_if_potential_approved",
        "label": (
            "Target credits still required (projected IF potential transfers "
            "approved — evaluated Semesters 1–3 scope)"
        ),
        "value": projected,
        "unit": "credits",
        "definition": (
            "Conditional projection over the evaluated Semesters 1–3 scope: "
            "target requirement minus potential minus approved transfers — "
            "assumes every evidence-supported candidate is later faculty-approved. "
            "Not a confirmed figure."
        ),
        "basis": (
            "Same single-subtraction set logic as the service's "
            "target_credits_still_required (each target course subtracted at "
            "most once); evaluated Semesters 1–3 scope only."
        ),
        "counts_as_earned": False,
    }
    approved_value = float(
        (metrics.get("faculty_approved_transferable_credits") or {}).get("value") or 0.0
    )
    approved_clause = (
        "faculty-approved transferable credits cover the courses recognised by "
        "the published decision and still require institutional confirmation"
        if approved_value > 0
        else "faculty-approved transferable credits stay 0 until an authorised "
        "faculty decision"
    )
    return {
        "available": True,
        "metrics": metrics,
        "supporting": cm.get("supporting") or {},
        "note": (
            "Student-level credit figures for THIS case only: recorded "
            "source-curriculum credits are the credit weights of courses the "
            "student actually took (not earned), verified earned credits "
            f"require verified pass evidence, and {approved_clause}. "
            "All target-requirement and remaining-credit figures "
            "apply to the evaluated Semesters 1–3 course requirements only — "
            "not the full degree programme (which is reported separately in "
            "curriculum_comparison). Remaining credits appear as two separate "
            "figures — confirmed (approved transfers only) and projected (if "
            "potential transfers were approved) — never one blended number, "
            "and each target course is subtracted at most once. Nothing here "
            "approves credit transfer."
        ),
    }


def _syllabus_outcome_analysis(db, case: StudentCase) -> dict[str, Any]:
    """Per-record detailed-syllabus linkage state (Semester 3 vs structure-only)."""
    sides: dict[str, list[dict[str, Any]]] = {"source": [], "target": []}
    from app.services.syllabus_linkage import syllabus_course_for_version

    for record in case.records:
        version = record.course_version
        code = None
        title = None
        if version is not None:
            code = version.course.course_code if version.course else None
            title = version.title or (
                version.course.title if version.course else None
            )
        entry: dict[str, Any] = {
            "role": record.role,
            "course_code": code,
            "title": title,
            "semester": None,
            "linked": False,
            "verified": record.verified,
        }
        if version is not None:
            linked = syllabus_course_for_version(db, version)
            if linked is not None:
                document = linked.document
                entry.update(
                    {
                        "linked": True,
                        "semester": linked.semester_number,
                        "authority_class": linked.authority_class,
                        "provisional": linked.authority_class.startswith(
                            "ai_reconstructed"
                        ),
                        "document_year": document.year if document else None,
                        "file_name": document.file_name if document else None,
                        "structure_match_status": linked.structure_match_status,
                        "syllabus_outcome_count": len(linked.outcomes),
                        "module_count": len(linked.modules),
                        "analysis_outcome_count": len(version.outcomes),
                    }
                )
            else:
                entry["reason"] = (
                    "Detailed syllabus / learning outcomes unavailable "
                    "(structure-only record)."
                )
        sides.setdefault(record.role, []).append(entry)

    source_courses = sides.get("source", [])
    target_courses = sides.get("target", [])
    _linked = [c for c in source_courses + target_courses if c.get("linked")]
    _prov = sum(1 for c in _linked if c.get("provisional"))
    _semesters = sorted({c.get("semester") for c in _linked if c.get("semester") is not None})
    return {
        "source_courses": source_courses,
        "target_courses": target_courses,
        "linked_source_count": sum(1 for c in source_courses if c.get("linked")),
        "linked_target_count": sum(1 for c in target_courses if c.get("linked")),
        "note": (
            f"Detailed syllabus is linked for {len(_linked)} course(s)"
            + (f" (semesters {', '.join(str(s) for s in _semesters)})" if _semesters else "")
            + ". Unlinked records are structure-only: no detailed syllabus "
            "is ever fabricated for them."
        ),
        "provisional_warning": (
            f"{_prov} linked course(s) come from provisional/reconstructed "
            "documents — not university verified."
            if _prov
            else "No provisional syllabus detail is linked for this case."
        ),
    }


def _student_learning_gaps(db, case: StudentCase) -> dict[str, Any]:
    """Potential learning gaps per student record (read-only, advisory)."""
    source_id, target_id = _case_curriculum_version_ids(db, case)
    if source_id is None or target_id is None:
        return {
            "available": False,
            "reason": (
                "Curriculum versions could not be resolved from the case "
                "records (missing curriculum offerings)."
            ),
        }
    try:
        from app.services.student_gap_service import compute_student_gaps

        gaps = compute_student_gaps(db, case.id, source_id, target_id)
    except Exception as exc:
        return {"available": False, "reason": f"Gap analysis unavailable: {exc}"}
    return {"available": True, **gaps}


def _research_provenance(
    db, case: StudentCase, analysis: Optional[Analysis], syllabus: dict[str, Any]
) -> dict[str, Any]:
    """Honest provenance of the evidence behind this report.

    Counts only what is actually stored (evidence states, reviewer strings,
    assessment notes, syllabus authority classes). Anything unrecorded stays
    unknown/unattested — never inferred.
    """
    from collections import Counter

    states: Counter = Counter()
    provs: Counter = Counter()
    pass_ct: Counter = Counter()
    ev_rows = 0
    inst_auth = 0
    for r in case.records:
        ev = r.evidence
        if ev is None:
            continue
        ev_rows += 1
        states[ev.verification_state or "unknown"] += 1
        provs[ev.provenance or "unknown"] += 1
        pass_ct[ev.pass_status or "no_grade_printed"] += 1
        if ev.verification_state == "institution_verified":
            inst_auth += 1

    prereq_total = 0
    prereq_simulated = 0
    reviewers: set[str] = set()
    if analysis is not None:
        for p in analysis.pairs:
            for a in p.prerequisite_assessments:
                prereq_total += 1
                rv = (a.reviewer or "").strip()
                if rv:
                    reviewers.add(rv)
                low = rv.casefold()
                if "simulat" in low or "research demonstration" in low:
                    prereq_simulated += 1

    asm_total = len(case.assessments)
    asm_test_only = 0
    for a in case.assessments:
        if "test only" in (a.evidence_notes or "").casefold() or "simulat" in (
            a.reviewer or ""
        ).casefold():
            asm_test_only += 1

    linked = list(syllabus.get("source_courses") or []) + list(
        syllabus.get("target_courses") or []
    )
    linked_n = sum(1 for e in linked if e.get("linked"))
    provisional_n = sum(
        1 for e in linked if e.get("linked") and e.get("provisional")
    )
    rec_total = len(case.records)
    return {
        "evidence_rows": ev_rows,
        "records_without_evidence": rec_total - ev_rows,
        "evidence_states": dict(states),
        "evidence_provenances": dict(provs),
        "pass_status_counts": dict(pass_ct),
        "institution_authenticated_rows": inst_auth,
        "record_verified_flag": {
            "verified": sum(1 for r in case.records if r.verified),
            "total": rec_total,
            "note": (
                "AcademicRecord.verified is an operational demo flag — NOT "
                "independent university authentication of the result. Grades "
                "are reported only from linked marksheet evidence with its "
                "stored provenance/state."
            ),
        },
        "prerequisite_decisions": {
            "total": prereq_total,
            "simulated": prereq_simulated,
            "reviewers": sorted(reviewers),
            "note": (
                "Reviewer decisions are labelled exactly as stored; simulated / "
                "research-demonstration reviewers are never presented as "
                "institutional faculty decisions."
            ),
        },
        "competency_assessments": {
            "total": asm_total,
            "test_only": asm_test_only,
            "note": (
                "TEST ONLY / simulated assessments demonstrate the equations; "
                "they are not institutional validations of a student's competency."
            ),
        },
        "syllabus_authority": {
            "linked_rows": linked_n,
            "provisional": provisional_n,
            "provisional_2026": provisional_n,
            "official": linked_n - provisional_n,
            "note": (
                "Only stored authority classes are reported: "
                f"{provisional_n} of {linked_n} linked course(s) come from "
                "provisional/reconstructed documents and are never university "
                "verified; the remainder are stored as official."
            ),
        },
        "note": (
            "Provenance is reported only where it is stored; anything "
            "unrecorded is shown as unknown/unattested rather than inferred."
        ),
    }


def case_report_payload(db, case: StudentCase, analysis_id: Optional[int] = None) -> dict[str, Any]:
    analysis: Optional[Analysis] = None
    if analysis_id is not None:
        analysis = next((a for a in case.analyses if a.id == analysis_id), None)
    if analysis is None:
        analysis = case.analyses[-1] if case.analyses else None

    records = []
    for r in case.records:
        cv = r.course_version
        ev = r.evidence
        records.append(
            {
                "role": r.role,
                "course_code": cv.course.course_code if cv and cv.course else None,
                "title": cv.course.title if cv and cv.course else None,
                "institution": cv.course.institution if cv and cv.course else None,
                "credits": cv.credits if cv else None,
                "workload_hours": cv.total_workload_hours if cv else None,
                # Grade comes ONLY from linked marksheet evidence — never from
                # curriculum metadata and never inferred. Target records without
                # evidence are "not recorded".
                "grade": ev.letter_grade if ev is not None else None,
                "grade_point": ev.grade_point if ev is not None else None,
                "pass_status": ev.pass_status if ev is not None else None,
                "has_evidence": ev is not None,
                "evidence_provenance": ev.provenance if ev is not None else None,
                "evidence_verification_state": ev.verification_state if ev is not None else None,
                "evidence_source": ev.source_filename if ev is not None else None,
                "curriculum_version": cv.curriculum_version if cv else None,
                # Operational demo flag — explicitly NOT institutional
                # authentication of the result (see research_provenance).
                "verified": r.verified,
            }
        )
    mappings = []
    if analysis:
        for m in analysis.outcome_mappings:
            mappings.append(
                {
                    "pair_id": m.pair_id,
                    "target_outcome_id": m.target_outcome_id,
                    "source_outcome_id": m.source_outcome_id,
                    "similarity": m.similarity,
                    "coverage_status": m.coverage_status,
                    "covered_flag": m.covered_flag,
                    "weight": m.importance_weight,
                    "notes": m.reviewer_notes,
                }
            )
    def _gap_course(g: CompetencyGap) -> tuple[Optional[str], Optional[str]]:
        if not g.requirement_id:
            return None, None
        req = db.get(CompetencyRequirement, g.requirement_id)
        if req is None:
            return None, None
        cv = db.get(CourseVersion, req.course_version_id)
        if cv is None:
            return None, None
        code = getattr(cv.course, "course_code", None)
        title = getattr(cv, "title", None) or getattr(cv.course, "title", None)
        return code, title

    gaps = []
    for g in case.competency_gaps:
        if analysis is not None and g.analysis_id != analysis.id:
            continue
        g_course_code, g_course_title = _gap_course(g)
        gaps.append(
            {
                "competency": g.competency.name if g.competency else str(g.competency_id),
                "competency_code": g.competency.code if g.competency else None,
                "course_code": g_course_code,
                "course_title": g_course_title,
                "required": g.required_level,
                "demonstrated": g.demonstrated_level,
                "status": g.gap_status,
                "gap_status": g.gap_status,
                "raw_gap": g.raw_gap,
                "severity": g.normalized_severity,
                "priority": g.priority_score,
                "validation_status": g.validation_status,
                "analysis_id": g.analysis_id,
            }
        )
    plans = []
    for p in case.recovery_plans:
        if analysis is not None and p.analysis_id != analysis.id:
            continue
        plans.append(
            {
                "id": p.id,
                "analysis_id": p.analysis_id,
                "status": p.status,
                "summary": p.summary,
                "items": [
                    {
                        "title": i.title,
                        "activity_type": i.activity_type,
                        "priority": i.priority_score,
                        "rationale": i.rationale,
                        "completion_status": i.completion_status,
                    }
                    for i in p.items
                ],
            }
        )
    assessments = [
        {
            "competency": a.competency.name if a.competency else str(a.competency_id),
            "type": a.assessment_type,
            "proficiency": a.demonstrated_proficiency,
            "outcome": a.validation_outcome,
            "reviewer": a.reviewer,
            "date": a.assessment_date,
        }
        for a in case.assessments
    ]

    equations = _equation_rows(db, case, analysis)
    matches = _course_matches(analysis)
    topics = _recovery_topics(db, case, analysis)
    reentry = _reentry_assessment(db, case, analysis, equations, matches)
    syllabus = _syllabus_outcome_analysis(db, case)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "disclaimer": (
            "Research prototype decision-support report. Not an official credit-transfer "
            "approval, admission or re-entry decision. Final decisions rest with authorised "
            "academic staff. Thresholds/weights are unvalidated defaults. "
            "Demo data (if flagged) is illustrative only."
        ),
        "scope": {
            "case_id": case.id,
            "case_code": case.case_code,
            "analysis_id": analysis.id if analysis else None,
            "same_case_across_steps": True,
        },
        "case": {
            "case_code": case.case_code,
            "name_or_alias": _display_name(case),
            "anonymized": case.anonymized,
            "previous_institution": case.previous_institution,
            "target_institution": case.target_institution,
            "programme": case.programme,
            "discipline": case.discipline,
            "interruption_months": case.interruption_months,
            "source_curriculum_version": case.source_curriculum_version,
            "target_curriculum_version": case.target_curriculum_version,
            "status": case.status,
            "is_illustrative_demo": case.is_illustrative_demo,
        },
        "records": records,
        "analysis": {
            "id": analysis.id if analysis else None,
            "policy_status": analysis.policy_status if analysis else None,
            "policy_detail": _loads(analysis.policy_detail_json) if analysis else None,
            "workload": _loads(analysis.workload_json) if analysis else None,
            "semantic": _loads(analysis.semantic_json) if analysis else None,
            "coverage": _loads(analysis.coverage_json) if analysis else None,
            "equivalence": _loads(analysis.equivalence_json) if analysis else None,
            "recommendation_category": analysis.recommendation_category if analysis else None,
            "recommendation_rationale": analysis.recommendation_rationale if analysis else None,
            "active_semantic_method": analysis.active_semantic_method if analysis else None,
            "outcome_mappings": mappings,
        },
        "equations": equations,
        "equations_scope": _equations_scope(analysis),
        "course_matches": matches,
        "curriculum_comparison": _curriculum_comparison(db, case),
        "credit_context": _credit_context(db, case),
        "syllabus_outcome_analysis": syllabus,
        "research_provenance": _research_provenance(db, case, analysis, syllabus),
        "student_learning_gaps": _student_learning_gaps(db, case),
        "recovery_topics": topics,
        "reentry_assessment": reentry,
        "competency_gaps": gaps,
        "recovery_plans": plans,
        "assessments": assessments,
        "ai_provisional": _ai_provisional_summary(db, analysis),
        "sem3_summary": _sem3_readiness(db, analysis),
    }


def _sem3_readiness(db, analysis) -> Optional[dict[str, Any]]:
    """Stored Semester-3 readiness summary from the latest stored AI run.

    Read-only: the exact summary_json the AI pipeline persisted for this
    analysis is returned as-is. Nothing is recomputed, defaulted or fabricated.
    """
    if analysis is None:
        return None
    run = (
        db.query(AIPipelineRun)
        .filter_by(analysis_id=analysis.id)
        .order_by(AIPipelineRun.created_at.desc())
        .first()
    )
    if run is None or not run.summary_json:
        return None
    blob = _loads(run.summary_json)
    return blob.get("sem3_summary") if isinstance(blob, dict) else None


def _ai_provisional_pairs(db, analysis) -> dict[str, dict[str, Any]]:
    """Stored AI-provisional per-pair bounds keyed by pair_code.

    Read-only: built from the eq5_ai_provisional suggestions the pipeline
    already stored. Eq.3 bounds come from the suggestion's stored
    AI-provisional pair-specific S_lo factor; the Eq.4 pair range is DISPLAYED
    using the engine relation gap = 1 − coverage over those stored bounds
    (bounds are never written back and strict Eq.4 is untouched).
    """
    out: dict[str, dict[str, Any]] = {}
    if analysis is None:
        return out
    rows = (
        db.query(AISuggestion)
        .filter_by(analysis_id=analysis.id, kind="eq5_ai_provisional")
        .all()
    )
    for s in rows:
        payload = _loads(s.payload_json)
        if not isinstance(payload, dict):
            continue
        pc = payload.get("pair_code")
        if not pc:
            continue
        factors = payload.get("factors") or {}
        slo = factors.get("S_lo") if isinstance(factors, dict) else None
        lo = slo.get("lower") if isinstance(slo, dict) else None
        hi = slo.get("upper") if isinstance(slo, dict) else None
        sem = factors.get("S_sem") if isinstance(factors, dict) else None
        cog = factors.get("S_cog") if isinstance(factors, dict) else None
        entry = out.setdefault(pc, {})
        entry.update(
            {
                "eq3_lower": lo,
                "eq3_upper": hi,
                "eq3_resolved": slo.get("resolved") if isinstance(slo, dict) else None,
                "eq3_total": slo.get("total") if isinstance(slo, dict) else None,
                "eq2_value": sem.get("value") if isinstance(sem, dict) else None,
                "cog_value": cog.get("value") if isinstance(cog, dict) else None,
                "eq5_state": payload.get("state"),
                "eq5_lower": payload.get("score_lower"),
                "eq5_upper": payload.get("score_upper"),
                "missing_factors": payload.get("missing_factors") or [],
            }
        )
        # Eq.4 pair range: engine relation gap = 1 − coverage over stored bounds.
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            entry["eq4_lower"] = max(0.0, 1 - hi)
            entry["eq4_upper"] = min(1.0, 1 - lo)
    return out


def _ai_provisional_summary(db, analysis) -> dict[str, Any]:
    """AI-provisional suggestions stored separately from human decisions."""
    if analysis is None:
        return {"run": None, "suggestion_count": 0, "eq5_pairwise": {}}
    run = db.query(AIPipelineRun).filter_by(analysis_id=analysis.id).first()
    n = db.query(AISuggestion).filter_by(analysis_id=analysis.id).count()
    rows = db.query(AISuggestion).filter_by(
        analysis_id=analysis.id, kind="eq5_ai_provisional"
    ).all()
    provisional: list[dict[str, Any]] = []
    insufficient = 0
    evidence_qualified = 0
    for s in rows:
        payload = json.loads(s.payload_json) if s.payload_json else {}
        state = payload.get("state")
        if state == "evidence_supported_complete":
            evidence_qualified += 1
        if state == "provisional_estimate":
            provisional.append(
                {
                    "pair_code": payload.get("pair_code"),
                    "score": payload.get("score"),
                    "score_lower": payload.get("score_lower"),
                    "score_upper": payload.get("score_upper"),
                    "score_basis": payload.get("score_basis"),
                }
            )
        elif state == "insufficient_evidence":
            insufficient += 1
    return {
        "run": {
            "semantic_method": run.semantic_method if run else None,
            "semantic_model": run.semantic_model if run else None,
            "status": run.status if run else None,
            "warnings": json.loads(run.warnings_json) if run and run.warnings_json else [],
        },
        "suggestion_count": n,
        "eq5_pairwise": {
            "provisional_estimates": provisional,
            "provisional_count": len(provisional),
            "insufficient_count": insufficient,
            "evidence_qualified_count": evidence_qualified,
            "note": (
                "AI-provisional pairwise Eq.5 estimates are advisory analytical "
                "signals stored separately from human-reviewed results. They are "
                "NOT transfer approvals and never qualify a pair."
            ),
        },
    }


def report_csv_bytes(payload: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["section", "field", "value"])
    c = payload["case"]
    for k, v in c.items():
        w.writerow(["case", k, v])
    a = payload.get("analysis") or {}
    w.writerow(["analysis", "recommendation_category", a.get("recommendation_category")])
    w.writerow(["analysis", "policy_status", a.get("policy_status")])
    w.writerow(["analysis", "semantic_method", a.get("active_semantic_method")])
    eq = a.get("equivalence") or {}
    e5 = eq.get("equation5") or {}
    w.writerow(["eq5", "status", e5.get("status")])
    w.writerow(["eq5", "value", e5.get("value")])
    esc = payload.get("equations_scope") or {}
    w.writerow(["equations_scope", "type", esc.get("type")])
    w.writerow(
        [
            "equations_scope",
            "pair",
            f"{esc.get('source_code')}->{esc.get('target_code')}",
        ]
    )
    w.writerow(["equations_scope", "note", esc.get("note")])
    for e in payload.get("equations", []):
        scope = e.get("scope") or {}
        w.writerow(
            [
                "equation",
                e.get("equation"),
                f"status={e.get('status')}; value={e.get('value')}; "
                f"severity={e.get('severity')}; scope={scope.get('type')}; "
                f"reason={e.get('reason')}",
            ]
        )
        if e.get("equation") == "eq6_competency_gap":
            for row in e.get("rows") or []:
                w.writerow(
                    [
                        "eq6_row",
                        row.get("competency"),
                        f"raw_gap={row.get('raw_gap')}; severity={row.get('severity')}; "
                        f"gap_status={row.get('gap_status')}; "
                        f"validation={row.get('validation_status')}",
                    ]
                )
        if e.get("equation") == "eq7_recovery_priority":
            for row in e.get("rows") or []:
                w.writerow(
                    [
                        "eq7_row",
                        row.get("competency"),
                        f"gap_priority={row.get('gap_priority')}; "
                        f"plan_priority={row.get('plan_priority')}; "
                        f"plan_item={row.get('plan_item')}",
                    ]
                )
    for r in payload.get("records", []):
        w.writerow(
            [
                "record",
                f"{r.get('role')}:{r.get('course_code')}",
                f"grade={r.get('grade')}; grade_point={r.get('grade_point')}; "
                f"pass={r.get('pass_status')}; evidence={r.get('evidence_provenance')}; "
                f"evidence_state={r.get('evidence_verification_state')}; "
                f"record_flag_verified={r.get('verified')}",
            ]
        )
    prov = payload.get("research_provenance") or {}
    for k, v in prov.items():
        w.writerow(
            [
                "research_provenance",
                k,
                v if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False),
            ]
        )
    for m in payload.get("course_matches", []):
        w.writerow(
            [
                "course_match",
                f"{m.get('source_code')}->{m.get('target_code')}",
                f"tier={m.get('tier')}; pair_status={m.get('pair_status')}; eq5={m.get('eq5', {}).get('status')}; recommendation={m.get('recommendation_category')}; auto_approved={m.get('auto_approved')}",
            ]
        )
    comparison = payload.get("curriculum_comparison") or {}
    w.writerow(["curriculum_comparison", "available", comparison.get("available")])
    if not comparison.get("available"):
        w.writerow(
            ["curriculum_comparison", "reason", comparison.get("reason")]
        )
    else:
        for k, v in (comparison.get("totals") or {}).items():
            w.writerow(["curriculum_comparison_totals", k, v])
        w.writerow(
            ["curriculum_comparison", "basis", comparison.get("basis")]
        )
    credit_ctx = payload.get("credit_context") or {}
    w.writerow(["credit_context", "available", credit_ctx.get("available")])
    if credit_ctx.get("available"):
        for k, m in (credit_ctx.get("metrics") or {}).items():
            w.writerow(
                [
                    "credit_context_metric",
                    k,
                    f"label={(m or {}).get('label')}; value={(m or {}).get('value')}",
                ]
            )
    syllabus = payload.get("syllabus_outcome_analysis") or {}
    w.writerow(
        [
            "syllabus_outcome_analysis",
            "linked_courses",
            f"source={syllabus.get('linked_source_count')}; "
            f"target={syllabus.get('linked_target_count')}",
        ]
    )
    for entry in list(syllabus.get("source_courses") or []) + list(
        syllabus.get("target_courses") or []
    ):
        w.writerow(
            [
                "syllabus_course",
                f"{entry.get('role')}:{entry.get('course_code')}",
                f"linked={entry.get('linked')}; "
                f"authority={entry.get('authority_class')}; "
                f"provisional={entry.get('provisional')}; "
                f"outcomes={entry.get('syllabus_outcome_count')}",
            ]
        )
    gaps = payload.get("student_learning_gaps") or {}
    w.writerow(["student_learning_gaps", "available", gaps.get("available")])
    w.writerow(
        [
            "student_learning_gaps",
            "potentially_equivalent_label",
            "matching hypotheses — source courses with an advisory mapping; "
            "NOT equivalences and NOT credits",
        ]
    )
    summary = gaps.get("summary") or {}
    for key in (
        "potentially_equivalent",
        "unmatched_previous_courses",
        "new_target_requirements",
        "failed_incomplete",
        "insufficient_evidence",
    ):
        if key in summary:
            w.writerow(["student_learning_gap_count", key, summary[key]])
    w.writerow(
        ["student_learning_gaps", "faculty_approval_required",
         gaps.get("faculty_approval_required")]
    )
    w.writerow(
        ["student_learning_gaps", "auto_approved", gaps.get("auto_approved")]
    )
    for g in payload.get("competency_gaps", []):
        w.writerow(
            [
                "competency_gap",
                g.get("competency"),
                f"status={g.get('status')}; raw_gap={g.get('raw_gap')}; priority={g.get('priority')}",
            ]
        )
    for item in (payload.get("recovery_plans") or [{}])[-1].get("items", []) if payload.get("recovery_plans") else []:
        w.writerow(["recovery_item", item.get("title"), item.get("completion_status")])
    reentry = payload.get("reentry_assessment") or {}
    w.writerow(["reentry", "status", reentry.get("status")])
    w.writerow(["reentry", "conditions_met", f"{reentry.get('conditions_met')}/{reentry.get('conditions_total')}"])
    w.writerow(
        [
            "reentry",
            "institutionally_confirmed_met",
            reentry.get("institutionally_confirmed_met"),
        ]
    )
    ap = reentry.get("academic_position") or {}
    w.writerow(["reentry", "target_requirement_credits", ap.get("target_requirement_credits")])
    w.writerow(
        [
            "reentry",
            "target_credits_still_required_confirmed",
            ap.get("target_credits_still_required_confirmed"),
        ]
    )
    w.writerow(
        [
            "reentry",
            "target_credits_still_required_if_potential_approved",
            ap.get("target_credits_still_required_if_potential_approved"),
        ]
    )
    for cond in reentry.get("conditions", []):
        w.writerow(
            [
                "reentry_condition",
                cond.get("id"),
                f"met={cond.get('met')}; basis={cond.get('basis')}; "
                f"evidence={cond.get('evidence')}",
            ]
        )
    return buf.getvalue().encode("utf-8")


def report_pdf_bytes(payload: dict[str, Any], *, public: bool = False) -> bytes:
    """Maximum two-page Academic Recovery Executive Report (Platypus).

    Concise supervisor-facing summary for the selected case/analysis — NOT a
    technical audit (full detail stays on the website and in the CSV).
    ``public=True`` renders the sharing-safe copy: pseudonym instead of the
    student's name everywhere (body, headers, metadata) — stored identity is
    never touched.
    """
    import re as _re
    from xml.sax.saxutils import escape as _esc

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    width, height = A4
    lm = rm = 14 * mm
    tm = 13 * mm
    bm = 15 * mm
    cw = width - lm - rm
    content_mm = cw / mm

    ink = colors.HexColor("#1F2933")
    accent = colors.HexColor("#2F3E4E")
    muted = colors.HexColor("#5B6770")
    rule = colors.HexColor("#C7CFD6")
    alt = colors.HexColor("#F3F5F8")
    boxbg = colors.HexColor("#EDF1F5")

    ss = getSampleStyleSheet()
    st_title = ParagraphStyle("x_title", parent=ss["Title"], fontName="Helvetica-Bold",
                              fontSize=15, leading=18, textColor=accent, alignment=TA_LEFT,
                              spaceAfter=2)
    st_sub = ParagraphStyle("x_sub", fontName="Helvetica-Oblique", fontSize=8.6, leading=11,
                            textColor=muted, spaceAfter=4)
    st_h = ParagraphStyle("x_h", fontName="Helvetica-Bold", fontSize=10, leading=12.5,
                          textColor=accent, spaceBefore=7, spaceAfter=3, keepWithNext=True)
    st_body = ParagraphStyle("x_body", fontName="Helvetica", fontSize=8.4, leading=10.8,
                             textColor=ink, spaceAfter=3)
    st_bodyb = ParagraphStyle("x_bodyb", parent=st_body, fontName="Helvetica-Bold")
    st_small = ParagraphStyle("x_small", fontName="Helvetica", fontSize=7, leading=8.6,
                              textColor=muted, spaceAfter=2)
    st_cell = ParagraphStyle("x_cell", fontName="Helvetica", fontSize=7.4, leading=9.2,
                             textColor=ink)
    st_cellb = ParagraphStyle("x_cellb", parent=st_cell, fontName="Helvetica-Bold")
    st_th = ParagraphStyle("x_th", fontName="Helvetica-Bold", fontSize=7.4, leading=9,
                           textColor=colors.white)

    def P(text: Any, style=st_body) -> Paragraph:
        return Paragraph(_esc(str(text)), style)

    def num(v: Any) -> str:
        if isinstance(v, float):
            return f"{v:.1f}" if v.is_integer() else str(v)
        return str(v)

    def F(v: Any, none: str = "Not available") -> str:
        if v is None:
            return none
        if v is True:
            return "Yes"
        if v is False:
            return "No"
        if isinstance(v, float):
            return num(v)
        if isinstance(v, dict):
            return "; ".join(f"{k}: {F(x, none=none)}" for k, x in v.items()) or none
        if isinstance(v, (list, tuple)):
            return ", ".join(F(x, none=none) for x in v) or none
        return str(v)

    def tok(v: Any) -> str:
        return str(v).replace("_", " ") if v is not None else "Not available"

    def no_none(s: Any) -> str:
        s = _re.sub(r"value=None", "value not computed", str(s))
        return _re.sub(r"\bNone\b", "not recorded", s)

    def td(*cells: Any) -> list:
        return [c if isinstance(c, Paragraph) else Paragraph(_esc(F(c)), st_cell)
                for c in cells]

    def th(*cells: Any) -> list:
        return [Paragraph(_esc(str(c)), st_th) for c in cells]

    def table(header, rows, widths_mm):
        data = ([th(*header)] if header else []) + list(rows)
        t = Table(data, colWidths=[w * mm for w in widths_mm],
                  repeatRows=1 if header else 0, hAlign="LEFT")
        cmds = [
            ("GRID", (0, 0), (-1, -1), 0.4, rule),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]
        if header:
            cmds += [("BACKGROUND", (0, 0), (-1, 0), accent),
                     ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, alt])]
        t.setStyle(TableStyle(cmds))
        return t

    def kv(pairs, w1: float = 40.0):
        rows = [[Paragraph(_esc(k) + ":", st_cellb), Paragraph(_esc(F(v)), st_cell)]
                for k, v in pairs]
        t = Table(rows, colWidths=[w1 * mm, (content_mm - w1) * mm], hAlign="LEFT")
        t.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, rule),
            ("BACKGROUND", (0, 0), (0, -1), alt),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        return t

    # --- pre-read payload (read-only) -----------------------------------
    scope = payload.get("scope") or {}
    case_code = F(scope.get("case_code"), none="—")
    aid_txt = F(scope.get("analysis_id"), none="—")
    if public:
        payload = dict(payload)
        _cp = dict(payload.get("case") or {})
        _cp["name_or_alias"] = f"Pseudonymised student ({case_code})"
        payload["case"] = _cp
    try:
        gen_txt = datetime.fromisoformat(str(payload.get("generated_at"))).strftime(
            "%d %B %Y, %H:%M UTC")
    except ValueError:
        gen_txt = F(payload.get("generated_at"))

    c = payload.get("case") or {}
    records = payload.get("records") or []
    ap = (payload.get("reentry_assessment") or {}).get("academic_position") or {}
    re_ = payload.get("reentry_assessment") or {}
    eqs = payload.get("equations") or []
    eq_by = {e["equation"]: e for e in eqs}
    escope = payload.get("equations_scope") or {}
    a = payload.get("analysis") or {}
    prov = payload.get("research_provenance") or {}
    matches = payload.get("course_matches") or []
    gaps = payload.get("competency_gaps") or []
    topics = payload.get("recovery_topics") or []
    src_cvs = sorted({r.get("curriculum_version") for r in records
                      if r.get("role") == "source" and r.get("curriculum_version")})
    tgt_cvs = sorted({r.get("curriculum_version") for r in records
                      if r.get("role") == "target" and r.get("curriculum_version")})

    src_recs = [r for r in records if r.get("role") == "source"]
    src_with_ev = [r for r in src_recs if r.get("has_evidence")]
    ev_rows = prov.get("evidence_rows")
    auth_rows = prov.get("institution_authenticated_rows")
    demo_flags = (prov.get("record_verified_flag") or {}).get("verified")
    ca = prov.get("competency_assessments") or {}
    pdx = prov.get("prerequisite_decisions") or {}
    sax = prov.get("syllabus_authority") or {}
    pol = a.get("policy_status")

    def assessed(g: dict) -> bool:
        return g.get("demonstrated") is not None

    gaps_assessed = [g for g in gaps if assessed(g)]
    gaps_un = [g for g in gaps if not assessed(g)]
    ev_supported = [m for m in matches if m.get("pair_status") == "evidence_supported"]
    topics_sorted = sorted(topics, key=lambda t: (t.get("priority_score") or 0),
                           reverse=True)
    unmet = [cd for cd in re_.get("conditions", []) if not cd.get("met")]

    def cond_plain(cd: dict) -> str:
        """Plain-English condition explanation for non-technical readers."""
        cid = cd.get("id")
        if cid == "policy_gate":
            s = ("Institutional re-entry rules have been confirmed for this "
                 "analysis." if cd.get("met")
                 else "Institutional re-entry rules have not been confirmed.")
        elif cid == "verified_pass_evidence":
            s = ("Student's prior credits have demo-reviewed marksheet evidence, "
                 "not university authentication.")
        elif cid == "qualified_equivalence":
            n = len(ev_supported)
            s = ("One course pair shows evidence-supported similarity, awaiting "
                 "faculty review." if n == 1 else
                 f"{n} course pairs show evidence-supported similarity, awaiting "
                 "faculty review.")
        elif cid == "outcome_coverage_resolved":
            s = (f"{cd.get('unresolved_mappings', 0)} learning-outcome mappings "
                 "still require review. "
                 f"analysis-wide Eq.3 = {tok(cd.get('analysis_eq3_status'))} "
                 f"({F(cd.get('analysis_eq3_value'), none='not computed')}); "
                 f"selected-pair Eq.3 = {tok(cd.get('pair_eq3_status'))} "
                 f"({F(cd.get('pair_eq3_value'), none='not computed')}) — pair "
                 "scope only, does not resolve analysis-wide coverage.")
        elif cid == "competency_gaps_assessed":
            n_test = (prov.get("competency_assessments") or {}).get("test_only")
            s = (f"{F(n_test, none='0')} simulated competency assessment(s) "
                 "recorded (TEST ONLY — research demonstration, not university "
                 "validation).")
        else:
            s = "A proposed recovery plan was generated."
        if cd.get("basis") == "research_demo":
            s += " (research demonstration)"
        return s

    def story() -> list:
        S: list = []

        # ================= PAGE 1 =====================================
        S.append(P("Academic Recovery Executive Report", st_title))
        S.append(P(
            "Research prototype — decision support for academic supervision. "
            "Not an official credit-transfer approval, admission or re-entry decision.",
            st_sub))
        if public:
            S.append(P("PUBLIC COPY — direct personal identifiers removed; student "
                       "shown as a pseudonym tied to the case code.", st_bodyb))
        S.append(kv([
            ("Case", case_code),
            ("Selected analysis", aid_txt),
            ("Generated", gen_txt),
            ("Designation",
             "Research prototype (TEST-ONLY simulation where flagged)"
             + (" · PUBLIC copy for research sharing" if public
                else " · INTERNAL copy (contains student details)")),
        ], w1=34))
        S.append(P(
            f"Scope: case {case_code} / analysis {aid_txt} (same case across every step)",
            st_bodyb))
        disc = Table([[P(payload.get("disclaimer", ""), st_small)]], colWidths=[cw])
        disc.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), boxbg),
            ("BOX", (0, 0), (-1, -1), 0.7, accent),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        S.append(disc)

        S.append(P("1. Student background", st_h))
        S.append(kv([
            ("Student", c.get("name_or_alias")),
            ("Previous institution → target", f"{F(c.get('previous_institution'))} → "
                                              f"{F(_display_institution(c.get('target_institution')))}"),
            ("Programme", c.get("programme")),
            ("Study interruption", f"{F(c.get('interruption_months'))} months"
                                   if c.get("interruption_months") is not None
                                   else "Not available"),
            ("Source curriculum (case profile)", c.get("source_curriculum_version")),
            ("Source curriculum in linked records",
             ", ".join(src_cvs) or "Not available"),
            ("Target curriculum (case profile)", c.get("target_curriculum_version")),
            ("Target curriculum in linked records",
             ", ".join(tgt_cvs) or "Not available"),
        ], w1=46))

        S.append(P("2. Academic history (previous institution)", st_h))
        if src_recs:
            S.append(P(
                f"Studied {len(src_recs)} source course(s); "
                f"{len(src_with_ev)} carry marksheet-transcribed evidence. "
                f"Recorded source-curriculum credit weight: "
                f"{F((payload.get('credit_context') or {}).get('metrics', {}).get(
                    'source_curriculum_credits', {}).get('value'))} credits studied "
                "(weights of courses taken — not earned grades). "
                f"Demo-verified earned credits: {F(ap.get('verified_earned_credits'))}.",
                st_body))
        else:
            S.append(P("Not available", st_body))

        S.append(P("3. Course comparison", st_h))
        approved_credits = ap.get("faculty_approved_transferable_credits")
        if isinstance(approved_credits, (int, float)) and float(approved_credits) > 0:
            approval_sentence = (
                f"{F(approved_credits)} credit(s) are approved by the published "
                "decision; every other candidate below is still awaiting a "
                "faculty decision."
            )
        else:
            approval_sentence = "No transfers are approved yet."
        S.append(P(
            f"{len(matches)} candidate course match(es) evaluated; "
            f"{len(ev_supported)} of them "
            f"{'is' if len(ev_supported) == 1 else 'are'} an evidence-supported "
            "candidate (pair similarity backed by transcript/syllabus evidence). "
            f"{approval_sentence}",
            st_body))
        src_p, tgt_p = escope.get("source_code"), escope.get("target_code")
        if src_p and tgt_p:
            if escope.get("type") == "selected_pair":
                S.append(P(
                    f"Representative pair: {src_p} (previous institution) → "
                    f"{tgt_p} (target institution). Evidence supports substantial but "
                    "incomplete similarity between the two courses, based on recorded "
                    "transcripts and syllabus; the target detailed syllabus is "
                    "provisional, and faculty approval is required before any credit "
                    "is granted.",
                    st_body))
            else:
                S.append(P(
                    f"Representative pair (evidence-rich example only): {src_p} "
                    f"(previous institution) → {tgt_p} (target institution). "
                    "No pair in this analysis has all Eq.1–Eq.5 ok, so this pair is "
                    "shown only because it stores the most evidence components — it "
                    "is NOT a qualified, approved or transferable match. The target "
                    "detailed syllabus is provisional and faculty approval is "
                    "required before any credit is granted.",
                    st_body))
        else:
            S.append(P(
                "Representative pair: Not available — no pair in this analysis "
                "stores any Eq.1–Eq.5 component, so no example pair can be shown.",
                st_body))

        S.append(P("4. Credit snapshot (evaluated Semesters 1–3 scope)", st_h))
        S.append(table(
            ["Measure", "Credits", "Meaning"],
            [
                td("Demo-verified earned source credits", F(ap.get("verified_earned_credits")),
                   "records with printed pass grades (demo verification)"),
                td("Potential transferable (NOT approved)",
                   F(ap.get("potential_transferable_credits")),
                   "candidates awaiting a faculty decision"),
                td("Faculty-approved transferable",
                   F(ap.get("faculty_approved_transferable_credits")),
                   "credits approved by the published decision"
                   if (isinstance(ap.get("faculty_approved_transferable_credits"),
                                  (int, float))
                       and float(ap.get("faculty_approved_transferable_credits")) > 0)
                   else "zero until an authorised decision"),
                td("Target credits in evaluated Semesters 1–3",
                   F(ap.get("target_requirement_credits")),
                   "evaluated Semesters 1–3 requirements only — not the full degree"),
                td("Remaining — CONFIRMED (approved transfers only; evaluated "
                   "Semesters 1–3 scope)",
                   F(ap.get("target_credits_still_required_confirmed")),
                   "requirement minus approved transfers"),
                td("Remaining — PROJECTED IF potential transfers approved "
                   "(evaluated Semesters 1–3 scope)",
                   F(ap.get("target_credits_still_required_if_potential_approved")),
                   "conditional projection, not a decision"),
            ],
            [78, 20, content_mm - 98],
        ))

        S.append(P("5. Key learning gaps", st_h))
        if gaps:
            S.append(P(
                f"{len(gaps_assessed)} of {len(gaps)} gap(s) assessed with recorded "
                f"evidence; {len(gaps_un)} unassessed — no proficiency level is "
                "inferred for unassessed gaps.", st_body))
            # One row per distinct target course (no invented priorities).
            by_course: dict[str, dict[str, Any]] = {}
            for g in gaps:
                key = g.get("course_code") or g.get("competency_code") or f"gap-{g.get('competency')}"
                if key not in by_course:
                    by_course[key] = g
            shown = list(by_course.values())[:3]
            rows = [
                td(
                    f"{F(g.get('course_code'))} — {F(g.get('competency'))}",
                    F(g.get("required")),
                    F(g.get("demonstrated"), none="Unassessed"),
                    F(g.get("raw_gap")),
                    "Assessed" if assessed(g) else "Unassessed",
                )
                for g in shown
            ]
            S.append(table(["Target course — competency", "Required", "Demonstrated",
                            "Gap", "State"],
                           rows, [92, 22, 26, 18, content_mm - 158]))
            if len(gaps) > len(shown):
                S.append(P(
                    f"Showing {len(shown)} of {len(gaps)} competency rows "
                    f"({len(by_course)} distinct target course(s)) — numerical "
                    "recovery priorities are unavailable because no demonstrated "
                    "proficiency has been assessed; no priority is invented here. "
                    "The full list is on the website and in the CSV.",
                    st_small))
        else:
            S.append(P("Not available", st_body))

        S.append(PageBreak())

        # ================= PAGE 2 =====================================
        S.append(P("6. Recommended recovery activities", st_h))
        if topics_sorted:
            # One example per DISTINCT target course. Eq.7 priorities are only
            # available for assessed gaps; unassessed ones stay unprioritised
            # and no priority is invented.
            by_course: dict[str, dict[str, Any]] = {}
            for t in topics_sorted:
                key = (
                    t.get("course_code")
                    or t.get("competency_code")
                    or t.get("competency")
                    or f"item-{t.get('item_id')}"
                )
                if key not in by_course:
                    by_course[key] = t
            shown = list(by_course.values())[:3]
            items = "; ".join(
                f"{t.get('course_code') or t.get('competency_code') or 'n/a'} — "
                f"{t.get('title')} ({tok(t.get('activity_type'))}, "
                f"{F(t.get('gap_status'), none='status n/a')})"
                for t in shown
            )
            S.append(P(
                f"Examples — unprioritized review activities ({len(shown)} of "
                f"{len(topics_sorted)} activity/activities across "
                f"{len(by_course)} distinct target course(s)): {items}.", st_body))
            S.append(P(
                "No numerical recovery priority is shown: every competency in "
                "this case is unassessed (no validated proficiency recorded), so "
                "Eq.7 priorities are unavailable and none are invented. "
                "Completing an activity is not proof of competence — an "
                "authorised assessment is required.", st_small))
        else:
            S.append(P("Not available", st_body))

        S.append(P("7. Conditional re-entry assessment", st_h))
        S.append(P(
            f"{F(re_.get('conditions_met'))} of {F(re_.get('conditions_total'))} "
            f"conditions evidenced ({F(re_.get('institutionally_confirmed_met'))} "
            f"institutionally authenticated). Status: {F(re_.get('status'))}. "
            + (f"Unmet: {len(unmet)} of {len(re_.get('conditions', []))} — "
               "each listed individually with its reason in the condition "
               "table below."
               if unmet else "All conditions evidenced — institutional "
                             "confirmation still required."),
            st_body))
        cond_rows = []
        for i, cd in enumerate(re_.get("conditions", []), 1):
            cond_rows.append(td(str(i), cond_plain(cd),
                                P("MET" if cd.get("met") else "UNMET", st_cellb)))
        S.append(table(["#", "Condition", "Result"], cond_rows,
                       [7, content_mm - 35, 28]))

        S.append(P("8. Evidence trust: demo vs authenticated", st_h))
        S.append(P(
            f"Marksheets authenticated by the institution: {F(auth_rows, none='0')} "
            f"row(s) of {F(ev_rows, none='0')} evidence row(s). "
            f"Course records flagged demo-verified: {F(demo_flags, none='0')} "
            "(operational demo flag — NOT authentication). "
            f"Competency assessments that are TEST ONLY / simulated: "
            f"{F(ca.get('test_only'), none='0')} of {F(ca.get('total'), none='0')}; "
            f"simulated prerequisite reviewers: {F(pdx.get('simulated'), none='0')} "
            f"of {F(pdx.get('total'), none='0')}.", st_body))

        S.append(P("9. Next steps", st_h))
        S.append(P(
            "Student: review the recovery activities above and submit any missing "
            "transcripts or marksheets to your institution.", st_body))
        if (payload.get("published_decision") or {}).get("decision") == "approved":
            S.append(P(
                "Authorised reviewer: the published decision above recognises the "
                "listed credits. Confirm them with the institution and inform the "
                "student; no further credit decision is pending in this report.",
                st_body))
        else:
            S.append(P(
                "Authorised reviewer: "
                + ("resolve the unmet conditions listed in section 7; "
                   if unmet else "")
                + "confirm or reject each candidate equivalence, then record the "
                  "faculty decision in the decision block at the end of this report. "
                  "Nothing is approved automatically.",
                st_body))

        S.append(P("10. Limitations", st_h))
        lim = [
            "Research prototype — thresholds and weights are unvalidated defaults; "
            "no automatic admissions, re-entry or credit awards.",
            f"Stored policy status is {tok(pol)} — no documented institutional "
            "re-entry policy is applied by this report.",
        ]
        if int(sax.get("provisional") or sax.get("provisional_2026") or 0) > 0:
            lim.append("Target syllabus detail includes provisional (reconstructed) "
                       "documents where linked — not university-issued.")
        lim += [
            "Reviewers and competency assessments are simulated (TEST ONLY) — "
            "research demonstration, not university-authenticated validation.",
        ]
        if (isinstance(ap.get("faculty_approved_transferable_credits"), (int, float))
                and float(ap.get("faculty_approved_transferable_credits")) > 0):
            lim.append(
                f"Faculty-approved transfer credits: "
                f"{F(ap.get('faculty_approved_transferable_credits'), none='0.0')} — "
                "recognised by the published decision; institutional confirmation "
                "is still required before any credit is transferred."
            )
        else:
            lim.append(
                f"Faculty-approved transfer credits remain "
                f"{F(ap.get('faculty_approved_transferable_credits'), none='0.0')} — "
                "every transfer requires authorised approval."
            )
        for b in lim:
            S.append(P("• " + b, st_small))

        S.append(P("11. Equation results (Eq. 1–7)", st_h))
        eq_rows = []
        for e in eqs:
            key = e.get("equation") or ""
            short = (e.get("label") or "").split("—")[-1].strip() or e.get("label")
            if key.startswith("eq6") or key.startswith("eq7"):
                scope_lbl = "Case"
                if e.get("value") is None and e.get("rows"):
                    result = f"{tok(e.get('status'))} · {len(e['rows'])} row(s), " \
                             "per-row values on website"
                else:
                    result = f"{tok(e.get('status'))} · {F(e.get('value'), none='n/a')}"
                if key.startswith("eq6") and e.get("severity") is not None:
                    result += f" · severity {F(e.get('severity'))}"
            else:
                # Eq.1–5: strict (analysis-wide) status AND the AI-provisional
                # status stored for the resolved example pair itself — the pair's
                # own stored blocks, never another pair's value.
                strict = f"Strict: {tok(e.get('status'))}"
                strict += (f" · {F(e.get('value'))}" if e.get("value") is not None
                           else " · no qualified value")
                prov = None
                pv, ps, pscope = (e.get("pair_value"), e.get("pair_status"),
                                  e.get("pair_scope"))
                plo, phi = e.get("pair_lower"), e.get("pair_upper")
                if pscope is not None and (pv is not None or plo is not None or ps):
                    if plo is not None or phi is not None:
                        prov = (f"AI-provisional {pscope}: {tok(ps)} · "
                                f"{F(plo, none='n/a')}–{F(phi, none='n/a')}")
                    else:
                        prov = (f"AI-provisional {pscope}: {tok(ps)}"
                                + (f" · {F(pv)}" if pv is not None else " · no value"))
                scope_lbl = ("Strict: analysis-wide (no pair fully qualified)"
                             + (f" · AI-provisional: pair {src_p}→{tgt_p}"
                                if prov and src_p and tgt_p else ""))
                result = strict + (f"  |  {prov}" if prov else "")
            eq_rows.append(td(f"{short}", result, scope_lbl))
        S.append(table(["Equation", "Result", "Scope"],
                       eq_rows, [58, 66, content_mm - 124]))
        S.append(P("Eq. 1–5 rows show BOTH: the STRICT human-reviewed result "
                   "(analysis-wide — every stored pair currently fails the human "
                   "qualification gate, so no strict pair value exists) and the "
                   "AI-Provisional result stored for the named pair itself (that "
                   "pair's own workload/semantic/coverage/gap/equivalence output "
                   "— advisory only, never a qualification). Eq. 6–7 are scoped "
                   "to this case's competencies and recovery plan. Derivations "
                   "and raw identifiers stay on the website and in the CSV.",
                   st_small))
        _eq5p = ((payload.get("ai_provisional") or {}).get("eq5_pairwise") or {})
        if _eq5p.get("provisional_count") or _eq5p.get("insufficient_count"):
            _prov_txt = "; ".join(
                f"{r.get('pair_code')} {F(r.get('score_lower'), none='n/a')}"
                f"–{F(r.get('score_upper'), none='n/a')}"
                for r in (_eq5p.get("provisional_estimates") or [])
            )
            S.append(P(
                "AI-provisional pairwise Eq.5 (stored separately from the strict "
                "human-reviewed results above — advisory only, NOT transfer "
                f"approvals): {_eq5p.get('provisional_count', 0)} provisional "
                f"estimate(s) with stored lower–upper score ranges "
                f"[{_prov_txt or 'n/a'}]; "
                f"{_eq5p.get('insufficient_count', 0)} insufficient-evidence "
                f"pair(s); {_eq5p.get('evidence_qualified_count', 0)} "
                "evidence-qualified pair(s). A provisional estimate never "
                "qualifies a match and requires authorised faculty review.",
                st_small))

        _s3 = payload.get("sem3_summary") or {}
        _s3_courses = _s3.get("courses") or []
        _s3_counts = _s3.get("counts") or {}
        if _s3_courses:
            S.append(P("11a. Semester-3 readiness — all target subjects "
                       "(stored summary)", st_h))
            S.append(P(
                f"{_s3_counts.get('sem3_targets', len(_s3_courses))} Semester-3 "
                f"target course(s): {_s3_counts.get('paired', 'n/a')} paired with "
                f"a source candidate, {_s3_counts.get('unmatched', 'n/a')} "
                "unmatched (no source candidate → evidence gathering only; no "
                "equivalence asserted). "
                f"Competency requirements {_s3_counts.get('competency_requirements')} "
                f"— ALL {_s3_counts.get('competency_unassessed')} UNASSESSED "
                "(no demonstrated competence recorded — unassessed, NOT "
                "confirmed learning gaps). Eq.5 AI-Provisional: "
                f"{_s3_counts.get('eq5_provisional_estimate', 0)} bounded "
                f"provisional estimate(s), "
                f"{_s3_counts.get('eq5_insufficient_evidence', 0)} with "
                f"insufficient evidence, "
                f"{_s3_counts.get('eq5_evidence_supported_complete', 0)} "
                "evidence-supported complete — none qualified, none approved.",
                st_small))

            def _n3(v: Any) -> str:
                return "n/a" if not isinstance(v, (int, float)) else f"{v:.3f}"

            def _cval(block: Any, key: str = "value") -> str:
                if not isinstance(block, dict):
                    return "—"
                v = block.get(key, block.get("value"))
                if v is None:
                    return tok(block.get("status") or "n/a").replace(" evidence", "")
                return _n3(v)

            def _rng(low: Any, high: Any) -> str:
                return f"{_n3(low)}–{_n3(high)}"

            def _short(v: Any) -> str:
                s = tok(v).replace(" evidence", "").replace(" estimate", "")
                return {"insufficient": "insuff.", "incomplete": "incompl.",
                        "unmatched target requirements": "unmatched"}.get(s, s)

            def _rng2(low: Any, high: Any) -> str:
                return f"{low:.2f}–{high:.2f}"

            def _eq4_cell(eq: dict, oc: dict) -> str:
                # Eq.4 pair range displayed over the stored Eq.3 AI-provisional
                # bounds using the engine relation gap = 1 − coverage
                # (display only; never written back, strict Eq.4 untouched).
                if (oc and isinstance(oc.get("lower"), (int, float))
                        and isinstance(oc.get("upper"), (int, float))):
                    return _rng2(1 - oc["upper"], 1 - oc["lower"]) + " †"
                return _cval(eq.get("eq4_learning_gap"))

            s3_rows = []
            for rw in _s3_courses:
                eq = rw.get("eq") or {}
                oc = rw.get("outcome_coverage") or {}
                cc = rw.get("competency_counts") or {}
                eq5 = eq.get("eq5") or {}
                unk = rw.get("unknown_prerequisites") or []
                step = (rw.get("next_step") or "—")
                if len(step) > 120:  # word boundary, never a broken word
                    step = step[:120].rsplit(" ", 1)[0].rstrip(" ,;") + "…"
                _pair = rw.get("pair_code") or (
                    "unmatched" if not rw.get("paired") else "—")
                if isinstance(_pair, str) and "->" in _pair:
                    _pair = _pair.split("->", 1)[0] + "→" + _pair.rsplit("->", 1)[-1]
                s3_rows.append(td(
                    rw.get("course_code") or "n/a",
                    _pair,
                    _cval(eq.get("eq1_workload")),
                    _cval(eq.get("eq2_semantic")),
                    (_rng(oc.get("lower"), oc.get("upper")) +
                     (f" ({oc.get('resolved')}/{oc.get('total')})"
                      if oc.get("total") is not None else ""))
                    if oc else "—",
                    _eq4_cell(eq, oc),
                    ((_rng(eq5.get("score_lower"), eq5.get("score_upper"))
                      + " " + _short(eq5.get("state") or "").strip())
                     if eq5 else "—"),
                    f"{len(unk)}",
                    f"{cc.get('unassessed', 0)}/{cc.get('total', 0)}",
                    step,
                ))
            S.append(table(
                ["Course", "Pair", "Eq.1", "Eq.2", "Eq.3 cov.",
                 "Eq.4 †", "Eq.5 AI-prov.", "UnkPr", "Comp u/t", "Next step (stored)"],
                s3_rows,
                [18, 21, 10, 10, 18, 14, 17, 8, 10, 56],
            ))
            S.append(P(
                "Values read verbatim from the stored Semester-3 summary of this "
                "analysis (no recomputation): — = not computable (no pair or "
                "missing evidence); UnkPr = unknown prerequisites counted, not "
                "assumed unsatisfied; Comp u/t = UNASSESSED/required "
                "competencies. Source-pair detail, prerequisite names and "
                "per-requirement items: website and CSV. Any provisional "
                "(reconstructed) target syllabus detail remains PROVISIONAL. "
                "† Eq.4 pair range is displayed from the stored Eq.3 "
                "AI-provisional bounds via the engine relation "
                "gap = 1 − coverage (display only — nothing is written back; "
                "the strict Eq.4 above stays unqualified).",
                st_small))

        pub = payload.get("published_decision") or {}
        if pub:
            S.append(P("12. Published final decision", st_h))
            S.append(P(
                f"Decision: {tok(pub.get('decision')).upper()}. "
                + (f"Re-entry semester: {F(pub.get('reentry_semester'))}. "
                   if pub.get("reentry_semester") else "")
                + (f"Published: {F(pub.get('published_at'))} by "
                   f"{F(pub.get('published_by'))}. "
                   if pub.get("published_at") else "")
                + (f"Reason: {F(pub.get('reason'))}. " if pub.get("reason") else ""),
                st_body))
            items = pub.get("recognized_items") or []
            if items:
                S.append(table(
                    ["Recognised course", "Credits", "Basis"],
                    [
                        td(
                            f"{F(i.get('course_code'))} — {F(i.get('course_title'))}",
                            F(i.get("credits")),
                            F(i.get("basis"), none="Recognised by the published decision"),
                        )
                        for i in items
                    ],
                    [55, 16, content_mm - 71],
                ))
            S.append(P(
                f"Total recognised credits: {F(pub.get('recognized_total'))}. "
                "These are the credits recognised by the published decision; "
                "institutional confirmation is still required before any credit "
                "is transferred.", st_body))
            S.append(P("13. Conclusion", st_h))
        else:
            S.append(P("12. Conclusion", st_h))
        S.append(P(
            f"This prototype identifies possible course matches and recommended "
            f"recovery activities for case {case_code}. "
            f"{F(re_.get('conditions_met'))} of {F(re_.get('conditions_total'))} "
            "demonstration conditions are evidenced, none institutionally "
            + (
                "authenticated. The decision above recognises the listed credits; "
                "credit transfer and re-entry still require authorised "
                "institutional confirmation."
                if (payload.get("published_decision") or {}).get("decision") == "approved"
                else "authenticated. Credit transfer and re-entry remain undecided "
                "and require authorised institutional confirmation."
            ),
            st_body))
        S.append(Spacer(1, 2 * mm))
        _ap = payload.get("ai_provisional") or {}
        if _ap.get("suggestion_count"):
            S.append(P(
                f"AI-provisional suggestions stored separately from human decisions: "
                f"{_ap['suggestion_count']} (outcome/prerequisite/Eq.5; advisory only — "
                "not faculty decisions).", st_small))
        S.append(P("FINAL INSTITUTIONAL DECISION: ______________________________  "
                   "(authorised reviewer)", st_bodyb))
        S.append(P("Pending evidence / unresolved issues: "
                   "________________________________________", st_bodyb))
        return S

    seen = {"n": 0}
    total = {"n": 0}

    def decorate(canv, doc_):
        pn = canv.getPageNumber()
        seen["n"] = max(seen["n"], pn)
        canv.saveState()
        if pn == 1:
            canv.setTitle("Academic Recovery Executive Report")
            canv.setAuthor("Research prototype (non-institutional)")
            canv.setSubject(
                f"Case {case_code} / analysis {aid_txt} — decision support"
                + (" — public copy" if public else " — internal copy"))
        else:
            canv.setFont("Helvetica", 7)
            canv.setFillColor(muted)
            canv.drawString(lm, height - 9 * mm,
                            f"Academic Recovery Executive Report · {case_code} · "
                            f"analysis {aid_txt}")
            canv.setStrokeColor(rule)
            canv.setLineWidth(0.5)
            canv.line(lm, height - 10.5 * mm, width - rm, height - 10.5 * mm)
        canv.setStrokeColor(rule)
        canv.setLineWidth(0.5)
        canv.line(lm, bm - 3.5 * mm, width - rm, bm - 3.5 * mm)
        canv.setFont("Helvetica", 7)
        canv.setFillColor(muted)
        canv.drawString(lm, bm - 7.5 * mm,
                        "Research prototype — decision support only; not an "
                        "institutional decision."
                        + (" · PUBLIC copy (identifiers removed)" if public
                           else " · INTERNAL copy (contains student details)"))
        footer = (f"Page {pn} of {total['n']}" if total["n"] else f"Page {pn}")
        canv.drawRightString(width - rm, bm - 7.5 * mm, footer)
        canv.restoreState()

    def render() -> bytes:
        buf = io.BytesIO()
        # invariant=1: identical payload -> byte-identical PDF (fixed
        # /CreationDate and trailer ID). Required for the frozen final
        # report: the published snapshot must render identically forever.
        doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=lm, rightMargin=rm,
                                topMargin=tm, bottomMargin=bm, invariant=1)
        doc.build(story(), onFirstPage=decorate, onLaterPages=decorate)
        return buf.getvalue()

    render()
    total["n"] = seen["n"]
    return render()
