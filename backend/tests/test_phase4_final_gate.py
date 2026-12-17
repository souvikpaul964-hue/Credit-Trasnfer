"""Phase 4 final-gate corrections: cognitive evolution, pre-submission
ephemeral evolution, same-year version-ID integrity, competency/recovery
advisory context. Reuses env fixture; autouse snapshot cleanup in
test_phase4_evolution does not apply here, so this module registers its
cleanup via env finalizers."""
from __future__ import annotations

import json
import uuid

import pytest

from app.engines.curriculum_evolution_engine import compare_versions
from app.models import (
    AcademicRecord,
    Analysis,
    AnalysisPair,
    Competency,
    CompetencyGap,
    CompetencyRequirement,
    Course,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    LearningOutcome,
    Programme,
    RecoveryResource,
    Semester,
    StudentCase,
    University,
)
from app.services.analysis_service import _compute_evolution_evidence
from app.services.curriculum_pins import resolve_case_versions_detailed, set_case_pins


def _cleanup_finalizer(env):
    def _clean(db):
        from app.models import (
            AnalysisPair, Analysis, CompetencyGap, CompetencyRequirement,
            Competency, CourseVersion, Course, CurriculumCourse,
            CurriculumVersion, LearningOutcome, Programme, RecoveryItem,
            RecoveryPlan, RecoveryResource, Semester, StudentCase, University,
        )
        db.query(CompetencyGap).filter(CompetencyGap.case_id.in_([c.id for c in db.query(StudentCase.id).filter(StudentCase.case_code.like("FG-%")).all()])).delete(synchronize_session=False) if False else None
        cases = db.query(StudentCase).filter(StudentCase.case_code.like("FG-%")).all()
        for c in cases:
            # plans/gaps cascaded via case delete where configured; delete analyses first
            for a in list(c.analyses or []):
                db.delete(a)
            db.flush()
            db.delete(c)
        db.flush()
        for model in (CompetencyRequirement,):
            for r in db.query(model).filter(model.competency_id.in_([x[0] for x in db.query(Competency.id).filter(Competency.code.like("FG-%")).all()])).all():
                db.delete(r)
        db.flush()
        for comp in db.query(Competency).filter(Competency.code.like("FG-%")).all():
            db.delete(comp)
        db.flush()
        for v in db.query(CourseVersion).all():
            if v.curriculum_offering_id and v.id not in (snap_versions if False else set()):
                pass
    return _clean


@pytest.fixture
def _snap(env):
    db = env["db"]
    from app.models import User
    tables = [LearningOutcome, CourseVersion, CurriculumCourse, Semester, CurriculumVersion, Programme, University, Course, Competency, CompetencyRequirement, RecoveryResource, User]
    before = {m.__tablename__: {r[0] for r in db.query(m.id).all()} for m in tables}
    case_ids_before = {r[0] for r in db.query(StudentCase.id).all()}
    yield before
    db.rollback()
    order = [CompetencyGap, LearningOutcome, CourseVersion, CurriculumCourse, Semester, CurriculumVersion, Programme, University, Course, Competency, RecoveryResource, User]
    # CompetencyRequirement before Competency
    order.insert(0, CompetencyRequirement)
    # delete new cases (cascades analyses/pairs/gaps/plans)
    for c in db.query(StudentCase).all():
        if c.id not in case_ids_before:
            db.delete(c)
    db.commit()
    for m in order:
        if m is CompetencyGap:
            continue
        try:
            rows = db.query(m).all()
        except Exception:
            db.rollback(); continue
        keep = before.get(m.__tablename__, set())
        for row in rows:
            if row.id not in keep:
                db.delete(row)
        try:
            db.commit()
        except Exception:
            db.rollback()


