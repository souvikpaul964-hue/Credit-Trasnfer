"""Section C / Section D (D1/D2/D3) credit-transfer audit regression tests.

Required cases:
  1. exact-title lab-to-lab pair is a candidate (never Section C material)
  2. audit-to-audit pair stays insufficient-evidence (no equivalence implied)
  3. a previous course with no supported candidate stays in Section C
  4. a target with an unapproved direct candidate lands in D1 (not covered)
  5. a target with restructuring evidence lands in D2 (restructuring group,
     counted once, faculty review mandatory)
  6. a target without any candidate lands in D3
  7. one target claimed by two sources in a legitimate restructuring group is
     annotated as restructuring (and a plain direct double-claim as possible
     duplicate matching) — neither is ever approved
  8. target credits are never double-counted: D1/D2/D3 are disjoint, their
     union equals the uncovered set, and a D2 target credits count once

Plus the summary-level rescue of legacy `insufficient_subject_term_overlap`
stored exclusions (the live CASE-001 ESCD192 / AUD-2 class), with the
cross-kind / weak-score non-rescue invariant.

Nothing here writes academic records, evidence, course versions, mappings or
stored classifications.
"""
from __future__ import annotations

import json

from app.services.analysis_service import run_analysis
from app.services.pairing_service import build_analysis_summary


def _summary(analysis):
    return json.loads(analysis.summary_json)


# ---------------------------------------------------------------------------
# 1. Exact-title lab-to-lab candidate
# ---------------------------------------------------------------------------

def test_exact_title_lab_to_lab_pair_is_a_candidate(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="LAB101", title="Digital Electronics Lab", role="source",
        component_kind="lab", lab_hours=3)
    add(case, code="LAB901", title="Digital Electronics Lab", role="target",
        component_kind="lab", lab_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)

    assert summary["counts"]["candidate_pairs"] == 1
    assert summary["candidate_pairs"][0]["tier"] == "exact_title"
    # A candidate means the source is NOT an unmatched previous course.
    assert summary["counts"]["unmatched_source_records"] == 0
    assert summary["unmatched_source_records"] == []
    # Title match without content/outcome evidence is never an equivalence.
    assert summary["counts"]["potential_equivalence_pairs"] == 0
    assert summary["counts"]["insufficient_evidence_pairs"] == 1
    # The target is still uncovered: D1, unapproved, faculty review required.
    d1 = summary["target_requirements_d1"]
    assert [r["code"] for r in d1] == ["LAB901"]
    assert d1[0]["covered"] is False and d1[0]["approved"] is False
    assert d1[0]["auto_approved"] is False
    assert d1[0]["requires_faculty_review"] is True
    assert d1[0]["candidate_kind"] == "direct"
    assert [c["source_code"] for c in d1[0]["candidate_evidence"]] == ["LAB101"]


# ---------------------------------------------------------------------------
# 2. Audit-to-audit insufficient evidence
# ---------------------------------------------------------------------------

def test_audit_to_audit_pair_stays_insufficient_evidence(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="AUD100", title="Yoga", role="source", credits=0.0,
        component_kind="audit", is_audit=True, course_type="AUC")
    add(case, code="AUD900", title="Yoga", role="target", credits=0.0,
        component_kind="audit", is_audit=True, course_type="AUC")
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)

    # audit <-> audit is type-compatible, so a candidate hypothesis exists...
    assert summary["counts"]["candidate_pairs"] == 1
    pair = analysis.pairs[0]
    # ...but with no syllabus/outcome evidence it never becomes an equivalence.
    assert pair.pair_status == "insufficient_evidence"
    assert pair.insufficient_reason
    assert summary["counts"]["potential_equivalence_pairs"] == 0
    assert summary["potential_equivalences"] == []
    # The source has a candidate: it is not an unrelated unmatched course.
    assert summary["unmatched_source_records"] == []
    # The zero-credit audit target is still an uncovered requirement in D1.
    d1 = summary["target_requirements_d1"]
    assert [r["code"] for r in d1] == ["AUD900"]
    assert d1[0]["covered"] is False and d1[0]["approved"] is False
    assert d1[0]["requires_faculty_review"] is True


# ---------------------------------------------------------------------------
# 3. Source with no supported candidate -> Section C
# ---------------------------------------------------------------------------

