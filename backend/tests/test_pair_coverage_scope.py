"""Pair-scoped Eq.3/Eq.4 coverage on the Learning Outcome Mapping workflow.

Coverage is computed separately for each analysis pair using ONLY that pair's
target-outcome mapping rows:

* a completely resolved pair gets its own valid Eq. 3 (= 0.8 for 4/5 covered
  at weights 1.0) and Eq. 4 (= 0.2) even while other pairs stay unresolved;
* partially reviewed and fully unresolved pairs remain insufficient_evidence
  — an unresolved row is NEVER treated as not covered;
* analysis-wide coverage is separately labelled (scope=analysis_wide) and
  stays incomplete until every pair's outcomes are adjudicated;
* reviewer decisions never approve credit automatically (auto_approved
  stays False, faculty-approved transferable credits stay 0.0).

Nothing here is hardcoded to a pair id — any analysis_id / pair_id works.
"""
from __future__ import annotations

from app.services.credit_metrics import compute_case_credit_metrics
from tests.test_phase3_end_to_end import Lab

COS = [
    "Describe stack and queue operations.",
    "Implement linked list traversal.",
    "Analyse binary tree traversal costs.",
    "Construct hash table collision strategies.",
    "Evaluate sorting algorithm complexity.",
]


def _build_two_pair_analysis(env, tag):
    """One analysis with two independent pairs: DSA (5 target outcomes) and
    Discrete Maths (2 target outcomes), both left to the reviewer."""
    lab = Lab(env, tag)
    lab.add_course(
        "source", "DSA101", "Data Structures & Algorithms", year=2023,
        verified=True, grade="A",
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting",
        outcomes=list(COS), prereq_status="confirmed_none",
    )
    lab.add_course(
        "target", "DSA101", "Data Structures & Algorithms", year=2026,
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting",
        outcomes=list(COS), prereq_status="confirmed_none",
    )
    lab.add_course(
        "source", "OTH201", "Discrete Mathematics", year=2023,
        credits=3.0, workload=90.0,
        verified=True, grade="A",
        description="Discrete mathematics for computing.",
        syllabus="logic sets graphs combinatorics",
        outcomes=["Apply propositional logic.", "Model graphs and trees."],
        prereq_status="confirmed_none",
    )
    lab.add_course(
        "target", "OTH201", "Discrete Mathematics", year=2026,
        credits=3.0, workload=90.0,
        description="Discrete mathematics for computing.",
        syllabus="logic sets graphs combinatorics",
        outcomes=["Apply propositional logic.", "Model graphs and trees."],
        prereq_status="confirmed_none",
    )
    return lab, lab.run()


def _detail(client, analysis_id):
    r = client.get(f"/api/analysis/{analysis_id}/detail")
    assert r.status_code == 200, r.text
    return r.json()


def _pair(d, source_code, target_code):
    return next(
        p
        for p in d["pairs"]
        if p["source_code"] == source_code and p["target_code"] == target_code
    )


def _pair_mappings(d, pair_id):
    return [m for m in d["outcome_mappings"] if m["pair_id"] == pair_id]


