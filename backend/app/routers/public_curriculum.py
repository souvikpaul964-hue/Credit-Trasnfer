"""Public curriculum structure for the guest eligibility pre-check.

Returns ONLY published curriculum structure (course codes, titles, credits,
semester placement) imported from official university PDFs — the same data
the logged-in Curriculum pages show. No student data, no auth. This lets a
first-time student see the default B.Tech CSE (DS) subjects and tap grades
before creating an account.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import CourseVersion, CurriculumCourse, CurriculumVersion, Programme

router = APIRouter(tags=["public-curriculum"])


@router.get("/grading-entry")
def public_grading_entry(db: Session = Depends(get_db)):
    """Grade-entry information for guests/students (Phase 3A).

    Scoped to entry only: when an authorized grading scale is established,
    its symbols (with pass/fail nature) are exposed for tappable entry.
    Otherwise no symbols are invented — callers offer free transcription
    of the grade exactly as recorded in the academic document. This never
    exposes admin settings; it reads the same canonical grading service
    (`resolve_grading_scale`) as every calculation path.
    """
    from app.services.grading_policy import grade_entry_info, resolve_grading_scale

    return grade_entry_info(resolve_grading_scale(db))


@router.get("/years")
def public_years(db: Session = Depends(get_db)):
    years = sorted(
        {int(y) for (y,) in db.query(CurriculumVersion.year).distinct().all() if y}
    )
    return {"years": years}


@router.get("/programmes")
def public_programmes(db: Session = Depends(get_db)):
    """Programme + curriculum-version catalogue by DATABASE ID (Phase 3).

    Public structure only (names/years/titles) — no student data. Guests
    select explicit version ids; resolution never depends on years alone.
    """
    programmes = db.query(Programme).order_by(Programme.name).all()
    out = []
    for p in programmes:
        versions = [
            {"id": v.id, "year": v.year, "title": v.title_original}
            for v in sorted(p.curriculum_versions or [], key=lambda v: (v.year or 0, v.id))
        ]
        if not versions:
            continue
        out.append({
            "programme_id": p.id,
            "programme_name": p.name,
            "track_code": p.track_code,
            "university": p.university.name if p.university else None,
            "versions": versions,
        })
    return {"programmes": out}


@router.get("/subjects")
def public_subjects(year: int | None = None, up_to: int | None = None, version_id: int | None = None, db: Session = Depends(get_db)):
    if up_to is not None and not (1 <= up_to <= 8):
        raise HTTPException(400, "up_to must be between 1 and 8")
    if version_id is not None:
        version = db.get(CurriculumVersion, version_id)
        if version is not None:
            year = int(version.year) if version.year else year
    else:
        if year is None:
            raise HTTPException(400, "year or version_id is required")
        version = (
            db.query(CurriculumVersion)
            .filter(CurriculumVersion.year == year)
            .order_by(CurriculumVersion.id)
            .first()
        )
    if version is None:
        raise HTTPException(404, f"No imported curriculum for year {year}")
    q = db.query(CurriculumCourse).filter(
        CurriculumCourse.curriculum_version_id == version.id
    )
    offerings = q.all()
    subjects = []
    for o in offerings:
        sem = o.semester.number if o.semester is not None else None
        if up_to is not None and (sem is None or sem > up_to):
            continue
        subjects.append(
            {
                "course_code": o.course_code,
                "title": o.course_name,
                "credits": float(o.credits or 0),
                "semester": sem,
                "component_kind": o.component_kind,
                "is_audit": bool(o.is_audit) or float(o.credits or 0) == 0,
            }
        )
    subjects.sort(key=lambda s: ((s["semester"] or 99), s["course_code"]))
    return {
        "year": year,
        "version_id": version.id,
        "version_title": version.title_original,
        "subjects": subjects,
    }


class GuestGradeIn(BaseModel):
    course_code: str = Field(min_length=1, max_length=32)
    grade: str = Field(min_length=1, max_length=8)


class GuestAssessmentIn(BaseModel):
    source_version_id: int = Field(gt=0)
    target_version_id: int = Field(gt=0)
    completed_semester: int = Field(ge=1, le=8)
    grades: list[GuestGradeIn] = Field(default_factory=list, max_length=80)
    # Explicit opt-in only: the debounced default preview stays lexical and
    # never loads the model. True runs one bounded batched semantic pass.
    semantic: bool = False


@router.post("/guest-assessment")
def guest_assessment(body: GuestAssessmentIn, db: Session = Depends(get_db)):
    """Ephemeral guest preview reusing the shared academic services.

    No account, no case, no evidence, no decision is created. Inputs are
    validated against the selected source version's offerings; results are
    indicative estimates only (canonical classification + policy + grading
    scale states come from the same backend services as registered paths).
    """
    from app.engines.policy_engine import evaluate_rules
    from app.services.analysis_state import (
        applicable_policy_rules_for,
        load_settings,
    )
    from app.services.course_classification import (
        MATCH_STRENGTH_CONTENT,
        MATCH_STRENGTH_PARTIAL,
        MATCH_STRENGTH_SLOT,
        MATCH_STRENGTH_STRONG,
        classify_course,
        classify_transfer_subject,
    )
    from app.services.ephemeral_matching import match_targets, syllabus_tokens
    from app.services.grading_policy import (
        compute_sgpa,
        recorded_pass_status,
        resolve_grading_scale,
    )

    source_v = db.get(CurriculumVersion, body.source_version_id)
    target_v = db.get(CurriculumVersion, body.target_version_id)
    if source_v is None or target_v is None:
        raise HTTPException(400, "Unknown curriculum version id")
    if source_v.id == target_v.id:
        raise HTTPException(400, "Source and target curriculum versions must differ")
    if source_v.programme_id != target_v.programme_id:
        raise HTTPException(400, "Source and target versions must belong to the same programme")

    def _offerings(version, upto):
        offs = [
            o for o in (version.offerings or [])
            if o.semester is not None and o.semester.number <= upto
        ]
        offs.sort(key=lambda o: (o.semester.number, o.course_code or ""))
        return offs

    source_offerings = _offerings(source_v, body.completed_semester)
    target_offerings = _offerings(target_v, body.completed_semester)
    # Dynamic grade entry (Phase 3A): with an established scale, recorded
    # letters must belong to it; without one, any recorded grade string is
    # transcribed verbatim and stays unclassified for pass/fail unless it
    # is a prototype-known symbol (mechanical preliminary conversion).
    _scale = resolve_grading_scale(db)
    _established_points = set((_scale.get("points") or {}).keys()) if _scale.get("established") else None
    valid_codes = {(o.course_code or "").strip() for o in source_offerings}
    grade_by_code: dict[str, str] = {}
    unknown: list[str] = []
    seen: set[str] = set()
    for g in body.grades:
        code = (g.course_code or "").strip()
        letter = (g.grade or "").strip().upper()
        if code in seen:
            raise HTTPException(400, f"Duplicate grade for {code}")
        seen.add(code)
        if not letter:
            raise HTTPException(400, f"Grade for {code} is empty")
        if _established_points is not None and letter not in _established_points:
            raise HTTPException(
                400,
                f"Grade {letter!r} for {code} is not in the established grading scale; "
                "enter the grade exactly as recorded or choose a scale symbol",
            )
        if code not in valid_codes:
            unknown.append(code)
            continue
        grade_by_code[code] = letter
    if unknown:
        raise HTTPException(400, {"unknown_course_codes": sorted(unknown)})

    cv_by_offering = {}
    _all_off_ids = [o.id for o in source_offerings + target_offerings]
    if _all_off_ids:
        for cv in (
            db.query(CourseVersion)
            .filter(CourseVersion.curriculum_offering_id.in_(_all_off_ids))
            .all()
        ):
            cv_by_offering[cv.curriculum_offering_id] = cv

    def _tier(letter: str | None) -> str:
        if not letter:
            return "missing"
        st = recorded_pass_status(letter, _scale)
        if st == "fail":
            return "fail"
        if st == "pass":
            return "preliminary_pass"
        return "recorded_unclassified"

    sources = []
    for o in source_offerings:
        code = (o.course_code or "").strip()
        letter = grade_by_code.get(code)
        sources.append({
            "offering": o,
            "offering_id": o.id,
            "code": code,
            "title": o.course_name,
            "credits": float(o.credits) if o.credits is not None else None,
            "semester": o.semester.number if o.semester else None,
            "cv": cv_by_offering.get(o.id),
            "grade": letter,
            "grade_tier": _tier(letter),
            "pass_status": recorded_pass_status(letter, _scale) if letter else None,
        })

    settings = load_settings(db)
    try:
        _ct = settings.get("content_token_thresholds") or {}
        _content_potential = float(_ct.get("potential_min", 0.60))
        _content_partial = float(_ct.get("partial_min", 0.35))
    except (TypeError, ValueError):
        _content_potential, _content_partial = 0.60, 0.35

    matches = match_targets(
        db,
        sources=sources,
        target_offerings=target_offerings,
        source_version=source_v,
        target_version=target_v,
        settings=settings,
        target_cv_by_offering=cv_by_offering,
        semantic_mode="auto" if body.semantic else "lexical",
    )
    _guest_completed = [
        s["code"] for s in sources if s.get("grade_tier") == "preliminary_pass"
    ]
    _guest_coverage_thr = float(settings.get("coverage_threshold") or 0.75)
    # Provisional-vs-official syllabus provenance (same flag the student
    # view surfaces): batch-load authority classes for both versions.
    from app.models import SyllabusCourse as _SyllabusCourse

    _authority_by_key: dict[tuple[int, str], str] = {}
    for _sc in db.query(_SyllabusCourse).filter(
        _SyllabusCourse.curriculum_version_id.in_([source_v.id, target_v.id])
    ).all():
        _authority_by_key[(_sc.curriculum_version_id, (_sc.course_code or "").strip())] = (
            _sc.authority_class or ""
        )

    def _is_provisional(version_id: int, code: str) -> bool:
        return _authority_by_key.get((version_id, code), "").startswith("ai_reconstructed")

    # Eq.1 workload compatibility — shared engine, ephemeral recompute from
    # the same hour dicts the persisted pipeline uses (read-only).
    from app.engines.workload_engine import compute_workload_compatibility

    def _vdict(cv):
        return {
            k: getattr(cv, k, None)
            for k in (
                "total_workload_hours",
                "lecture_hours",
                "tutorial_hours",
                "lab_hours",
                "practical_project_hours",
                "independent_learning_hours",
            )
        }

    syllabus_cache: dict = {}
    subjects: list[dict[str, Any]] = []
    for o, m in zip(target_offerings, matches):
        src = m["src"]
        matched_by = m["matched_by"]
        cls_cat = classify_course(None, o)["category"]
        exploratory = None
        if src is not None:
            tt = syllabus_tokens(db, target_v.id, (o.course_code or "").strip(), syllabus_cache)
            soff = src.get("offering")
            st = (
                syllabus_tokens(db, soff.curriculum_version_id, soff.course_code, syllabus_cache)
                if soff else set()
            )
            if tt and st:
                exploratory = round(len(tt & st) / len(tt), 6)
        has_gap = m["map_classification"] in ("partial_match", "weak_match") or (
            matched_by == "partial_title" and m["subset_kind"] == "partial"
        )
        if (
            exploratory is not None
            and matched_by in ("same_code", "exact_title", "mapping", "semantic_strong")
            and exploratory < _content_partial
        ):
            has_gap = True
        if matched_by == "mapping":
            strength = (
                MATCH_STRENGTH_STRONG
                if m["map_classification"] in (None, "strong_match", "exact_match")
                else MATCH_STRENGTH_PARTIAL
            )
        elif matched_by in ("same_code", "exact_title", "semantic_strong"):
            strength = MATCH_STRENGTH_STRONG
        elif matched_by == "content":
            strength = MATCH_STRENGTH_CONTENT
        elif matched_by == "slot":
            strength = MATCH_STRENGTH_SLOT
        elif matched_by in ("similar_title", "partial_title"):
            strength = MATCH_STRENGTH_PARTIAL
        else:
            strength = None
        tcredits = float(o.credits or 0)
        credit_differs = bool(
            src is not None
            and (src.get("credits") is None or abs(src["credits"] - tcredits) > 0.01)
        )
        canon = classify_transfer_subject(
            target_classification=cls_cat,
            matched=src is not None,
            grade_tier=src.get("grade_tier", "missing") if src else "missing",
            match_strength=strength,
            has_content_gap=has_gap,
            content_token_coverage=m["content_coverage"] if matched_by == "content" else None,
            credit_differs=credit_differs,
            content_potential_min=_content_potential,
            content_partial_min=_content_partial,
        )
        # Eq.1 (ephemeral, same formula/engine as persisted pairs). Workload
        # compatibility is an analytical signal only — never equivalence.
        eq1_value, eq1_status = None, "insufficient_evidence"
        _scv = src.get("cv") if src else None
        _tcv = cv_by_offering.get(o.id)
        if _scv is not None and _tcv is not None:
            _wres = compute_workload_compatibility(_vdict(_scv), _vdict(_tcv))
            eq1_status = _wres.get("status") or "insufficient_evidence"
            if eq1_status == "ok" and _wres.get("value") is not None:
                eq1_value = float(_wres["value"])
        _tcode = (o.course_code or "").strip()
        _ev = {"outcome_suggestions": None, "cognitive": None, "prerequisite": None}
        if src is not None:
            from app.services.ephemeral_matching import preliminary_outcome_evidence

            _ev = preliminary_outcome_evidence(
                src.get("cv"), cv_by_offering.get(o.id),
                _guest_completed, semantic=body.semantic,
                coverage_threshold=_guest_coverage_thr,
            )
        subjects.append({
            "course_code": _tcode,
            "title": o.course_name,
            "credits": tcredits,
            "target_course_version_id": (
                cv_by_offering.get(o.id).id if cv_by_offering.get(o.id) is not None else None
            ),
            "semester": o.semester.number if o.semester else None,
            "category": canon["presentation_category"],
            "canonical_status": canon["canonical_status"],
            "confirmed": False,
            "requires_faculty_review": True,
            "matched_by": matched_by,
            "source_course_code": src.get("code") if src else None,
            "source_grade": src.get("grade") if src else None,
            "source_credits": src.get("credits") if src else None,
            "exploratory_token_overlap": exploratory,
            "title_semantic_method": m["title_semantic_method"],
            "title_semantic_score": m.get("title_semantic_score"),
            "syllabus_semantic_score": m.get("syllabus_semantic_score"),
            "syllabus_semantic_method": m.get("syllabus_semantic_method"),
            "syllabus_semantic_status": m.get("syllabus_semantic_status"),
            "semantic_status": m.get("semantic_status"),
            "semantic_mode": "auto" if body.semantic else "lexical",
            "outcome_suggestions": _ev.get("outcome_suggestions"),
            "outcome_suggestions_status": (
                "suggested_not_adjudicated" if _ev.get("outcome_suggestions") is not None
                else ("unavailable_not_requested" if not body.semantic else "unavailable_no_outcome_evidence")
            ),
            "cognitive_suggestion": _ev.get("cognitive"),
            "prerequisite_preliminary": _ev.get("prerequisite"),
            "eq1": eq1_value,
            "eq1_status": eq1_status,
            "eq3_status": "unavailable_guest_preview",
            "eq5_status": "unavailable_guest_preview",
            "provisional_syllabus": bool(
                _is_provisional(target_v.id, _tcode)
                or (src is not None and src.get("offering") is not None
                    and _is_provisional(src["offering"].curriculum_version_id, src.get("code") or ""))
            ),
            "target_syllabus_authority": _authority_by_key.get((target_v.id, _tcode)),
            "source_syllabus_authority": (
                _authority_by_key.get((src["offering"].curriculum_version_id, src.get("code") or ""))
                if src is not None and src.get("offering") is not None else None
            ),
        })

    # Policy gate (same engine; guest context — no verified records exist).
    # Parity with build_policy_context: only credit-bearing preliminary
    # passes count, each course code once (no audit/GPC inflation).
    passed_sources = [s for s in sources if s["grade_tier"] == "preliminary_pass"]
    _seen_codes: set[str] = set()
    _cb_passed = []
    for s in passed_sources:
        if s["code"] in _seen_codes:
            continue
        _seen_codes.add(s["code"])
        if classify_course(None, s["offering"])["category"] == "credit_bearing":
            _cb_passed.append(s)
    passed_sources = _cb_passed
    _guest_scale = resolve_grading_scale(db)
    ctx = {
        # Phase 4: min_grade semantics unsupported (same as case producer).
        "source_grade": None,
        "source_grade_basis": "insufficiently_specified_min_grade_semantics",
        "source_credits": sum(float(s["credits"] or 0) for s in passed_sources),
        "source_completion_year": source_v.year,
        "current_year": target_v.year or source_v.year,
        "student_completed_codes": [s["code"] for s in passed_sources],
        "student_has_verified_records": False,
        "programme": target_v.programme.name if target_v.programme else None,
        "institution": target_v.programme.university.name if target_v.programme and target_v.programme.university else None,
        "source_prerequisites_text": None,
        "grading_scale": _guest_scale,
    }
    institutions = [
        x for x in [
            target_v.programme.university.name if target_v.programme and target_v.programme.university else None,
            source_v.programme.university.name if source_v.programme and source_v.programme.university else None,
        ] if x
    ]
    rules = applicable_policy_rules_for(
        db,
        institutions=institutions,
        programme_name=ctx["programme"] or "",
    )
    policy = evaluate_rules(rules, ctx)
    policy_note = None
    if policy["overall_status"] == "insufficient_information" and not rules:
        policy_note = (
            "Institutional eligibility has not been established: no applicable "
            "policy is configured for this programme, so no eligibility "
            "decision can be made yet."
        )

    scale = resolve_grading_scale(db)
    sem_summaries = []
    for sem_no in sorted({s["semester"] for s in sources if s["semester"]}):
        graded = [
            (s["grade"], s["credits"])
            for s in sources
            if s["semester"] == sem_no and s["grade"] and (s["credits"] or 0) > 0
        ]
        res = compute_sgpa(graded, scale)
        sem_summaries.append({
            "semester": sem_no,
            "computed_sgpa": res["value"],
            "sgpa_status": res["status"],
            "grading_scale_status": res["grading_scale_status"],
        })

    # Shared-source accounting (same safeguard as the authenticated
    # preliminary assessment): flag rows whose previous subject also
    # matches another new subject; their candidate credits are pending
    # faculty allocation and are totalled separately.
    from collections import Counter as _Counter

    from app.services.ephemeral_matching import norm_code as _norm_code

    _use_counts = _Counter(
        _norm_code(s["source_course_code"])
        for s in subjects
        if s.get("source_course_code")
    )
    shared_pending = 0.0
    for s in subjects:
        _code = _norm_code(s.get("source_course_code"))
        s["shared_source_match"] = bool(_code and _use_counts.get(_code, 0) > 1)
        if s["shared_source_match"] and s["category"] in (
            "direct_transfer",
            "potential_transfer",
        ):
            shared_pending += float(s["credits"] or 0)

    def _sum(cat):
        return round(sum(s["credits"] for s in subjects if s["category"] == cat), 2)

    result = {
        "indicative": True,
        "disclaimer": (
            "Indicative estimate only — generated from your tapped grades for "
            "planning. This is not institutional approval and no credits are "
            "recognized until an authorized review of your marksheet."
        ),
        "source_version_id": source_v.id,
        "target_version_id": target_v.id,
        "completed_semester": body.completed_semester,
        "subjects": subjects,
        "totals": {
            "direct_transfer_credits": _sum("direct_transfer"),
            "potential_transfer_credits": _sum("potential_transfer"),
            "partial_bridge_credits": _sum("partial_bridge"),
            "new_subject_credits": _sum("new_subject_needed"),
            # Back-compat alias: previously these uncovered subjects were
            # mislabelled as bridge learning.
            "bridge_needed_credits": _sum("new_subject_needed"),
            "shared_source_pending_credits": round(shared_pending, 2),
            "insufficient_evidence_credits": _sum("insufficient_evidence"),
            "subjects_evaluated": len(subjects),
            "credits_officially_recognized": 0.0,
            "potential_credits_is_estimate": True,
        },
        "policy": {
            "overall_status": policy["overall_status"],
            "reason": policy.get("reason"),
            "note": policy_note,
            "blocking_failures": policy.get("blocking_failures", []),
        },
        "grading_scale_status": scale["status"],
        "semantic": {
            "requested": bool(body.semantic),
            "mode": "auto" if body.semantic else "lexical",
            "status": (matches[0].get("semantic_status") if matches else None),
        },
        "semester_summaries": sem_summaries,
    }
    # Pathway generation is isolated so a configuration/graph error cannot
    # take down the core credit estimate.
    try:
        result["pathways"] = _build_guest_pathways(db, body, result)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Guest pathway generation failed: %s", exc)
        result["pathways"] = {
            "error": "Pathway preview unavailable",
        }
    return result


def _guest_completed_codes(
    db: Session, body: GuestAssessmentIn
) -> list[str]:
    """Preliminary pass codes from the same grading service as guest output."""
    from app.services.grading_policy import recorded_pass_status, resolve_grading_scale

    source_v = db.get(CurriculumVersion, body.source_version_id)
    if source_v is None:
        return []
    valid_codes = {
        (offering.course_code or "").strip()
        for offering in (source_v.offerings or [])
        if offering.semester is not None
        and offering.semester.number <= body.completed_semester
    }
    scale = resolve_grading_scale(db)
    completed: list[str] = []
    for grade in body.grades:
        code = (grade.course_code or "").strip()
        letter = (grade.grade or "").strip().upper()
        if code in valid_codes and recorded_pass_status(letter, scale) == "pass":
            completed.append(code)
    return sorted(set(completed))


def _build_guest_pathways(
    db: Session,
    body: GuestAssessmentIn,
    assessment: dict[str, Any],
) -> dict[str, Any]:
    """Reuse the canonical pathway service with ephemeral guest context only."""
    from app.services.pathway_service import build_guest_pathway_recommendations

    source_v = db.get(CurriculumVersion, body.source_version_id)
    target_v = db.get(CurriculumVersion, body.target_version_id)
    if source_v is None or target_v is None:
        raise HTTPException(400, "Unknown curriculum version id")
    return build_guest_pathway_recommendations(
        db,
        subjects=assessment.get("subjects") or [],
        policy=assessment.get("policy") or {},
        source_version=source_v,
        target_version=target_v,
        completed_codes=_guest_completed_codes(db, body),
    )


@router.post("/guest-pathways")
def guest_pathways(body: GuestAssessmentIn, db: Session = Depends(get_db)):
    """Ephemeral preliminary pathway context for guests (no account required).

    This endpoint reuses the existing guest assessment context and the same
    canonical pathway service as registered students. It creates no case,
    evidence, assessment, recovery plan or other privileged record.
    """
    try:
        assessment = guest_assessment(body, db)
        pathways = assessment.get("pathways")
        if isinstance(pathways, dict) and "error" in pathways:
            # Pathway generation failed; return the error but don't 500.
            return {
                "indicative": True,
                "disclaimer": assessment.get("disclaimer"),
                "pathways": pathways,
            }
        return {
            "indicative": True,
            "disclaimer": assessment.get("disclaimer"),
            "pathways": pathways,
        }
    except HTTPException:
        # Validation errors (400) from the shared guest assessment keep their
        # status; they are not pathway-generation failures.
        raise
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Guest pathways endpoint failed: %s", exc)
        raise HTTPException(500, "Pathway generation failed")
