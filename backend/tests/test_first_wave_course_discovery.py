"""First-wave course-discovery corrections (corrected audit §14.1).

Each test pins one first-wave behaviour:

1. Six strong title/type-compatible pairs with official semester placement on
   both sides surface as visible *pending* direct-candidate hypotheses
   (status insufficient-evidence; never an equivalence, never coverage).
2. Title-only pairs without that structural placement stay needs-more-data
   hypotheses (the locked no-title-only-candidate default).
3. The two Python pairs surface as `needs_data` hypotheses via the curated
   distinctive subject term *python* (never a candidate, no threshold change).
4. The BSCD102 one-to-many split raises a `split_one_to_many` conflict and
   shows both halves as restructuring-pending hypotheses in D2 — each target
   counted once, nothing approved, source credits never multiplied.
5. Weak communication pairs are NOT auto-promoted.
6. Prefilter-only sources gain one transparent `prefiltered_out_no_candidate`
   row and stay in Section C.
7. Audit hypotheses are visible under E2 labelled "pending — not approved —
   0 transferable credit" while `zero_credit_audit_candidates` stays 0.
8. D1/D2/D3 stay disjoint, cover every target exactly once and preserve the
   declared target-credit total.
9. Cross-type (lab<->theory) rejections and the no-G3 behaviour are retained.
"""
from __future__ import annotations

import json
import uuid

import pytest

from app.models import (
    AcademicRecord,
    Course,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    Programme,
    Semester,
    University,
)
from app.services.analysis_service import run_analysis
from app.services.curriculum_matching import (
    RESTRUCTURE_TIER,
    generate_candidate_plan,
)

_PLACED: list["Placed"] = []


@pytest.fixture(autouse=True)
def _cleanup_placed(env):
    yield
    db = env["db"]
    while _PLACED:
        _PLACED.pop().cleanup(db)
    db.commit()


class Placed:
    """Adds records whose curriculum offerings ARE attached to a semester.

    Unlike the shared `env` helper (offerings without a semester), this models
    a real imported curriculum: University -> Programme -> CurriculumVersion ->
    Semester -> CurriculumCourse, so structural placement evidence exists.
    """

    def __init__(self, env, case):
        self.db = env["db"]
        self.case = case
        self.tag = uuid.uuid4().hex[:8]
        self._curr: dict[str, tuple] = {}
        self._track = {"records": [], "versions": [], "courses": [],
                       "offerings": [], "curriculums": [], "programmes": [],
                       "universities": []}
        _PLACED.append(self)

    def _curriculum(self, side: str) -> tuple:
        if side in self._curr:
            return self._curr[side]
        year = 2023 if side == "source" else 2026
        uni = University(name=f"FW {self.tag} {side} {year}")
        prog = Programme(university=uni, track_code=f"FW-{self.tag}-{side}", name="B.Tech CS")
        curr = CurriculumVersion(programme=prog, year=year, title_original=f"FW {self.tag} {side}")
        self.db.add_all([uni, prog, curr])
        self.db.flush()
        sem = Semester(curriculum_version=curr, number=1, label="S1")
        self.db.add(sem)
        self.db.flush()
        self._track["universities"].append(uni)
        self._track["programmes"].append(prog)
        self._track["curriculums"].append(curr)
        self._curr[side] = (curr, sem)
        return self._curr[side]

    def add(self, code, title, role, *, credits=3.0, kind="theory",
            lecture=3, tutorial=0, lab=0, is_audit=False, text=None):
        db = self.db
        side = "source" if role == "source" else "target"
        curr, sem = self._curriculum(side)
        course = Course(course_code=code, title=title, institution=f"FWI-{self.tag}")
        db.add(course)
        db.flush()
        cv = CourseVersion(
            course_id=course.id, version_label="v1", credits=credits,
            total_workload_hours=90.0,
            lecture_hours=lecture or None,
            tutorial_hours=tutorial or None,
            lab_hours=lab or None,
            description=text, prerequisite_status="unknown",
        )
        db.add(cv)
        db.flush()
        offering = CurriculumCourse(
            curriculum_version_id=curr.id, semester_id=sem.id,
            course_code=code, course_name=title, credits=credits,
            lecture_hours=lecture or None, practical_hours=lab or None,
            component_kind="audit" if is_audit else kind,
            is_audit=is_audit, course_type="AUC" if is_audit else None,
        )
        db.add(offering)
        db.flush()
        cv.curriculum_offering_id = offering.id
        db.flush()
        rec = AcademicRecord(case_id=self.case.id, course_version_id=cv.id, role=role)
        db.add(rec)
        db.flush()
        self._track["courses"].append(course)
        self._track["versions"].append(cv)
        self._track["offerings"].append(offering)
        self._track["records"].append(rec)
        return rec

    def cleanup(self, db):
        for rec in self._track["records"]:
            row = db.get(AcademicRecord, rec.id)
            if row is not None:
                db.delete(row)
        db.flush()
        for cv in self._track["versions"]:
            row = db.get(CourseVersion, cv.id)
            if row is not None:
                db.delete(row)
        db.flush()
        for course in self._track["courses"]:
            row = db.get(Course, course.id)
            if row is not None:
                db.delete(row)
        db.flush()
        for off in self._track["offerings"]:
            row = db.get(CurriculumCourse, off.id)
            if row is not None:
                db.delete(row)
        db.flush()
        for curr in self._track["curriculums"]:
            row = db.get(CurriculumVersion, curr.id)
            if row is not None:
                db.delete(row)
        db.flush()
        for prog in self._track["programmes"]:
            row = db.get(Programme, prog.id)
            if row is not None:
                db.delete(row)
        db.flush()
        for uni in self._track["universities"]:
            row = db.get(University, uni.id)
            if row is not None and not row.programmes:
                db.delete(row)
        db.flush()


