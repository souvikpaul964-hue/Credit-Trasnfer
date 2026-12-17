"""Configurable academic policy engine (eligibility gate).

Rules are illustrative institutional settings — NOT official UGC/NEP/NCrF/ABC provisions.
Policy decisions are independent of semantic similarity and Eq. 5 scores.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from app.engines.semantic_engine import lexical_similarity

RULE_TYPES = {
    "min_grade",
    "max_transfer_credits",
    "compulsory_courses",
    "prerequisite",
    "residency",
    "course_age",
    "evidence_required",
    "programme_restriction",
}

def _grade_points(grade: Optional[str], points: dict) -> Optional[float]:
    """Rank a grade by its points in an *established* grading scale only.

    There is deliberately no built-in grade ordering: which letters exist
    and what they are worth is institutional configuration
    (:func:`app.services.grading_policy.resolve_grading_scale`), never a
    code-level assumption.
    """
    if not grade:
        return None
    try:
        return float(points[str(grade).strip().upper()])
    except (KeyError, TypeError, ValueError):
        return None


def evaluate_rules(
    rules: list[dict[str, Any]],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate enabled rules against an academic context.

    context keys (as applicable):
      source_grade, source_credits, source_completion_year, current_year,
      source_prerequisites_text, student_completed_codes (list),
      compulsory_required (list), student_has_verified_records (bool),
      programme, institution, source_institution, restriction_patterns (list)

    Phase 2: the response pins the exact policy rule versions consumed
    (``policy_versions`` / ``policy_version``) and carries an explicit
    ``reason`` — most importantly when NO applicable rule exists, which is
    ``insufficient_information`` and never an implicit pass.
    """
    results: list[dict[str, Any]] = []
    blocking: list[str] = []
    policy_versions: list[dict[str, Any]] = []

    for rule in rules:
        if not rule.get("enabled", True):
            continue
        rtype = rule.get("rule_type", "")
        try:
            config = rule.get("config") or {}
            if isinstance(config, str):
                config = json.loads(config or "{}")
        except json.JSONDecodeError:
            config = {}

        status, explanation = _eval_one(rtype, config, context)
        item = {
            "rule_id": rule.get("id"),
            "rule_code": rule.get("rule_code"),
            "rule_name": rule.get("name"),
            "rule_type": rtype,
            "mandatory": bool(rule.get("mandatory", True)),
            "status": status,
            "explanation": explanation,
            "config": config,
            "version": rule.get("version"),
            "is_illustrative_demo": bool(rule.get("is_illustrative_demo", False)),
        }
        results.append(item)
        policy_versions.append(
            {
                "rule_code": rule.get("rule_code"),
                "version": rule.get("version"),
                "is_illustrative_demo": item["is_illustrative_demo"],
            }
        )
        if status == "fail" and item["mandatory"]:
            blocking.append(rule.get("rule_code") or str(rule.get("id")))

    if blocking:
        overall = "not_eligible"
        reason = (
            "Mandatory policy rule(s) failed: " + ", ".join(blocking) + "."
        )
    elif any(
        r["status"] == "insufficient_information" and r["mandatory"] for r in results
    ):
        # Phase 4: a mandatory rule that cannot be evaluated (incl. the
        # insufficiently-specified min_grade) can never yield "eligible".
        lacking = [
            r.get("rule_code") or str(r.get("rule_id"))
            for r in results
            if r["status"] == "insufficient_information" and r["mandatory"]
        ]
        overall = "insufficient_information"
        reason = (
            "Mandatory policy rule(s) lack established semantics or required "
            "information: " + ", ".join(lacking) + "."
        )
    elif any(r["status"] == "review" for r in results):
        overall = "requires_review"
        reason = None
    elif results and all(r["status"] == "insufficient_information" for r in results):
        overall = "insufficient_information"
        reason = (
            "Applicable policy rule(s) exist but lack the information needed "
            "for a decision."
        )
    elif not results:
        overall = "insufficient_information"
        reason = (
            "No applicable institutional policy rules matched this "
            "institution/programme — eligibility cannot be determined."
        )
    else:
        overall = "eligible"
        reason = None

    policy_version = _policy_version_fingerprint(policy_versions)
    return {
        "overall_status": overall,
        "reason": reason,
        "results": results,
        "blocking_failures": blocking,
        "policy_versions": policy_versions,
        "policy_version": policy_version,
        "note": "Illustrative institutional rules — verify against official policy documents before real use.",
    }


def _policy_version_fingerprint(versions: list[dict[str, Any]]) -> str:
    """Stable short fingerprint of the exact rule versions consumed."""
    parts = sorted(
        f"{v.get('rule_code')}@{v.get('version')}" for v in versions
    )
    if not parts:
        return "no-applicable-rules"
    raw = "|".join(parts)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"{digest}({len(parts)} rules)"


