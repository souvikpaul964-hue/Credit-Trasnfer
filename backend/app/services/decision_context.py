"""Phase 8: canonical explainable academic decision context.

Consolidates ALREADY-computed evidence (approval blockers, Eq/policy
analysis state, Phase 7 pathway selection + recovery lineage + competency
validations, credit separation, shared-source pair conflicts) into one
payload consumed identically by the API, Faculty Workspace, approver
interface and student status views. Nothing is recomputed from raw
mathematics here and no confidence percentage is fabricated: every value
is a stored record, a stored analysis field, or a direct consequence of
the canonical blocker computation.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    CompetencyAssessment,
    CompetencyGap,
    PathwaySelection,
    RecoveryPlan,
    StudentCase,
)
from app.services.decision_service import (
    _credit_separation,
    approval_blockers,
    latest_analysis,
    latest_terminal_decision,
    mandatory_incomplete_items,
    propose_recognized_items,
)

# Blocker-code -> readiness category, in precedence order. Categories are
# the §7 distinctions: ready / further review / policy blocked / recovery
# pending / missing configuration / stale evidence.
_CATEGORY_PRECEDENCE = (
    ("stale_evidence", {"stale_analysis"}),
    ("policy_blocked", {"policy_not_eligible", "mandatory_policy_rule"}),
    ("recovery_pending", {"mandatory_recovery_incomplete"}),
    ("missing_configuration", {"no_analysis"}),
    ("further_review", {"curriculum_not_confirmed", "case_archived"}),
)


def _categorize(blocks: list[dict[str, Any]], terminal: bool) -> str:
    if terminal:
        return "decision_published"
    codes = {b.get("code") for b in blocks}
    for state, members in _CATEGORY_PRECEDENCE:
        if codes & members:
            return state
    return "ready_for_decision" if not blocks else "further_review"


def _shared_source_conflicts(analysis) -> list[dict[str, Any]]:
    """One source record paired to multiple target records in the analysis."""
    if analysis is None:
        return []
    by_source: dict[int, dict[str, Any]] = {}
    for pair in analysis.pairs:
        if pair.source_record_id is None or pair.target_record_id is None:
            continue
        entry = by_source.setdefault(
            pair.source_record_id,
            {
                "source_record_id": pair.source_record_id,
                "source_code": pair.source_code,
                "target_record_ids": [],
                "target_codes": [],
                "pair_ids": [],
            },
        )
        if pair.target_record_id not in entry["target_record_ids"]:
            entry["target_record_ids"].append(pair.target_record_id)
            entry["target_codes"].append(pair.target_code)
        entry["pair_ids"].append(pair.id)
    return [e for e in by_source.values() if len(e["target_record_ids"]) > 1]


def _validated_competencies(db: Session, case_id: int) -> list[dict[str, Any]]:
    """Latest sufficient assessment per competency (provenance preserved)."""
    rows = (
        db.query(CompetencyAssessment)
        .filter(
            CompetencyAssessment.case_id == case_id,
            CompetencyAssessment.validation_outcome == "sufficient",
            CompetencyAssessment.demonstrated_proficiency.isnot(None),
        )
        .order_by(
            CompetencyAssessment.assessment_date.desc(),
            CompetencyAssessment.id.desc(),
        )
        .all()
    )
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.competency_id in seen:
            continue
        seen.add(r.competency_id)
        out.append(
            {
                "competency_id": r.competency_id,
                "demonstrated_proficiency": r.demonstrated_proficiency,
                "rubric": r.rubric,
                "reviewer": r.reviewer,
                "assessment_date": r.assessment_date,
                "assessment_type": r.assessment_type,
            }
        )
    return out


def build_decision_context(
    db: Session,
    case: StudentCase,
    analysis=None,
    *,
    blocks: Optional[list[dict[str, Any]]] = None,
    terminal: Optional[bool] = None,
) -> dict[str, Any]:
    """Canonical decision context for one case (see module docstring)."""
    from app.models import Analysis

    if analysis is None:
        analysis = latest_analysis(db, case.id)
    if terminal is None:
        terminal = latest_terminal_decision(db, case.id) is not None
    if blocks is None:
        blocks = [] if terminal else approval_blockers(db, case, analysis)

    selection = (
        db.query(PathwaySelection)
        .filter(
            PathwaySelection.case_id == case.id,
            PathwaySelection.selection_status == "selected",
        )
        .first()
    )
    plans = (
        db.query(RecoveryPlan)
        .filter(RecoveryPlan.case_id == case.id)
        .order_by(RecoveryPlan.id)
        .all()
    )
    incomplete = mandatory_incomplete_items(db, case)
    gaps = [
        {
            "gap_id": g.id,
            "competency_id": g.competency_id,
            "required_level": g.required_level,
            "demonstrated_level": g.demonstrated_level,
            "gap_status": g.gap_status,
            "validation_status": g.validation_status,
        }
        for g in db.query(CompetencyGap).filter(CompetencyGap.case_id == case.id).order_by(CompetencyGap.id).all()
        if g.gap_status != "no_gap_assessed"
    ]
    conflicts = _shared_source_conflicts(analysis)
    validated = _validated_competencies(db, case.id)

    # Phase 8 focused §5: a TERMINAL case's context is historical. Credits,
    # gaps and explanations come from the frozen published snapshot — never
    # from mutable current configuration — so later policy/curriculum/
    # recovery/criteria changes cannot silently rewrite the decision.
    snapshot: dict[str, Any] = {}
    term = None
    if terminal:
        from app.services.decision_service import latest_terminal_decision as _ltd

        term = _ltd(db, case.id)
        if term is not None and term.snapshot_json:
            try:
                import json as _json

                snapshot = _json.loads(term.snapshot_json) or {}
            except (ValueError, TypeError):
                snapshot = {}

    if terminal and snapshot:
        proposed_total = round(
            float((snapshot.get("decision") or {}).get("recognized_total") or 0.0), 3
        )
        credits = snapshot.get("credits") or _credit_separation(db, case, proposed_total)
        frozen_gaps = (snapshot.get("report") or {}).get("competency_gaps") or []
        gaps = [
            {
                "gap_id": g.get("id") if isinstance(g, dict) else None,
                "competency_id": g.get("competency_id") if isinstance(g, dict) else None,
                "required_level": g.get("required_level") if isinstance(g, dict) else None,
                "demonstrated_level": g.get("demonstrated_level") if isinstance(g, dict) else None,
                "gap_status": g.get("gap_status") if isinstance(g, dict) else None,
                "validation_status": g.get("validation_status") if isinstance(g, dict) else None,
            }
            for g in frozen_gaps
            if isinstance(g, dict) and g.get("gap_status") not in (None, "no_gap_assessed")
        ]
        conflicts = []
        # §14: validated competencies at publication come from the frozen
        # snapshot report assessments — assessments appended AFTER
        # publication must not enter the historical context.
        _snap_assessments = (snapshot.get("report") or {}).get("assessments")
        if isinstance(_snap_assessments, list):
            validated = [
                {
                    "competency_id": None,
                    "competency_name": a.get("competency") if isinstance(a, dict) else None,
                    "demonstrated_proficiency": a.get("proficiency") if isinstance(a, dict) else None,
                    "rubric": None,
                    "reviewer": a.get("reviewer") if isinstance(a, dict) else None,
                    "assessment_date": a.get("date") if isinstance(a, dict) else None,
                    "assessment_type": a.get("type") if isinstance(a, dict) else None,
                }
                for a in _snap_assessments
                if isinstance(a, dict) and a.get("outcome") == "sufficient"
            ]
    elif terminal:
        proposed_total = (
            round(sum(float(c.credits) for c in term.recognized_credits), 3) if term else 0.0
        )
        credits = _credit_separation(db, case, proposed_total)
    elif analysis is not None:
        proposed_total = round(
            sum(float(i["credits"]) for i in propose_recognized_items(db, analysis)), 3
        )
        credits = _credit_separation(db, case, proposed_total)
    else:
        proposed_total = 0.0
        credits = _credit_separation(db, case, proposed_total)

    explanations: list[str] = []
    if analysis is not None:
        explanations.append(
            f"Analysis #{analysis.id} (policy status '{analysis.policy_status or 'not evaluated'}', "
            f"recommendation category '{analysis.recommendation_category or 'unavailable'}', "
            f"policy version '{analysis.policy_version or 'unrecorded'}', "
            f"evidence fingerprint '{analysis.evidence_fingerprint or 'unrecorded'}')."
        )
    else:
        explanations.append(
            "No analysis exists for this case yet — run the credit transfer analysis first."
        )
    for b in blocks:
        explanations.append(f"Blocker [{b.get('code')}]: {b.get('message')}")
    if selection is not None:
        explanations.append(
            f"Authorized selected pathway {selection.pathway_id}"
            + (" (conditional — open items were recorded at selection)" if selection.conditional else "")
            + f" selected by {selection.selected_by_username or 'faculty'}."
        )
    else:
        explanations.append(
            "No authorized pathway selection is recorded for this case (candidates remain advisory)."
        )
    if incomplete:
        explanations.append(
            "Mandatory recovery still incomplete: "
            + ", ".join(f"#{i['item_id']} {i['title']} ({i['incomplete_reason']})" for i in incomplete)
            + "."
        )
    elif plans:
        explanations.append(
            "No mandatory recovery obligation is currently incomplete on a live authorized plan."
        )
    if validated:
        explanations.append(
            f"{len(validated)} competency validation(s) recorded by faculty assessment "
            "(latest sufficient per competency; provenance listed)."
        )
    if gaps:
        explanations.append(
            f"{len(gaps)} unresolved competency gap(s) remain on stored Eq.6 evidence."
        )
    if conflicts:
        explanations.append(
            "Shared-source conflicts: "
            + "; ".join(
                f"source #{c['source_record_id']} ({c['source_code'] or '?'}) is paired to "
                f"targets {', '.join(str(t) for t in c['target_codes'])}"
                for c in conflicts
            )
            + " — the system proposal never spends one source twice; a split needs recorded justification."
        )
    explanations.append(
        "Credits are reported separately as verified earned, candidate transferable, "
        "and officially recognized (published decision only) — they are never merged."
    )

    if terminal and snapshot:
        # Historical explainability: frozen snapshot values only.
        _sd = snapshot.get("decision") or {}
        explanations = [
            f"Published decision '{_sd.get('decision')}' by "
            f"{(snapshot.get('published_by') or {}).get('username') or term.decided_by_username}"
            f" at {snapshot.get('published_at') or (term.published_at.isoformat() if term and term.published_at else 'unrecorded')} "
            f"— historical context is taken from the frozen snapshot (recognized total "
            f"{_sd.get('recognized_total')}); later configuration changes do not rewrite it.",
        ]
        if _sd.get("reason"):
            explanations.append(f"Published reason: {_sd['reason']}")
        if _sd.get("reentry_semester"):
            explanations.append(f"Re-entry semester: {_sd['reentry_semester']}")
        explanations.append(
            f"Snapshot policy version '{_sd.get('policy_version') or 'unrecorded'}', "
            f"evidence fingerprint '{_sd.get('evidence_fingerprint') or 'unrecorded'}'."
        )

    return {
        "readiness": {
            "state": _categorize(blocks, terminal),
            "blockers": blocks,
            "ready": not terminal and not blocks,
            "terminal_decision_published": terminal,
        },
        "analysis": (
            {
                # Terminal: frozen snapshot identity, not the latest analysis.
                "id": (snapshot.get("decision") or {}).get("analysis_id"),
                "stale": False,
                "stale_reason": None,
                "policy_status": None,
                "policy_version": (snapshot.get("decision") or {}).get("policy_version"),
                "recommendation_category": None,
                "evidence_fingerprint": (snapshot.get("decision") or {}).get("evidence_fingerprint"),
            }
            if terminal and snapshot
            else {
                "id": analysis.id,
                "stale": bool(analysis.stale),
                "stale_reason": analysis.stale_reason,
                "policy_status": analysis.policy_status,
                "policy_version": analysis.policy_version,
                "recommendation_category": analysis.recommendation_category,
                "evidence_fingerprint": analysis.evidence_fingerprint,
            }
            if analysis is not None
            else None
        ),
        "selected_pathway": (
            {
                "id": selection.id,
                "pathway_id": selection.pathway_id,
                "fingerprint": selection.fingerprint,
                "conditional": bool(selection.conditional),
                "additional_learning": selection.additional_learning,
                "selected_by_username": selection.selected_by_username,
                "created_at": selection.created_at.isoformat() if selection.created_at else None,
            }
            if selection is not None
            else None
        ),
        "recovery": {
            "plans": [
                {
                    "id": p.id,
                    "status": p.status,
                    "supersedes_id": p.supersedes_id,
                    "pathway_selection_id": p.pathway_selection_id,
                    "authorized_by_username": p.authorized_by_username,
                    "generation_fingerprint": p.generation_fingerprint,
                }
                for p in plans
            ],
            "mandatory_incomplete": incomplete,
        },
        "validated_competencies": validated,
        "unresolved_gaps": gaps,
        "shared_source_conflicts": conflicts,
        "credits": credits,
        "explanations": explanations,
    }
