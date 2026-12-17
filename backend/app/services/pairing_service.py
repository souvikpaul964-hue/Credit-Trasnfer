"""Candidate pair generation for multi-course credit-transfer analysis.

A CANDIDATE PAIR IS A HYPOTHESIS FOR FACULTY REVIEW — NEVER AN EQUIVALENCE.

Tiers (deterministic; evidence-first, never insertion order):
  1. ``mapping``         existing CourseEquivalenceMapping between the offerings
  2. ``same_code``       identical course code
  3. ``exact_title``     identical normalized course title
  4. ``semantic_strong`` text similarity >= strong threshold
  5. ``semantic_partial`` text similarity >= partial threshold

Credits/workload are recorded as COMPATIBILITY SIGNALS only: they never create a
candidate and never remove one. Existing mappings are read-only here (no row is
created, updated or approved).

Semantic candidate generation is two-stage to stay tractable: a cheap lexical
prefilter, then ``compare_texts`` (the active disclosed method) only for pairs
that pass the prefilter. The actual text fields used are recorded per candidate
(``text_sources``) — title-only evidence is never described as syllabus match.

Thresholds default to prototype values (0.90 / 0.65) and are documented as
NOT empirically validated; they are configurable via the ``pairing_thresholds``
setting.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines.semantic_engine import compare_texts, lexical_similarity, model_status
from app.models import (
    AcademicRecord,
    CourseEquivalenceMapping,
    CurriculumCourse,
    StudentCase,
)

DEFAULT_THRESHOLDS = {"strong": 0.90, "partial": 0.65}
# Recall-oriented cheap screen used before running the disclosed semantic
# method. It is NOT a decision threshold: the configured strong/partial
# thresholds decide the candidate tier.
PREFILTER_TOKEN_JACCARD = 0.10

TIER_RANK = {
    "explicit_selection": 0,
    "mapping": 1,
    "same_code": 2,
    "exact_title": 3,
    "semantic_strong": 4,
    "semantic_partial": 5,
}

# Course-type family used ONLY for a compatibility signal. Stored
# component_kind values stay distinct (audit vs gpc vs elective_group etc.);
# families exist solely to compare a pair. Provenance is reported verbatim.
COURSE_TYPE_RANK = {
    "compatible": 0,
    "combined_review": 1,
    "mismatch": 2,
    "unknown": 3,
}
_PROVENANCE_LABELS = {
    "stored_import_classification": "stored import classification (not independently verified)",
    "inferred_title": "inferred from title/hours (no stored classification)",
    "inferred_hours": "inferred from recorded hours (no stored classification)",
    "missing": "missing — cannot classify",
}


def _family(kind: Optional[str], is_audit: bool) -> str:
    if is_audit:
        return "audit"
    if not kind or kind in ("unknown", "other"):
        return "unknown"
    return kind


def _version_hours(cv: Any) -> dict[str, Any]:
    return {
        "lecture_hours": getattr(cv, "lecture_hours", None),
        "tutorial_hours": getattr(cv, "tutorial_hours", None),
        "lab_hours": getattr(cv, "lab_hours", None),
        "practical_project_hours": getattr(cv, "practical_project_hours", None),
        "credits": getattr(cv, "credits", None),
    }


def resolve_course_kind(cv: Any, offering: Any) -> dict[str, Any]:
    """Resolve a record's course type WITHOUT overriding stored data.

    Priority: stored import classification -> title inference -> hour inference
    -> unknown. lecture/lab/practical hours only identify *combined* courses and
    hour/kind conflicts; they never rewrite the stored classification.
    """
    hours = _version_hours(cv)
    lecture = hours["lecture_hours"] or 0.0
    tutorial = hours["tutorial_hours"] or 0.0
    lab = hours["lab_hours"] or 0.0
    practical = hours["practical_project_hours"] or 0.0
    has_theory = lecture > 0 or tutorial > 0
    has_practical = lab > 0 or practical > 0 or bool(
        getattr(cv, "practical_components", None)
    )

    stored_kind = getattr(offering, "component_kind", None) if offering else None
    is_audit = bool(getattr(offering, "is_audit", False)) if offering else False
    is_elective = bool(getattr(offering, "is_elective_group", False)) if offering else False
    course_type = getattr(offering, "course_type", None) if offering else None
    title = (getattr(cv, "title", None) if cv is not None else None) or ""
    if not title and cv is not None:
        course = getattr(cv, "course", None)
        title = getattr(course, "title", None) or ""

    kind = stored_kind
    provenance = "stored_import_classification" if stored_kind else None

    if not kind:
        lowered = (title or "").lower()
        if is_elective:
            kind = "elective_group"
        elif course_type == "GPC":
            kind = "gpc"
        elif "lab" in lowered:
            kind = "lab"
        elif any(w in lowered for w in ("internship", "industrial training")):
            kind = "internship"
        elif "seminar" in lowered:
            kind = "seminar"
        elif "viva" in lowered:
            kind = "viva"
        elif course_type == "PROJ" or "project" in lowered:
            kind = "project"
        if kind:
            provenance = "inferred_title"
        elif lab > 0 and lecture <= 0:
            kind = "lab"
            provenance = "inferred_hours"
        elif practical > 0 and lecture <= 0:
            kind = "project"
            provenance = "inferred_hours"

    hours_conflict = bool(
        kind == "theory" and lab > 0 and not has_theory
        or kind == "lab" and has_theory and lab <= 0
    )
    family = _family(kind, is_audit)
    review_reasons: list[str] = []
    if hours_conflict:
        review_reasons.append(
            "stored classification conflicts with recorded hours (kind not overridden)"
        )
    if not kind or provenance == "missing":
        review_reasons.append("course type could not be resolved")
    elif provenance != "stored_import_classification":
        review_reasons.append("course type inferred, not stored")
    return {
        "kind": kind or "unknown",
        "family": family,
        "stored_kind": stored_kind,
        "provenance": provenance or "missing",
        "provenance_label": _PROVENANCE_LABELS[provenance or "missing"],
        "is_audit": is_audit,
        "is_elective_group": is_elective,
        "is_combined": bool(has_theory and has_practical and kind in ("theory", "lab")),
        "hours_conflict": hours_conflict,
        "hours": hours,
        "title_used_for_inference": bool(provenance == "inferred_title"),
        "needs_classification_review": bool(review_reasons),
        "classification_review_reasons": review_reasons,
    }


def course_type_compatibility(
    source: dict[str, Any], target: dict[str, Any]
) -> dict[str, Any]:
    """Compatibility of two resolved course types.

    Mismatches are warnings + ranking signals only. They never delete a
    candidate and never decide equivalence.
    """
    sf, tf = source.get("family", "unknown"), target.get("family", "unknown")
    combined = bool(source.get("is_combined") or target.get("is_combined"))

    if sf == "unknown" or tf == "unknown":
        compatibility, warning = "unknown", (
            "Course type is unknown for at least one side; faculty must verify "
            "the component type before comparing content."
        )
    elif sf == tf:
        compatibility, warning = "compatible", None
    elif {sf, tf} == {"theory", "lab"} and combined:
        compatibility, warning = "combined_review", (
            "Theory/lab types differ, but recorded lecture + lab/practical hours "
            "indicate a combined theory-practical course. Faculty must confirm."
        )
    elif {sf, tf} == {"audit", "gpc"}:
        compatibility, warning = "mismatch", (
            "Both sides are non-credit, but audit and GPC are distinct categories "
            "(stored separately). Faculty must confirm credit treatment."
        )
    else:
        compatibility, warning = "mismatch", (
            f"Course-type mismatch: {source.get('kind')} vs {target.get('kind')}. "
            "Retained as a candidate; this is not an equivalence decision."
        )

    conflict_note = None
    if source.get("hours_conflict") or target.get("hours_conflict"):
        conflict_note = (
            "One side's stored classification conflicts with its recorded hours "
            "(e.g. 'theory' with lab-only hours). Stored kind was NOT overridden."
        )
    return {
        "source_kind": source.get("kind"),
        "source_family": sf,
        "source_provenance": source.get("provenance"),
        "source_provenance_label": source.get("provenance_label"),
        "source_is_combined": bool(source.get("is_combined")),
        "source_hours_conflict": bool(source.get("hours_conflict")),
        "source_hours": source.get("hours"),
        "target_kind": target.get("kind"),
        "target_family": tf,
        "target_provenance": target.get("provenance"),
        "target_provenance_label": target.get("provenance_label"),
        "target_is_combined": bool(target.get("is_combined")),
        "target_hours_conflict": bool(target.get("hours_conflict")),
        "target_hours": target.get("hours"),
        "compatibility": compatibility,
        "ranking": COURSE_TYPE_RANK[compatibility],
        "warning": warning,
        "hours_conflict_note": conflict_note,
        "provenance_note": (
            "Component kinds are stored import classifications (or clearly-labelled "
            "inferences), not independently verified official ground truth."
        ),
    }


def _norm(text: Optional[str]) -> str:
    return " ".join((text or "").lower().split())


def _token_jaccard(a: str, b: str) -> float:
    import re

    ta = set(re.findall(r"[a-z0-9]+", (a or "").lower()))
    tb = set(re.findall(r"[a-z0-9]+", (b or "").lower()))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _offering_id(record: AcademicRecord) -> Optional[int]:
    cv = record.course_version
    return getattr(cv, "curriculum_offering_id", None) if cv else None


def _text_fields(cv: Any, course: Any) -> tuple[str, list[str]]:
    """Build candidate comparison text and record which fields contributed."""
    parts: list[str] = []
    sources: list[str] = []
    if course is not None and course.title:
        parts.append(course.title)
        sources.append("title")
    for field in ("description", "syllabus_text", "objectives_text"):
        value = getattr(cv, field, None) if cv is not None else None
        if value:
            parts.append(value)
            sources.append(field)
    return " ".join(parts).strip(), sources


def _info(db: Session, record: AcademicRecord) -> dict[str, Any]:
    cv = record.course_version
    if cv is None:
        from app.models import CourseVersion

        cv = db.get(CourseVersion, record.course_version_id)
    course = cv.course if cv is not None else None
    text, text_sources = _text_fields(cv, course)
    offering = None
    if cv is not None and cv.curriculum_offering_id:
        offering = db.get(CurriculumCourse, cv.curriculum_offering_id)
    return {
        "record_id": record.id,
        "verified": bool(record.verified),
        "course_version_id": cv.id if cv is not None else None,
        "code": (course.course_code if course is not None else None),
        "title": (course.title if course is not None else None),
        "credits": cv.credits if cv is not None else None,
        "workload": cv.total_workload_hours if cv is not None else None,
        "offering_id": cv.curriculum_offering_id if cv is not None else None,
        "offering_code": offering.course_code if offering is not None else None,
        "offering_name": offering.course_name if offering is not None else None,
        "offering_semester_id": getattr(offering, "semester_id", None) if offering is not None else None,
        "course_type": resolve_course_kind(cv, offering),
        "text": text,
        "text_sources": text_sources,
    }


def _mapping_index(
    db: Session, source_offering_ids: set[int], target_offering_ids: set[int]
) -> dict[tuple[int, int], CourseEquivalenceMapping]:
    if not source_offering_ids or not target_offering_ids:
        return {}
    rows = (
        db.query(CourseEquivalenceMapping)
        .filter(
            CourseEquivalenceMapping.source_offering_id.in_(source_offering_ids),
            CourseEquivalenceMapping.target_offering_id.in_(target_offering_ids),
        )
        .all()
    )
    return {(m.source_offering_id, m.target_offering_id): m for m in rows}


def _signals(src: dict[str, Any], tgt: dict[str, Any]) -> dict[str, Any]:
    s_cr, t_cr = src.get("credits"), tgt.get("credits")
    s_w, t_w = src.get("workload"), tgt.get("workload")
    credit_ratio = None
    if s_cr is not None and t_cr is not None and max(s_cr, t_cr) > 0:
        credit_ratio = round(1.0 - abs(s_cr - t_cr) / max(s_cr, t_cr), 6)
    workload_ratio = None
    if s_w is not None and t_w is not None and max(s_w, t_w) > 0:
        workload_ratio = round(1.0 - abs(s_w - t_w) / max(s_w, t_w), 6)
    return {
        "source_credits": s_cr,
        "target_credits": t_cr,
        "credit_compatibility": credit_ratio,
        "source_workload_hours": s_w,
        "target_workload_hours": t_w,
        "workload_compatibility": workload_ratio,
        "source_verified": src.get("verified"),
        "target_verified": tgt.get("verified"),
        "course_type": course_type_compatibility(
            src.get("course_type") or {}, tgt.get("course_type") or {}
        ),
        "note": (
            "Compatibility signals only. Credits/workload never establish "
            "equivalence and never gate candidate creation. Course-type mismatches "
            "are warnings, never automatic deletions or equivalence rejections."
        ),
    }


def generate_candidates(
    db: Session,
    case: StudentCase,
    thresholds: Optional[dict[str, Any]] = None,
    explicit_source_record_id: Optional[int] = None,
    explicit_target_record_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Return the curriculum-aware candidate pairs for a case.

    Delegates to ``curriculum_matching.generate_candidate_plan`` (deferred
    import avoids a circular import). Type-inappropriate pairs are NOT
    candidates: they are returned separately as exclusions.
    """
    from app.services.curriculum_matching import generate_candidate_plan

    plan = generate_candidate_plan(
        db,
        case,
        thresholds=thresholds,
        explicit_source_record_id=explicit_source_record_id,
        explicit_target_record_id=explicit_target_record_id,
    )
    return plan["candidates"]


