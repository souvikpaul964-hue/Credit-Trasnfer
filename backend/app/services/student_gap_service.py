"""Student-specific academic gap analysis (advisory decision support).

Extends the curriculum-level transfer-gap concept to ONE selected student
case, using only records linked to that case plus persisted grade evidence.

Categories:
  A potentially_equivalent        — completed source course with a mapping
  B unmatched_previous_courses    — completed source course without mapping
                                    (curriculum fact; NOT a student backlog)
  C new_target_requirements       — target records not covered by the
                                    student's passed source history via current
                                    advisory mappings (advisory only; NEVER an
                                    automatic confirmed deficiency)
  D failed_incomplete             — source records with printed fail/incomplete
                                    grade evidence
  E insufficient_evidence         — source records without grade evidence
                                    (verified does NOT imply passed)
  F non_credit_audit              — zero-credit AUDIT source courses (never
                                    classified as failed or incomplete)
  G target_non_credit_audit       — zero-credit AUDIT target offerings
                                    (never failed, incomplete or a confirmed
                                    deficiency; excluded from Section C)
  H gpc_courses                   — GPC / qualifying courses (source and
                                    target). GPC stays GPC even at zero credits
                                    and is never reclassified as audit.
  I unclassified_zero_credit      — zero-credit courses WITHOUT an explicit
                                    audit or GPC marker — flagged for manual
                                    review, never assumed to be audit.

Rules:
- Read-only: no equivalence mapping is created, changed or approved here.
- Every equivalence-derived row carries requires_faculty_review=True,
  auto_approved=False, content_status="pending_detailed_syllabus".
- Earned credits come only from PASS grade evidence on SOURCE records;
  TARGET records are excluded from earned-credit totals by construction.
- Audit and GPC courses never add earned credits and never add transferable
  credits; their completion may be tracked, their credit is always zero.
- Existing curriculum-level transfer gaps stay a separate endpoint.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    CurriculumCourse,
    CurriculumVersion,
    StudentCase,
)
from app.models import PreliminaryGrade
from app.services.course_classification import (
    CANONICAL_FAILED,
    CANONICAL_INSUFFICIENT,
    CANONICAL_MATCHED_PASS,
    CANONICAL_PRELIMINARY_PASS,
    CANONICAL_UNMATCHED_SOURCE,
    CREDIT_BEARING,
    GPC,
    MATCH_STRENGTH_PARTIAL,
    MATCH_STRENGTH_STRONG,
    UNCLASSIFIED_ZERO_CREDIT,
    ZERO_CREDIT_AUDIT,
    classify_record,
    classify_transfer_subject,
)
from app.services.curriculum_equivalence import _offerings, _rows_for
from app.services.grade_evidence import case_grade_state

CONTENT_STATUS = "pending_detailed_syllabus"


def _offering(db: Session, record: AcademicRecord) -> Optional[CurriculumCourse]:
    cv = record.course_version
    if not cv or not cv.curriculum_offering_id:
        return None
    return db.get(CurriculumCourse, cv.curriculum_offering_id)


def _evidence_map(db: Session, case_id: int) -> dict[int, AcademicResultEvidence]:
    rows = (
        db.query(AcademicResultEvidence)
        .join(AcademicRecord, AcademicRecord.id == AcademicResultEvidence.academic_record_id)
        .filter(AcademicRecord.case_id == case_id)
        .all()
    )
    return {r.academic_record_id: r for r in rows}


def _preliminary_map(db: Session, case_id: int) -> dict[int, PreliminaryGrade]:
    """This case's preliminary grades by academic_record_id (Phase 2B)."""
    rows = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case_id)
        .all()
    )
    return {p.academic_record_id: p for p in rows if p.academic_record_id}


