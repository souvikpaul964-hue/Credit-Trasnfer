"""End-to-end academic recovery workflow — SAME case_id + analysis_id throughout.

SYNTHETIC / ILLUSTRATIVE DATA ONLY. Every student, course, grade, competency and
resource used here is fabricated for pipeline testing. Nothing here is real
institutional evidence and nothing here constitutes an official credit decision,
an admission/re-admission decision, or NEP 2020 / UGC / ABC compliance.

The workflow exercised by these tests (all scoped to ONE case and ONE analysis):

  1. Student Profile        — case created
  2. Academic Records       — source/target records (+ evidence)
  3. Credit Transfer Analysis — run_analysis -> pairs, mappings, gaps
  4. Learning Outcome Mapping — pair-scoped OutcomeMapping rows (Eq. 3 inputs)
  5. Academic Equivalence   — Eq. 5 block stored per pair (equivalence_json)
  6. Competency Gap Analysis — Eq. 6 rows scoped to analysis_id
  7. Academic Recovery Plan — Eq. 7 items scoped to analysis_id
  8. Final Case Report      — Eq. 1-7 execution points + re-entry assessment

Hard invariants asserted here (never relaxed):
  * every pair stays auto_approved=False (no automatic credit approval);
  * faculty_approved_transferable_credits stays 0.0 (no automatic credit award);
  * re-entry status is always "institutional confirmation required"
    (no re-entry rule is documented in this project, so none is invented);
  * missing evidence blocks Eq. 5/6/7 instead of being zero-filled;
  * a foreign analysis_id can never leak gaps, plans or report rows across cases.

The synthetic-scenario builder is reused from the audited phase-3 harness
(tests/test_phase3_end_to_end.py::Lab) so there is exactly one scenario
construction path in the project.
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
from app.services.analysis_service import generate_recovery_plan  # noqa: E402
from app.services.credit_metrics import compute_case_credit_metrics  # noqa: E402
from tests.test_phase3_end_to_end import Lab, _LAB_REGISTRY  # noqa: E402

REENTRY_STATUS = "institutional confirmation required"


@pytest.fixture(autouse=True)
def _workflow_cleanup():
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


# ---------------------------------------------------------------------------
# Synthetic scenarios (evidence-rich full chain vs. missing-evidence chain)
# ---------------------------------------------------------------------------

def _build_full(env, name: str, code: str) -> Lab:
    """Evidence-rich case: verified source + grade evidence + outcomes on both
    sides + competency requirement + validated assessment + recovery resource."""
    lab = Lab(env, name)
    src = lab.add_course(
        "source", f"{code}101", "Data Structures", year=2023,
        verified=True, grade="A",
        description="arrays, linked lists, stacks, queues, trees",
        syllabus="arrays, linked lists, stacks, queues, trees",
        outcomes=["Implement stacks, queues, and linked lists."],
        prereq_status="confirmed_none",
    )
    lab.evidence(src, letter_grade="A", credit_earned=4)
    lab.add_course(
        "target", f"{code}101", "Data Structures", year=2026,
        verified=False,
        description="arrays, linked lists, stacks, queues, trees, graphs",
        syllabus="arrays, linked lists, stacks, queues, trees, graphs",
        outcomes=["Implement stacks, queues, linked lists, trees, and graphs."],
        prereq_status="confirmed_none",
    )
    comp = lab.competency(f"{code}-COMP", "Data Structures Design")
    lab.requirement(
        lab.courses[f"target:{code}101:2026"], comp,
        required_level=3, criticality=5, urgency=4,
    )
    lab.resource(
        f"{code}-RES", "Data Structures Bridge Module", "bridge_module",
        f"{code}-COMP", hours=20,
    )
    # Validated assessment that still shows a real gap (1 < 3).
    lab.assessment(comp, proficiency=1, outcome="sufficient")
    return lab


def _build_missing(env) -> Lab:
    """CASE-001-like case: unverified records, no grades, no evidence, no
    outcomes, no competencies. Every downstream stage must stay incomplete."""
    lab = Lab(env, "E2E-Missing")
    lab.add_course(
        "source", "E2EM901", "Legacy Programming", year=2023,
        verified=False, grade=None,
        description="programming basics: variables, loops",
        syllabus="variables, loops",
    )
    lab.add_course(
        "target", "E2EM901", "Programming and Problem Solving", year=2026,
        verified=False, grade=None,
        description="programming problem solving with variables, loops",
        syllabus="variables, loops, functions",
    )
    return lab


def _eq_by(payload) -> dict:
    return {e["equation"]: e for e in payload["equations"]}


def _faculty_approved(db, case_id) -> float:
    metrics = compute_case_credit_metrics(db, case_id)["metrics"]
    return metrics["faculty_approved_transferable_credits"]["value"]


# ---------------------------------------------------------------------------
# 1. Full chain — profile -> records -> analysis -> outcomes -> equivalence ->
#    competency -> recovery -> report, all on ONE case + ONE analysis.
# ---------------------------------------------------------------------------

class TestFullWorkflowSameCaseAndAnalysis:
    def test_every_stage_runs_on_the_same_case_and_analysis(self, env):
        lab = _build_full(env, "E2E-Full", "E2EF")

        # 1. Profile
        assert lab.case.case_code and lab.case.is_illustrative_demo is True

        # 2. Academic records — source is verified with grade evidence.
        src_rec = lab.courses["source:E2EF101:2023"]["record"]
        assert src_rec.verified is True

        # 3. Credit transfer analysis
        a = lab.run()
        assert a.id is not None
        assert a.case_id == lab.case.id
        assert a.pairs, "the same-code pair must be produced"

        # 4. Learning outcome mappings — pair-scoped, analysis-scoped.
        assert a.outcome_mappings, "Eq. 3 input mappings must exist"
        pair_ids = {p.id for p in a.pairs}
        for m in a.outcome_mappings:
            assert m.analysis_id == a.id
            assert m.pair_id is not None and m.pair_id in pair_ids

        # 5. Academic equivalence — Eq. 5 block stored per pair for the
        #    Equivalence page (strict mode: no zero-filling of components).
        for p in a.pairs:
            assert p.equivalence_json, "every pair carries its Eq. 5 block"
            assert p.eq5_status, "Eq. 5 status is recorded per pair"
            assert p.auto_approved is False

        # 6. Competency gaps (Eq. 6) — scoped to THIS analysis only.
        gaps = [g for g in lab.case.competency_gaps if g.analysis_id == a.id]
        assert gaps, "validated assessment must produce an analysis-scoped gap"
        assert gaps[0].gap_status == "assessed_gap"
        assert gaps[0].priority_score is not None and gaps[0].priority_score > 0

        # 7. Recovery plan (Eq. 7) — scoped to THIS analysis.
        plan = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        env["db"].commit()
        assert plan.case_id == lab.case.id
        assert plan.analysis_id == a.id
        assert plan.status == "proposed"
        assert plan.items, "Eq. 7 must select activities from the assessed gap"
        assert "NOT proof of competence" in plan.items[0].rationale

        # 8. Final case report — same analysis, all sections present.
        payload = case_report_payload(env["db"], lab.case, analysis_id=a.id)
        eq = _eq_by(payload)
        assert len(eq) == 7
        for row in payload["equations"]:
            assert row["execution_point"], "each Eq. row names its execution point"
        assert eq["eq6_competency_gap"]["status"] == "ok"
        assert eq["eq7_recovery_priority"]["status"] == "ok"
        assert payload["course_matches"], "course matches come from THIS analysis"
        assert len(payload["recovery_topics"]) == len(plan.items)
        re_ = payload["reentry_assessment"]
        assert re_["status"] == REENTRY_STATUS
        assert "not an admission" in re_["disclaimer"].lower()
        assert "not an official credit-transfer approval" in payload["disclaimer"].lower()
        assert report_csv_bytes(payload)
        assert report_pdf_bytes(payload)[:5] == b"%PDF-"

    def test_api_endpoints_scope_by_case_and_analysis(self, env, client):
        lab = _build_full(env, "E2E-API", "E2EA")
        a = lab.run()
        plan = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        env["db"].commit()
        cid, aid = lab.case.id, a.id

        # Report (payload + CSV + PDF) for THIS analysis only.
        r = client.get(f"/api/reports/case/{cid}?analysis_id={aid}")
        assert r.status_code == 200
        body = r.json()
        assert len(body["equations"]) == 7
        assert body["reentry_assessment"]["status"] == REENTRY_STATUS
        csv_r = client.get(f"/api/reports/case/{cid}/csv?analysis_id={aid}")
        assert csv_r.status_code == 200 and len(csv_r.content) > 0
        pdf_r = client.get(f"/api/reports/case/{cid}/pdf?analysis_id={aid}")
        assert pdf_r.status_code == 200 and pdf_r.content[:5] == b"%PDF-"

        # Competency gaps filtered by case + analysis.
        g = client.get(f"/api/competencies/gaps?case_id={cid}&analysis_id={aid}")
        assert g.status_code == 200
        rows = g.json()
        assert rows and all(r_["case_id"] == cid and r_["analysis_id"] == aid for r_ in rows)

        # Recovery plans filtered by case + analysis.
        p = client.get(f"/api/recovery/plans?case_id={cid}&analysis_id={aid}")
        assert p.status_code == 200
        plans = p.json()
        assert [x["id"] for x in plans] == [plan.id]

        # Plan generation with no body defaults to THIS case's latest analysis.
        gen = client.post(f"/api/recovery/plans/generate/{cid}", json={})
        assert gen.status_code in (200, 201)
        assert gen.json()["analysis_id"] == aid

    def test_outcome_mapping_workspace_is_pair_scoped(self, env):
        """The Learning Outcome / Equivalence pages read pair-scoped rows."""
        lab = _build_full(env, "E2E-Pairs", "E2EP")
        a = lab.run()
        pair_ids = {p.id for p in a.pairs}
        mappings = list(a.outcome_mappings)
        assert mappings
        assert {m.pair_id for m in mappings} <= pair_ids
        # Every pair exposes the Eq. 5 block the Equivalence page renders.
        for p in a.pairs:
            assert p.pair_status and p.recommendation_category


# ---------------------------------------------------------------------------
# 2. Missing evidence (CASE-001-like) — nothing downstream may complete.
# ---------------------------------------------------------------------------

class TestMissingEvidenceChainStaysIncomplete:
    def test_unverified_records_block_the_downstream_chain(self, env):
        lab = _build_missing(env)
        a = lab.run()

        # Analysis: candidates exist but no pair is evidence-supported and
        # nothing is auto-approved.
        assert a.pairs
        for p in a.pairs:
            assert p.auto_approved is False
            assert p.pair_status != "evidence_supported"

        # No fabricated competency rows.
        gaps = [g for g in lab.case.competency_gaps if g.analysis_id == a.id]
        assert gaps == []

        # Eq. 7 plan has nothing to select from — never invented activities.
        plan = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        env["db"].commit()
        assert plan.analysis_id == a.id
        assert plan.items == []

        # Report: blocked/incomplete equations with reasons, zero-filled nowhere.
        payload = case_report_payload(env["db"], lab.case, analysis_id=a.id)
        eq = _eq_by(payload)
        assert eq["eq5_equivalence"]["status"] in {
            "incomplete", "missing_evidence", "insufficient_evidence", "blocked",
        }
        assert eq["eq5_equivalence"].get("value") is None
        assert eq["eq6_competency_gap"]["status"] == "missing_evidence"
        assert eq["eq7_recovery_priority"]["status"] == "missing_evidence"
        for row in payload["equations"]:
            if row["status"] != "ok":
                assert row.get("reason"), "blocked rows must state the reason"

        # Re-entry: no evidenced condition, no invented rule.
        re_ = payload["reentry_assessment"]
        assert re_["status"] == REENTRY_STATUS
        by_id = {c["id"]: c for c in re_["conditions"]}
        assert by_id["verified_pass_evidence"]["met"] is False
        assert by_id["qualified_equivalence"]["met"] is False
        assert by_id["outcome_coverage_resolved"]["met"] is False
        assert by_id["competency_gaps_assessed"]["met"] is False
        assert "no re-entry, readmission" in re_["disclaimer"].lower()

        # Zero credit position.
        assert _faculty_approved(env["db"], lab.case.id) == 0.0
        for m in payload["course_matches"]:
            assert m["auto_approved"] is False


# ---------------------------------------------------------------------------
# 3. Case isolation — a foreign analysis_id never leaks across cases.
# ---------------------------------------------------------------------------

class TestAnalysisScopeIsolationBetweenCases:
    def test_foreign_analysis_id_is_rejected_or_scoped(self, env, client):
        lab1 = _build_full(env, "E2E-IsoA", "ISOA")
        a1 = lab1.run()
        lab2 = _build_full(env, "E2E-IsoB", "ISOB")
        a2 = lab2.run()

        # Router: generating a plan for case 1 with case 2's analysis -> 400.
        r = client.post(
            f"/api/recovery/plans/generate/{lab1.case.id}",
            json={"analysis_id": a2.id},
        )
        assert r.status_code == 400
        assert "not found for this case" in r.json()["detail"]

        # Service level: a foreign analysis yields ZERO items (no gap leak).
        foreign = generate_recovery_plan(
            env["db"], lab1.case.id, analysis_id=a2.id
        )
        env["db"].commit()
        assert foreign.items == []

        # Report: a foreign analysis_id falls back to case 1's OWN analysis —
        # case 2's courses never appear in case 1's report.
        payload = case_report_payload(
            env["db"], lab1.case, analysis_id=a2.id
        )
        codes = {m["source_code"] for m in payload["course_matches"]}
        assert codes and "ISOB101" not in codes
        assert "ISOA101" in codes

        # Gaps API: filtering by case 1 + analysis 1 returns only case 1 rows.
        g = client.get(
            f"/api/competencies/gaps?case_id={lab1.case.id}&analysis_id={a1.id}"
        )
        assert g.status_code == 200
        rows = g.json()
        assert rows and all(
            r_["case_id"] == lab1.case.id and r_["analysis_id"] == a1.id
            for r_ in rows
        )
        # Case 2's gaps are reachable only under case 2's ids.
        g2 = client.get(f"/api/competencies/gaps?analysis_id={a2.id}")
        assert g2.status_code == 200
        assert all(r_["analysis_id"] == a2.id for r_ in g2.json())

    def test_reports_of_two_cases_stay_separate(self, env, client):
        lab1 = _build_full(env, "E2E-RepA", "REPA")
        a1 = lab1.run()
        lab2 = _build_missing(env)
        a2 = lab2.run()

        r1 = client.get(f"/api/reports/case/{lab1.case.id}?analysis_id={a1.id}")
        r2 = client.get(f"/api/reports/case/{lab2.case.id}?analysis_id={a2.id}")
        assert r1.status_code == 200 and r2.status_code == 200
        b1, b2 = r1.json(), r2.json()
        c1 = {m["source_code"] for m in b1["course_matches"]}
        c2 = {m["source_code"] for m in b2["course_matches"]}
        assert "REPA101" in c1 and "E2EM901" not in c1
        assert "E2EM901" in c2 and "REPA101" not in c2
        # Evidence-rich case has assessed Eq. 6/7; missing case does not.
        assert _eq_by(b1)["eq6_competency_gap"]["status"] == "ok"
        assert _eq_by(b2)["eq6_competency_gap"]["status"] == "missing_evidence"


# ---------------------------------------------------------------------------
# 4. Zero unauthorized credit awards — anywhere in the workflow.
# ---------------------------------------------------------------------------

class TestZeroUnauthorizedCreditAwards:
    def test_no_pair_is_ever_auto_approved_and_no_credit_is_awarded(self, env, client):
        lab = _build_full(env, "E2E-NoAward", "NOAW")
        a = lab.run()

        # Analysis stage: every pair stays faculty-review-only.
        for p in a.pairs:
            assert p.auto_approved is False
            assert p.requires_faculty_review is True

        # Report stage: every course match mirrors the same invariant.
        plan = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        env["db"].commit()
        payload = case_report_payload(env["db"], lab.case, analysis_id=a.id)
        assert payload["course_matches"]
        for m in payload["course_matches"]:
            assert m["auto_approved"] is False
            assert m["requires_faculty_review"] is True
        assert "not an official credit-transfer approval" in payload["disclaimer"].lower()
        assert "not an admission" in payload["reentry_assessment"]["disclaimer"].lower()

        # Credit position: potential credits may exist as candidates, but the
        # faculty-approved figure is hard-zero with no authorised decision.
        assert _faculty_approved(env["db"], lab.case.id) == 0.0

        # Completing a recovery activity never awards credit either.
        assert plan.items
        item_id = plan.items[0].id
        done = client.patch(
            f"/api/recovery/items/{item_id}/status",
            json={"completion_status": "completed"},
        )
        assert done.status_code == 200
        assert done.json()["items"][0]["completion_status"] == "completed"
        assert _faculty_approved(env["db"], lab.case.id) == 0.0