def candidate_summary(db: Session, case: StudentCase) -> dict[str, Any]:
    """Read-only candidate overview — hypotheses only, never equivalences."""
    from app.services.curriculum_matching import generate_candidate_plan

    plan = generate_candidate_plan(db, case)
    candidates = plan["candidates"]
    src_ids = {r.id for r in case.records if r.role == "source"}
    tgt_ids = {r.id for r in case.records if r.role == "target"}
    paired_src = {c["source"]["record_id"] for c in candidates}
    paired_tgt = {c["target"]["record_id"] for c in candidates}
    # Evidence-pending hypotheses (needs-more-data) are NOT unmatched: a course
    # that only lacks syllabus/outcome evidence must not read as unrelated.
    needs_data_pairs = [
        e for e in plan["exclusions"] if e.get("bucket") == "needs_data"
    ]
    strong_threshold = float(DEFAULT_THRESHOLDS.get("strong", 0.90))
    rescued_pairs = [
        e
        for e in plan["exclusions"]
        if e.get("bucket") != "needs_data"
        and e.get("reason") == "insufficient_subject_term_overlap"
        and e.get("source_kind") is not None
        and e.get("source_kind") == e.get("target_kind")
        and float(((e.get("detail") or {}).get("semantic_score")) or 0.0)
        >= strong_threshold
    ]
    evidence_pending_pairs = needs_data_pairs + rescued_pairs
    pending_src = {
        e.get("source_record_id")
        for e in evidence_pending_pairs
        if e.get("source_record_id") is not None
    }
    pending_tgt = {
        e.get("target_record_id")
        for e in evidence_pending_pairs
        if e.get("target_record_id") is not None
    }
    return {
        "case_id": case.id,
        "candidate_pairs": len(candidates),
        "direct_candidates": len([c for c in candidates if c["tier"] != "curriculum_restructuring"]),
        "restructuring_candidates": len(
            [c for c in candidates if c["tier"] == "curriculum_restructuring"]
        ),
        "excluded_cross_type_pairs": len(
            [
                e
                for e in plan["exclusions"]
                if e.get("bucket") != "needs_data"
                and id(e) not in {id(r) for r in rescued_pairs}
                and e.get("reason")
                in (
                    "cross_type_theory_lab",
                    "cross_type_project",
                    "type_inappropriate",
                    "cross_type_mismatch",
                )
            ]
        ),
        "needs_data_pairs": len(evidence_pending_pairs),
        "rejected_pairs": len(
            [
                e
                for e in plan["exclusions"]
                if e.get("bucket") != "needs_data"
                and id(e) not in {id(r) for r in rescued_pairs}
            ]
        ),
        "candidates": [
            {
                "source_record_id": c["source"]["record_id"],
                "source_code": c["source"]["code"],
                "source_title": c["source"]["title"],
                "target_record_id": c["target"]["record_id"],
                "target_code": c["target"]["code"],
                "target_title": c["target"]["title"],
                "tier": c["tier"],
                "signals": c["signals"],
                "text_scope": c["candidate_scores"].get("text_scope"),
                "text_sources": c["candidate_scores"].get("text_sources"),
                "semantic_method": c["candidate_scores"].get("semantic_method"),
            }
            for c in candidates
        ],
        "excluded_pairs": plan["exclusions"],
        "restructuring_groups": plan["restructuring_groups"],
        "unmatched_source_records": sorted(src_ids - paired_src - pending_src),
        "evidence_pending_source_records": sorted(pending_src),
        "target_records_without_candidate": sorted(tgt_ids - paired_tgt - pending_tgt),
        "semantic_method": model_status()["semantic_method"],
        "note": (
            "Candidate pairs are matching hypotheses for faculty review. "
            "They are NOT equivalences and no credit is approved. "
            "Type-inappropriate pairs are excluded from candidates and listed "
            "separately for transparency."
        ),
    }