def _eval_one(
    rtype: str, config: dict[str, Any], ctx: dict[str, Any]
) -> tuple[str, str]:
    if rtype == "min_grade":
        threshold = config.get("min_grade")
        grade = ctx.get("source_grade")
        if ctx.get("source_grade_basis") == "insufficiently_specified_min_grade_semantics":
            return "insufficient_information", (
                "min_grade aggregation semantics are not established: which "
                "grade(s) of a student the minimum applies to is institutionally "
                "ambiguous, so this rule is insufficiently specified for "
                "authoritative use."
            )
        # Phase 1: a min_grade rule can only pass/fail under an established
        # (authorized) grading scale supplied in the context. Without one —
        # or with only the unverified prototype scale — the rule is
        # insufficient_information, never an authoritative decision.
        scale = ctx.get("grading_scale")
        if not isinstance(scale, dict) or not scale.get("established"):
            return "insufficient_information", (
                "min_grade requires an established institutional grading "
                "scale; none is configured for this case."
            )
        if not threshold or grade is None:
            return "insufficient_information", "Minimum grade or student grade missing."
        points = scale.get("points") or {}
        tr = _grade_points(str(threshold), points)
        gr = _grade_points(str(grade), points)
        if tr is None or gr is None:
            return "insufficient_information", f"Unrecognised grade values ({threshold!r}/{grade!r})."
        basis = ctx.get("source_grade_basis")
        suffix = f" (basis: {basis})" if basis else ""
        if gr >= tr:
            return "pass", f"Grade {grade} meets minimum {threshold}." + suffix
        return "fail", f"Grade {grade} below configured minimum {threshold}." + suffix

    if rtype == "max_transfer_credits":
        limit = config.get("max_credits")
        credits = ctx.get("source_credits")
        if limit is None or credits is None:
            return "insufficient_information", "Credit limit or source credits missing."
        if float(credits) <= float(limit) + 1e-9:
            return "pass", f"Source credits {credits} within limit {limit}."
        return "review", (
            f"Source credits {credits} exceed configured transfer limit {limit}; "
            "partial transfer requires academic review."
        )

    if rtype == "compulsory_courses":
        required = set(config.get("compulsory_course_codes") or [])
        completed = set(ctx.get("student_completed_codes") or [])
        if not required:
            return "insufficient_information", "No compulsory course list configured."
        missing = sorted(required - completed)
        if not missing:
            return "pass", "All configured compulsory courses present."
        return "fail", f"Missing compulsory course(s): {', '.join(missing)}."

    if rtype == "prerequisite":
        req = [p.strip() for p in str(config.get("prerequisites") or ctx.get("source_prerequisites_text") or "").split(",") if p.strip()]
        completed = set(ctx.get("student_completed_codes") or [])
        if not req:
            return "insufficient_information", "No prerequisite list available."
        missing = [p for p in req if p not in completed]
        if not missing:
            return "pass", "All listed prerequisites satisfied in student records."
        return "fail", f"Unmet prerequisite(s): {', '.join(missing)}."

    if rtype == "residency":
        min_credits_here = config.get("min_credits_at_target")
        credits_here = ctx.get("target_credits_completed")
        if min_credits_here is None:
            return "insufficient_information", "Residency rule not fully configured."
        if credits_here is None:
            return "insufficient_information", "Target-institution completed credits unknown."
        if float(credits_here) >= float(min_credits_here):
            return "pass", "Residency credit minimum satisfied."
        return "fail", f"Completed target credits {credits_here} < required {min_credits_here}."

    if rtype == "course_age":
        max_years = config.get("max_age_years")
        completion = ctx.get("source_completion_year")
        current = ctx.get("current_year")
        if max_years is None or completion is None or current is None:
            return "insufficient_information", "Course age inputs missing."
        age = int(current) - int(completion)
        if age <= int(max_years):
            return "pass", f"Course age {age}y within limit {max_years}y."
        return "review", f"Course age {age}y exceeds configured validity {max_years}y."

    if rtype == "evidence_required":
        has = bool(ctx.get("student_has_verified_records"))
        if has:
            return "pass", "Verified academic records present."
        return "fail", "Required verified academic evidence is missing."

    if rtype == "programme_restriction":
        patterns = [str(p).lower() for p in (config.get("restricted_keywords") or [])]
        programme = str(ctx.get("programme") or "").lower()
        if not patterns:
            return "insufficient_information", "No restriction keywords configured."
        hits = [p for p in patterns if p in programme]
        if hits:
            mode = config.get("on_match", "review")
            if mode == "fail":
                return "fail", f"Programme matches restriction keyword(ies): {', '.join(hits)}."
            return "review", f"Programme matches restriction keyword(ies): {', '.join(hits)}; faculty review required."
        return "pass", "No programme restriction keywords matched."

    return "insufficient_information", f"Unknown rule type '{rtype}'."


def similarity_gate_override_check(
    policy_status: str, equivalence_score: Optional[float]
) -> str:
    """Documented rule: high Eq.5 score never overrides failed mandatory policy."""
    if policy_status == "not_eligible":
        return (
            "Policy gate failed: the recommendation cannot be 'equivalent' regardless of "
            f"academic-equivalence score ({equivalence_score})."
        )
    return ""
