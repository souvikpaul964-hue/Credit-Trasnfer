"""One-click AI-provisional analysis pipeline (advisory only).

Orchestrates EXISTING production engines — semantic similarity, learning
outcome matching, prerequisite evidence, Eq.1-7 and the recovery generator —
and stores AI suggestions SEPARATELY from human decisions. Nothing here
approves credit, authenticates evidence or writes a reviewer decision.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines import learning_outcome_engine
from app.engines.equivalence_engine import (
    aspect_content_support,
    build_equivalence,
    criterion_aspects,
    parse_prerequisite_criteria,
    propose_prerequisite_candidates,
)
from app.engines.equations import learning_gap, weighted_coverage
from app.engines.semantic_engine import compare_texts, model_status
from app.models import (
    AcademicRecord,
    Analysis,
    AnalysisPair,
    AIPipelineRun,
    AISuggestion,
    CompetencyGap,
    CompetencyRequirement,
    CourseVersion,
    RecoveryItem,
    RecoveryPlan,
    StudentCase,
    SyllabusCourse,
)
from app.services.analysis_service import (
    _get_settings,
    _pair_target_versions,
    compute_and_store_gaps,
    compute_coverage_for_analysis,
    ensure_competency_requirements_for_versions,
    generate_recovery_plan,
    pair_prerequisite_detail,
    run_analysis,
    source_course_evidence,
)
from app.services.grade_evidence import verified_pass_state
from app.services.marksheet_evidence import import_marksheet_evidence_automated

THRESHOLD_DEFAULT = 0.75
SUGGEST_BAND = 0.10

# Tokenisation for grounded module/term evidence (same shape as the
# prerequisite engine's token rules: stop-words and generic level words carry
# no subject meaning and never count as evidence).
_TOKEN_STOPWORDS = {
    "and", "or", "the", "of", "for", "to", "a", "an", "in", "on", "with",
    "at", "by", "is", "are", "be", "using", "use", "used", "its", "it",
}
_GENERIC_LEVEL_TOKENS = {
    "fundamental", "fundamentals", "basic", "basics", "introductory",
    "introduction", "intro", "elementary", "general", "core", "simple",
    "small", "appropriate", "suitable",
}


def _evidence_tokens(text: Optional[str]) -> set[str]:
    return {
        t for t in re.findall(r"[a-z0-9]+", (text or "").lower())
        if t not in _TOKEN_STOPWORDS and t not in _GENERIC_LEVEL_TOKENS
    }


def _cog_bounds(eqj: dict[str, Any]) -> tuple[Optional[float], dict[str, Any]]:
    """S_cog with explicit bounds when the stored result is partial.

    ``provisional_incomplete`` keeps the mean of the VALID outcome pairs but
    the skipped pairs carry no Bloom data — their true scores lie in [0, 1].
    Lower bound scores every skipped pair 0, upper bound scores every skipped
    pair 1. The value is never presented as a complete component, and
    insufficient evidence stays missing (never zero-filled).
    """
    cog = eqj.get("S_cog_detail", {}) or {}
    status = cog.get("status")
    value = cog.get("value")
    inputs = cog.get("inputs") or {}
    n_pairs = int(inputs.get("n_pairs") or 0)
    n_valid = int(inputs.get("n_valid") or 0)
    if status == "ok" and value is not None:
        return float(value), {
            "status": "ok",
            "value_basis": "observed",
            "lower": float(value),
            "upper": float(value),
            "n_pairs": n_pairs,
            "n_valid": n_valid,
            "detail": "complete cognitive evidence (all outcome pairs valid)",
        }
    if status == "provisional_incomplete" and value is not None and n_pairs > 0:
        v = float(value)
        lower = v * n_valid / n_pairs
        upper = (v * n_valid + (n_pairs - n_valid)) / n_pairs
        return lower, {
            "status": "provisional_incomplete",
            "value_basis": "lower_bound",
            "value_retained": v,
            "lower": round(lower, 6),
            "upper": round(upper, 6),
            "n_pairs": n_pairs,
            "n_valid": n_valid,
            "skipped": int(inputs.get("skipped") or (n_pairs - n_valid)),
            "detail": (
                f"{n_pairs - n_valid} of {n_pairs} outcome pair(s) lacked usable "
                f"Bloom data; retained mean {v:.4f} over the {n_valid} valid pair(s) "
                f"bounds to {lower:.4f}-{upper:.4f} — partial, never a complete "
                "S_cog component"
            ),
        }
    return None, {
        "status": status or "insufficient_evidence",
        "detail": (
            "no usable cognitive evidence — S_cog missing, never zero-filled"
        ),
    }


def _json(v: Any) -> str:
    return json.dumps(v, default=str)


def _loads(s: Optional[str]) -> Any:
    if not s:
        return {}
    try:
        return json.loads(s)
    except ValueError:
        return {}


def _get_record(db: Session, record_id: Optional[int]) -> Optional[AcademicRecord]:
    if record_id is None:
        return None
    return db.get(AcademicRecord, record_id)


def _semester3_target_versions(db: Session, case_id: int) -> list[CourseVersion]:
    """ALL Semester-3 TARGET course versions of a case, paired or not.

    Semester number comes from the linked detailed-syllabus record
    (`syllabus_courses.semester_number`) — never from a title guess. Courses
    without a syllabus link are excluded, so Semester 1-2 targets with no
    detailed syllabus are never pulled in.
    """
    out: list[CourseVersion] = []
    seen: set[int] = set()
    recs = (
        db.query(AcademicRecord)
        .filter(AcademicRecord.case_id == case_id, AcademicRecord.role == "target")
        .all()
    )
    for r in recs:
        cv = db.get(CourseVersion, r.course_version_id)
        if cv is None or cv.id in seen or not cv.syllabus_course_id:
            continue
        sc = db.get(SyllabusCourse, cv.syllabus_course_id)
        if sc is None or sc.semester_number != 3:
            continue
        seen.add(cv.id)
        out.append(cv)
    return out


def _source_evidence_rows(db: Session, case_id: int) -> list[dict[str, Any]]:
    """Source-course evidence rows + detailed-syllabus content fallback.

    `analysis_service.source_course_evidence` supplies the verified-pass state
    and the CourseVersion text columns. When those text columns are empty
    (common for source courses whose detail lives only in the imported
    detailed syllabus), the stored syllabus objectives / module content /
    outcome lines are composed in so prerequisite evidence never degrades to a
    title-only comparison.
    """
    rows = source_course_evidence(db, case_id)
    for row in rows:
        if row.get("syllabus_text"):
            continue
        rec = _get_record(db, row.get("record_id"))
        cv = rec.course_version if rec else None
        if cv is None or not cv.syllabus_course_id:
            continue
        sc = db.get(SyllabusCourse, cv.syllabus_course_id)
        if sc is None:
            continue
        parts = [sc.objectives_text or ""]
        parts.extend(f"{m.title or ''} {m.content or ''}" for m in sc.modules)
        parts.append(" ".join(o.description or "" for o in sc.outcomes))
        composed = "\n".join(p for p in parts if p and p.strip()).strip()
        if composed:
            row["syllabus_text"] = composed
            if not row.get("objectives_text"):
                row["objectives_text"] = sc.objectives_text
    return rows


def _module_evidence_for(
    db: Session, source_version: Optional[CourseVersion], text: Optional[str], limit: int = 2
) -> list[dict[str, Any]]:
    """Grounded module-level evidence for ONE target outcome text.

    Matches distinctive (non-generic) outcome terms against the SOURCE
    course's detailed-syllabus module titles + content. Purely lexical and
    read-only: it documents which stored module content shares the outcome's
    academic terms. It never changes a coverage decision and never claims
    that module overlap proves proven coverage.
    """
    if source_version is None or not source_version.syllabus_course_id or not text:
        return []
    sc = db.get(SyllabusCourse, source_version.syllabus_course_id)
    if sc is None:
        return []
    out_tokens = _evidence_tokens(text)
    if not out_tokens:
        return []
    rows: list[dict[str, Any]] = []
    for mo in sc.modules:
        mo_tokens = _evidence_tokens(f"{mo.title or ''} {mo.content or ''}")
        hit = sorted(out_tokens & mo_tokens)
        # >= 2 distinctive shared terms: one shared word is never evidence.
        if len(hit) < 2:
            continue
        rows.append({
            "module_index": mo.module_index,
            "module_type": mo.module_type,
            "title": mo.title,
            "hours": mo.hours,
            "matched_terms": hit,
            "term_ratio": round(len(hit) / len(out_tokens), 4),
            "evidence_role": "source syllabus module content (lexical term overlap)",
        })
    rows.sort(key=lambda r: (-r["term_ratio"], r["module_index"]))
    return rows[:limit]


def run_full_ai_analysis(db: Session, case_id: int) -> dict[str, Any]:
    """Idempotent one-click AI-provisional run. Returns stage statuses."""
    case = db.query(Analysis).filter_by(case_id=case_id).order_by(Analysis.id.desc()).first()
    if case is None:
        case = run_analysis(db, case_id)
    analysis = case

    # Stored settings merged over documented defaults — the SAME settings the
    # production analysis engine and the Settings UI use, so thresholds,
    # weights and mode can never diverge between views.
    settings = _get_settings(db)
    coverage_threshold = float(settings.get("coverage_threshold", THRESHOLD_DEFAULT))
    partial_policy = settings.get("partial_policy", "treat_as_not_covered")
    weights = settings.get("equivalence_weights", {})
    mode = settings.get("equivalence_mode", "partial")
    if mode not in ("strict", "partial"):
        mode = "partial"

    ms = model_status()
    method = ms.get("semantic_method", "lexical_baseline")
    smodel = ms.get("model_name")

    stages: list[dict[str, Any]] = []
    warnings: list[str] = []
    suggestions: list[dict[str, Any]] = []

    def note(msg: str) -> None:
        warnings.append(msg)

    def outcome_lists_for_pair(pair: AnalysisPair) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        src = _get_record(db, pair.source_record_id)
        tgt = _get_record(db, pair.target_record_id)
        sv = src.course_version if src else None
        tv = tgt.course_version if tgt else None
        src_list = [
            {
                "id": o.id,
                "outcome_code": o.outcome_code,
                "description": o.description,
                "bloom_level": o.bloom_level,
                "importance_weight": o.importance_weight,
            }
            for o in (sv.outcomes if sv else [])
        ]
        tgt_list = [
            {
                "id": o.id,
                "outcome_code": o.outcome_code,
                "description": o.description,
                "bloom_level": o.bloom_level,
                "importance_weight": o.importance_weight,
            }
            for o in (tv.outcomes if tv else [])
        ]
        return src_list, tgt_list

    # Stage 0: automated marksheet evidence import (safe exact matches only;
    # no manual row selection or reviewer name; never fabricates a reviewer).
    auto_import = import_marksheet_evidence_automated(db, case_id)
    for w in auto_import.get("warnings") or []:
        note(w)
    stages.append({
        "name": "automated_marksheet_import",
        "status": "completed" if auto_import.get("available") else "insufficient_evidence",
        "detail": (
            f"imported {auto_import.get('imported', 0)} new; "
            f"{auto_import.get('skipped_existing', 0)} already present; "
            f"{auto_import.get('blocked', 0)} blocked; "
            f"{auto_import.get('excluded_audits', 0)} zero-credit audits excluded "
            "(evidence_status=marksheet-transcribed, review_status=pending_human_review)"
        ),
    })

    # Stage 1: evidence reconciliation (read-only warnings; nothing fabricated)
    src_recs = db.query(AcademicRecord).filter_by(case_id=case_id, role="source").all()
    tgt_recs = db.query(AcademicRecord).filter_by(case_id=case_id, role="target").all()
    missing_grades = [_course_code(r) for r in src_recs if not r.evidence]
    dup_codes = [c for c in {_course_code(r) for r in src_recs} if sum(1 for r in src_recs if _course_code(r) == c) > 1]
    if missing_grades:
        note(f"Source records without marksheet evidence: {missing_grades}")
    if dup_codes:
        note(f"Duplicate source course codes: {dup_codes}")
    if not tgt_recs:
        note("No target records linked for this case.")
    stages.append({
        "name": "evidence_reconciliation",
        "status": "completed",
        "detail": f"{len(src_recs)} source / {len(tgt_recs)} target records; warnings={len(warnings)}",
    })

    # Stage 1.5: refresh evidence gate (marksheet-transcribed now appears as pass)
    pairs = analysis.pairs
    changed = 0
    for pair in pairs:
        src_rec = _get_record(db, pair.source_record_id)
        if src_rec is None:
            continue
        cv = src_rec.course_version
        source_verified = bool(src_rec.verified)
        source_passed, pass_basis = verified_pass_state(src_rec, cv, src_rec.evidence)
        # Build updated evidence gate
        evidence_gate = {"source_verified": source_verified, "source_passed": source_passed, "pass_basis": pass_basis}
        # Re-evaluate pair_status against stored Eq.5 (unchanged), using the new gate
        prev_eqj = _loads(pair.equivalence_json) or {}
        eq5_status = prev_eqj.get("equation5", {}).get("status")
        eq5_score = prev_eqj.get("equation5", {}).get("value")
        # Determine status per policy
        if not source_verified:
            new_pair_status = "insufficient_evidence"
            new_insufficient_reason = (
                "Source record is unverified; Eq.5 output is retained for transparency "
                "but the pair cannot be counted as a potential equivalence."
            )
        elif not source_passed:
            new_pair_status = "insufficient_evidence"
            new_insufficient_reason = (
                f"Source course has no verified pass evidence ({pass_basis}); "
                "failed or unproven prior learning cannot support a potential "
                "equivalence."
            )
        elif eq5_status == "ok" and eq5_score is not None:
            new_pair_status = "evidence_supported"
            new_insufficient_reason = None
        else:
            missing = (prev_eqj.get("equation5") or {}).get("inputs", {}).get("missing_components")
            new_pair_status = "insufficient_evidence"
            new_insufficient_reason = (
                "Eq.5 did not produce a qualified score"
                + (f" (missing components: {missing})" if missing else "")
                + "."
            )
        # If gate changed, persist
        prev_eqj = _loads(pair.equivalence_json) or {}
        if prev_eqj.get("evidence_gate") != evidence_gate:
            prev_eqj["evidence_gate"] = evidence_gate
            pair.equivalence_json = _json(prev_eqj)
            # Update status fields
            pair.pair_status = new_pair_status
            pair.insufficient_reason = new_insufficient_reason
            changed += 1
    if changed:
        db.flush()
    stages.append({
        "name": "evidence_gate_refresh",
        "status": "completed",
        "detail": f"refreshed evidence gate for {changed} of {len(pairs)} pairs",
    })

    # Stage 2: course matching (reuse existing pairs; never duplicate)
    stages.append({
        "name": "course_matching",
        "status": "completed",
        "detail": f"{len(pairs)} pair(s) from analysis #{analysis.id}",
    })

    # Stage 3: AI outcome suggestions (separate from human fields)
    ai_outcome_sugs: list[dict[str, Any]] = []
    mapping_suggestion_by_id: dict[int, dict[str, Any]] = {}
    for pair in pairs:
        src, tgt = outcome_lists_for_pair(pair)
        if not tgt:
            note(f"Pair {pair.source_code}->{pair.target_code}: no target outcome evidence.")
            continue
        src_rec = _get_record(db, pair.source_record_id)
        src_cv = src_rec.course_version if src_rec else None
        src_by_code = {s.get("outcome_code", f"id{s['id']}"): s for s in src}
        for t in tgt:
            best_score = -1.0
            best_src: Optional[dict[str, Any]] = None
            detail: dict[str, Any] = {}
            for s in src:
                d = compare_texts(s.get("description"), t.get("description"))
                if d.get("status") != "ok":
                    continue
                score = float(d.get("bounded_score") or 0.0)
                if score > best_score:
                    best_score, best_src, detail = score, s, d
            modules = _module_evidence_for(db, src_cv, t.get("description"))
            if best_src is None:
                decision, confidence, evidence, reason = (
                    "insufficient_evidence", "none",
                    "No comparable source outcome; target outcome unresolved.",
                    "No source outcome evidence available for comparison.",
                )
                payload_method = method
            else:
                score = best_score
                if score >= coverage_threshold:
                    decision = "covered"
                elif score < coverage_threshold - SUGGEST_BAND:
                    decision = "not_covered"
                else:
                    decision = "uncertain"
                b = best_src
                evidence = (
                    f"Best match {b.get('outcome_code')} score={score:.4f} "
                    f"(threshold={coverage_threshold}, method={method}, "
                    f"bloom source={b.get('bloom_level')} target={t.get('bloom_level')})."
                )
                if modules:
                    evidence += (
                        " Source module evidence: "
                        + "; ".join(
                            f"M{m['module_index']} '{m['title']}' "
                            f"(terms: {', '.join(m['matched_terms'])})"
                            for m in modules
                        )
                        + "."
                    )
                else:
                    evidence += (
                        " No source module content shares this outcome's distinctive "
                        "terms (module evidence absent — module overlap is not "
                        "claimed)."
                    )
                reason = (
                    f"Heuristic: similarity {score:.2f} {'meets' if decision == 'covered' else 'below'} "
                    f"threshold {coverage_threshold}. Similarity alone does NOT prove "
                    "learning-outcome coverage — faculty review required."
                )
                confidence = ("high" if decision == "covered" and score >= coverage_threshold + SUGGEST_BAND else
                              ("medium" if decision == "covered" else ("low" if decision == "uncertain" else "low")))
                payload_method = detail.get("method") or method
            payload = {
                "target_outcome_id": t["id"],
                "target_outcome_code": t.get("outcome_code"),
                "source_outcome_id": best_src.get("id") if best_src else None,
                "decision": decision,
                "confidence": confidence,
                "similarity": round(best_score, 6) if best_src else None,
                "coverage_threshold": coverage_threshold,
                "method": payload_method,
                "evidence": evidence,
                "reason": reason,
                "pair_code": f"{pair.source_code}->{pair.target_code}",
                "module_evidence": modules,
                "module_evidence_absent": bool(not modules),
            }
            ai_outcome_sugs.append(payload)
            mapping_suggestion_by_id[t["id"]] = payload
            suggestions.append({
                "pair_id": pair.id, "kind": "outcome", "ref_id": t["id"],
                "method": payload_method,
                "state": "provisional" if decision != "insufficient_evidence" else "insufficient_evidence",
                "payload": payload,
            })
    stages.append({
        "name": "ai_outcome_suggestions",
        "status": "completed" if ai_outcome_sugs else "insufficient_evidence",
        "detail": f"{len(ai_outcome_sugs)} outcome suggestion(s) (heuristic, not faculty decisions)",
    })

    # Stage 4: AI-provisional Eq.3/Eq.4 (production equations)
    human_flags = {m.target_outcome_id: m.covered_flag for m in analysis.outcome_mappings}
    outcome_rows: list[dict[str, Any]] = []
    unresolved = 0
    ai_used = 0
    for m in analysis.outcome_mappings:
        flag = m.covered_flag
        source = "human_reviewer"
        if flag is None:
            payload = mapping_suggestion_by_id.get(m.target_outcome_id)
            if payload is None:
                unresolved += 1
                continue
            flag = True if payload["decision"] == "covered" else (
                False if payload["decision"] == "not_covered" else None)
            source = "ai_provisional"
            ai_used += 1
        if flag is None:
            unresolved += 1
            continue
        weight, _ = learning_outcome_engine.resolve_importance_weight(
            m.importance_weight, m.target_outcome_id)
        outcome_rows.append({"id": m.target_outcome_id, "weight": weight, "covered": bool(flag)})
    cov = weighted_coverage(outcome_rows)
    gap = learning_gap(cov.value) if cov.status.value == "ok" else None
    eq3eq4 = {
        "state": "ai_provisional",
        "method": method,
        "threshold": coverage_threshold,
        "equation3": cov.to_dict(),
        "equation4": gap.to_dict() if gap else None,
        "unresolved_count": unresolved,
        "explanation": (
            "AI-provisional Eq.3/Eq.4: human-reviewed mappings kept as decided; "
            "pending mappings use heuristic suggestions only."
        ),
    }
    suggestions.append({
        "pair_id": None, "kind": "eq3eq4", "ref_id": None,
        "method": method, "state": cov.status.value,
        "payload": eq3eq4,
    })
    stages.append({
        "name": "ai_eq3eq4_provisional",
        "status": cov.status.value,
        "detail": f"unresolved={unresolved}; eq3={cov.status.value}",
    })

    # Stage 5: AI prerequisite suggestions + provisional Eq.5
    # Evidence comes from the REAL stored source-course evidence rows
    # (syllabus/objectives/description text + verified pass state), never from
    # course titles alone. Decisions are four-valued: supported (stored content
    # evidences the aspect AND a verified pass), contradicted (a printed FAIL
    # grade on the matching course — positive negative evidence), uncertain
    # (title-only / area-level match, or pass unproven) and missing (no source
    # course evidences this criterion — unknown, never confirmed unsatisfied).
    ai_pre_sugs: list[dict[str, Any]] = []
    source_rows = _source_evidence_rows(db, case_id)
    rows_by_record = {r.get("record_id"): r for r in source_rows}
    for pair in pairs:
        tgt = _get_record(db, pair.target_record_id)
        tv = tgt.course_version if tgt else None
        text = tv.prerequisites_text if tv else None
        criteria = parse_prerequisite_criteria(text or "")
        if not criteria:
            continue
        detail = pair_prerequisite_detail(db, pair)
        existing_statuses = {r["criterion"]: r["status"] for r in detail.get("criteria", [])}
        candidates = propose_prerequisite_candidates(criteria, source_rows)
        for crit in criteria:
            if existing_statuses.get(crit) in ("matched", "unmatched", "provisional"):
                continue  # human reviewer decision preserved (any of them)
            cand = candidates.get(crit) or []
            best = cand[0] if cand else None
            # Candidates carry rank metadata only — merge the FULL evidence row
            # (syllabus/objectives/description text + pass state) so content
            # support and verified pass are judged on the stored evidence.
            best_row = rows_by_record.get((best or {}).get("record_id")) or {}
            evidence_course = {**best_row, **(best or {})} if best else {}
            aspects = criterion_aspects(crit) or [crit]
            supports = (
                [aspect_content_support(a, evidence_course) for a in aspects]
                if best else []
            )
            n_content = sum(1 for s in supports if s["support"] == "stored_content")
            n_title = sum(1 for s in supports if s["support"] == "title_only")
            best_passed = bool(best_row.get("passed")) if best else False
            best_pass_status = best_row.get("pass_status") or (best or {}).get("pass_status")
            sim = float(best.get("similarity") or 0.0) if best else None
            if best is None:
                dec = "missing"
                evidence = (
                    "No stored source course evidences this prerequisite "
                    "(unknown — never counted as confirmed unsatisfied)."
                )
                reason = (
                    "No source-course evidence for this criterion; evidence "
                    "pending, reviewer decision required."
                )
            elif best_pass_status == "fail":
                dec = "contradicted"
                evidence = (
                    f"Source {best.get('course_code')} carries a printed FAIL grade "
                    f"({best_row.get('evidence_basis') or best.get('evidence_basis') or 'stored evidence'}); "
                    "the matching prior learning is not evidenced."
                )
                reason = (
                    "Printed fail grade on the matching source course — positive "
                    "negative evidence; reviewer confirmation required."
                )
            elif n_content == len(aspects) and best_passed:
                dec = "supported"
                evidence = (
                    f"Source {best.get('course_code')} stored content evidences all "
                    f"aspect(s) {', '.join(aspects)} "
                    f"(terms: {', '.join(sorted({t for s in supports for t in s['matched_terms']}))}); "
                    f"verified pass ({best_row.get('evidence_basis')}). "
                    f"Candidate rank score={sim:.4f}."
                )
                reason = (
                    "Stored syllabus/objectives/description content evidences this "
                    "prerequisite and the source record shows a verified pass; "
                    "advisory only — reviewer confirmation required."
                )
            elif n_content or n_title:
                dec = "uncertain"
                kind = "stored content" if n_content else "title only"
                evidence = (
                    f"Source {best.get('course_code')}: {kind} match for "
                    f"{n_content + n_title}/{len(aspects)} aspect(s); pass evidence "
                    f"{'present' if best_passed else 'absent'} "
                    f"({best_row.get('evidence_basis') or 'none'}). "
                    f"Candidate rank score={sim:.4f}."
                )
                reason = (
                    "Partial or title-level evidence only — a title match or an "
                    "unproven pass never proves prerequisite satisfaction; "
                    "unknown, reviewer decision required."
                )
            else:
                dec = "uncertain"
                evidence = (
                    f"Source {best.get('course_code')}: vocabulary/area-level "
                    f"agreement only, no stored content or title evidence for the "
                    f"aspect(s). Candidate rank score={sim:.4f}."
                )
                reason = (
                    "Area-level agreement only; no stored content evidence — "
                    "unknown, reviewer decision required."
                )
            payload = {
                "pair_code": f"{pair.source_code}->{pair.target_code}",
                "criterion": crit,
                "decision": dec,
                "score": round(sim, 4) if sim is not None else None,
                "source_course": (best or {}).get("course_code"),
                "source_course_title": (best or {}).get("course_title"),
                "evidence": evidence,
                "reason": reason,
                "aspect_supports": supports,
                "candidate_count": len(cand),
                "human_status": existing_statuses.get(crit) or "missing",
                "evidence_source": "stored source-course evidence (syllabus/objectives/description + grade evidence)",
            }
            ai_pre_sugs.append(payload)
            suggestions.append({
                "pair_id": pair.id, "kind": "prerequisite", "ref_id": None,
                "method": method, "state": "provisional",
                "payload": payload,
            })
    stages.append({
        "name": "ai_prerequisite_suggestions",
        "status": "completed" if ai_pre_sugs else "insufficient_evidence",
        "detail": (
            f"{len(ai_pre_sugs)} prerequisite aspect suggestion(s) from stored "
            "source-course evidence (advisory only)"
        ),
    })

    # Stage 6: provisional Eq.5 (production engine, stored mode/weights)
    eq5_rows: list[dict[str, Any]] = []
    for pair in pairs:
        sem = _loads(pair.semantic_json)
        cov = _loads(pair.coverage_json)
        eqj = _loads(pair.equivalence_json)
        work = _loads(pair.workload_json)
        pre = eqj.get("S_pre_detail", {})
        s_sem = sem.get("bounded_score") if sem.get("status") == "ok" else None
        s_lo = cov.get("equation3", {}).get("value") if cov.get("status") == "ok" else None
        s_cog, cog_detail = _cog_bounds(eqj)
        s_work = work.get("value") if work.get("status") == "ok" else None
        s_pre = pre.get("value") if pre.get("status") == "ok" else None
        eq5_pack = build_equivalence(s_sem, s_lo, s_cog, s_work, s_pre, weights, mode=mode)
        eq5_rows.append({
            "pair_id": pair.id,
            "pair_code": f"{pair.source_code}->{pair.target_code}",
            "equation5": eq5_pack["equation5"],
            "mode": mode,
            "components": {
                "S_sem": s_sem, "S_lo": s_lo, "S_cog": s_cog,
                "S_work": s_work, "S_pre": s_pre,
            },
            "S_cog_detail": cog_detail,
        })
    eq5_qualified = sum(
        1 for r in eq5_rows if (r.get("equation5") or {}).get("status") == "ok"
    )
    suggestions.append({
        "pair_id": None, "kind": "eq5", "ref_id": None,
        "method": "production_engine", "state": "provisional",
        "payload": {"eq5_rows": eq5_rows},
    })
    stages.append({
        "name": "ai_eq5_provisional",
        "status": "completed",
        "detail": (
            f"{len(eq5_rows)} provisional Eq.5 score(s) ({mode} mode, stored "
            f"threshold={coverage_threshold}): "
            f"{eq5_qualified} qualified, {len(eq5_rows) - eq5_qualified} incomplete"
        ),
    })

    # Stage 6b: AI-provisional PAIRWISE Eq.5 — reuses production
    # build_equivalence + stored weights. Pair-specific S_lo denominator is
    # ALL required target outcomes (uncertain kept in denominator: lower bound
    # counts them not-covered, upper bound counts them covered — never
    # resolved-subset-as-full coverage). S_pre: uncertain criteria are unknown
    # (lower bound counts them not satisfied, labeled as assumption — never
    # confirmed unsatisfied). Three states: evidence_supported_complete /
    # provisional_estimate / insufficient_evidence. Human Eq.5 untouched.
    out_decisions: dict[tuple[int, int], str] = {}
    pre_decisions: dict[int, dict[str, dict[str, Any]]] = {}
    for s in suggestions:
        if s.get("pair_id") is None:
            continue
        if s["kind"] == "outcome":
            out_decisions[(s["pair_id"], s.get("ref_id"))] = s["payload"].get("decision")
        elif s["kind"] == "prerequisite":
            pre_decisions.setdefault(s["pair_id"], {})[
                s["payload"].get("criterion")
            ] = s["payload"]

    def _ai_s_lo(p: AnalysisPair) -> tuple[Optional[float], dict[str, Any]]:
        total_n = resolved_n = unresolved_n = 0
        total_w = cov_w = unres_w = 0.0
        for m in analysis.outcome_mappings:
            if m.pair_id != p.id:
                continue
            w, _ = learning_outcome_engine.resolve_importance_weight(
                m.importance_weight, m.target_outcome_id)
            total_n += 1
            total_w += w
            flag: Optional[bool]
            if m.covered_flag is not None:
                flag = bool(m.covered_flag)  # human decision always wins
            else:
                d = out_decisions.get((p.id, m.target_outcome_id))
                flag = True if d == "covered" else (False if d == "not_covered" else None)
            if flag is None:
                unresolved_n += 1
                unres_w += w
            else:
                resolved_n += 1
                if flag:
                    cov_w += w
        if total_n == 0 or total_w <= 0:
            return None, {"total": 0, "resolved": 0, "unresolved": 0,
                          "detail": "no required target outcomes for this pair"}
        lower = cov_w / total_w
        upper = (cov_w + unres_w) / total_w
        return lower, {
            "value_basis": "lower_bound" if unresolved_n else "observed",
            "lower": round(lower, 6),
            "upper": round(upper, 6),
            "total": total_n,
            "resolved": resolved_n,
            "unresolved": unresolved_n,
            "total_weight": round(total_w, 6),
            "resolved_covered_weight": round(cov_w, 6),
            "unresolved_weight": round(unres_w, 6),
            "denominator": "ALL required target outcomes for this pair "
                           "(uncertain outcomes stay in the denominator)",
            "detail": (
                f"{resolved_n}/{total_n} outcomes resolved; "
                f"{unresolved_n} uncertain kept in denominator "
                f"(lower {lower:.4f} counts them not-covered, "
                f"upper {upper:.4f} counts them covered); "
                "pair-specific, never analysis-wide"
            ),
        }

    def _ai_s_pre(p: AnalysisPair) -> tuple[Optional[float], dict[str, Any]]:
        tgt = _get_record(db, p.target_record_id)
        tv = tgt.course_version if tgt else None
        criteria = parse_prerequisite_criteria((tv.prerequisites_text if tv else "") or "")
        if not criteria:
            return None, {"detail": "no prerequisite criteria on target course"}
        # Human reviewer decisions always win; AI decisions only fill criteria
        # the reviewer has not decided yet.
        human = {r["criterion"]: r["status"] for r in pair_prerequisite_detail(db, p).get("criteria", [])}
        ai = pre_decisions.get(p.id, {})
        decs: dict[str, str] = {}
        for c in criteria:
            h = human.get(c)
            if h == "matched":
                decs[c] = "satisfied"
            elif h == "unmatched":
                decs[c] = "not_satisfied"          # reviewer's definitive verdict
            elif h == "provisional":
                decs[c] = "unknown"                # decided, evidence unverified
            else:
                payload = ai.get(c) or {}
                d = payload.get("decision")
                decs[c] = d if d in ("supported", "contradicted", "uncertain", "missing") else "missing"
        n = len(criteria)
        sat = sum(1 for c in criteria if decs[c] in ("supported", "satisfied"))
        unsat = sum(1 for c in criteria if decs[c] in ("contradicted", "not_satisfied"))
        unk = n - sat - unsat
        partial = [
            {
                "criterion": c,
                "decision": decs[c],
                "source_course": (ai.get(c) or {}).get("source_course"),
                "aspect_supports": (ai.get(c) or {}).get("aspect_supports"),
                "evidence": (ai.get(c) or {}).get("evidence"),
            }
            for c in criteria
        ]
        if sat == 0 and unsat == 0:
            # No criterion has ANY definitive verdict: a lower-bound of 0 would
            # zero-fill the factor (never allowed). Truthful result is
            # "cannot score", with the partial aspect-level evidence listed so
            # the reader sees exactly what exists and what is missing.
            return None, {
                "unknown": n,
                "supported": 0,
                "not_satisfied": 0,
                "total": n,
                "decisions": decs,
                "criteria_evidence": partial,
                "detail": (
                    f"all {n} criterion/criteria lack a definitive "
                    "satisfied/not-satisfied verdict (partial aspect-level "
                    "evidence may exist — see criteria_evidence); S_pre is not "
                    "scored because a factor is never zero-filled, and unknown "
                    "is never treated as confirmed unsatisfied"
                ),
            }
        lower = sat / n
        upper = (sat + unk) / n
        return lower, {
            "value_basis": "lower_bound" if unk else "observed",
            "lower": round(lower, 6),
            "upper": round(upper, 6),
            "supported": sat,
            "not_satisfied": unsat,
            "unknown": unk,
            "total": n,
            "decisions": decs,
            "detail": (
                f"{sat} satisfied / {unsat} not satisfied / {unk} unknown "
                f"of {n} criteria; unknown counted as NOT satisfied only "
                "for the lower bound — unknown, never confirmed unsatisfied"
                if unk else
                f"{sat}/{n} criteria satisfied (all decisions definitive)"
            ),
        }

    ai_eq5_pair_rows: list[dict[str, Any]] = []
    n_evidence = n_provisional = 0
    for pair in pairs:
        sem = _loads(pair.semantic_json)
        eqj = _loads(pair.equivalence_json)
        work = _loads(pair.workload_json)
        s_sem = sem.get("bounded_score") if sem.get("status") == "ok" else None
        s_cog, cog_detail = _cog_bounds(eqj)
        s_work = work.get("value") if work.get("status") == "ok" else None
        s_lo, lo_detail = _ai_s_lo(pair)
        s_pre, pre_detail = _ai_s_pre(pair)
        lo_unc = lo_detail.get("unresolved", 0)
        pre_unc = pre_detail.get("unknown", 0)
        cog_unc = cog_detail.get("status") == "provisional_incomplete"
        eq5_pack = build_equivalence(s_sem, s_lo, s_cog, s_work, s_pre, weights, mode=mode)
        eq5p = eq5_pack["equation5"]
        # upper-bound variant: same factors, uncertainties maximally favourable
        eq5_up = build_equivalence(
            s_sem, lo_detail.get("upper") if s_lo is not None else None,
            cog_detail.get("upper") if s_cog is not None else None,
            s_work, pre_detail.get("upper") if s_pre is not None else None,
            weights, mode=mode,
        )["equation5"]
        complete = eq5p.get("status") == "ok"
        missing = (eq5p.get("inputs") or {}).get("missing_components") or []
        has_uncertainty = bool(lo_unc or pre_unc or cog_unc)
        if not complete:
            state = "insufficient_evidence"
        elif has_uncertainty:
            state = "provisional_estimate"
            n_provisional += 1
        else:
            state = "evidence_supported_complete"
            n_evidence += 1
        assumptions: list[str] = []
        if complete and lo_unc:
            assumptions.append(
                f"S_lo lower-bound assumption: {lo_unc} uncertain outcome(s) "
                f"kept in denominator and counted as not-covered "
                f"(bounds {lo_detail['lower']:.4f}-{lo_detail['upper']:.4f}); "
                "subset coverage is never reported as full coverage"
            )
        if complete and pre_unc:
            assumptions.append(
                f"S_pre lower-bound assumption: {pre_unc} uncertain "
                "prerequisite criterion/criteria counted as not satisfied "
                f"(bounds {pre_detail['lower']:.4f}-{pre_detail['upper']:.4f}); "
                "unknown is not confirmed unsatisfied"
            )
        if complete and cog_unc:
            assumptions.append(
                "S_cog lower-bound assumption: partial cognitive evidence "
                f"(valid {cog_detail.get('n_valid')}/{cog_detail.get('n_pairs')} "
                "outcome pairs) — skipped pairs scored 0 for the lower bound and "
                f"1 for the upper bound ({cog_detail['lower']:.4f}-"
                f"{cog_detail['upper']:.4f}); never a complete component"
            )
        factors = {
            "S_sem": {"value": s_sem, "source": "stored production semantic (syllabus text)"},
            "S_lo": {"value": s_lo, "source": "AI-provisional pair-specific Eq.3", **lo_detail},
            "S_cog": {"value": s_cog, "source": "stored production cognitive evidence", **cog_detail},
            "S_work": {"value": s_work, "source": "stored production workload"},
            "S_pre": {"value": s_pre, "source": "AI prerequisite suggestions", **pre_detail},
        }
        limitations = [
            "AI-provisional only — not a faculty decision; human Eq.5 and "
            "approvals unchanged; never counts as a fully evidence-qualified match.",
            "S_lo is pair-specific (this pair's outcome decisions), never the "
            "analysis-wide Eq.3.",
        ]
        gate = eqj.get("evidence_gate") or {}
        if gate and not gate.get("source_passed"):
            qualification = "excluded_source_evidence_gate"
            limitations.append(
                "Source evidence gate fails "
                f"({gate.get('pass_basis') or 'no verified pass evidence'}): "
                "excluded from transferable-credit qualification."
            )
        else:
            qualification = "ai_provisional_only_never_auto_qualifies"
        if complete and has_uncertainty:
            limitations.append(
                "Lower-bound inputs: score is a conservative provisional "
                "estimate with explicit uncertainty bounds, not observed "
                "full coverage."
            )
        if not complete:
            limitations.append(
                f"Missing factors {missing} are never zero-filled or assumed; "
                "no Eq.5 score is produced."
            )
        ai_eq5_pair_rows.append({
            "pair_id": pair.id,
            "pair_code": f"{pair.source_code}->{pair.target_code}",
            "state": state,
            "score": eq5p.get("value") if complete else None,
            "score_lower": eq5p.get("value") if complete else None,
            "score_upper": eq5_up.get("value") if eq5_up.get("status") == "ok" else None,
            "score_basis": (
                "lower_bound" if (complete and has_uncertainty)
                else ("observed" if complete else "none")
            ),
            "evidence_qualified": False,
            "qualification": qualification,
            "assumptions": assumptions,
            "missing_factors": missing,
            "factors": factors,
            "calculation": {
                "formula": eq5p.get("formula"),
                "steps": eq5p.get("steps"),
                "explanation": eq5p.get("explanation"),
                "mode": mode,
            },
            "source_evidence_gate": gate or None,
            "human_eq5_status": pair.eq5_status,
            "human_eq5_score": pair.eq5_score,
            "method": method,
            "limitations": limitations,
        })
        suggestions.append({
            "pair_id": pair.id, "kind": "eq5_ai_provisional", "ref_id": None,
            "method": method,
            "state": state,
            "payload": ai_eq5_pair_rows[-1],
        })
    human_qualified = sum(1 for p in pairs if p.eq5_status == "ok")
    n_insufficient = len(pairs) - n_evidence - n_provisional
    stages.append({
        "name": "ai_eq5_pairwise_provisional",
        "status": "completed",
        "detail": (
            f"evaluated {len(pairs)}; evidence-supported complete {n_evidence}; "
            f"provisional estimates (lower-bound inputs) {n_provisional}; "
            f"insufficient-evidence {n_insufficient}; "
            f"human-qualified {human_qualified} (unchanged)"
        ),
    })

    # Stage 7: competency Eq.6 — derive traceable requirements from ALL target
    # versions of this analysis's pairs PLUS every Semester-3 target course of
    # the case (paired or not), so unpaired Semester-3 courses still receive
    # requirements and stay visible as unmatched/evidence-pending instead of
    # silently disappearing from Eq.6/Eq.7. Stored outcomes only, never
    # fabricated. Idempotent: compute_and_store_gaps replaces prior gap rows
    # for this analysis; human assessments and existing requirements
    # (incl. DEMO_DSA_01) are preserved, never duplicated.
    paired_versions = _pair_target_versions(db, analysis)
    sem3_versions = _semester3_target_versions(db, case_id)
    target_versions = list(paired_versions)
    seen_cv = {v.id for v in target_versions}
    unpaired_sem3 = [v for v in sem3_versions if v.id not in seen_cv]
    for v in unpaired_sem3:
        target_versions.append(v)
        seen_cv.add(v.id)
    req_stats = {"created": 0, "reused": 0, "skipped_no_outcomes": 0}
    if target_versions:
        student_case = db.get(StudentCase, case_id)
        # Phase 3 illustrative isolation: derived illustrative requirements
        # and illustrative gap/resource inclusion are a RESEARCH-DEMO path
        # only. Ordinary (non-demo) cases compute Eq.6/Eq.7 solely from
        # administrator-configured requirements/resources — a label alone
        # must never let synthesized standards into production stored rows.
        _demo_case = bool(getattr(student_case, "is_illustrative_demo", False))
        if _demo_case:
            req_stats = ensure_competency_requirements_for_versions(db, target_versions)
        coverage = compute_coverage_for_analysis(db, analysis, partial_policy)
        compute_and_store_gaps(
            db, student_case, analysis, target_versions, coverage,
            include_illustrative=_demo_case,
        )
    gaps = db.query(CompetencyGap).filter_by(case_id=case_id).all()
    unassessed = [g.id for g in gaps if g.raw_gap is None]
    stages.append({
        "name": "competency_eq6",
        "status": "completed",
        "detail": (
            f"{len(paired_versions)} paired + {len(unpaired_sem3)} unpaired "
            f"Semester-3 target course(s) = {len(target_versions)}; requirements "
            f"created={req_stats['created']} reused={req_stats['reused']} "
            f"skipped_no_outcomes={req_stats['skipped_no_outcomes']}; "
            f"{len(gaps)} gap(s); {len(unassessed)} unassessed (insufficient_evidence)"
        ),
    })

    # Stage 8: recovery Eq.7 — refresh plan for THIS analysis (idempotent:
    # replaces EVERY previous plan + items for the same analysis — including
    # duplicates from earlier runs; Eq.7 numeric priorities only where
    # required inputs exist — unassessed gaps stay None).
    stale_plans = (
        db.query(RecoveryPlan)
        .filter(RecoveryPlan.case_id == case_id, RecoveryPlan.analysis_id == analysis.id)
        .all()
    )
    if gaps:
        for old in stale_plans:
            db.query(RecoveryItem).filter(RecoveryItem.plan_id == old.id).delete()
            db.delete(old)
        if stale_plans:
            db.flush()
        plan = generate_recovery_plan(
            db, case_id, analysis_id=analysis.id,
            include_illustrative=bool(
                getattr(db.get(StudentCase, case_id), "is_illustrative_demo", False)
            ),
        )
    else:
        plan = stale_plans[0] if stale_plans else None
    stages.append({
        "name": "recovery_eq7",
        "status": "completed",
        "detail": (
            f"plan #{plan.id}; {len(plan.items)} item(s); "
            f"removed {max(0, len(stale_plans) - 1)} duplicate prior plan(s)"
            if plan else "no gaps — no recovery plan generated"
        ),
    })

    # Stage 9: Semester-3 readiness summary — one row per Semester-3 target
    # course (paired or not): Eq.1-5 state, outcome-coverage bounds, unknown
    # prerequisites, competency requirements/gaps and an explicit next step.
    # Missing evidence is reported as unknown / evidence-pending — never as a
    # confirmed absence, a fabricated score or an approval.
    eq5_by_pair = {r["pair_id"]: r for r in ai_eq5_pair_rows}
    pairs_by_target = {p.target_record_id: p for p in pairs}
    sem3_ids = [v.id for v in sem3_versions]
    reqs_by_cv: dict[int, list[CompetencyRequirement]] = {}
    if sem3_ids:
        for req in db.query(CompetencyRequirement).filter(
            CompetencyRequirement.course_version_id.in_(sem3_ids)
        ).all():
            reqs_by_cv.setdefault(req.course_version_id, []).append(req)
    gaps_by_req = {g.requirement_id: g for g in gaps if g.requirement_id}

    sem3_rows: list[dict[str, Any]] = []
    for cv in sem3_versions:
        sc = db.get(SyllabusCourse, cv.syllabus_course_id) if cv.syllabus_course_id else None
        course = getattr(cv, "course", None)
        rec = next((r for r in tgt_recs if r.course_version_id == cv.id), None)
        pair = pairs_by_target.get(rec.id) if rec else None
        reqs = reqs_by_cv.get(cv.id, [])
        req_rows = []
        for req in reqs:
            g = gaps_by_req.get(req.id)
            req_rows.append({
                "competency_code": req.competency.code if req.competency else None,
                "competency_name": req.competency.name if req.competency else None,
                "required_level": req.required_level,
                "criticality": req.criticality,
                "gap_status": g.gap_status if g else "missing_gap_row",
                "demonstrated_level": g.demonstrated_level if g else None,
                "validation_status": g.validation_status if g else None,
                "recovery_priority": g.priority_score if g else None,
            })
        learning_reqs = [
            {
                "outcome_code": o.outcome_code,
                "description": o.description,
                "bloom_level": o.bloom_level,
            }
            for o in cv.outcomes
        ]
        row: dict[str, Any] = {
            "course_version_id": cv.id,
            "course_code": getattr(course, "course_code", None),
            "course_title": cv.title or getattr(course, "title", None),
            "semester_number": sc.semester_number if sc else None,
            "syllabus_provenance": sc.authority_class if sc else None,
            "paired": pair is not None,
            "pair_id": pair.id if pair else None,
            "pair_code": f"{pair.source_code}->{pair.target_code}" if pair else None,
            "learning_requirements": learning_reqs,
            "competency_requirements": req_rows,
            "competency_counts": {
                "total": len(req_rows),
                "unassessed": sum(1 for r in req_rows if r["gap_status"] == "unassessed"),
                "assessed_gap": sum(1 for r in req_rows if r["gap_status"] == "assessed_gap"),
                "no_gap_assessed": sum(1 for r in req_rows if r["gap_status"] == "no_gap_assessed"),
            },
        }
        if pair is None:
            row["eq"] = None
            row["outcome_coverage"] = None
            row["unknown_prerequisites"] = []
            row["evidence_status"] = "unmatched_target_requirements"
            row["next_step"] = (
                "No source candidate pair exists for this Semester-3 course — "
                "learning requirements are listed for evidence gathering; no "
                "equivalence is asserted and no coverage is claimed."
            )
        else:
            sem = _loads(pair.semantic_json) or {}
            work = _loads(pair.workload_json) or {}
            cov = _loads(pair.coverage_json) or {}
            eqj = _loads(pair.equivalence_json) or {}
            eq5_row = eq5_by_pair.get(pair.id) or {}
            s_lo, lo_detail = _ai_s_lo(pair)
            s_pre, pre_detail = _ai_s_pre(pair)
            unknown_pre = [
                c for c, d in (pre_detail.get("decisions") or {}).items()
                if d in ("uncertain", "missing", "unknown")
            ]
            if not unknown_pre and pre_detail.get("unknown"):
                ce = pre_detail.get("criteria_evidence") or []
                unknown_pre = [c.get("criterion") for c in ce if c.get("criterion")] or [
                    "all prerequisite criteria lack a definitive verdict"
                ]
            row["eq"] = {
                "eq1_workload": {
                    "status": work.get("status"),
                    "value": work.get("value"),
                },
                "eq2_semantic": {
                    "status": sem.get("status"),
                    "value": sem.get("bounded_score"),
                },
                "eq3_outcomes": {
                    "status": cov.get("status"),
                    "value": (cov.get("equation3") or {}).get("value"),
                },
                "eq4_learning_gap": {
                    "status": cov.get("status"),
                    "value": (cov.get("equation4") or {}).get("value"),
                },
                "eq5": {
                    "state": eq5_row.get("state"),
                    "score_lower": eq5_row.get("score_lower"),
                    "score_upper": eq5_row.get("score_upper"),
                    "score_basis": eq5_row.get("score_basis"),
                    "missing_factors": eq5_row.get("missing_factors"),
                    "qualification": eq5_row.get("qualification"),
                    "assumptions": eq5_row.get("assumptions"),
                    "evidence_gate": eqj.get("evidence_gate"),
                },
            }
            row["outcome_coverage"] = {
                "lower": lo_detail.get("lower"),
                "upper": lo_detail.get("upper"),
                "resolved": lo_detail.get("resolved"),
                "total": lo_detail.get("total"),
                "unresolved": lo_detail.get("unresolved"),
                "basis": lo_detail.get("value_basis"),
                "detail": lo_detail.get("detail"),
            }
            row["unknown_prerequisites"] = unknown_pre
            row["prerequisite_detail"] = {
                "supported": pre_detail.get("supported"),
                "not_satisfied": pre_detail.get("not_satisfied"),
                "unknown": pre_detail.get("unknown"),
                "total": pre_detail.get("total"),
                "detail": pre_detail.get("detail"),
            }
            if pre_detail.get("criteria_evidence"):
                row["prerequisite_evidence"] = pre_detail["criteria_evidence"]
            state = eq5_row.get("state")
            if state == "insufficient_evidence":
                row["evidence_status"] = "eq5_incomplete_evidence_pending"
                row["next_step"] = (
                    "Eq.5 is incomplete (missing factors: "
                    + (", ".join(eq5_row.get("missing_factors") or []) or "none listed")
                    + ") — collect the missing evidence before any equivalence "
                    "claim; competency gaps stay UNASSESSED pending diagnostic."
                )
            elif state == "provisional_estimate":
                row["evidence_status"] = "bounded_provisional_never_qualified"
                row["next_step"] = (
                    "Faculty review of the bounded provisional Eq.5 "
                    f"({eq5_row.get('score_lower')}-{eq5_row.get('score_upper')}) "
                    "and diagnostic assessment of UNASSESSED competencies; "
                    "no credit decision without authorised human approval."
                )
            else:
                row["evidence_status"] = "evidence_supported_provisional_only"
                row["next_step"] = (
                    "Faculty approval required; competency gaps are UNASSESSED — "
                    "diagnostic assessment must be recorded before any credit "
                    "decision (AI never approves)."
                )
        sem3_rows.append(row)

    paired_rows = [r for r in sem3_rows if r["paired"]]
    sem3_summary = {
        "generated_by": "run_full_ai_analysis (Stage 9)",
        "analysis_id": analysis.id,
        "case_id": case_id,
        "counts": {
            "sem3_targets": len(sem3_rows),
            "paired": len(paired_rows),
            "unmatched": len(sem3_rows) - len(paired_rows),
            "eq5_evidence_supported_complete": sum(
                1 for r in paired_rows
                if ((r.get("eq") or {}).get("eq5") or {}).get("state") == "evidence_supported_complete"
            ),
            "eq5_provisional_estimate": sum(
                1 for r in paired_rows
                if ((r.get("eq") or {}).get("eq5") or {}).get("state") == "provisional_estimate"
            ),
            "eq5_insufficient_evidence": sum(
                1 for r in paired_rows
                if ((r.get("eq") or {}).get("eq5") or {}).get("state") == "insufficient_evidence"
            ),
            "competency_requirements": sum(r["competency_counts"]["total"] for r in sem3_rows),
            "competency_unassessed": sum(r["competency_counts"]["unassessed"] for r in sem3_rows),
        },
        "disclaimer": (
            "AI-provisional readiness only. Similarity is not probability and "
            "is not proven coverage; UNASSESSED competencies require diagnostic "
            "assessment; every credit decision requires authorised human approval."
        ),
        "courses": sem3_rows,
    }
    stages.append({
        "name": "sem3_readiness_summary",
        "status": "completed",
        "detail": (
            f"{len(sem3_rows)} Semester-3 target course(s): "
            f"{len(paired_rows)} paired, {len(sem3_rows) - len(paired_rows)} "
            f"unmatched; {sem3_summary['counts']['competency_requirements']} "
            f"competency requirement(s), "
            f"{sem3_summary['counts']['competency_unassessed']} unassessed"
        ),
    })

    stages.append({
        "name": "report_available",
        "status": "completed",
        "detail": f"GET /api/reports/case/{case_id}/pdf?analysis_id={analysis.id}",
    })

    # Persist run + suggestions (idempotent: replace previous run for this analysis)
    db.query(AIPipelineRun).filter(AIPipelineRun.analysis_id == analysis.id).delete()
    db.query(AISuggestion).filter(AISuggestion.analysis_id == analysis.id).delete()
    db.flush()
    db.add(AIPipelineRun(
        analysis_id=analysis.id,
        stages_json=_json(stages),
        status="completed",
        semantic_method=method,
        semantic_model=smodel,
        warnings_json=_json(warnings),
        summary_json=_json({
            "suggestions": len(suggestions),
            "analysis_id": analysis.id,
            "sem3_summary": sem3_summary,
        }),
    ))
    for s in suggestions:
        db.add(AISuggestion(
            analysis_id=analysis.id,
            pair_id=s.get("pair_id"),
            kind=s["kind"],
            ref_id=s.get("ref_id"),
            method=s.get("method"),
            state=s["state"],
            payload_json=_json(s.get("payload", {})),
        ))
    db.flush()
    db.commit()

    return {
        "analysis_id": analysis.id,
        "case_id": case_id,
        "semantic_method": method,
        "semantic_model": smodel,
        "stages": stages,
        "warnings": warnings,
        "suggestions": suggestions,
    }


def _course_code(rec: AcademicRecord) -> Optional[str]:
    cv = rec.course_version
    course = getattr(cv, "course", None) if cv else None
    return getattr(course, "course_code", None) if course else None


def _source_course_rows(db: Session, case_id: int) -> list[dict[str, Any]]:
    """SOURCE records with verified-pass state (report/advisory display only).

    NOTE: prerequisite candidate ranking does NOT use this helper — it ranks on
    course titles alone. Use ``analysis_service.source_course_evidence`` (which
    carries the stored syllabus/objectives/description text) for any coverage
    or prerequisite evidence decision.
    """
    rows: list[dict[str, Any]] = []
    for r in db.query(AcademicRecord).filter_by(case_id=case_id, role="source").all():
        cv = r.course_version
        course = getattr(cv, "course", None) if cv else None
        passed, _basis = verified_pass_state(r, cv, r.evidence)
        rows.append({
            "course_code": getattr(course, "course_code", None),
            "course_title": getattr(course, "title", None),
            "topics": getattr(cv, "topics_text", None) if cv else None,
            "outcomes_text": getattr(cv, "outcomes_text", None) if cv else None,
            "passed": bool(passed),
        })
    return rows


def _evidence_rich_pair(pairs: list[AnalysisPair]) -> Optional[AnalysisPair]:
    """Pick a representative pair for the equation trace.

    Prefer a pair whose Eq.5 is qualified; otherwise prefer the pair with the
    most stored evidence components (S_sem/S_lo/S_cog/S_work/S_pre) so the
    trace shows an evidence-rich example instead of the first pair with
    missing data. Truthful missing-evidence results are preserved either way.
    """
    if not pairs:
        return None
    qualified = next((p for p in pairs if p.eq5_status == "ok"), None)
    if qualified is not None:
        return qualified

    def _component_count(p: AnalysisPair) -> int:
        eqj = _loads(p.equivalence_json) or {}
        comp = ((eqj.get("equation5") or {}).get("inputs") or {}).get("components") or {}
        return sum(1 for v in comp.values() if v is not None)

    def _gate_passed(p: AnalysisPair) -> bool:
        eqj = _loads(p.equivalence_json) or {}
        return bool((eqj.get("evidence_gate") or {}).get("source_passed"))

    return max(pairs, key=lambda p: (_gate_passed(p), _component_count(p), p.id))


def build_equation_trace(db: Session, analysis: Analysis) -> dict[str, Any]:
    """Read-only Eq.1-7 execution trace from stored production results."""
    pairs = analysis.pairs
    selected = _evidence_rich_pair(pairs)
    rows: list[dict[str, Any]] = []
    ms = model_status()

    def row(eq: str, purpose: str, inputs: Any, value: Any, status: str,
            scope: str, state: str, explanation: str, missing: list[str]) -> None:
        rows.append({
            "equation": eq, "purpose": purpose, "inputs": inputs,
            "value": value, "status": status, "scope": scope, "state": state,
            "explanation": explanation, "missing_factors": missing,
        })

    if selected:
        sem = _loads(selected.semantic_json)
        work = _loads(selected.workload_json)
        eqj = _loads(selected.equivalence_json)
        cov = _loads(selected.coverage_json)
        row(
            "Eq.1", "Workload compatibility",
            {"source_hours": work.get("inputs"), "target_hours": work.get("inputs")},
            work.get("value"), work.get("status", "insufficient_evidence"),
            f"Selected pair ({selected.source_code}->{selected.target_code})",
            "stored analysis result", work.get("explanation", ""),
            [] if work.get("status") == "ok" else ["workload hours"],
        )
        row(
            "Eq.2", "Course semantic similarity",
            {"source_text": sem.get("inputs"), "target_text": sem.get("inputs")},
            sem.get("bounded_score") if sem.get("status") == "ok" else None,
            sem.get("status", "insufficient_evidence"),
            f"Selected pair ({selected.source_code}->{selected.target_code})",
            "stored analysis result", sem.get("explanation", ""),
            [] if sem.get("status") == "ok" else ["course syllabus text"],
        )
        eq5 = (eqj or {}).get("equation5", {})
        row(
            "Eq.5", "Multi-factor equivalence",
            {"components": eqj.get("components", {}), "weights": eqj.get("weight_normalization", {})},
            eq5.get("value"), eq5.get("status", "insufficient_evidence"),
            f"Selected pair ({selected.source_code}->{selected.target_code})",
            "stored analysis result", eq5.get("explanation", ""),
            [k for k, v in eqj.get("components", {}).items() if v is None],
        )

    # Analysis-wide Eq.3 / Eq.4 — read-only production computation
    cov_all = compute_coverage_for_analysis(db, analysis, "treat_as_not_covered")
    cov3 = cov_all.get("equation3") or {}
    cov4 = cov_all.get("equation4") or {}
    row(
        "Eq.3", "Weighted outcome coverage (analysis-wide)",
        {"outcome_rows": len(analysis.outcome_mappings)},
        cov3.get("value"),
        cov_all.get("status", "insufficient_evidence"),
        "Case / analysis-wide",
        "human-reviewed decisions only (auto suggestions never write covered_flag)",
        cov_all.get("explanation") or f"Coverage status: {cov_all.get('status')}.",
        [f"outcome {u} unresolved" for u in (cov_all.get("unresolved_outcome_ids") or [])][:5],
    )
    row(
        "Eq.4", "Learning gap (analysis-wide)",
        {"coverage_value": cov3.get("value")},
        cov4.get("value"),
        cov4.get("status", "insufficient_evidence"),
        "Case / analysis-wide",
        "human-reviewed decisions only",
        cov4.get("explanation") or cov_all.get("explanation") or "Derived from Eq.3 coverage.",
        [],
    )

    # Eq.6 — competency gaps
    gaps = db.query(CompetencyGap).filter_by(case_id=analysis.case_id).all()
    if gaps:
        g = gaps[0]
        n_unassessed = sum(1 for x in gaps if x.demonstrated_level is None)
        n_requirements = db.query(CompetencyRequirement).count()
        row(
            "Eq.6", "Competency gap",
            {"required": g.required_level, "demonstrated": g.demonstrated_level,
             "requirements": n_requirements, "gap_rows": len(gaps),
             "unassessed": n_unassessed},
            g.raw_gap,
            g.gap_status,
            f"Competency {g.competency_id} (case scope)",
            "stored production result",
            f"{len(gaps)} gap row(s) from {n_requirements} requirement(s); "
            f"{n_unassessed} UNASSESSED (no demonstrated proficiency recorded — "
            "never inferred)",
            [] if g.raw_gap is not None else ["demonstrated proficiency missing"],
        )
        sev = [x.normalized_severity for x in gaps if x.normalized_severity is not None]
        n_items = db.query(RecoveryItem).count()
        row(
            "Eq.7", "Recovery priority",
            {"normalized_severity": g.normalized_severity, "criticality": g.criticality, "urgency": g.urgency,
             "recovery_items": n_items},
            g.priority_score,
            "ok" if g.priority_score is not None else "insufficient_evidence",
            f"Recovery plan for case #{analysis.case_id}",
            "stored production result",
            f"{len(gaps)} gap(s); {n_items} recovery activity/activities; "
            f"severity {round(sev[0], 6) if sev else None}; numeric priority only "
            "where validated gap inputs exist",
            [] if g.priority_score is not None else ["normalized severity missing"],
        )
    else:
        row("Eq.6", "Competency gap", {}, None, "insufficient_evidence", "Case scope", "not stored", "No competency gaps stored.", ["competency gaps missing"])
        row("Eq.7", "Recovery priority", {}, None, "insufficient_evidence", "Case scope", "not stored", "No gaps → no priority.", ["competency gaps missing"])

    # --- AI-provisional pairwise Eq.1–5 (already computed, stored separately) ---
    # Read-only exposure of stored AI results: no recomputation of a competing
    # formula, no human-decision write, never a qualification.
    ai_pairs = _ai_provisional_pair_rows(db, analysis, pairs)

    # Semester-3 readiness summary written by the last full AI run (Stage 9).
    sem3_summary: Optional[dict[str, Any]] = None
    run = db.query(AIPipelineRun).filter(AIPipelineRun.analysis_id == analysis.id).first()
    if run is not None and run.summary_json:
        sem3_summary = (_loads(run.summary_json) or {}).get("sem3_summary")

    return {
        "analysis_id": analysis.id,
        "case_id": analysis.case_id,
        "semantic_method": ms.get("semantic_method"),
        "semantic_model": ms.get("model_name"),
        "scope_note": "Eq.1-2-5 scoped to selected candidate pair; Eq.3-4 analysis-wide; Eq.6-7 case scope.",
        "equations": rows,
        "ai_provisional_pairs": ai_pairs["pairs"],
        "ai_pair_summary": ai_pairs["summary"],
        "sem3_summary": sem3_summary,
        "ai_scope_note": (
            "AI-provisional pairwise Eq.1–5 are advisory estimates computed by the "
            "same production engines and stored separately from the strict "
            "human-reviewed rows above. They are never qualified, approved or "
            "transfer-eligible; human decisions remain the only qualifying path."
        ),
    }


def _ai_provisional_pair_rows(
    db: Session, analysis: Analysis, pairs: list[AnalysisPair]
) -> dict[str, Any]:
    """Expose ALREADY COMPUTED AI-provisional Eq.1–5 results per candidate pair.

    Values come from stored production results only:
    - Eq.1 workload: pair workload_json (production engine output)
    - Eq.2 semantic: pair semantic_json bounded_score (production engine output)
    - Eq.3 coverage: pair-specific AI outcome decisions, denominator = ALL
      required target outcomes (uncertain kept in denominator; lower bound counts
      them not-covered, upper bound counts them covered)
    - Eq.4 gap: production learning_gap() applied to the pair-specific Eq.3
    - Eq.5 equivalence: stored AI-provisional Eq.5 payload (production
      build_equivalence + stored weights), with explicit lower/upper bounds and
      factor sources

    Nothing is recomputed with a competing formula and nothing is marked
    qualified: every row keeps its AI-provisional state.
    """
    ai_eq5 = {
        s.pair_id: json.loads(s.payload_json)
        for s in db.query(AISuggestion).filter(
            AISuggestion.analysis_id == analysis.id,
            AISuggestion.kind == "eq5_ai_provisional",
        ).all()
        if s.pair_id and s.payload_json
    }
    out_decisions: dict[tuple[int, int], str] = {}
    for s in db.query(AISuggestion).filter(
        AISuggestion.analysis_id == analysis.id,
        AISuggestion.kind == "outcome",
    ).all():
        if s.pair_id and s.ref_id and s.payload_json:
            out_decisions[(s.pair_id, s.ref_id)] = json.loads(s.payload_json).get("decision")

    rows: list[dict[str, Any]] = []
    for p in pairs:
        work = _loads(p.workload_json) or {}
        sem = _loads(p.semantic_json) or {}
        eq5_payload = ai_eq5.get(p.id) or {}
        factors = eq5_payload.get("factors") or {}

        eq1_status = work.get("status", "insufficient_evidence")
        eq1_value = work.get("value")
        eq2_status = sem.get("status", "insufficient_evidence")
        eq2_value = sem.get("bounded_score") if eq2_status == "ok" else None

        slo = factors.get("S_lo") or {}
        eq3_lower = slo.get("lower")
        eq3_upper = slo.get("upper")
        eq3_resolved = slo.get("resolved")
        eq3_unresolved = slo.get("unresolved")
        eq3_total = slo.get("total")
        if eq3_lower is None:
            eq3_status = "insufficient_evidence"
            eq3_value = eq3_lower_value = None
            eq4_lower = eq4_upper = None
        else:
            eq3_status = "ai_provisional"
            eq3_value = eq3_lower_value = eq3_lower
            gap_lo = learning_gap(eq3_lower)
            gap_hi = learning_gap(eq3_upper if eq3_upper is not None else eq3_lower)
            # Eq.4 = 1 - coverage: the best case (upper coverage) is the LOWER
            # gap bound, the worst case (lower coverage) is the UPPER gap bound.
            eq4_upper = gap_lo.value if gap_lo.status.value == "ok" else None
            eq4_lower = gap_hi.value if gap_hi.status.value == "ok" else None
            eq4_lower = min(eq4_lower, eq4_upper) if (eq4_lower is not None and eq4_upper is not None) else eq4_lower
            eq3_status = "ai_provisional" if eq3_unresolved else "ai_provisional_observed"

        eq5_state = eq5_payload.get("state")
        rows.append({
            "pair_id": p.id,
            "pair_code": f"{p.source_code}->{p.target_code}",
            "human_pair_status": p.pair_status,
            "human_eq5_status": p.eq5_status,
            "equations": {
                "Eq.1": {
                    "status": eq1_status,
                    "value": eq1_value,
                    "inputs": work.get("inputs"),
                    "explanation": work.get("explanation"),
                    "source": "stored production workload result (pair-scoped)",
                },
                "Eq.2": {
                    "status": eq2_status,
                    "value": eq2_value,
                    "explanation": sem.get("explanation"),
                    "source": "stored production semantic result (pair-scoped)",
                },
                "Eq.3": {
                    "status": eq3_status,
                    "value": eq3_lower_value,
                    "lower": eq3_lower,
                    "upper": eq3_upper,
                    "resolved": eq3_resolved,
                    "unresolved": eq3_unresolved,
                    "total": eq3_total,
                    "denominator": slo.get("denominator"),
                    "explanation": slo.get("detail"),
                    "source": "AI outcome suggestions for THIS pair (never analysis-wide)",
                },
                "Eq.4": {
                    "status": "ai_provisional" if eq4_lower is not None else "insufficient_evidence",
                    "value": eq4_lower,
                    "lower": eq4_lower,
                    "upper": eq4_upper,
                    "explanation": "Production Eq.4 (learning gap = 1 - pair-specific Eq.3).",
                    "source": "derived from pair-specific AI Eq.3 via production learning_gap()",
                },
                "Eq.5": {
                    "status": eq5_state or "insufficient_evidence",
                    "value": eq5_payload.get("score"),
                    "lower": eq5_payload.get("score_lower"),
                    "upper": eq5_payload.get("score_upper"),
                    "score_basis": eq5_payload.get("score_basis"),
                    "missing_factors": eq5_payload.get("missing_factors") or [],
                    "factor_sources": {
                        k: {"value": v.get("value"), "source": v.get("source")}
                        for k, v in factors.items()
                    },
                    "assumptions": eq5_payload.get("assumptions") or [],
                    "explanation": (eq5_payload.get("calculation") or {}).get("explanation"),
                    "source": "stored AI-provisional Eq.5 (production build_equivalence + stored weights)",
                },
            },
            "qualification": eq5_payload.get("qualification"),
            "evidence_qualified": False,
        })

    summary = {
        "pairs": len(rows),
        "eq1_scored": sum(1 for r in rows if r["equations"]["Eq.1"]["value"] is not None),
        "eq2_scored": sum(1 for r in rows if r["equations"]["Eq.2"]["value"] is not None),
        "eq3_scored": sum(1 for r in rows if r["equations"]["Eq.3"]["value"] is not None),
        "eq4_scored": sum(1 for r in rows if r["equations"]["Eq.4"]["value"] is not None),
        "eq5_estimated": sum(
            1 for r in rows if r["equations"]["Eq.5"]["status"] == "provisional_estimate"
        ),
        "eq5_evidence_supported": sum(
            1 for r in rows if r["equations"]["Eq.5"]["status"] == "evidence_supported_complete"
        ),
        "eq5_insufficient": sum(
            1 for r in rows if r["equations"]["Eq.5"]["status"] == "insufficient_evidence"
        ),
        "human_qualified_eq5": sum(1 for r in rows if r["human_eq5_status"] == "ok"),
    }
    return {"pairs": rows, "summary": summary}