def test_source_without_candidate_stays_in_section_c(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="NOC100", title="Compiler Design", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="NOC900", title="Fluid Mechanics", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)

    assert summary["counts"]["candidate_pairs"] == 0
    assert summary["counts"]["needs_data_pairs"] == 0
    assert [r["code"] for r in summary["unmatched_source_records"]] == ["NOC100"]
    # Section D labels are exposed for the UI.
    assert {"C", "D1", "D2", "D3"} <= set(summary["section_labels"])


# ---------------------------------------------------------------------------
# 4. Target with an unapproved direct candidate -> D1
# ---------------------------------------------------------------------------

def test_direct_candidate_target_is_d1_unapproved_not_covered(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="DC100", title="Data Structures", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="DC100", title="Data Structures", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)

    assert summary["counts"]["direct_candidates"] == 1
    assert summary["counts"]["potential_equivalence_pairs"] == 0
    # Uncovered (no evidence-supported pair) and listed in D1 exactly once.
    assert [r["code"] for r in summary["uncovered_target_requirements"]] == ["DC100"]
    d1 = summary["target_requirements_d1"]
    assert len(d1) == 1 and d1[0]["code"] == "DC100"
    assert d1[0]["candidate_kind"] == "direct"
    assert d1[0]["candidate_count"] == 1
    assert d1[0]["covered"] is False and d1[0]["approved"] is False
    assert d1[0]["auto_approved"] is False
    assert d1[0]["requires_faculty_review"] is True
    ref = d1[0]["candidate_evidence"][0]
    assert ref["source_code"] == "DC100" and ref["tier"] == "same_code"
    assert ref["auto_approved"] is False
    assert ref["requires_faculty_review"] is True
    assert summary["counts"]["target_requirements_with_candidate_evidence"] == 1
    # The source has a candidate -> not in Section C.
    assert summary["unmatched_source_records"] == []


# ---------------------------------------------------------------------------
# 5 + 7. Target with restructuring evidence -> D2; legitimate many-to-one
# ---------------------------------------------------------------------------

def test_restructuring_group_target_is_d2_counted_once(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="STR100", title="Applied Physics", role="source",
        component_kind="theory", lecture_hours=3, credits=3.0)
    add(case, code="STR191", title="Applied Physics Lab", role="source",
        component_kind="lab", lab_hours=3, credits=1.5)
    add(case, code="STR900", title="Applied Physics Integrated", role="target",
        component_kind="theory", lecture_hours=2, lab_hours=2, credits=4.5)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)

    # Both group members are restructuring candidates, never direct ones.
    assert summary["counts"]["restructuring_candidates"] == 2
    assert summary["counts"]["direct_candidates"] == 0

    # D2 holds the restructuring target exactly once.
    d2 = summary["target_requirements_d2"]
    assert [r["code"] for r in d2] == ["STR900"]
    row = d2[0]
    assert row["candidate_kind"] == "restructuring"
    assert row["candidate_count"] == 2
    assert row["covered"] is False and row["approved"] is False
    assert row["auto_approved"] is False and row["requires_faculty_review"] is True
    assert all(
        c.get("relationship") == "restructuring_many_to_one"
        for c in row["candidate_evidence"]
    )
    # Never duplicated into D1 or D3.
    other_ids = {r["record_id"] for r in summary["target_requirements_d1"]} | {
        r["record_id"] for r in summary["target_requirements_d3"]
    }
    assert row["record_id"] not in other_ids

    # Target credits counted ONCE, not once per claiming source (3.0 + 1.5
    # source credits must never be confused with the 4.5 target credits).
    assert summary["counts"]["d2_target_credits_counted_once"] == 4.5

    # The many-to-one conflict is a legitimate restructuring group...
    assert summary["counts"]["restructuring_many_to_one_conflicts"] == 1
    assert summary["counts"]["possible_duplicate_conflicts"] == 0
    conflict = summary["conflicts"]["many_to_one_targets"][0]
    assert sorted(conflict["source_codes"]) == ["STR100", "STR191"]
    assert conflict["relationship"] == "restructuring_many_to_one"
    assert conflict["is_restructuring"] is True
    assert conflict["legitimate_restructuring"] is True
    # ...counted once, never covered, never approved, faculty review mandatory.
    assert conflict["counted_once"] is True
    assert conflict["target_counted_once"] is True
    assert conflict["covered"] is False
    assert conflict["approved"] is False
    assert conflict["auto_approved"] is False
    assert conflict["requires_faculty_review"] is True
    # The sources themselves are paired (candidates) -> not Section C material.
    assert summary["unmatched_source_records"] == []