def _base_row(
    record: Optional[AcademicRecord],
    offering: Optional[CurriculumCourse],
    evidence: Optional[AcademicResultEvidence],
    classification: str,
    reason: str,
    role: str,
    credit_category: Optional[str] = None,
    credit_category_label: Optional[str] = None,
    workload_hours: Optional[float] = None,
    needs_manual_review: bool = False,
    review_reasons: Optional[list[str]] = None,
    grade_state: Optional[dict[str, Any]] = None,
    canonical_status: Optional[str] = None,
    eligibility_category: Optional[str] = None,
) -> dict[str, Any]:
    sem_number = None
    if offering is not None and offering.semester is not None:
        sem_number = offering.semester.number
    return {
        "record_id": record.id if record else None,
        "course_code": (offering.course_code if offering else None)
        or (evidence.course_code if evidence else None)
        or "",
        "course_name": (offering.course_name if offering else None)
        or (evidence.course_name if evidence else None)
        or "",
        "credits": offering.credits if offering else None,
        "workload_hours": workload_hours,
        "semester": sem_number,
        "course_type": offering.component_kind if offering else None,
        "credit_category": credit_category,
        "credit_category_label": credit_category_label,
        "needs_manual_review": needs_manual_review,
        "review_reasons": review_reasons or [],
        "role": role,
        "verified": record.verified if record else None,
        "letter_grade": (evidence.letter_grade if evidence else None)
        or (grade_state.get("grade") if grade_state else None),
        "grade_point": evidence.grade_point if evidence else None,
        "marks_obtained": evidence.marks_obtained if evidence else None,
        "marks_full": evidence.marks_full if evidence else None,
        "credit_earned": evidence.credit_earned if evidence else None,
        "pass_status": (evidence.pass_status if evidence else None)
        or (grade_state.get("pass_status") if grade_state else None),
        "source_filename": evidence.source_filename if evidence else None,
        "source_page": evidence.source_page if evidence else None,
        "classification": classification,
        "reason": reason,
        # Phase 2B canonical fields (shared classification source of truth).
        "canonical_status": canonical_status,
        "eligibility_category": eligibility_category,
        "grade_source": grade_state.get("grade_source") if grade_state else None,
        "grade_tier": grade_state.get("grade_tier") if grade_state else None,
        "confirmed": False,
    }


def _equivalence_row(
    row: dict[str, Any], mappings: list[dict[str, Any]]
) -> dict[str, Any]:
    """Attach mapping targets; every equivalence-derived field is advisory."""
    row["targets"] = [
        {
            "course_code": m["target"]["code"],
            "course_name": m["target"]["name"],
            "mapping_classification": m["classification"],
            "requires_faculty_review": True,
            "auto_approved": False,
            "content_status": CONTENT_STATUS,
        }
        for m in mappings
    ]
    row["requires_faculty_review"] = True
    row["auto_approved"] = False
    row["content_status"] = CONTENT_STATUS
    return row


