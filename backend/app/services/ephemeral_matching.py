"""Shared ephemeral candidate matching for preliminary contexts (Phase 3 §2).

One matcher for BOTH the registered-student preliminary eligibility view
and the public guest preview. It operates on offering-level source facts
(code/title/credits/semester/grade tier attached by the caller) against
target-version offerings, using ONLY existing shared services:

- persisted advisory mappings via ``curriculum_equivalence._rows_for``;
- syllabus token coverage (exploratory metric, clearly labelled — never
  Equation 3);
- title similarity via ``semantic_engine.compare_texts`` (lexical-forced
  here, method always labelled; SBERT is never silently substituted);
- slot heuristic (same semester + credits + shared meaningful token).

Precedence: mapping > same code > exact normalized title > syllabus
content > semantic title > slot. The full Analysis pipeline additionally
applies record-level type/content gates in ``curriculum_matching``; the
canonical verdict for equivalent matched facts is shared via
``course_classification.classify_transfer_subject``.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines.semantic_engine import compare_texts
from app.models import SyllabusCourse, SyllabusModule, SyllabusOutcome

_GENERIC_TITLE_WORDS = {
    "subject", "course", "module", "lab", "engineering",
    "science", "basic", "advanced", "introduction", "fundamentals",
}

TITLE_STOPWORDS = {"and", "of", "the", "for", "in", "to", "a", "an"}
CONTENT_STOPWORDS = TITLE_STOPWORDS | {
    "the", "and", "for", "with", "from", "that", "this", "should", "able",
    "students", "course", "after", "completion", "will", "over", "under",
}


def norm_code(code: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def norm_title(name: Optional[str]) -> str:
    """Title normalization: & = and, punctuation removed."""
    t = (name or "").lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return " ".join(t.split())


def title_tokens(name: Optional[str]) -> set[str]:
    return {w for w in norm_title(name).split() if w not in TITLE_STOPWORDS}


def content_tokens(text: str) -> set[str]:
    return {
        w
        for w in norm_title(text).split()
        if len(w) >= 3 and w not in CONTENT_STOPWORDS
    }


def syllabus_text(
    db: Session, version_id: int, course_code: str, cache: dict
) -> str:
    """Joined module + outcome text for one syllabus course (cached per call).

    Same evidence source as ``syllabus_tokens``; used only for the labelled
    syllabus semantic comparison in explicit semantic assessments.
    """
    key = (version_id, course_code)
    if key in cache:
        return cache[key]
    sc = (
        db.query(SyllabusCourse)
        .filter(
            SyllabusCourse.curriculum_version_id == version_id,
            SyllabusCourse.course_code == course_code,
        )
        .first()
    )
    parts: list[str] = []
    if sc is not None:
        for m in sc.modules or []:
            parts.append(f"{m.title or ''} {m.content or ''}".strip())
        for o in sc.outcomes or []:
            parts.append((o.description or "").strip())
    text = " ".join(p for p in parts if p).strip()
    cache[key] = text
    return text


def preliminary_outcome_evidence(
    source_cv: Any,
    target_cv: Any,
    completed_codes: list[str],
    *,
    semantic: bool,
    coverage_threshold: float,
) -> dict[str, Any]:
    """Preliminary LO/prerequisite signals from EXISTING engines (Phase 3 final).

    - Prerequisite compatibility: ``equivalence_engine.prerequisite_compatibility``
      against the student's recorded completed codes (three-state semantics
      preserved: unknown stays insufficient_evidence, never scored 1.0).
    - Learning-outcome suggestions (only when ``semantic`` explicitly on):
      ``learning_outcome_engine.match_outcomes`` best-source suggestions,
      labelled suggested-not-adjudicated, plus Bloom cognitive compatibility
      over those suggestions via ``cognitive_from_outcomes``. These NEVER
      create OutcomeMapping rows, adjudications, or Eq.3 values.
    """
    out: dict[str, Any] = {"outcome_suggestions": None, "cognitive": None,
                           "prerequisite": None}
    if target_cv is not None:
        from app.engines.equivalence_engine import prerequisite_compatibility

        out["prerequisite"] = prerequisite_compatibility(
            getattr(source_cv, "prerequisites_text", None),
            getattr(target_cv, "prerequisites_text", None),
            student_completed_codes=completed_codes,
            target_prerequisite_status=getattr(target_cv, "prerequisite_status", None),
        )
    if semantic and source_cv is not None and target_cv is not None:
        s_outs = list(getattr(source_cv, "outcomes", None) or [])
        t_outs = list(getattr(target_cv, "outcomes", None) or [])
        if s_outs and t_outs:
            from app.engines.learning_outcome_engine import (
                cognitive_from_outcomes,
                match_outcomes,
            )

            mappings = match_outcomes(
                [
                    {"id": o.id, "outcome_code": o.outcome_code,
                     "description": o.description, "bloom_level": o.bloom_level}
                    for o in s_outs
                ],
                [
                    {"id": o.id, "outcome_code": o.outcome_code,
                     "description": o.description, "bloom_level": o.bloom_level}
                    for o in t_outs
                ],
                coverage_threshold,
            )
            src_code_by_id = {o.id: o.outcome_code for o in s_outs}
            out["outcome_suggestions"] = [
                {
                    "target_outcome_code": (m.get("target_outcome") or {}).get("outcome_code"),
                    "suggested_source_outcome_code": (
                        src_code_by_id.get(m.get("source_outcome_id"))
                        if m.get("source_outcome_id") is not None else None
                    ),
                    "similarity": m.get("similarity"),
                    "method": m.get("method"),
                    "auto_threshold_result": m.get("auto_covered"),
                    "resolution": m.get("resolution"),
                }
                for m in mappings
            ]
            out["cognitive"] = cognitive_from_outcomes(
                [
                    {"id": o.id, "bloom_level": o.bloom_level}
                    for o in s_outs
                ],
                mappings,
            )
    return out


def syllabus_tokens(
    db: Session, version_id: int, course_code: str, cache: dict
) -> set[str]:
    """Module + outcome tokens for one syllabus course (cached per call)."""
    key = (version_id, course_code)
    if key in cache:
        return cache[key]
    sc = (
        db.query(SyllabusCourse)
        .filter(
            SyllabusCourse.curriculum_version_id == version_id,
            SyllabusCourse.course_code == course_code,
        )
        .first()
    )
    toks: set[str] = set()
    if sc is not None:
        for m in sc.modules or []:
            toks |= content_tokens(f"{m.title or ''} {m.content or ''}")
        for o in sc.outcomes or []:
            toks |= content_tokens(o.description or "")
    cache[key] = toks
    return toks


def _thresholds(settings: dict[str, Any]) -> tuple[float, float, float]:
    try:
        ct = (settings or {}).get("content_token_thresholds") or {}
        pt = (settings or {}).get("pairing_thresholds") or {}
        return (
            float(ct.get("potential_min", 0.60)),
            float(ct.get("partial_min", 0.35)),
            float(pt.get("strong", 0.90)),
        )
    except (TypeError, ValueError):
        return 0.60, 0.35, 0.90


# Resource bound for EXPLICIT semantic assessments (security constraint, not
# an academic threshold): beyond this many title pairs the request falls
# back to the labelled lexical method instead of amplifying compute.
MAX_SEMANTIC_PAIRS = 2500


def match_targets(
    db: Session,
    *,
    sources: list[dict[str, Any]],
    target_offerings: list,
    source_version: Any = None,
    target_version: Any = None,
    settings: Optional[dict[str, Any]] = None,
    target_cv_by_offering: Optional[dict[int, Any]] = None,
    semantic_mode: str = "lexical",
) -> list[dict[str, Any]]:
    """Match each target offering to at most one ephemeral source fact.

    ``sources`` items need: offering, offering_id, code, title, credits,
    semester. Returns one dict per target offering (aligned order) with
    src / matched_by / map_classification / subset_kind /
    content_coverage / title_semantic_method / title_semantic_score.

    ``semantic_mode="lexical"`` (default) never loads SBERT — dashboard and
    passive paths use it. ``"auto"`` is for EXPLICIT assessments only: title
    pairs are compared with the shared semantic engine (embeddings when the
    approved model is available, honestly labelled lexical otherwise),
    batched through ``compare_texts_batch`` under a resource bound.
    """
    from app.services.curriculum_equivalence import _rows_for
    from app.services.curriculum_matching import direct_type_decision
    from app.services.pairing_service import resolve_course_kind

    _potential, content_partial, semantic_strong = _thresholds(settings or {})
    syllabus_cache: dict = {}

    def _type_eligible(cand: dict[str, Any], tgt_type: dict[str, Any]) -> bool:
        """Phase 4 §1: theory/practical compatibility gate (shared service).

        Unknown types stay eligible (flagged downstream); explicitly
        incompatible family pairs (theory<->lab, project<->other, special
        kinds) never match in any assessment path.
        """
        src_type = resolve_course_kind(cand.get("cv"), cand.get("offering"))
        decision, _reason = direct_type_decision(src_type, tgt_type)
        return decision == "allow"

    by_code: dict[str, list[dict]] = {}
    by_offering: dict[int, dict] = {}
    by_title: dict[str, list[dict]] = {}
    for s in sources:
        by_code.setdefault(norm_code(s.get("code")), []).append(s)
        if s.get("offering_id"):
            by_offering.setdefault(s["offering_id"], s)
        off = s.get("offering")
        title_key = norm_title(off.course_name if off else s.get("title"))
        if title_key:
            by_title.setdefault(title_key, []).append(s)

    persisted_maps: dict[int, list] = {}
    if source_version is not None and target_version is not None and target_offerings:
        for m in _rows_for(db, source_version, target_version):
            persisted_maps.setdefault(m["target"]["id"], []).append(m)

    # Explicit semantic mode: ONE batched embedding pass over all title
    # pairs (bounded). Default lexical mode never touches the model.
    _semantic_scores: dict[tuple[int, int], dict[str, Any]] = {}
    semantic_status = None
    if semantic_mode == "auto":
        _pairs: list[tuple[int, int]] = []
        _texts: list[tuple[str, str]] = []
        for _ti, _o in enumerate(target_offerings):
            for _si, _cand in enumerate(sources):
                _coff = _cand.get("offering")
                _cname = _coff.course_name if _coff else _cand.get("title") or ""
                if _cname and _o.course_name:
                    _pairs.append((_si, _ti))
                    _texts.append((_cname, _o.course_name))
        if len(_texts) > MAX_SEMANTIC_PAIRS:
            semantic_status = "unavailable_pair_bound_exceeded"
        elif _texts:
            from app.engines.semantic_engine import compare_texts_batch

            _sims = compare_texts_batch(_texts)
            for _key, _sim in zip(_pairs, _sims):
                _semantic_scores[_key] = _sim
            semantic_status = (
                _sims[0].get("method") if _sims else None
            ) or "unavailable_no_pairs"

    out: list[dict[str, Any]] = []
    for _tidx, o in enumerate(target_offerings):
        tcode = (o.course_code or "").strip()
        norm = norm_code(tcode)
        tcredits = float(o.credits or 0)
        tgt_type = resolve_course_kind(
            (target_cv_by_offering or {}).get(o.id), o
        )
        src = None
        matched_by = None
        map_class = None
        subset_kind = None
        content_coverage = 0.0
        title_semantic_method = None
        title_semantic_score = None

        for m in persisted_maps.get(o.id, []):
            mapped = by_offering.get(m["source"]["id"])
            if mapped is not None and _type_eligible(mapped, tgt_type):
                src = mapped
                matched_by = "mapping"
                map_class = m["classification"]
                break
        if src is None:
            cands = [c for c in by_code.get(norm, []) if _type_eligible(c, tgt_type)]
            if len(cands) == 1:
                src = cands[0]
                matched_by = "same_code"
        if src is None:
            tcands = [
                c for c in by_title.get(norm_title(o.course_name), [])
                if _type_eligible(c, tgt_type)
            ]
            if len(tcands) == 1:
                src = tcands[0]
                matched_by = "exact_title"
        if src is None and target_version is not None:
            ttoks = syllabus_tokens(db, target_version.id, tcode, syllabus_cache)
            if ttoks:
                best = None
                best_cov = 0.0
                for cand in sources:
                    coff = cand.get("offering")
                    if coff is None or not _type_eligible(cand, tgt_type):
                        continue
                    stoks = syllabus_tokens(
                        db, coff.curriculum_version_id, coff.course_code, syllabus_cache
                    )
                    if not stoks:
                        continue
                    cov = len(ttoks & stoks) / len(ttoks)
                    if cov > best_cov:
                        best, best_cov = cand, cov
                if best is not None and best_cov >= content_partial:
                    src = best
                    matched_by = "content"
                    content_coverage = best_cov
        if src is None:
            otoks = title_tokens(o.course_name)
            best = None
            best_score = -1.0
            best_kind = None
            best_shared = 0
            best_method = None
            for _sidx, cand in enumerate(sources):
                if not _type_eligible(cand, tgt_type):
                    continue
                coff = cand.get("offering")
                cname = coff.course_name if coff else cand.get("title") or ""
                sim = _semantic_scores.get((_sidx, _tidx)) or compare_texts(
                    cname, o.course_name, force_method="lexical"
                )
                score = float(sim.get("bounded_score") or 0.0) if sim.get("status") == "ok" else 0.0
                stoks = title_tokens(cname)
                covered = bool(otoks and stoks and otoks.issubset(stoks) and otoks != stoks)
                partial = bool(otoks and stoks and stoks.issubset(otoks) and otoks != stoks)
                if covered or partial:
                    score = max(score, 0.65)
                kind = "covered" if covered else ("partial" if partial else "similar")
                shared_meaningful = len((otoks & stoks) - _GENERIC_TITLE_WORDS)
                if score > best_score:
                    best, best_score, best_kind = cand, score, kind
                    best_shared = shared_meaningful
                    best_method = sim.get("method")
            if best is not None and (
                best_score >= semantic_strong
                or best_kind in ("covered", "partial")
                or (best_kind == "similar" and best_shared >= 2)
            ):
                src = best
                title_semantic_method = best_method
                title_semantic_score = round(float(best_score), 6)
                if best_score >= semantic_strong and best_kind == "similar":
                    matched_by = "semantic_strong"
                elif best_kind in ("covered", "partial"):
                    matched_by = "partial_title"
                else:
                    matched_by = "similar_title"
                subset_kind = best_kind
        if src is None:
            ots = title_tokens(o.course_name)
            slot_cands = []
            for cand in sources:
                if not _type_eligible(cand, tgt_type):
                    continue
                if (
                    cand.get("semester") is None
                    or o.semester is None
                    or cand["semester"] != o.semester.number
                    or cand.get("credits") is None
                    or abs(cand["credits"] - tcredits) > 0.01
                ):
                    continue
                coff = cand.get("offering")
                shared = (ots & title_tokens(coff.course_name if coff else cand.get("title"))) - _GENERIC_TITLE_WORDS
                if shared:
                    slot_cands.append((len(shared), cand))
            if slot_cands:
                slot_cands.sort(key=lambda t: -t[0])
                if len(slot_cands) == 1 or slot_cands[0][0] > slot_cands[1][0]:
                    src = slot_cands[0][1]
                    matched_by = "slot"
        out.append({
            "src": src,
            "matched_by": matched_by,
            "map_classification": map_class,
            "subset_kind": subset_kind,
            "content_coverage": content_coverage,
            "title_semantic_method": title_semantic_method,
            "title_semantic_score": title_semantic_score,
            "syllabus_semantic_score": None,
            "syllabus_semantic_method": None,
            "syllabus_semantic_status": None,
            "semantic_status": semantic_status,
        })

    # Syllabus-text semantic comparison (explicit mode only, informational):
    # one batched pass over matched pairs using stored module/outcome text.
    # Missing syllabus evidence stays unavailable — never scored.
    if semantic_mode == "auto" and semantic_status != "unavailable_pair_bound_exceeded":
        _text_cache: dict = {}
        _pairs2: list[tuple[str, str]] = []
        _idxs: list[int] = []
        for _i, (_res, _o) in enumerate(zip(out, target_offerings)):
            _src = _res.get("src")
            if _src is None or target_version is None:
                continue
            _coff = _src.get("offering")
            if _coff is None:
                continue
            _st = syllabus_text(db, _coff.curriculum_version_id, _coff.course_code or "", _text_cache)
            _tt = syllabus_text(db, target_version.id, ( _o.course_code or "").strip(), _text_cache)
            if _st and _tt:
                _pairs2.append((_st, _tt))
                _idxs.append(_i)
        if _pairs2 and len(_pairs2) <= MAX_SEMANTIC_PAIRS:
            from app.engines.semantic_engine import compare_texts_batch

            for _i, _sim in zip(_idxs, compare_texts_batch(_pairs2)):
                out[_i]["syllabus_semantic_status"] = _sim.get("status")
                out[_i]["syllabus_semantic_method"] = _sim.get("method")
                if _sim.get("status") == "ok":
                    out[_i]["syllabus_semantic_score"] = _sim.get("bounded_score")
        elif _pairs2:
            for _i in _idxs:
                out[_i]["syllabus_semantic_status"] = "unavailable_pair_bound_exceeded"
    return out
