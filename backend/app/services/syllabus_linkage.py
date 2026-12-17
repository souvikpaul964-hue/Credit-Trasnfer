"""Link imported detailed syllabus records into analysis-facing data.

Root-cause fix for the production workflow gap: the `syllabus_*` tables were
deliberately isolated from the pairing/semantic/equation engines (see the
original note on SyllabusCourse), so a fully imported Semester-3 syllabus
never reached Equations 1-7 — CASE-001 pairs had no detailed text, no Course
Outcomes and no prerequisites, and Eq.2/Eq.3/Eq.5 stayed blocked forever.

This module performs an ADDITIVE, IDEMPOTENT, PROVENANCE-PRESERVING link:

- match by exact `curriculum_courses.id` first (year + code + semester are
  baked into that key), with a year + code + semester-3 fallback that NEVER
  crosses academic years (2023 university PDF vs 2026 provisional PDF);
- fill ONLY empty analysis-facing text columns on `course_versions`
  (existing content is never overwritten);
- materialise `learning_outcomes` for a linked course version ONLY when it
  has none, copying CO text verbatim from `syllabus_outcomes` and recording
  the source row in `learning_outcomes.syllabus_outcome_id`;
- derive `prerequisite_status` only when it is still `unknown` and real
  prerequisite text exists (via the existing three-state engine helper —
  absence of text never becomes "confirmed none").

Semester 1-2 courses have no detailed syllabus rows: nothing is linked and
no text or outcomes are invented — Eq.2/Eq.3 keep reporting insufficient
evidence. No record verification, no grades, no credit decisions and no
automatic faculty approval are performed here.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines.equivalence_engine import derive_prerequisite_status
from app.models import (
    CourseVersion,
    LearningOutcome,
    StudentCase,
    SyllabusCourse,
    SyllabusDocument,
)


def _year_of(version: CourseVersion) -> Optional[int]:
    """Best-effort 4-digit academic year of a course version."""
    for candidate in (version.curriculum_version, version.version_label):
        if not candidate:
            continue
        match = re.search(r"(19|20)\d{2}", str(candidate))
        if match:
            return int(match.group(0))
    return None


def syllabus_course_for_version(
    db: Session, version: CourseVersion
) -> Optional[SyllabusCourse]:
    """Resolve the detailed-syllabus row for a course version, if any.

    Primary key: exact `curriculum_courses.id` (year + code + semester baked
    in). Fallback: year + code + semester 3 within the same academic year
    only. Returns None when no detailed syllabus exists (Semester 1-2).
    """
    if version.curriculum_offering_id is not None:
        row = (
            db.query(SyllabusCourse)
            .filter(
                SyllabusCourse.curriculum_course_id
                == version.curriculum_offering_id
            )
            .first()
        )
        if row is not None:
            return row

    year = _year_of(version)
    if year is None or version.course is None:
        return None
    code = version.course.course_code
    return (
        db.query(SyllabusCourse)
        .join(
            SyllabusDocument,
            SyllabusCourse.syllabus_document_id == SyllabusDocument.id,
        )
        .filter(
            SyllabusDocument.year == year,
            SyllabusCourse.course_code == code,
            SyllabusCourse.semester_number == 3,
        )
        .first()
    )


def _assemble_syllabus_text(course: SyllabusCourse) -> Optional[str]:
    """Module-by-module detail + textbook lists from the linked syllabus row."""
    parts: list[str] = []
    for module in course.modules:
        head = f"Module {module.module_index}"
        if module.module_type:
            head += f" ({module.module_type})"
        if module.title:
            head += f": {module.title}"
        if module.hours:
            head += f" — {module.hours} hrs"
        parts.append(head)
        if module.content:
            parts.append(module.content)
    if course.textbooks_text:
        parts.append(f"Textbooks: {course.textbooks_text}")
    if course.references_text:
        parts.append(f"References: {course.references_text}")
    text = "\n".join(parts).strip()
    return text or None


def link_case_syllabus(db: Session, case: StudentCase) -> dict[str, Any]:
    """Link imported detailed syllabus data to every record of one case.

    Idempotent: re-running never duplicates outcomes, never overwrites
    existing text, and never touches records whose version already has
    learning outcomes. Returns a summary dict (counts only).
    """
    summary: dict[str, Any] = {
        "versions_linked": 0,
        "texts_filled": 0,
        "outcomes_materialised": 0,
        "prereq_status_derived": 0,
        "unlinked": 0,
        "courses": [],
    }
    seen_versions: set[int] = set()
    for record in case.records:
        version = db.get(CourseVersion, record.course_version_id)
        if version is None or version.id in seen_versions:
            continue
        seen_versions.add(version.id)

        linked = syllabus_course_for_version(db, version)
        if linked is None:
            summary["unlinked"] += 1
            continue
        if version.syllabus_course_id != linked.id:
            version.syllabus_course_id = linked.id
            summary["versions_linked"] += 1

        code = version.course.course_code if version.course else linked.course_code
        summary["courses"].append(
            {
                "course_version_id": version.id,
                "course_code": code,
                "role": record.role,
                "syllabus_course_id": linked.id,
                "authority_class": linked.authority_class,
                "semester_number": linked.semester_number,
            }
        )

        if not version.objectives_text and linked.objectives_text:
            version.objectives_text = linked.objectives_text
            summary["texts_filled"] += 1
        if not version.prerequisites_text and linked.prerequisites_text:
            version.prerequisites_text = linked.prerequisites_text
            summary["texts_filled"] += 1
        if not version.syllabus_text:
            assembled = _assemble_syllabus_text(linked)
            if assembled:
                version.syllabus_text = assembled
                summary["texts_filled"] += 1

        if version.prerequisite_status == "unknown":
            text = version.prerequisites_text or linked.prerequisites_text
            if text:
                derived = derive_prerequisite_status(text)
                if derived != "unknown":
                    version.prerequisite_status = derived
                    summary["prereq_status_derived"] += 1

        if not version.outcomes and linked.outcomes:
            for outcome in sorted(
                linked.outcomes, key=lambda o: o.outcome_code
            ):
                # Append via the relationship so the in-session collection
                # reflects the new rows immediately for the pairing/equation
                # pass that follows in the same transaction.
                version.outcomes.append(
                    LearningOutcome(
                        course_version_id=version.id,
                        outcome_code=outcome.outcome_code,
                        description=outcome.description,
                        bloom_level=outcome.bloom_level,
                        # No faculty weight exists for imported COs — the
                        # engine applies its documented default 1.0 with a
                        # disclosure note instead of inventing a weight.
                        importance_weight=None,
                        syllabus_outcome_id=outcome.id,
                    )
                )
                summary["outcomes_materialised"] += 1

    db.flush()
    return summary
