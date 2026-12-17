"""Eq.5 prerequisite CANDIDATE RANKING regression tests.

Focus: subject-area retrieval (a mathematics course whose title does not repeat
the prerequisite wording), de-prioritisation of practice/lab variants for a
theory criterion, per-suggestion reasons/provenance, and the fact that these
remain advisory only (no inference, no satisfaction, Eq.5 stays incomplete).
"""
from __future__ import annotations

from tests.test_phase3_end_to_end import Lab

TARGET_PREREQS = "Programming fundamentals, basic mathematics and elementary problem solving."


def _setup(env, tag, extra_sources=()):
    lab = Lab(env, tag)
    src = lab.add_course(
        "source", "DSA101", "Data Structure & Algorithms", year=2023,
        verified=False, grade=None,
        description="Data structures and algorithms.",
        syllabus="data structure operations traversal insertion deletion algorithm analysis",
        outcomes=["Describe data structure operations."], prereq_status="confirmed_none",
    )
    for code, title, syllabus, lab_hours in extra_sources:
        lab.add_course(
            "source", code, title, year=2023, verified=False, grade=None,
            description=title, syllabus=syllabus,
            outcomes=["Describe stack and queue operations."],
            prereq_status="confirmed_none", lab_hours=lab_hours,
        )
    tgt = lab.add_course(
        "target", "BES00023", "Applied Data Structure and Algorithm", year=2026,
        description="Data structures and algorithms.",
        syllabus="data structure terminology classification traversal searching",
        outcomes=["To understand and implement standard data structures."],
        prereq_text=TARGET_PREREQS, prereq_status="listed",
    )
    analysis = lab.run()
    return lab, analysis, src, tgt


def _criteria_by_name(detail):
    return {c["criterion"]: c for c in detail["criteria"]}


def test_math_course_retrieved_without_repeating_prerequisite_wording(env, client):
    """A Calculus & Linear Algebra course must surface for the mathematics
    criterion even though its title shares no wording with the criterion."""
    lab, a, src, tgt = _setup(
        env, "PRE-RankMath",
        extra_sources=[
            ("BSCD102", "Calculus & Linear Algebra", "limits derivatives integrals", None),
            ("ESCD201", "Programming for Problem Solving", "problem solving algorithms", None),
            ("ESCD393", "Introduction to Python Programming Lab", "python loops functions", 30.0),
        ],
    )
    r = client.get(f"/api/analysis/pairs/{a.pairs[0].id}/prerequisites")
    assert r.status_code == 200, r.text
    crit = _criteria_by_name(r.json())
    math = crit["basic mathematics and elementary problem solving"]
    codes = [c["course_code"] for c in math["candidates"]]
    assert "BSCD102" in codes, codes
    assert codes[0] == "BSCD102", codes
    # reason explains WHY (subject area / wording) and carries provenance
    top = math["candidates"][0]
    assert top["reason"], top
    assert "mathematics" in top["reason"].lower() or "calculus" in top["reason"].lower()
    assert "evidence" in top["reason"].lower()
    assert top["suggestion_only"] is True


def test_lab_variants_deprioritised_for_theory_criterion(env, client):
    """A practice/lab course must not outrank the matching theory course."""
    lab, a, src, tgt = _setup(
        env, "PRE-RankLab",
        extra_sources=[
            ("BSCD102", "Calculus & Linear Algebra", "limits derivatives integrals", None),
            ("ESCD201", "Programming for Problem Solving", "problem solving algorithms", None),
            ("ESCD393", "Introduction to Python Programming Lab", "python loops functions", 30.0),
        ],
    )
    r = client.get(f"/api/analysis/pairs/{a.pairs[0].id}/prerequisites")
    crit = _criteria_by_name(r.json())
    for name in ("Programming fundamentals", "basic mathematics and elementary problem solving"):
        codes = [c["course_code"] for c in crit[name]["candidates"]]
        if "ESCD393" in codes and "BSCD102" in codes:
            assert codes.index("BSCD102") < codes.index("ESCD393"), codes
        lab_cand = next((c for c in crit[name]["candidates"] if c["course_code"] == "ESCD393"), None)
        if lab_cand is not None:
            assert lab_cand["is_lab_variant"] is True


def test_irrelevant_courses_not_suggested(env, client):
    """Unrelated courses must not be suggested for the criteria."""
    lab, a, src, tgt = _setup(
        env, "PRE-RankIrrelevant",
        extra_sources=[
            ("BHS00004", "Understanding Harmony and Ethical Human Conduct", "ethics harmony", None),
        ],
    )
    r = client.get(f"/api/analysis/pairs/{a.pairs[0].id}/prerequisites")
    crit = _criteria_by_name(r.json())
    for name in ("Programming fundamentals", "basic mathematics and elementary problem solving"):
        codes = [c["course_code"] for c in crit[name]["candidates"]]
        assert "BHS00004" not in codes, codes


def test_ambiguous_evidence_still_blocks_s_pre(env, client):
    """Two equally plausible programming candidates => ambiguous, S_pre stays
    incomplete (no automatic satisfaction)."""
    lab, a, src, tgt = _setup(
        env, "PRE-RankAmbiguous",
        extra_sources=[
            ("ESCD201", "Programming for Problem Solving", "programming fundamentals problem solving", None),
            ("ESCD202", "Programming Fundamentals", "programming fundamentals introduction", None),
        ],
    )
    r = client.get(f"/api/analysis/pairs/{a.pairs[0].id}/prerequisites")
    d = r.json()
    crit = _criteria_by_name(d)
    prog = crit["Programming fundamentals"]
    assert len(prog["candidates"]) >= 2, prog
    assert prog["status"] in ("ambiguous", "missing"), prog["status"]
    assert d["S_pre"]["value"] is None
    assert d["S_pre"]["status"] == "insufficient_evidence"
    assert d["stored_eq5"]["auto_approved"] is False
