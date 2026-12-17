"""Eq.5 S_pre evidence-linked prerequisite workflow regression tests.

Covers matched / unmatched / ambiguous / provisional / missing evidence,
the no-auto-inference guard, strict Eq.5 propagation, and the satisfied-needs-
verified-evidence validation. Isolated temp DB, production endpoints only.
"""
from __future__ import annotations

from tests.test_phase3_end_to_end import Lab

TARGET_PREREQS = "Programming fundamentals, basic mathematics and elementary problem solving."


def _setup(env, tag, *, verified=True, extra_sources=()):
    lab = Lab(env, tag)
    src = lab.add_course(
        "source", "DSA101", "Data Structures & Algorithms", year=2023,
        verified=verified, grade="A",
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting programming fundamentals",
        outcomes=["Describe stack and queue operations."], prereq_status="confirmed_none",
    )
    lab.evidence(src, letter_grade="A", credit_earned=4)
    for i, (code, title, syllabus) in enumerate(extra_sources):
        extra = lab.add_course(
            "source", code, title, year=2023, verified=verified, grade="A",
            description=title, syllabus=syllabus,
            outcomes=["Describe stack and queue operations."], prereq_status="confirmed_none",
        )
        lab.evidence(extra, letter_grade="A", credit_earned=4)
    tgt = lab.add_course(
        "target", "DSA101", "Data Structures & Algorithms", year=2026,
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting programming fundamentals",
        outcomes=["Describe stack and queue operations."],
        prereq_text=TARGET_PREREQS, prereq_status="listed",
    )
    analysis = lab.run()
    return lab, analysis, src, tgt


def _get(client, pair_id):
    r = client.get(f"/api/analysis/pairs/{pair_id}/prerequisites")
    assert r.status_code == 200, r.text
    return r.json()


def _assess(client, pair_id, criterion, satisfied, record_id=None, reviewer="pytest reviewer"):
    r = client.post(
        f"/api/analysis/pairs/{pair_id}/prerequisites/assess",
        json={
            "criterion": criterion,
            "satisfied": satisfied,
            "source_record_id": record_id,
            "reviewer": reviewer,
            "notes": "pytest TEST ONLY decision",
        },
    )
    return r


def _criteria_by_name(detail):
    return {c["criterion"]: c for c in detail["criteria"]}


def test_missing_evidence_keeps_s_pre_incomplete(env, client):
    lab, a, src, tgt = _setup(env, "PRE-Missing")
    pair = a.pairs[0]
    d = _get(client, pair.id)
    crit = _criteria_by_name(d)
    assert set(crit) == {"Programming fundamentals", "basic mathematics and elementary problem solving"}
    assert all(c["status"] == "missing" for c in crit.values())
    assert d["S_pre"]["status"] == "insufficient_evidence"
    assert d["S_pre"]["value"] is None
    assert "no reviewer assessment" in d["S_pre"]["explanation"].lower()
    # stored strict Eq.5 keeps S_pre missing (never zero-filled) — read fresh
    stored = d["stored_eq5"]
    assert "S_pre" in stored["equation5"]["inputs"]["missing_components"]
    assert stored["S_pre_detail"]["value"] is None


def test_candidates_are_suggestions_only_no_auto_inference(env, client):
    lab, a, src, tgt = _setup(env, "PRE-Suggest")
    d = _get(client, a.pairs[0].id)
    crit = _criteria_by_name(d)
    assert crit["Programming fundamentals"]["candidates"], crit
    assert all(c["suggestion_only"] for c in crit["Programming fundamentals"]["candidates"])
    # no assessment stored -> S_pre still incomplete, no value invented
    assert d["S_pre"]["value"] is None
    assert d["S_pre"]["status"] == "insufficient_evidence"
    assert a.pairs[0].auto_approved is False


