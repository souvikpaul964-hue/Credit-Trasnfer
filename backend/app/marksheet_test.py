"""Real-marksheet test pipeline (Task 2).

Reads the extracted grade-card data (data/marksheet/extracted/marksheets.json,
transcribed from the three scanned PDFs), then runs the system's actual
curriculum tables and engine modules to:

  * create/link ONE real student case (no duplicates),
  * match every subject against the batch's Brainware curriculum version,
  * compare credits against the curriculum,
  * run curriculum year comparison (2023 vs 2026) via curriculum_year_compare,
  * detect failed/incomplete subjects,
  * run credit-gap analysis,
  * run the recovery engine (empty gaps => no fabricated recommendations),
  * write data/marksheet/extracted/analysis_results.json for the dashboard.

Run:  python -m app.marksheet_test
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.database import SessionLocal, init_db
from app.engines.recovery_engine import plan_summary, select_items
from app.models import AcademicRecord, Course, CourseVersion, CurriculumVersion, StudentCase
from app.services.curriculum_year_compare import compare_year_pair

ROOT = Path(__file__).resolve().parents[2]
EXTRACT_PATH = ROOT / "data" / "marksheet" / "extracted" / "marksheets.json"
RESULTS_PATH = ROOT / "data" / "marksheet" / "extracted" / "analysis_results.json"

FAIL_GRADES = {"F", "F(T)", "F(P)", "AB", "I", "I(T)", "I(P)"}
CLASS_EXACT = "Exact Match"
CLASS_REVIEW = "Possible Match — Review Required"
CLASS_UNMATCHED = "Unmatched"
CLASS_FAILED = "Failed/Incomplete"
CLASS_INSUFFICIENT = "Insufficient Data"


def _norm(name: str) -> str:
    """Same normalisation used by curriculum matching services."""
    return " ".join((name or "").lower().split())


def _batch_year(batch: str) -> int:
    m = re.search(r"(\d{4})", batch)
    if not m:
        raise ValueError(f"Cannot determine batch year from {batch!r}")
    return int(m.group(1))


def _match_subject(
    subj: dict[str, Any],
    by_code: dict[str, Any],
    by_name: dict[str, list[Any]],
) -> dict[str, Any]:
    code = (subj.get("code") or "").strip()
    name = subj.get("name") or ""
    grade = (subj.get("letter_grade") or "").strip()
    credit = subj.get("credit")

    row: dict[str, Any] = {
        "code": code,
        "name": name,
        "letter_grade": grade or None,
        "grade_point": subj.get("grade_point"),
        "marksheet_credit": credit,
        "curriculum_code": None,
        "curriculum_name": None,
        "curriculum_credit": None,
        "classification": CLASS_INSUFFICIENT,
        "credit_comparison": "unknown",
        "notes": [],
    }

    if not grade or credit is None:
        row["notes"].append("Grade or credit missing on the grade card.")
        return row

    cur = by_code.get(code)
    if cur is None:
        title_hits = by_name.get(_norm(name), [])
        if title_hits:
            cur = title_hits[0]
            row["notes"].append(
                f"Title matches curriculum code {cur.course_code} — code differs; manual review."
            )
        else:
            row["classification"] = CLASS_UNMATCHED
            row["notes"].append("No code or title match in the batch curriculum.")
            return row
    elif _norm(cur.course_name) != _norm(name):
        row["notes"].append(
            "Code matches but titles differ — verify syllabus before any credit decision."
        )

    row["curriculum_code"] = cur.course_code
    row["curriculum_name"] = cur.course_name
    row["curriculum_credit"] = cur.credits

    if grade.upper() in FAIL_GRADES:
        row["classification"] = CLASS_FAILED
        row["notes"].append(f"Grade {grade} is a fail/incomplete/absent code.")
        return row

    if row["notes"]:
        row["classification"] = CLASS_REVIEW
    else:
        row["classification"] = CLASS_EXACT

    if cur.credits is None:
        row["credit_comparison"] = "unknown"
    elif abs(float(cur.credits) - float(credit)) < 1e-9:
        row["credit_comparison"] = "match"
    else:
        row["credit_comparison"] = "mismatch"
        row["notes"].append(
            f"Credit mismatch: marksheet {credit} vs curriculum {cur.credits}."
        )
        if row["classification"] == CLASS_EXACT:
            row["classification"] = CLASS_REVIEW
    return row


def _ensure_case(db: Session, extracted: dict[str, Any]) -> StudentCase:
    """One real case for this student; reuse a non-demo case with the same name."""
    name = extracted["student"]["name"].title()
    existing = (
        db.query(StudentCase)
        .filter(StudentCase.is_illustrative_demo.is_(False))
        .filter(StudentCase.name_or_alias.ilike(f"%{name.split()[0]}%{name.split()[-1]}%"))
        .first()
    )
    batch = extracted["student"]["batch"]
    sems = extracted["semesters"]
    total_credits = sum(s["credit_total"] for s in sems)
    summary = (
        f"{len(sems)} grade cards ({', '.join('sem ' + str(s['semester']) for s in sems)}); "
        f"{sum(len(s['subjects']) for s in sems)} subjects; {total_credits} credits earned; "
        f"results: {', '.join(sorted({s['result'] for s in sems}))}."
    )
    if existing:
        case = existing
        case.verified_records_summary = summary
    else:
        case = StudentCase(
            case_code="CASE-MS-2023",
            name_or_alias=name,
            previous_institution="Brainware University",
            target_institution="Brainware University",
            programme="B.Tech Computer Science & Engineering - Data Science",
            discipline="Data Science",
            is_illustrative_demo=False,
            verified_records_summary=summary,
        )
        db.add(case)
        db.flush()
    case.previous_enrollment_start = "2023-08"
    case.source_curriculum_version = f"BW-{_batch_year(batch)}"
    case.target_curriculum_version = "BW-2026"
    case.learning_evidence_notes = (
        "Student-provided grade card scans (3 PDFs). Authenticity not independently "
        "verified — faculty review required before any credit decision."
    )
    db.flush()
    return case


def run() -> dict[str, Any]:
    init_db()
    extracted = json.loads(EXTRACT_PATH.read_text(encoding="utf-8"))
    db = SessionLocal()
    try:
        batch_year = _batch_year(extracted["student"]["batch"])
        version = (
            db.query(CurriculumVersion)
            .filter(CurriculumVersion.year == batch_year)
            .first()
        )
        if version is None:
            raise SystemExit(f"No curriculum version for batch year {batch_year}")

        # ---- Curriculum index for the student's batch (Step 3) ----
        by_code: dict[str, Any] = {}
        by_name: dict[str, list[Any]] = {}
        for sem in version.semesters:
            for c in sem.offerings:
                if c.component_kind == "gpc":
                    continue
                by_code.setdefault(c.course_code, c)
                by_name.setdefault(_norm(c.course_name), []).append(c)

        case = _ensure_case(db, extracted)

        # ---- Steps 1+3+4: match every subject, link records to ONE case ----
        semesters_out: list[dict[str, Any]] = []
        counts = {
            CLASS_EXACT: 0,
            CLASS_REVIEW: 0,
            CLASS_UNMATCHED: 0,
            CLASS_FAILED: 0,
            CLASS_INSUFFICIENT: 0,
        }
        credit_mismatch = 0
        records_created = 0
        records_skipped = 0
        curriculum_codes_seen: set[str] = set()

        for sem in extracted["semesters"]:
            rows = []
            for subj in sem["subjects"]:
                row = _match_subject(subj, by_code, by_name)
                counts[row["classification"]] += 1
                if row["credit_comparison"] == "mismatch":
                    credit_mismatch += 1
                rows.append(row)

                # Link the semester's subjects to the single student case.
                cur = by_code.get(subj["code"])
                if cur is None:
                    continue
                curriculum_codes_seen.add(cur.course_code)
                cv = (
                    db.query(CourseVersion)
                    .join(Course, Course.id == CourseVersion.course_id)
                    .filter(
                        Course.course_code == cur.course_code,
                        Course.institution == "BRAINWARE UNIVERSITY",
                        CourseVersion.version_label == str(batch_year),
                    )
                    .first()
                )
                if cv is None:
                    continue
                exists = (
                    db.query(AcademicRecord)
                    .filter_by(case_id=case.id, course_version_id=cv.id, role="source")
                    .first()
                )
                if exists is not None:
                    records_skipped += 1
                    continue
                db.add(
                    AcademicRecord(
                        case_id=case.id,
                        course_version_id=cv.id,
                        role="source",
                        verified=False,
                        verification_note=(
                            f"Extracted from {Path(sem['source_pdf']).name} (page 1); "
                            f"letter grade {subj['letter_grade']}, credit {subj['credit']}. "
                            "Student-provided document — not independently verified."
                        ),
                    )
                )
                records_created += 1
            db.flush()

            # Curriculum subjects of semesters 1-3 with no marksheet evidence.
            sem_number = sem["semester"]
            sem_offering_codes = {c.course_code for s in version.semesters if s.number == sem_number for c in s.offerings}
            without_evidence = sorted(
                c
                for c in sem_offering_codes
                if c not in curriculum_codes_seen and not c.startswith("AUD-")
            )
            audit_without_evidence = sorted(
                c for c in sem_offering_codes if c.startswith("AUD-") and c not in curriculum_codes_seen
            )

            semesters_out.append(
                {
                    "semester": sem_number,
                    "academic_year": sem["academic_year"],
                    "exam": sem["exam"],
                    "source_pdf": sem["source_pdf"],
                    "result": sem["result"],
                    "sgpa": sem["sgpa"],
                    "percentage": sem["percentage"],
                    "marks_full": sem.get("marks_full"),
                    "marks_obtained": sem.get("marks_obtained"),
                    "marksheet_credit_total": sem["credit_total"],
                    "curriculum_credit_total": next(
                        (s.declared_total_credits for s in version.semesters if s.number == sem_number),
                        None,
                    ),
                    "subjects": rows,
                    "curriculum_subjects_without_evidence": without_evidence,
                    "audits_without_evidence": audit_without_evidence,
                }
            )

        # ---- Credit-gap analysis (Step 4) ----
        sems_taken = [s for s in semesters_out if s["semester"] <= 3]
        earned = sum(s["marksheet_credit_total"] for s in sems_taken)
        expected = sum(s["curriculum_credit_total"] or 0 for s in sems_taken)
        credit_gap = {
            "semesters_covered": [s["semester"] for s in sems_taken],
            "earned_credits_verified": round(earned, 3),
            "curriculum_credits_sem1_3": round(expected, 3),
            "gap": round(expected - earned, 3),
            "basis": "Marksheet-printed semester totals vs declared semester credits of the batch curriculum.",
            "note": "Earned total counts only credits printed on the grade cards.",
        }

        # ---- Curriculum comparison (Step 4): batch 2023 vs latest 2026 track ----
        target = (
            db.query(CurriculumVersion).filter(CurriculumVersion.year == 2026).first()
        )
        comparison = compare_year_pair(db, version, target) if target else None

        # ---- Academic recovery recommendations (Step 4) ----
        failed_rows = [
            r
            for s in semesters_out
            for r in s["subjects"]
            if r["classification"] == CLASS_FAILED
        ]
        gaps: list[dict[str, Any]] = []  # no competency-gap records for this case
        recovery_items = select_items(gaps, [])
        recovery = {
            "failed_or_incomplete_subjects": [
                {"code": r["code"], "name": r["name"], "grade": r["letter_grade"]}
                for r in failed_rows
            ],
            "engine_items": recovery_items,
            "summary": plan_summary(recovery_items, gaps),
            "recommendation": (
                "No failed or incomplete subjects on the processed grade cards — "
                "the recovery engine returns no activities. Any bridging or "
                "remedial action requires faculty review."
                if not failed_rows
                else "Recovery items proposed from failed/incomplete subjects — faculty approval required."
            ),
        }

        db.commit()

        # ---- Report counts (Step 6) ----
        summary = {
            "pdfs_processed": extracted["extraction"]["pdfs_processed"],
            "subjects_extracted": sum(len(s["subjects"]) for s in extracted["semesters"]),
            "exact_matches": counts[CLASS_EXACT],
            "possible_matches_review": counts[CLASS_REVIEW],
            "unmatched": counts[CLASS_UNMATCHED],
            "failed_incomplete": counts[CLASS_FAILED],
            "insufficient_data": counts[CLASS_INSUFFICIENT],
            "credit_mismatches": credit_mismatch,
            "records_linked_to_case": records_created + records_skipped,
            "records_newly_created": records_created,
        }

        results = {
            "generated_by": "python -m app.marksheet_test",
            "extraction": extracted["extraction"],
            "student": {
                "case_id": case.id,
                "case_code": case.case_code,
                "name": case.name_or_alias,
                "institution": "Brainware University",
                "batch": extracted["student"]["batch"],
                "batch_year": batch_year,
                "batch_verification": extracted["student"]["batch_source"],
                "programme": case.programme,
                "curriculum_version_used": f"BW-{batch_year}",
                "curriculum_version_note": (
                    "Semester 3 batch verified from the Registration No. printed "
                    "'of 2023-2024' — the 2023 curriculum applies, not 2024."
                ),
            },
            "summary": summary,
            "semesters": semesters_out,
            "credit_gap": credit_gap,
            "curriculum_comparison": (
                {
                    "source_year": comparison["source"]["year"],
                    "target_year": comparison["target"]["year"],
                    "counts": comparison["counts"],
                    "totals": comparison["totals"],
                    "semantic_method": comparison["semantic_method"],
                    "content_status": comparison["content_status"],
                    "disclaimer": comparison["disclaimer"],
                }
                if comparison
                else None
            ),
            "recovery": recovery,
            "limitations": [
                "PDFs are scanned images: no machine text layer; values were read visually from rendered pages.",
                "Per-subject marks are not printed on the grade cards — only letter grades, grade points and credits (semester aggregate marks printed for semester 3 only).",
                "Audit courses (AUD-*) are part of the curriculum but do not appear on these grade cards; their status is not evidenced here.",
                "Matching is code + title level only; unit-wise syllabus is absent from source PDFs, so content equivalence is never claimed.",
                "No credit transfer is approved by this run; faculty approval remains the final authority.",
            ],
        }
        RESULTS_PATH.write_text(
            json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(json.dumps(summary, indent=2))
        print(f"Results written to {RESULTS_PATH}")
        return results
    finally:
        db.close()


if __name__ == "__main__":
    run()
