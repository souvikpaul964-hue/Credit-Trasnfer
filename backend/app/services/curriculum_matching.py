"""Curriculum-aware candidate planning.

Extends the evidence-tier candidate generator with official curriculum
structure:

* Course types are resolved from the stored import classification
  (``AcademicRecord -> CourseVersion -> curriculum_offering_id ->
  CurriculumCourse.component_kind``). Hours only *flag* combined courses and
  classification conflicts; they never override a stored kind.
* Ordinary direct candidates are only produced for academically appropriate
  type combinations (theory-theory, lab-lab, project-project, audit-audit,
  elective-elective, ...). Type-inappropriate pairs (theory<->lab,
  project<->theory/lab, credit<->non-credit, ...) are recorded as
  *exclusions* — transparent, never displayed as ordinary candidates.
* A legitimate curriculum restructuring (previous theory + lab merged into one
  combined target course) is detected only from STRUCTURAL evidence: a
  combined target course plus a previous theory+lab group with the same base
  title. Title similarity alone never creates a restructuring candidate.

Nothing here decides equivalence or credit transfer: every candidate and every
restructuring candidate stays faculty-review-only and auto_approved = False.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import AcademicRecord, CourseEquivalenceMapping, CurriculumCourse, StudentCase
from app.services.pairing_service import (
    DEFAULT_THRESHOLDS,
    PREFILTER_TOKEN_JACCARD,
    _info,
    _mapping_index,
    _norm,
    _signals,
    _token_jaccard,
    course_type_compatibility,
    resolve_course_kind,
)
from app.engines.semantic_engine import compare_texts, lexical_similarity

RESTRUCTURE_TIER = "curriculum_restructuring"
RESTRUCTURE_TITLE_JACCARD = 0.55

# Words that carry NO subject information. Two courses that share only these
# words are not evidence of the same subject ("Engineering Chemistry" vs
# "Basic Electrical and Electronics Engineering" share only "engineering").
GENERIC_TERMS = {
    "and", "or", "of", "for", "the", "in", "to", "with", "on", "a", "an", "is",
    "are", "by", "from", "its", "this", "that", "using", "use", "part", "i", "ii",
    "iii", "iv", "engineering", "engineer", "science", "sciences", "scientific",
    "technology", "technological", "basic", "basics", "fundamental",
    "fundamentals", "introduction", "introductory", "advanced", "general",
    "course", "courses", "subject", "subjects", "department", "studies", "study",
    "theory", "theories", "lab", "labs", "laboratory", "practical", "practicals",
    "practice", "practices", "design", "principles", "principle", "concept",
    "concepts", "technique", "techniques", "method", "methods", "methodology",
    "applied", "applications", "problem", "problems", "elective", "core",
    "credit", "credits", "semester", "module", "unit",
}

_STOPWORDS = GENERIC_TERMS | {
    "a", "an", "the", "of", "for", "and", "or", "in", "to", "with", "on", "at",
    "by", "from", "as", "its", "this", "that", "these", "those", "is", "are",
    "was", "were", "be", "been", "i", "ii", "iii", "iv", "v",
}


_PROTECTED_PLURALS = {
    "physics", "electronics", "graphics", "statistics", "mathematics",
    "mechanics", "dynamics", "informatics", "ethics", "economics", "optics",
    "acoustics", "linguistics", "robotics", "analytics", "semantics",
    "photonics", "humanities", "biomedical",
}


def _singular(token: str) -> str:
    if token in _PROTECTED_PLURALS or token.endswith("ics"):
        return token
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def subject_terms(title: Optional[str]) -> set[str]:
    """Distinctive subject/domain terms of a course title.

    Generic academic words and role words (lab, practical, ...) are removed so
    that only the actual subject survives.
    """
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return {
        _singular(w)
        for w in words
        if len(w) >= 3 and w not in _STOPWORDS
    }


def subject_overlap(
    source_title: Optional[str], target_title: Optional[str]
) -> dict[str, Any]:
    """Shared distinctive subject terms between two course titles."""
    src = subject_terms(source_title)
    tgt = subject_terms(target_title)
    shared = sorted(src & tgt)
    return {
        "source_terms": sorted(src),
        "target_terms": sorted(tgt),
        "shared_terms": shared,
        "shared_count": len(shared),
    }

# Types whose equivalence is only meaningful with the same type on the other
# side. A zero-credit audit is never a stand-in for a credit-bearing course.
SPECIAL_KINDS = {"audit", "gpc", "elective_group", "viva", "seminar", "internship"}

# Curated distinctive subject terms: sharing ONE of these on a same-kind,
# credit-bearing, semester-placed pair is enough to surface an
# evidence-pending hypothesis (`distinctive_subject_term_hypothesis`) instead
# of a silent rejection. The list is deliberately tiny: every new term must
# ship with its own negative regression cases. Generic communication terms
# belong only to the weak tier and are NEVER added here.
DISTINCTIVE_SUBJECT_TERMS = {"python"}

# Plain (non-subject) words dropped ONLY for title-identity comparison.
_PLAIN_STOPWORDS = {
    "and", "of", "for", "the", "to", "in", "a", "an", "with", "on", "at",
    "by", "from", "as", "its", "this", "that", "these", "those", "is", "are",
    "was", "were", "be", "been", "i", "ii", "iii", "iv", "v",
}


def _plain_title_tokens(title: Optional[str]) -> set[str]:
    """Title tokens after punctuation removal, singularization and plain
    stopword removal (generic academic words are KEPT)."""
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return {_singular(w) for w in words if w not in _PLAIN_STOPWORDS and len(w) >= 3}


def _plain_title_identity(a: Optional[str], b: Optional[str]) -> bool:
    """True when two titles are identical modulo '&' / 'and' / '/' / '*' and
    singularization (e.g. 'Probability & Statistics' vs 'Probability and
    Statistics')."""
    ta, tb = _plain_title_tokens(a), _plain_title_tokens(b)
    return bool(ta) and ta == tb

_ROLE_SUFFIX = re.compile(
    r"\b(lab|laboratory|laboratories|practical|practicals)\b\s*$"
)


def base_title(title: Optional[str]) -> str:
    """Normalized title with the practical/lab role suffix removed.

    'Effective Communication Skills Lab' -> 'effective communication skills'.
    Used ONLY to detect a previous theory+lab group that a combined target
    course could have absorbed; never used as equivalence evidence.
    """
    t = _norm(title)
    t = _ROLE_SUFFIX.sub("", t).strip()
    return re.sub(r"\s+", " ", t)


def direct_type_decision(
    source_type: dict[str, Any], target_type: dict[str, Any]
) -> tuple[str, Optional[str]]:
    """Decide whether a pair may be an ORDINARY direct candidate.

    Returns ("allow", None) or ("exclude", reason_code).
    """
    sf = source_type.get("family", "unknown")
    tf = target_type.get("family", "unknown")

    if sf == tf:
        return "allow", None
    if sf == "unknown" or tf == "unknown":
        # Unknown type: do NOT guess. The pair may stay a candidate, but it is
        # flagged for manual classification review.
        return "allow", None
    if {sf, tf} == {"theory", "lab"}:
        return "exclude", "cross_type_theory_lab"
    if "project" in (sf, tf):
        return "exclude", "cross_type_project"
    if sf in SPECIAL_KINDS or tf in SPECIAL_KINDS:
        return "exclude", "type_inappropriate"
    return "exclude", "cross_type_mismatch"


def _is_combined(course_type: dict[str, Any]) -> bool:
    return bool(course_type.get("is_combined"))


def detect_restructuring_groups(
    src_infos: list[dict[str, Any]], tgt_infos: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Find evidence-supported curriculum restructuring candidates.

    Evidence (all required):
      1. the target course is a COMBINED course (lecture/tutorial hours AND
         lab/practical hours) in the official curriculum record;
      2. the previous curriculum contains a theory course AND a lab course
         that share the same base title (same base title is structural
         correspondence, not equivalence evidence);
      3. the combined target's title corresponds to that group
         (normalized token overlap >= RESTRUCTURE_TITLE_JACCARD).

    Title similarity alone (requirement 3) never creates a group: without the
    combined target and the theory+lab source group there is no candidate.
    """
    groups_by_base: dict[str, list[dict[str, Any]]] = {}
    for info in src_infos:
        ct = info.get("course_type") or {}
        if ct.get("family") not in ("theory", "lab"):
            continue
        key = base_title(info.get("title"))
        if not key:
            continue
        groups_by_base.setdefault(key, []).append(info)

    out: list[dict[str, Any]] = []
    for tgt in tgt_infos:
        tgt_type = tgt.get("course_type") or {}
        if not _is_combined(tgt_type):
            continue
        tgt_base = base_title(tgt.get("title"))
        if not tgt_base:
            continue
        tgt_tokens = set(tgt_base.split())
        best: Optional[tuple[float, str, list[dict[str, Any]]]] = None
        for key, members in groups_by_base.items():
            kinds = {m["course_type"].get("family") for m in members}
            if not {"theory", "lab"} <= kinds:
                continue
            score = _token_jaccard(key, tgt_base)
            if score >= RESTRUCTURE_TITLE_JACCARD and (best is None or score > best[0]):
                best = (score, key, members)
        if best is None:
            continue
        score, key, members = best
        theory_members = [m for m in members if m["course_type"].get("family") == "theory"]
        lab_members = [m for m in members if m["course_type"].get("family") == "lab"]
        group_key = f"RESTR:{tgt['record_id']}:{key}".replace(" ", "_")
        out.append(
            {
                "group_key": group_key,
                "target_record_id": tgt["record_id"],
                "target_code": tgt.get("code"),
                "target_title": tgt.get("title"),
                "base_title": key,
                "title_correspondence": round(score, 6),
                "source_record_ids": [m["record_id"] for m in members],
                "source_codes": [m.get("code") for m in members],
                "source_titles": [m.get("title") for m in members],
                "theory_source_record_ids": [m["record_id"] for m in theory_members],
                "lab_source_record_ids": [m["record_id"] for m in lab_members],
                "evidence": {
                    "target_combined_course": True,
                    "target_hours": tgt_type.get("hours"),
                    "target_stored_kind": tgt_type.get("kind"),
                    "target_kind_provenance": tgt_type.get("provenance"),
                    "previous_group_kinds": sorted(
                        {m["course_type"].get("kind") for m in members}
                    ),
                    "previous_group_records": [
                        {
                            "record_id": m["record_id"],
                            "code": m.get("code"),
                            "title": m.get("title"),
                            "kind": m["course_type"].get("kind"),
                        }
                        for m in members
                    ],
                    "title_correspondence_method": "normalized_base_title_token_jaccard",
                    "title_correspondence": round(score, 6),
                    "official_mapping_support": False,
                    "evidence_note": (
                        "Structural restructuring evidence: a combined target course "
                        "plus a previous theory+lab group. Title correspondence alone "
                        "is never sufficient. No official equivalence mapping covers "
                        "this restructuring, so faculty must confirm it."
                    ),
                },
            }
        )
    return out


def _group_for_pair(
    groups: list[dict[str, Any]], src_record_id: int, tgt_record_id: int
) -> Optional[dict[str, Any]]:
    for g in groups:
        if g["target_record_id"] == tgt_record_id and src_record_id in g["source_record_ids"]:
            return g
    return None


DEFAULT_MATCHING_GATES = {
    "content_semantic_min": 0.85,
    "needs_data_semantic_min": 0.75,
    "min_subject_terms_direct": 1,
    "min_subject_terms_needs_data": 2,
}


def _title_only_promotion(
    src: dict[str, Any],
    tgt: dict[str, Any],
    overlap: dict[str, Any],
    semantic_score: Optional[float],
    thr: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Should a title-only pair surface as a VISIBLE pending candidate?

    Title similarity alone never creates a candidate. A title-only pair may
    be promoted only when ALL of the following hold:
      * both sides are credit-bearing (never audit / GPC / special kinds),
      * both courses are officially placed in a semester of their curriculum
        (structural placement evidence, not title guessing),
      * the disclosed semantic score is at/above the strong threshold,
      * strong subject-title evidence: the titles are identical modulo
        plain stopwords & punctuation, OR they share >= 2 distinctive
        subject terms.

    The promoted pair is still an ordinary candidate hypothesis: title-only
    evidence is recorded, Eq.5 abstains without outcomes, and the pair stays
    `insufficient_evidence` — never a potential equivalence, never coverage,
    never auto-approved. This narrow gate is what keeps the pinned
    title-only fixtures (no curriculum placement / single generic modifier
    term) as needs-more-data hypotheses.
    """
    src_type = src.get("course_type") or {}
    tgt_type = tgt.get("course_type") or {}
    if src_type.get("family") in SPECIAL_KINDS or tgt_type.get("family") in SPECIAL_KINDS:
        return None
    if src_type.get("is_audit") or tgt_type.get("is_audit"):
        return None
    if not src.get("offering_semester_id") or not tgt.get("offering_semester_id"):
        return None
    if semantic_score is None or float(semantic_score) < float(thr["strong"]):
        return None
    identical = _plain_title_identity(src.get("title"), tgt.get("title"))
    shared = int(overlap.get("shared_count") or 0)
    if not identical and shared < 2:
        return None
    return {
        "promoted_from": "title_only_similarity",
        "plain_title_identity": identical,
        "shared_subject_term_count": shared,
        "semester_placed": True,
        "credit_bearing": True,
        "note": (
            "Promoted from a title-only hypothesis to a visible pending "
            "candidate because both courses are officially semester-placed in "
            "their curricula and the titles show strong subject evidence. "
            "This is NOT an equivalence: no course text or outcome evidence "
            "exists, so the pair stays insufficient-evidence for faculty "
            "review only."
        ),
    }


def _evidence_note(
    tier: Optional[str],
    content_available: bool,
    outcome_evidence: bool,
    overlap: dict[str, Any],
) -> str:
    """Human-readable evidence statement for a candidate."""
    if tier == "mapping":
        return "Official curriculum equivalence mapping (read-only)."
    if tier == "same_code":
        return "Identical course code in the official curricula."
    if tier == "exact_title":
        return "Identical normalized course title."
    if tier == RESTRUCTURE_TIER:
        return (
            "Structural curriculum-restructuring evidence: combined target "
            "course plus a previous theory+lab group."
        )
    if tier == "explicit_selection":
        return "Explicitly selected by the reviewer (manual pick)."
    base = "Semantic match on "
    base += "course text (description/syllabus/objectives)" if content_available else "course titles only"
    base += (
        f"; shared subject terms: {', '.join(overlap['shared_terms']) or 'none'}."
    )
    if not outcome_evidence:
        base += (
            " No learning-outcome evidence is available, so Eq.5 will abstain "
            "and the pair cannot become a potential equivalence."
        )
    return base


def generate_candidate_plan(
    db: Session,
    case: StudentCase,
    thresholds: Optional[dict[str, Any]] = None,
    explicit_source_record_id: Optional[int] = None,
    explicit_target_record_id: Optional[int] = None,
    matching_thresholds: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build the curriculum-aware candidate plan for a case.

    Returns a dict with:
      candidates           - ordinary direct candidates + restructuring candidates
      exclusions           - rejected pairs and 'needs more data' hypotheses
      restructuring_groups  - evidence-supported restructuring groups
      record_types         - resolved course type per record id
      conflicts            - one-to-many / many-to-one multiplicity flags
    """
    from app.services.pairing_service import DEFAULT_THRESHOLDS  # noqa: F401

    thr = {**DEFAULT_THRESHOLDS}
    if thresholds:
        for key in ("strong", "partial"):
            value = thresholds.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                thr[key] = float(value)

    gates = {**DEFAULT_MATCHING_GATES}
    if matching_thresholds:
        for key in DEFAULT_MATCHING_GATES:
            value = matching_thresholds.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                gates[key] = (
                    int(value) if key.startswith("min_subject_terms") else float(value)
                )

    records = list(case.records)
    src_records = sorted(
        [r for r in records if r.role == "source"],
        key=lambda r: (_norm(_info(db, r)["code"]), r.id),
    )
    tgt_records = sorted(
        [r for r in records if r.role == "target"],
        key=lambda r: (_norm(_info(db, r)["code"]), r.id),
    )

    src_all = [(_info(db, r), r) for r in src_records]
    tgt_all = [(_info(db, r), r) for r in tgt_records]

    if explicit_source_record_id is not None:
        src_all = [x for x in src_all if x[1].id == explicit_source_record_id]
    if explicit_target_record_id is not None:
        tgt_all = [x for x in tgt_all if x[1].id == explicit_target_record_id]

    mapping_index = _mapping_index(
        db,
        {s["offering_id"] for s, _ in src_all if s["offering_id"]},
        {t["offering_id"] for t, _ in tgt_all if t["offering_id"]},
    )

    restructuring_groups = detect_restructuring_groups(
        [s for s, _ in src_all], [t for t, _ in tgt_all]
    )

    candidates: list[dict[str, Any]] = []
    exclusions: list[dict[str, Any]] = []

    for src, src_rec in src_all:
        for tgt, tgt_rec in tgt_all:
            tier: Optional[str] = None
            scores: dict[str, Any] = {}
            score_for_sort = 0.0

            mapping = None
            if src["offering_id"] and tgt["offering_id"]:
                mapping = mapping_index.get((src["offering_id"], tgt["offering_id"]))
            if mapping is not None:
                tier = "mapping"
                scores["mapping_classification"] = mapping.classification
                scores["mapping_method"] = mapping.method
                scores["mapping_scores"] = json.loads(mapping.scores_json or "{}")
                score_for_sort = 1.0
            elif src["code"] and tgt["code"] and src["code"] == tgt["code"]:
                tier = "same_code"
                score_for_sort = 1.0
            elif src["title"] and tgt["title"] and _norm(src["title"]) == _norm(tgt["title"]):
                tier = "exact_title"
                score_for_sort = 1.0
            else:
                if src["text"] and tgt["text"]:
                    prefilter = _token_jaccard(src["text"], tgt["text"])
                    if prefilter >= PREFILTER_TOKEN_JACCARD:
                        detail = compare_texts(src["text"], tgt["text"])
                        if detail.get("status") == "ok" and detail.get("bounded_score") is not None:
                            value = float(detail["bounded_score"])
                            scores["semantic_score"] = value
                            scores["semantic_method"] = detail.get("method")
                            scores["semantic_raw_cosine"] = detail.get("raw_cosine")
                            scores["prefilter_token_jaccard"] = round(prefilter, 6)
                            scores["prefilter_note"] = (
                                "Recall-oriented screen only; the configured "
                                "conservative gates decide candidacy."
                            )
                            if value >= thr["strong"]:
                                tier = "semantic_strong"
                                score_for_sort = value
                            elif value >= thr["partial"]:
                                tier = "semantic_partial"
                                score_for_sort = value

            if tier is None and explicit_source_record_id is not None and explicit_target_record_id is not None:
                tier = "explicit_selection"

            src_type = src.get("course_type") or {}
            tgt_type = tgt.get("course_type") or {}
            group = _group_for_pair(
                restructuring_groups, src_rec.id, tgt_rec.id
            )
            explicit_pick = (
                explicit_source_record_id is not None
                and explicit_target_record_id is not None
            )

            # ---- Evidence gates -------------------------------------------------
            overlap = subject_overlap(src.get("title"), tgt.get("title"))
            content_available = bool(
                (src["text_sources"] and src["text_sources"] != ["title"])
                or (tgt["text_sources"] and tgt["text_sources"] != ["title"])
            )
            outcome_evidence = bool(
                getattr(src_rec.course_version, "outcomes", None)
                or getattr(tgt_rec.course_version, "outcomes", None)
            )
            semantic_score = scores.get("semantic_score")
            src_practical_hours = float(
                (src_type.get("hours") or {}).get("lab_hours") or 0.0
            ) + float(
                (src_type.get("hours") or {}).get("practical_project_hours") or 0.0
            )

            scores["subject_terms"] = overlap
            scores["content_available"] = content_available
            scores["outcome_evidence_available"] = outcome_evidence
            scores["matching_gates"] = gates

            def _record(bucket: str, reason: str, detail: dict[str, Any]) -> None:
                exclusions.append(
                    {
                        "bucket": bucket,
                        "source_record_id": src_rec.id,
                        "target_record_id": tgt_rec.id,
                        "source_code": src.get("code"),
                        "source_title": src.get("title"),
                        "target_code": tgt.get("code"),
                        "target_title": tgt.get("title"),
                        "source_kind": src_type.get("kind"),
                        "target_kind": tgt_type.get("kind"),
                        "reason": reason,
                        "would_be_tier": tier,
                        "detail": {
                            "semantic_score": semantic_score,
                            "semantic_method": scores.get("semantic_method"),
                            "text_scope": (
                                "titles"
                                if src["text_sources"] == ["title"]
                                and tgt["text_sources"] == ["title"]
                                else "titles+course_texts"
                            ),
                            "shared_subject_terms": overlap["shared_terms"],
                            "shared_subject_term_count": overlap["shared_count"],
                            "content_available": content_available,
                            "outcome_evidence_available": outcome_evidence,
                            **detail,
                        },
                    }
                )

            # (1) Curriculum restructuring (structural evidence) wins over gates.
            if group is not None and not explicit_pick:
                tier = RESTRUCTURE_TIER
                scores["original_tier"] = tier if tier != RESTRUCTURE_TIER else None
                scores["restructuring"] = {
                    "group_key": group["group_key"],
                    "evidence": group["evidence"],
                    "source_group_codes": group["source_codes"],
                    "source_group_titles": group["source_titles"],
                    "target_code": group["target_code"],
                    "target_title": group["target_title"],
                }

            elif tier is None:
                # No correspondence evidence at all: not worth recording.
                continue

            elif explicit_pick:
                # An explicit human pick is kept as a candidate (flagged).
                scores["explicit_selection"] = True

            else:
                decision, reason = direct_type_decision(src_type, tgt_type)
                if decision == "exclude":
                    _record("rejected", reason, {
                        "note": (
                            "Type-inappropriate pair: not offered as a candidate. "
                            "No equation evaluated, no equivalence implied."
                        ),
                    })
                    continue

                # (1) A combined target course cannot be fully covered by a
                # single previous course that is not itself combined. Such a
                # pair needs restructuring evidence (a previous theory+lab
                # group) and mandatory faculty review.
                if (
                    tier != "mapping"
                    and tgt_type.get("is_combined")
                    and not src_type.get("is_combined")
                ):
                    _record("needs_data", "combined_target_requires_restructuring_evidence", {
                        "note": (
                            "The target course is a combined theory+practical "
                            "course. A single previous course that is not itself "
                            "combined can only partially cover it, so this needs "
                            "restructuring evidence (a previous theory+lab group) "
                            "and faculty review."
                        ),
                    })
                    continue

                # (2) Semantic tiers require real course evidence.
                if tier == "semantic_strong" or tier == "semantic_partial":
                    score = float(semantic_score or 0.0)
                    if not content_available:
                        # TITLE-ONLY similarity alone can never create a
                        # candidate. Exception (narrow, structural): a
                        # credit-bearing, same-type pair where both courses
                        # are officially semester-placed and the titles show
                        # strong subject evidence is promoted to a VISIBLE
                        # PENDING candidate hypothesis (never an equivalence).
                        promotion = _title_only_promotion(
                            src, tgt, overlap, semantic_score, thr
                        )
                        if promotion is None:
                            if (
                                score >= gates["needs_data_semantic_min"]
                                and overlap["shared_count"]
                                >= gates["min_subject_terms_needs_data"]
                            ):
                                bucket = "needs_data"
                                reason = "title_only_similarity_no_course_text"
                            elif score >= thr["strong"] and overlap["shared_count"] >= 1:
                                # A strong (score >= strong threshold),
                                # component-type-compatible pair whose ONLY
                                # shortfall is one shared distinctive subject
                                # term (e.g. '&' vs 'and', 'Science' vs
                                # 'Sciences*'). Dropping it silently would
                                # hide a plausible hypothesis, but title
                                # similarity is still not evidence — so it is
                                # surfaced as needs-more-data, never as a
                                # candidate and never as an equivalence.
                                bucket = "needs_data"
                                reason = "strong_title_type_compatible_hypothesis"
                            else:
                                distinctive = sorted(
                                    set(overlap["shared_terms"])
                                    & DISTINCTIVE_SUBJECT_TERMS
                                )
                                if (
                                    distinctive
                                    and score >= gates["needs_data_semantic_min"]
                                    and src_type.get("family")
                                    == tgt_type.get("family")
                                    and not src_type.get("is_audit")
                                    and not tgt_type.get("is_audit")
                                ):
                                    # Curated subject-specific evidence: one
                                    # distinctive term (e.g. `python`) on a
                                    # same-type pair enters needs-more-data
                                    # instead of a silent rejection. No
                                    # threshold is lowered; this is never a
                                    # candidate or an equivalence.
                                    bucket = "needs_data"
                                    reason = "distinctive_subject_term_hypothesis"
                                else:
                                    bucket = "rejected"
                                    reason = (
                                        "insufficient_subject_term_overlap"
                                        if overlap["shared_count"]
                                        < gates["min_subject_terms_needs_data"]
                                        else "below_semantic_threshold"
                                    )
                            _record(bucket, reason, {
                                "note": (
                                    "Only course titles are available for this pair "
                                    "(no description, syllabus text or learning "
                                    "outcomes). Title similarity alone is not evidence "
                                    "of subject correspondence."
                                    if reason == "title_only_similarity_no_course_text"
                                    else (
                                        "Curated distinctive subject-term evidence "
                                        f"({', '.join(distinctive)}) on a "
                                        "component-compatible pair. Recorded as an "
                                        "evidence-pending hypothesis for faculty — "
                                        "not a candidate, not coverage, never an "
                                        "equivalence."
                                        if reason == "distinctive_subject_term_hypothesis"
                                        else (
                                            "Strong title similarity on a "
                                            "component-type-compatible pair, but only one "
                                            "shared distinctive subject term and no course "
                                            "text (description / syllabus / outcomes). "
                                            "Recorded as an evidence-pending hypothesis for "
                                            "faculty — it is not a candidate, not coverage "
                                            "and never an equivalence."
                                        )
                                    )
                                ),
                            })
                            continue
                        scores["title_only_promotion"] = promotion
                        scores["title_only_hypothesis"] = True
                    if score < gates["content_semantic_min"]:
                        bucket = (
                            "needs_data"
                            if score >= gates["needs_data_semantic_min"]
                            and overlap["shared_count"]
                            >= gates["min_subject_terms_needs_data"]
                            else "rejected"
                        )
                        _record(bucket, "below_conservative_semantic_threshold", {
                            "note": (
                                f"Semantic score {score:.3f} below the conservative "
                                f"content threshold {gates['content_semantic_min']}."
                            ),
                        })
                        continue
                    if overlap["shared_count"] < gates["min_subject_terms_direct"]:
                        _record("rejected", "insufficient_subject_term_overlap", {
                            "note": (
                                "No shared distinctive subject term; the two "
                                "courses are not evidenced to cover the same subject."
                            ),
                        })
                        continue
                    # Content-based semantic match: a genuine candidate.

            scores.update(
                {
                    "tier": tier,
                    "title_similarity": (
                        round(lexical_similarity(src["title"], tgt["title"]), 6)
                        if src["title"] and tgt["title"]
                        else None
                    ),
                    "thresholds": thr,
                    "matching_gates": gates,
                    "thresholds_note": (
                        "Prototype candidate-generation thresholds; not empirically validated."
                    ),
                    "text_sources": {
                        "source": src["text_sources"],
                        "target": tgt["text_sources"],
                    },
                    "text_scope": (
                        "titles"
                        if src["text_sources"] == ["title"] and tgt["text_sources"] == ["title"]
                        else "titles+course_texts"
                    ),
                    "course_type_compatibility": course_type_compatibility(src_type, tgt_type),
                }
            )
            signals = _signals(src, tgt)
            signals["course_type"] = scores["course_type_compatibility"]
            signals["subject_terms"] = overlap
            signals["evidence_note"] = _evidence_note(
                tier, content_available, outcome_evidence, overlap
            )
            if group is not None:
                signals["restructuring"] = scores["restructuring"]
                signals["restructuring_note"] = (
                    "Curriculum restructuring candidate: previous course group -> "
                    "combined target course. Mandatory faculty review."
                )
            candidates.append(
                {
                    "source": src,
                    "target": tgt,
                    "source_record": src_rec,
                    "target_record": tgt_rec,
                    "tier": tier,
                    "score_for_sort": score_for_sort,
                    "candidate_scores": scores,
                    "signals": signals,
                    "restructuring_group": group,
                }
            )

    tier_rank = {
        "explicit_selection": 0,
        "mapping": 1,
        "same_code": 2,
        "exact_title": 3,
        "semantic_strong": 4,
        "semantic_partial": 5,
        RESTRUCTURE_TIER: 6,
    }
    candidates.sort(
        key=lambda c: (
            tier_rank.get(c["tier"], 99),
            c["signals"]["course_type"]["ranking"],
            -float(c["score_for_sort"]),
            _norm(c["source"]["code"]),
            _norm(c["target"]["code"]),
            c["source"]["record_id"],
            c["target"]["record_id"],
        )
    )
    exclusions.sort(
        key=lambda e: (
            _norm(e.get("source_code")),
            _norm(e.get("target_code")),
            e["source_record_id"],
            e["target_record_id"],
        )
    )

    # ---- One-to-many SPLIT detection (pending syllabus) -------------------
    # One previous course with >=2 same-type, unclaimed target hypotheses and
    # no candidate of its own is a split hypothesis (e.g. BSCD102 ->
    # BBS00005 + BBS00002). Both halves move to needs-more-data with a split
    # reason; the plan raises a `split_one_to_many` conflict. Nothing is
    # approved, no target is covered, and the source's credits are never
    # multiplied. Targets already claimed by a candidate (or sources that
    # already have candidates) are excluded so legitimate restructuring and
    # duplicate-match conflicts keep their existing semantics.
    claimed_targets = {c["target_record"].id for c in candidates}
    candidate_sources = {c["source_record"].id for c in candidates}
    split_candidates: dict[int, list[dict[str, Any]]] = {}
    for e in exclusions:
        if e.get("source_record_id") in candidate_sources:
            continue
        if e.get("target_record_id") is None or e["target_record_id"] in claimed_targets:
            continue
        if not e.get("source_kind") or e.get("source_kind") != e.get("target_kind"):
            continue
        detail = e.get("detail") or {}
        if float(detail.get("semantic_score") or 0.0) < gates["needs_data_semantic_min"]:
            continue
        if int(detail.get("shared_subject_term_count") or 0) < 1:
            continue
        split_candidates.setdefault(e["source_record_id"], []).append(e)

    split_groups: list[dict[str, Any]] = []
    for src_rid, rows in sorted(split_candidates.items()):
        if len(rows) < 2:
            continue
        rows.sort(key=lambda e: _norm(e.get("target_code")))
        target_codes = [e.get("target_code") for e in rows]
        group_key = f"SPLIT:{src_rid}:{rows[0].get('source_code')}"
        split_groups.append(
            {
                "group_key": group_key,
                "source_record_id": src_rid,
                "source_code": rows[0].get("source_code"),
                "source_title": rows[0].get("source_title"),
                "target_record_ids": [e.get("target_record_id") for e in rows],
                "target_codes": target_codes,
                "target_count": len(rows),
            }
        )
        for e in rows:
            e["bucket"] = "needs_data"
            e["reason"] = "split_one_to_many_pending_syllabus"
            detail = e.setdefault("detail", {})
            detail["split_group_key"] = group_key
            detail["note"] = (
                "One previous course corresponds to several target courses "
                "(curriculum split, pending syllabus evidence). Recorded as a "
                "restructuring-pending hypothesis: every target is counted "
                "exactly once, no target is covered or approved, the source's "
                "credits are never multiplied, and faculty review is "
                "mandatory."
            )
    exclusions.sort(
        key=lambda e: (
            _norm(e.get("source_code")),
            _norm(e.get("target_code")),
            e["source_record_id"],
            e["target_record_id"],
        )
    )

    # ---- Prefilter transparency (silent-drop sources) ----------------------
    # A source that produced NO candidate and NO exclusion row (its targets
    # were all screened out by the recall prefilter) gets one traceable
    # `prefiltered_out_no_candidate` row so Section C is explainable. It is
    # NOT a candidate, NOT a hypothesis, and never creates coverage.
    sources_with_rows = {c["source_record"].id for c in candidates} | {
        e["source_record_id"] for e in exclusions if e.get("source_record_id") is not None
    }
    for src, src_rec in src_all:
        if src_rec.id in sources_with_rows:
            continue
        screened = sum(
            1
            for tgt, _ in tgt_all
            if src["text"]
            and tgt["text"]
            and _token_jaccard(src["text"], tgt["text"]) < PREFILTER_TOKEN_JACCARD
        )
        exclusions.append(
            {
                "bucket": "rejected",
                "source_record_id": src_rec.id,
                "target_record_id": None,
                "source_code": src.get("code"),
                "source_title": src.get("title"),
                "target_code": None,
                "target_title": None,
                "source_kind": (src.get("course_type") or {}).get("kind"),
                "target_kind": None,
                "reason": "prefiltered_out_no_candidate",
                "would_be_tier": None,
                "detail": {
                    "note": (
                        "No candidate or evidence hypothesis exists for this "
                        "previous course: every target was screened out by the "
                        "recall prefilter (token Jaccard < "
                        f"{PREFILTER_TOKEN_JACCARD}) and no course-code or "
                        "course-title identity exists. Recorded for "
                        "transparency only — not a candidate, not coverage, "
                        "never an equivalence."
                    ),
                    "targets_screened": screened,
                    "prefilter_token_jaccard": PREFILTER_TOKEN_JACCARD,
                },
            }
        )
    exclusions.sort(
        key=lambda e: (
            _norm(e.get("source_code")),
            _norm(e.get("target_code")),
            e["source_record_id"],
            e["target_record_id"],
        )
    )

    # ---- One-to-many / many-to-one conflict detection -------------------
    # A target claimed by several previous courses (or a previous course
    # mapped to several targets) needs faculty adjudication. Counts never
    # double-count a record: each record id appears once per list.
    by_target: dict[int, list[dict[str, Any]]] = {}
    by_source: dict[int, list[dict[str, Any]]] = {}
    for cand in candidates:
        by_target.setdefault(cand["target_record"].id, []).append(cand)
        by_source.setdefault(cand["source_record"].id, []).append(cand)

    def _codes(items: list[dict[str, Any]], side: str) -> list[str]:
        out = []
        for it in items:
            out.append(it[side].get("code") or f"#{it[side]['record_id']}")
        return out

    many_to_one = [
        {
            "target_record_id": rid,
            "target_code": items[0]["target"].get("code"),
            "target_title": items[0]["target"].get("title"),
            "source_codes": _codes(items, "source"),
            "source_count": len(items),
            "note": (
                "Several previous courses point at the same target course. "
                "Only one may ultimately count; faculty must decide."
            ),
        }
        for rid, items in sorted(by_target.items())
        if len(items) > 1
    ]
    one_to_many = [
        {
            "source_record_id": rid,
            "source_code": items[0]["source"].get("code"),
            "source_title": items[0]["source"].get("title"),
            "target_codes": _codes(items, "target"),
            "target_count": len(items),
            "note": (
                "One previous course points at several target courses. "
                "Split coverage needs faculty adjudication."
            ),
        }
        for rid, items in sorted(by_source.items())
        if len(items) > 1
    ]
    for group in split_groups:
        one_to_many.append(
            {
                "source_record_id": group["source_record_id"],
                "source_code": group["source_code"],
                "source_title": group["source_title"],
                "target_codes": group["target_codes"],
                "target_count": group["target_count"],
                "relationship": "split_one_to_many",
                "group_key": group["group_key"],
                "note": (
                    "One previous course splits across several target courses "
                    "(pending syllabus evidence). Each target is counted "
                    "exactly once; no target is covered or approved and "
                    "faculty review is mandatory."
                ),
            }
        )

    # Flag the conflicting pairs so the UI can show the conflict inline.
    conflict_targets = {c["target_record_id"] for c in many_to_one}
    conflict_sources = {c["source_record_id"] for c in one_to_many}
    for cand in candidates:
        sig = cand["signals"]
        if cand["target_record"].id in conflict_targets:
            sig["conflict"] = "target_claimed_by_multiple_sources"
        elif cand["source_record"].id in conflict_sources:
            sig["conflict"] = "source_claimed_by_multiple_targets"

    record_types = {
        r.id: (info.get("course_type") or {})
        for info, r in list(src_all) + list(tgt_all)
    }
    return {
        "candidates": candidates,
        "exclusions": exclusions,
        "restructuring_groups": restructuring_groups,
        "record_types": record_types,
        "conflicts": {
            "many_to_one_targets": many_to_one,
            "one_to_many_sources": one_to_many,
        },
        "matching_gates": gates,
    }