def _resolve(client, mapping_id, covered, notes="explicit faculty reviewer decision (test)"):
    r = client.post(
        f"/api/analysis/mappings/{mapping_id}/resolve",
        json={"covered": covered, "reviewer_notes": notes},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _resolve_pair(client, d, pair_id, covered_flags):
    rows = sorted(_pair_mappings(d, pair_id), key=lambda m: m["id"])
    assert len(rows) == len(covered_flags)
    for m, flag in zip(rows, covered_flags):
        _resolve(client, m["id"], flag)


def test_fully_resolved_pair_scores_eq3_eq4(env, client):
    """4 covered + 1 not covered, weights 1.0 → pair Eq.3 = 0.8, Eq.4 = 0.2."""
    lab, a = _build_two_pair_analysis(env, "PSC-Full")
    d = _detail(client, a.id)
    pair = _pair(d, "DSA101", "DSA101")
    rows = _pair_mappings(d, pair["id"])
    assert len(rows) == 5, rows

    _resolve_pair(client, d, pair["id"], [True, True, True, True, False])

    d2 = _detail(client, a.id)
    cov = _pair(d2, "DSA101", "DSA101")["coverage"]
    assert cov["scope"] == "pair"
    assert cov["status"] == "ok"
    assert cov["equation3"] is not None and cov["equation4"] is not None
    assert round(cov["equation3"]["value"], 3) == 0.8
    assert round(cov["equation4"]["value"], 3) == 0.2
    # Weights: missing importance weights resolve to the documented default 1.0.
    assert cov["equation3"]["inputs"]["numerator"] == 4.0
    assert cov["equation3"]["inputs"]["denominator"] == 5.0


def test_fully_unresolved_pair_stays_insufficient(env, client):
    lab, a = _build_two_pair_analysis(env, "PSC-Unresolved")
    d = _detail(client, a.id)
    pair = _pair(d, "OTH201", "OTH201")
    cov = pair["coverage"]
    assert cov["scope"] == "pair"
    assert cov["status"] == "insufficient_evidence"
    assert cov["equation3"] is None
    assert cov["equation4"] is None
    n_rows = len(_pair_mappings(d, pair["id"]))
    assert n_rows == 2
    assert len(cov["unresolved_outcome_ids"]) == n_rows
    assert "never treated as not covered" in cov["explanation"]


def test_partially_reviewed_pair_stays_insufficient(env, client):
    """3 of 5 adjudicated → still insufficient; unresolved rows are excluded,
    never counted as not covered."""
    lab, a = _build_two_pair_analysis(env, "PSC-Partial")
    d = _detail(client, a.id)
    pair = _pair(d, "DSA101", "DSA101")
    _resolve_pair(client, d, pair["id"], [True, True, True, None, None])

    d2 = _detail(client, a.id)
    cov = _pair(d2, "DSA101", "DSA101")["coverage"]
    assert cov["status"] == "insufficient_evidence"
    assert cov["equation3"] is None
    assert cov["equation4"] is None
    assert len(cov["unresolved_outcome_ids"]) == 2


def test_independent_pairs_and_analysis_wide_scope(env, client):
    """Resolving one pair never leaks into another pair, and the analysis-wide
    aggregate stays separately labelled and incomplete."""
    lab, a = _build_two_pair_analysis(env, "PSC-Independent")
    d = _detail(client, a.id)
    dsa = _pair(d, "DSA101", "DSA101")
    _resolve_pair(client, d, dsa["id"], [True, True, True, True, False])

    d2 = _detail(client, a.id)
    dsa_cov = _pair(d2, "DSA101", "DSA101")["coverage"]
    oth_cov = _pair(d2, "OTH201", "OTH201")["coverage"]

    # Resolved pair: its own valid result.
    assert dsa_cov["status"] == "ok"
    assert round(dsa_cov["equation3"]["value"], 3) == 0.8
    # The other pair is untouched: still insufficient.
    assert oth_cov["status"] == "insufficient_evidence"
    assert oth_cov["equation3"] is None

    # Analysis-wide coverage: separately labelled, incomplete while any
    # pair's outcomes remain unresolved, and it excludes resolved rows.
    aw = d2["analysis_wide_coverage"]
    assert aw["scope"] == "analysis_wide"
    assert aw["status"] == "insufficient_evidence"
    assert aw["equation3"] is None and aw["equation4"] is None
    resolved_targets = {
        m["target_outcome_id"]
        for m in _pair_mappings(d2, dsa["id"])
        if m["covered_flag"] is not None
    }
    unresolved = set(aw["unresolved_outcome_ids"])
    assert unresolved, "unresolved outcomes must be disclosed"
    assert not (resolved_targets & unresolved), (
        "resolved rows must never appear in the analysis-wide unresolved list"
    )


def test_no_automatic_credit_approval(env, client):
    """Full reviewer resolution qualifies equations but approves nothing:
    every pair keeps auto_approved=False / requires_faculty_review=True and
    faculty-approved transferable credits stay 0.0."""
    lab, a = _build_two_pair_analysis(env, "PSC-NoApproval")
    d = _detail(client, a.id)
    dsa = _pair(d, "DSA101", "DSA101")
    _resolve_pair(client, d, dsa["id"], [True, True, True, True, False])

    d2 = _detail(client, a.id)
    for p in d2["pairs"]:
        assert p["auto_approved"] is False, p["id"]
        assert p["requires_faculty_review"] is True, p["id"]
        assert p["recommendation_category"] in (
            "equivalent_review_required",
            "partial_recognition_bridge",
            "not_equivalent",
            "insufficient_evidence",
            "policy_review_required",
        ), p["recommendation_category"]

    mets = compute_case_credit_metrics(lab.db, lab.case.id)["metrics"]
    assert mets["faculty_approved_transferable_credits"]["value"] == 0.0
    assert mets["verified_earned_credits"]["value"] is not None