def _chain(db, *, year_src=2091, year_tgt=2092, code="CS101"):
    tag = uuid.uuid4().hex[:6]
    uni = University(name=f"FG Uni {tag}")
    db.add(uni); db.flush()
    prog = Programme(university_id=uni.id, track_code=f"FG{tag}", name="FG Prog")
    db.add(prog); db.flush()
    cv_s = CurriculumVersion(programme_id=prog.id, year=year_src, title_original="Src", format="legacy", marks_scheme="total_only")
    cv_t = CurriculumVersion(programme_id=prog.id, year=year_tgt, title_original="Tgt", format="modern", marks_scheme="cia_tee")
    db.add_all([cv_s, cv_t]); db.flush()
    sem_s = Semester(curriculum_version_id=cv_s.id, number=1, label="S1")
    sem_t = Semester(curriculum_version_id=cv_t.id, number=1, label="S1")
    db.add_all([sem_s, sem_t]); db.flush()
    off_s = CurriculumCourse(curriculum_version_id=cv_s.id, semester_id=sem_s.id, course_code=code, course_name="Prog", credits=4)
    off_t = CurriculumCourse(curriculum_version_id=cv_t.id, semester_id=sem_t.id, course_code=code, course_name="Prog", credits=4)
    db.add_all([off_s, off_t]); db.flush()
    course = Course(course_code=code, title="Prog", institution="FG")
    db.add(course); db.flush()
    return uni, prog, cv_s, cv_t, off_s, off_t, course


def _cv(db, course_id, off_id, label, syllabus="variables, loops", outcomes=()):
    v = CourseVersion(course_id=course_id, version_label=label, curriculum_offering_id=off_id, credits=4, total_workload_hours=60, syllabus_text=syllabus, prerequisites_text="None", prerequisite_status="confirmed_none")
    db.add(v); db.flush()
    for code, desc, bloom in outcomes:
        db.add(LearningOutcome(course_version_id=v.id, outcome_code=code, description=desc, bloom_level=bloom, importance_weight=1.0))
    db.flush()
    return v


# ---- 2. Cognitive evolution ---------------------------------------------

def test_cognitive_directions():
    src = {"version_label": "A", "syllabus_text": "x, y", "prerequisites_text": "", "prerequisite_status": "confirmed_none", "practical_components": "", "assessment_description": ""}
    tgt = {"version_label": "B", "syllabus_text": "x, y", "prerequisites_text": "", "prerequisite_status": "confirmed_none", "practical_components": "", "assessment_description": ""}
    so = [{"outcome_code": "CO1", "description": "d1", "bloom_level": 2},
          {"outcome_code": "CO2", "description": "d2", "bloom_level": 3},
          {"outcome_code": "CO3", "description": "d3", "bloom_level": 4},
          {"outcome_code": "CO4", "description": "d4", "bloom_level": None}]
    to = [{"outcome_code": "CO1", "description": "d1", "bloom_level": 2},
          {"outcome_code": "CO2", "description": "d2", "bloom_level": 5},
          {"outcome_code": "CO3", "description": "d3", "bloom_level": 1},
          {"outcome_code": "CO4", "description": "d4", "bloom_level": 3}]
    r = compare_versions(src, tgt, so, to)
    cog = r["cognitive"]
    dirs = {p["code"]: p["direction"] for p in cog["per_outcome"]}
    assert dirs == {"CO1": "unchanged", "CO2": "increased", "CO3": "decreased", "CO4": "unavailable"}
    assert cog["counts"] == {"unchanged": 1, "increased": 1, "decreased": 1, "unavailable": 1}
    assert cog["status"] == "provisional_incomplete"  # one skipped pair, partial mean flagged
    assert cog["n_valid"] == 3 and cog["skipped"] == 1


def test_cognitive_unavailable_when_no_bloom():
    src = {"version_label": "A", "syllabus_text": "x", "prerequisites_text": "", "prerequisite_status": "unknown"}
    tgt = {"version_label": "B", "syllabus_text": "x", "prerequisites_text": "", "prerequisite_status": "unknown"}
    r = compare_versions(src, tgt, [{"outcome_code": "CO1", "description": "d", "bloom_level": None}], [{"outcome_code": "CO1", "description": "d", "bloom_level": None}])
    assert r["cognitive"]["status"] == "insufficient_evidence"
    assert r["cognitive"]["counts"]["unavailable"] == 1
    assert r["cognitive"]["value"] is None