def _plan(env, case):
    return generate_candidate_plan(env["db"], case)


def _pairs(plan):
    return {(c["source"]["code"], c["target"]["code"]) for c in plan["candidates"]}


def _by_reason(plan, reason):
    return [e for e in plan["exclusions"] if e.get("reason") == reason]


def _summary(analysis):
    return json.loads(analysis.summary_json)


# ---------------------------------------------------------------------------
# 1. Six strong title pairs with official placement -> pending candidates
# ---------------------------------------------------------------------------

def test_placed_strong_title_pairs_become_pending_candidates(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("ESCD192", "Engineering Graphics & Design Lab", "source", credits=1.5, kind="lab", lecture=0, lab=3)
    p.add("BES09014", "Engineering Graphics and Design Lab", "target", credits=1.5, kind="lab", lecture=0, lab=3)
    p.add("PCC-CSD301", "Computer Organization & Architecture", "source", credits=3.0)
    p.add("BTI30101", "Computer Organization and Architecture", "target", credits=4.0, tutorial=1)
    p.add("ESCD302", "Data Structure & Algorithms", "source", credits=4.0, tutorial=1)
    p.add("BES00023", "Applied Data Structure and Algorithm", "target", credits=4.0, tutorial=1)
    env["db"].commit()

    plan = _plan(env, case)
    expected = {
        ("ESCD192", "BES09014"),
        ("PCC-CSD301", "BTI30101"),
        ("ESCD302", "BES00023"),
    }
    assert expected <= _pairs(plan)
    for cand in plan["candidates"]:
        key = (cand["source"]["code"], cand["target"]["code"])
        if key not in expected:
            continue
        # Visible pending hypothesis: title-level evidence explicitly recorded.
        assert cand["tier"] == "semantic_strong"
        assert cand["candidate_scores"]["content_available"] is False
        assert cand["candidate_scores"]["title_only_promotion"]["semester_placed"] is True

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)
    assert summary["counts"]["potential_equivalence_pairs"] == 0
    assert summary["potential_equivalences"] == []
    pair_rows = {(r["source_code"], r["target_code"]): r for r in summary["candidate_pairs"]}
    for key in expected:
        assert pair_rows[key]["pair_status"] == "insufficient_evidence"
        assert pair_rows[key]["auto_approved"] is False
        assert pair_rows[key]["requires_faculty_review"] is True
    d1 = {r["code"]: r for r in summary["target_requirements_d1"]}
    for target in ("BES09014", "BTI30101", "BES00023"):
        assert d1[target]["candidate_kind"] == "direct"
        assert d1[target]["covered"] is False
        assert d1[target]["approved"] is False
        assert d1[target]["auto_approved"] is False


