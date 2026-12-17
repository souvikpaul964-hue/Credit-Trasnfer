"""Eligibility summary + reviewer packet (student/preliminary, reviewer/final).

Paper order (Design & Development md): policy eligibility gate first, then
academic equivalence, competency gaps become bridge recommendations, and a
human reviewer (admin interim now, assigned faculty later) confirms. The
evaluation is computed deterministically from stored records — nothing is
invented: ungraded subjects stay "insufficient evidence", failed grades
never transfer, and generated target rows carry no grades.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.engines.semantic_engine import compare_texts, peek_model_status
from app.engines.workload_engine import compute_workload_compatibility
from app.models import (
    AcademicRecord,
    AcademicResultEvidence,
    Analysis,
    AnalysisPair,
    CaseDocument,
    CompetencyGap,
    CompetencyRequirement,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    PreliminaryGrade,
    StudentCase,
    SyllabusCourse,
    SyllabusModule,
    SyllabusOutcome,
    User,
)
from app.services.course_classification import (
    CREDIT_BEARING,
    GPC,
    MATCH_STRENGTH_CONTENT,
    MATCH_STRENGTH_PARTIAL,
    MATCH_STRENGTH_SLOT,
    MATCH_STRENGTH_STRONG,
    UNCLASSIFIED_ZERO_CREDIT,
    ZERO_CREDIT_AUDIT,
    canonical_from_analysis_recommendation,
    classify_course,
    classify_record,
    classify_transfer_subject,
)
from app.routers.documents import _store_path
from app.services.analysis_state import stored_analysis_validity
from app.services.curriculum_equivalence import _rows_for
from app.services.curriculum_pins import resolve_case_versions_detailed
from app.services.evolution_advisory import (
    build_case_evolution_advisory,
    build_preliminary_evolution_advisory,
)
from app.services.grade_evidence import FAIL_GRADES, case_grade_state, pass_status_for
from app.services.marksheet_ocr import extract_draft

router = APIRouter(tags=["eligibility"])

from app.services.grading_policy import PROTOTYPE_POINTS as GRADE_POINTS
from app.services.grading_policy import compute_sgpa, resolve_grading_scale


from app.services.ephemeral_matching import match_targets as _match_targets
from app.services.ephemeral_matching import norm_code as _norm
from app.services.ephemeral_matching import syllabus_tokens as _syllabus_tokens
from app.services.ephemeral_matching import title_tokens as _title_tokens


def _offering(db: Session, cv: CourseVersion | None):
    if cv is None or not cv.curriculum_offering_id:
        return None
    return db.get(CurriculumCourse, cv.curriculum_offering_id)


def _year_of(db: Session, cv: CourseVersion | None) -> int | None:
    off = _offering(db, cv)
    if off is not None and off.curriculum_version is not None and off.curriculum_version.year:
        return int(off.curriculum_version.year)
    m = re.search(r"(20\d{2})", str(getattr(cv, "curriculum_version", "") or ""))
    return int(m.group(1)) if m else None


def _sem_of(db: Session, cv: CourseVersion | None) -> int | None:
    off = _offering(db, cv)
    if off is None or off.semester is None:
        return None
    return off.semester.number


def _source_rows(db: Session, case_id: int) -> list[dict]:
    rows = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "source")
        .all()
    )
    prelims = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case_id)
        .all()
    )
    prelim_by_record = {p.academic_record_id: p for p in prelims if p.academic_record_id}
    prelim_by_code = {_norm(p.course_code): p for p in prelims}
    out = []
    for r in rows:
        cv = r.course_version
        course = getattr(cv, "course", None) if cv else None
        off = _offering(db, cv)
        ev = r.evidence
        prelim = prelim_by_record.get(r.id) or prelim_by_code.get(
            _norm(getattr(course, "course_code", "") or "")
        )
        # Phase 2B canonical grade tier (shared with student-gap + Analysis
        # via grade_evidence.case_grade_state): verified evidence >
        # transcribed evidence (pending) > this student's preliminary entry.
        # CourseVersion.grade is a shared curriculum field and is NEVER read
        # as a student's grade anywhere.
        _state = case_grade_state(
            r,
            ev,
            prelim.grade if prelim is not None else None,
            prelim.source if prelim is not None else None,
        )
        grade, grade_source = _state["grade"], _state["grade_source"]
        out.append(
            {
                "record": r,
                "cv": cv,
                "offering": off,
                "offering_id": off.id if off else None,
                # Phase 3: version-specific offering metadata wins over the
                # shared catalogue Course record (no title/code drift).
                "code": (off.course_code if off else None)
                or getattr(course, "course_code", "") or "",
                "title": (off.course_name if off else None)
                or getattr(course, "title", "") or "",
                "credits": float(cv.credits) if cv and cv.credits is not None else None,
                "semester": _sem_of(db, cv),
                "year": _year_of(db, cv),
                "grade": grade,
                "grade_source": grade_source,
                "grade_tier": _state["grade_tier"],
                "verified_pass": _state["verified_pass"],
                "pass_status": pass_status_for(grade),
                "verified": bool(r.verified),
                "has_evidence": ev is not None,
            }
        )
    return out


def compute_eligibility(db: Session, case: StudentCase, *, semantic: bool = False) -> dict:
    """Preliminary assessment. ``semantic=True`` is the EXPLICIT detailed
    assessment (student clicks it): title/syllabus meaning comparisons use
    the shared semantic engine (embeddings when available, labelled lexical
    fallback) plus suggested-only outcome mappings. The default dashboard
    path (semantic=False) never loads the model."""
    sources = _source_rows(db, case.id)
    syllabus_cache: dict = {}

    years = [s["year"] for s in sources if s["year"]]
    source_year = Counter(years).most_common(1)[0][0] if years else None
    completed = max([s["semester"] for s in sources if s["semester"]] or [0])
    join_semester = completed + 1

    # Phase 3: explicit DB-id pins first (importing a newer curriculum can
    # never retarget a pinned case); legacy label/latest resolution only
    # for unpinned cases via the shared resolver.
    source_version, target_version, _resolve_via = resolve_case_versions_detailed(db, case)
    if source_version is not None:
        source_year = int(source_version.year) if source_version.year else source_year
    target_year = int(target_version.year) if target_version is not None and target_version.year else None
    programme_id = source_version.programme_id if source_version is not None else None
    if programme_id is None:
        for s in sources:
            off = s.get("offering")
            if off is not None and off.curriculum_version is not None:
                programme_id = off.curriculum_version.programme_id
                break

    target_offerings: list[CurriculumCourse] = []
    if target_version is not None and completed > 0:
        target_offerings = [
            o
            for o in target_version.offerings
            if o.semester is not None and o.semester.number <= completed
        ]
        target_offerings.sort(key=lambda o: (o.semester.number, o.course_code))

    # Academic Policy Engine gate (paper §III-B): DB rules when present.
    # No applicable rules -> insufficient_information (never an implicit
    # pass). Computed BEFORE stored-analysis surfacing so the validity
    # guard can pin the run against the currently applicable policy.
    try:
        from app.engines.policy_engine import evaluate_rules
        from app.services.analysis_service import (
            _get_settings,
            applicable_policy_rules,
            build_policy_context,
        )

        _settings_now = _get_settings(db)
        _rules_now = applicable_policy_rules(db, case)
        _policy_full = evaluate_rules(
            _rules_now, build_policy_context(db, case)
        )
        policy_block = {
            "overall_status": _policy_full.get("overall_status"),
            "reason": _policy_full.get("reason"),
            "policy_version": _policy_full.get("policy_version"),
            "blocking_failures": _policy_full.get("blocking_failures", []),
            "results": [
                {
                    "rule_code": r.get("rule_code"),
                    "name": r.get("rule_name"),
                    "status": r.get("status"),
                    "explanation": r.get("explanation"),
                    "mandatory": r.get("mandatory"),
                }
                for r in _policy_full.get("results", [])
            ],
        }
    except Exception as exc:  # never break the preliminary view on policy errors
        _settings_now = {}
        _rules_now = []
        policy_block = {
            "overall_status": "insufficient_information",
            "reason": f"Policy check unavailable: {exc}",
            "policy_version": None,
            "blocking_failures": [],
            "results": [],
        }

    # Latest full-analysis pairs: the single source for Eq.3/Eq.4/Eq.5/Eq.6/
    # Eq.7 surfacing — but ONLY when the stored run still matches this
    # case's current inputs (Phase 2B stale guard). A mismatched run is
    # reported stale/unavailable with reasons and NEVER silently reused;
    # nothing here mutates official analysis records.
    analysis_map: dict[tuple[str, str], AnalysisPair] = {}
    latest_analysis = (
        db.query(Analysis)
        .filter(Analysis.case_id == case.id)
        .order_by(Analysis.created_at.desc(), Analysis.id.desc())
        .first()
    )
    # Peek only (Phase 3 §7): a dashboard open must never load SBERT weights.
    _peek = peek_model_status()
    _current_semantic_method = _peek["semantic_method"]
    _semantic_authoritative = bool(
        _peek.get("model_loaded") or _peek.get("sbert_import_error")
    )
    from app.services.analysis_state import (
        analysis_input_fingerprint,
        settings_fingerprint,
    )

    _cur_settings_fp = settings_fingerprint(_settings_now) if _settings_now else None
    _cur_input_fp = None
    if _settings_now and latest_analysis is not None and getattr(latest_analysis, "input_fingerprint", None):
        try:
            _cur_input_fp = analysis_input_fingerprint(
                db,
                case,
                source_version_id=source_version.id if source_version else None,
                target_version_id=target_version.id if target_version else None,
                settings=_settings_now,
                policy_rules=_rules_now,
            )
        except Exception:
            _cur_input_fp = None
    _validity = stored_analysis_validity(
        db,
        case,
        latest_analysis,
        source_version=source_version,
        target_version=target_version,
        current_policy_version=policy_block.get("policy_version"),
        current_semantic_method=_current_semantic_method,
        current_semantic_authoritative=_semantic_authoritative,
        current_input_fingerprint=_cur_input_fp,
        current_settings_fingerprint=_cur_settings_fp,
    )
    analysis_valid = bool(_validity["valid"])
    _pair_skip_reasons: list[str] = []
    if latest_analysis is not None and analysis_valid:
        # Per-pair settings pin: Eq.5 effective weights + semantic method
        # must still match current settings/method, else that pair is stale.
        try:
            from app.engines.equations import normalize_weights

            _wnorm = normalize_weights(_settings_now.get("equivalence_weights") or {})
            _effective_now = (
                _wnorm.inputs.get("effective_weights")
                if _wnorm.status.value == "ok"
                else None
            )
        except Exception:
            _effective_now = None
        for _pair in latest_analysis.pairs or []:
            if not (_pair.source_code and _pair.target_code):
                continue
            _skip = False
            try:
                _sem = json.loads(_pair.semantic_json or "{}")
            except (TypeError, ValueError):
                _sem = {}
            if (
                _semantic_authoritative
                and _sem.get("method")
                and _sem["method"] != _current_semantic_method
            ):
                _skip = True
            if _effective_now is not None:
                try:
                    _eqj = json.loads(_pair.equivalence_json or "{}")
                    _eff_stored = ((_eqj.get("equation5") or {}).get("inputs") or {}).get(
                        "effective_weights"
                    )
                except (TypeError, ValueError):
                    _eff_stored = None
                if _eff_stored:
                    _rounded_stored = {
                        k: round(float(v), 6) for k, v in _eff_stored.items()
                    }
                    _rounded_now = {
                        k: round(float(v), 6) for k, v in _effective_now.items()
                    }
                    if _rounded_stored != _rounded_now:
                        _skip = True
            if _skip:
                _pair_skip_reasons.append("pair_settings_or_method_changed")
                continue
            analysis_map[(_norm(_pair.source_code), _norm(_pair.target_code))] = _pair
    analysis_summary = {
        "available": bool(analysis_map),
        "valid": analysis_valid,
        "analysis_id": latest_analysis.id if latest_analysis is not None else None,
        "stale": None
        if latest_analysis is None
        else not analysis_valid,
        "reasons": list(_validity["reasons"]) + sorted(set(_pair_skip_reasons)),
        "pairs_matched": len(analysis_map),
        "semantic_method": _current_semantic_method,
    }

    # Eq.6/Eq.7 inputs: stored gaps ONLY from the validity-checked latest
    # run (Phase 2B) — stale-run gaps are never surfaced as current.
    # Release gate: gaps attached to illustrative-demo competencies
    # (advisory-pipeline synthesis) never surface in the student view.
    _valid_gap_rows: list = []
    _gap_priority_by_cv: dict[int, float] = {}
    if analysis_valid and latest_analysis is not None:
        _raw_gap_rows = (
            db.query(CompetencyGap)
            .filter(
                CompetencyGap.case_id == case.id,
                CompetencyGap.analysis_id == latest_analysis.id,
            )
            .all()
        )
        _valid_gap_rows = [
            _g
            for _g in _raw_gap_rows
            if getattr(case, "is_illustrative_demo", False)
            or not (
                _g.competency is not None
                and getattr(_g.competency, "is_illustrative_demo", False)
            )
        ]
        for _g in _valid_gap_rows:
            if _g.priority_score is None or not _g.requirement_id:
                continue
            _req = db.get(CompetencyRequirement, _g.requirement_id)
            if _req is None:
                continue
            _prev = _gap_priority_by_cv.get(_req.course_version_id)
            if _prev is None or float(_g.priority_score) > _prev:
                _gap_priority_by_cv[_req.course_version_id] = float(_g.priority_score)

    # Phase 3 centralized thresholds (values preserved from prototypes).
    try:
        _ct = _settings_now.get("content_token_thresholds") or {}
        _content_potential = float(_ct.get("potential_min", 0.60))
        _content_partial = float(_ct.get("partial_min", 0.35))
        _pt = _settings_now.get("pairing_thresholds") or {}
        _semantic_strong = float(_pt.get("strong", 0.90))
    except (TypeError, ValueError):
        _content_potential, _content_partial, _semantic_strong = 0.60, 0.35, 0.90

    subjects: list[dict] = []
    extra_codes = {_norm(s["code"]) for s in sources}
    earned_verified = 0.0
    earned_recorded_scale_unavailable = 0.0
    earned_preliminary = 0.0
    transferable = 0.0
    potential_credits = 0.0
    bridge_credits = 0.0
    new_subject_credits = 0.0
    pending_credits = 0.0
    _matched_source_codes: list[str | None] = []
    # Phase 3 §7: prefetch target course versions once (no per-subject N+1).
    _cv_by_offering: dict[int, CourseVersion] = {}
    if target_offerings:
        for _cv in (
            db.query(CourseVersion)
            .filter(CourseVersion.curriculum_offering_id.in_([o.id for o in target_offerings]))
            .all()
        ):
            _cv_by_offering[_cv.curriculum_offering_id] = _cv

    # Phase 3 shared ephemeral matcher (same service the guest preview uses;
    # persisted mappings via curriculum_equivalence._rows_for inside it).
    _matches = _match_targets(
        db,
        sources=sources,
        target_offerings=target_offerings,
        source_version=source_version,
        target_version=target_version,
        settings=_settings_now,
        target_cv_by_offering=_cv_by_offering,
        semantic_mode="auto" if semantic else "lexical",
    )
    _completed_codes = [
        s["code"] for s in sources
        if s.get("grade_tier") in ("verified_pass", "transcribed_pass", "preliminary_pass")
    ]
    _coverage_thr = float((_settings_now or {}).get("coverage_threshold") or 0.75)
    for o, _m in zip(target_offerings, _matches):
        tcode = (o.course_code or "").strip()
        norm = _norm(tcode)
        tcredits = float(o.credits or 0)
        cls = classify_course(None, o)
        cls_cat = cls["category"]
        src = _m["src"]
        matched_by = _m["matched_by"]
        map_class = _m["map_classification"]
        subset_kind = _m["subset_kind"]
        content_coverage = _m["content_coverage"]
        title_semantic_method = _m["title_semantic_method"]
        title_semantic_score = _m["title_semantic_score"]
        # --- Phase 2B canonical facts (shared classifier inputs) ---
        # Exploratory syllabus token overlap (labelled metric only; NEVER
        # Equation 3 and never sufficient for confirmed equivalence).
        exploratory_overlap = None
        if src is not None and target_version is not None:
            _tt = _syllabus_tokens(db, target_version.id, tcode, syllabus_cache)
            _coff0 = src.get("offering")
            _st0 = (
                _syllabus_tokens(db, _coff0.curriculum_version_id, _coff0.course_code, syllabus_cache)
                if _coff0 else set()
            )
            if _tt and _st0:
                exploratory_overlap = round(len(_tt & _st0) / len(_tt), 6)
        # Content/outcome gap facts (same evidence the old pass-branch used).
        outcome_issues: list[str] = []
        target_cv = None
        if src is not None and src.get("grade_tier") in (
            "verified_pass", "transcribed_pass", "preliminary_pass",
        ):
            if map_class in ("partial_match", "weak_match"):
                outcome_issues.append("The new subject's topics differ from your old subject.")
            target_cv = _cv_by_offering.get(o.id)
            if target_cv is not None and src["cv"] is not None:
                t_out = {x.outcome_code for x in (target_cv.outcomes or [])}
                s_out = {x.outcome_code for x in (src["cv"].outcomes or [])}
                if t_out and not t_out.issubset(s_out):
                    outcome_issues.append("Some topics in the new subject are new for you.")
            if (
                target_version is not None
                and matched_by in ("same_code", "exact_title", "mapping", "semantic_strong")
                and exploratory_overlap is not None
            ):
                if exploratory_overlap < _content_partial:
                    outcome_issues.append("Syllabus content differs from your old subject.")
                elif exploratory_overlap < _content_potential:
                    outcome_issues.append("Some topics in the new subject are new for you.")
        _has_content_gap = bool(outcome_issues) or (
            matched_by == "partial_title" and subset_kind == "partial"
        )
        if matched_by == "mapping":
            match_strength = (
                MATCH_STRENGTH_STRONG
                if map_class in (None, "strong_match", "exact_match")
                else MATCH_STRENGTH_PARTIAL
            )
        elif matched_by in ("same_code", "exact_title", "semantic_strong"):
            match_strength = MATCH_STRENGTH_STRONG
        elif matched_by == "content":
            match_strength = MATCH_STRENGTH_CONTENT
        elif matched_by == "slot":
            match_strength = MATCH_STRENGTH_SLOT
        elif matched_by in ("similar_title", "partial_title"):
            match_strength = MATCH_STRENGTH_PARTIAL
        else:
            match_strength = None
        _credit_differs = (
            src is not None
            and (src["credits"] is None or abs(src["credits"] - tcredits) > 0.01)
        )
        _canon = classify_transfer_subject(
            target_classification=cls_cat,
            matched=src is not None,
            grade_tier=src.get("grade_tier", "missing") if src else "missing",
            match_strength=match_strength,
            has_content_gap=_has_content_gap,
            content_token_coverage=content_coverage if matched_by == "content" else None,
            credit_differs=_credit_differs,
            content_potential_min=_content_potential,
            content_partial_min=_content_partial,
        )
        row = {
            "course_code": tcode,
            "target_course_version_id": (_cv_by_offering.get(o.id).id if _cv_by_offering.get(o.id) else None),
            "title": o.course_name,
            "credits": tcredits,
            "semester": o.semester.number if o.semester else None,
            "source_grade": src["grade"] if src else None,
            "grade_source": src.get("grade_source") if src else None,
            "source_credits": src["credits"] if src else None,
            "classification": cls_cat,
            "classification_label": cls["category_label"],
            "category": _canon["presentation_category"],
            "canonical_status": _canon["canonical_status"],
            "confidence": _canon["confidence"],
            "reason": "",
            "confirmed": False,
            "requires_faculty_review": True,
            "stage": "preliminary",
            "matched_by": matched_by,
            "title_semantic_method": title_semantic_method,
            "title_semantic_score": title_semantic_score,
            "syllabus_semantic_score": _m.get("syllabus_semantic_score"),
            "syllabus_semantic_method": _m.get("syllabus_semantic_method"),
            "syllabus_semantic_status": _m.get("syllabus_semantic_status"),
            "semantic_status": _m.get("semantic_status"),
            "semantic_mode": "auto" if semantic else "lexical",
            "outcome_suggestions": None,
            "outcome_suggestions_status": "unavailable_not_requested" if not semantic else "unavailable",
            "cognitive_suggestion": None,
            "prerequisite_preliminary": None,
            "exploratory_token_overlap": exploratory_overlap,
            "eq3_coverage": None,
            "eq3_status": "unavailable_no_valid_analysis_run",
            "eq4_gap": None,
            "eq4_status": "unavailable_no_valid_analysis_run",
            "recovery_priority": None,
            "eq7_status": "unavailable_no_qualified_gaps",
            "bridge_priority_rank": None,
        }
        # Provisional (reconstructed) syllabus evidence must stay visibly
        # provisional in student-facing results.
        _syl_auth_row = (
            db.query(SyllabusCourse.authority_class)
            .filter(SyllabusCourse.curriculum_course_id == o.id)
            .first()
        )
        row["provisional_syllabus"] = bool(
            _syl_auth_row
            and _syl_auth_row[0]
            and str(_syl_auth_row[0]).startswith("ai_reconstructed")
        )
        # Source-side provenance (Phase 1): both sides may be reconstructed;
        # the student-facing provisional notice must reflect either side.
        row["source_provisional_syllabus"] = False
        if src is not None and src.get("offering") is not None:
            _src_auth_row = (
                db.query(SyllabusCourse.authority_class)
                .filter(SyllabusCourse.curriculum_course_id == src["offering"].id)
                .first()
            )
            row["source_provisional_syllabus"] = bool(
                _src_auth_row
                and _src_auth_row[0]
                and str(_src_auth_row[0]).startswith("ai_reconstructed")
            )
        # Zero-credit completion evidence (Phase 1 + release gate):
        # completion is NEVER inferred from the credit value, and a
        # recorded grade alone does not establish *confirmed* completion
        # when no authorized grading/completion rules exist. The enum
        # therefore names the EVIDENCE state only; confirming completion
        # remains a faculty/institutional act.
        if cls_cat in (GPC, ZERO_CREDIT_AUDIT, UNCLASSIFIED_ZERO_CREDIT):
            _tier = src.get("grade_tier") if src else None
            if src is None:
                row["zero_credit_completion"] = "no_matched_previous_subject"
            elif _tier == "verified_pass":
                row["zero_credit_completion"] = "verified_grade_evidence"
            elif _tier == "transcribed_pass":
                row["zero_credit_completion"] = "recorded_grade_evidence"
            elif _tier == "preliminary_pass":
                row["zero_credit_completion"] = "recorded_unverified_grade_evidence"
            elif _tier == "fail":
                row["zero_credit_completion"] = "recorded_fail_grade"
            else:
                row["zero_credit_completion"] = "matched_no_grade_evidence"
        else:
            row["zero_credit_completion"] = "not_applicable"
        if cls_cat == GPC:
            row.update(category="gpc", reason="Qualifying subject — no transfer credit.")
        elif cls_cat == ZERO_CREDIT_AUDIT:
            row.update(category="audit", reason="Audit subject — no credit to transfer.")
        elif cls_cat == UNCLASSIFIED_ZERO_CREDIT:
            row.update(
                category="unclassified_zero_credit",
                confidence="medium",
                reason="Zero-credit subject — office will confirm its type.",
            )
        elif _canon["presentation_category"] == "new_subject_needed":
            row.update(
                category="new_subject_needed",
                confidence="medium",
                reason="No matching subject found in your previous studies yet. This looks like a new subject to study — faculty will confirm the requirement.",
            )
            new_subject_credits += tcredits
        elif _canon["presentation_category"] == "insufficient_evidence":
            row.update(
                category="insufficient_evidence",
                confidence="medium",
                reason="Grade not checked yet. Office will verify from your marksheet.",
            )
            pending_credits += tcredits
        elif _canon["presentation_category"] == "not_equivalent":
            row.update(
                category="not_equivalent",
                reason=f"Grade is {src['grade']} (fail) — this subject cannot transfer yet.",
            )
        else:
            # Passed matched subject. Classification already decided by the
            # shared canonical classifier above (_canon); this branch only
            # attaches the student-facing reason + credit accumulation for
            # that category. Credit-value differences alone do NOT mean a
            # bridge course — only topic/outcome gaps are bridge territory.
            if _canon["presentation_category"] == "partial_bridge" and matched_by != "content":
                reasons = list(outcome_issues) or [
                    "Part of this subject is new compared to your old subject."
                ]
                row.update(
                    category="partial_bridge",
                    confidence="medium",
                    reason=" ".join(reasons) + " Bridge course recommended.",
                )
                bridge_credits += tcredits
            elif _canon["presentation_category"] == "partial_bridge":
                pct = round(content_coverage * 100)
                row.update(
                    category="partial_bridge",
                    confidence="medium",
                    reason=(
                        f"Partly matches your old subject ({src['code']}) — "
                        f"{pct}% topic overlap. Bridge course recommended for the rest."
                    ),
                )
                bridge_credits += tcredits
            elif matched_by == "content":
                pct = round(content_coverage * 100)
                row.update(
                    category="potential_transfer",
                    confidence="medium",
                    reason=(
                        f"Content matches your old subject ({src['code']}) — "
                        f"{pct}% topic overlap. Office will confirm."
                    ),
                )
                pending_credits += tcredits
                potential_credits += tcredits
            elif matched_by == "slot":
                row.update(
                    category="potential_transfer",
                    confidence="low",
                    reason=(
                        f"Similar subject in same semester ({src['code']}). "
                        "Office will confirm content."
                    ),
                )
                pending_credits += tcredits
                potential_credits += tcredits
            elif matched_by in ("similar_title", "partial_title"):
                row.update(
                    category="potential_transfer",
                    confidence="medium",
                    reason=(
                        f"Similar subject found in your old course ({src['code']}). "
                        "Office will confirm."
                    ),
                )
                pending_credits += tcredits
                potential_credits += tcredits
            elif _credit_differs:
                row.update(
                    category="potential_transfer",
                    confidence="medium",
                    reason=(
                        f"Same subject found in the new course, but credits differ "
                        f"(old {src['credits']}, new {tcredits}). Office will confirm."
                    ),
                )
                pending_credits += tcredits
                potential_credits += tcredits
            else:
                row.update(
                    category="direct_transfer",
                    reason=(
                        f"Same subject in the new course (new code {tcode})."
                        if matched_by == "exact_title"
                        else "Same subject and credits in the new course."
                    ),
                )
                transferable += tcredits
        # Preliminary LO/prerequisite signals from existing engines (Phase 3
        # final): prerequisite compatibility always (pure text evidence);
        # outcome SUGGESTIONS + Bloom-over-suggestions only in the explicit
        # semantic assessment. Suggestions never adjudicate mappings or
        # produce Eq.3 values — eq3 fields below stay stored-run-only.
        if src is not None:
            from app.services.ephemeral_matching import preliminary_outcome_evidence

            _ev = preliminary_outcome_evidence(
                src.get("cv"), _cv_by_offering.get(o.id),
                _completed_codes, semantic=semantic,
                coverage_threshold=_coverage_thr,
            )
            row["prerequisite_preliminary"] = _ev.get("prerequisite")
            if _ev.get("outcome_suggestions") is not None:
                row["outcome_suggestions"] = _ev["outcome_suggestions"]
                row["outcome_suggestions_status"] = "suggested_not_adjudicated"
            elif semantic:
                row["outcome_suggestions_status"] = "unavailable_no_outcome_evidence"
            row["cognitive_suggestion"] = _ev.get("cognitive")
        # Phase 4 final gate: pre-submission curriculum evolution. ONLY in
        # the explicit detailed comparison (semantic=True) and ONLY when no
        # valid stored faculty analysis covers this pair. Ephemeral: the
        # canonical engine computes evidence, nothing is persisted, and the
        # result is labelled preliminary (never a privileged analysis).
        # Dashboard GETs (semantic=False) never reach this branch and never
        # load the semantic model for evolution.
        row["evolution_preliminary"] = None
        _stored_pair = analysis_map.get((_norm(src["code"]), norm)) if src else None
        if semantic and src is not None and _stored_pair is None:
            _tcv_evo = _cv_by_offering.get(o.id)
            _scv_evo = src.get("cv")
            if _scv_evo is not None and _tcv_evo is not None:
                try:
                    from app.services.analysis_service import _compute_evolution_evidence

                    _payload = _compute_evolution_evidence(db, _scv_evo, _tcv_evo)
                    row["evolution_preliminary"] = build_preliminary_evolution_advisory(_payload)
                except Exception:
                    row["evolution_preliminary"] = build_preliminary_evolution_advisory(
                        {"skipped_reason": "computation_error"}
                    )
        # Eq.1 workload (ephemeral from stored hours) + Eq.3/Eq.4/Eq.5 from
        # the validity-checked latest analysis run only (single source,
        # never fabricated; stale runs surface explicit unavailable states).
        row["workload_compatibility"] = None
        row["eq5_score"] = None
        row["eq5_status"] = None
        row["analysis_recommendation"] = None
        row["analysis_canonical_status"] = None
        row["analysis_semantic_method"] = None
        row["eq1_status"] = "unavailable_no_workload_hours"
        _pair = analysis_map.get((_norm(src["code"]), norm)) if src else None
        if _pair is not None:
            row["eq5_score"] = _pair.eq5_score
            row["eq5_status"] = _pair.eq5_status
            row["analysis_recommendation"] = _pair.recommendation_category
            row["analysis_canonical_status"] = canonical_from_analysis_recommendation(
                _pair.recommendation_category, _pair.pair_status
            )
            try:
                _wj = json.loads(_pair.workload_json or "{}")
            except (TypeError, ValueError):
                _wj = {}
            if _wj.get("status") == "ok" and _wj.get("value") is not None:
                row["workload_compatibility"] = float(_wj["value"])
                row["eq1_status"] = "ok"
            else:
                row["eq1_status"] = _wj.get("status") or "insufficient_evidence"
            try:
                _sem_p = json.loads(_pair.semantic_json or "{}")
            except (TypeError, ValueError):
                _sem_p = {}
            row["analysis_semantic_method"] = _sem_p.get("method")
            # Eq.3 weighted coverage + Eq.4 gap: stored values only, and
            # only when the stored coverage computation actually succeeded.
            try:
                _cov_p = json.loads(_pair.coverage_json or "{}")
            except (TypeError, ValueError):
                _cov_p = {}
            _eq3 = _cov_p.get("equation3") or {}
            _eq4 = _cov_p.get("equation4") or {}
            if _cov_p.get("status") == "ok" and _eq3.get("value") is not None:
                row["eq3_coverage"] = float(_eq3["value"])
                row["eq3_status"] = "ok"
            else:
                row["eq3_status"] = _cov_p.get("status") or "insufficient_evidence"
                row["eq3_coverage"] = None
            if _eq4.get("status") == "ok" and _eq4.get("value") is not None:
                row["eq4_gap"] = float(_eq4["value"])
                row["eq4_status"] = "ok"
            else:
                row["eq4_status"] = _eq4.get("status") or row["eq3_status"]
                row["eq4_gap"] = None
        if (
            row["workload_compatibility"] is None
            and src is not None
            and src.get("cv") is not None
        ):
            _tcv = _cv_by_offering.get(o.id)
            if _tcv is not None:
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

                _wres = compute_workload_compatibility(_vdict(src["cv"]), _vdict(_tcv))
                if _wres.get("status") == "ok" and _wres.get("value") is not None:
                    row["workload_compatibility"] = float(_wres["value"])
                    row["eq1_status"] = "ok"
                else:
                    row["eq1_status"] = _wres.get("status") or "insufficient_evidence"
        # Eq.7 recovery priority for this target course version (stored
        # gaps from the validity-checked run only; else explicit unavailable).
        _prio_cv = target_cv
        if _prio_cv is None:
            _prio_cv = _cv_by_offering.get(o.id)
        if _prio_cv is not None and _prio_cv.id in _gap_priority_by_cv:
            row["recovery_priority"] = _gap_priority_by_cv[_prio_cv.id]
            row["eq7_status"] = "ok"
        subjects.append(row)
        _matched_source_codes.append(_norm(src["code"]) if src else None)
        extra_codes.discard(_norm(src["code"]) if src else norm)

    # Shared-source accounting (Phase 1): one previous subject may be a
    # candidate for several new subjects (legitimate split hypothesis), but
    # its target credits must not be silently summed as if each were
    # independently earned. Flag every affected row and total the candidate
    # target credits pending faculty allocation — no allocation cap invented.
    _source_use_counts = Counter(c for c in _matched_source_codes if c)
    shared_source_pending_credits = 0.0
    for _row, _code in zip(subjects, _matched_source_codes):
        _shared = bool(_code and _source_use_counts.get(_code, 0) > 1)
        _row["shared_source_match"] = _shared
        _row["shared_source_use_count"] = _source_use_counts.get(_code, 0) if _code else 0
        if _shared and _row["category"] in ("direct_transfer", "potential_transfer"):
            shared_source_pending_credits += float(_row["credits"] or 0)
            if "also matches another new subject" not in _row["reason"]:
                _row["reason"] += (
                    " This previous subject also matches another new subject "
                    "— faculty will decide how it counts."
                )

    # Eq.7 bridge ordering: qualified stored gaps (valid run only) rank
    # bridge/partial subjects; without them semester order stands and the
    # rank stays None (explicitly unavailable, never invented).
    # Recovery ordering (Eq.7): gap-bearing partial-match AND uncovered
    # subjects are ordered for recovery attention. Ordering does not make
    # an uncovered subject "bridge learning" — totals/categories stay
    # separate above.
    _bridge_subjects = [
        s for s in subjects if s["category"] in ("partial_bridge", "new_subject_needed")
    ]
    if any(s["recovery_priority"] is not None for s in _bridge_subjects):
        _ranked = sorted(
            _bridge_subjects,
            key=lambda s: (
                0 if s["recovery_priority"] is not None else 1,
                -(s["recovery_priority"] or 0.0),
                s["semester"] if s["semester"] is not None else 99,
                s["course_code"],
            ),
        )
        for _rank, _s in enumerate(_ranked, start=1):
            _s["bridge_priority_rank"] = _rank

    # Earned credits guardrail (student_gap_service): only CREDIT_BEARING
    # classifications count; verified evidence and preliminary/transcribed
    # tiers are totalled separately and never merged into one "earned"
    # number. Summed over SOURCE records once each, so split/merge
    # mappings never double-count earned source credits.
    # Phase 2 grading gate: verified earned credits may only be totalled
    # under an established (authorized) grading scale. With no established
    # scale, verified-evidence credits are reported separately as recorded
    # grades whose passing status is not yet authoritatively defined —
    # never silently counted as verified earned credits.
    _scale_established = bool(resolve_grading_scale(db).get("established"))
    _earned_cv_seen: set[int] = set()
    for s in sources:
        if s["pass_status"] == "pass" and s["credits"]:
            if classify_record(db, s["record"])["category"] != CREDIT_BEARING:
                continue
            # Phase 4 §5: repeated attempts at the same course version count
            # earned credits once (never per attempt/record).
            _cv_id = s["record"].course_version_id
            if _cv_id in _earned_cv_seen:
                continue
            _earned_cv_seen.add(_cv_id)
            if s.get("grade_source") == "verified_evidence":
                if _scale_established:
                    earned_verified += float(s["credits"])
                else:
                    earned_recorded_scale_unavailable += float(s["credits"])
            elif s.get("grade_source") in ("preliminary", "transcribed_evidence"):
                earned_preliminary += float(s["credits"])

    extra = [
        {
            "course_code": s["code"],
            "title": s["title"],
            "credits": s["credits"],
            "semester": s["semester"],
            "grade": s["grade"],
        }
        for s in sources
        if _norm(s["code"]) in extra_codes and (s["credits"] or 0) > 0
    ]

    # Per-semester SGPA via the central grading policy. Until an authorized
    # admin establishes the institutional scale, SGPA is explicitly
    # unavailable (never computed from unverified prototype assumptions).
    _grading_scale = resolve_grading_scale(db)
    sem_summaries = []
    for sem_no in sorted({s["semester"] for s in sources if s["semester"]}):
        graded = [
            s
            for s in sources
            if s["semester"] == sem_no
            and s["grade"]
            and (s["credits"] or 0) > 0
        ]
        _sgpa_res = compute_sgpa(
            [(s["grade"], s["credits"]) for s in graded], _grading_scale
        )
        sem_summaries.append(
            {
                "semester": sem_no,
                "subjects": len([s for s in sources if s["semester"] == sem_no]),
                "graded": len(graded),
                "computed_sgpa": _sgpa_res["value"],
                "sgpa_status": _sgpa_res["status"],
                "grading_scale_status": _sgpa_res["grading_scale_status"],
            }
        )

    doc_count = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case.id, CaseDocument.doc_type == "marksheet")
        .count()
    )
    ev_count = sum(1 for s in sources if s["has_evidence"])
    graded_n = sum(1 for s in sources if s["grade"])
    failed = [s for s in sources if s["pass_status"] == "fail"]

    if failed:
        passed_status = "fail"
        passed_detail = f"{len(failed)} subject(s) have a fail grade."
    elif graded_n:
        passed_status = "pass"
        passed_detail = f"{graded_n} subject(s) graded pass so far."
    else:
        passed_status = "pending"
        passed_detail = "No grades checked yet."

    checklist = [
        {"key": "passed_subjects", "label": "Passed your subjects",
         "status": passed_status, "detail": passed_detail},
        {"key": "credits_earned", "label": "Credits you have earned",
         "status": "pass" if earned_verified > 0 else "pending",
         "detail": (
             f"{earned_verified:g} verified credits"
             + (f" (+{earned_preliminary:g} from your entries, not yet verified)" if earned_preliminary else "")
             + "."
         )},
        {"key": "marksheet_uploaded", "label": "Marksheet uploaded",
         "status": "pass" if doc_count or ev_count else "pending",
         "detail": f"{doc_count} marksheet file(s) uploaded."},
        {"key": "grades_verified", "label": "Office checked your grades",
         "status": "pass" if graded_n and ev_count >= graded_n else "pending",
         "detail": f"{ev_count} of {graded_n} graded subject(s) have office evidence."},
        {"key": "course_progress", "label": "Course progress",
         "status": "pass" if completed >= 1 else "pending",
         "detail": f"Completed Semester {completed}." if completed else "No semester completed yet."},
    ]

    # policy_block computed above (before stored-analysis validity pinning).
    if any(c["status"] == "fail" for c in checklist) or policy_block["overall_status"] == "not_eligible":
        overall = "not_eligible_yet"
    elif (
        any(
            s["category"]
            in ("insufficient_evidence", "potential_transfer", "partial_bridge", "new_subject_needed")
            for s in subjects
        )
        or any(c["status"] == "pending" for c in checklist)
        or policy_block["overall_status"] in ("requires_review", "insufficient_information")
    ):
        overall = "preliminary"
    else:
        overall = "eligible"

    _priorities = [
        g.priority_score for g in _valid_gap_rows if g.priority_score is not None
    ]
    competency_gaps = {
        "available": bool(_valid_gap_rows),
        "count": len(_valid_gap_rows),
        "max_priority": max(_priorities) if _priorities else None,
        "eq6_status": "ok" if _valid_gap_rows else "unavailable_no_valid_analysis_run",
        "eq7_status": "ok" if _priorities else "unavailable_no_qualified_gaps",
        "analysis_id": latest_analysis.id if (analysis_valid and latest_analysis is not None) else None,
        "stale_reasons": analysis_summary["reasons"],
    }

    def _evolution_advisory_payload() -> dict:
        # Valid stored analysis wins (canonical persisted evidence).
        if analysis_valid and latest_analysis is not None:
            return build_case_evolution_advisory([latest_analysis])
        # Pre-submission: explicit detailed comparison only. Aggregates the
        # per-subject ephemeral advisories computed above; never persisted.
        if semantic:
            prelim_pairs = []
            for _row, _src_code in zip(subjects, _matched_source_codes):
                _adv = _row.get("evolution_preliminary")
                if _adv is None:
                    continue
                prelim_pairs.append({
                    "pair_id": None,
                    "source_code": _src_code,
                    "source_title": None,
                    "target_code": _row.get("course_code"),
                    "target_title": _row.get("title"),
                    "advisory": _adv,
                })
            if prelim_pairs:
                return {
                    "status": "preliminary",
                    "analysis_id": None,
                    "pairs": prelim_pairs,
                }
        if latest_analysis is not None:
            return {"status": "stale", "analysis_id": latest_analysis.id, "pairs": []}
        return {"status": "no_analysis", "analysis_id": None, "pairs": []}

    return {
        "case_id": case.id,
        "case_code": case.case_code,
        "semantic": {
            "requested": bool(semantic),
            "mode": "auto" if semantic else "lexical",
            "status": (_matches[0].get("semantic_status") if _matches else None),
            "note": (
                "Detailed comparison: subject-name and syllabus-text searches used the "
                "shared semantic engine (embeddings when available, labelled lexical "
                "fallback otherwise). Learning-outcome entries are suggestions only — "
                "not faculty-confirmed mappings and not Equation 3 coverage."
                if semantic else
                "Quick preview uses wording comparison only. Run the detailed "
                "comparison for AI meaning similarity and outcome suggestions."
            ),
        },
        "source_year": source_year,
        "completed_semester": completed,
        "target_year": target_year,
        "join_semester": join_semester,
        "overall_status": overall,
        "totals": {
            "credits_earned": round(earned_verified, 2),
            "credits_earned_verified": round(earned_verified, 2),
            "credits_earned_preliminary": round(earned_preliminary, 2),
            "credits_recorded_scale_unavailable": round(
                earned_recorded_scale_unavailable, 2
            ),
            "transferable_credits": round(transferable, 2),
            # Candidate/potential target credits are ESTIMATES pending
            # reviewer/faculty decision — never officially recognized.
            "potential_credits": round(potential_credits, 2),
            "potential_credits_is_estimate": True,
            # Candidate carry-forward target credits excluding shared-source
            # rows pending faculty allocation (never double-counted).
            "candidate_carry_forward_credits": round(
                transferable + potential_credits - shared_source_pending_credits, 2
            ),
            "shared_source_pending_credits": round(shared_source_pending_credits, 2),
            "credits_officially_recognized": 0.0,
            "bridge_credits": round(bridge_credits, 2),
            "new_subject_credits": round(new_subject_credits, 2),
            "grading_scale_status": _grading_scale.get("status"),
            "pending_credits": round(pending_credits, 2),
            "subjects_evaluated": len(subjects),
        },
        "policy": policy_block,
        "checklist": checklist,
        "subjects": subjects,
        "extra_subjects": extra,
        "semester_summaries": sem_summaries,
        "analysis_summary": analysis_summary,
        "competency_gaps": competency_gaps,
        "evolution_advisory": _evolution_advisory_payload(),
        "curriculum_pins": {
            "source_curriculum_version_id": case.source_curriculum_version_id,
            "target_curriculum_version_id": case.target_curriculum_version_id,
            "status": getattr(case, "curriculum_pin_status", "unpinned"),
            "resolved_source_version_id": source_version.id if source_version else None,
            "resolved_target_version_id": target_version.id if target_version else None,
            "resolved_via": _resolve_via,
        },
    }


@router.get("/{case_id}/eligibility")
def eligibility_summary(
    case_id: int,
    semantic: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    # Default (dashboard/navigation): lexical only, model never loaded.
    # ?semantic=true is the student's EXPLICIT detailed-assessment action.
    case = auth_lib.ensure_case_access(db, user, case_id)
    return compute_eligibility(db, case, semantic=semantic)


# Phase 3A dynamic grade entry: NO fixed prototype allow-list here. A
# preliminary grade is transcribed exactly as recorded in the student's
# document (bounded length only); pass/fail classification happens later
# via grading_policy.recorded_pass_status against the resolved scale, so
# unknown symbols stay unclassified instead of failing validation.


class PreliminaryGradeIn(BaseModel):
    course_code: str = Field(min_length=1, max_length=64)
    grade: str | None = None  # None clears a previously tapped grade
    # True only when the student deliberately tapped this grade in the
    # review UI. Bulk confirmation of prefilled values sends False, so an
    # unresolved extraction conflict can never be silently confirmed.
    explicit: bool = False


class PreliminaryGradesIn(BaseModel):
    grades: list[PreliminaryGradeIn]


# ----- persistent extraction diagnostics (per-document JSON) ----------------
# Stored on the existing CaseDocument row (extraction_diagnostics) so
# conflicts / unmatched subjects / semester evidence survive refresh,
# re-login and draft resume without a duplicate storage model. Recomputed
# when that document is (re-)extracted; cleared per code when the student
# explicitly taps a grade for it (see save_preliminary_grades).

def _doc_diag(doc: CaseDocument) -> dict:
    raw = getattr(doc, "extraction_diagnostics", None)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _store_doc_diag(doc: CaseDocument, diag: dict) -> None:
    doc.extraction_diagnostics = json.dumps(diag)


def _clear_diag_for_code(db: Session, case_id: int, code_norm: str) -> None:
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case_id, CaseDocument.doc_type == "marksheet")
        .all()
    )
    for doc in docs:
        diag = _doc_diag(doc)
        if not diag:
            continue
        changed = False
        for key in ("conflicts", "unmatched"):
            items = diag.get(key) or []
            kept = [i for i in items if _norm(i.get("course_code", "")) != code_norm]
            if len(kept) != len(items):
                diag[key] = kept
                changed = True
        needs = diag.get("needs_confirmation") or []
        kept_needs = [c for c in needs if _norm(c) != code_norm]
        if len(kept_needs) != len(needs):
            diag["needs_confirmation"] = kept_needs
            changed = True
        skipped = diag.get("skipped_verified") or []
        kept_skipped = [c for c in skipped if _norm(c) != code_norm]
        if len(kept_skipped) != len(skipped):
            diag["skipped_verified"] = kept_skipped
            changed = True
        if changed:
            _store_doc_diag(doc, diag)


def _case_diagnostics(db: Session, case_id: int, sources: list[dict]) -> dict:
    """Aggregate per-document diagnostics for the grade panel.

    Unmatched entries whose code has since become an attached source
    subject drop out (they are now shown as subjects); everything else
    persists until resolved or re-extraction replaces it.
    """
    source_norms = {_norm(s["code"]) for s in sources if s.get("code")}
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case_id, CaseDocument.doc_type == "marksheet")
        .order_by(CaseDocument.id.asc())
        .all()
    )
    unmatched: list[dict] = []
    conflicts: list[dict] = []
    ambiguous_rows: list[dict] = []
    semester_conflicts: list[dict] = []
    printed_semesters: list[dict] = []
    needs: set[str] = set()
    skipped_verified: set[str] = set()
    for doc in docs:
        diag = _doc_diag(doc)
        if not diag:
            continue
        for u in diag.get("unmatched") or []:
            if _norm(u.get("course_code", "")) not in source_norms:
                unmatched.append({**u, "document_id": doc.id, "filename": doc.original_filename})
        for c in diag.get("conflicts") or []:
            conflicts.append({**c, "filename": doc.original_filename})
        for sc in diag.get("semester_conflicts") or []:
            semester_conflicts.append({**sc, "document_id": doc.id, "filename": doc.original_filename})
        for a in diag.get("ambiguous_rows") or []:
            if _norm(a.get("course_code", "")) not in source_norms:
                ambiguous_rows.append({**a, "document_id": doc.id, "filename": doc.original_filename})
        printed = diag.get("printed_semester") or {}
        if printed.get("semester") is not None:
            printed_semesters.append({
                "document_id": doc.id,
                "filename": doc.original_filename,
                "semester": printed.get("semester"),
                "label": printed.get("label"),
                "page_number": printed.get("page_number"),
                "method": diag.get("method"),
            })
        for code in diag.get("needs_confirmation") or []:
            needs.add(code)
        for code in diag.get("skipped_verified") or []:
            skipped_verified.add(code)
    # A conflicted code always needs confirmation, whatever else was stored.
    for c in conflicts:
        if c.get("course_code"):
            needs.add(c["course_code"])
    return {
        "unmatched": unmatched,
        "conflicts": conflicts,
        "ambiguous_rows": ambiguous_rows,
        "needs_confirmation": sorted(needs),
        "semester_conflicts": semester_conflicts,
        "printed_semesters": printed_semesters,
        "skipped_verified": sorted(skipped_verified),
    }


def _preliminary_subjects(db: Session, case_id: int) -> list[dict]:
    out = []
    for s in _source_rows(db, case_id):
        out.append(
            {
                "academic_record_id": s["record"].id,
                "course_code": s["code"],
                "title": s["title"],
                "credits": s["credits"],
                "semester": s["semester"],
                "is_audit": not s["credits"],
                "verified_grade": s["grade"] if s.get("grade_source") == "verified_evidence" else None,
                "current_grade": s["grade"]
                if s.get("grade_source") in ("preliminary", "transcribed_evidence")
                else None,
            }
        )
    out.sort(key=lambda x: ((x["semester"] or 99), x["course_code"]))
    return out


@router.get("/{case_id}/preliminary-grades")
def list_preliminary_grades(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Source subjects for the student's grade-tap panel + saved taps."""
    case = auth_lib.ensure_case_access(db, user, case_id)
    rows = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case.id)
        .all()
    )
    return {
        "subjects": _preliminary_subjects(db, case.id),
        "diagnostics": _case_diagnostics(db, case.id, _source_rows(db, case.id)),
        "grades": [
            {
                "course_code": p.course_code, "grade": p.grade, "source": p.source,
                "confidence": p.confidence, "document_id": p.document_id,
                "page_number": p.page_number,
                "printed_credit": p.printed_credit,
                "printed_marks": getattr(p, "printed_marks", None),
                "semester_number": p.semester_number,
            }
            for p in rows
        ],
    }