def test_matched_verified_evidence_computes_s_pre_and_propagates(env, client):
    lab, a, src, tgt = _setup(env, "PRE-Matched")
    pair = a.pairs[0]
    for criterion in ("Programming fundamentals", "basic mathematics and elementary problem solving"):
        r = _assess(client, pair.id, criterion, True, src["record"].id)
        assert r.status_code == 201, r.text
    d = _get(client, pair.id)
    crit = _criteria_by_name(d)
    assert all(c["status"] == "matched" for c in crit.values())
    assert all(c["assessment"]["reviewer"] == "pytest reviewer" for c in crit.values())
    assert d["S_pre"]["status"] == "ok"
    assert d["S_pre"]["value"] == 1.0
    # propagated into the STORED strict Eq.5 (read back via the API)
    stored = d["stored_eq5"]
    assert stored["S_pre_detail"]["value"] == 1.0
    assert stored["equation5"]["inputs"]["components"]["S_pre"] == 1.0
    assert "S_pre" not in stored["equation5"]["inputs"]["missing_components"]
    assert stored["auto_approved"] is False  # never auto-approved


def test_unmatched_verdict_uses_existing_ratio_formula(env, client):
    lab, a, src, tgt = _setup(env, "PRE-Partial")
    pair = a.pairs[0]
    r = _assess(client, pair.id, "Programming fundamentals", True, src["record"].id)
    assert r.status_code == 201, r.text
    r = _assess(client, pair.id, "basic mathematics and elementary problem solving", False)
    assert r.status_code == 201, r.text
    d = _get(client, pair.id)
    assert d["S_pre"]["status"] == "ok"
    assert d["S_pre"]["value"] == 0.5  # 1 satisfied / 2 total — existing formula
    stored = d["stored_eq5"]
    assert stored["S_pre_detail"]["value"] == 0.5
    assert stored["equation5"]["inputs"]["components"]["S_pre"] == 0.5


def test_ambiguous_candidates_block_s_pre(env, client):
    lab, a, src, tgt = _setup(
        env, "PRE-Ambiguous",
        extra_sources=[
            ("CSX201", "Programming Practice", "programming fundamentals loops functions"),
            ("CSX202", "Programming Workshop", "programming fundamentals testing debugging"),
        ],
    )
    d = _get(client, a.pairs[0].id)
    crit = _criteria_by_name(d)
    assert crit["Programming fundamentals"]["status"] == "ambiguous"
    assert len(crit["Programming fundamentals"]["candidates"]) >= 2
    assert d["S_pre"]["value"] is None
    assert "select" in d["S_pre"]["explanation"].lower() or "ambiguous" in d["S_pre"]["explanation"].lower()


def test_provisional_unverified_evidence_not_counted(env, client):
    lab, a, src, tgt = _setup(env, "PRE-Prov", verified=False)
    pair = a.pairs[0]
    r = _assess(client, pair.id, "Programming fundamentals", True, src["record"].id)
    assert r.status_code == 201, r.text
    d = _get(client, pair.id)
    crit = _criteria_by_name(d)
    assert crit["Programming fundamentals"]["status"] == "provisional"
    assert d["S_pre"]["value"] is None
    assert "verified" in d["S_pre"]["explanation"].lower()


def test_satisfied_without_verified_source_rejected(env, client):
    lab, a, src, tgt = _setup(env, "PRE-Guard")
    pair = a.pairs[0]
    # satisfied without a linked source record
    r = _assess(client, pair.id, "Programming fundamentals", True, None)
    assert r.status_code == 400, r.text
    # satisfied with a TARGET record (wrong role)
    r = _assess(client, pair.id, "Programming fundamentals", True, tgt["record"].id)
    assert r.status_code == 400, r.text
    # unknown criterion
    r = _assess(client, pair.id, "Quantum physics", False, None)
    assert r.status_code == 400, r.text
    # no assessments stored
    d = _get(client, pair.id)
    assert all(c["status"] == "missing" for c in d["criteria"])