# ---------------------------------------------------------------------------
# 2. No official placement -> no promotion (locked title-only default)
# ---------------------------------------------------------------------------

def test_unplaced_title_pairs_stay_needs_data(env):
    case = env["make_case"]()
    add = env["add_version"]
    add(case, code="UP100", title="Probability & Statistics", role="source",
        component_kind="theory", lecture_hours=3)
    add(case, code="UP900", title="Probability and Statistics", role="target",
        component_kind="theory", lecture_hours=3)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    entry = [e for e in plan["exclusions"] if e["bucket"] == "needs_data"]
    assert len(entry) == 1
    assert entry[0]["reason"] in (
        "title_only_similarity_no_course_text", "strong_title_type_compatible_hypothesis",
    )


def test_generic_modifier_title_never_promotes(env):
    """"Advanced Thermodynamics" -> "Thermodynamics": one shared term, no
    identity -> stays a hypothesis (pinned by phase3 S9)."""
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("PHY301", "Advanced Thermodynamics", "source", credits=4.0)
    p.add("PHY302", "Thermodynamics", "target", credits=4.0)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    assert [e for e in plan["exclusions"] if e["bucket"] == "needs_data"]


# ---------------------------------------------------------------------------
# 3. Python pairs: curated distinctive-term hypotheses (never candidates)
# ---------------------------------------------------------------------------

def test_python_pairs_surface_as_distinctive_term_hypotheses(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("ESCD303", "Introduction to Python Programming", "source", credits=4.0, tutorial=1)
    p.add("BES00020", "Python for Engineering Essentials", "target", credits=4.0, tutorial=1)
    p.add("ESCD393", "Introduction to Python Programming Lab", "source", credits=1.5, kind="lab", lecture=0, lab=3)
    p.add("BES09021", "Python for Engineering Essentials Lab", "target", credits=1.0, kind="lab", lecture=0, lab=2)
    env["db"].commit()

    plan = _plan(env, case)
    assert ("ESCD303", "BES00020") not in _pairs(plan)
    assert ("ESCD393", "BES09021") not in _pairs(plan)
    python_rows = _by_reason(plan, "distinctive_subject_term_hypothesis")
    assert {(e["source_code"], e["target_code"]) for e in python_rows} == {
        ("ESCD303", "BES00020"), ("ESCD393", "BES09021"),
    }
    assert all(e["bucket"] == "needs_data" for e in python_rows)
    assert all(e["detail"]["shared_subject_terms"] == ["python"] for e in python_rows)

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)
    # The sources leave Section C; the targets become D1 evidence-pending rows.
    assert summary["unmatched_source_records"] == []
    d1 = {r["code"]: r for r in summary["target_requirements_d1"]}
    assert d1["BES00020"]["candidate_kind"] == "evidence_pending"
    assert d1["BES09021"]["candidate_kind"] == "evidence_pending"
    assert d1["BES00020"]["approved"] is False
    assert summary["counts"]["potential_equivalence_pairs"] == 0


# ---------------------------------------------------------------------------
# 4. Weak communication side-pairs never auto-promote
# ---------------------------------------------------------------------------