@router.put("/{case_id}/preliminary-grades")
def save_preliminary_grades(
    case_id: int,
    body: PreliminaryGradesIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Save student-tapped grades from their own marksheet (preliminary).

    These never become verified evidence by themselves — the reviewer
    verifies against the uploaded marksheet later. Verified evidence rows
    always win in eligibility computation.
    """
    case = auth_lib.ensure_case_access(db, user, case_id)
    for item in body.grades:
        if item.grade is not None:
            recorded = item.grade.strip().upper()
            if not recorded or len(recorded) > 8:
                raise HTTPException(
                    400, f"Grade '{item.grade}' for {item.course_code} is not a usable "
                    "recorded grade (1–8 characters as printed)."
                )
            item.grade = recorded
    sources = _source_rows(db, case.id)
    # Unresolved conflicts cannot be silently bulk-confirmed: the student
    # must deliberately tap the correct grade for each conflicted subject
    # (explicit=True, or a reviewer office entry). Anything else is a 409
    # naming the subjects, leaving all stored grades untouched.
    _diag_now = _case_diagnostics(db, case.id, sources)
    _conflict_codes = {_norm(c.get("course_code", "")) for c in _diag_now["conflicts"]}
    _blocked = [
        item.course_code.strip()
        for item in body.grades
        if item.grade is not None
        and _norm(item.course_code) in _conflict_codes
        and not item.explicit
        and user.role == "student"
    ]
    if _blocked:
        raise HTTPException(
            409,
            "Some subjects have two different grades in your uploaded "
            "marksheets: " + ", ".join(sorted(set(_blocked))) + ". Please "
            "tap the correct grade for each highlighted subject first, "
            "then confirm all again.",
        )
    by_norm = {}
    for s in sources:
        by_norm.setdefault(_norm(s["code"]), s)
    existing = {
        _norm(p.course_code): p
        for p in db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case.id)
        .all()
    }
    for item in body.grades:
        code = item.course_code.strip()
        row = existing.get(_norm(code))
        if item.grade is None:
            if row is not None:
                db.delete(row)
            continue
        src = by_norm.get(_norm(code))
        # Student taps are student_tap; reviewer (admin/faculty) entries made
        # from the photo are office_entry. Both stay preliminary until the
        # separate verify step creates human-reviewed evidence.
        entry_source = "student_tap" if user.role == "student" else "office_entry"
        if row is None:
            row = PreliminaryGrade(
                case_id=case.id,
                academic_record_id=src["record"].id if src else None,
                course_code=code,
                grade=item.grade,
                source=entry_source,
                printed_credit=float(src["credits"]) if src and src["credits"] is not None else None,
                semester_number=src["semester"] if src else None,
                entered_by=user.id,
            )
            db.add(row)
            existing[_norm(code)] = row
        else:
            row.grade = item.grade
            row.source = entry_source
            row.entered_by = user.id
            if src is not None:
                row.academic_record_id = src["record"].id
                if src["credits"] is not None:
                    row.printed_credit = float(src["credits"])
                if src["semester"] is not None:
                    row.semester_number = src["semester"]
    # Deliberate taps (or reviewer entries) resolve that subject's stored
    # conflict / confirmation flags everywhere they were recorded.
    for item in body.grades:
        if item.grade is not None and (item.explicit or user.role != "student"):
            _clear_diag_for_code(db, case.id, _norm(item.course_code))
    db.commit()
    db.expire_all()
    rows = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case.id)
        .all()
    )
    return {
        "saved": [{"course_code": p.course_code, "grade": p.grade} for p in rows],
        "subjects": _preliminary_subjects(db, case.id),
    }


def _attach_semester_insert_only(db: Session, case_id: int, semester_id: int) -> int:
    """Insert-only semester attach (mirrors records.attach_semester):
    existing records are never touched; savepoint per insert."""
    from sqlalchemy.exc import IntegrityError

    from app.models import AcademicRecord as _AR
    from app.models import CourseVersion as _CV
    from app.models import CurriculumCourse as _CC

    offerings = (
        db.query(_CC).filter(_CC.semester_id == semester_id).all()
    )
    attached = 0
    for off in offerings:
        for ver in db.query(_CV).filter(
            _CV.curriculum_offering_id == off.id
        ).all():
            already = (
                db.query(_AR)
                .filter(
                    _AR.case_id == case_id,
                    _AR.course_version_id == ver.id,
                    _AR.role == "source",
                )
                .first()
            )
            if already is not None:
                continue
            try:
                with db.begin_nested():
                    db.add(_AR(case_id=case_id, course_version_id=ver.id,
                               role="source", verified=False))
                    db.flush()
                attached += 1
            except IntegrityError:
                continue
    return attached


def _run_draft(db: Session, case: StudentCase, doc: CaseDocument, user: User, sources: list[dict]) -> dict:
    """Extract grades from ONE uploaded marksheet into preliminary rows.

    Automation-first: extraction expands beyond already-attached codes to
    the case's resolved/proposed source curriculum. Semesters evidenced
    by matched course codes are auto-attached (insert-only) so extraction
    no longer silently skips unattached subjects. Unmatched subjects are
    preserved in the result for review, never discarded. Conflicting
    grades (vs human taps or earlier extracts) and faculty-verified
    subjects are reported, never silently overwritten. Drafts stay
    preliminary; flushes but does not commit — callers own the transaction.
    """
    path = _store_path(doc)
    if not path.exists():
        raise HTTPException(404, "Uploaded file not found on the server")
    # Candidate offerings from the resolved/proposed source curriculum.
    cand_by_norm: dict[str, Any] = {}
    try:
        _src_v, _tgt_v, _via = resolve_case_versions_detailed(db, case)
    except Exception:  # noqa: BLE001 - fall back to attached codes only
        _src_v = None
    if _src_v is not None:
        for off in _src_v.offerings or []:
            if off.course_code:
                cand_by_norm.setdefault(_norm(off.course_code), off)
    known_codes = [s["code"] for s in sources if s["code"]]
    for _n, _off in cand_by_norm.items():
        if _off.course_code not in known_codes:
            known_codes.append(_off.course_code)
    result = extract_draft(path, known_codes)
    printed_sem = result.get("printed_semester") or {
        "semester": None, "label": None, "page_number": None,
    }
    ambiguous_rows: list[dict] = result.get("ambiguous_rows") or []
    base_diag = {
        "auto_attached_semesters": [],
        "unmatched": [],
        "conflicts": [],
        "needs_confirmation": [],
        "skipped_verified": [],
        "semester_conflicts": [],
        "ambiguous_rows": ambiguous_rows,
        "printed_semester": printed_sem,
    }
    if not result.get("available"):
        # Keep any previously stored diagnostics for this document: a
        # failed re-read must not erase unresolved review items.
        prior = _doc_diag(doc)
        merged = {**base_diag, **{
            k: prior[k] for k in
            ("unmatched", "conflicts", "needs_confirmation", "skipped_verified", "semester_conflicts", "ambiguous_rows")
            if prior.get(k)
        }}
        if printed_sem.get("semester") is None and prior.get("printed_semester"):
            merged["printed_semester"] = prior["printed_semester"]
        _store_doc_diag(doc, {**merged, "method": result.get("method")})
        db.flush()
        return {
            "available": False,
            "doc_id": doc.id,
            "filename": doc.original_filename,
            "method": result.get("method"),
            "message": result.get("message") or "No grades could be read from this file.",
            "drafts": [],
            "saved": [],
            **merged,
        }

    # Semester evidence: printed label vs matched-subject semesters.
    evidence_sems = sorted({
        cand_by_norm[_norm(d["course_code"])].semester.number
        for d in result["drafts"]
        if _norm(d["course_code"]) in cand_by_norm
        and cand_by_norm[_norm(d["course_code"])].semester is not None
    })
    semester_conflicts: list[dict] = []
    printed_num = printed_sem.get("semester")
    sem_hold = False
    if printed_num is not None and evidence_sems and printed_num not in evidence_sems:
        if printed_sem.get("zone") == "header":
            # An examination-header label contradicting the matched
            # subjects is a genuine conflict: never silently choose one.
            # Hold new auto-attaches and ask the student to check.
            semester_conflicts.append({
                "printed_semester": printed_num,
                "printed_label": printed_sem.get("label"),
                "evidence_semesters": evidence_sems,
                "document_id": doc.id,
            })
            sem_hold = True
        # A body/footer mention (SGPA summary, legend, instructions,
        # programme-duration reference) is not examination evidence: it
        # must not override consistently matched subject codes, which
        # belong to exactly one semester in the selected curriculum.
        # The mention stays visible in printed_semesters diagnostics.

    # Auto-attach semesters evidenced by matched codes (insert-only).
    attached_norm = {_norm(s["code"]) for s in sources if s["code"]}
    sems_to_attach: dict[int, int] = {}
    if not sem_hold:
        for d in result["drafts"]:
            n = _norm(d["course_code"])
            off = cand_by_norm.get(n)
            if off is not None and n not in attached_norm and off.semester_id:
                sems_to_attach[off.semester_id] = (
                    off.semester.number if off.semester else None
                )
    auto_attached: list[Any] = []
    for sem_id in sorted(sems_to_attach):
        if _attach_semester_insert_only(db, case.id, sem_id):
            auto_attached.append(sems_to_attach[sem_id])
    # Explicit header-zone printed label with no subject evidence: attach
    # that semester of the resolved source curriculum (insert-only).
    # Body/footer mentions alone never attach a semester.
    if printed_num is not None and printed_sem.get("zone") == "header" and not evidence_sems and not sem_hold and _src_v is not None:
        for sem in getattr(_src_v, "semesters", []) or []:
            if sem.number == printed_num and sem.id not in sems_to_attach:
                if _attach_semester_insert_only(db, case.id, sem.id):
                    auto_attached.append(sem.number)
                break
    if auto_attached:
        db.flush()
        sources = _source_rows(db, case.id)

    by_norm = {_norm(s["code"]): s for s in sources}
    existing = {
        _norm(p.course_code): p
        for p in db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case.id)
        .all()
    }
    saved: list[str] = []
    conflicts: list[dict] = []
    unmatched: list[dict] = []
    skipped_verified: list[str] = []
    needs_confirmation: list[str] = []
    for d in result["drafts"]:
        if d.get("confidence") is not None and d["confidence"] < 0.85:
            needs_confirmation.append(d["course_code"])
        if sem_hold and _norm(d["course_code"]) in cand_by_norm:
            if d["course_code"] not in needs_confirmation:
                needs_confirmation.append(d["course_code"])
        src = by_norm.get(_norm(d["course_code"]))
        if src is None:
            unmatched.append({
                "course_code": d["course_code"], "grade": d["grade"],
                "name": d.get("name"),
                "confidence": d.get("confidence"),
                "page_number": d.get("page_number"),
                "marks": d.get("marks"),
                "credit": d.get("credit"),
                "reason": (
                    "no previous curriculum selected yet — choose it in "
                    "Step 1 (Your Studies), then re-read this marksheet"
                    if _src_v is None
                    else "subject not found in your selected previous curriculum"
                ),
            })
            continue
        if src.get("grade_source") == "verified_evidence":
            # Faculty-verified grades can never be overwritten by extraction.
            skipped_verified.append(d["course_code"])
            continue
        row = existing.get(_norm(d["course_code"]))
        if row is None:
            row = PreliminaryGrade(
                case_id=case.id,
                academic_record_id=src["record"].id,
                course_code=d["course_code"],
                grade=d["grade"],
                source="upload_extract",
                document_id=doc.id,
                confidence=d.get("confidence"),
                page_number=d.get("page_number"),
                printed_credit=d.get("credit")
                if d.get("credit") is not None
                else (float(src["credits"]) if src["credits"] is not None else None),
                printed_marks=d.get("marks"),
                semester_number=src["semester"],
                entered_by=user.id,
            )
            db.add(row)
            existing[_norm(d["course_code"])] = row
            saved.append(d["course_code"])
        else:
            # Never overwrite human confirmation or a conflicting earlier
            # extraction silently: report the conflict for review instead.
            if row.source in ("student_tap", "office_entry"):
                if row.grade != d["grade"]:
                    conflicts.append({
                        "course_code": d["course_code"],
                        "existing_grade": row.grade,
                        "existing_source": row.source,
                        "extracted_grade": d["grade"],
                        "document_id": doc.id,
                    })
                    if d["course_code"] not in needs_confirmation:
                        needs_confirmation.append(d["course_code"])
                continue
            if row.grade != d["grade"]:
                conflicts.append({
                    "course_code": d["course_code"],
                    "existing_grade": row.grade,
                    "existing_source": row.source,
                    "extracted_grade": d["grade"],
                    "document_id": doc.id,
                })
                if d["course_code"] not in needs_confirmation:
                    needs_confirmation.append(d["course_code"])
                continue
            row.source = "upload_extract"
            row.document_id = doc.id
            row.confidence = d.get("confidence")
            row.page_number = d.get("page_number")
            if d.get("credit") is not None:
                row.printed_credit = d["credit"]
            if d.get("marks") is not None:
                row.printed_marks = d["marks"]
            row.entered_by = user.id
            row.academic_record_id = src["record"].id
            saved.append(d["course_code"])
    db.flush()
    # Persist this document's diagnostics durably (caller commits).
    _store_doc_diag(doc, {
        "unmatched": unmatched,
        "conflicts": conflicts,
        "needs_confirmation": needs_confirmation,
        "skipped_verified": skipped_verified,
        "semester_conflicts": semester_conflicts,
        "ambiguous_rows": ambiguous_rows,
        "printed_semester": printed_sem,
        "method": result.get("method"),
    })
    db.flush()
    return {
        "available": True,
        "doc_id": doc.id,
        "filename": doc.original_filename,
        "method": result.get("method"),
        "message": "Grades read from your marksheet. Please check them in the "
                   "grade panel and tap Save to confirm.",
        "drafts": result["drafts"],
        "saved": saved,
        "auto_attached_semesters": auto_attached,
        "unmatched": unmatched,
        "conflicts": conflicts,
        "needs_confirmation": needs_confirmation,
        "skipped_verified": skipped_verified,
        "semester_conflicts": semester_conflicts,
        "ambiguous_rows": ambiguous_rows,
        "printed_semester": printed_sem,
    }


@router.post("/{case_id}/marksheet-drafts/{doc_id}")
def extract_marksheet_draft(
    case_id: int,
    doc_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Read grades from ONE uploaded marksheet into preliminary rows."""
    case = auth_lib.ensure_case_access(db, user, case_id)
    doc = db.get(CaseDocument, doc_id)
    if doc is None or doc.case_id != case.id:
        raise HTTPException(404, "Uploaded file not found for this application")
    if doc.doc_type != "marksheet":
        raise HTTPException(400, "Please choose a marksheet file to read grades from.")
    result = _run_draft(db, case, doc, user, _source_rows(db, case.id))
    db.commit()
    return result


@router.post("/{case_id}/marksheet-drafts")
def extract_all_marksheet_drafts(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Read grades from ALL uploaded marksheet files (one per semester).

    Bulk version of the single-file draft: students upload one file per
    semester, so filling from only the latest file left earlier semesters
    empty. Drafts merge by course code; student-confirmed taps are never
    overwritten (handled inside _run_draft).
    """
    case = auth_lib.ensure_case_access(db, user, case_id)
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case.id, CaseDocument.doc_type == "marksheet")
        .order_by(CaseDocument.id.asc())
        .all()
    )
    if not docs:
        return {
            "available": False,
            "method": None,
            "message": "Upload a marksheet first, then grades will fill automatically.",
            "results": [],
            "saved": [],
        }
    sources = _source_rows(db, case.id)
    results = []
    saved_all: list[str] = []
    for doc in docs:
        r = _run_draft(db, case, doc, user, sources)
        results.append(r)
        for code in r.get("saved", []):
            if code not in saved_all:
                saved_all.append(code)
    db.commit()
    return {
        "available": any(r.get("available") for r in results),
        "method": results[0].get("method") if results else None,
        "message": (
            f"Grades read from {len(saved_all)} subject(s) across {len(docs)} file(s). "
            "Please check them in the grade panel and tap Save to confirm."
            if saved_all
            else "No grades could be read from the uploaded files. "
                 "Please tap grades manually or try clearer photos."
        ),
        "results": results,
        "saved": saved_all,
        "auto_attached_semesters": sorted({
            s for r in results for s in (r.get("auto_attached_semesters") or [])
            if s is not None
        }),
        "unmatched": [u for r in results for u in (r.get("unmatched") or [])],
        "conflicts": [c for r in results for c in (r.get("conflicts") or [])],
        "needs_confirmation": sorted({
            c for r in results for c in (r.get("needs_confirmation") or [])
        }),
        "skipped_verified": sorted({
            c for r in results for c in (r.get("skipped_verified") or [])
        }),
        "ambiguous_rows": [a for r in results for a in (r.get("ambiguous_rows") or [])],
        "semester_conflicts": [s for r in results for s in (r.get("semester_conflicts") or [])],
        "printed_semesters": [
            {**(r.get("printed_semester") or {}), "document_id": r.get("doc_id"), "filename": r.get("filename"), "method": r.get("method")}
            for r in results
            if (r.get("printed_semester") or {}).get("semester") is not None
        ],
    }


class VerifyPreliminaryIn(BaseModel):
    course_codes: list[str] | None = None  # None = verify all preliminary rows


@router.post("/{case_id}/preliminary-grades/verify")
def verify_preliminary_grades(
    case_id: int,
    body: VerifyPreliminaryIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Reviewer verifies student-tapped grades against the uploaded marksheet.

    Creates verified evidence rows (human_reviewed) from preliminary rows.
    Reviewer-only: admin interim now, assigned faculty later. Rows that
    already have evidence are skipped, never overwritten.
    """
    case = db.get(StudentCase, case_id)
    if case is None:
        raise HTTPException(404, "Case not found")
    allowed = user.role == "admin" or (
        user.role == "faculty" and case.assigned_faculty_id == user.id
    )
    if not allowed:
        raise HTTPException(403, "Only a reviewer can verify grades")

    prelims = (
        db.query(PreliminaryGrade)
        .filter(PreliminaryGrade.case_id == case.id)
        .all()
    )
    wanted = {_norm(c) for c in body.course_codes} if body.course_codes else None
    latest_doc = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case.id, CaseDocument.doc_type == "marksheet")
        .order_by(CaseDocument.created_at.desc())
        .first()
    )
    sources = _source_rows(db, case.id)
    by_record = {s["record"].id: s for s in sources}
    by_code = {_norm(s["code"]): s for s in sources}

    verified: list[str] = []
    skipped: list[str] = []
    skipped_conflicts: list[str] = []
    # A grade with an unresolved extraction conflict must never become
    # verified evidence until the student/reviewer resolves it.
    _conflict_norms = {
        _norm(c.get("course_code", ""))
        for c in _case_diagnostics(db, case.id, sources)["conflicts"]
    }
    now = datetime.now(timezone.utc)
    for p in prelims:
        if wanted is not None and _norm(p.course_code) not in wanted:
            continue
        if _norm(p.course_code) in _conflict_norms:
            skipped_conflicts.append(p.course_code)
            continue
        src = by_record.get(p.academic_record_id) or by_code.get(_norm(p.course_code))
        if src is None or src["has_evidence"]:
            skipped.append(p.course_code)
            continue
        rec = src["record"]
        cv = src["cv"]
        gp = GRADE_POINTS.get(p.grade)
        credits = float(cv.credits) if cv and cv.credits is not None else None
        db.add(
            AcademicResultEvidence(
                academic_record_id=rec.id,
                course_code=src["code"],
                course_name=src["title"] or None,
                semester_number=src["semester"],
                letter_grade=p.grade,
                grade_point=gp,
                credit_earned=credits,
                credit_points=(gp * credits) if gp is not None and credits else None,
                pass_status=pass_status_for(p.grade),
                source_filename=latest_doc.original_filename if latest_doc else None,
                provenance="marksheet-transcribed",
                verification_state="human_reviewed",
                imported_by=user.username,
                transcription_note=(
                    "Student-entered grade verified against uploaded marksheet by reviewer."
                ),
                reviewed_by=user.username,
                reviewed_at=now,
            )
        )
        verified.append(p.course_code)
    db.commit()
    return {"verified": verified, "skipped": skipped, "skipped_conflicts": skipped_conflicts}