def test_direct_double_claim_is_possible_duplicate_not_restructuring(env):
    """Two direct candidates on one target: flagged, counted once, unapproved."""
    case = env["make_case"]()
    add = env["add_version"]
    for code in ("DUP100", "DUP101"):
        add(case, code=code, title="Shared Subject Title", role="source",
            component_kind="theory", lecture_hours=3)
    add(case, code="DUP900", title="Shared Subject Title", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)

    assert summary["counts"]["candidate_pairs"] == 2
    assert summary["counts"]["restructuring_many_to_one_conflicts"] == 0
    assert summary["counts"]["possible_duplicate_conflicts"] == 1
    conflict = summary["conflicts"]["many_to_one_targets"][0]
    assert conflict["relationship"] == "possible_duplicate_matching"
    assert conflict["is_restructuring"] is False
    assert conflict["counted_once"] is True
    assert conflict["covered"] is False and conflict["approved"] is False
    assert conflict["requires_faculty_review"] is True
    # One target requirement, one row, both candidate refs attached.
    assert summary["counts"]["uncovered_target_requirements"] == 1
    d1 = summary["target_requirements_d1"]
    assert [r["code"] for r in d1] == ["DUP900"]
    assert d1[0]["candidate_count"] == 2
    assert d1[0]["covered"] is False


# ---------------------------------------------------------------------------
# 6. Target without any candidate -> D3, and D1/D2/D3 disjointness
# ---------------------------------------------------------------------------

def test_target_without_any_candidate_is_d3_and_sections_are_disjoint(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="MCH100", title="Machine Learning", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="MCH900", title="Machine Learning", role="target",
        component_kind="theory", lecture_hours=3)
    add(case, code="ORP900", title="Fluid Mechanics", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)

    d1 = summary["target_requirements_d1"]
    d2 = summary["target_requirements_d2"]
    d3 = summary["target_requirements_d3"]

    # The matched target is D1; the orphan target is D3.
    assert [r["code"] for r in d1] == ["MCH900"]
    assert [r["code"] for r in d3] == ["ORP900"]
    orphan = d3[0]
    assert orphan["candidate_kind"] == "none"
    assert orphan["candidate_evidence"] == []
    assert orphan["candidate_count"] == 0
    assert orphan["covered"] is False and orphan["approved"] is False
    assert orphan["requires_faculty_review"] is True
    assert summary["counts"]["target_requirements_without_candidate"] == 1

    # Disjointness + coverage arithmetic: no target in two sections, and the
    # sections together equal the uncovered set exactly once each.
    ids1 = {r["record_id"] for r in d1}
    ids2 = {r["record_id"] for r in d2}
    ids3 = {r["record_id"] for r in d3}
    assert not (ids1 & ids2) and not (ids1 & ids3) and not (ids2 & ids3)
    uncovered_ids = {r["record_id"] for r in summary["uncovered_target_requirements"]}
    assert ids1 | ids2 | ids3 == uncovered_ids
    counts = summary["counts"]
    assert (
        counts["target_requirements_with_candidate_evidence"]
        + counts["target_requirements_with_restructuring_evidence"]
        + counts["target_requirements_without_candidate"]
        == counts["uncovered_target_requirements"]
    )
    # The matched source has a candidate -> Section C only holds true orphans.
    assert [r["code"] for r in summary["unmatched_source_records"]] == []


# ---------------------------------------------------------------------------
# Legacy stored exclusions: summary-level rescue (live CASE-001 class)
# ---------------------------------------------------------------------------

def _meta(code, title, credits=3.0):
    return {
        "code": code,
        "title": title,
        "role": "source",
        "course_type": {"kind": "lab", "provenance": "stored_import"},
        "credits": credits,
        "workload_hours": 90.0,
    }


