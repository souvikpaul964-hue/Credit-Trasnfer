"""Seed illustrative demo data — NOT actual institutional records.

Run: python -m app.seed
Idempotent: skips seeding if cases already exist.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.config import DEFAULT_SETTINGS
from app.database import SessionLocal, init_db
from app.engines.evaluation_engine import make_group_key
from app.models import (
    AcademicRecord,
    Competency,
    CompetencyAssessment,
    CompetencyRequirement,
    Course,
    CourseVersion,
    LearningOutcome,
    PolicyRule,
    RecoveryResource,
    RPLEvidence,
    Setting,
    StudentCase,
)

DEMO_NOTE = "Illustrative demo data — not actual institutional records."


def _cv(course: Course, **kwargs) -> CourseVersion:
    defaults = dict(
        version_label="v1",
        credits=4.0,
        total_workload_hours=120.0,
        lecture_hours=40,
        tutorial_hours=10,
        lab_hours=30,
        practical_project_hours=20,
        independent_learning_hours=20,
    )
    defaults.update(kwargs)
    if "prerequisite_status" not in kwargs:
        from app.engines.equivalence_engine import derive_prerequisite_status

        defaults["prerequisite_status"] = derive_prerequisite_status(
            kwargs.get("prerequisites_text")
        )
    cv = CourseVersion(course=course, **defaults)
    return cv


def _outcome(cv: CourseVersion, code: str, desc: str, bloom: int, weight: float | None = None):
    return LearningOutcome(
        course_version=cv, outcome_code=code, description=desc, bloom_level=bloom, importance_weight=weight
    )


def seed(reset: bool = False) -> None:
    from app import models  # noqa: F401
    from app.database import Base, engine

    init_db()
    db = SessionLocal()
    try:
        if db.query(StudentCase).count() > 0 and not reset:
            print("Seed skipped: data already present.")
            return
        if reset:
            Base.metadata.drop_all(bind=engine)
            Base.metadata.create_all(bind=engine)

        # Settings defaults
        for k, v in DEFAULT_SETTINGS.items():
            db.add(
                Setting(
                    key=k,
                    value_json=json.dumps(v),
                    description="Illustrative unvalidated prototype default",
                    is_illustrative_default=True,
                )
            )

        # Policy rules (illustrative)
        rules = [
            PolicyRule(
                rule_code="MIN-GRADE-C",
                name="Minimum grade C for transfer",
                description="Source course grade must be at least C.",
                institution="National Flexible University",
                programme="B.Tech",
                rule_type="min_grade",
                config_json=json.dumps({"min_grade": "C"}),
                is_illustrative_demo=True,
                source_reference="Illustrative institutional setting — verify official policy.",
            ),
            PolicyRule(
                rule_code="MAX-TRANSFER-24",
                name="Max 24 transferable credits per programme",
                rule_type="max_transfer_credits",
                institution="National Flexible University",
                config_json=json.dumps({"max_credits": 24}),
                mandatory=False,
                is_illustrative_demo=True,
            ),
            PolicyRule(
                rule_code="COMP-CS101",
                name="Compulsory CS101 completion",
                rule_type="compulsory_courses",
                institution="National Flexible University",
                programme="B.Tech",
                config_json=json.dumps({"compulsory_course_codes": ["CS101"]}),
                is_illustrative_demo=True,
            ),
            PolicyRule(
                rule_code="EVID-VERIFIED",
                name="Verified records required",
                rule_type="evidence_required",
                institution="National Flexible University",
                config_json=json.dumps({}),
                is_illustrative_demo=True,
            ),
            PolicyRule(
                rule_code="PRE-REQ-CODED",
                name="Coded prerequisites satisfied",
                rule_type="prerequisite",
                mandatory=True,
                institution="National Flexible University",
                config_json=json.dumps({}),  # uses record prerequisites_text
                is_illustrative_demo=True,
            ),
            PolicyRule(
                rule_code="AGE-10Y",
                name="Course age validity 10 years",
                rule_type="course_age",
                mandatory=False,
                institution="National Flexible University",
                config_json=json.dumps({"max_age_years": 10}),
                is_illustrative_demo=True,
            ),
        ]
        db.add_all(rules)

        # Courses @ Vidya Institute of Technology (source, fictional)
        def course(code, title, inst, prog="B.Tech CSE"):
            return Course(course_code=code, title=title, institution=inst, programme=prog, is_illustrative_demo=True)

        src_inst = "Vidya Institute of Technology (fictional)"
        tgt_inst = "National Flexible University (fictional)"
        # Policy rules scoped to the fictional institutions used by demo cases
        for rule in rules:
            if rule.institution == "National Flexible University":
                rule.institution = tgt_inst
            elif rule.institution == src_inst:
                rule.institution = src_inst

        # --- DS course versions ---
        c_ds_src = course("CS201", "Data Structures", src_inst)
        v_ds_src = _cv(
            c_ds_src,
            version_label="2019",
            curriculum_version="VIT-2019",
            credits=4,
            total_workload_hours=120,
            grade="A",
            completion_date="2019-06-01",
            description="Lists, stacks, queues, trees, basic sorting and searching.",
            syllabus_text="arrays,linked lists,stacks,queues,trees,insertion sort,searching",
            objectives_text="Implement classic linear and tree structures; analyse basic sorting.",
            prerequisites_text="CS101",
            practical_components="3 laboratory sessions on lists and trees",
            assessment_description="40% internal, 60% end semester",
        )
        v_ds_src.outcomes = [
            _outcome(v_ds_src, "CLO1", "Implement stacks, queues, and linked lists.", 3, None),
            _outcome(v_ds_src, "CLO2", "Construct binary trees and traversals.", 3, None),
            _outcome(v_ds_src, "CLO3", "Apply insertion sort and linear search.", 3, None),
        ]
        c_ds_tgt = course("CS210", "Data Structures and Algorithms", tgt_inst)
        v_ds_tgt = _cv(
            c_ds_tgt,
            version_label="2024",
            curriculum_version="NFU-2024",
            credits=4,
            total_workload_hours=150,
            description="Lists, stacks, queues, trees, graphs, sorting, searching, basic algorithm analysis.",
            syllabus_text="arrays,linked lists,stacks,queues,trees,graphs,sorting,searching,algorithm analysis",
            objectives_text="Implement structures; analyse algorithms; work with graphs.",
            prerequisites_text="CS101",
            practical_components="Lab: trees, graphs, sorting implementations",
            assessment_description="Continuous evaluation + project",
        )
        v_ds_tgt.outcomes = [
            _outcome(v_ds_tgt, "CLO1", "Implement stacks, queues, and linked lists.", 3, 2.0),
            _outcome(v_ds_tgt, "CLO2", "Construct binary trees and traversals.", 3, 1.0),
            _outcome(v_ds_tgt, "CLO3", "Apply sorting and searching algorithms including graph traversal.", 4, 3.0),
        ]

        # --- DBMS ---
        c_db_src = course("CS215", "Database Management Systems", src_inst)
        v_db_src = _cv(
            c_db_src,
            version_label="2018",
            curriculum_version="VIT-2018",
            credits=3,
            total_workload_hours=90,
            grade="B+",
            completion_date="2018-05-01",
            description="ER model, relational algebra, SQL basics, normalisation to 3NF.",
            syllabus_text="ER model,relational algebra,SQL,normalisation,transactions",
            prerequisites_text="CS101",
            practical_components="SQL labs",
        )
        v_db_src.outcomes = [
            _outcome(v_db_src, "CLO1", "Design ER diagrams for simple applications.", 4, None),
            _outcome(v_db_src, "CLO2", "Write SQL queries with joins and aggregation.", 3, None),
        ]
        c_db_tgt = course("CS230", "Advanced Database Systems", tgt_inst)
        v_db_tgt = _cv(
            c_db_tgt,
            version_label="2024",
            curriculum_version="NFU-2024",
            credits=3,
            total_workload_hours=100,
            description="ER model, SQL, normalisation, transactions, indexing, and introduction to distributed databases.",
            syllabus_text="ER model,SQL,normalisation,transactions,indexing,distributed databases",
            prerequisites_text="CS210",
            practical_components="SQL + indexing labs",
        )
        v_db_tgt.outcomes = [
            _outcome(v_db_tgt, "CLO1", "Design ER diagrams for complex applications.", 4, 1.0),
            _outcome(v_db_tgt, "CLO2", "Write advanced SQL and tune indexes.", 4, 2.0),
            _outcome(v_db_tgt, "CLO3", "Explain transaction isolation and distributed storage basics.", 4, 2.0),
        ]

        # --- OS (low overlap case: operating systems vs web tech target) ---
        c_os_src = course("CS220", "Operating Systems", src_inst)
        v_os_src = _cv(
            c_os_src,
            version_label="2017",
            curriculum_version="VIT-2017",
            credits=4,
            total_workload_hours=130,
            grade="B",
            completion_date="2017-06-01",
            description="Processes, threads, scheduling, memory management, file systems.",
            syllabus_text="processes,threads,scheduling,memory management,file systems",
            prerequisites_text="CS101",
            practical_components="Kernel programming labs",
        )
        v_os_src.outcomes = [
            _outcome(v_os_src, "CLO1", "Explain process scheduling algorithms.", 3, None),
            _outcome(v_os_src, "CLO2", "Implement producer-consumer synchronisation.", 3, None),
        ]
        c_web_tgt = course("CS240", "Web Technologies", tgt_inst)
        v_web_tgt = _cv(
            c_web_tgt,
            version_label="2024",
            curriculum_version="NFU-2024",
            credits=3,
            total_workload_hours=90,
            description="HTML, CSS, JavaScript, HTTP, REST APIs, client-server architecture.",
            syllabus_text="HTML,CSS,JavaScript,HTTP,REST,client-server",
            prerequisites_text="CS101",
            practical_components="Front-end project",
        )
        v_web_tgt.outcomes = [
            _outcome(v_web_tgt, "CLO1", "Build responsive pages with HTML/CSS/JS.", 3, 2.0),
            _outcome(v_web_tgt, "CLO2", "Design REST APIs and consume them client-side.", 4, 2.0),
        ]

        # --- DB curriculum evolution pair (old vs new version of same course) ---
        c_prog_src = course("CS250", "Programming in Python", src_inst)
        v_prog_old = _cv(
            c_prog_src,
            version_label="2016",
            curriculum_version="VIT-2016",
            credits=3,
            total_workload_hours=90,
            grade="A",
            completion_date="2016-05-01",
            description="Variables, control flow, functions, lists, dictionaries.",
            syllabus_text="variables,control flow,functions,lists,dictionaries",
            practical_components="Small scripting exercises",
        )
        v_prog_old.outcomes = [
            _outcome(v_prog_old, "CLO1", "Write functions and use core data types.", 3, None),
        ]
        v_prog_new = _cv(
            c_prog_src,
            version_label="2023-update",
            curriculum_version="VIT-2023",
            credits=3,
            total_workload_hours=100,
            description="Variables, control flow, functions, collections, modules, testing, virtual environments.",
            syllabus_text="variables,control flow,functions,collections,modules,testing,venv",
            practical_components="Exercises plus unit-testing lab",
        )
        v_prog_new.outcomes = [
            _outcome(v_prog_new, "CLO1", "Write modular Python with unit tests.", 4, None),
        ]

        db.add_all([c_ds_src, c_ds_tgt, c_db_src, c_db_tgt, c_os_src, c_web_tgt, c_prog_src])
        db.flush()

        # --- Competencies ---
        comps = [
            Competency(code="COMP-DS", name="Data structure implementation", subject_area="CS", is_illustrative_demo=True),
            Competency(code="COMP-ALG", name="Algorithm design and analysis", subject_area="CS", is_illustrative_demo=True),
            Competency(code="COMP-DB", name="Relational database design", subject_area="CS", is_illustrative_demo=True),
            Competency(code="COMP-SQL", name="SQL and query tuning", subject_area="CS", is_illustrative_demo=True),
            Competency(code="COMP-WEB", name="Web development fundamentals", subject_area="CS", is_illustrative_demo=True),
            Competency(code="COMP-PY", name="Python programming practice", subject_area="CS", is_illustrative_demo=True),
        ]
        db.add_all(comps)
        db.flush()
        by_code = {c.code: c for c in comps}

        # Requirements on target versions
        reqs = [
            CompetencyRequirement(competency_id=by_code["COMP-DS"].id, course_version_id=v_ds_tgt.id, outcome_id=v_ds_tgt.outcomes[0].id, required_level=3, criticality=5, urgency=3),
            CompetencyRequirement(competency_id=by_code["COMP-ALG"].id, course_version_id=v_ds_tgt.id, outcome_id=v_ds_tgt.outcomes[2].id, required_level=4, criticality=5, urgency=4),
            CompetencyRequirement(competency_id=by_code["COMP-DB"].id, course_version_id=v_db_tgt.id, outcome_id=v_db_tgt.outcomes[0].id, required_level=3, criticality=4, urgency=3),
            CompetencyRequirement(competency_id=by_code["COMP-SQL"].id, course_version_id=v_db_tgt.id, outcome_id=v_db_tgt.outcomes[1].id, required_level=4, criticality=4, urgency=3),
            CompetencyRequirement(competency_id=by_code["COMP-WEB"].id, course_version_id=v_web_tgt.id, outcome_id=v_web_tgt.outcomes[0].id, required_level=3, criticality=3, urgency=2),
        ]
        db.add_all(reqs)

        # --- Resource catalogue ---
        resources = [
            RecoveryResource(code="BR-DAG", title="Bridge: Graph algorithms module", activity_type="bridge_module", topics="BFS,DFS,shortest paths", competency_codes="COMP-ALG", estimated_hours=12, prerequisites="Trees, basic queues", learning_objective="Traverse and analyse graphs", validation_method="Invigilated quiz + coding task", is_illustrative_demo=True),
            RecoveryResource(code="LAB-GRAPH", title="Graph algorithms lab", activity_type="lab", topics="Implement BFS/DFS", competency_codes="COMP-ALG", estimated_hours=8, learning_objective="Implement graph traversal", validation_method="Lab observation + code review", is_illustrative_demo=True),
            RecoveryResource(code="READ-TRX", title="Reading pack: transactions & isolation", activity_type="reading", topics="ACID, isolation levels", competency_codes="COMP-DB", estimated_hours=6, learning_objective="Explain isolation levels", validation_method="Short written test", is_illustrative_demo=True),
            RecoveryResource(code="PRAC-SQL", title="Advanced SQL practice set", activity_type="programming", topics="window functions, indexes", competency_codes="COMP-SQL", estimated_hours=10, learning_objective="Tune queries with indexes", validation_method="Scored exercise set", is_illustrative_demo=True),
            RecoveryResource(code="BR-WEB", title="Bridge: HTML/CSS/JS essentials", activity_type="bridge_module", topics="semantic HTML, flexbox, DOM", competency_codes="COMP-WEB", estimated_hours=15, learning_objective="Build a responsive page", validation_method="Portfolio page + review", is_illustrative_demo=True),
            RecoveryResource(code="ASS-DS", title="Competency assessment: data structures", activity_type="assessment", topics="implementation test", competency_codes="COMP-DS,COMP-ALG", estimated_hours=3, learning_objective="Demonstrate required proficiency", validation_method="Rubric-based practical exam", is_illustrative_demo=True),
            RecoveryResource(code="REV-GEN", title="Faculty review slot", activity_type="review", topics=" holistic case review", competency_codes="", estimated_hours=1, learning_objective="Human triage of unresolved gaps", validation_method="Reviewer decision", is_illustrative_demo=True),
        ]
        db.add_all(resources)

        # --- Cases ---
        def make_case(code, name, **kw):
            defaults = dict(
                name_or_alias=name,
                previous_institution=src_inst,
                target_institution=tgt_inst,
                programme="B.Tech Computer Science",
                discipline="Computer Science",
                previous_enrollment_start="2016-08",
                previous_enrollment_end="2019-06",
                interruption_months=48,
                source_curriculum_version="VIT-2019",
                target_curriculum_version="NFU-2024",
                status="open",
                is_illustrative_demo=True,
                verified_records_summary="Sample verified transcript extract (fictional).",
            )
            defaults.update(kw)
            return StudentCase(case_code=code, **defaults)

        # Case 1: strong coverage (DS)
        c1 = make_case("CASE-001", "A. Sharma (demo)", interruption_months=36)
        db.add(c1)
        db.flush()
        db.add_all(
            [
                AcademicRecord(case_id=c1.id, course_version_id=v_ds_src.id, role="source", verified=True),
                AcademicRecord(case_id=c1.id, course_version_id=v_ds_tgt.id, role="target", verified=False),
            ]
        )

        # Case 2: partial + practical gap (DB) with assessment evidence
        c2 = make_case("CASE-002", "R. Patel (demo)", interruption_months=60)
        db.add(c2)
        db.flush()
        db.add_all(
            [
                AcademicRecord(case_id=c2.id, course_version_id=v_db_src.id, role="source", verified=True),
                AcademicRecord(case_id=c2.id, course_version_id=v_db_tgt.id, role="target", verified=False),
            ]
        )
        db.add(
            CompetencyAssessment(
                case_id=c2.id,
                competency_id=by_code["COMP-DB"].id,
                assessment_type="theoretical",
                demonstrated_proficiency=2.0,
                assessment_date="2026-01-10",
                reviewer="demo.reviewer",
                evidence_notes="Prior coursework portfolio (illustrative).",
                validation_outcome="sufficient",
            )
        )

        # Case 3: low overlap (OS -> Web)
        c3 = make_case("CASE-003", "S. Iyer (demo)", interruption_months=84)
        db.add(c3)
        db.flush()
        db.add_all(
            [
                AcademicRecord(case_id=c3.id, course_version_id=v_os_src.id, role="source", verified=True),
                AcademicRecord(case_id=c3.id, course_version_id=v_web_tgt.id, role="target", verified=False),
            ]
        )

        # Case 4: unmet prerequisite (DB target requires CS210; student has CS101+CS215 only)
        c4 = make_case("CASE-004", "M. Khan (demo)", interruption_months=24)
        db.add(c4)
        db.flush()
        db.add_all(
            [
                AcademicRecord(case_id=c4.id, course_version_id=v_db_src.id, role="source", verified=True),
                AcademicRecord(case_id=c4.id, course_version_id=v_db_tgt.id, role="target", verified=False),
            ]
        )
        c4_rpl = RPLEvidence(
            case_id=c4.id,
            evidence_type="mooc",
            title="Intro to SQL (fictional MOOC)",
            issuer="OpenLearn Demo",
            date="2024-03",
            stated_competencies="COMP-SQL",
            verification_status="unverified",
            reviewer_notes="Unverified — cannot support credit decisions.",
        )
        db.add(c4_rpl)

        # Case 5: insufficient evidence (missing grade/workload metadata partially)
        c5 = make_case("CASE-005", "Anonymous-5 (demo)", interruption_months=12)
        c5.anonymized = True
        c5.name_or_alias = "Anonymous student (demo)"
        c5.verified_records_summary = None
        db.add(c5)
        db.flush()
        # OS source with no outcomes attached for outcomes engine stress
        db.add_all(
            [
                AcademicRecord(case_id=c5.id, course_version_id=v_os_src.id, role="source", verified=False, verification_note="Awaiting transcript"),
                AcademicRecord(case_id=c5.id, course_version_id=v_ds_tgt.id, role="target", verified=False),
            ]
        )

        # Case 6: curriculum evolution student (Python old -> new)
        c6 = make_case("CASE-006", "P. Nair (demo)", interruption_months=72)
        c6.source_curriculum_version = "VIT-2016"
        db.add(c6)
        db.flush()
        db.add_all(
            [
                AcademicRecord(case_id=c6.id, course_version_id=v_prog_old.id, role="source", verified=True),
                AcademicRecord(case_id=c6.id, course_version_id=v_prog_new.id, role="target", verified=False),
            ]
        )

        # --- Evaluation pairs (illustrative) ---
        # Optional Eq.5 component inputs (demo values): given for a subset of pairs so
        # strict mode can score some pairs and honestly abstain on the rest.
        FULL = {
            "source_workload": 120.0,
            "target_workload": 150.0,
            "coverage": 0.67,
            "source_bloom": 3,
            "target_bloom": 4,
            "prereq_ratio": 1.0,
        }
        LOWCOV = {
            "source_workload": 130.0,
            "target_workload": 150.0,
            "coverage": 0.1,
            "source_bloom": 4,
            "target_bloom": 3,
            "prereq_ratio": 0.0,
        }
        MIXED = {
            "source_workload": 120.0,
            "target_workload": 160.0,
            "coverage": 0.5,
            "source_bloom": 3,
            "target_bloom": 5,
            "prereq_ratio": 0.5,
        }
        SAME = {
            "source_workload": 120.0,
            "target_workload": 120.0,
            "coverage": 1.0,
            "source_bloom": 3,
            "target_bloom": 3,
            "prereq_ratio": 1.0,
        }
        pairs = [
            ("Data Structures", "Data Structures and Algorithms",
             "Lists, stacks, queues, trees, basic sorting", "Lists, stacks, queues, trees, graphs, sorting, algorithm analysis",
             "partial_bridge_needed", "development", FULL),
            ("Database Management Systems", "Advanced Database Systems",
             "ER model, SQL, normalisation", "ER model, SQL, normalisation, transactions, indexing, distributed databases",
             "partial_bridge_needed", "development", MIXED),
            ("Operating Systems", "Web Technologies",
             "Processes, scheduling, memory management", "HTML, CSS, JavaScript, REST APIs",
             "not_equivalent", "development", LOWCOV),
            ("Programming in Python", "Programming in Python",
             "Functions and data types", "Functions, data types, modules, testing",
             "equivalent", "validation", SAME),
            ("Linear Algebra", "Web Technologies",
             "Vectors, matrices, eigenvalues", "HTML CSS JavaScript",
             "not_equivalent", "validation", None),  # no components => strict-mode abstention
            ("Data Structures", "Advanced Data Structures",
             "Trees and hashing", "Trees, hashing, balanced trees, amortised analysis",
             "equivalent", "heldout_test", FULL),
            ("Compiler Design", "Web Technologies",
             "Lexical analysis, parsing", "Front-end frameworks",
             "not_equivalent", "heldout_test", None),
            ("Cloud Computing", "Distributed Systems",
             None, "Replication, consensus",
             "insufficient_evidence", "heldout_test", None),
        ]
        for st, tt, sd, td, label, split, comps in pairs:
            db.add(
                EvaluationCaseModel(
                    dataset_id="demo-v1",
                    dataset_version="v1",
                    group_key=make_group_key(st, tt, src_inst, tgt_inst),
                    split=split,
                    source_title=st,
                    target_title=tt,
                    source_description=sd,
                    target_description=td,
                    expert_label=label,
                    is_illustrative_demo=True,
                    source_institution=src_inst,
                    target_institution=tgt_inst,
                    components_json=json.dumps(comps) if comps else None,
                )
            )

        db.commit()
        print("Seed complete:", DEMO_NOTE)
        print(f"Cases: {db.query(StudentCase).count()}")
    finally:
        db.close()


# late import alias to avoid circular name in loop
from app.models import EvaluationCase as EvaluationCaseModel  # noqa: E402


if __name__ == "__main__":
    seed()