@router.get("/{case_id}/review-packet")
def review_packet(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Reviewer-only packet: AI evaluation + flags, exception-first.

    Admin interim reviewer now; assigned faculty later (same packet, no
    re-entry). Students never see this endpoint (403).
    """
    case = db.get(StudentCase, case_id)
    if case is None:
        raise HTTPException(404, "Case not found")
    allowed = user.role == "admin" or (
        user.role == "faculty" and case.assigned_faculty_id == user.id
    )
    if not allowed:
        raise HTTPException(403, "Review packet is for reviewers only")

    elig = compute_eligibility(db, case)
    sources = _source_rows(db, case.id)
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case.id)
        .order_by(CaseDocument.created_at.desc())
        .all()
    )
    flags = []
    for s in sources:
        if s["grade"] is None and (s["credits"] or 0) > 0:
            flags.append({"level": "check", "code": s["code"],
                          "text": f"{s['code']}: grade not checked yet."})
        if s["pass_status"] == "fail":
            flags.append({"level": "blocker", "code": s["code"],
                          "text": f"{s['code']}: fail grade ({s['grade']})."})
        if s["grade"] and not s["has_evidence"]:
            flags.append({"level": "verify", "code": s["code"],
                          "text": f"{s['code']}: grade entered but not verified against marksheet."})
    for row in elig["subjects"]:
        if row["category"] in ("partial_bridge", "new_subject_needed") or row.get("shared_source_match"):
            flags.append({"level": "review", "code": row["course_code"],
                          "text": f"{row['course_code']}: {row['reason']}"})
    if not any(d.doc_type == "marksheet" for d in docs):
        flags.append({"level": "missing", "code": None,
                      "text": "No marksheet file uploaded yet."})

    return {
        "case": {
            "id": case.id,
            "case_code": case.case_code,
            "name_or_alias": case.name_or_alias,
            "abc_id": case.abc_id,
            "previous_institution": case.previous_institution,
            "target_institution": case.target_institution,
            "programme": case.programme,
            "status": case.status,
            "assigned_faculty_id": case.assigned_faculty_id,
        },
        "documents": [
            {
                "id": d.id,
                "doc_type": d.doc_type,
                "original_filename": d.original_filename,
                "size_bytes": d.size_bytes,
                "uploaded_by_name": d.uploader.username if d.uploader else None,
                "created_at": d.created_at.isoformat() if d.created_at else None,
            }
            for d in docs
        ],
        "eligibility": elig,
        "flags": flags,
    }