def compute_student_gaps(
    db: Session,
    case_id: int,
    source_version_id: int,
    target_version_id: int,
) -> dict[str, Any]:
    """Compute student-specific gap categories for one case (read-only)."""
    case = db.get(StudentCase, case_id)
    if case is None:
        raise LookupError(f"Student case {case_id} not found")
    s = db.get(CurriculumVersion, source_version_id)
    t = db.get(CurriculumVersion, target_version_id)
    if s is None or t is None:
        raise ValueError("Curriculum version not found")
    if s.id == t.id:
        raise ValueError("source and target must differ")

    src_records = [r for r in case.records if r.role == "source"]
    tgt_records = [r for r in case.records if r.role == "target"]
    evidence_by_record = _evidence_map(db, case_id)
    prelim_by_record = _preliminary_map(db, case_id)

    mappings = _rows_for(db, s, t)
    map_by_src: dict[int, list[dict[str, Any]]] = {}
    for m in mappings:
        map_by_src.setdefault(m["source"]["id"], []).append(m)

    cat_a: list[dict[str, Any]] = []
    cat_b: list[dict[str, Any]] = []
    cat_c: list[dict[str, Any]] = []
    cat_d: list[dict[str, Any]] = []
    cat_e: list[dict[str, Any]] = []
    cat_f: list[dict[str, Any]] = []
    cat_g: list[dict[str, Any]] = []
    cat_h: list[dict[str, Any]] = []
    cat_i: list[dict[str, Any]] = []
    covered_target_ids: set[int] = set()

    # ---- SOURCE side (A, B, D, E, F, H, I) ----
    for rec in src_records:
        offering = _offering(db, rec)
        evidence = evidence_by_record.get(rec.id)
        info = classify_record(db, rec)
        category = info["category"]
        # Phase 2B: ONE canonical grade tier per record (shared with
        # eligibility + Analysis). Verified-pass requires a verified record
        # with printed pass evidence on THIS case; preliminary/transcribed
        # passes stay pending-verification (category E here — this service
        # is the verified-evidence path) and never earn credits.
        _prelim = prelim_by_record.get(rec.id)
        grade_state = case_grade_state(
            rec,
            evidence,
            _prelim.grade if _prelim is not None else None,
            _prelim.source if _prelim is not None else None,
        )
        _noncredit = classify_transfer_subject(
            target_classification=category, matched=False
        )
        if offering is None:
            cat_e.append(
                _base_row(
                    rec,
                    None,
                    evidence,
                    "E",
                    "Linked curriculum offering missing — insufficient evidence.",
                    "source",
                )
            )
            continue
        if category == GPC:
            cat_h.append(
                _base_row(
                    rec,
                    offering,
                    evidence,
                    "H",
                    "GPC / qualifying course — tracked separately from audit; "
                    "it carries no credit and never adds earned or transferable "
                    "credits.",
                    "source",
                    credit_category=category,
                    credit_category_label=info["category_label"],
                    workload_hours=info["workload_hours"],
                    needs_manual_review=info["needs_manual_review"],
                    review_reasons=info["review_reasons"],
                    grade_state=grade_state,
                    canonical_status=_noncredit["canonical_status"],
                    eligibility_category=_noncredit["presentation_category"],
                )
            )
            continue
        if category == ZERO_CREDIT_AUDIT:
            cat_f.append(
                _base_row(
                    rec,
                    offering,
                    evidence,
                    "F",
                    "Zero-credit audit/non-credit course — classified separately; "
                    "never counted as failed or incomplete, and never counted as "
                    "earned or transferable credit.",
                    "source",
                    credit_category=category,
                    credit_category_label=info["category_label"],
                    workload_hours=info["workload_hours"],
                    needs_manual_review=info["needs_manual_review"],
                    review_reasons=info["review_reasons"],
                    grade_state=grade_state,
                    canonical_status=_noncredit["canonical_status"],
                    eligibility_category=_noncredit["presentation_category"],
                )
            )
            continue
        if category == UNCLASSIFIED_ZERO_CREDIT:
            cat_i.append(
                _base_row(
                    rec,
                    offering,
                    evidence,
                    "I",
                    "Zero-credit course without an explicit audit or GPC marker — "
                    "not assumed to be an audit; manual classification review "
                    "required.",
                    "source",
                    credit_category=category,
                    credit_category_label=info["category_label"],
                    workload_hours=info["workload_hours"],
                    needs_manual_review=True,
                    review_reasons=info["review_reasons"],
                    grade_state=grade_state,
                    canonical_status=_noncredit["canonical_status"],
                    eligibility_category=_noncredit["presentation_category"],
                )
            )
            continue
        if grade_state["grade_tier"] == "missing":
            cat_e.append(
                _base_row(
                    rec,
                    offering,
                    evidence,
                    "E",
                    "No printed grade evidence recorded. Academic-record "
                    "verification does not imply examination completion.",
                    "source",
                    credit_category=category,
                    credit_category_label=info["category_label"],
                    workload_hours=info["workload_hours"],
                    needs_manual_review=info["needs_manual_review"],
                    review_reasons=info["review_reasons"],
                    grade_state=grade_state,
                    canonical_status=CANONICAL_INSUFFICIENT,
                    eligibility_category="insufficient_evidence",
                )
            )
            continue
        if grade_state["grade_tier"] == "fail":
            row = _base_row(
                rec,
                offering,
                evidence,
                "D",
                f"Grade {grade_state['grade']!r} is a fail/incomplete/"
                "absent code — requires recovery, not equivalence credit.",
                "source",
                credit_category=category,
                credit_category_label=info["category_label"],
                workload_hours=info["workload_hours"],
                needs_manual_review=info["needs_manual_review"],
                review_reasons=info["review_reasons"],
                grade_state=grade_state,
                canonical_status=CANONICAL_FAILED,
                eligibility_category="not_equivalent",
            )
            src_maps = map_by_src.get(offering.id, [])
            if src_maps:
                _equivalence_row(row, src_maps)
            cat_d.append(row)
            continue
        if grade_state["grade_tier"] != "verified_pass":
            # Preliminary tap / transcribed-but-unverified pass (Phase 2B):
            # visible, but this verified-evidence service cannot count it
            # as completed prior learning until a reviewer verifies it.
            row = _base_row(
                rec,
                offering,
                evidence,
                "E",
                f"Grade {grade_state['grade']!r} recorded "
                f"({grade_state['grade_source']}) but not yet verified "
                "against the marksheet by a reviewer — insufficient "
                "verified evidence; no earned credit counted.",
                "source",
                credit_category=category,
                credit_category_label=info["category_label"],
                workload_hours=info["workload_hours"],
                needs_manual_review=info["needs_manual_review"],
                review_reasons=info["review_reasons"],
                grade_state=grade_state,
                canonical_status=CANONICAL_PRELIMINARY_PASS,
                eligibility_category=None,
            )
            src_maps = map_by_src.get(offering.id, [])
            if src_maps:
                _equivalence_row(row, src_maps)
            cat_e.append(row)
            continue
        # Verified pass (shared predicate): A with mapping, else B.
        src_maps = map_by_src.get(offering.id, [])
        if src_maps:
            _strength = (
                MATCH_STRENGTH_STRONG
                if any(
                    m["classification"] in ("strong_match", "exact_match")
                    for m in src_maps
                )
                else MATCH_STRENGTH_PARTIAL
            )
            _canon = classify_transfer_subject(
                target_classification=CREDIT_BEARING,
                matched=True,
                grade_tier=grade_state["grade_tier"],
                match_strength=_strength,
            )
            row = _base_row(
                rec,
                offering,
                evidence,
                "A",
                "Completed source course with a plausible target match — "
                "potential equivalence only; faculty approval required.",
                "source",
                credit_category=category,
                credit_category_label=info["category_label"],
                workload_hours=info["workload_hours"],
                needs_manual_review=info["needs_manual_review"],
                review_reasons=info["review_reasons"],
                grade_state=grade_state,
                canonical_status=_canon["canonical_status"]
                or CANONICAL_MATCHED_PASS,
                eligibility_category="potential_transfer",
            )
            _equivalence_row(row, src_maps)
            for m in src_maps:
                covered_target_ids.add(m["target"]["id"])
            cat_a.append(row)
        else:
            cat_b.append(
                _base_row(
                    rec,
                    offering,
                    evidence,
                    "B",
                    "Completed source course with no plausible title/code match "
                    "in the target curriculum — curriculum fact, NOT a student "
                    "backlog.",
                    "source",
                    credit_category=category,
                    credit_category_label=info["category_label"],
                    workload_hours=info["workload_hours"],
                    needs_manual_review=info["needs_manual_review"],
                    review_reasons=info["review_reasons"],
                    grade_state=grade_state,
                    canonical_status=CANONICAL_UNMATCHED_SOURCE,
                    eligibility_category=None,
                )
            )

    # ---- TARGET side (G, H, C) ----
    for rec in tgt_records:
        offering = _offering(db, rec)
        evidence = evidence_by_record.get(rec.id)
        if offering is None:
            continue
        info = classify_record(db, rec)
        category = info["category"]
        _tcanon = classify_transfer_subject(
            target_classification=category, matched=False
        )
        if category == GPC:
            # Section H: GPC / qualifying target course.
            row = _base_row(
                rec,
                offering,
                evidence,
                "H",
                "GPC / qualifying target course — tracked separately from audit; "
                "it carries no credit and is never part of the new target "
                "requirements.",
                "target",
                credit_category=category,
                credit_category_label=info["category_label"],
                workload_hours=info["workload_hours"],
                needs_manual_review=info["needs_manual_review"],
                review_reasons=info["review_reasons"],
            )
            row["advisory"] = True
            row["confirmed_deficiency"] = False
            row["requires_faculty_review"] = True
            row["auto_approved"] = False
            row["content_status"] = CONTENT_STATUS
            row["canonical_status"] = _tcanon["canonical_status"]
            row["eligibility_category"] = _tcanon["presentation_category"]
            cat_h.append(row)
            continue
        if category == ZERO_CREDIT_AUDIT:
            # Section G: zero-credit target audit / non-credit course.
            row = _base_row(
                rec,
                offering,
                evidence,
                "G",
                "Zero-credit target audit/non-credit course — classified "
                "separately; never failed, incomplete or a confirmed "
                "deficiency, and never part of Section C requirements.",
                "target",
                credit_category=category,
                credit_category_label=info["category_label"],
                workload_hours=info["workload_hours"],
                needs_manual_review=info["needs_manual_review"],
                review_reasons=info["review_reasons"],
            )
            row["advisory"] = True
            row["confirmed_deficiency"] = False
            row["requires_faculty_review"] = True
            row["auto_approved"] = False
            row["content_status"] = CONTENT_STATUS
            row["canonical_status"] = _tcanon["canonical_status"]
            row["eligibility_category"] = _tcanon["presentation_category"]
            cat_g.append(row)
            continue
        if category == UNCLASSIFIED_ZERO_CREDIT:
            # Section I: zero-credit target course with no explicit marker.
            row = _base_row(
                rec,
                offering,
                evidence,
                "I",
                "Zero-credit target course without an explicit audit or GPC "
                "marker — not assumed to be an audit; manual classification "
                "review required.",
                "target",
                credit_category=category,
                credit_category_label=info["category_label"],
                workload_hours=info["workload_hours"],
                needs_manual_review=True,
                review_reasons=info["review_reasons"],
            )
            row["advisory"] = True
            row["confirmed_deficiency"] = False
            row["requires_faculty_review"] = True
            row["auto_approved"] = False
            row["content_status"] = CONTENT_STATUS
            row["canonical_status"] = _tcanon["canonical_status"]
            row["eligibility_category"] = _tcanon["presentation_category"]
            cat_i.append(row)
            continue
        if offering.id in covered_target_ids:
            continue
        row = _base_row(
            rec,
            offering,
            evidence,
            "C",
            "Target course not covered by the student's passed source history "
            "under current advisory mappings — new requirement candidate, "
            "advisory only; NOT a confirmed academic deficiency.",
            "target",
            credit_category=category,
            credit_category_label=info["category_label"],
            workload_hours=info["workload_hours"],
            needs_manual_review=info["needs_manual_review"],
            review_reasons=info["review_reasons"],
        )
        row["advisory"] = True
        row["confirmed_deficiency"] = False
        row["requires_faculty_review"] = True
        row["auto_approved"] = False
        row["content_status"] = CONTENT_STATUS
        row["canonical_status"] = _tcanon["canonical_status"]
        row["eligibility_category"] = _tcanon["presentation_category"]
        cat_c.append(row)

    # ---- Earned credits: VERIFIED pass evidence on SOURCE records only ----
    # Phase 2B: the shared case_grade_state predicate (verified record +
    # printed pass on this case's evidence). Preliminary/transcribed passes
    # and curriculum-field grades never earn. Audit, GPC and unclassified
    # zero-credit courses NEVER add earned credit. Each source record is
    # summed exactly once (split/merge mappings never double-count).
    earned = 0.0
    _earned_cv_seen: set[int] = set()
    for rec in src_records:
        if rec.role != "source":
            continue
        info = classify_record(db, rec)
        if info["category"] != CREDIT_BEARING:
            continue
        ev = evidence_by_record.get(rec.id)
        _prelim = prelim_by_record.get(rec.id)
        _state = case_grade_state(
            rec, ev, _prelim.grade if _prelim is not None else None
        )
        # Repeated attempts at the same course version earn once (Phase 4 §5).
        if rec.course_version_id in _earned_cv_seen:
            continue
        if _state["verified_pass"] and ev is not None and ev.credit_earned is not None:
            _earned_cv_seen.add(rec.course_version_id)
            earned += float(ev.credit_earned)
    target_credits_not_counted = sum(
        float(o.credits)
        for o in (_offering(db, r) for r in tgt_records)
        if o is not None and o.credits is not None
    )

    return {
        "case": {
            "id": case.id,
            "case_code": case.case_code,
            "name_or_alias": case.name_or_alias,
        },
        "source": {"id": s.id, "year": s.year},
        "target": {"id": t.id, "year": t.year},
        "summary": {
            "source_records": len(src_records),
            "target_records": len(tgt_records),
            "potentially_equivalent": len(cat_a),
            "unmatched_previous_courses": len(cat_b),
            "new_target_requirements": len(cat_c),
            "failed_incomplete": len(cat_d),
            "insufficient_evidence": len(cat_e),
            "non_credit_audit": len(cat_f),
            "target_non_credit_audit": len(cat_g),
            "gpc_courses": len(cat_h),
            "unclassified_zero_credit": len(cat_i),
            "earned_credits_pass_evidence": round(earned, 3),
            "target_credits_not_counted": round(target_credits_not_counted, 3),
            "mappings_available": len(mappings),
        },
        "potentially_equivalent": cat_a,
        "unmatched_previous_courses": cat_b,
        "new_target_requirements": cat_c,
        "failed_incomplete": cat_d,
        "insufficient_evidence": cat_e,
        "non_credit_audit": cat_f,
        "target_non_credit_audit": cat_g,
        "gpc_courses": cat_h,
        "unclassified_zero_credit": cat_i,
        "faculty_approval_required": True,
        "auto_approved": False,
        "content_status": CONTENT_STATUS,
        "disclaimer": (
            "Advisory decision support only. Equivalence rows are potential "
            "matches requiring authorised faculty review — nothing here is an "
            "approved credit transfer. Target-only courses are requirement "
            "candidates, not confirmed deficiencies. Zero-credit target "
            "audit courses are listed separately and never count as "
            "requirements or deficiencies. GPC / qualifying courses keep their "
            "own category even at zero credits and never count as audit "
            "courses. Zero-credit courses without an explicit audit or GPC "
            "marker are flagged for manual review instead of being assumed "
            "audit. Unmatched source courses are curriculum facts, not student "
            "backlogs. Final academic decisions remain with authorized faculty."
        ),
    }
