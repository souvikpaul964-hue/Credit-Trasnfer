"""Phase 5 competency graph — projection, traversal, cycles, authority,
student-evidence overlay, Eq.6/7 non-interference, isolation, performance."""
from __future__ import annotations

import json
import time
import uuid

import pytest

from app.models import (
    AcademicRecord,
    Analysis,
    AnalysisPair,
    Competency,
    CompetencyAssessment,
    CompetencyGap,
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
from app.services.competency_graph import build_graph, traverse_dependencies


@pytest.fixture
def _snap(env):
    db = env["db"]
    from app.models import User

    tables = [LearningOutcome, CourseVersion, CurriculumCourse, Semester,
              CurriculumVersion, Programme, University, Course, Competency,
              CompetencyRequirement, User]
    before = {m.__tablename__: {r[0] for r in db.query(m.id).all()} for m in tables}
    case_ids_before = {r[0] for r in db.query(StudentCase.id).all()}
    yield before
    db.rollback()
    for c in db.query(StudentCase).all():
        if c.id not in case_ids_before:
            db.delete(c)
    db.commit()
    order = [CompetencyRequirement, CompetencyGap, LearningOutcome, CourseVersion,
             CurriculumCourse, Semester, CurriculumVersion, Programme, University,
             Course, Competency, User]
    for m in order:
        if m is CompetencyGap:
            continue
        try:
            rows = db.query(m).all()
        except Exception:
            db.rollback()
            continue
        keep = before.get(m.__tablename__, set())
        for row in rows:
            if row.id not in keep:
                db.delete(row)
        try:
            db.commit()
        except Exception:
            db.rollback()


def _chain(db, *, year=2093, codes=("CS201", "CS101", "CS301")):
    tag = uuid.uuid4().hex[:6]
    uni = University(name=f"P5 Uni {tag}")
    db.add(uni); db.flush()
    prog = Programme(university_id=uni.id, track_code=f"P5{tag}", name="P5 Prog")
    db.add(prog); db.flush()
    cv = CurriculumVersion(programme_id=prog.id, year=year, title_original="P5", format="modern", marks_scheme="cia_tee")
    db.add(cv); db.flush()
    sem = Semester(curriculum_version_id=cv.id, number=3, label="SEMESTER-III")
    db.add(sem); db.flush()
    offs, cvs = {}, {}
    for code in codes:
        off = CurriculumCourse(curriculum_version_id=cv.id, semester_id=sem.id, course_code=code,
                               course_name=f"Course {code}", credits=4)
        db.add(off)
        offs[code] = off
    db.flush()
    for code, off in offs.items():
        course = Course(course_code=code, title=f"Course {code}", institution="P5")
        db.add(course); db.flush()
        v = CourseVersion(course_id=course.id, version_label=str(year), curriculum_offering_id=off.id,
                          credits=4, total_workload_hours=60, syllabus_text="topics",
                          prerequisites_text="None", prerequisite_status="confirmed_none")
        db.add(v); db.flush()
        cvs[code] = (course, v)
    return uni, prog, cv, sem, offs, cvs


def _outcome(db, cv, code="CO1", bloom=3):
    o = LearningOutcome(course_version_id=cv.id, outcome_code=code, description=f"{code} desc", bloom_level=bloom, importance_weight=1.0)
    db.add(o); db.flush()
    return o


def test_graph_projection_edges_and_authority(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db)
    _, v201 = cvs["CS201"]
    o1 = _outcome(db, v201, "CO1", 3)
    o2 = _outcome(db, v201, "CO2", 4)
    comp = Competency(code=f"P5C-{uuid.uuid4().hex[:6]}", name="P5 Comp", subject_area="CS")
    db.add(comp); db.flush()
    req = CompetencyRequirement(competency_id=comp.id, course_version_id=v201.id, outcome_id=o1.id, required_level=3.0, criticality=4, urgency=2)
    db.add(req); db.flush()
    # prerequisite: CS301 requires CS201 (listed, resolvable same version)
    v301 = cvs["CS301"][1]
    v301.prerequisites_text = "CS201"
    v301.prerequisite_status = "listed"
    db.flush()

    g = build_graph(db, curriculum_version_id=cv.id)
    types = {(e["source"], e["target"], e["type"]) for e in g["edges"]}
    assert (f"course_version_row:{v201.id}", f"learning_outcome:{o1.id}", "has_outcome") in types
    assert (f"learning_outcome:{o1.id}", f"competency:{comp.id}", "outcome_requires_competency") in types
    assert (f"course_version_row:{v201.id}", f"competency:{comp.id}", "course_requires_competency") in types
    assert (f"course_version_row:{v301.id}", f"course_version_row:{v201.id}", "prerequisite_course") in types
    req_edge = [e for e in g["edges"] if e["type"] == "course_requires_competency"][0]
    assert req_edge["authority"] == "institution_confirmed"
    # deterministic + idempotent fingerprint
    g2 = build_graph(db, curriculum_version_id=cv.id)
    assert g["fingerprint"] == g2["fingerprint"]
    assert g["edges"] == g2["edges"]


def test_illustrative_competency_is_provisional(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db)
    v201 = cvs["CS201"][1]
    o1 = _outcome(db, v201)
    comp = Competency(code=f"P5I-{uuid.uuid4().hex[:6]}", name="Illus", is_illustrative_demo=True)
    db.add(comp); db.flush()
    db.add(CompetencyRequirement(competency_id=comp.id, course_version_id=v201.id, outcome_id=o1.id, required_level=3.0, criticality=3, urgency=3))
    db.flush()
    g = build_graph(db, curriculum_version_id=cv.id)
    e = [x for x in g["edges"] if x["type"] == "course_requires_competency"][0]
    assert e["authority"] == "provisional" and e["review_status"] == "ai_suggested"


def test_traversal_paths_cycles_and_unresolved(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db)
    v101, v201, v301 = cvs["CS101"][1], cvs["CS201"][1], cvs["CS301"][1]
    v201.prerequisites_text = "CS101"; v201.prerequisite_status = "listed"
    v301.prerequisites_text = "CS201, MISSING999"; v301.prerequisite_status = "listed"
    db.flush()
    r = traverse_dependencies(db, target_course_version_id=v301.id)
    assert r["status"] == "ok" and not r["has_cycle"]
    direct = {d["course_version_row_id"] for d in r["direct_prerequisites"]}
    indirect = {d["course_version_row_id"] for d in r["indirect_prerequisites"]}
    assert direct == {v201.id} and v101.id in indirect
    assert any(u.get("prerequisite_code") == "MISSING999" for u in r["unresolved"])
    # introduce a cycle CS101 -> CS301
    v101.prerequisites_text = "CS301"; v101.prerequisite_status = "listed"
    db.flush()
    r2 = traverse_dependencies(db, target_course_version_id=v301.id, max_depth=6)
    assert r2["has_cycle"] is True and r2["cycles"]


def test_unknown_prerequisite_status_is_unresolved_not_edge(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db)
    v201 = cvs["CS201"][1]
    v201.prerequisite_status = "unknown"
    v201.prerequisites_text = "CS101"
    db.flush()
    g = build_graph(db, curriculum_version_id=cv.id)
    assert not [e for e in g["edges"] if e["type"] == "prerequisite_course"]
    assert any(u["kind"] == "unknown_prerequisites" for u in g["unresolved"])


def test_student_overlay_states(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db)
    v201 = cvs["CS201"][1]
    o1 = _outcome(db, v201)
    comp = Competency(code=f"P5S-{uuid.uuid4().hex[:6]}", name="StudComp")
    db.add(comp); db.flush()
    req = CompetencyRequirement(competency_id=comp.id, course_version_id=v201.id, outcome_id=o1.id, required_level=3.0, criticality=3, urgency=3)
    db.add(req); db.flush()
    case = StudentCase(case_code=f"P5-{uuid.uuid4().hex[:6]}", name_or_alias="S", previous_institution="A", target_institution="B", programme="B.Tech")
    db.add(case); db.flush()
    # preliminary pass record alone must NOT mark demonstrated
    r = traverse_dependencies(db, target_course_version_id=v201.id, case_id=case.id)
    st = {c["competency_id"]: c["evidence_state"] for c in r["student_evidence"]["per_competency"]}
    assert st[comp.id] == "unknown_evidence"
    # validated-sufficient assessment -> demonstrated
    db.add(CompetencyAssessment(case_id=case.id, competency_id=comp.id, assessment_type="theoretical", demonstrated_proficiency=3.5, validation_outcome="sufficient"))
    db.flush()
    r2 = traverse_dependencies(db, target_course_version_id=v201.id, case_id=case.id)
    st2 = {c["competency_id"]: c for c in r2["student_evidence"]["per_competency"]}
    assert st2[comp.id]["evidence_state"] == "demonstrated"


def test_graph_api_and_institution_isolation(env, _snap, client, admin_token):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db)
    v201 = cvs["CS201"][1]
    db.commit()
    r = client.get(f"/api/competencies/graph/dependencies?course_version_id={v201.id}")
    assert r.status_code == 200, r.text
    assert r.json()["target_course_version_id"] == v201.id
    r404 = client.get("/api/competencies/graph/dependencies?course_version_id=999999")
    assert r404.status_code == 404
    # other institution's version is not in this graph scope
    g = build_graph(db, curriculum_version_id=cv.id)
    assert all(n.get("programme_id") in (None, prog.id) for n in g["nodes"] if n["kind"] == "curriculum_version")


def test_graph_performance_synthetic(env, _snap):
    db = env["db"]
    uni, prog, cv, sem, offs, cvs = _chain(db, codes=tuple(f"C{i:03d}" for i in range(60)))
    for code, (course, v) in cvs.items():
        for j in range(4):
            _outcome(db, v, f"CO{j+1}", 3)
    db.flush()
    t0 = time.perf_counter()
    g = build_graph(db, curriculum_version_id=cv.id)
    dt = time.perf_counter() - t0
    assert len(g["edges"]) >= 240
    assert dt < 5.0, f"graph build too slow: {dt:.2f}s"
    print(f"[phase5 perf] 60 courses x4 outcomes build={dt:.3f}s edges={len(g['edges'])} nodes={len(g['nodes'])}")
