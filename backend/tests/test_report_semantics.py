"""Focused regression tests for two Final Case Report semantics fixes.

1. Coverage scope — the re-entry condition reports ANALYSIS-WIDE Eq.3 together
   with the analysis-wide unresolved-mapping count; the selected pair's
   Eq.3 (pair-scoped, possibly ok) is reference only and never drives the
   condition. On-screen, PDF and CSV all carry both labels.
2. Remaining target credits — confirmed remaining (faculty-approved transfers
   only) is reported separately from the conditional projection that assumes
   potential transfers get approval; the ambiguous single figure is gone from
   the report layer and no target credit is subtracted twice.

SYNTHETIC / ILLUSTRATIVE DATA ONLY — nothing here is a real credit decision.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engines.report_service import (  # noqa: E402
    case_report_payload,
    report_csv_bytes,
    report_pdf_bytes,
)
from tests.test_phase3_end_to_end import (  # noqa: E402
    Lab,
    _LAB_REGISTRY,
    _adjudicate_all,
)


@pytest.fixture(autouse=True)
def _semantics_cleanup():
    """Drain the shared phase-3 Lab registry after each test in this module."""
    yield
    if not _LAB_REGISTRY:
        return
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        for lab in list(_LAB_REGISTRY):
            lab.cleanup(db)
        db.commit()
    finally:
        db.close()
        _LAB_REGISTRY.clear()


def _eq_by(payload) -> dict:
    return {e["equation"]: e for e in payload["equations"]}


def _condition(payload, cid: str) -> dict:
    return next(
        c for c in payload["reentry_assessment"]["conditions"] if c["id"] == cid
    )


def _pdf_text(payload) -> bytes:
    import fitz

    with fitz.open(stream=report_pdf_bytes(payload), filetype="pdf") as doc:
        raw = "\n".join(page.get_text() for page in doc)
    # Strip ALL whitespace so substring checks survive PDF line reflow.
    return b"".join(raw.encode("utf-8").split())


# ---------------------------------------------------------------------------
# Issue 1 — pair-scoped vs analysis-wide Eq. 3 in the re-entry condition
# ---------------------------------------------------------------------------

class TestCoverageScopeSeparation:
    def test_reentry_condition_uses_analysis_wide_eq3_and_unresolved(self, env):
        from app.models import OutcomeMapping
        from app.routers.analysis import recompute_coverage

        lab = Lab(env, "Rep-CovScope")
        # Pair A: same-code courses with outcomes on both sides (will be
        # adjudicated so its pair-scoped Eq.1-Eq.5 all qualify).
        s1 = lab.add_course(
            "source", "RC101", "Data Structures", year=2023,
            verified=True, grade="A",
            description="arrays, linked lists, stacks, queues, trees",
            syllabus="arrays, linked lists, stacks, queues, trees",
            outcomes=["Implement stacks, queues, and linked lists."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s1, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "RC101", "Data Structures", year=2026,
            description="arrays, linked lists, stacks, queues, trees, graphs",
            syllabus="arrays, linked lists, stacks, queues, trees, graphs",
            outcomes=["Implement stacks, queues, linked lists, trees, and graphs."],
            prereq_status="confirmed_none",
        )
        # Pair B: left unresolved so the analysis-wide coverage output and the
        # unresolved-mapping count stay incomplete (like the live CASE-001).
        s2 = lab.add_course(
            "source", "RC102", "Discrete Mathematics", year=2023,
            verified=True, grade="B",
            description="discrete mathematics: logic, sets, relations, graphs",
            syllabus="logic, sets, relations, graphs",
            outcomes=["Apply logic, sets, relations and graphs."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s2, letter_grade="B", credit_earned=4)
        lab.add_course(
            "target", "RC102", "Discrete Mathematics", year=2026,
            description="discrete mathematics: logic, sets, relations, graphs, proofs",
            syllabus="logic, sets, relations, graphs, proofs",
            outcomes=["Apply logic, sets, relations, graphs, and proofs."],
            prereq_status="confirmed_none",
        )

        a = lab.run()
        assert len(a.pairs) >= 2, "need two pairs to separate the scopes"
        # Adjudicate ONLY a pair that is not pairs[0]: recompute_coverage
        # copies pairs[0].coverage_json into analysis.coverage_json, so the
        # analysis-wide output stays derived from the unresolved headline pair.
        target_pair = next(p for p in a.pairs if p.id != a.pairs[0].id)
        rows = [m for m in a.outcome_mappings if m.pair_id == target_pair.id]
        assert rows, "the adjudicated pair must carry outcome mappings"
        for m in rows:
            m.coverage_status = "reviewer_covered"
            m.covered_flag = True
            m.resolved_for_calc = True
            m.reviewer_notes = m.reviewer_notes or "explicit reviewer decision (test)"
        env["db"].flush()
        recompute_coverage(a.id, env["db"])
        env["db"].expire_all()

        payload = case_report_payload(env["db"], lab.case, analysis_id=a.id)

        # Pair-scoped Eq.3 row: ok with a value, scoped to the selected pair.
        scope = payload["equations_scope"]
        assert scope["type"] == "selected_pair"
        assert scope["pair_id"] == target_pair.id
        eq3 = _eq_by(payload)["eq3_coverage"]
        assert eq3["status"] == "ok" and eq3["value"] is not None
        assert eq3["scope"]["type"] == "selected_pair"

        # The condition runs analysis-wide: incomplete coverage + unresolved.
        cond = _condition(payload, "outcome_coverage_resolved")
        assert cond["analysis_eq3_status"] != "ok"
        assert cond["unresolved_mappings"] > 0
        assert cond["met"] is False, (
            "a pair-scoped ok must never satisfy the analysis-wide condition"
        )
        # Pair-scoped values are carried separately as reference.
        assert cond["pair_eq3_status"] == "ok"
        assert cond["pair_eq3_value"] == pytest.approx(eq3["value"])
        assert cond["selected_pair_id"] == target_pair.id

        # Evidence text distinguishes both scopes explicitly.
        assert "analysis-wide Eq.3" in cond["evidence"]
        assert "selected-pair Eq.3" in cond["evidence"]
        assert "pair scope only" in cond["evidence"]

        # On-screen scope note also separates the two.
        assert "analysis-wide" in (scope.get("note") or "").lower()

        # CSV and PDF carry the same distinction.
        csv_text = report_csv_bytes(payload).decode("utf-8")
        assert "analysis-wide Eq.3" in csv_text
        assert "selected-pair Eq.3" in csv_text
        pdf_flat = _pdf_text(payload)
        assert b"analysis-wideEq.3" in pdf_flat
        assert b"selected-pairEq.3" in pdf_flat


# ---------------------------------------------------------------------------
# Issue 2 — confirmed vs projected remaining target credits
# ---------------------------------------------------------------------------

class TestRemainingTargetCreditsSplit:
    def test_confirmed_and_projected_remaining_are_separate(self, env):
        lab = Lab(env, "Rep-RemainCreds")
        s = lab.add_course(
            "source", "RMC101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=["Implement functions using variables, loops, and conditionals."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "RMC101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=["Implement functions using variables, loops, and conditionals."],
            prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "RMC301", "Distributed Systems", year=2026,
            description="Distributed systems: consensus, replication.",
            syllabus="consensus, replication",
            outcomes=["Explain consensus and replication."],
            prereq_status="confirmed_none",
        )
        lab.rule("REP2-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)

        payload = case_report_payload(env["db"], lab.case, analysis_id=a.id)
        metrics = payload["credit_context"]["metrics"]
        req = metrics["target_requirement_credits"]["value"]
        pot = metrics["potential_transferable_credits"]["value"]
        appr = metrics["faculty_approved_transferable_credits"]["value"]
        assert req > 0 and pot > 0, "scenario must yield a potential candidate"
        assert appr == 0.0, "no faculty approval exists in this scenario"

        # The ambiguous single figure is gone from the report layer.
        assert "target_credits_still_required" not in metrics
        confirmed = metrics["target_credits_still_required_confirmed"]["value"]
        projected = metrics["target_credits_still_required_if_potential_approved"]["value"]
        assert confirmed == round(max(req - appr, 0.0), 3)
        assert projected == round(max(req - appr - pot, 0.0), 3)
        # No double-count: confirmed − projected equals the potential figure
        # exactly (each target course subtracted at most once).
        assert confirmed > projected
        assert round(confirmed - projected, 3) == round(pot, 3)

        # Re-entry academic position shows the same two figures, not one.
        ap = payload["reentry_assessment"]["academic_position"]
        assert "target_credits_still_required" not in ap
        assert ap["target_requirement_credits"] == req
        assert ap["target_credits_still_required_confirmed"] == confirmed
        assert ap["target_credits_still_required_if_potential_approved"] == projected

        # The underlying service metric is untouched (other consumers keep it).
        from app.services.credit_metrics import compute_case_credit_metrics

        svc = compute_case_credit_metrics(env["db"], lab.case.id)["metrics"]
        assert svc["target_credits_still_required"]["value"] == projected

        # CSV alignment: both split figures with labels, no ambiguous row.
        csv_text = report_csv_bytes(payload).decode("utf-8")
        assert "target_credits_still_required_confirmed" in csv_text
        assert "target_credits_still_required_if_potential_approved" in csv_text
        assert "credit_context_metric,target_credits_still_required," not in csv_text
        assert "reentry,target_credits_still_required_confirmed" in csv_text

        # PDF alignment: both figures labelled.
        pdf_text = _pdf_text(payload)
        assert b"CONFIRMED" in pdf_text
        assert b"PROJECTED" in pdf_text
