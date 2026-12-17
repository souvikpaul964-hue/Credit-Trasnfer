"""Phase 3: final decision service.

Server-enforced approval blocks plus the one-transaction publish of
decision + recognized credit items + case history event.

Design notes:
- ``approval_blockers`` runs ONLY for an approval request. Declining and
  returning-for-review stay possible precisely when something is wrong.
- The published snapshot (report payload + decision + credit separation)
  is frozen in ``final_decisions.snapshot_json`` at publish time, so later
  analysis or evidence changes can never silently alter a published report.
- Duplicate/concurrent publishes are stopped twice over: a pre-check for a
  clean 409 and the partial unique index ``ux_final_decisions_terminal_case``
  (at most ONE approved|declined decision per case) as the race backstop.

Brainware approval policy rules remain ``is_illustrative_demo`` until the
university's official rules are confirmed; approver fixtures in the tests
are synthetic for the same reason.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.models import (
    AcademicRecord,
    Analysis,
    CompetencyGap,
    FinalDecision,
    RecognizedCredit,
    RecoveryItem,
    RecoveryPlan,
    StudentCase,
    User,
    utcnow,
)
from app.services.course_classification import CREDIT_BEARING, classify_record

TERMINAL_DECISIONS = ("approved", "declined")


def latest_analysis(db: Session, case_id: int) -> Optional[Analysis]:
    return (
        db.query(Analysis)
        .filter(Analysis.case_id == case_id)
        .order_by(Analysis.id.desc())
        .first()
    )


def latest_terminal_decision(db: Session, case_id: int) -> Optional[FinalDecision]:
    return (
        db.query(FinalDecision)
        .filter(
            FinalDecision.case_id == case_id,
            FinalDecision.decision.in_(TERMINAL_DECISIONS),
            FinalDecision.published_at.isnot(None),
        )
        .order_by(FinalDecision.id.desc())
        .first()
    )


# ----- bridge task verification state (derived, append-only) -----------------


def item_state(db: Session, item: RecoveryItem) -> dict[str, Any]:
    """Submission state and VERIFIED state of one recovery task.

    Tracked separately, exactly as required: a submission is a student
    action, verification is the latest faculty assessment (append-only —
    earlier submissions/assessments are never rewritten).
    """
    submissions = sorted(item.submissions, key=lambda s: s.id)
    assessments = sorted(item.assessments, key=lambda a: a.id)
    latest_submission = submissions[-1] if submissions else None
    latest_assessment = assessments[-1] if assessments else None
    verified = latest_assessment is not None and latest_assessment.outcome == "sufficient"
    if latest_submission is None:
        submission_state = "not_submitted"
    elif verified:
        submission_state = "verified"
    elif latest_assessment is not None:
        submission_state = "assessed_insufficient"
    else:
        submission_state = "awaiting_assessment"
    latest_submission_assessment = None
    if latest_submission is not None:
        for a in reversed(assessments):
            if a.submission_id == latest_submission.id:
                latest_submission_assessment = a
                break
    return {
        "submission_state": submission_state,
        "verified": verified,
        "submission_count": len(submissions),
        "assessment_count": len(assessments),
        "latest_submission": latest_submission,
        "latest_assessment": latest_assessment,
        "latest_submission_assessment": latest_submission_assessment,
        "resubmission_requested": bool(
            latest_submission_assessment is not None
            and latest_submission_assessment.resubmission_requested
            and not verified
        ),
    }


def _competency_validated(
    db: Session,
    case_id: int,
    competency_id: int,
    required_level: Any = None,
    expected_criteria: Optional[str] = None,
) -> bool:
    """True when the latest applicable faculty assessment still validates.

    Phase 7 §19/§2 + Phase 8 §8:
    - The LATEST applicable assessment (sufficient or insufficient) governs:
      an earlier sufficient cannot bypass a later insufficient judgement.
    - A stale validation cannot satisfy a requirement whose required level
      has since risen — demonstrated proficiency must reach the current
      required level when known.
    - When the item carries mandatory authorized criteria, the validating
      assessment must have recorded exactly those criteria as its rubric:
      a missing recorded rubric/provenance or a superseded rubric fails
      closed and never silently satisfies the criterion.
    Historical rows are never deleted or rewritten.
    """
    from app.models import CompetencyAssessment

    rows = (
        db.query(CompetencyAssessment)
        .filter(
            CompetencyAssessment.case_id == case_id,
            CompetencyAssessment.competency_id == competency_id,
            CompetencyAssessment.validation_outcome.in_(("sufficient", "insufficient")),
        )
        .order_by(
            CompetencyAssessment.assessment_date.desc(),
            CompetencyAssessment.id.desc(),
        )
        .all()
    )
    if not rows:
        return False
    latest = rows[0]
    if latest.validation_outcome != "sufficient":
        return False
    if latest.demonstrated_proficiency is None:
        return False
    _expected = (expected_criteria or "").strip()
    if _expected:
        _recorded = (latest.rubric or "").strip() if latest.rubric else ""
        if _recorded != _expected:
            return False
    if required_level is None:
        return True
    try:
        return float(latest.demonstrated_proficiency) >= float(required_level)
    except (TypeError, ValueError):
        return False


def mandatory_incomplete_items(db: Session, case: StudentCase) -> list[dict[str, Any]]:
    """Mandatory recovery obligations not yet complete.

    An obligation is a mandatory item on a live (non-superseded) plan that
    was faculty-authorized (Phase 7) — faculty-linked bridge tasks carry
    their own criteria and count from creation for backward compatibility.
    Completeness requires BOTH: the item verified by the latest faculty
    assessment, AND (for gap-linked production items) the underlying
    competency validated through authorized criteria. Demo cases keep
    their internal within-case blocking (item verified suffices) — demo
    evidence simply never counts for any other case, and demo recoveries
    cannot create competency validations (see recovery_lifecycle).
    """
    is_demo = bool(getattr(case, "is_illustrative_demo", False))
    rows = (
        db.query(RecoveryItem)
        .join(RecoveryPlan, RecoveryItem.plan_id == RecoveryPlan.id)
        .filter(RecoveryPlan.case_id == case.id, RecoveryItem.mandatory.is_(True))
        .order_by(RecoveryItem.id)
        .all()
    )
    out = []
    for item in rows:
        plan = item.plan
        if plan is not None and plan.status == "superseded":
            continue
        faculty_authored = bool((item.assessment_criteria or "").strip())
        if not faculty_authored and not (
            plan is not None and plan.status == "authorized"
        ):
            continue
        st = item_state(db, item)
        reason = None
        if not st["verified"]:
            reason = "not_verified"
        elif item.gap_id and item.competency_id and not is_demo:
            if not faculty_authored:
                reason = "missing_assessment_criteria"
            else:
                _gap = db.get(CompetencyGap, item.gap_id)
                _required = (
                    _gap.required_level
                    if _gap is not None and _gap.case_id == case.id
                    else None
                )
                if not _competency_validated(
                    db,
                    case.id,
                    item.competency_id,
                    _required,
                    expected_criteria=(item.assessment_criteria or "").strip() or None,
                ):
                    reason = "competency_not_validated"
        if reason:
            out.append(
                {
                    "item_id": item.id,
                    "title": item.title,
                    "gap_id": item.gap_id,
                    "competency_id": item.competency_id,
                    "submission_state": st["submission_state"],
                    "resubmission_requested": st["resubmission_requested"],
                    "incomplete_reason": reason,
                }
            )
    return out


# ----- server-enforced approval blocks --------------------------------------


def approval_blockers(
    db: Session, case: StudentCase, analysis: Optional[Analysis]
) -> list[dict[str, Any]]:
    """Every reason an APPROVAL must be refused. Empty list = direct path."""
    blocks: list[dict[str, Any]] = []

    if case.archived_at is not None:
        blocks.append(
            {
                "code": "case_archived",
                "message": f"Case {case.case_code} is archived and cannot receive a decision.",
            }
        )

    # Release gate: a student-PROPOSED curriculum selection is diagnostic
    # input only. It may drive preliminary estimates and provisional
    # analysis, but it can never silently become the authoritative scope
    # of an approval — a reviewer must confirm the pins first. Legacy
    # unpinned cases (curated records predating pinning) are unaffected.
    if getattr(case, "curriculum_pin_status", None) == "proposed":
        blocks.append(
            {
                "code": "curriculum_not_confirmed",
                "message": (
                    "The previous/intended curricula are student-proposed "
                    "and not yet confirmed by a reviewer. Confirm the "
                    "curriculum pins before approval."
                ),
            }
        )

    if analysis is None:
        blocks.append(
            {
                "code": "no_analysis",
                "message": "No analysis exists for this case — run the credit transfer analysis first.",
            }
        )
    else:
        if analysis.stale:
            blocks.append(
                {
                    "code": "stale_analysis",
                    "analysis_id": analysis.id,
                    "message": (
                        f"Analysis {analysis.id} is stale "
                        f"({analysis.stale_reason or 'evidence changed since the run'}) "
                        "— re-run the analysis before approval."
                    ),
                }
            )
        detail: dict[str, Any] = {}
        try:
            detail = json.loads(analysis.policy_detail_json or "{}") or {}
        except (ValueError, TypeError):
            detail = {}
        overall = detail.get("overall_status") or analysis.policy_status
        if overall != "eligible":
            reason = detail.get("reason") or (
                f"Policy evaluation status is '{overall}' — approval requires 'eligible'."
            )
            blocks.append(
                {
                    "code": "policy_not_eligible",
                    "analysis_id": analysis.id,
                    "policy_status": overall,
                    "message": reason,
                }
            )
        for r in detail.get("results") or []:
            if r.get("mandatory") and r.get("status") != "pass":
                blocks.append(
                    {
                        "code": "mandatory_policy_rule",
                        "analysis_id": analysis.id,
                        "rule_code": r.get("rule_code"),
                        "rule_status": r.get("status"),
                        "message": (
                            f"Mandatory policy rule '{r.get('rule_code') or r.get('rule_name')}' "
                            f"is '{r.get('status')}': {r.get('explanation') or 'no explanation recorded'}"
                        ),
                    }
                )

    incomplete = mandatory_incomplete_items(db, case)
    if incomplete:
        blocks.append(
            {
                "code": "mandatory_recovery_incomplete",
                "items": incomplete,
                "message": (
                    "Mandatory bridge task(s) not yet verified: "
                    + ", ".join(f"#{i['item_id']} {i['title']}" for i in incomplete)
                ),
            }
        )
    return blocks


# ----- recognized credit proposal (server-side default) ----------------------


def propose_recognized_items(db: Session, analysis: Analysis) -> list[dict[str, Any]]:
    """Default course-level recognized credits for the approver to confirm.

    Policy-auto-approved pairs first; evidence-supported candidates as the
    fallback. Each TARGET record is counted at most once (no double
    recognition), and each SOURCE record is proposed at most once — the
    same previous-course evidence is never spent twice by the system
    proposal (a shared-source split remains an explicit approver decision
    via the explicit-list override, never a silent system sum). Only
    credit-bearing requirements qualify.
    """
    proposed: list[dict[str, Any]] = []
    seen: set[int] = set()
    seen_sources: set[int] = set()

    def _pass(predicate) -> None:
        for pair in analysis.pairs:
            if pair.target_record_id is None or pair.target_record_id in seen:
                continue
            if pair.source_record_id is not None and pair.source_record_id in seen_sources:
                continue
            if not predicate(pair):
                continue
            rec = db.get(AcademicRecord, pair.target_record_id)
            if rec is None:
                continue
            info = classify_record(db, rec)
            if info.get("category") != CREDIT_BEARING:
                continue
            seen.add(pair.target_record_id)
            if pair.source_record_id is not None:
                seen_sources.add(pair.source_record_id)
            auto = pair.auto_approved and not pair.requires_faculty_review
            proposed.append(
                {
                    "source_record_id": pair.source_record_id,
                    "pair_id": pair.id,
                    "course_code": pair.target_code,
                    "course_title": pair.target_title,
                    "credits": float(
                        pair.target_credits
                        if pair.target_credits is not None
                        else info.get("credits") or 0.0
                    ),
                    "basis": (
                        f"Analysis pair #{pair.id} ({pair.pair_status}) "
                        f"target {pair.target_code or pair.target_record_id}"
                        + (
                            " — policy auto-approved"
                            if auto
                            else " — evidence-supported candidate recognized by the approver"
                        )
                    ),
                }
            )

    _pass(lambda p: p.auto_approved and not p.requires_faculty_review)
    if not proposed:
        _pass(lambda p: p.pair_status == "evidence_supported")
    return proposed


# ----- one-transaction publish ----------------------------------------------


def _metric_value(metrics: dict[str, Any], key: str) -> Optional[float]:
    m = metrics.get(key)
    if isinstance(m, dict):
        v = m.get("value")
        if isinstance(v, (int, float)):
            return float(v)
    return None


def _credit_separation(
    db: Session, case: StudentCase, recognized_total: float
) -> dict[str, Optional[float]]:
    """Earned vs candidate vs officially recognized — never merged."""
    earned: Optional[float] = None
    candidate: Optional[float] = None
    try:
        from app.services.credit_metrics import compute_case_credit_metrics

        cm = compute_case_credit_metrics(db, case.id)
        metrics = dict(cm.get("metrics") or {})
        earned = _metric_value(metrics, "verified_earned_credits")
        candidate = _metric_value(metrics, "potential_transferable_credits")
    except LookupError:
        pass
    return {
        "earned": earned,
        "candidate": candidate,
        "recognized": round(float(recognized_total), 3),
    }


def _decision_recognized_items(decision: FinalDecision) -> list[dict[str, Any]]:
    return [
        {
            "id": c.id,
            "source_record_id": c.source_record_id,
            "pair_id": c.pair_id,
            "course_code": c.course_code,
            "course_title": c.course_title,
            "credits": c.credits,
            "basis": c.basis,
        }
        for c in sorted(decision.recognized_credits, key=lambda x: x.id)
    ]


def decision_out(db: Session, decision: FinalDecision) -> dict[str, Any]:
    items = _decision_recognized_items(decision)
    snapshot: dict[str, Any] = {}
    if decision.snapshot_json:
        try:
            snapshot = json.loads(decision.snapshot_json)
        except (ValueError, TypeError):
            snapshot = {}
    credits = snapshot.get("credits")
    if not isinstance(credits, dict):
        case = db.get(StudentCase, decision.case_id)
        credits = (
            _credit_separation(db, case, sum(float(i["credits"]) for i in items))
            if case is not None
            else {"earned": None, "candidate": None, "recognized": 0.0}
        )
    return {
        "id": decision.id,
        "case_id": decision.case_id,
        "analysis_id": decision.analysis_id,
        "decision": decision.decision,
        "reason": decision.reason,
        "reentry_semester": decision.reentry_semester,
        "decided_by": {
            "id": decision.decided_by,
            "username": decision.decided_by_username,
            "role": decision.decided_by_role,
        },
        "published_at": decision.published_at.isoformat() if decision.published_at else None,
        "policy_version": decision.policy_version,
        "evidence_fingerprint": decision.evidence_fingerprint,
        "recognized_items": items,
        "recognized_total": round(sum(float(i["credits"]) for i in items), 3),
        "credits": credits,
        "has_snapshot": bool(decision.snapshot_json),
    }


def publish_decision(
    db: Session, user: User, case: StudentCase, payload: dict[str, Any]
) -> dict[str, Any]:
    """Validate, then publish decision + recognized credits + case event
    in ONE transaction. Caller must already have enforced authentication,
    ``require_approver`` and ``ensure_case_access``.
    """
    decision_kind = payload.get("decision")
    reason = (payload.get("reason") or "").strip() or None
    reentry = (payload.get("reentry_semester") or "").strip() or None

    if decision_kind not in ("approved", "declined", "returned"):
        raise HTTPException(400, "decision must be approved, declined or returned")
    if decision_kind in ("declined", "returned") and not reason:
        raise HTTPException(400, "A reason is required to decline or return a case")
    if decision_kind == "approved" and not reentry:
        raise HTTPException(400, "Approval requires the re-entry semester")

    if case.archived_at is not None:
        raise HTTPException(409, "Archived cases cannot receive a decision")

    # Exactly one terminal decision per case — clean 409 before the race.
    if latest_terminal_decision(db, case.id) is not None:
        raise HTTPException(
            409, "This case already has a published final decision"
        )

    analysis_id = payload.get("analysis_id")
    if analysis_id is not None:
        analysis = db.get(Analysis, analysis_id)
        if analysis is None or analysis.case_id != case.id:
            raise HTTPException(400, "analysis_id not found for this case")
    else:
        analysis = latest_analysis(db, case.id)

    if decision_kind == "approved":
        blocks = approval_blockers(db, case, analysis)
        if blocks:
            raise HTTPException(
                409,
                {
                    "message": "Approval blocked — resolve every blocking condition first",
                    "blocks": blocks,
                },
            )

    # The report payload is frozen AFTER the recognised credits are stored
    # (but BEFORE the case status changes): the published report must show the
    # approved credits of THIS decision, and it must never change afterwards.
    if decision_kind == "approved":
        raw_items = payload.get("recognized_items")
        if raw_items is None:
            items = propose_recognized_items(db, analysis) if analysis else []
        else:
            if not isinstance(raw_items, list):
                raise HTTPException(400, "recognized_items must be a list")
            items = []
            _seen_recognition_keys: set[tuple[Any, Any]] = set()
            for i, raw in enumerate(raw_items):
                if not isinstance(raw, dict):
                    raise HTTPException(400, f"recognized_items[{i}] must be an object")
                # Integrity guard (not an allocation rule): the identical
                # recognition (same source record + same target course)
                # may not be listed twice. A legitimate split lists the
                # same source against *different* target courses.
                _dup_key = (raw.get("source_record_id"), raw.get("course_code"))
                if _dup_key in _seen_recognition_keys and (
                    _dup_key[0] is not None or _dup_key[1]
                ):
                    raise HTTPException(
                        400,
                        f"recognized_items[{i}] duplicates an earlier item "
                        f"(source_record_id={_dup_key[0]!r}, course_code={_dup_key[1]!r})",
                    )
                _seen_recognition_keys.add(_dup_key)
                try:
                    credits = float(raw.get("credits"))
                except (TypeError, ValueError):
                    raise HTTPException(
                        400, f"recognized_items[{i}].credits must be a number"
                    )
                if credits < 0:
                    raise HTTPException(
                        400, f"recognized_items[{i}].credits must not be negative"
                    )
                items.append(
                    {
                        "source_record_id": raw.get("source_record_id"),
                        "pair_id": raw.get("pair_id"),
                        "course_code": raw.get("course_code"),
                        "course_title": raw.get("course_title"),
                        "credits": credits,
                        "basis": (raw.get("basis") or "").strip() or None,
                    }
                )
    else:
        items = []

    # Phase 8 §9 shared-source allocation guard (explicit lists only; the
    # system proposal never spends one source twice). Reusing ONE source
    # record for MULTIPLE target courses is a split allocation: every part
    # needs a recorded justification (basis) and the parts may not exceed
    # the source course's own credits. No ratio is invented — an
    # unresolvable source credit figure fails closed.
    if decision_kind == "approved" and raw_items is not None:
        _by_source: dict[Any, list[dict[str, Any]]] = {}
        for _i in items:
            if _i.get("source_record_id") is not None:
                _by_source.setdefault(_i["source_record_id"], []).append(_i)
        # Phase 8 focused §1: free-text justification alone never establishes
        # a split allocation. An authorized allocation rule must exist in
        # institutional configuration (active, stored non-illustrative,
        # in-scope for this case); absent one, the conflict stays unresolved
        # and publication fails closed — no ratio or exception is invented.
        def _has_authorized_allocation_rule() -> bool:
            from app.services.pathway_service import _scope_matches, _setting_list
            from app.services.recovery_catalog import target_scope

            _scope = target_scope(
                db,
                target_version_id=getattr(case, "target_curriculum_version_id", None),
                institution=getattr(case, "target_institution", None),
                programme=getattr(case, "programme", None),
            )
            for _entry in _setting_list(db, "shared_source_allocation_rules"):
                if _entry.get("active") is not True:
                    continue
                if _scope_matches(_entry, course_code="", scope=_scope):
                    return True
            return False

        for _sid, _group in _by_source.items():
            if len({_g.get("course_code") for _g in _group}) <= 1:
                continue
            if not _has_authorized_allocation_rule():
                raise HTTPException(
                    400,
                    "Split allocation requires an authorized allocation rule in "
                    "institutional configuration — none is configured for this "
                    "case, so the shared-source conflict remains unresolved",
                )
            for _g in _group:
                if not (str(_g.get("basis") or "").strip()):
                    raise HTTPException(
                        400,
                        "Split allocation of one source course across multiple "
                        "targets requires a recorded justification (basis) on "
                        "every part",
                    )
            _src = db.get(AcademicRecord, _sid)
            _cap = None
            if _src is not None and _src.course_version is not None:
                _cap = _src.course_version.credits
            if _cap is None:
                raise HTTPException(
                    400,
                    "Cannot establish the source course credits for a split "
                    "allocation — resolve the shared-source conflict first",
                )
            _sum = round(sum(float(_g["credits"]) for _g in _group), 3)
            if _sum > float(_cap) + 1e-9:
                raise HTTPException(
                    400,
                    f"Split allocation for source record {_sid} totals {_sum} "
                    f"credits, exceeding the source course's {_cap} credits",
                )

    recognized_total = round(sum(float(i["credits"]) for i in items), 3)
    credits = _credit_separation(db, case, recognized_total)
    published_at = utcnow()

    row = FinalDecision(
        case_id=case.id,
        analysis_id=analysis.id if analysis else None,
        decision=decision_kind,
        reason=reason,
        reentry_semester=reentry,
        decided_by=user.id,
        decided_by_username=user.username,
        decided_by_role=user.role,
        published_at=published_at,
        policy_version=analysis.policy_version if analysis else None,
        evidence_fingerprint=analysis.evidence_fingerprint if analysis else None,
    )
    for i in items:
        row.recognized_credits.append(
            RecognizedCredit(
                case_id=case.id,
                source_record_id=i.get("source_record_id"),
                pair_id=i.get("pair_id"),
                course_code=i.get("course_code"),
                course_title=i.get("course_title"),
                credits=float(i["credits"]),
                basis=i.get("basis"),
            )
        )
    db.add(row)
    # Phase 8 focused §3: a concurrent conflicting publish can hit the
    # one-terminal-decision unique index at FLUSH time (before commit).
    # Roll back cleanly and surface the same 409 as the commit backstop —
    # never a raw integrity/driver error, never a partial write.
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            409, "This case already has a published final decision"
        )
    except OperationalError as _op:
        db.rollback()
        if "locked" in str(_op).lower():
            raise HTTPException(
                409,
                "A concurrent publication is in progress for this case — retry",
            )
        raise

    # Freeze the report AFTER the recognised credits are stored (and BEFORE
    # the case status changes): the published report shows the approved
    # credits of THIS decision, and it never changes afterwards.
    report: dict[str, Any] = {}
    if analysis is not None:
        from app.engines.report_service import case_report_payload

        report = case_report_payload(db, case, analysis_id=analysis.id)
    # Phase 4: the published report states the decision itself, so the student
    # report, the decision view and the API all show the same recognised
    # credits. The block is frozen with the report and never changes later.
    report["published_decision"] = {
        "decision": decision_kind,
        "reason": reason,
        "reentry_semester": reentry,
        "recognized_items": items,
        "recognized_total": recognized_total,
        "credits": credits,
        "published_at": published_at.isoformat(),
        "published_by": user.username,
    }

    snapshot = {
        "snapshot_version": 1,
        "published_at": published_at.isoformat(),
        "published_by": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
        },
        "decision": {
            "decision": decision_kind,
            "reason": reason,
            "reentry_semester": reentry,
            "analysis_id": analysis.id if analysis else None,
            "policy_version": analysis.policy_version if analysis else None,
            "evidence_fingerprint": analysis.evidence_fingerprint if analysis else None,
            "recognized_total": recognized_total,
        },
        "recognized_items": items,
        "credits": credits,
        "report": report,
    }
    row.snapshot_json = json.dumps(snapshot, default=str)

    if decision_kind == "approved":
        case.status = "approved"
    elif decision_kind == "declined":
        case.status = "declined"
    else:
        case.status = "awaiting_review"
        case.correction_reason = reason

    auth_lib.record_event(
        db,
        case.id,
        "decision_published",
        user,
        {
            "decision": decision_kind,
            "reason": reason,
            "reentry_semester": reentry,
            "analysis_id": analysis.id if analysis else None,
            "recognized_total": recognized_total,
            "recognized_count": len(items),
        },
    )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            409, "This case already has a published final decision"
        )
    except OperationalError as _op:
        db.rollback()
        if "locked" in str(_op).lower():
            raise HTTPException(
                409,
                "A concurrent publication is in progress for this case — retry",
            )
        raise
    db.refresh(row)
    return decision_out(db, row)