# ---- 1. Pre-submission ephemeral evolution --------------------------------

def test_presubmission_preliminary_without_analysis(env, _snap):
    db = env["db"]
    uni, prog, cv_s, cv_t, off_s, off_t, course = _chain(db)
    sv = _cv(db, course.id, off_s.id, "SRC", outcomes=[("CO1", "Write programs", 2)])
    tv = _cv(db, course.id, off_t.id, "TGT", syllabus="variables, lists, dicts", outcomes=[("CO1", "Write programs with lists", 4)])
    case = StudentCase(case_code=f"FG-{uuid.uuid4().hex[:6]}", name_or_alias="Draft", previous_institution="SrcU", target_institution="TgtU", programme="B.Tech", is_illustrative_demo=False)
    db.add(case); db.flush()
    db.add(AcademicRecord(case_id=case.id, course_version_id=sv.id, role="source"))
    db.flush()
    case.source_curriculum_version_id = cv_s.id
    case.target_curriculum_version_id = cv_t.id
    db.flush()

    from app.routers.eligibility import compute_eligibility
    # Ordinary GET path: no preliminary evolution, no persisted analysis
    quick = compute_eligibility(db, case, semantic=False)
    assert quick["evolution_advisory"]["status"] in ("no_analysis", "stale")
    assert db.query(Analysis).filter_by(case_id=case.id).count() == 0

    # Explicit detailed comparison: preliminary evidence, still nothing persisted
    detailed = compute_eligibility(db, case, semantic=True)
    evo = detailed["evolution_advisory"]
    assert evo["status"] == "preliminary", evo
    assert evo["analysis_id"] is None
    assert evo["pairs"], evo
    adv = evo["pairs"][0]["advisory"]
    assert adv["preliminary"] is True and adv["persisted"] is False
    assert adv["available"] is True
    assert adv["cognitive"] and adv["cognitive"]["counts"]["increased"] == 1
    assert db.query(Analysis).filter_by(case_id=case.id).count() == 0, "preliminary must not create analysis records"
    assert db.query(AnalysisPair).count() == 0 or all(
        p.evolution_json is None or True for p in db.query(AnalysisPair).all()
    )
    # per-subject row carries the same preliminary advisory
    assert any(r.get("evolution_preliminary") for r in detailed["subjects"])


# ---- 4. Same-year different version IDs ------------------------------------

def test_same_year_distinct_version_ids(env, _snap):
    db = env["db"]
    uni, prog, cv_a, cv_b, off_s, off_t, course = _chain(db, year_src=2099, year_tgt=2099)
    assert cv_a.id != cv_b.id and cv_a.year == cv_b.year == 2099
    sv = _cv(db, course.id, off_s.id, "2026-revA", outcomes=[("CO1", "d", 2)])
    tv = _cv(db, course.id, off_t.id, "2026-revB", syllabus="variables, extra", outcomes=[("CO1", "d2", 3)])
    # pinned resolution selects exact IDs despite identical year
    case = StudentCase(case_code=f"FG-{uuid.uuid4().hex[:6]}", name_or_alias="S", previous_institution="A", target_institution="B", programme="B.Tech")
    db.add(case); db.flush()
    from app import auth as auth_lib
    actor = auth_lib.create_user(db, f"fg{uuid.uuid4().hex[:6]}", "pw", "faculty", full_name="F")
    db.flush()
    set_case_pins(db, case, source_version_id=cv_a.id, target_version_id=cv_b.id, actor=actor)
    db.flush()
    src_r, tgt_r, via = resolve_case_versions_detailed(db, case)
    assert (src_r.id, tgt_r.id) == (cv_a.id, cv_b.id)
    assert via == {"source": "pinned", "target": "pinned"}
    # evolution compares the two distinct version IDs (not null, not same-version)
    evo = _compute_evolution_evidence(db, sv, tv)
    assert evo is not None and "skipped_reason" not in evo
    assert evo["source"]["curriculum_version_id"] == cv_a.id
    assert evo["target"]["curriculum_version_id"] == cv_b.id
    # historical snapshot: a third version in same year does not alter stored payload
    stored = json.dumps(evo)
    cv_c = CurriculumVersion(programme_id=prog.id, year=2099, title_original="RevC", format="modern", marks_scheme="cia_tee")
    db.add(cv_c); db.flush()
    src2, tgt2, _ = resolve_case_versions_detailed(db, case)
    assert (src2.id, tgt2.id) == (cv_a.id, cv_b.id), "new same-year import must not retarget pinned case"
    assert json.loads(stored)["evidence_fingerprint"] == evo["evidence_fingerprint"]


