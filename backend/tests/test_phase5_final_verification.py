"""Phase 5 final verification: diamond/cycle/truncation correctness,
draft-case pre-submission graph, evidence isolation, illustrative gate."""
from __future__ import annotations

import uuid

import pytest

from app.models import (
    Analysis,
    Competency,
    CompetencyAssessment,
    CompetencyRequirement,
    Course,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    LearningOutcome,
    Programme,
    Semester,
    StudentCase,
    University,
)
from app.services.analysis_service import compute_and_store_gaps
from app.services.competency_graph import build_graph, traverse_dependencies
from tests.test_phase5_graph import _chain, _outcome, _snap  # noqa: F401  (reuse fixtures/helpers)


def _set_prereq(db, cv, codes):
    cv.prerequisites_text = ", ".join(codes)
    cv.prerequisite_status = "listed"
    db.flush()


def test_diamond_multiple_paths_no_false_cycle(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db, codes=("D100", "B100", "C100", "A100"))
    vD, vB, vC, vA = (cvs[c][1] for c in ("D100", "B100", "C100", "A100"))
    _set_prereq(db, vB, ["D100"]); _set_prereq(db, vC, ["D100"]); _set_prereq(db, vA, ["B100", "C100"])
    r = traverse_dependencies(db, target_course_version_id=vA.id)
    assert r["has_cycle"] is False and r["cycles"] == []
    direct = {d["course_version_row_id"] for d in r["direct_prerequisites"]}
    indirect = {d["course_version_row_id"] for d in r["indirect_prerequisites"]}
    assert direct == {vB.id, vC.id}
    assert vD.id in indirect
    d_entry = [d for d in r["indirect_prerequisites"] if d["course_version_row_id"] == vD.id][0]
    assert len(d_entry["paths"]) == 2, d_entry["paths"]  # A->B->D and A->C->D, no duplicates


def test_genuine_cycle_and_depth_truncation(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db, codes=("D100", "B100", "C100", "A100"))
    vD, vB, vC, vA = (cvs[c][1] for c in ("D100", "B100", "C100", "A100"))
    _set_prereq(db, vB, ["D100"]); _set_prereq(db, vC, ["D100"]); _set_prereq(db, vA, ["B100", "C100"])
    _set_prereq(db, vD, ["A100"])  # genuine cycle A->B->D->A
    r = traverse_dependencies(db, target_course_version_id=vA.id, max_depth=10)
    assert r["has_cycle"] is True and r["cycles"]
    # depth truncation is honest
    r1 = traverse_dependencies(db, target_course_version_id=vA.id, max_depth=1)
    assert r1["truncated"] is True
    assert {d["course_version_row_id"] for d in r1["direct_prerequisites"]} == {vB.id, vC.id}
    assert r1["indirect_prerequisites"] == []


def test_duplicate_prereq_codes_deduped(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db, codes=("B100", "A100"))
    vB, vA = cvs["B100"][1], cvs["A100"][1]
    _set_prereq(db, vA, ["B100", "B100"])
    g = build_graph(db, curriculum_version_id=cv.id)
    matching = [e for e in g["edges"] if e["type"] == "prerequisite_course"]
    assert len(matching) == 1


def test_draft_case_presubmission_no_analysis_created(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db, codes=("CS201",))
    v201 = cvs["CS201"][1]
    o1 = _outcome(db, v201)
    comp = Competency(code=f"P5FV-{uuid.uuid4().hex[:6]}", name="Draft Comp")
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(competency_id=comp.id, course_version_id=v201.id, outcome_id=o1.id, required_level=3.0, criticality=3, urgency=3))
    db.flush()
    case = StudentCase(case_code=f"P5FV-{uuid.uuid4().hex[:6]}", name_or_alias="Draft", previous_institution="A", target_institution="B", programme="B.Tech", status="draft")
    db.add(case); db.flush()
    before = db.query(Analysis).filter_by(case_id=case.id).count()
    r = traverse_dependencies(db, target_course_version_id=v201.id, case_id=case.id)
    assert r["competencies_required"], r
    per = r["student_evidence"]["per_competency"]
    assert per[0]["evidence_state"] == "unknown_evidence"
    assert db.query(Analysis).filter_by(case_id=case.id).count() == before == 0


def test_assessment_case_isolation(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db, codes=("CS201",))
    v201 = cvs["CS201"][1]
    o1 = _outcome(db, v201)
    comp = Competency(code=f"P5ISO-{uuid.uuid4().hex[:6]}", name="Iso Comp")
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(competency_id=comp.id, course_version_id=v201.id, outcome_id=o1.id, required_level=3.0, criticality=3, urgency=3))
    db.flush()
    mine = StudentCase(case_code=f"P5ISO-{uuid.uuid4().hex[:6]}", name_or_alias="Mine", previous_institution="A", target_institution="B", programme="B.Tech")
    other = StudentCase(case_code=f"P5ISO-{uuid.uuid4().hex[:6]}", name_or_alias="Other", previous_institution="A", target_institution="B", programme="B.Tech")
    db.add_all([mine, other]); db.flush()
    # sufficient assessment belongs to OTHER case only
    db.add(CompetencyAssessment(case_id=other.id, competency_id=comp.id, assessment_type="practical", demonstrated_proficiency=4.0, validation_outcome="sufficient"))
    db.flush()
    r = traverse_dependencies(db, target_course_version_id=v201.id, case_id=mine.id)
    assert r["student_evidence"]["per_competency"][0]["evidence_state"] == "unknown_evidence"
    r2 = traverse_dependencies(db, target_course_version_id=v201.id, case_id=other.id)
    assert r2["student_evidence"]["per_competency"][0]["evidence_state"] == "demonstrated"


def test_illustrative_requirements_excluded_from_production_gaps(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db, codes=("CS201",))
    v201 = cvs["CS201"][1]
    o1 = _outcome(db, v201)
    comp = Competency(code=f"P5ILL-{uuid.uuid4().hex[:6]}", name="Illus", is_illustrative_demo=True)
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(competency_id=comp.id, course_version_id=v201.id, outcome_id=o1.id, required_level=4.0, criticality=5, urgency=5))
    db.flush()
    case = StudentCase(case_code=f"P5ILL-{uuid.uuid4().hex[:6]}", name_or_alias="S", previous_institution="A", target_institution="B", programme="B.Tech")
    db.add(case); db.flush()
    analysis = Analysis(case_id=case.id, input_fingerprint="x", stale=False)
    db.add(analysis); db.flush()
    stored = compute_and_store_gaps(db, case, analysis, [v201], {})
    assert stored == [], "illustrative-demo requirements must not enter production Eq.6 gaps"
    g = build_graph(db, curriculum_version_id=cv.id)
    e = [x for x in g["edges"] if x["type"] == "course_requires_competency"]
    assert e and e[0]["authority"] == "provisional"