def test_communication_pairs_are_not_promoted(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("HSMCD101", "Communication Skills", "source")
    p.add("BHS00009", "General Proficiency and Workplace Communication", "target")
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    assert _by_reason(plan, "distinctive_subject_term_hypothesis") == []
    entry = [e for e in plan["exclusions"] if e["bucket"] != "needs_data"]
    assert entry and entry[0]["reason"] == "insufficient_subject_term_overlap"

    # Even a deliberately lowered threshold never makes it strong/candidate.
    lowered = generate_candidate_plan(
        env["db"], case, thresholds={"strong": 0.0, "partial": 0.0},
        matching_thresholds={"needs_data_semantic_min": 0.0},
    )
    assert lowered["candidates"] == []


# ---------------------------------------------------------------------------
# 5. One-to-many split (BSCD102) recognised, counted once, unapproved
# ---------------------------------------------------------------------------

def test_split_one_to_many_is_recognized_and_pending(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("BSCD102", "Calculus & Linear Algebra", "source", credits=4.0, lecture=4)
    p.add("BBS00005", "Calculus", "target", credits=3.0)
    p.add("BBS00002", "Algebra and Vector Calculus", "target", credits=3.0)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    split_runs = _by_reason(plan, "split_one_to_many_pending_syllabus")
    assert {(e["source_code"], e["target_code"]) for e in split_runs} == {
        ("BSCD102", "BBS00005"), ("BSCD102", "BBS00002"),
    }
    assert all(e["bucket"] == "needs_data" for e in split_runs)
    conflicts = plan["conflicts"]["one_to_many_sources"]
    assert len(conflicts) == 1
    assert conflicts[0]["source_code"] == "BSCD102"
    assert sorted(conflicts[0]["target_codes"]) == ["BBS00002", "BBS00005"]

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)
    assert len(analysis.pairs) == 0  # no candidate pair row; credits never multiplied
    conflict = summary["conflicts"]["one_to_many_sources"][0]
    assert conflict["relationship"] == "split_one_to_many"
    assert conflict["counted_once"] is True
    assert conflict["covered"] is False
    assert conflict["approved"] is False

    d2 = {r["code"]: r for r in summary["target_requirements_d2"]}
    assert {"BBS00002", "BBS00005"} <= set(d2)
    for code in ("BBS00002", "BBS00005"):
        row = d2[code]
        assert row["candidate_kind"] == "split_restructuring"
        assert row["covered"] is False and row["approved"] is False
        assert row["requires_faculty_review"] is True
        assert row["candidate_evidence"][0]["source_code"] == "BSCD102"
        assert row["candidate_evidence"][0]["relationship"] == "split_one_to_many"
    assert summary["counts"]["d2_target_credits_counted_once"] == 6.0
    d1_ids = {r["code"] for r in summary["target_requirements_d1"]}
    d3_ids = {r["code"] for r in summary["target_requirements_d3"]}
    assert not ({"BBS00002", "BBS00005"} & (d1_ids | d3_ids))


def test_claimed_target_does_not_trigger_a_split(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("ESCD303", "Introduction to Python Programming", "source", credits=4.0)
    p.add("BES00020", "Python for Engineering Essentials", "target", credits=4.0)
    p.add("ESCD201", "Programming for Problem Solving", "source", credits=4.0)
    p.add("BES00006", "Programming for Problem Solving", "target", credits=4.0)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["conflicts"]["one_to_many_sources"] == []
    assert _by_reason(plan, "split_one_to_many_pending_syllabus") == []

    summary = _summary(run_analysis(env["db"], case.id))
    d2 = {r["code"] for r in summary["target_requirements_d2"]}
    assert "BES00006" not in d2


# ---------------------------------------------------------------------------
# 6. Prefilter transparency rows (BSCD301 / ESCD301 class)
# ---------------------------------------------------------------------------

def test_prefilter_only_source_gets_a_transparency_row(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("BSCD301", "Differential Equation and Complex Analysis", "source", credits=4.0, lecture=4)
    p.add("BES00002", "Basic Electrical and Electronics Engineering", "target", credits=4.0)
    env["db"].commit()

    plan = _plan(env, case)
    trace = _by_reason(plan, "prefiltered_out_no_candidate")
    assert len(trace) == 1
    row = trace[0]
    assert row["source_code"] == "BSCD301"
    assert row["target_record_id"] is None and row["target_code"] is None
    assert row["bucket"] == "rejected"

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)
    # Traceable but still an unmatched previous course; no false candidate.
    assert [r["code"] for r in summary["unmatched_source_records"]] == ["BSCD301"]
    assert summary["counts"]["candidate_pairs"] == 0
    assert summary["counts"]["needs_data_pairs"] == 0
    assert summary["excluded_reason_counts"]["prefiltered_out_no_candidate"] == 1
    d3 = {r["code"] for r in summary["target_requirements_d3"]}
    assert "BES00002" in d3


# ---------------------------------------------------------------------------
# 7. E2 audit hypotheses visible, labelled, never approved
# ---------------------------------------------------------------------------

def test_audit_hypotheses_visible_under_e2(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("AUD-1", "Yoga and Sports", "source", credits=0.0, kind="audit", is_audit=True, lecture=1)
    p.add("BAU00004", "Yoga and Sports*", "target", credits=0.0, kind="audit", is_audit=True, lecture=2)
    env["db"].commit()

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)
    assert summary["counts"]["candidate_pairs"] == 0
    rows = summary["credit_category_sections"]["zero_credit_audit"]
    assert len(rows) == 1
    row = rows[0]
    assert row["source_code"] == "AUD-1" and row["target_code"] == "BAU00004"
    assert row["hypothesis"] is True
    assert row["credit_category"] == "zero_credit_audit"
    assert row["auto_approved"] is False
    assert row["requires_faculty_review"] is True
    assert "pending" in row["status_label"].lower()
    assert "not approved" in row["status_label"].lower()
    assert "0 transferable credit" in row["status_label"].lower()
    assert summary["credit_category_counts"]["zero_credit_audit_candidates"] == 0
    assert summary["credit_category_counts"]["zero_credit_audit_hypotheses"] == 1
    assert summary["counts"]["zero_credit_audit_hypotheses"] == 1


# ---------------------------------------------------------------------------
# 8. Negative gates retained (Biology<->Chemistry, cross-type, no G3)
# ---------------------------------------------------------------------------

def test_biology_chemistry_never_a_candidate_or_hypothesis(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("BSCD203", "Biology for Engineers", "source")
    p.add("BBS00010", "Engineering Chemistry", "target")
    env["db"].commit()

    for thresholds in (None, {"strong": 0.0, "partial": 0.0}):
        plan = _plan(env, case) if thresholds is None else generate_candidate_plan(
            env["db"], case, thresholds=thresholds,
            matching_thresholds={"content_semantic_min": 0.0,
                                 "needs_data_semantic_min": 0.0,
                                 "min_subject_terms_needs_data": 1},
        )
        assert plan["candidates"] == []
        pair_rows = [
            e for e in plan["exclusions"]
            if (e.get("source_code"), e.get("target_code")) == ("BSCD203", "BBS00010")
        ]
        # Never a hypothesis, under any threshold.
        assert all(e.get("bucket") != "needs_data" for e in pair_rows)
        if pair_rows:
            # Zero subject-term overlap -> plain rejection (thresholds cannot
            # turn this pair into a candidate or a hypothesis).
            assert len(pair_rows) == 1
            assert pair_rows[0]["bucket"] == "rejected"
            assert pair_rows[0]["reason"] in (
                "insufficient_subject_term_overlap",
                "below_semantic_threshold",
            )
        else:
            # Zero token overlap means the recall prefilter screens the pair
            # out entirely; the source-level transparency row must explain it
            # while the pair itself stays a non-candidate, non-hypothesis.
            trace = [
                e for e in plan["exclusions"]
                if e.get("source_code") == "BSCD203"
                and e.get("reason") == "prefiltered_out_no_candidate"
            ]
            assert len(trace) == 1
            assert trace[0]["target_record_id"] is None


def test_cross_type_rejection_and_no_coa_absorption(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("PCC-CSD391", "Computer Organization & Architecture Lab", "source",
          credits=1.0, kind="lab", lecture=0, lab=2)
    p.add("BTI30101", "Computer Organization and Architecture", "target",
          credits=4.0, tutorial=1)
    env["db"].commit()

    plan = _plan(env, case)
    assert plan["candidates"] == []
    assert plan["restructuring_groups"] == []  # no G3 COA-lab absorption
    rejected = [e for e in plan["exclusions"] if e["bucket"] != "needs_data"]
    assert rejected and rejected[0]["reason"] == "cross_type_theory_lab"

    analysis = run_analysis(env["db"], case.id)
    summary = _summary(analysis)
    assert [r["code"] for r in summary["unmatched_source_records"]] == ["PCC-CSD391"]
    d3 = {r["code"] for r in summary["target_requirements_d3"]}
    assert "BTI30101" in d3
    conflict_rels = [
        c.get("relationship") for c in summary["conflicts"]["many_to_one_targets"]
    ]
    assert "split_one_to_many" not in conflict_rels


def test_legitimate_restructuring_group_is_preserved(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("HSMCD201", "Effective Communication Skills", "source", credits=3.0)
    p.add("HSMCD291", "Effective Communication Skills Lab", "source",
          credits=1.5, kind="lab", lecture=0, lab=3)
    p.add("BHS07008", "Effective Communication and Soft Skills", "target",
          credits=3.0, lecture=2, lab=2)
    env["db"].commit()

    plan = _plan(env, case)
    assert len(plan["restructuring_groups"]) == 1
    tiers = {c["tier"] for c in plan["candidates"]}
    assert tiers == {RESTRUCTURE_TIER}


# ---------------------------------------------------------------------------
# 9. D-bucket invariants
# ---------------------------------------------------------------------------

def test_d_sections_disjoint_cover_all_and_preserve_credits(env):
    case = env["make_case"]()
    p = Placed(env, case)
    p.add("TH100", "Thermodynamics", "source", credits=3.0)
    p.add("TH900", "Thermodynamics", "target", credits=3.0)
    p.add("MA100", "Calculus & Linear Algebra", "source", credits=4.0, lecture=4)
    p.add("MA900", "Calculus", "target", credits=3.0)
    p.add("MA901", "Algebra and Vector Calculus", "target", credits=3.0)
    p.add("OR900", "Fluid Mechanics", "target", credits=4.0)
    p.add("AP100", "Applied Physics", "source", credits=3.0)
    p.add("AP191", "Applied Physics Lab", "source", credits=1.5, kind="lab", lecture=0, lab=3)
    p.add("AP900", "Applied Physics Integrated", "target", credits=4.5, lecture=2, lab=2)
    env["db"].commit()

    summary = _summary(run_analysis(env["db"], case.id))
    d1, d2, d3 = (
        summary["target_requirements_d1"],
        summary["target_requirements_d2"],
        summary["target_requirements_d3"],
    )
    ids1 = {r["record_id"] for r in d1}
    ids2 = {r["record_id"] for r in d2}
    ids3 = {r["record_id"] for r in d3}
    assert not (ids1 & ids2) and not (ids1 & ids3) and not (ids2 & ids3)
    uncovered = {r["record_id"] for r in summary["uncovered_target_requirements"]}
    assert ids1 | ids2 | ids3 == uncovered
    assert len(uncovered) == 5
    declared = 3.0 + 3.0 + 3.0 + 4.0 + 4.5
    actual = round(
        sum(float(r.get("credits") or 0.0) for r in d1 + d2 + d3), 3
    )
    assert actual == declared
    assert summary["counts"]["target_requirements_with_candidate_evidence"] == len(d1)
    assert summary["counts"]["target_requirements_with_restructuring_evidence"] == len(d2)
    assert summary["counts"]["target_requirements_without_candidate"] == len(d3)
    assert summary["counts"]["potential_equivalence_pairs"] == 0