def test_stored_strong_title_hypothesis_is_rescued_not_unmatched():
    """Legacy `insufficient_subject_term_overlap` (strong score, same kind)
    surfaces under Needs more data instead of as an unrelated unmatched
    course — without becoming a candidate, coverage or an equivalence."""
    exclusion = {
        "bucket": "rejected",
        "source_record_id": 1,
        "target_record_id": 10,
        "source_code": "ESCD192",
        "source_title": "Embedded Systems Design Lab",
        "target_code": "BES09014",
        "target_title": "Embedded Systems Design Lab",
        "source_kind": "lab",
        "target_kind": "lab",
        "reason": "insufficient_subject_term_overlap",
        "detail": {"semantic_score": 0.992, "shared_subject_term_count": 1},
    }
    meta = {1: _meta("ESCD192", "Embedded Systems Design Lab"),
            10: _meta("BES09014", "Embedded Systems Design Lab", credits=3.0)}
    meta[10]["role"] = "target"

    summary = build_analysis_summary(
        [], {1}, {10}, exclusions=[exclusion], record_meta=meta
    )

    # Moved out of the rejected/excluded bucket into evidence-pending.
    assert summary["counts"]["needs_data_pairs"] == 1
    assert summary["counts"]["excluded_pairs"] == 0
    assert summary["excluded_reason_counts"] == {}
    assert summary["counts"]["excluded_cross_type_pairs"] == 0
    # NOT an unrelated unmatched previous course (Section C is empty).
    assert summary["counts"]["unmatched_source_records"] == 0
    assert summary["unmatched_source_records"] == []
    # Rescued copy is flagged; the caller's stored row is never mutated.
    rescued = summary["rescued_title_hypotheses"]
    assert [r["source_code"] for r in rescued] == ["ESCD192"]
    assert rescued[0]["bucket"] == "needs_data"
    assert rescued[0]["rescued_from_rejected"] is True
    assert exclusion["bucket"] == "rejected"
    # The target carries an evidence-pending hypothesis in D1 — a
    # hypothesis, never an approved or covered pair.
    d1 = summary["target_requirements_d1"]
    assert [r["code"] for r in d1] == ["BES09014"]
    row = d1[0]
    assert row["candidate_kind"] == "evidence_pending"
    assert row["covered"] is False and row["approved"] is False
    assert row["requires_faculty_review"] is True
    ref = row["candidate_evidence"][0]
    assert ref["tier"] == "needs_more_data_hypothesis"
    assert ref["pair_status"] == "needs_more_data"
    assert ref["auto_approved"] is False
    assert ref["reason"] == "insufficient_subject_term_overlap"


def test_cross_kind_and_weak_hypotheses_are_never_rescued():
    """Rescue is narrow: different component kinds or a weak score keep the
    pair in the rejected/excluded bucket and the source in Section C."""
    base = {
        "bucket": "rejected",
        "source_record_id": 1,
        "target_record_id": 10,
        "source_code": "SRC1",
        "source_title": "Theory Course",
        "target_code": "TGT1",
        "target_title": "Theory Course",
        "reason": "insufficient_subject_term_overlap",
        "detail": {"semantic_score": 0.99},
    }
    meta = {1: {**_meta("SRC1", "Theory Course"), "course_type": {"kind": "theory"}},
            10: {**_meta("TGT1", "Theory Course"), "role": "target",
                 "course_type": {"kind": "lab"}}}

    # Different component kinds -> no rescue even with a strong score.
    cross_kind = {**base, "source_kind": "theory", "target_kind": "lab"}
    summary = build_analysis_summary(
        [], {1}, {10}, exclusions=[cross_kind], record_meta=meta
    )
    assert summary["counts"]["excluded_pairs"] == 1
    assert summary["counts"]["needs_data_pairs"] == 0
    assert summary["rescued_title_hypotheses"] == []
    assert [r["code"] for r in summary["unmatched_source_records"]] == ["SRC1"]

    # Same kind but a score below the strong threshold -> no rescue.
    weak = {**base, "source_kind": "lab", "target_kind": "lab",
            "detail": {"semantic_score": 0.88}}
    summary = build_analysis_summary(
        [], {1}, {10}, exclusions=[weak], record_meta=meta
    )
    assert summary["counts"]["excluded_pairs"] == 1
    assert summary["counts"]["needs_data_pairs"] == 0
    assert summary["rescued_title_hypotheses"] == []
    assert [r["code"] for r in summary["unmatched_source_records"]] == ["SRC1"]
