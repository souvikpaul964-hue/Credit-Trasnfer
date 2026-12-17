"""Phase 3 — End-to-End Academic Scenario Validation.

SYNTHETIC / ILLUSTRATIVE DATA ONLY. Every student, course, grade, policy rule,
competency and resource in this file is fabricated for pipeline testing. Nothing
here is real institutional evidence. Nothing here constitutes an official
credit decision, NEP 2020 / UGC / ABC compliance, or empirical AI accuracy.

This file does NOT modify production code. It exercises the real backend
service/API paths:
  records -> evidence -> candidate matching -> outcome coverage -> Eq.5 ->
  policy gate -> credit metrics -> competency gaps -> recovery plan -> report.

Tests marked ``DEFECT D<n>`` assert independently derived academic behaviour.
Where the implementation deviates they FAIL and are reported as confirmed
defects in PHASE3_END_TO_END_VALIDATION_REPORT.md. Tests marked
``OBSERVATION`` document behaviour that is a design limitation rather than a
clear defect.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engines.curriculum_evolution_engine import compare_versions
from app.engines.equivalence_engine import derive_prerequisite_status
from app.engines.report_service import case_report_payload, report_csv_bytes, report_pdf_bytes
from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    Analysis,
    Competency,
    CompetencyAssessment,
    CompetencyRequirement,
    Course,
    CourseEquivalenceMapping,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    LearningOutcome,
    PolicyRule,
    Programme,
    RecoveryResource,
    Semester,
    University,
)
from app.services.analysis_service import generate_recovery_plan, run_analysis
from app.services.course_classification import (
    CREDIT_BEARING,
    GPC,
    UNCLASSIFIED_ZERO_CREDIT,
    ZERO_CREDIT_AUDIT,
    classify_record,
)
from app.services.credit_metrics import compute_case_credit_metrics
from app.services.grade_evidence import pass_status_for
from app.services.student_gap_service import compute_student_gaps

OUT = "Implement stacks, queues, and linked lists."


def _adjudicate_all(env, analysis, covered=True):
    """Explicit reviewer decisions over EVERY mapping of an analysis, then a
    full coverage/Eq.5/summary recompute. Automatic threshold matches are
    suggestions only — this is the sole way Eq. 3 qualifies."""
    from app.models import OutcomeMapping
    from app.routers.analysis import recompute_coverage

    db = env["db"]
    rows = (
        db.query(OutcomeMapping)
        .filter(OutcomeMapping.analysis_id == analysis.id)
        .all()
    )
    for m in rows:
        m.coverage_status = "reviewer_covered" if covered else "reviewer_not_covered"
        m.covered_flag = covered
        m.resolved_for_calc = True
        m.reviewer_notes = m.reviewer_notes or "explicit reviewer decision (test)"
    if rows:
        db.flush()
        recompute_coverage(analysis.id, db)
    db.expire_all()
OUT2 = "Implement stacks, queues, linked lists, trees, and graphs."

# Labs created by the current test register here; the autouse cleanup
# fixture lives in tests/conftest.py (LAB_REGISTRY) so it also applies when
# other modules (e.g. test_eq6_reconciliation) build Labs — module-local
# fixtures do not travel with imports (Phase 3 test-isolation fix).
from tests.conftest import LAB_REGISTRY as _LAB_REGISTRY


# ---------------------------------------------------------------------------
# Synthetic scenario builder
# ---------------------------------------------------------------------------

class Lab:
    """Builds one isolated synthetic case (records, curriculum, policy, gaps)."""

    def __init__(self, env, name, *, programme=None, prev="PT Source", tgt="PT Target"):
        self.env = env
        self.db = env["db"]
        self.name = name
        self.prev = prev
        self.tgt = tgt
        self.case = self.env["make_case"]()
        # Per-Lab token keeps programme, curricula, offerings and policy rules
        # unique so that nothing leaks between scenarios or test functions.
        self.token = uuid.uuid4().hex[:10]
        self.programme = programme or f"P3-{name}-{self.token}"
        self.case.programme = self.programme
        self.case.previous_institution = self.prev
        self.case.target_institution = self.tgt
        self.case.is_illustrative_demo = True
        self.db.commit()
        self._curr: dict[tuple[str, int], int] = {}
        self.courses: dict[str, dict] = {}
        self.competencies: dict[str, Competency] = {}
        self.resources: dict[str, RecoveryResource] = {}
        self._rule_codes: dict[str, str] = {}
        self._rule_ids: list[int] = []
        self._cv_ids: list[int] = []
        self._course_ids: list[int] = []
        self._uni_ids: list[int] = []
        self._prog_ids: list[int] = []
        self._comp_ids: list[int] = []
        self._res_ids: list[int] = []
        self._case_id = int(self.case.id)
        _LAB_REGISTRY.append(self)

    def cleanup(self, db):
        """Remove every row this Lab created (keeps the session DB clean)."""
        from app.models import StudentCase

        case = db.get(StudentCase, self._case_id)
        if case is not None:
            db.delete(case)
        db.flush()
        for cv_id in self._cv_ids:
            row = db.get(CourseVersion, cv_id)
            if row is not None:
                db.delete(row)
        for course_id in self._course_ids:
            row = db.get(Course, course_id)
            if row is not None:
                db.delete(row)
        db.flush()
        for curr_id in self._curr.values():
            row = db.get(CurriculumVersion, curr_id)
            if row is not None:
                db.delete(row)
        db.flush()
        for prog_id in self._prog_ids:
            row = db.get(Programme, prog_id)
            if row is not None:
                db.delete(row)
        db.flush()
        for uni_id in self._uni_ids:
            row = db.get(University, uni_id)
            if row is not None and not row.programmes:
                db.delete(row)
        for rule_id in self._rule_ids:
            row = db.get(PolicyRule, rule_id)
            if row is not None:
                db.delete(row)
        for comp_id in self._comp_ids:
            row = db.get(Competency, comp_id)
            if row is not None:
                db.delete(row)
        for res_id in self._res_ids:
            row = db.get(RecoveryResource, res_id)
            if row is not None:
                db.delete(row)
        db.flush()

    def _curriculum(self, side, year):
        key = (side, year)
        if key in self._curr:
            return self._curr[key]
        inst = self.prev if side == "source" else self.tgt
        uni_name = f"{inst} ({year})"
        uni = self.db.query(University).filter(University.name == uni_name).one_or_none()
        if uni is None:
            uni = University(name=uni_name)
            self.db.add(uni)
            self.db.flush()
            self._uni_ids.append(uni.id)
        track = f"P3-{self.name}-{self.token}-{side}-{year}"
        prog = self.db.query(Programme).filter(
            Programme.university_id == uni.id, Programme.track_code == track
        ).one_or_none()
        if prog is None:
            prog = Programme(university=uni, track_code=track, name=self.programme)
            self.db.add(prog)
            self.db.flush()
            self._prog_ids.append(prog.id)
        curr = self.db.query(CurriculumVersion).filter(
            CurriculumVersion.programme_id == prog.id, CurriculumVersion.year == year
        ).one_or_none()
        if curr is None:
            curr = CurriculumVersion(
                programme=prog, year=year, title_original=f"{self.programme} {year}"
            )
            self.db.add(curr)
            self.db.flush()
            sem = Semester(curriculum_version=curr, number=1, label="S1")
            self.db.add(sem)
            self.db.flush()
        self._curr[key] = curr.id
        return curr.id

    def add_course(
        self,
        side,
        code,
        title,
        *,
        credits=4.0,
        workload=120.0,
        kind="theory",
        verified=False,
        grade=None,
        description=None,
        syllabus=None,
        outcomes=None,
        prereq_status="unknown",
        prereq_text=None,
        is_audit=False,
        course_type=None,
        year=2026,
        bloom=3,
        weight=None,
        lecture_hours=None,
        lab_hours=None,
        reuse_course=None,
    ):
        db = self.db
        inst = self.prev if side == "source" else self.tgt
        if reuse_course is not None:
            course = db.get(Course, reuse_course)
        else:
            course = Course(
                course_code=code, title=title, institution=inst, is_illustrative_demo=True
            )
            db.add(course)
            db.flush()
            self._course_ids.append(course.id)
        cv = CourseVersion(
            course_id=course.id,
            version_label=str(year),
            credits=credits,
            total_workload_hours=workload,
            lecture_hours=lecture_hours,
            lab_hours=lab_hours,
            grade=grade,
            description=description,
            syllabus_text=syllabus,
            prerequisites_text=prereq_text,
            prerequisite_status=prereq_status,
            curriculum_version=str(year),
        )
        db.add(cv)
        db.flush()
        self._cv_ids.append(cv.id)
        offering_id = None
        curr_id = self._curriculum(side, year)
        curr = db.get(CurriculumVersion, curr_id)
        sem = curr.semesters[0]
        offering = CurriculumCourse(
            curriculum_version_id=curr_id,
            semester_id=sem.id,
            course_code=code,
            course_name=title,
            credits=credits,
            lecture_hours=lecture_hours,
            practical_hours=lab_hours,
            component_kind=kind,
            course_type=course_type,
            is_audit=is_audit,
        )
        db.add(offering)
        db.flush()
        offering_id = offering.id
        cv.curriculum_offering_id = offering_id
        if outcomes:
            for i, desc in enumerate(outcomes, 1):
                db.add(
                    LearningOutcome(
                        course_version_id=cv.id,
                        outcome_code=f"{code}-O{i}",
                        description=desc,
                        bloom_level=bloom,
                        importance_weight=weight,
                    )
                )
        rec = db.query(AcademicRecord).filter(
            AcademicRecord.case_id == self.case.id,
            AcademicRecord.course_version_id == cv.id,
            AcademicRecord.role == side,
        ).first()
        if rec is None:
            rec = AcademicRecord(
                case_id=self.case.id, course_version_id=cv.id, role=side, verified=verified
            )
            db.add(rec)
        db.flush()
        db.commit()
        entry = {
            "cv": cv,
            "record": rec,
            "course": course,
            "offering_id": offering_id,
            "curr_id": curr_id,
            "side": side,
            "code": code,
            "title": title,
        }
        self.courses[f"{side}:{code}:{year}"] = entry
        return entry

    def evidence(
        self,
        entry,
        *,
        letter_grade=None,
        credit_earned=None,
        marks=None,
        full=None,
        filename="synthetic-grade-card.pdf",
        page=1,
    ):
        ev = AcademicResultEvidence(
            academic_record_id=entry["record"].id,
            course_code=entry["code"],
            course_name=entry["title"],
            letter_grade=letter_grade,
            credit_earned=credit_earned,
            marks_obtained=marks,
            marks_full=full,
            pass_status=pass_status_for(letter_grade),
            source_filename=filename,
            source_page=page,
        )
        self.db.add(ev)
        self.db.commit()
        entry["evidence"] = ev
        return ev

    def rule(self, code, rtype, config, *, mandatory=True, programme=None, institution=None):
        # rule_code is globally unique: suffix it so repeated Lab instances
        # never collide and never share a rule across scenarios.
        unique_code = f"{code}-{self.token}"
        self._rule_codes[code] = unique_code
        r = PolicyRule(
            rule_code=unique_code,
            name=code,
            rule_type=rtype,
            config_json=json.dumps(config),
            mandatory=mandatory,
            programme=programme or self.programme,
            institution=institution,
            enabled=True,
            is_illustrative_demo=True,
        )
        self.db.add(r)
        self.db.commit()
        self._rule_ids.append(r.id)
        return r

    def competency(self, code, name, *, scale_max=4):
        c = Competency(code=code, name=name, scale_max=scale_max, is_illustrative_demo=True)
        self.db.add(c)
        self.db.commit()
        self.competencies[code] = c
        self._comp_ids.append(int(c.id))
        return c

    def requirement(self, entry, comp, required_level, *, criticality=3, urgency=3, outcome_id=None):
        r = CompetencyRequirement(
            course_version_id=entry["cv"].id,
            competency_id=comp.id,
            outcome_id=outcome_id,
            required_level=required_level,
            criticality=criticality,
            urgency=urgency,
        )
        self.db.add(r)
        self.db.commit()
        return r

    def assessment(
        self,
        comp,
        proficiency,
        *,
        date="2026-01-10",
        reviewer="Dr. Synthetic Reviewer",
        outcome="sufficient",
        atype="theoretical",
    ):
        a = CompetencyAssessment(
            case_id=self.case.id,
            competency_id=comp.id,
            assessment_type=atype,
            demonstrated_proficiency=proficiency,
            assessment_date=date,
            reviewer=reviewer,
            validation_outcome=outcome,
        )
        self.db.add(a)
        self.db.commit()
        return a

    def resource(self, code, title, activity_type, codes, *, hours=10):
        r = RecoveryResource(
            code=code,
            title=title,
            activity_type=activity_type,
            competency_codes=codes,
            estimated_hours=hours,
            is_illustrative_demo=True,
        )
        self.db.add(r)
        self.db.commit()
        self.resources[code] = r
        self._res_ids.append(int(r.id))
        return r

    def mapping(self, src_entry, tgt_entry, classification="strong_match"):
        m = CourseEquivalenceMapping(
            source_offering_id=src_entry["offering_id"],
            target_offering_id=tgt_entry["offering_id"],
            classification=classification,
            requires_faculty_review=True,
            content_status="pending_detailed_syllabus",
            method="synthetic_phase3",
        )
        self.db.add(m)
        self.db.commit()
        return m

    def run(self, *, mode=None):
        return run_analysis(self.db, self.case.id, eq5_mode_override=mode)

    def metrics(self):
        return compute_case_credit_metrics(self.db, self.case.id)

    def pair(self, analysis, src_code, tgt_code):
        for p in analysis.pairs:
            if p.source_code == src_code and p.target_code == tgt_code:
                return p
        return None

    def rule_status(self, analysis, code):
        policy = json.loads(analysis.policy_detail_json)
        resolved = self._rule_codes.get(code, code)
        return next((r for r in policy["results"] if r["rule_code"] == resolved), None)

    def curr_ids(self):
        return dict(self._curr)


def _policy(analysis):
    return json.loads(analysis.policy_detail_json)


def _summary(analysis):
    return json.loads(analysis.summary_json) if analysis.summary_json else {}


# ---------------------------------------------------------------------------
# Scenario 1 — diploma dropout after semester 5, rejoining the same programme
# ---------------------------------------------------------------------------

class TestScenario1DropoutRejoin:
    def _build(self, env):
        lab = Lab(env, "S1-Rejoin")
        src = {}
        src["cs101"] = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions, arrays.",
            syllabus="variables, loops, functions, arrays",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(src["cs101"], letter_grade="A", credit_earned=4)
        src["cs102"] = lab.add_course(
            "source", "CS102", "Discrete Mathematics", year=2023,
            verified=True, grade="B",
            description="Discrete mathematics: logic, sets, relations, graphs.",
            syllabus="logic, sets, relations, graphs",
            outcomes=["Apply logic, sets, relations and graphs."],
            prereq_status="confirmed_none",
        )
        lab.evidence(src["cs102"], letter_grade="B", credit_earned=4)
        src["cs201"] = lab.add_course(
            "source", "CS201", "Data Structures", year=2023,
            verified=True, grade="A",
            description="Data structures: arrays, linked lists, stacks, queues, trees.",
            syllabus="arrays, linked lists, stacks, queues, trees",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(src["cs201"], letter_grade="A", credit_earned=4)
        src["cs202"] = lab.add_course(
            "source", "CS202", "Database Systems", year=2023,
            verified=True, grade="F",
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.evidence(src["cs202"], letter_grade="F", credit_earned=0)
        src["cs203"] = lab.add_course(
            "source", "CS203", "Operating Systems", year=2023,
            verified=True, grade="B",
            description="Operating systems: processes, memory, file systems.",
            syllabus="processes, memory, file systems",
            outcomes=["Explain processes, memory and file systems."],
            prereq_status="confirmed_none",
        )
        lab.evidence(src["cs203"], letter_grade="B", credit_earned=4)
        # CS204: verified record with NO examination evidence.
        lab.add_course(
            "source", "CS204", "Computer Networks", year=2023,
            verified=True, grade=None,
            description="Computer networks: OSI model, TCP/IP, routing.",
            syllabus="OSI model, TCP/IP, routing",
            outcomes=["Describe the OSI model, TCP/IP and routing."],
            prereq_status="confirmed_none",
        )
        tgt = {}
        tgt["cs101"] = lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions, arrays.",
            syllabus="variables, loops, functions, arrays",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        tgt["cs201"] = lab.add_course(
            "target", "CS201", "Data Structures", year=2026,
            description="Data structures: arrays, linked lists, stacks, queues, trees.",
            syllabus="arrays, linked lists, stacks, queues, trees",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        tgt["cs202"] = lab.add_course(
            "target", "CS202", "Database Systems", year=2026,
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS301", "Distributed Systems", year=2026,
            description="Distributed systems: consensus, replication, fault tolerance.",
            syllabus="consensus, replication, fault tolerance",
            outcomes=["Explain consensus, replication and fault tolerance."],
            prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS302", "Compiler Design", year=2026,
            description="Compiler design: lexing, parsing, code generation.",
            syllabus="lexing, parsing, code generation",
            outcomes=["Describe lexing, parsing and code generation."],
            prereq_status="confirmed_none",
        )
        lab.rule("S1-EVID", "evidence_required", {}, mandatory=True)
        # Phase 4: no S1-GRADE rule — min_grade semantics are unsupported
        # (insufficiently specified), so this eligible scenario uses only
        # established rules.
        lab.rule("S1-AGE", "course_age", {"max_age_years": 10}, mandatory=False)
        return lab

    def test_policy_eligible_and_workflow_runs(self, env):
        lab = self._build(env)
        a = lab.run()
        assert a.id is not None
        assert a.policy_status == "eligible", _policy(a)
        assert a.status == "awaiting_review"
        assert lab.case.status == "analysed"

    def test_passed_pairs_are_evidence_supported(self, env):
        lab = self._build(env)
        a = lab.run()
        _adjudicate_all(env, a)  # explicit review — suggestions never qualify Eq. 3
        p101 = lab.pair(a, "CS101", "CS101")
        p201 = lab.pair(a, "CS201", "CS201")
        assert p101 is not None and p101.pair_status == "evidence_supported"
        assert p201 is not None and p201.pair_status == "evidence_supported"
        assert p101.auto_approved is False and p101.requires_faculty_review is True

    def test_credit_metrics_separate_earned_from_curriculum(self, env, established_grading_scale):
        lab = self._build(env)
        lab.run()
        m = lab.metrics()
        mets = m["metrics"]
        # 6 source courses x 4 credits = 24 curriculum credits.
        assert mets["source_curriculum_credits"]["value"] == 24.0
        # Passed + verified only: CS101, CS102, CS201, CS203 = 16.
        # CS202 failed and CS204 has no evidence -> excluded.
        assert mets["verified_earned_credits"]["value"] == 16.0
        assert m["supporting"]["earned_credits_on_unverified_records"] == 0.0
        cov = m["supporting"]["evidence_coverage"]
        assert cov["credit_bearing_source_records"] == 6
        assert cov["records_with_evidence"] == 5
        assert cov["records_with_pass_evidence"] == 4
        assert cov["records_without_evidence"] == 1
        # Target requirements are never student credits.
        assert mets["target_requirement_credits"]["value"] == 20.0

    def test_student_gap_categories(self, env):
        lab = self._build(env)
        lab.mapping(lab.courses["source:CS101:2023"], lab.courses["target:CS101:2026"])
        lab.mapping(lab.courses["source:CS201:2023"], lab.courses["target:CS201:2026"])
        ids = lab.curr_ids()
        gaps = compute_student_gaps(
            env["db"], lab.case.id, ids[("source", 2023)], ids[("target", 2026)]
        )
        failed = [r["course_code"] for r in gaps["failed_incomplete"]]
        insufficient = [r["course_code"] for r in gaps["insufficient_evidence"]]
        equivalent = [r["course_code"] for r in gaps["potentially_equivalent"]]
        assert "CS202" in failed            # printed F
        assert "CS204" in insufficient      # no grade evidence
        assert "CS101" in equivalent and "CS201" in equivalent
        assert gaps["faculty_approval_required"] is True
        assert gaps["auto_approved"] is False

    def test_recovery_plan_and_report(self, env):
        lab = self._build(env)
        comp = lab.competency("P3-S1-COMP-DS", "Data Structures Design")
        lab.requirement(lab.courses["target:CS101:2026"], comp, required_level=3,
                        criticality=5, urgency=4)
        lab.resource("P3-S1-RES-BRIDGE", "Data Structures Bridge Module", "bridge_module",
                     "P3-S1-COMP-DS", hours=20)
        # A VALIDATED assessment that still shows a real gap (level 1 < 3).
        lab.assessment(comp, proficiency=1, outcome="sufficient")
        a = lab.run()
        gaps = [g for g in a.case.competency_gaps if g.analysis_id == a.id]
        assert len(gaps) == 1
        assert gaps[0].gap_status == "assessed_gap"
        assert gaps[0].priority_score is not None and gaps[0].priority_score > 0
        plan = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        assert plan.status == "proposed"
        assert plan.items
        assert "NOT proof of competence" in plan.items[0].rationale
        payload = case_report_payload(env["db"], lab.case)
        assert "not an official credit-transfer approval" in payload["disclaimer"].lower()
        assert payload["recovery_plans"]
        assert report_csv_bytes(payload)
        assert report_pdf_bytes(payload)[:5] == b"%PDF-"


# ---------------------------------------------------------------------------
# Scenario 2 — transfer into a different programme
# ---------------------------------------------------------------------------

class TestScenario2TransferDifferentProgramme:
    def test_high_eq5_cannot_override_failed_policy(self, env):
        lab = Lab(env, "S2-Transfer", prev="PT Physics College", tgt="PT Tech University")
        # Source: B.Sc. Physics courses (different programme).
        s = lab.add_course(
            "source", "MATH101", "Linear Algebra", year=2023, verified=True, grade="A",
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        # Target: B.Tech course with the SAME code (strong candidate).
        t = lab.add_course(
            "target", "MATH101", "Linear Algebra", year=2026,
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        # Mandatory policy the student cannot satisfy (CS101 not completed).
        lab.rule("S2-COMP", "compulsory_courses", {"compulsory_course_codes": ["CS101"]},
                 mandatory=True)
        lab.rule("S2-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        assert a.policy_status == "not_eligible", _policy(a)
        p = lab.pair(a, "MATH101", "MATH101")
        assert p is not None
        # Eq.5 may be high, but the recommendation must be policy-gated.
        assert p.eq5_score is not None and p.eq5_score >= 0.8
        assert p.recommendation_category == "policy_review_required"
        assert p.auto_approved is False
        summary = _summary(a)
        assert summary["counts"]["potential_equivalence_pairs"] >= 0
        # Policy detail records the blocking failure.
        blocking = _policy(a)["blocking_failures"]
        assert len(blocking) == 1
        assert lab.rule_status(a, "S2-COMP")["status"] == "fail"

    def test_transfer_credit_accounting(self, env, established_grading_scale):
        lab = Lab(env, "S2-Transfer2", prev="PT Physics College", tgt="PT Tech University")
        for i, code in enumerate(("PHY101", "PHY102", "MATH101")):
            s = lab.add_course(
                "source", code, f"Physics Course {i}", year=2023, verified=True, grade="A",
                description=f"Physics course {i} content.",
                syllabus=f"physics course {i}",
                outcomes=[f"Apply physics course {i}."],
                prereq_status="confirmed_none",
            )
            lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "MATH101", "Linear Algebra", year=2026,
            description="Physics course 2 content.", syllabus="physics course 2",
            outcomes=["Apply physics course 2."], prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=["Write programs using variables and loops."],
            prereq_status="confirmed_none",
        )
        lab.rule("S2B-EVID", "evidence_required", {}, mandatory=True)
        lab.run()
        m = lab.metrics()
        assert m["metrics"]["source_curriculum_credits"]["value"] == 12.0
        assert m["metrics"]["verified_earned_credits"]["value"] == 12.0
        assert m["metrics"]["target_requirement_credits"]["value"] == 8.0
        # Target courses are not student credits.
        assert m["metrics"]["verified_earned_credits"]["value"] == 12.0


# ---------------------------------------------------------------------------
# Scenario 3 — curriculum revision across years
# ---------------------------------------------------------------------------

class TestScenario3CurriculumRevision:
    def test_same_code_revised_syllabus_is_flagged(self, env):
        lab = Lab(env, "S3-Revision")
        s = lab.add_course(
            "source", "CS201", "Data Structures", year=2019, verified=True, grade="A",
            description="Data structures: arrays, linked lists, stacks, queues.",
            syllabus="arrays, linked lists, stacks, queues",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        t = lab.add_course(
            "target", "CS201", "Data Structures", year=2026,
            description="Data structures: arrays, linked lists, stacks, queues, trees, graphs.",
            syllabus="arrays, linked lists, stacks, queues, trees, graphs",
            outcomes=[OUT2], prereq_status="confirmed_none",
            reuse_course=s["course"].id,
        )
        # Curriculum-evolution diff.
        def vd(cv):
            return {
                "version_label": cv.version_label,
                "curriculum_version": cv.curriculum_version,
                "total_workload_hours": cv.total_workload_hours,
                "credits": cv.credits,
                "description": cv.description,
                "syllabus_text": cv.syllabus_text,
                "prerequisites_text": cv.prerequisites_text,
                "prerequisite_status": cv.prerequisite_status or "unknown",
                "practical_components": cv.practical_components,
                "assessment_description": cv.assessment_description,
            }

        def od(cv):
            return [
                {"outcome_code": o.outcome_code, "description": o.description,
                 "bloom_level": o.bloom_level}
                for o in cv.outcomes
            ]

        diff = compare_versions(vd(s["cv"]), vd(t["cv"]), od(s["cv"]), od(t["cv"]))
        assert "trees" in diff["topics"]["added"]
        assert "graphs" in diff["topics"]["added"]
        assert "arrays" in diff["topics"]["unchanged"]
        assert "CS201" not in diff["outcomes"]["removed"]
        assert diff["prerequisites"]["target_status"] == "confirmed_none"
        assert diff["workload"]["changed"] is False

        # Analysis still treats same-code as a candidate but never auto-approves.
        lab.rule("S3-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        p = lab.pair(a, "CS201", "CS201")
        assert p is not None
        assert p.tier == "same_code"
        assert p.auto_approved is False and p.requires_faculty_review is True
        # Revised content: semantic bounded score must be < 1.0.
        sem = json.loads(p.semantic_json)
        assert sem["status"] == "ok"
        assert sem["bounded_score"] < 1.0


# ---------------------------------------------------------------------------
# Scenario 4 — missing / unverified evidence
# ---------------------------------------------------------------------------

class TestScenario4MissingUnverifiedEvidence:
    def test_only_verified_pass_evidence_counts_as_earned(self, env, established_grading_scale):
        lab = Lab(env, "S4-Evidence")
        a_rec = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(a_rec, letter_grade="A", credit_earned=4)
        b_rec = lab.add_course(
            "source", "CS102", "Discrete Mathematics", year=2023,
            verified=False, grade="B",
            description="Discrete mathematics: logic, sets, relations.",
            syllabus="logic, sets, relations",
            outcomes=["Apply logic, sets and relations."],
            prereq_status="confirmed_none",
        )
        lab.evidence(b_rec, letter_grade="B", credit_earned=4)
        c_rec = lab.add_course(
            "source", "CS103", "Operating Systems", year=2023,
            verified=True, grade=None,
            description="Operating systems: processes, memory, files.",
            syllabus="processes, memory, files",
            outcomes=["Explain processes, memory and files."],
            prereq_status="confirmed_none",
        )
        tgt = lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        tgt102 = lab.add_course(
            "target", "CS102", "Discrete Mathematics", year=2026,
            description="Discrete mathematics: logic, sets, relations.",
            syllabus="logic, sets, relations",
            outcomes=["Apply logic, sets and relations."],
            prereq_status="confirmed_none",
        )
        lab.rule("S4-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        m = lab.metrics()
        assert m["metrics"]["verified_earned_credits"]["value"] == 4.0
        assert m["supporting"]["earned_credits_on_unverified_records"] == 4.0
        # Unverified source pair must not be evidence_supported.
        p_b = lab.pair(a, "CS102", "CS102")
        assert p_b is not None
        assert p_b.pair_status == "insufficient_evidence"
        assert "unverified" in (p_b.insufficient_reason or "").lower()
        # Verified + pass source pair is evidence_supported.
        assert lab.pair(a, "CS101", "CS101").pair_status == "evidence_supported"
        # No evidence fabricated for CS103.
        assert c_rec["record"].evidence is None


# ---------------------------------------------------------------------------
# Scenario 5 — failed courses  (DEFECT D1 / D2)
# ---------------------------------------------------------------------------

class TestScenario5FailedCourses:
    def _build(self, env):
        lab = Lab(env, "S5-Failed")
        s = lab.add_course(
            "source", "CS202", "Database Systems", year=2023,
            verified=True, grade="F",
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="F", credit_earned=0)
        lab.add_course(
            "target", "CS202", "Database Systems", year=2026,
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.rule("S5-COMP", "compulsory_courses", {"compulsory_course_codes": ["CS202"]},
                 mandatory=True)
        lab.rule("S5-EVID", "evidence_required", {}, mandatory=True)
        return lab

    def test_failed_course_does_not_satisfy_compulsory_policy(self, env):
        # DEFECT D1: a failed course must not count as a completed compulsory
        # requirement. Expected: policy not_eligible.
        lab = self._build(env)
        a = lab.run()
        assert a.policy_status == "not_eligible", (
            "DEFECT D1: failed course counted as completed prior learning; "
            f"policy_status={a.policy_status}, rule={lab.rule_status(a, 'S5-COMP')}"
        )

    def test_failed_course_is_not_a_potential_equivalence(self, env):
        # DEFECT D2: failed prior learning must not produce an
        # evidence_supported / potential-equivalence pair.
        lab = self._build(env)
        a = lab.run()
        p = lab.pair(a, "CS202", "CS202")
        assert p is not None
        assert p.pair_status != "evidence_supported", (
            f"DEFECT D2: failed source produced pair_status={p.pair_status}"
        )

    def test_failed_course_is_excluded_from_earned_credits(self, env):
        # This behaviour is CORRECT and must keep working.
        lab = self._build(env)
        lab.run()
        m = lab.metrics()
        assert m["metrics"]["verified_earned_credits"]["value"] == 0.0
        assert m["supporting"]["evidence_coverage"]["records_with_pass_evidence"] == 0


# ---------------------------------------------------------------------------
# Scenario 6 — one-to-many and many-to-one mappings
# ---------------------------------------------------------------------------

class TestScenario6MultiplicityMappings:
    def test_many_to_one_and_one_to_many_conflicts_are_reported(self, env):
        lab = Lab(env, "S6-Multiplicity")
        s1 = lab.add_course(
            "source", "MA101", "Engineering Mathematics I", year=2023,
            verified=True, grade="A",
            description="Algebra, calculus, and differential equations.",
            syllabus="algebra, calculus, differential equations",
            outcomes=["Solve algebra and calculus problems."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s1, letter_grade="A", credit_earned=4)
        s2 = lab.add_course(
            "source", "MA102", "Engineering Mathematics II", year=2023,
            verified=True, grade="A",
            description="Linear algebra, probability, and statistics.",
            syllabus="linear algebra, probability, statistics",
            outcomes=["Apply linear algebra and probability."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s2, letter_grade="A", credit_earned=4)
        t1 = lab.add_course(
            "target", "MA100", "Engineering Mathematics", year=2026,
            description="Algebra, calculus, linear algebra, probability and statistics.",
            syllabus="algebra, calculus, linear algebra, probability, statistics",
            outcomes=["Solve algebra and calculus problems.",
                      "Apply linear algebra and probability."],
            prereq_status="confirmed_none",
        )
        lab.mapping(s1, t1)
        lab.mapping(s2, t1)
        # One-to-many: one source mapped to two targets.
        s3 = lab.add_course(
            "source", "CS110", "Computer Fundamentals", year=2023,
            verified=True, grade="A",
            description="Computers, number systems, basics of programming.",
            syllabus="computers, number systems, programming basics",
            outcomes=["Explain computers, number systems and programming basics."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s3, letter_grade="A", credit_earned=4)
        t2 = lab.add_course(
            "target", "CS111", "Programming Basics", year=2026,
            description="Computers, number systems, basics of programming.",
            syllabus="computers, number systems, programming basics",
            outcomes=["Explain computers, number systems and programming basics."],
            prereq_status="confirmed_none",
        )
        t3 = lab.add_course(
            "target", "CS112", "Computer Hardware", year=2026,
            description="Computers, number systems, basics of programming.",
            syllabus="computers, number systems, programming basics",
            outcomes=["Explain computers, number systems and programming basics."],
            prereq_status="confirmed_none",
        )
        lab.mapping(s3, t2)
        lab.mapping(s3, t3)
        lab.rule("S6-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        summary = _summary(a)
        assert len(summary["conflicts"]["many_to_one_targets"]) == 1
        assert summary["conflicts"]["many_to_one_targets"][0]["target_code"] == "MA100"
        assert sorted(summary["conflicts"]["many_to_one_targets"][0]["source_codes"]) == ["MA101", "MA102"]
        assert len(summary["conflicts"]["one_to_many_sources"]) == 1
        assert summary["conflicts"]["one_to_many_sources"][0]["source_code"] == "CS110"
        # Every conflicting pair stays faculty-review-only.
        for p in a.pairs:
            assert p.auto_approved is False and p.requires_faculty_review is True


# ---------------------------------------------------------------------------
# Scenario 7 — attempted credit double-counting
# ---------------------------------------------------------------------------

class TestScenario7CreditDoubleCounting:
    def test_target_claimed_twice_counts_once(self, env):
        lab = Lab(env, "S7-DoubleCount")
        s1 = lab.add_course(
            "source", "MATH101", "Linear Algebra", year=2023, verified=True, grade="A",
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s1, letter_grade="A", credit_earned=4)
        s2 = lab.add_course(
            "source", "MATH102", "Affine Algebra", year=2023, verified=True, grade="A",
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s2, letter_grade="A", credit_earned=4)
        t = lab.add_course(
            "target", "MATH201", "Algebra for Engineers", year=2026,
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        lab.mapping(s1, t)
        lab.mapping(s2, t)
        lab.rule("S7-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        # Both source pairs are evidence_supported.
        assert lab.pair(a, "MATH101", "MATH201").pair_status == "evidence_supported"
        assert lab.pair(a, "MATH102", "MATH201").pair_status == "evidence_supported"
        m = lab.metrics()
        # The TARGET course may only be counted once (4 credits, not 8).
        assert m["metrics"]["potential_transferable_credits"]["value"] == 4.0
        assert m["supporting"]["potential_target_records"] == [t["record"].id]
        summary = _summary(a)
        # The target is claimed by two sources: it must be flagged as a
        # possible duplicate, and its credits must be counted once only.
        assert summary["counts"]["possible_duplicate_conflicts"] == 1
        assert summary["counts"]["many_to_one_target_conflicts"] == 1
        conflict = summary["conflicts"]["many_to_one_targets"][0]
        assert conflict["target_code"] == "MATH201"
        assert sorted(conflict["source_codes"]) == ["MATH101", "MATH102"]
        # The covered target is NOT reported as an uncovered requirement.
        assert summary["counts"]["uncovered_target_requirements"] == 0

    def test_restructuring_target_credits_counted_once(self, env):
        lab = Lab(env, "S7-Restructure")
        th = lab.add_course(
            "source", "PHY201", "Applied Physics", year=2023, verified=True, grade="A",
            kind="theory", lecture_hours=3, credits=3.0, workload=90,
            description="Applied physics: mechanics and thermodynamics.",
            syllabus="mechanics, thermodynamics",
            outcomes=["Apply mechanics and thermodynamics."],
            prereq_status="confirmed_none",
        )
        lab.evidence(th, letter_grade="A", credit_earned=3)
        la = lab.add_course(
            "source", "PHY201L", "Applied Physics Lab", year=2023, verified=True, grade="A",
            kind="lab", lab_hours=3, credits=1.5, workload=45,
            description="Applied physics laboratory experiments.",
            syllabus="physics laboratory experiments",
            outcomes=["Perform physics laboratory experiments."],
            prereq_status="confirmed_none",
        )
        lab.evidence(la, letter_grade="A", credit_earned=1.5)
        lab.add_course(
            "target", "PHY201", "Applied Physics Integrated", year=2026,
            kind="theory", lecture_hours=2, lab_hours=2, credits=4.5, workload=120,
            description="Applied physics: mechanics, thermodynamics and laboratory.",
            syllabus="mechanics, thermodynamics, laboratory",
            outcomes=["Apply mechanics and thermodynamics.",
                      "Perform physics laboratory experiments."],
            prereq_status="confirmed_none",
        )
        lab.rule("S7B-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        summary = _summary(a)
        # The previous theory+lab group is detected as structural evidence.
        assert summary["counts"]["restructuring_candidates"] == 2
        assert summary["counts"]["restructuring_many_to_one_conflicts"] == 1
        conflict = summary["conflicts"]["many_to_one_targets"][0]
        assert conflict["target_code"] == "PHY201"
        assert sorted(conflict["source_codes"]) == ["PHY201", "PHY201L"]
        # The combined target's credits are counted ONCE (4.5), never twice.
        m = lab.metrics()
        assert m["metrics"]["potential_transferable_credits"]["value"] == 4.5
        assert m["metrics"]["target_requirement_credits"]["value"] == 4.5
        # Nothing is auto-approved: a restructuring candidate is never a credit.
        for p in a.pairs:
            assert p.auto_approved is False and p.requires_faculty_review is True

    def test_restructuring_without_outcomes_keeps_target_in_d2_counted_once(self, env):
        # Same structural relationship, but without learning-outcome evidence:
        # the target must stay uncovered, appear in section D2, and its credits
        # must be counted once (4.5), not once per previous course (9.0).
        lab = Lab(env, "S7-RestructureD2")
        th = lab.add_course(
            "source", "PHY201", "Applied Physics", year=2023, verified=True, grade="A",
            kind="theory", lecture_hours=3, credits=3.0, workload=90,
            description="Applied physics: mechanics and thermodynamics.",
            syllabus="mechanics, thermodynamics", outcomes=None,
            prereq_status="confirmed_none",
        )
        lab.evidence(th, letter_grade="A", credit_earned=3)
        la = lab.add_course(
            "source", "PHY201L", "Applied Physics Lab", year=2023, verified=True, grade="A",
            kind="lab", lab_hours=3, credits=1.5, workload=45,
            description="Applied physics laboratory experiments.",
            syllabus="physics laboratory experiments", outcomes=None,
            prereq_status="confirmed_none",
        )
        lab.evidence(la, letter_grade="A", credit_earned=1.5)
        lab.add_course(
            "target", "PHY201", "Applied Physics Integrated", year=2026,
            kind="theory", lecture_hours=2, lab_hours=2, credits=4.5, workload=120,
            description="Applied physics: mechanics, thermodynamics and laboratory.",
            syllabus="mechanics, thermodynamics, laboratory", outcomes=None,
            prereq_status="confirmed_none",
        )
        lab.rule("S7C-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        summary = _summary(a)
        assert summary["counts"]["target_requirements_with_restructuring_evidence"] == 1
        assert summary["counts"]["d2_target_credits_counted_once"] == 4.5
        assert summary["counts"]["uncovered_target_requirements"] == 1
        for row in summary["target_requirements_d2"]:
            assert row["code"] == "PHY201"
            assert row["covered"] is False and row["approved"] is False
            assert row["candidate_kind"] == "restructuring"
            assert row["candidate_count"] == 2


# ---------------------------------------------------------------------------
# Scenario 8 — prerequisite unknown vs confirmed none
# ---------------------------------------------------------------------------

class TestScenario8PrerequisiteStates:
    def test_prerequisite_status_derivation(self):
        # Ambiguous placeholder must never become "confirmed none".
        assert derive_prerequisite_status("N/A") == "unknown"
        assert derive_prerequisite_status("no prerequisites") == "confirmed_none"
        assert derive_prerequisite_status("CS101, CS102") == "listed"
        assert derive_prerequisite_status(None) == "unknown"

    def test_unknown_prerequisite_blocks_eq5(self, env):
        lab = Lab(env, "S8-Prereq")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="unknown",
        )
        lab.rule("S8-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        p = lab.pair(a, "CS101", "CS101")
        assert p is not None
        eq5 = json.loads(p.equivalence_json)["equation5"]
        assert eq5["status"] == "incomplete"
        assert "S_pre" in eq5["inputs"]["missing_components"]
        assert p.pair_status == "insufficient_evidence"
        assert p.auto_approved is False

    def test_confirmed_none_prerequisite_is_scored(self, env):
        lab = Lab(env, "S8-Prereq2")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.rule("S8B-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        p = lab.pair(a, "CS101", "CS101")
        eq5 = json.loads(p.equivalence_json)["equation5"]
        assert eq5["status"] == "ok"
        assert eq5["inputs"]["missing_components"] == []


# ---------------------------------------------------------------------------
# Scenario 9 — incomplete syllabus data
# ---------------------------------------------------------------------------

class TestScenario9IncompleteSyllabus:
    def test_title_only_pair_never_fabricates_a_candidate(self, env):
        lab = Lab(env, "S9-Incomplete")
        lab.add_course("source", "PHY301", "Advanced Thermodynamics", year=2023,
                       verified=True, grade="A", prereq_status="confirmed_none")
        lab.add_course("target", "PHY302", "Thermodynamics", year=2026,
                       prereq_status="confirmed_none")
        lab.rule("S9-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        # No course text and no outcome evidence -> no candidate, no Eq.5 score.
        assert a.pairs == []
        assert a.recommendation_category == "insufficient_evidence"
        assert a.equivalence_json is None
        # The pair is still recorded as an exclusion/hypothesis, never a score.
        assert a.exclusions or a.pairs == []

    def test_missing_outcomes_blocks_eq5(self, env):
        lab = Lab(env, "S9-Partial")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus=None, outcomes=None, prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus=None, outcomes=None,
            prereq_status="confirmed_none",
        )
        lab.rule("S9B-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        # Same code -> candidate, but no outcomes -> Eq.3/Eq.5 unqualified.
        p = lab.pair(a, "CS101", "CS101")
        assert p is not None
        assert p.eq5_score is None
        assert p.pair_status == "insufficient_evidence"
        assert p.auto_approved is False


# ---------------------------------------------------------------------------
# Scenario 10 — zero-credit and audit courses
# ---------------------------------------------------------------------------

class TestScenario10ZeroCreditAudit:
    def test_audit_and_gpc_never_add_credits(self, env):
        lab = Lab(env, "S10-Audit")
        audit = lab.add_course(
            "source", "AUD101", "Yoga and Wellness", year=2023,
            credits=0.0, workload=45.0, kind="audit", is_audit=True,
            verified=True, grade="A", prereq_status="confirmed_none",
        )
        lab.evidence(audit, letter_grade="A", credit_earned=0)
        gpc = lab.add_course(
            "source", "GPC101", "Ethics and Values", year=2023,
            credits=0.0, workload=30.0, kind="gpc", verified=True, grade="A",
            prereq_status="confirmed_none",
        )
        lab.evidence(gpc, letter_grade="A", credit_earned=0)
        unclassified = lab.add_course(
            "source", "ZC101", "Seminar Attendance", year=2023,
            credits=0.0, workload=20.0, kind="theory", verified=True, grade="A",
            prereq_status="confirmed_none",
        )
        lab.evidence(unclassified, letter_grade="A", credit_earned=0)
        lab.add_course(
            "target", "AUD101", "Yoga and Wellness", year=2026,
            credits=0.0, workload=45.0, kind="audit", is_audit=True,
            prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            credits=4.0, workload=120.0, prereq_status="confirmed_none",
        )
        lab.rule("S10-EVID", "evidence_required", {}, mandatory=True)
        lab.run()
        m = lab.metrics()
        mets = m["metrics"]
        # Zero-credit courses never contribute earned or requirement credits.
        assert mets["verified_earned_credits"]["value"] == 0.0
        assert mets["source_curriculum_credits"]["value"] == 0.0
        assert mets["target_requirement_credits"]["value"] == 4.0
        assert mets["zero_credit_audit_requirements"]["value"] == 1
        assert m["counts"]["source_zero_credit_audit"] == 1
        assert m["counts"]["source_gpc"] == 1
        assert m["counts"]["classification_review_records"] == 1
        # Classification is correct and workload is not treated as credit.
        for code, expected in (("AUD101", ZERO_CREDIT_AUDIT), ("GPC101", GPC),
                               ("ZC101", UNCLASSIFIED_ZERO_CREDIT)):
            rec = lab.courses[f"source:{code}:2023"]["record"]
            info = classify_record(env["db"], rec)
            assert info["category"] == expected
            assert info["credits"] == 0.0
        audit_info = classify_record(env["db"], lab.courses["source:AUD101:2023"]["record"])
        assert audit_info["workload_hours"] == 45.0
        assert any("workload is not credit" in n.lower() for n in audit_info["notes"])


# ---------------------------------------------------------------------------
# Cross-module consistency and authorization
# ---------------------------------------------------------------------------

class TestCrossModuleConsistency:
    def test_no_pair_is_ever_auto_approved(self, env):
        lab = Lab(env, "X-NoAutoApprove")
        for i, code in enumerate(("CS101", "CS102", "CS103")):
            s = lab.add_course(
                "source", code, f"Course {code}", year=2023, verified=True, grade="A",
                description=f"Course {code} content.", syllabus=f"course {code}",
                outcomes=[f"Apply course {code}."], prereq_status="confirmed_none",
            )
            lab.evidence(s, letter_grade="A", credit_earned=4)
            lab.add_course(
                "target", code, f"Course {code}", year=2026,
                description=f"Course {code} content.", syllabus=f"course {code}",
                outcomes=[f"Apply course {code}."], prereq_status="confirmed_none",
            )
        lab.rule("X-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        assert a.pairs
        for p in a.pairs:
            assert p.requires_faculty_review is True
            assert p.auto_approved is False
        assert a.status == "awaiting_review"
        summary = _summary(a)
        assert summary["counts"]["faculty_review_pending_pairs"] == len(a.pairs)

    def test_recommendation_score_is_not_an_approval(self, env):
        lab = Lab(env, "X-ScoreNotApproval")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.rule("X-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        p = lab.pair(a, "CS101", "CS101")
        assert p.eq5_score is not None and p.eq5_score >= 0.8
        # A high score may label the band, but it never approves.
        assert p.recommendation_category in (
            "equivalent_review_required", "partial_recognition_bridge", "not_equivalent"
        )
        assert "faculty" in (p.recommendation_rationale or "").lower()
        payload = case_report_payload(env["db"], lab.case)
        assert "not an official credit-transfer approval" in payload["disclaimer"].lower()
        pdf_bytes = report_pdf_bytes(payload)
        assert pdf_bytes[:5] == b"%PDF-"
        import fitz

        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            pdf_text = "\n".join(page.get_text() for page in doc)
        assert "FINAL INSTITUTIONAL DECISION" in pdf_text
        assert "not an official credit-transfer approval" in pdf_text.lower()

    def test_source_and_target_credit_accounting_are_separate(self, env, established_grading_scale):
        lab = Lab(env, "X-CreditSeparation")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            credits=4, workload=120, verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            credits=4, workload=120,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.rule("X-EVID", "evidence_required", {}, mandatory=True)
        lab.run()
        m = lab.metrics()
        assert m["metrics"]["source_curriculum_credits"]["value"] == 4.0
        assert m["metrics"]["verified_earned_credits"]["value"] == 4.0
        assert m["metrics"]["target_requirement_credits"]["value"] == 4.0
        # Target credits are never added to earned credits.
        assert m["metrics"]["verified_earned_credits"]["value"] != (
            m["metrics"]["source_curriculum_credits"]["value"]
            + m["metrics"]["target_requirement_credits"]["value"]
        )


# ---------------------------------------------------------------------------
# Confirmed-defect reproductions
# ---------------------------------------------------------------------------

class TestDefectReproductions:
    def test_D3_max_transfer_credits_uses_one_course(self, env):
        # DEFECT D3: the max-transfer-credits rule compares the FIRST source
        # course's credits, not the student's total source credits.
        lab = Lab(env, "D3-MaxCredits")
        for i in range(7):
            e = lab.add_course(
                "source", f"CS{100+i}", f"Course {i}", year=2023,
                credits=4, workload=120, verified=True, grade="A",
                description=f"Course {i} content.", syllabus=f"course {i}",
                outcomes=[f"Apply course {i}."], prereq_status="confirmed_none",
            )
            lab.evidence(e, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS301", "Target Course", year=2026,
            description="Target course content.", syllabus="target",
            outcomes=["Apply target."], prereq_status="confirmed_none",
        )
        lab.rule("D3-MAX", "max_transfer_credits", {"max_credits": 24}, mandatory=False)
        a = lab.run()
        rule = lab.rule_status(a, "D3-MAX")
        # Expected: 28 source credits > 24 -> review.
        assert rule["status"] == "review", (
            f"DEFECT D3: max_transfer_credits compared a single course "
            f"(status={rule['status']}, explanation={rule['explanation']})"
        )

    def test_D5_free_text_summary_bypasses_evidence_policy(self, env):
        # DEFECT D5: a free-text verified_records_summary satisfies the
        # mandatory evidence_required rule without any verified record.
        lab = Lab(env, "D5-FreeText")
        lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=False, grade="A", description="Programming fundamentals.",
            syllabus="programming fundamentals", prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals.", syllabus="programming fundamentals",
            prereq_status="confirmed_none",
        )
        lab.case.verified_records_summary = "Student reports completing the course."
        env["db"].commit()
        lab.rule("D5-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        assert a.policy_status == "not_eligible", (
            "DEFECT D5: free-text summary satisfied evidence_required; "
            f"policy_status={a.policy_status}"
        )

    def test_D6_insufficient_assessment_demonstrates_proficiency(self, env):
        # DEFECT D6: an assessment whose validation_outcome is 'insufficient'
        # still supplies demonstrated proficiency, erasing the gap.
        lab = Lab(env, "D6-Inspection")
        s = lab.add_course(
            "source", "CS201", "Data Structures", year=2023, verified=True, grade="A",
            description="Data structures: arrays, linked lists, stacks, queues.",
            syllabus="arrays, linked lists, stacks, queues",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        t = lab.add_course(
            "target", "CS201", "Data Structures", year=2026,
            description="Data structures: arrays, linked lists, stacks, queues.",
            syllabus="arrays, linked lists, stacks, queues",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        comp = lab.competency("P3-D6-COMP", "Data Structures")
        lab.requirement(t, comp, required_level=3, criticality=5, urgency=5)
        lab.assessment(comp, proficiency=4, outcome="insufficient")
        lab.rule("D6-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        gap = next(g for g in a.case.competency_gaps if g.analysis_id == a.id)
        assert gap.gap_status != "no_gap_assessed", (
            "DEFECT D6: insufficient assessment produced "
            f"gap_status={gap.gap_status}"
        )

    def test_D11_target_requirement_credits_label_vs_value(self, env):
        # D11 (conceptual correction, documented in the remediation report):
        # four quantities must stay distinguishable and never be conflated —
        #   total target requirements / potentially covered / approved / still required.
        # target_requirement_credits is the TOTAL (its old label claimed
        # "still to be completed" while summing everything); the remaining
        # amount is reported separately as target_credits_still_required.
        lab = Lab(env, "D11-TargetCredits")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS301", "Distributed Systems", year=2026,
            description="Distributed systems: consensus, replication.",
            syllabus="consensus, replication",
            outcomes=["Explain consensus and replication."],
            prereq_status="confirmed_none",
        )
        lab.rule("D11-EVID", "evidence_required", {}, mandatory=True)
        lab_a = lab.run()
        _adjudicate_all(env, lab_a)  # explicit review qualifies Eq. 3/Eq. 5
        m = lab.metrics()
        mets = m["metrics"]
        # Total target curriculum requirements: CS101 + CS301 = 8.0.
        assert mets["target_requirement_credits"]["value"] == 8.0
        # Potentially covered by an evidence-supported candidate: CS101 = 4.0.
        assert mets["potential_transferable_credits"]["value"] == 4.0
        # Nothing approved by faculty yet.
        assert mets["faculty_approved_transferable_credits"]["value"] == 0.0
        # Credits still required: only CS301 (4.0) — covered ≠ approved, and
        # the covered target is subtracted exactly once.
        assert mets["target_credits_still_required"]["value"] == 4.0, (
            "D11: credits still required must exclude evidence-supported "
            f"candidates (value={mets['target_credits_still_required']['value']})"
        )

    def test_D13_reviewer_resolution_leaves_eq5_stale(self, env, client):
        # DEFECT D13: resolving an outcome mapping recomputes coverage but not
        # Eq.5 / the recommendation, leaving a stale score in the analysis.
        lab = Lab(env, "D13-StaleEq5")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=["Describe the history of computing."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=["Write programs using variables, loops and functions."],
            prereq_status="confirmed_none",
        )
        lab.rule("D13-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        p = lab.pair(a, "CS101", "CS101")
        assert p is not None
        # Provenance rule: without any human review the automatic match is a
        # suggestion only — Eq. 3 must refuse with equation3=None.
        before_cov = json.loads(p.coverage_json)
        assert before_cov["status"] == "insufficient_evidence"
        assert before_cov["equation3"] is None
        eq5_before = p.eq5_score
        assert eq5_before is None, "S_lo missing until Eq. 3 qualifies"
        cat_before = p.recommendation_category
        mapping = a.outcome_mappings[0]
        # Real production path: POST /api/analysis/mappings/{id}/resolve.
        r = client.post(
            f"/api/analysis/mappings/{mapping.id}/resolve",
            json={"covered": True, "reviewer_notes": "Synthetic reviewer decision"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["covered_flag"] is True
        env["db"].expire_all()
        a2 = env["db"].get(Analysis, a.id)
        p2 = lab.pair(a2, "CS101", "CS101")
        after_cov = json.loads(p2.coverage_json)
        after = (after_cov.get("equation3") or {}).get("value")
        assert after == 1.0, "single outcome adjudicated covered -> Eq. 3 = 1.0"
        # Expected correct behaviour: Eq.5 and the recommendation are
        # dependent fields and must be recomputed with the new coverage.
        assert p2.eq5_score != eq5_before, (
            "DEFECT D13: Eq.5 was not recomputed after a reviewer decision; "
            f"score stayed {p2.eq5_score}"
        )
        assert p2.recommendation_category is not None
        eq5_after = p2.eq5_score
        cat_after = p2.recommendation_category
        # The same refresh must happen on the coverage-recompute endpoint.
        rc = client.post(f"/api/analysis/{a.id}/recompute-coverage")
        assert rc.status_code == 200, rc.text
        env["db"].expire_all()
        p3 = lab.pair(env["db"].get(Analysis, a.id), "CS101", "CS101")
        assert p3.eq5_score == eq5_after
        assert p3.recommendation_category == cat_after
        # The reviewer decision really moved Eq.5 / the recommendation.
        assert eq5_after != eq5_before or cat_after != cat_before


# ---------------------------------------------------------------------------
# Phase 3.1 regression tests (defect fixes D1, D2, D3, D5, D6, D11, D13)
# ---------------------------------------------------------------------------

class TestPhase31Regressions:
    def test_ungraded_source_never_completes_policy_or_supports_equivalence(self, env):
        # Missing grade evidence: nothing proves completion, so a compulsory
        # requirement stays unmet and the pair can never be evidence-supported.
        lab = Lab(env, "R1-Ungraded")
        lab.add_course(
            "source", "CS202", "Database Systems", year=2023,
            verified=True, grade=None,
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS202", "Database Systems", year=2026,
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.rule("R1-COMP", "compulsory_courses", {"compulsory_course_codes": ["CS202"]},
                 mandatory=True)
        lab.rule("R1-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        assert a.policy_status == "not_eligible", _policy(a)
        p = lab.pair(a, "CS202", "CS202")
        assert p is not None
        assert p.pair_status == "insufficient_evidence"
        m = lab.metrics()
        assert m["metrics"]["potential_transferable_credits"]["value"] == 0.0

    def test_failed_source_contributes_no_potential_credits_beside_passed_source(self, env, established_grading_scale):
        # One failed source + one passed source in the same case: only the
        # passed one may become a potential equivalence / transferable credit.
        lab = Lab(env, "R2-Mixed")
        f = lab.add_course(
            "source", "CS202", "Database Systems", year=2023,
            verified=True, grade="F",
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.evidence(f, letter_grade="F", credit_earned=0)
        ok = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(ok, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS202", "Database Systems", year=2026,
            description="Database systems: ER models, normalization, SQL.",
            syllabus="ER models, normalization, SQL",
            outcomes=["Design normalized relational schemas."],
            prereq_status="confirmed_none",
        )
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.rule("R2-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        assert lab.pair(a, "CS202", "CS202").pair_status == "insufficient_evidence"
        assert lab.pair(a, "CS101", "CS101").pair_status == "evidence_supported"
        m = lab.metrics()
        mets = m["metrics"]
        # Only the passed CS101 target (4.0) is potentially transferable.
        assert mets["potential_transferable_credits"]["value"] == 4.0
        # Total 8.0 - potential 4.0 = 4.0 still required (failed source's
        # target requirement is NOT covered by anything).
        assert mets["target_requirement_credits"]["value"] == 8.0
        assert mets["target_credits_still_required"]["value"] == 4.0
        assert mets["verified_earned_credits"]["value"] == 4.0

    def test_duplicate_target_claimed_twice_is_subtracted_once_from_still_required(self, env):
        # Two sources claim one target: the target's credits are subtracted
        # from "still required" exactly once, never twice.
        lab = Lab(env, "R3-DupTarget")
        s1 = lab.add_course(
            "source", "MATH101", "Linear Algebra", year=2023, verified=True, grade="A",
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s1, letter_grade="A", credit_earned=4)
        s2 = lab.add_course(
            "source", "MATH102", "Affine Algebra", year=2023, verified=True, grade="A",
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s2, letter_grade="A", credit_earned=4)
        t = lab.add_course(
            "target", "MATH201", "Algebra for Engineers", year=2026,
            description="Linear algebra: vectors, matrices, eigenvalues.",
            syllabus="vectors, matrices, eigenvalues",
            outcomes=["Solve linear systems and compute eigenvalues."],
            prereq_status="confirmed_none",
        )
        u = lab.add_course(
            "target", "CS301", "Distributed Systems", year=2026,
            description="Distributed systems: consensus, replication.",
            syllabus="consensus, replication",
            outcomes=["Explain consensus and replication."],
            prereq_status="confirmed_none",
        )
        lab.mapping(s1, t)
        lab.mapping(s2, t)
        lab.rule("R3-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        _adjudicate_all(env, a)
        m = lab.metrics()
        mets = m["metrics"]
        assert mets["target_requirement_credits"]["value"] == 8.0
        assert mets["potential_transferable_credits"]["value"] == 4.0
        # 8 - 4 (target counted once) = 4, not 8 - 8 = 0.
        assert mets["target_credits_still_required"]["value"] == 4.0

    def test_unvalidated_assessments_never_erase_a_recovery_gap(self, env):
        # D6: pending / insufficient assessments supply no demonstrated level,
        # so the gap survives and a recovery plan is still produced.
        lab = Lab(env, "R4-Unvalidated")
        s = lab.add_course(
            "source", "CS201", "Data Structures", year=2023, verified=True, grade="A",
            description="Data structures: arrays, linked lists, stacks, queues.",
            syllabus="arrays, linked lists, stacks, queues",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        t = lab.add_course(
            "target", "CS201", "Data Structures", year=2026,
            description="Data structures: arrays, linked lists, stacks, queues.",
            syllabus="arrays, linked lists, stacks, queues",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        comp = lab.competency("P3-R4-COMP", "Data Structures")
        lab.requirement(t, comp, required_level=3, criticality=5, urgency=5)
        lab.assessment(comp, proficiency=4, outcome="insufficient")
        lab.rule("R4-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        gap = next(g for g in a.case.competency_gaps if g.analysis_id == a.id)
        assert gap.gap_status in (
            "unassessed", "potential_gap", "insufficient_evidence"
        ), gap.gap_status
        assert gap.demonstrated_level is None
        plan = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        assert plan.items

    def test_policy_evaluate_endpoint_shares_the_fixed_context(self, env, client):
        # The /api/policies/evaluate preview must use the same predicate as
        # the analysis pipeline: free text never satisfies evidence_required,
        # and max_transfer_credits compares the aggregate, not one course.
        lab = Lab(env, "R5-Endpoint")
        for i in range(7):
            lab.add_course(
                "source", f"CS{100+i}", f"Course {i}", year=2023,
                credits=4, workload=120, verified=False, grade="A",
                description=f"Course {i} content.", syllabus=f"course {i}",
                outcomes=[f"Apply course {i}."], prereq_status="confirmed_none",
            )
        lab.add_course(
            "target", "CS301", "Target Course", year=2026,
            description="Target course content.", syllabus="target",
            outcomes=["Apply target."], prereq_status="confirmed_none",
        )
        lab.case.verified_records_summary = "Student reports completing everything."
        env["db"].commit()
        lab.rule("R5-EVID", "evidence_required", {}, mandatory=True)
        lab.rule("R5-MAX", "max_transfer_credits", {"max_credits": 24}, mandatory=False)
        r = client.post(f"/api/policies/evaluate/{lab.case.id}")
        assert r.status_code == 200, r.text
        results = {row["rule_type"]: row for row in r.json()["results"]}
        assert results["evidence_required"]["status"] == "fail"
        # 7 x 4 = 28 aggregate source credits > 24 limit -> review.
        assert results["max_transfer_credits"]["status"] == "review"

    def test_reviewer_flip_recomputes_eq5_in_both_directions(self, env, client):
        # D13: any reviewer change (covered or not) rescores Eq.5 — in both
        # directions — and the analysis headline follows the pair.
        lab = Lab(env, "R6-ReviewerFlip")
        OUT_SAME = "Write programs using variables, loops and functions."
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT_SAME], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT_SAME], prereq_status="confirmed_none",
        )
        lab.rule("R6-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        p = lab.pair(a, "CS101", "CS101")
        eq5_auto = p.eq5_score
        mapping = a.outcome_mappings[0]
        r1 = client.post(
            f"/api/analysis/mappings/{mapping.id}/resolve",
            json={"covered": False, "reviewer_notes": "reviewer: not covered"},
        )
        assert r1.status_code == 200, r1.text
        env["db"].expire_all()
        p1 = lab.pair(env["db"].get(Analysis, a.id), "CS101", "CS101")
        # Snapshot as plain values: expire_all() would otherwise re-load the
        # ORM object after the next request and mask the change.
        eq5_false = p1.eq5_score
        assert eq5_false != eq5_auto, "Eq.5 did not follow covered=False"
        r2 = client.post(
            f"/api/analysis/mappings/{mapping.id}/resolve",
            json={"covered": True, "reviewer_notes": "reviewer: covered"},
        )
        assert r2.status_code == 200, r2.text
        env["db"].expire_all()
        a2 = env["db"].get(Analysis, a.id)
        p2 = lab.pair(a2, "CS101", "CS101")
        assert p2.eq5_score != eq5_false, "Eq.5 did not follow covered=True"
        # Headline analysis fields track the pair.
        assert a2.recommendation_category == p2.recommendation_category
        assert a2.recommendation_rationale == p2.recommendation_rationale


# ---------------------------------------------------------------------------
# Observations (design limitations, documented not asserted as defects)
# ---------------------------------------------------------------------------

class TestObservations:
    def test_O1_min_grade_uses_first_source_record_only(self, env):
        # Phase 4 (§3D): min_grade aggregation semantics are NOT established
        # (which grade(s) the minimum applies to is ambiguous), so the rule
        # is insufficiently specified — it must never pass/fail a case from
        # the first record's grade. Former first-record behaviour retired.
        lab = Lab(env, "O1-MinGrade")
        first = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="F", description="Programming fundamentals.",
            syllabus="programming fundamentals", prereq_status="confirmed_none",
        )
        lab.evidence(first, letter_grade="F", credit_earned=0)
        second = lab.add_course(
            "source", "CS102", "Discrete Mathematics", year=2023,
            verified=True, grade="O", description="Discrete mathematics.",
            syllabus="discrete mathematics", prereq_status="confirmed_none",
        )
        lab.evidence(second, letter_grade="O", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals.", syllabus="programming fundamentals",
            prereq_status="confirmed_none",
        )
        lab.rule("O1-GRADE", "min_grade", {"min_grade": "C"}, mandatory=True)
        lab.rule("O1-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        rule = lab.rule_status(a, "O1-GRADE")
        assert rule["status"] == "insufficient_information"
        assert "not established" in rule["explanation"]
        assert a.policy_status == "insufficient_information"

    def test_O2_no_authentication_or_authorization(self, env):
        # OBSERVATION: the API has no authentication/authorization layer.
        # "Authorised reviewer" is represented only by free-text fields.
        from app.main import app
        assert not any(
            "auth" in (m.cls.__name__ or "").lower() for m in app.user_middleware
        )
        # Reviewer identity is free text, not an authenticated principal.
        lab = Lab(env, "O2-Auth")
        comp = lab.competency("P3-O2-COMP", "Data Structures")
        lab.assessment(comp, proficiency=2, reviewer="anyone@nowhere")
        assert lab.case.assessments[0].reviewer == "anyone@nowhere"

    def test_O3_explicit_selection_bypasses_type_gates(self, env):
        # OBSERVATION: an explicit source/target pick is kept as a candidate
        # even when the component types are inappropriate (theory vs lab).
        from app.services.curriculum_matching import generate_candidate_plan
        lab = Lab(env, "O3-Explicit")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            kind="theory", lecture_hours=3, verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        t = lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            kind="lab", lab_hours=3,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            prereq_status="confirmed_none",
        )
        # Without an explicit pick the type gate excludes the pair.
        plain = generate_candidate_plan(env["db"], lab.case)
        assert plain["candidates"] == []
        assert any(
            e["reason"] in ("cross_type_theory_lab", "cross_type_mismatch")
            for e in plain["exclusions"]
        )
        # With an explicit human pick the pair is kept as a candidate.
        plan = generate_candidate_plan(
            env["db"], lab.case,
            explicit_source_record_id=s["record"].id,
            explicit_target_record_id=t["record"].id,
        )
        assert len(plan["candidates"]) == 1
        picked = plan["candidates"][0]
        assert picked["candidate_scores"].get("explicit_selection") is True
        assert picked["signals"]["course_type"]["compatibility"] == "mismatch"

    def test_O4_recovery_plan_generation_is_idempotent(self, env):
        # Phase 7 (§7): generation is deterministic and idempotent for
        # identical valid inputs — the same proposed plan is returned
        # instead of duplicated obligations. (Supersedes the Phase 3
        # observation that every call created a new plan.)
        lab = Lab(env, "O4-Plans")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A", description="Programming fundamentals.",
            syllabus="programming fundamentals", outcomes=[OUT],
            prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        t = lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals.", syllabus="programming fundamentals",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        comp = lab.competency("P3-O4-COMP", "Data Structures")
        lab.requirement(t, comp, required_level=3, criticality=3, urgency=3)
        lab.assessment(comp, proficiency=1, outcome="insufficient")
        lab.rule("O4-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        p1 = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        p2 = generate_recovery_plan(env["db"], lab.case.id, analysis_id=a.id)
        assert p1.id == p2.id
        assert p1.generation_fingerprint
        plans = [p for p in lab.case.recovery_plans if p.analysis_id == a.id]
        assert len(plans) == 1


# ---------------------------------------------------------------------------
# API-level end-to-end path
# ---------------------------------------------------------------------------

class TestApiEndToEnd:
    def test_analysis_run_detail_credits_and_report(self, env, client, established_grading_scale):
        lab = Lab(env, "API-E2E")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=[OUT], prereq_status="confirmed_none",
        )
        lab.rule("API-EVID", "evidence_required", {}, mandatory=True)
        # POST /api/analysis/run
        r = client.post("/api/analysis/run", json={"case_id": lab.case.id})
        assert r.status_code == 201, r.text
        analysis_id = r.json()["id"]
        # GET /api/analysis/{id}/detail
        d = client.get(f"/api/analysis/{analysis_id}/detail")
        assert d.status_code == 200, d.text
        detail = d.json()
        assert detail["analysis"]["status"] == "awaiting_review"
        assert detail["summary"]["counts"]["candidate_pairs"] >= 1
        assert all(
            p["auto_approved"] is False and p["requires_faculty_review"] is True
            for p in detail["pairs"]
        )
        # GET /api/credits/case-metrics
        cm = client.get(f"/api/credits/case-metrics?case_id={lab.case.id}")
        assert cm.status_code == 200, cm.text
        assert cm.json()["metrics"]["verified_earned_credits"]["value"] == 4.0
        # GET /api/reports/case/{id}
        rp = client.get(f"/api/reports/case/{lab.case.id}")
        assert rp.status_code == 200, rp.text
        assert "not an official credit-transfer approval" in rp.json()["disclaimer"].lower()
        # GET /api/reports/case/{id}/pdf and /csv
        pdf = client.get(f"/api/reports/case/{lab.case.id}/pdf")
        assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
        csv = client.get(f"/api/reports/case/{lab.case.id}/csv")
        assert csv.status_code == 200 and b"recommendation_category" in csv.content
        # GET /api/curriculum/student-gaps
        ids = lab.curr_ids()
        sg = client.get(
            f"/api/curriculum/student-gaps?case_id={lab.case.id}"
            f"&source={ids[('source', 2023)]}&target={ids[('target', 2026)]}"
        )
        assert sg.status_code == 200, sg.text
        assert sg.json()["faculty_approval_required"] is True
        assert sg.json()["auto_approved"] is False

    def test_reviewer_resolution_endpoint_is_pair_scoped(self, env, client):
        lab = Lab(env, "API-Resolve")
        s = lab.add_course(
            "source", "CS101", "Programming Fundamentals", year=2023,
            verified=True, grade="A",
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=["Describe the history of computing."],
            prereq_status="confirmed_none",
        )
        lab.evidence(s, letter_grade="A", credit_earned=4)
        lab.add_course(
            "target", "CS101", "Programming Fundamentals", year=2026,
            description="Programming fundamentals: variables, loops, functions.",
            syllabus="variables, loops, functions",
            outcomes=["Write programs using variables, loops and functions."],
            prereq_status="confirmed_none",
        )
        lab.rule("API-R-EVID", "evidence_required", {}, mandatory=True)
        a = lab.run()
        mapping = a.outcome_mappings[0]
        assert mapping.resolved_for_calc is False or mapping.covered_flag is False
        r = client.post(
            f"/api/analysis/mappings/{mapping.id}/resolve",
            json={"covered": True, "reviewer_notes": "Synthetic reviewer override"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["covered_flag"] is True
        assert r.json()["coverage_status"] == "reviewer_covered"
        assert r.json()["reviewer_notes"] == "Synthetic reviewer override"