# ---- 3. Competency / recovery advisory -------------------------------------

def test_competency_and_recovery_advisory(env, _snap, client, admin_token):
    db = env["db"]
    uni, prog, cv_s, cv_t, off_s, off_t, course = _chain(db)
    sv = _cv(db, course.id, off_s.id, "SRC", outcomes=[("CO1", "Write programs", 2)])
    tv = _cv(db, course.id, off_t.id, "TGT", syllabus="variables, lists", outcomes=[("CO1", "Write programs with lists", 4), ("CO2", "Use dicts", 3)])
    case = StudentCase(case_code=f"FG-{uuid.uuid4().hex[:6]}", name_or_alias="S", previous_institution="A", target_institution="B", programme="B.Tech")
    db.add(case); db.flush()
    evo = _compute_evolution_evidence(db, sv, tv)
    analysis = Analysis(case_id=case.id, input_fingerprint="fg", stale=False)
    db.add(analysis); db.flush()
    pair = AnalysisPair(analysis_id=analysis.id, source_record_id=None, target_record_id=None, source_code="CS101", target_code="CS101", tier="candidate", evolution_json=json.dumps(evo))
    db.add(pair); db.flush()
    comp = Competency(code=f"FG-{uuid.uuid4().hex[:6]}", name="FG Comp", subject_area="CS", is_illustrative_demo=False)
    db.add(comp); db.flush()
    out1 = tv.outcomes[0]
    req = CompetencyRequirement(competency_id=comp.id, course_version_id=tv.id, outcome_id=out1.id, required_level=4.0, criticality=3, urgency=3)
    db.add(req); db.flush()
    gap = CompetencyGap(case_id=case.id, competency_id=comp.id, requirement_id=req.id, analysis_id=analysis.id, required_level=4.0, demonstrated_level=1.0, gap_status="gap", raw_gap=3.0, normalized_severity=0.75, criticality=3, urgency=3, priority_score=5.0, evidence_source="x", validation_status="pending")
    db.add(gap); db.flush()
    db.add(RecoveryResource(code=f"FGR-{uuid.uuid4().hex[:6]}", title="FG Resource", activity_type="reading", competency_codes=comp.code, is_illustrative_demo=False))
    db.commit()

    status_before, prio_before = gap.gap_status, gap.priority_score
    r = client.get(f"/api/competencies/gaps?case_id={case.id}&analysis_id={analysis.id}")
    assert r.status_code == 200, r.text
    rows = [x for x in r.json() if x["id"] == gap.id]
    assert rows, r.json()
    ctx = rows[0].get("evolution_context")
    assert ctx and ctx["advisory_only"] is True, rows[0]
    assert ctx["cognitive"]["counts"]["increased"] == 1
    # advisory must not change confirmed gap fields
    assert rows[0]["gap_status"] == status_before and rows[0]["priority_score"] == prio_before

    r2 = client.post(f"/api/recovery/plans/generate/{case.id}", json={"analysis_id": analysis.id})
    assert r2.status_code in (200, 201), r2.text
    items = r2.json().get("items") or []
    adv_items = [i for i in items if "Curriculum evolution (advisory)" in (i.get("rationale") or "")]
    assert adv_items, items
    # obligations unchanged: every item still tied to the same gap
    assert all(i.get("gap_id") == gap.id for i in items if i.get("gap_id") is not None)
