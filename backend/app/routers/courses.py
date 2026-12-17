from __future__ import annotations

from app import auth as auth_lib
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Course, CourseVersion, LearningOutcome
from app.schemas import CourseIn, CourseOut, LearningOutcomeIn, LearningOutcomeOut

router = APIRouter(tags=["courses"], dependencies=[Depends(auth_lib.get_current_user)])


@router.get("", response_model=list[CourseOut])
def list_courses(db: Session = Depends(get_db), institution: str | None = None):
    q = db.query(Course)
    if institution:
        q = q.filter(Course.institution == institution)
    return q.order_by(Course.id).all()


@router.post("", response_model=CourseOut, status_code=201)
def create_course(body: CourseIn, db: Session = Depends(get_db)):
    v = body.version
    course = Course(
        course_code=body.course_code,
        title=body.title,
        institution=body.institution,
        programme=body.programme,
        is_illustrative_demo=body.is_illustrative_demo,
    )
    db.add(course)
    db.flush()
    cv = CourseVersion(
        course=course,
        version_label=v.version_label,
        credits=v.credits,
        total_workload_hours=v.total_workload_hours,
        lecture_hours=v.lecture_hours,
        tutorial_hours=v.tutorial_hours,
        lab_hours=v.lab_hours,
        practical_project_hours=v.practical_project_hours,
        independent_learning_hours=v.independent_learning_hours,
        completion_date=v.completion_date,
        grade=v.grade,
        description=v.description,
        syllabus_text=v.syllabus_text,
        objectives_text=v.objectives_text,
        prerequisites_text=v.prerequisites_text,
        prerequisite_status=v.prerequisite_status or "unknown",
        curriculum_version=v.curriculum_version,
        practical_components=v.practical_components,
        assessment_description=v.assessment_description,
    )
    db.add(cv)
    db.flush()
    for o in v.outcomes:
        db.add(
            LearningOutcome(
                course_version=cv,
                outcome_code=o.outcome_code,
                description=o.description,
                bloom_level=o.bloom_level,
                importance_weight=o.importance_weight,
            )
        )
    db.commit()
    db.refresh(course)
    return course


@router.get("/{course_id}", response_model=CourseOut)
def get_course(course_id: int, db: Session = Depends(get_db)):
    obj = db.get(Course, course_id)
    if not obj:
        raise HTTPException(404, "Course not found")
    return obj


@router.get("/versions/{version_id}/outcomes", response_model=list[LearningOutcomeOut])
def list_outcomes(version_id: int, db: Session = Depends(get_db)):
    return db.query(LearningOutcome).filter(LearningOutcome.course_version_id == version_id).all()


@router.post("/versions/{version_id}/outcomes", response_model=LearningOutcomeOut, status_code=201)
def add_outcome(version_id: int, body: LearningOutcomeIn, db: Session = Depends(get_db)):
    if not db.get(CourseVersion, version_id):
        raise HTTPException(404, "Course version not found")
    obj = LearningOutcome(course_version_id=version_id, **body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj
