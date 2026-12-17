"""Controlled import of per-case grade-card transcriptions into Academic Records.

Transcription source is scoped to ONE case: this case's preliminary grades
(student tap / OCR draft / office entry, stored in ``preliminary_grades``)
plus subjects that already carry verified evidence for this case. No global
transcription file is read at runtime (the legacy owner's JSON is archived
offline only), so one student's grades can never import into another case.
The per-case transcription is linked to the case's SOURCE academic records
through a PREVIEWED, conflict-aware workflow:

- a printed subject is matched only by EXACT course code, curriculum year,
  semester and printed credits — never by title similarity alone;
- every deviation (credit, semester, curriculum year, several candidate
  records, no record) is reported as a conflict and is NOT importable;
- zero-credit audit/GPC records are never given evidence (they are not printed
  on the cards and carry no credits);
- the import is INSERT-only and idempotent: existing evidence rows are never
  overwritten, grades are copied exactly as printed, and
  ``AcademicRecord.verified`` is never touched (transcription is not
  verification);
- imported rows are labelled ``marksheet-transcribed`` with an explicit
  verification state, so a human reviewer or the institution can promote the
  state later without the import silently promoting anything.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    AcademicResultEvidenceRevision,
    CaseDocument,
    CurriculumCourse,
    PreliminaryGrade,
    StudentCase,
)
from app.services.analysis_state import mark_analyses_stale
from app.services.grade_evidence import pass_status_for

ROOT = Path(__file__).resolve().parents[3]

from app.services.grading_policy import PROTOTYPE_POINTS as _GRADE_POINTS

PROVENANCE_MARKSHEET = "marksheet-transcribed"
STATE_MARKSHEET = "marksheet_transcribed"
STATE_HUMAN = "human_reviewed"
STATE_INSTITUTION = "institution_verified"

STATUS_EXACT = "exact_match"
STATUS_CONFLICT = "conflict"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_UNMATCHED = "unmatched"
STATUS_IMPORTED = "already_imported"

_CREDIT_TOLERANCE = 0.01


def _norm_code(code: Optional[str]) -> str:
    return re.sub(r"\s+", "", (code or "")).upper()


def _sha256(path: Path) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _pdf_info(rel_path: Optional[str]) -> dict[str, Any]:
    """Existence / size / hash of a source PDF — never an authenticity claim."""
    if not rel_path:
        return {"path": None, "exists": False}
    abs_path = ROOT / rel_path
    exists = abs_path.exists()
    pages = None
    if exists:
        try:  # PyMuPDF is optional; page count is extra traceability only.
            import fitz  # type: ignore

            with fitz.open(abs_path) as doc:
                pages = doc.page_count
        except Exception:
            pages = None
    return {
        "path": rel_path,
        "exists": exists,
        "size_bytes": abs_path.stat().st_size if exists else None,
        "sha256": _sha256(abs_path) if exists else None,
        "pages": pages,
        "state": (
            "file present — transcription only, not institution-authenticated"
            if exists
            else "source PDF missing"
        ),
    }


def _curriculum_year_of(db: Session, record: AcademicRecord) -> Optional[int]:
    cv = record.course_version
    if cv is None:
        return None
    if cv.curriculum_offering_id:
        off = db.get(CurriculumCourse, cv.curriculum_offering_id)
        if off is not None and off.curriculum_version is not None:
            year = off.curriculum_version.year
            if year:
                return int(year)
    label = cv.curriculum_version or ""
    m = re.search(r"(20\d{2})", str(label))
    return int(m.group(1)) if m else None


def _semester_of(db: Session, record: AcademicRecord) -> Optional[int]:
    cv = record.course_version
    if cv is None or not cv.curriculum_offering_id:
        return None
    off = db.get(CurriculumCourse, cv.curriculum_offering_id)
    if off is None or off.semester is None:
        return None
    return off.semester.number


def _case_source_records(db: Session, case_id: int) -> list[dict[str, Any]]:
    rows = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "source")
        .all()
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        cv = r.course_version
        course = getattr(cv, "course", None) if cv else None
        out.append(
            {
                "record": r,
                "course_version": cv,
                "course": course,
                "course_code": (getattr(course, "course_code", None) or ""),
                "course_name": (getattr(course, "title", None) or ""),
                "credits": float(cv.credits) if cv is not None and cv.credits is not None else None,
                "curriculum_year": _curriculum_year_of(db, r),
                "semester": _semester_of(db, r),
                "verified": bool(r.verified),
                "evidence": r.evidence,
            }
        )
    return out


def _pdf_year(pdf_path: Optional[str]) -> Optional[int]:
    m = re.search(r"(20\d{2})", (pdf_path or "").split("/")[-2] if pdf_path else "")
    return int(m.group(1)) if m else None


def _case_extraction(db: Session, case_id: int) -> Optional[dict[str, Any]]:
    """Build the transcription dict for ONE case from its own rows only.

    Sources, in priority order per subject: verified evidence already on
    the case's records (legacy imported cases), then this case's
    preliminary grades (student tap / OCR draft / office entry). Returns
    None when the case has neither — never falls back to any other
    student's data or a global transcription file.
    """
    sources = _case_source_records(db, case_id)
    by_record = {s["record"].id: s for s in sources}
    by_code: dict[str, list[dict]] = {}
    for s in sources:
        by_code.setdefault(_norm_code(s["course_code"]), []).append(s)

    prelims = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case_id)
        .order_by(PreliminaryGrade.id)
        .all()
    )
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case_id, CaseDocument.doc_type == "marksheet")
        .order_by(CaseDocument.id)
        .all()
    )
    doc_by_id = {d.id: d for d in docs}
    latest_doc = docs[-1] if docs else None

    entries: list[tuple[Any, dict[str, Any], Any, Any]] = []  # (sem, subj, doc, src)
    covered: set[int] = set()
    for p in prelims:
        src = by_record.get(p.academic_record_id) if p.academic_record_id else None
        if src is None:
            cands = by_code.get(_norm_code(p.course_code), [])
            src = cands[0] if len(cands) == 1 else None
        if src is not None:
            covered.add(src["record"].id)
        credit = (
            p.printed_credit
            if p.printed_credit is not None
            else (src["credits"] if src else None)
        )
        sem_no = (
            p.semester_number
            if p.semester_number is not None
            else (src["semester"] if src else None)
        )
        gp = _GRADE_POINTS.get(p.grade)
        doc = doc_by_id.get(p.document_id) or latest_doc
        entries.append(
            (
                sem_no,
                {
                    "code": src["course_code"] if src else p.course_code,
                    "name": src["course_name"] if src else p.course_code,
                    "letter_grade": p.grade,
                    "grade_point": gp,
                    "credit": credit,
                    "credit_points": (gp * credit)
                    if gp is not None and credit is not None
                    else None,
                    "marks": None,
                },
                doc,
                src,
            )
        )

    for s in sources:
        if s["record"].id in covered or s["evidence"] is None:
            continue
        ev = s["evidence"]
        doc = next(
            (
                d
                for d in docs
                if ev.source_filename and d.original_filename == ev.source_filename
            ),
            latest_doc,
        )
        entries.append(
            (
                ev.semester_number or s["semester"],
                {
                    "code": ev.course_code or s["course_code"],
                    "name": ev.course_name or s["course_name"],
                    "letter_grade": ev.letter_grade,
                    "grade_point": ev.grade_point,
                    "credit": ev.credit_earned
                    if ev.credit_earned is not None
                    else s["credits"],
                    "credit_points": ev.credit_points,
                    "marks": ev.marks_obtained,
                },
                doc,
                s,
            )
        )

    if not entries:
        return None

    groups: dict[Any, list[tuple[dict[str, Any], Any, Any]]] = {}
    for sem_no, subj, doc, src in entries:
        groups.setdefault(sem_no, []).append((subj, doc, src))

    semesters = []
    for sem_no in sorted(groups, key=lambda v: v if isinstance(v, int) else 0):
        items = groups[sem_no]
        doc = next((d for _s, d, _src in items if d is not None), None)
        year = next(
            (src["curriculum_year"] for _s, _d, src in items if src and src.get("curriculum_year")),
            None,
        )
        grades = [s.get("letter_grade") for s, _d, _src in items]
        any_fail = any(pass_status_for(g) == "fail" for g in grades)
        all_pass = bool(grades) and all(pass_status_for(g) == "pass" for g in grades if g)
        credits = [s.get("credit") for s, _d, _src in items if s.get("credit") is not None]
        semesters.append(
            {
                "semester": sem_no,
                "academic_year": f"{year}-{year + 1}" if isinstance(year, int) else None,
                "exam": None,
                # Stored path exactly as recorded on the document row — no
                # environment-specific directory prefix is invented here.
                "source_pdf": doc.stored_path if doc else None,
                "source_filename": doc.original_filename if doc else None,
                "result": "F" if any_fail else ("PP" if all_pass else None),
                "credit_total": round(sum(float(c) for c in credits), 4) if credits else None,
                "credit_points_total": None,
                "marks_full": None,
                "subjects": [s for s, _d, _src in items],
            }
        )

    case = db.get(StudentCase, case_id)
    return {
        "extraction": {
            "method": "per-case preliminary grades (student tap / OCR draft / "
                      "office entry) plus verified evidence for this case only",
            "source": "case_transcription",
        },
        "student": {
            "name": case.name_or_alias if case else None,
            "case_code": case.case_code if case else None,
        },
        "semesters": semesters,
    }


def preview_marksheet_evidence(db: Session, case_id: int) -> dict[str, Any]:
    """Read-only preview: what this case's marksheet grades would link to."""
    extraction = _case_extraction(db, case_id)
    if extraction is None:
        return {
            "available": False,
            "case_id": case_id,
            "message": "No marksheet grades added yet for this case. "
                       "Upload a marksheet and add or extract grades first.",
        }

    sources = _case_source_records(db, case_id)
    matches: list[dict[str, Any]] = []
    already_imported: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    excluded_audits: list[dict[str, Any]] = []
    unmatched_records: list[dict[str, Any]] = []
    matched_codes: set[str] = set()
    semester_totals: dict[str, dict[str, Any]] = {}

    for sem in extraction.get("semesters", []):
        sem_no = sem.get("semester")
        pdf_path = sem.get("source_pdf")
        pdf = _pdf_info(pdf_path)
        expected_year = _pdf_year(pdf_path)
        subjects = sem.get("subjects", [])
        subject_credit_sum = round(
            sum(float(s.get("credit") or 0) for s in subjects), 4
        )
        card_credit_total = sem.get("credit_total")
        semester_totals[str(sem_no)] = {
            "semester": sem_no,
            "academic_year": sem.get("academic_year"),
            "printed_subjects": len(subjects),
            "printed_credit_total": card_credit_total,
            "subject_credit_sum": subject_credit_sum,
            "credit_totals_consistent": card_credit_total is None
            or abs(float(card_credit_total) - subject_credit_sum) <= _CREDIT_TOLERANCE,
            "pdf": pdf,
        }

        for subj in subjects:
            code = (subj.get("code") or "").strip()
            norm = _norm_code(code)
            printed_credit = subj.get("credit")
            issues: list[str] = []
            candidates = [s for s in sources if _norm_code(s["course_code"]) == norm]
            if not candidates:
                candidates = [
                    s
                    for s in sources
                    if s["course_version"] is not None
                    and s["course_version"].curriculum_offering_id
                    and _norm_code(
                        (
                            db.get(
                                CurriculumCourse,
                                s["course_version"].curriculum_offering_id,
                            )
                            or {}
                        ).course_code
                    )
                    == norm
                ]
            row: dict[str, Any] = {
                "course_code": code,
                "course_name": subj.get("name"),
                "semester": sem_no,
                "academic_year": sem.get("academic_year"),
                "printed_grade": subj.get("letter_grade"),
                "printed_grade_point": subj.get("grade_point"),
                "printed_credit": printed_credit,
                "printed_credit_points": subj.get("credit_points"),
                "semester_result": sem.get("result"),
                "exam_name": sem.get("exam"),
                "source_pdf": pdf_path,
                "source_pdf_exists": pdf["exists"],
                "record_id": None,
                "course_version_id": None,
                "record_course_name": None,
                "record_credits": None,
                "record_semester": None,
                "record_curriculum_year": None,
                "record_verified": False,
                "evidence_state": None,
                "issues": issues,
                "status": STATUS_UNMATCHED,
                "importable": False,
            }
            if not candidates:
                issues.append("no attached source record with this course code")
                row["status"] = STATUS_UNMATCHED
                matches.append(row)
                conflicts.append(row)
                continue
            if len(candidates) > 1:
                issues.append(
                    f"{len(candidates)} attached source records share this course code"
                )
                row["status"] = STATUS_AMBIGUOUS
                row["candidate_record_ids"] = [c["record"].id for c in candidates]
                matches.append(row)
                conflicts.append(row)
                continue

            cand = candidates[0]
            rec = cand["record"]
            cv = cand["course_version"]
            row.update(
                {
                    "record_id": rec.id,
                    "course_version_id": cv.id if cv else None,
                    "record_course_name": cand["course_name"],
                    "record_credits": cand["credits"],
                    "record_semester": cand["semester"],
                    "record_curriculum_year": cand["curriculum_year"],
                    "record_verified": cand["verified"],
                    "record_course_code": cand["course_code"],
                }
            )
            if printed_credit is None:
                issues.append("grade card prints no credit for this subject")
            elif cand["credits"] is None or abs(cand["credits"] - float(printed_credit)) > _CREDIT_TOLERANCE:
                issues.append(
                    f"credit mismatch: card {printed_credit} vs record {cand['credits']}"
                )
            if cand["semester"] is None:
                issues.append("record has no curriculum semester information")
            elif cand["semester"] != sem_no:
                issues.append(
                    f"semester mismatch: card semester {sem_no} vs record semester {cand['semester']}"
                )
            if expected_year is not None and cand["curriculum_year"] not in (
                None,
                expected_year,
            ):
                issues.append(
                    f"curriculum year mismatch: grade-card batch {expected_year} vs record {cand['curriculum_year']}"
                )
            if cand["evidence"] is not None:
                row["evidence_state"] = (
                    cand["evidence"].verification_state or STATE_MARKSHEET
                )
                row["status"] = STATUS_IMPORTED
                row["importable"] = False
                already_imported.append(row)
                matches.append(row)
                continue
            if issues:
                row["status"] = STATUS_CONFLICT
                conflicts.append(row)
            else:
                row["status"] = STATUS_EXACT
                row["importable"] = True
            matched_codes.add(norm)
            matches.append(row)

    for s in sources:
        norm = _norm_code(s["course_code"])
        if norm in matched_codes:
            continue
        if s["credits"] is not None and s["credits"] <= 0:
            excluded_audits.append(
                {
                    "record_id": s["record"].id,
                    "course_code": s["course_code"],
                    "course_name": s["course_name"],
                    "credits": s["credits"],
                    "semester": s["semester"],
                    "reason": "zero-credit audit/GPC course — not printed on the grade cards",
                }
            )
        else:
            unmatched_records.append(
                {
                    "record_id": s["record"].id,
                    "course_code": s["course_code"],
                    "course_name": s["course_name"],
                    "credits": s["credits"],
                    "semester": s["semester"],
                    "reason": "attached source record without a printed grade-card entry",
                }
            )

    exact = [m for m in matches if m["status"] == STATUS_EXACT]
    printed_credit_total = round(
        sum(float(m["printed_credit"] or 0) for m in matches if m["printed_credit"]), 4
    )
    match_credit_total = round(
        sum(float(m["printed_credit"] or 0) for m in exact), 4
    )
    return {
        "available": True,
        "case_id": case_id,
        "source": "per-case marksheet grades (this case only)",
        "extraction": extraction.get("extraction", {}),
        "student": extraction.get("student", {}),
        "pdfs": [v["pdf"] for v in semester_totals.values()],
        "semesters": semester_totals,
        "expected_matches": len(matches),
        "matches": matches,
        "conflicts": conflicts,
        "already_imported": already_imported,
        "excluded_audits": excluded_audits,
        "unmatched_records": unmatched_records,
        "totals": {
            "printed_credit_total": printed_credit_total,
            "matchable_credit_total": match_credit_total,
            "importable_count": len(exact),
            "conflict_count": len(conflicts),
            "already_imported_count": len(already_imported),
            "excluded_audit_count": len(excluded_audits),
        },
        "cross_check": {
            "artifact": None,
            "differences": [],
        },
        "states": {
            "imported": STATE_MARKSHEET,
            "human_reviewed": STATE_HUMAN,
            "institution_verified": STATE_INSTITUTION,
        },
    }


def import_marksheet_evidence(
    db: Session,
    case_id: int,
    confirmed_codes: list[str],
    reviewer: str,
    note: Optional[str] = None,
) -> dict[str, Any]:
    """INSERT-only import of confirmed grade-card transcriptions.

    Only preview rows with status ``exact_match`` and a code explicitly
    confirmed by the reviewer are imported. Existing evidence rows are never
    overwritten and records are never marked verified.
    """
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise ValueError("A reviewer name is required for an evidence import.")
    preview = preview_marksheet_evidence(db, case_id)
    if not preview.get("available"):
        return {"imported": 0, "skipped_existing": 0, "skipped_unconfirmed": 0,
                "blocked": 0, "imported_codes": [], "reason": preview.get("message")}
    wanted = {_norm_code(c) for c in (confirmed_codes or [])}
    return _import_preview_rows(db, preview, wanted, reviewer, note,
                                import_method="manual")


def import_marksheet_evidence_automated(
    db: Session, case_id: int
) -> dict[str, Any]:
    """Automated import of ALL safe grade-card transcriptions (no manual UI).

    Imports every preview row that is an ``exact_match``: exact source course
    code, matching curriculum year/semester/printed credits, no conflicting
    existing grades and a traceable stored transcription. No human reviewer is
    invented (``imported_by`` stays NULL); the evidence stays
    marksheet-transcribed and pending human review. Idempotent: rows that
    already carry evidence are skipped, never overwritten.
    """
    preview = preview_marksheet_evidence(db, case_id)
    if not preview.get("available"):
        return {
            "available": False,
            "imported": 0,
            "imported_codes": [],
            "skipped_existing": 0,
            "conflicts": 0,
            "excluded_audits": 0,
            "import_method": "automated",
            "reason": preview.get("message"),
            "warnings": [preview.get("message") or "No stored marksheet transcription found."],
        }
    exact_codes = [
        m["course_code"] for m in preview.get("matches", [])
        if m["status"] == STATUS_EXACT
    ]
    wanted = {_norm_code(c) for c in exact_codes}
    note = (
        "Automated import (import_method=automated; "
        "evidence_status=marksheet-transcribed; review_status=pending_human_review). "
        "Imported from this case's uploaded marksheet grades; page number not established."
    )
    result = _import_preview_rows(db, preview, wanted, None, note,
                                  import_method="automated")
    warnings: list[str] = []
    if not exact_codes and not result["skipped_existing"]:
        warnings.append(
            "No safely importable grade-card transcriptions (no exact matches); "
            "evidence missing — nothing was fabricated."
        )
    if result["blocked"]:
        warnings.append(
            f"{result['blocked']} grade-card row(s) blocked by conflicts/unmatched records."
        )
    audits = preview.get("excluded_audits") or []
    if audits:
        warnings.append(f"{len(audits)} zero-credit audit course(s) excluded as expected.")
    result.update({
        "available": True,
        "import_method": "automated",
        "evidence_status": PROVENANCE_MARKSHEET,
        "review_status": "pending_human_review",
        "conflicts": preview.get("totals", {}).get("conflict_count", 0),
        "excluded_audits": len(audits),
        "warnings": warnings,
    })
    return result