def _brief(pair: dict[str, Any]) -> dict[str, Any]:
    return {
        "pair_id": pair.get("pair_id"),
        "source_record_id": pair.get("source_record_id"),
        "source_code": pair.get("source_code"),
        "source_title": pair.get("source_title"),
        "target_record_id": pair.get("target_record_id"),
        "target_code": pair.get("target_code"),
        "target_title": pair.get("target_title"),
        "tier": pair.get("tier"),
        "eq5_status": pair.get("eq5_status"),
        "eq5_score": pair.get("eq5_score"),
        "pair_status": pair.get("pair_status"),
        "recommendation_category": pair.get("recommendation_category"),
        "requires_faculty_review": pair.get("requires_faculty_review", True),
        "auto_approved": pair.get("auto_approved", False),
    }


def _pair_credit_category(
    pair: dict[str, Any], record_meta: dict[int, dict[str, Any]]
) -> str:
    """Credit category of a candidate pair.

    The TARGET course decides the category (it is the requirement being
    proposed). When both sides agree the pair inherits that category; a
    disagreement is reported as a mixed-category pair for faculty review.
    """
    src = (record_meta.get(pair.get("source_record_id")) or {}).get("credit_category")
    tgt = (record_meta.get(pair.get("target_record_id")) or {}).get("credit_category")
    if src and tgt and src != tgt:
        return "mixed_category"
    return tgt or src or "unknown"


