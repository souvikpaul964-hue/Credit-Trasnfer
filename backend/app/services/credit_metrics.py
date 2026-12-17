"""Separated credit & workload metrics (read-only, advisory).

Seven metrics are reported side by side and are NEVER summed into one
"total credits" figure, because they answer different questions:

  1. source_curriculum_credits          credits of the previous curriculum
  2. verified_earned_credits             credits the student actually earned
  3. potential_transferable_credits      credits that COULD transfer (not approved)
  4. faculty_approved_transferable_credits credits a faculty member approved
  5. target_requirement_credits          TOTAL credits of the target curriculum
  6. zero_credit_audit_requirements      count of zero-credit audit requirements
  7. gpc_requirements                    count of GPC / qualifying requirements

An eighth figure, ``target_credits_still_required``, is derived from the
others so that four different questions stay distinguishable (D11):
  - total target curriculum requirements      -> target_requirement_credits
  - potentially covered requirements          -> potential_transferable_credits
  - institutionally approved credits         -> faculty_approved_transferable_credits
  - credits still required                   -> target_credits_still_required
                                                (= total - potential - approved, floored at 0)
Evidence-supported candidates are never approved credits.

Rules:
- credits = 0 stays 0; workload hours are NOT credits;
- a zero-credit course with positive workload is still zero-credit;
- audit and GPC courses never add earned credits and never add transferable
  credits;
- positive credits alone are NOT earned credits — completion evidence
  (printed pass grade) on a VERIFIED source record is required;
- unverified records never contribute to verified earned credits;
- target requirements are never counted as student credits;
- faculty-approved transfer credits are kept separate from potential ones;
- a target course claimed by several candidates is counted ONCE;
- nothing here approves credit transfer.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    Analysis,
    AnalysisPair,
    StudentCase,
)
from app.services.course_classification import (
    CREDIT_BEARING,
    GPC,
    ZERO_CREDIT_AUDIT,
    classify_record,
)

CREDIT = "credits"
COURSES = "courses"


def _evidence_by_record(db: Session, case_id: int) -> dict[int, AcademicResultEvidence]:
    rows = (
        db.query(AcademicResultEvidence)
        .join(AcademicRecord, AcademicRecord.id == AcademicResultEvidence.academic_record_id)
        .filter(AcademicRecord.case_id == case_id)
        .all()
    )
    return {r.academic_record_id: r for r in rows}


def _latest_analysis(db: Session, case_id: int) -> Optional[Analysis]:
    return (
        db.query(Analysis)
        .filter(Analysis.case_id == case_id)
        .order_by(Analysis.id.desc())
        .first()
    )


def _published_recognized_targets(
    db: Session, case_id: int
) -> tuple[set[int], float]:
    """Credits recognised by an authorised PUBLISHED decision.

    Returns ``(target_record_ids, total_credits)``. Only decisions that are
    actually published (``final_decisions.published_at`` set) count, and every
    target course is counted once — several sources claiming the same target
    never double-count the recognised credits.

    A recognised item without a pair (an approver-supplied list) still counts
    towards the total; it simply cannot be mapped to a target record.
    """
    from app.models import FinalDecision, RecognizedCredit

    rows = (
        db.query(RecognizedCredit)
        .join(FinalDecision, FinalDecision.id == RecognizedCredit.decision_id)
        .filter(
            RecognizedCredit.case_id == case_id,
            FinalDecision.published_at.isnot(None),
            FinalDecision.decision == "approved",
        )
        .all()
    )
    if not rows:
        return set(), 0.0
    pair_ids = {r.pair_id for r in rows if r.pair_id is not None}
    pair_targets: dict[int, Optional[int]] = {}
    if pair_ids:
        for pair in (
            db.query(AnalysisPair).filter(AnalysisPair.id.in_(pair_ids)).all()
        ):
            pair_targets[pair.id] = pair.target_record_id
    targets: set[int] = set()
    total = 0.0
    counted_targets: set[int] = set()
    for row in rows:
        credit = float(row.credits or 0.0)
        target_id = pair_targets.get(row.pair_id) if row.pair_id is not None else None
        if target_id is not None:
            if target_id in counted_targets:
                # Same target claimed by several sources — count it once.
                continue
            counted_targets.add(target_id)
            targets.add(target_id)
        total += credit
    return targets, round(total, 3)


def _earned_evidence_note(
    credit_source_records: int,
    credit_source_with_evidence: int,
    credit_source_pass_evidence: int,
    earned_verified: float,
    earned_unverified: float,
) -> str:
    """Plain-language explanation of why verified earned credits has its value.

    The text is derived from the actual stored state, so it never claims that
    pass evidence exists when the evidence table is empty.
    """
    if credit_source_records == 0:
        return (
            "This case has no credit-bearing source records, so there is "
            "nothing that could count as verified earned credit."
        )

    missing = credit_source_records - credit_source_with_evidence
    if credit_source_with_evidence == 0:
        return (
            "No examination evidence is stored for any of the "
            f"{credit_source_records} credit-bearing source record(s) — the "
            "marksheet evidence table is empty for this case. Verified earned "
            "credits cannot be computed from curriculum credit weights alone, "
            "and no pass is claimed for any course. Restore the marksheet "
            "evidence to calculate this figure."
        )
    if missing:
        return (
            f"Examination evidence is stored for {credit_source_with_evidence} "
            f"of {credit_source_records} credit-bearing source record(s); "
            f"{missing} record(s) have no stored evidence and contribute "
            "nothing to verified earned credits. "
            + (
                f"Pass evidence on the remaining records that are not verified "
                f"({round(earned_unverified, 3)} credits) is excluded from the "
                "verified figure. "
                if earned_unverified
                else ""
            )
            + "Verification and examination completion are separate: only "
            "printed pass evidence on a verified record counts."
        )

    if credit_source_pass_evidence == 0:
        return (
            "Examination evidence is stored for all "
            f"{credit_source_records} credit-bearing source record(s), but "
            "none reports a passing credit value, so verified earned credits "
            "is 0."
        )
    if earned_unverified:
        return (
            "Pass evidence exists on these source records, but the records "
            "are not verified, so they are excluded from verified earned "
            "credits."
        )
    return (
        f"All {credit_source_records} credit-bearing source record(s) carry "
        "printed pass evidence and are verified, so verified earned credits "
        f"reflects the printed credit values ({round(earned_verified, 3)}). "
        "No pass credit sits on an unverified record."
    )


def _metric(
    key: str,
    label: str,
    value: float,
    unit: str,
    definition: str,
    basis: str,
    *,
    counts_as_earned: bool = False,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "value": round(float(value), 3),
        "unit": unit,
        "definition": definition,
        "basis": basis,
        "counts_as_earned": counts_as_earned,
    }


def compute_case_credit_metrics(db: Session, case_id: int) -> dict[str, Any]:
    """Seven separately labelled credit metrics for one student case."""
    case = db.get(StudentCase, case_id)
    if case is None:
        raise LookupError(f"Student case {case_id} not found")

    records = list(case.records)
    src_records = [r for r in records if r.role == "source"]
    tgt_records = [r for r in records if r.role == "target"]
    evidence = _evidence_by_record(db, case_id)
    classification = {r.id: classify_record(db, r) for r in records}

    # ---- 1. Source curriculum credits (reference total of prior curriculum) ----
    source_curriculum_credits = 0.0
    for rec in src_records:
        info = classification[rec.id]
        if info["category"] == CREDIT_BEARING:
            source_curriculum_credits += float(info["credits"] or 0.0)

    # ---- 2. Verified earned credits (PASS evidence on VERIFIED source records) ----
    # Phase 2 grading gate (mirrors routers/eligibility.py): verified earned
    # credits may only be totalled under an established (authorized) grading
    # scale. Without one, verified-evidence pass credits are reported
    # separately as recorded credits awaiting an established scale — never
    # silently counted as verified earned credits in reports/decisions.
    from app.services.grading_policy import resolve_grading_scale

    _scale = resolve_grading_scale(db)
    _scale_established = bool(_scale.get("established"))
    earned_verified = 0.0
    earned_recorded_scale_unavailable = 0.0
    earned_unverified = 0.0
    credit_source_records = 0
    credit_source_with_evidence = 0
    credit_source_pass_evidence = 0
    for rec in src_records:
        info = classification[rec.id]
        if info["category"] != CREDIT_BEARING:
            # Audit / GPC / unclassified never add earned credits.
            continue
        credit_source_records += 1
        ev = evidence.get(rec.id)
        if ev is None:
            continue
        credit_source_with_evidence += 1
        if ev.pass_status != "pass" or ev.credit_earned is None:
            continue
        credit_source_pass_evidence += 1
        credit = float(ev.credit_earned or 0.0)
        if rec.verified:
            if _scale_established:
                earned_verified += credit
            else:
                earned_recorded_scale_unavailable += credit
        else:
            earned_unverified += credit

    # ---- 5. Target requirement credits (NOT student credits) ----
    target_requirement_credits = 0.0
    target_audit_requirements = 0
    target_gpc_requirements = 0
    for rec in tgt_records:
        info = classification[rec.id]
        if info["category"] == CREDIT_BEARING:
            target_requirement_credits += float(info["credits"] or 0.0)
        elif info["category"] == ZERO_CREDIT_AUDIT:
            target_audit_requirements += 1
        elif info["category"] == GPC:
            target_gpc_requirements += 1

    # ---- 3 & 4. Potential vs faculty-approved transferable credits ----
    analysis = _latest_analysis(db, case_id)
    potential_credits = 0.0
    approved_credits = 0.0
    potential_targets: set[int] = set()
    approved_targets: set[int] = set()
    # Phase 4: credits recognised by an AUTHORISED PUBLISHED DECISION are
    # faculty-approved transferable credits. They are stored as
    # ``RecognizedCredit`` rows of a published ``FinalDecision`` and are
    # counted here (each target course once) so the report, the decision
    # view and the frozen PDF all show the same approved figure. Pair flags
    # are never rewritten: ``auto_approved`` still means "approved without a
    # human decision" and stays False for every pair.
    decided_targets, decided_credits = _published_recognized_targets(db, case_id)
    approved_credits += decided_credits
    approved_targets |= decided_targets
    if analysis is not None:
        for pair in analysis.pairs:
            if pair.target_record_id is None:
                continue
            info = classification.get(pair.target_record_id)
            if info is None or info["category"] != CREDIT_BEARING:
                # An audit or GPC requirement never carries transferable credit.
                continue
            credit = float(pair.target_credits or 0.0)
            if pair.target_record_id in decided_targets:
                # Already recognised by the published decision — never counted
                # a second time as a merely potential candidate.
                continue
            if pair.auto_approved and not pair.requires_faculty_review:
                if pair.target_record_id not in approved_targets:
                    approved_targets.add(pair.target_record_id)
                    approved_credits += credit
            elif pair.pair_status == "evidence_supported":
                if pair.target_record_id not in potential_targets:
                    potential_targets.add(pair.target_record_id)
                    potential_credits += credit

    # ---- Credits still required (total - potential - approved, floored at 0)
    # Each target course is subtracted at most once, so candidates claimed by
    # several sources can never double-reduce the remaining requirement.
    covered_targets = potential_targets | approved_targets
    still_required = 0.0
    for rec in tgt_records:
        if rec.id in covered_targets:
            continue
        info = classification[rec.id]
        if info["category"] == CREDIT_BEARING:
            still_required += float(info["credits"] or 0.0)

    metrics = {
        "source_curriculum_credits": _metric(
            "source_curriculum_credits",
            "Source curriculum credits",
            source_curriculum_credits,
            CREDIT,
            "Credit weight of the previous curriculum recorded for this case "
            "(credit-bearing source courses only).",
            "Sum of stored credits over credit-bearing source records.",
        ),
        "verified_earned_credits": _metric(
            "verified_earned_credits",
            "Verified earned credits",
            earned_verified,
            CREDIT,
            "Credits the student actually earned: printed pass evidence on a "
            "verified source credit-bearing record, counted only under an "
            "established grading scale. Without one they are reported as "
            "credits_recorded_scale_unavailable instead.",
            "Sum of evidence.credit_earned where pass_status='pass', the source "
            "record is verified and the course is credit-bearing; gated on the "
            "established grading scale (see supporting.grading_scale_status).",
            counts_as_earned=True,
        ),
        "potential_transferable_credits": _metric(
            "potential_transferable_credits",
            "Potential transferable credits",
            potential_credits,
            CREDIT,
            "Credits that could be transferred if a faculty member approves the "
            "candidate. Not earned, not approved.",
            "Target credits of evidence-supported candidate pairs, each target "
            "course counted once. Excludes audit and GPC targets and excludes "
            "courses already recognised by a published decision.",
        ),
        "faculty_approved_transferable_credits": _metric(
            "faculty_approved_transferable_credits",
            "Faculty-approved transferable credits",
            approved_credits,
            CREDIT,
            "Credits covered by an explicit faculty approval. Kept separate from "
            "the potential figure above.",
            "Credits recognised by an authorised published decision, plus target "
            "credits of pairs marked approved and no longer awaiting faculty "
            "review; each target course counted once.",
            counts_as_earned=True,
        ),
        "target_requirement_credits": _metric(
            "target_requirement_credits",
            "Target requirement credits (total)",
            target_requirement_credits,
            CREDIT,
            "Total credits of the target curriculum required for completion. "
            "These are requirements — never student credits.",
            "Sum of stored credits over credit-bearing target records, "
            "including requirements already covered by a candidate. Use "
            "target_credits_still_required for the remaining amount.",
        ),
        "target_credits_still_required": _metric(
            "target_credits_still_required",
            "Target credits still required",
            still_required,
            CREDIT,
            "Credits of the target curriculum still to be completed after "
            "evidence-supported candidates and faculty approvals. Requirements "
            "only — never student credits.",
            "Total target requirement credits minus potential transferable "
            "credits minus faculty-approved transfer credits, each target "
            "course subtracted at most once and floored at 0. Evidence-supported "
            "candidates are not approved credits.",
        ),
        "zero_credit_audit_requirements": _metric(
            "zero_credit_audit_requirements",
            "Zero-credit audit requirements",
            target_audit_requirements,
            COURSES,
            "Target audit / non-credit courses. They carry no credit, so they "
            "never appear in any credit total.",
            "Count of target records explicitly marked audit / non-credit.",
        ),
        "gpc_requirements": _metric(
            "gpc_requirements",
            "GPC / qualifying requirements",
            target_gpc_requirements,
            COURSES,
            "Target GPC / qualifying courses. They stay GPC even at zero credits "
            "and never appear in any credit total.",
            "Count of target records explicitly marked GPC / qualifying.",
        ),
    }

    review_flagged = sorted(
        rec.id
        for rec in records
        if classification[rec.id]["needs_manual_review"]
    )

    return {
        "case": {
            "id": case.id,
            "case_code": case.case_code,
            "name_or_alias": case.name_or_alias,
        },
        "metrics": metrics,
        "counts": {
            "source_records": len(src_records),
            "target_records": len(tgt_records),
            "source_credit_bearing": sum(
                1
                for r in src_records
                if classification[r.id]["category"] == CREDIT_BEARING
            ),
            "source_zero_credit_audit": sum(
                1
                for r in src_records
                if classification[r.id]["category"] == ZERO_CREDIT_AUDIT
            ),
            "source_gpc": sum(
                1 for r in src_records if classification[r.id]["category"] == GPC
            ),
            "target_credit_bearing": sum(
                1
                for r in tgt_records
                if classification[r.id]["category"] == CREDIT_BEARING
            ),
            "target_zero_credit_audit": sum(
                1
                for r in tgt_records if classification[r.id]["category"] == ZERO_CREDIT_AUDIT
            ),
            "target_gpc": sum(
                1 for r in tgt_records if classification[r.id]["category"] == GPC
            ),
            "classification_review_records": len(review_flagged),
        },
        "supporting": {
            "grading_scale_status": _scale.get("status"),
            "credits_recorded_scale_unavailable": round(
                earned_recorded_scale_unavailable, 3
            ),
            "earned_credits_on_unverified_records": round(earned_unverified, 3),
            "unverified_earned_credits_note": _earned_evidence_note(
                credit_source_records,
                credit_source_with_evidence,
                credit_source_pass_evidence,
                earned_verified,
                earned_unverified,
            ),
            "evidence_coverage": {
                "credit_bearing_source_records": credit_source_records,
                "records_with_evidence": credit_source_with_evidence,
                "records_with_pass_evidence": credit_source_pass_evidence,
                "records_without_evidence": credit_source_records
                - credit_source_with_evidence,
            },
            "latest_analysis_id": analysis.id if analysis is not None else None,
            "potential_target_records": sorted(potential_targets),
            "approved_target_records": sorted(approved_targets),
        },
        "notes": [
            "These seven metrics answer different questions and are never summed "
            "into a single total-credit figure.",
            "Earned credits require printed pass evidence on a verified source "
            "record; positive credits alone are not earned credits.",
            "Audit and GPC requirements carry no credit and never contribute to "
            "any credit total.",
            "Target requirement credits are requirements, not credits the "
            "student holds; target_credits_still_required reports the amount "
            "remaining after evidence-supported candidates and approvals.",
            "Potential transferable credits are not approved; faculty approval "
            "remains the final authority.",
        ],
        "disclaimer": (
            "Advisory decision support only. Earned credit, requirements to be "
            "completed and faculty-approved credit transfer are reported "
            "separately and are never mixed into one figure. Nothing here "
            "approves a credit transfer."
        ),
    }


def compute_dashboard_credit_metrics(
    db: Session, case_ids: list[int] | None = None
) -> dict[str, Any]:
    """Case-aggregated credit statistics for the dashboard.

    Every figure is a sum over stored cases of a metric that is already
    category-separated in :func:`compute_case_credit_metrics`. Categories
    are never merged into one "total credits" number. ``case_ids=None``
    covers every case (admin); otherwise only the caller's accessible cases.
    """
    q = db.query(StudentCase).order_by(StudentCase.id)
    if case_ids is not None:
        q = q.filter(StudentCase.id.in_(case_ids))
    cases = q.all()
    per_case: list[dict[str, Any]] = []
    totals = {
        "verified_earned_credits": 0.0,
        "potential_transferable_credits": 0.0,
        "faculty_approved_transferable_credits": 0.0,
        "target_requirement_credits": 0.0,
        "target_credits_still_required": 0.0,
        "source_curriculum_credits": 0.0,
    }
    counts = {
        "credit_bearing_courses": 0,
        "zero_credit_audit_courses": 0,
        "gpc_courses": 0,
        "unclassified_zero_credit_courses": 0,
        "zero_credit_audit_requirements": 0,
        "gpc_requirements": 0,
    }
    for case in cases:
        payload = compute_case_credit_metrics(db, case.id)
        metrics = payload["metrics"]
        for key in totals:
            totals[key] += float(metrics[key]["value"])
        counts["credit_bearing_courses"] += payload["counts"]["source_credit_bearing"] + payload[
            "counts"
        ]["target_credit_bearing"]
        counts["zero_credit_audit_courses"] += payload["counts"][
            "source_zero_credit_audit"
        ] + payload["counts"]["target_zero_credit_audit"]
        counts["gpc_courses"] += payload["counts"]["source_gpc"] + payload["counts"]["target_gpc"]
        counts["unclassified_zero_credit_courses"] += payload["counts"][
            "classification_review_records"
        ]
        counts["zero_credit_audit_requirements"] += int(
            metrics["zero_credit_audit_requirements"]["value"]
        )
        counts["gpc_requirements"] += int(metrics["gpc_requirements"]["value"])
        per_case.append(
            {
                "case_id": case.id,
                "case_code": case.case_code,
                "name_or_alias": case.name_or_alias,
                "is_illustrative_demo": bool(case.is_illustrative_demo),
                "metrics": metrics,
                "counts": payload["counts"],
            }
        )

    def _tile(key: str, label: str, value: float, unit: str, definition: str) -> dict[str, Any]:
        return {
            "key": key,
            "label": label,
            "value": round(float(value), 3),
            "unit": unit,
            "definition": definition,
        }

    tiles = [
        _tile(
            "credit_bearing_courses",
            "Credit-bearing courses",
            counts["credit_bearing_courses"],
            COURSES,
            "Attached records classified as credit-bearing (source and target).",
        ),
        _tile(
            "zero_credit_audit_courses",
            "Zero-credit audit courses",
            counts["zero_credit_audit_courses"],
            COURSES,
            "Attached records explicitly marked audit / non-credit (source and target).",
        ),
        _tile(
            "gpc_courses",
            "GPC / qualifying courses",
            counts["gpc_courses"],
            COURSES,
            "Attached records explicitly marked GPC / qualifying (source and target).",
        ),
        _tile(
            "unclassified_zero_credit_courses",
            "Zero-credit courses needing review",
            counts["unclassified_zero_credit_courses"],
            COURSES,
            "Zero-credit records without an explicit audit or GPC marker — flagged, never assumed audit.",
        ),
        _tile(
            "verified_earned_credits",
            "Verified earned credits",
            totals["verified_earned_credits"],
            CREDIT,
            "Printed pass evidence on verified credit-bearing source records.",
        ),
        _tile(
            "potential_transferable_credits",
            "Potential transferable credits",
            totals["potential_transferable_credits"],
            CREDIT,
            "Evidence-supported candidates across all cases — not approved, not earned.",
        ),
        _tile(
            "faculty_approved_transferable_credits",
            "Faculty-approved transferable credits",
            totals["faculty_approved_transferable_credits"],
            CREDIT,
            "Credits covered by an explicit faculty approval.",
        ),
        _tile(
            "target_requirement_credits",
            "Target requirement credits (total)",
            totals["target_requirement_credits"],
            CREDIT,
            "Total credits of the target curriculum required for completion — "
            "requirements, not student credits.",
        ),
        _tile(
            "target_credits_still_required",
            "Target credits still required",
            totals["target_credits_still_required"],
            CREDIT,
            "Remaining target credits after evidence-supported candidates and "
            "faculty approvals — candidates are not approved credits.",
        ),
    ]

    return {
        "cases": len(cases),
        "tiles": tiles,
        "counts": counts,
        "per_case": per_case,
        "notes": [
            "Course counts and credit figures are kept in separate categories and "
            "are never summed into a single total-credit number.",
            "Verified earned credits require printed pass evidence on a verified "
            "source record.",
            "Audit and GPC courses carry no credit and never contribute to a "
            "credit total.",
            "Potential transferable credits are not approved; faculty approval "
            "remains the final authority.",
        ],
        "disclaimer": (
            "Advisory decision support only. Nothing in these figures approves a "
            "credit transfer."
        ),
    }