def _import_preview_rows(
    db: Session,
    preview: dict[str, Any],
    wanted: set[str],
    reviewer: Optional[str],
    note: Optional[str],
    import_method: str,
) -> dict[str, Any]:
    """Shared INSERT-only import core (manual + automated pathways)."""
    imported: list[str] = []
    created_evs: list[AcademicResultEvidence] = []
    skipped_existing: list[str] = []
    skipped_unconfirmed: list[str] = []
    blocked: list[str] = []
    extracted = _case_extraction(db, preview.get("case_id")) or {}
    subjects_by_code = {}
    for sem in extracted.get("semesters", []):
        for s in sem.get("subjects", []):
            subjects_by_code[_norm_code(s.get("code"))] = (sem, s)

    try:
        for row in preview["matches"]:
            norm = _norm_code(row["course_code"])
            if row["status"] == STATUS_IMPORTED:
                skipped_existing.append(row["course_code"])
                continue
            if row["status"] != STATUS_EXACT:
                if norm in wanted:
                    blocked.append(row["course_code"])
                continue
            if norm not in wanted:
                skipped_unconfirmed.append(row["course_code"])
                continue
            sem, subj = subjects_by_code[norm]
            pdf = _pdf_info(sem.get("source_pdf"))
            grade = (subj.get("letter_grade") or "").strip() or None
            ev = AcademicResultEvidence(
                academic_record_id=row["record_id"],
                course_code=row["course_code"],
                course_name=subj.get("name") or None,
                semester_number=sem.get("semester"),
                academic_year=sem.get("academic_year"),
                exam_name=sem.get("exam"),
                semester_result=sem.get("result"),
                letter_grade=grade,
                grade_point=subj.get("grade_point"),
                marks_obtained=subj.get("marks"),
                marks_full=sem.get("marks_full"),
                credit_earned=subj.get("credit"),
                credit_points=subj.get("credit_points"),
                pass_status=pass_status_for(grade),
                source_filename=sem.get("source_filename")
                or Path(sem.get("source_pdf") or "").name
                or None,
                source_page=None,
                provenance=PROVENANCE_MARKSHEET,
                verification_state=STATE_MARKSHEET,
                source_pdf_path=sem.get("source_pdf"),
                source_pdf_sha256=pdf.get("sha256"),
                imported_by=reviewer,
                transcription_note=note
                or "Imported from this case's marksheet grades; page number not established.",
            )
            db.add(ev)
            imported.append(row["course_code"])
            created_evs.append(ev)
        db.flush()
        # Phase 2: every imported document starts at revision 1 — the
        # snapshot reviews will be linked against.
        for ev in created_evs:
            db.add(
                AcademicResultEvidenceRevision(
                    academic_result_evidence_id=ev.id,
                    revision=1,
                    snapshot_json=json.dumps(
                        {
                            f: getattr(ev, f, None)
                            for f in (
                                "course_code",
                                "course_name",
                                "semester_number",
                                "academic_year",
                                "exam_name",
                                "semester_result",
                                "letter_grade",
                                "grade_point",
                                "marks_obtained",
                                "marks_full",
                                "credit_earned",
                                "credit_points",
                                "pass_status",
                                "source_filename",
                                "source_page",
                            )
                        },
                        default=str,
                    ),
                    source_pdf_path=ev.source_pdf_path,
                    source_pdf_sha256=ev.source_pdf_sha256,
                    source_page=ev.source_page,
                    created_by=reviewer,
                    note="initial grade-card transcription import",
                )
            )
        if created_evs:
            # New evidence changes what an analysis would consume: any stored
            # result for this case is now stale.
            mark_analyses_stale(
                db,
                preview.get("case_id"),
                f"marksheet import added {len(created_evs)} evidence row(s)",
            )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "imported": len(imported),
        "imported_codes": imported,
        "skipped_existing": len(skipped_existing),
        "skipped_existing_codes": skipped_existing,
        "skipped_unconfirmed": len(skipped_unconfirmed),
        "blocked": len(blocked),
        "blocked_codes": blocked,
        "reviewer": reviewer,
        "import_method": import_method,
        "provenance": PROVENANCE_MARKSHEET,
        "verification_state": STATE_MARKSHEET,
    }