def build_analysis_summary(
    pair_rows: list[dict[str, Any]],
    source_record_ids: set[int],
    target_record_ids: set[int],
    exclusions: Optional[list[dict[str, Any]]] = None,
    record_meta: Optional[dict[int, dict[str, Any]]] = None,
    conflicts: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Case-level rollup. Counts UNIQUE records (never double-counts 1:M / M:1).

    Sections:
      direct_candidates             - ordinary type-compatible candidates
      restructuring_candidates      - evidence-supported curriculum restructuring
      needs_data_pairs              - plausible but unproven hypotheses (no
                                      syllabus/outcome evidence available)
      excluded_pairs                - rejected pairs with explainable reasons
      unmatched_source_records      - previous courses with no supported candidate
      uncovered_target_requirements - target courses without covered prior learning
      credit_category_sections      - candidates split into credit-bearing /
                                      zero-credit audit / GPC groups
    """
    exclusions = exclusions or []
    record_meta = record_meta or {}
    conflicts = conflicts or {"many_to_one_targets": [], "one_to_many_sources": []}
    potential = [p for p in pair_rows if p.get("pair_status") == "evidence_supported"]
    insufficient = [p for p in pair_rows if p.get("pair_status") != "evidence_supported"]
    restructuring = [p for p in pair_rows if p.get("tier") == "curriculum_restructuring"]
    direct = [p for p in pair_rows if p.get("tier") != "curriculum_restructuring"]

    paired_src = {p["source_record_id"] for p in pair_rows if p.get("source_record_id") is not None}
    paired_tgt = {p["target_record_id"] for p in pair_rows if p.get("target_record_id") is not None}
    pot_src = {p["source_record_id"] for p in potential if p.get("source_record_id") is not None}
    pot_tgt = {p["target_record_id"] for p in potential if p.get("target_record_id") is not None}

    needs_data = [e for e in exclusions if e.get("bucket") == "needs_data"]
    rejected = [e for e in exclusions if e.get("bucket") != "needs_data"]

    # ---- Evidence-pending hypotheses (never candidates) ---------------------
    # A stored exclusion whose ONLY shortfall is a single shared distinctive
    # subject term, while the semantic score is at/above the strong title
    # threshold and both sides are the same component kind, is a plausible
    # title-only hypothesis — the engine records it as
    # `strong_title_type_compatible_hypothesis`. Analyses stored before that
    # rule carry the same pair as `insufficient_subject_term_overlap`; it is
    # normalised here so such a course is never silently presented as an
    # unrelated unmatched course. It stays evidence-pending: not a candidate,
    # not coverage, never an equivalence or an approval.
    strong_threshold = float(DEFAULT_THRESHOLDS.get("strong", 0.90))
    rescued_raw = [
        e
        for e in rejected
        if e.get("reason") == "insufficient_subject_term_overlap"
        and e.get("source_kind") is not None
        and e.get("source_kind") == e.get("target_kind")
        and float(((e.get("detail") or {}).get("semantic_score")) or 0.0)
        >= strong_threshold
    ]
    rescued_ids = {id(e) for e in rescued_raw}
    rejected = [e for e in rejected if id(e) not in rescued_ids]
    # Copies (never mutate the caller's stored exclusion rows) presented in the
    # same needs-more-data bucket the engine uses for title-only hypotheses.
    rescued = [
        {**e, "bucket": "needs_data", "rescued_from_rejected": True}
        for e in rescued_raw
    ]
    evidence_pending = needs_data + rescued
    evidence_pending_src = {
        e.get("source_record_id")
        for e in evidence_pending
        if e.get("source_record_id") is not None
    }
    evidence_pending_tgt = {
        e.get("target_record_id")
        for e in evidence_pending
        if e.get("target_record_id") is not None
    }

    # ---- Section C: only records with NO supported candidate/hypothesis -----
    unmatched_src = sorted(source_record_ids - paired_src - evidence_pending_src)
    uncovered_set = target_record_ids - pot_tgt
    uncovered_tgt = sorted(uncovered_set)

    # ---- Section D split: D1 / D2 / D3 (disjoint, counted once each) -------
    restructure_needs_data = [
        e for e in needs_data
        if e.get("reason") == "combined_target_requires_restructuring_evidence"
    ]
    # One-to-many split halves (pending syllabus) are restructuring-pending:
    # they route to D2 exactly like restructuring evidence, counted once.
    split_needs_data = [
        e for e in needs_data
        if e.get("reason") == "split_one_to_many_pending_syllabus"
    ]
    split_reasons = {
        "combined_target_requires_restructuring_evidence",
        "split_one_to_many_pending_syllabus",
    }
    d2_ids = (
        {p["target_record_id"] for p in restructuring
         if p.get("target_record_id") is not None}
        | {e.get("target_record_id") for e in restructure_needs_data
           if e.get("target_record_id") is not None}
        | {e.get("target_record_id") for e in split_needs_data
           if e.get("target_record_id") is not None}
    ) & uncovered_set
    d1_ids = (
        {p["target_record_id"] for p in direct
         if p.get("target_record_id") is not None}
        | {e.get("target_record_id") for e in evidence_pending
           if e.get("target_record_id") is not None
           and e.get("reason") not in split_reasons}
    ) & uncovered_set - d2_ids
    d3_ids = uncovered_set - d1_ids - d2_ids

    # Candidate references attached to each D1/D2 target record.
    cand_by_tgt: dict[int, list[dict[str, Any]]] = {}
    for p in direct:
        if p.get("target_record_id") is not None:
            cand_by_tgt.setdefault(p["target_record_id"], []).append(_brief(p))
    for p in restructuring:
        if p.get("target_record_id") is not None:
            brief = _brief(p)
            brief["relationship"] = "restructuring_many_to_one"
            cand_by_tgt.setdefault(p["target_record_id"], []).append(brief)
    for e in evidence_pending:
        if e.get("target_record_id") is None:
            continue
        cand_by_tgt.setdefault(e["target_record_id"], []).append(
            {
                "pair_id": None,
                "source_record_id": e.get("source_record_id"),
                "source_code": e.get("source_code"),
                "source_title": e.get("source_title"),
                "target_record_id": e.get("target_record_id"),
                "target_code": e.get("target_code"),
                "target_title": e.get("target_title"),
                "tier": "needs_more_data_hypothesis",
                "eq5_status": "not_evaluated",
                "eq5_score": None,
                "pair_status": "needs_more_data",
                "recommendation_category": "insufficient_evidence",
                "requires_faculty_review": True,
                "auto_approved": False,
                "reason": e.get("reason"),
            }
        )
        if e.get("reason") == "split_one_to_many_pending_syllabus":
            cand_by_tgt[e["target_record_id"]][-1]["relationship"] = (
                "split_one_to_many"
            )

    def _d_record(rid: int, kind: str) -> dict[str, Any]:
        row = _record(rid)
        refs = cand_by_tgt.get(rid) or []
        row["candidate_evidence"] = refs
        row["candidate_count"] = len(refs)
        row["candidate_kind"] = kind
        row["covered"] = False
        row["approved"] = False
        row["auto_approved"] = False
        row["requires_faculty_review"] = True
        row["content_status"] = "pending_detailed_syllabus"
        return row

    def _d1_kind(rid: int) -> str:
        refs = cand_by_tgt.get(rid) or []
        if any(r.get("tier") != "needs_more_data_hypothesis" for r in refs):
            return "direct"
        return "evidence_pending"

    def _d2_kind(rid: int) -> str:
        refs = cand_by_tgt.get(rid) or []
        if any(
            r.get("reason") == "split_one_to_many_pending_syllabus" for r in refs
        ) and all(r.get("tier") == "needs_more_data_hypothesis" for r in refs):
            return "split_restructuring"
        return "restructuring"

    reason_counts: dict[str, int] = {}
    for e in rejected:
        reason_counts[e.get("reason", "unknown")] = reason_counts.get(
            e.get("reason", "unknown"), 0
        ) + 1

    def _record(rid: int) -> dict[str, Any]:
        meta = record_meta.get(rid) or {}
        ct = meta.get("course_type") or {}
        return {
            "record_id": rid,
            "code": meta.get("code"),
            "title": meta.get("title"),
            "role": meta.get("role"),
            "kind": ct.get("kind"),
            "kind_provenance": ct.get("provenance"),
            "kind_provenance_label": ct.get("provenance_label"),
            "is_combined": bool(ct.get("is_combined")),
            "hours_conflict": bool(ct.get("hours_conflict")),
            "needs_classification_review": bool(ct.get("needs_classification_review")),
            "classification_review_reasons": ct.get("classification_review_reasons") or [],
            "credit_category": meta.get("credit_category"),
            "credit_category_label": meta.get("credit_category_label"),
            "credits": meta.get("credits"),
            "workload_hours": meta.get("workload_hours"),
            "needs_credit_review": bool(meta.get("needs_credit_review")),
        }

    classification_review = [
        _record(rid)
        for rid in sorted(record_meta)
        if (record_meta.get(rid, {}).get("course_type") or {}).get("needs_classification_review")
    ]

    # ---- Section D rows (built after _record is defined) --------------------
    d1_rows = [_d_record(rid, _d1_kind(rid)) for rid in sorted(d1_ids)]
    d2_rows = [_d_record(rid, _d2_kind(rid)) for rid in sorted(d2_ids)]
    d3_rows = [_d_record(rid, "none") for rid in sorted(d3_ids)]
    # Target credits for a D2 restructuring target are summed over UNIQUE
    # target records, so a target claimed by two previous courses is counted
    # once (pair-level summing would double it).
    d2_target_credits_once = round(
        sum(float(r.get("credits") or 0.0) for r in d2_rows), 3
    )

    # ---- Multiplicity conflicts: restructuring vs duplicate matching -------
    # Distinguishes a legitimate curriculum-restructuring many-to-one
    # relationship (several previous courses forming ONE group) from an
    # accidental duplicate match. Either way the target course and its credits
    # are counted exactly once, the target stays uncovered/unapproved and
    # faculty review is mandatory.
    restructuring_src_codes = {
        p.get("source_code") for p in restructuring if p.get("source_code")
    } | {
        e.get("source_code")
        for e in restructure_needs_data
        if e.get("source_code")
    }
    for c in conflicts.get("many_to_one_targets") or []:
        codes = {code for code in (c.get("source_codes") or []) if code}
        is_restructuring = bool(codes) and codes <= restructuring_src_codes
        c["relationship"] = (
            "restructuring_many_to_one"
            if is_restructuring
            else "possible_duplicate_matching"
        )
        c["is_restructuring"] = is_restructuring
        c["legitimate_restructuring"] = is_restructuring
        c["counted_once"] = True
        c["target_counted_once"] = True
        c["covered"] = False
        c["approved"] = False
        c["auto_approved"] = False
        c["requires_faculty_review"] = True
        c["content_status"] = "pending_detailed_syllabus"
        c["note"] = (
            "Restructuring-related many-to-one: these previous courses form "
            "one legitimate curriculum-restructuring group for this target. "
            "The target course and its credits are counted exactly once, the "
            "target is NOT covered and NOT approved, and faculty review is "
            "mandatory."
            if is_restructuring
            else "Several previous courses claim the same target course "
            "without restructuring evidence — possible accidental duplicate "
            "matching. The target course and its credits are counted exactly "
            "once; faculty must decide. Not coverage, not approval."
        )

    # A split one-to-many relationship (one previous course -> several target
    # hypotheses, pending syllabus) is annotated the same way: every target
    # counted once, nothing covered, nothing approved, faculty review
    # mandatory. Non-split one-to-many rows keep their engine note.
    for c in conflicts.get("one_to_many_sources") or []:
        if c.get("relationship") != "split_one_to_many":
            continue
        c["counted_once"] = True
        c["targets_counted_once"] = True
        c["covered"] = False
        c["approved"] = False
        c["auto_approved"] = False
        c["requires_faculty_review"] = True
        c["content_status"] = "pending_detailed_syllabus"

    # ---- Credit-category split of the candidate pairs -----------------------
    # Candidates are grouped by the credit category of the target requirement:
    # a credit-bearing course, a zero-credit audit course or a GPC course.
    credit_bearing_pairs: list[dict[str, Any]] = []
    audit_pairs: list[dict[str, Any]] = []
    gpc_pairs: list[dict[str, Any]] = []
    mixed_pairs: list[dict[str, Any]] = []
    for p in pair_rows:
        category = _pair_credit_category(p, record_meta)
        brief = _brief(p)
        brief["credit_category"] = category
        if category == "credit_bearing":
            credit_bearing_pairs.append(brief)
        elif category == "zero_credit_audit":
            audit_pairs.append(brief)
        elif category == "gpc":
            gpc_pairs.append(brief)
        else:
            mixed_pairs.append(brief)

    credit_review = [
        _record(rid)
        for rid in sorted(record_meta)
        if record_meta.get(rid, {}).get("needs_credit_review")
    ]

    # ---- E2 visibility: zero-credit audit HYPOTHESES -----------------------
    # The three audit hypotheses (needs-more-data, never candidates) must be
    # visible under E2 labelled "pending — not approved — 0 transferable
    # credit" instead of leaving E2 empty. They are NOT counted as
    # `zero_credit_audit_candidates` (that stays a candidate-only count) and
    # they are never approved, never coverage, never an equivalence.
    audit_hypotheses: list[dict[str, Any]] = []
    for e in evidence_pending:
        meta = record_meta.get(e.get("target_record_id")) or {}
        if meta.get("credit_category") != "zero_credit_audit":
            continue
        audit_hypotheses.append(
            {
                "pair_id": None,
                "source_record_id": e.get("source_record_id"),
                "source_code": e.get("source_code"),
                "source_title": e.get("source_title"),
                "target_record_id": e.get("target_record_id"),
                "target_code": e.get("target_code"),
                "target_title": e.get("target_title"),
                "tier": "needs_more_data_hypothesis",
                "eq5_status": "not_evaluated",
                "eq5_score": None,
                "pair_status": "needs_more_data",
                "recommendation_category": "insufficient_evidence",
                "requires_faculty_review": True,
                "auto_approved": False,
                "reason": e.get("reason"),
                "hypothesis": True,
                "credit_category": "zero_credit_audit",
                "status_label": (
                    "pending — not approved — 0 transferable credit"
                ),
            }
        )

    return {
        "candidate_pairs": [_brief(p) for p in pair_rows],
        "direct_candidates": [_brief(p) for p in direct],
        "restructuring_candidates": [_brief(p) for p in restructuring],
        "needs_data_pairs": evidence_pending,
        "evidence_pending_pairs": evidence_pending,
        "rescued_title_hypotheses": rescued,
        "excluded_pairs": rejected,
        "excluded_cross_type_pairs": [
            e for e in rejected if e.get("reason") in (
                "cross_type_theory_lab",
                "cross_type_project",
                "type_inappropriate",
                "cross_type_mismatch",
            )
        ],
        "excluded_reason_counts": reason_counts,
        "conflicts": conflicts,
        "potential_equivalences": [_brief(p) for p in potential],
        "insufficient_evidence_pairs": [_brief(p) for p in insufficient],
        "unmatched_source_records": [_record(rid) for rid in unmatched_src],
        "uncovered_target_requirements": [_record(rid) for rid in uncovered_tgt],
        "target_requirements_d1": d1_rows,
        "target_requirements_d2": d2_rows,
        "target_requirements_d3": d3_rows,
        "section_labels": {
            "C": (
                "Previous courses without qualified coverage — no supported "
                "candidate and no evidence-pending hypothesis. Courses whose "
                "only shortfall is evidence are listed under 'Needs more "
                "data', not here."
            ),
            "D1": (
                "Target requirements with candidate evidence — direct "
                "candidate hypotheses exist. No approved coverage is implied."
            ),
            "D2": (
                "Target requirements with restructuring evidence — a "
                "split/combined curriculum relationship exists. Faculty review "
                "is mandatory; the target is not covered and not approved."
            ),
            "D3": (
                "Target requirements without any candidate — no supported "
                "source candidate exists, so these remain uncovered target "
                "requirements."
            ),
        },
        "classification_review": classification_review,
        "credit_category_sections": {
            "credit_bearing": credit_bearing_pairs,
            "zero_credit_audit": audit_pairs + audit_hypotheses,
            "zero_credit_audit_hypotheses": audit_hypotheses,
            "gpc": gpc_pairs,
            "mixed_category": mixed_pairs,
        },
        "credit_category_counts": {
            "credit_bearing_candidates": len(credit_bearing_pairs),
            "zero_credit_audit_candidates": len(audit_pairs),
            "zero_credit_audit_hypotheses": len(audit_hypotheses),
            "gpc_candidates": len(gpc_pairs),
            "mixed_category_candidates": len(mixed_pairs),
        },
        "credit_classification_review": credit_review,
        "faculty_review_pending_pairs": [_brief(p) for p in pair_rows],
        "counts": {
            "source_records_total": len(source_record_ids),
            "target_records_total": len(target_record_ids),
            "candidate_pairs": len(pair_rows),
            "direct_candidates": len(direct),
            "restructuring_candidates": len(restructuring),
            "needs_data_pairs": len(evidence_pending),
            "excluded_pairs": len(rejected),
            "excluded_cross_type_pairs": len(
                [
                    e
                    for e in rejected
                    if e.get("reason")
                    in (
                        "cross_type_theory_lab",
                        "cross_type_project",
                        "type_inappropriate",
                        "cross_type_mismatch",
                    )
                ]
            ),
            "potential_equivalence_pairs": len(potential),
            "potential_equivalence_source_records": len(pot_src),
            "potential_equivalence_target_records": len(pot_tgt),
            "insufficient_evidence_pairs": len(insufficient),
            "unmatched_source_records": len(unmatched_src),
            "uncovered_target_requirements": len(uncovered_tgt),
            "target_requirements_with_candidate_evidence": len(d1_rows),
            "target_requirements_with_restructuring_evidence": len(d2_rows),
            "target_requirements_without_candidate": len(d3_rows),
            "d2_target_credits_counted_once": d2_target_credits_once,
            "restructuring_many_to_one_conflicts": len(
                [c for c in conflicts.get("many_to_one_targets") or []
                 if c.get("is_restructuring")]
            ),
            "possible_duplicate_conflicts": len(
                [c for c in conflicts.get("many_to_one_targets") or []
                 if not c.get("is_restructuring")]
            ),
            "classification_review_records": len(classification_review),
            "credit_bearing_candidates": len(credit_bearing_pairs),
            "zero_credit_audit_candidates": len(audit_pairs),
            "gpc_candidates": len(gpc_pairs),
            "mixed_category_candidates": len(mixed_pairs),
            "credit_classification_review_records": len(credit_review),
            "many_to_one_target_conflicts": len(conflicts.get("many_to_one_targets") or []),
            "one_to_many_source_conflicts": len(conflicts.get("one_to_many_sources") or []),
            "split_one_to_many_conflicts": len([
                c for c in conflicts.get("one_to_many_sources") or []
                if c.get("relationship") == "split_one_to_many"
            ]),
            "zero_credit_audit_hypotheses": len(audit_hypotheses),
            "prefiltered_out_sources": len([
                e for e in rejected
                if e.get("reason") == "prefiltered_out_no_candidate"
            ]),
            "faculty_review_pending_pairs": len(pair_rows),
        },
        "notes": [
            "Candidate pairs are matching hypotheses, not equivalences.",
            "A potential equivalence requires a successfully calculated Eq.5 result.",
            "Every pair requires faculty review; nothing is auto-approved.",
            "Credits/workload are compatibility signals only.",
            "Component-type compatibility is a necessary condition, never proof.",
            "Title-only similarity never creates a candidate; without syllabus "
            "or outcome evidence a pair is listed as 'needs more data'.",
            "A title-only pair is promoted to a visible pending candidate only "
            "when both courses are officially semester-placed in their "
            "curricula and the titles show strong subject evidence (identical "
            "titles or >= 2 shared distinctive subject terms); it remains "
            "insufficient-evidence and is never an equivalence or coverage.",
            "A curated distinctive subject term (e.g. 'python') on a "
            "same-type, semester-placed pair is surfaced as an "
            "evidence-pending hypothesis instead of a silent rejection; this "
            "never creates a candidate and never lowers any threshold.",
            "One-to-many splits (one previous course -> several target "
            "hypotheses, pending syllabus) are counted once per target, "
            "route to D2, and are never covered or approved.",
            "Type-inappropriate pairs (e.g. theory vs lab) are excluded from the "
            "candidate tables and listed with their reasons for transparency.",
            "Curriculum restructuring candidates require structural evidence "
            "(combined target course + previous theory+lab group); title similarity "
            "alone never creates one.",
            "Course types are stored import classifications, not verified official data.",
            "Candidates are listed separately for credit-bearing courses, "
            "zero-credit audit courses and GPC / qualifying courses; an audit or "
            "GPC candidate never carries transferable credit.",
            "Zero-credit audit hypotheses appear under E2 labelled "
            "'pending — not approved — 0 transferable credit'; E2 never "
            "contains an approved pair.",
            "Section C lists only previous courses with NO supported candidate "
            "and NO evidence-pending hypothesis; a course whose only shortfall "
            "is evidence appears under 'Needs more data' instead.",
            "Sources whose targets were all screened out by the recall "
            "prefilter get a traceable 'prefiltered_out_no_candidate' row; it "
            "is not a candidate and never creates coverage.",
            "Target requirements are split into D1 (candidate evidence), D2 "
            "(restructuring evidence) and D3 (no candidate); none of the three "
            "implies approved coverage.",
            "A restructuring-related many-to-one relationship is distinguished "
            "from accidental duplicate matching; the target course and its "
            "credits are counted exactly once and never marked covered.",
        ],
    }
