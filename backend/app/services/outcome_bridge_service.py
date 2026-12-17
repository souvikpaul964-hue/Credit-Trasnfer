"""Provisional research demonstration: detailed-syllabus CO bridge.

Links imported detailed-syllabus course outcomes (syllabus_outcomes) to the
EXISTING analysis engines — semantic_engine.compare_texts,
learning_outcome_engine.match_outcomes / compute_coverage_from_mappings /
cognitive_from_outcomes, workload_engine.compute_workload_compatibility and
equivalence_engine.build_equivalence — without touching CASE-001, student
records, OutcomeMapping rows, verification flags, policies, approvals or any
analysis-facing table.

Rules honoured here:
- Suggestions only: covered_flag is NEVER set by the engine; every mapping
  stays faculty_adjudication_pending and unresolved mappings are
  insufficient_evidence, never covered=false and never a confirmed gap.
- Multiple source COs may contribute suggestions to one target CO; the target
  is counted once (counts_toward_coverage marks the single best suggestion).
- Upserts on the stable (scenario, source outcome, target outcome) key:
  re-running never duplicates.
- Every value derived from the 2026 detailed syllabus carries the
  PROVISIONAL / NOT UNIVERSITY VERIFIED label.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from app.config import DEFAULT_SETTINGS
from app.engines.equivalence_engine import (
    build_equivalence,
    prerequisite_compatibility,
)
from app.engines.learning_outcome_engine import (
    DEFAULT_IMPORTANCE_WEIGHT,
    cognitive_from_outcomes,
    compute_coverage_from_mappings,
    match_outcomes,
)
from app.engines.semantic_engine import compare_texts
from app.engines.workload_engine import compute_workload_compatibility
from app.models import (
    OutcomeBridgeScenario,
    OutcomeBridgeSuggestion,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusOutcome,
)
from app.services.outcome_pair_registry import (
    CoursePair,
    DEFAULT_PAIR_ID,
    get_pair,
)
from app.services.outcome_recommendation_service import (
    RECOMMENDATION_DISCLAIMER,
    RECOMMENDATION_LABEL,
    generate_recommendations,
)

DEMO_NAME = "DSA-ESCD302-2023-to-BES00023-2026"

PROVENANCE_2023 = "university_provided_2023"
PROVENANCE_2026 = "ai_reconstructed_provisional_2026"

PROVISIONAL_LABEL = "PROVISIONAL / NOT UNIVERSITY VERIFIED"
DEMO_DISCLAIMER = (
    "Isolated research demonstration linking imported detailed-syllabus COs to "
    "the existing analysis engines. 2026 detailed-syllabus content is an "
    "AI-reconstructed provisional draft, NOT university-issued. Suggestions are "
    "not faculty decisions; no outcome is marked covered and nothing here is "
    "approved credit transfer."
)
SIMULATED_LABEL = (
    "SIMULATED FACULTY DECISION — demonstration only, NOT a real adjudication"
)
SIMULATION_LABEL = (
    "RESEARCH SIMULATION — decisions are ephemeral, never persisted, and "
    "grant no academic credit."
)


def _course(db: Session, year: int, code: str) -> SyllabusCourse:
    return (
        db.query(SyllabusCourse)
        .join(
            SyllabusDocument,
            SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
        )
        .filter(SyllabusDocument.year == year, SyllabusCourse.course_code == code)
        .one()
    )


def _doc_for(db: Session, year: int) -> SyllabusDocument:
    return db.query(SyllabusDocument).filter(SyllabusDocument.year == year).one()


def _outcome_payload(o: SyllabusOutcome) -> dict[str, Any]:
    return {
        "id": o.id,
        "outcome_code": o.outcome_code,
        "description": o.description,
        "bloom_level": o.bloom_level,
        "importance_weight": None,
    }


def _semantic_text(course: SyllabusCourse) -> str:
    parts = [course.objectives_text or ""]
    parts += [o.description for o in course.outcomes]
    parts += [
        " ".join(x for x in (m.title, m.content) if x) for m in course.modules
    ]
    return "\n".join(p for p in parts if p)


def semantic_text(course: SyllabusCourse) -> str:
    """Public accessor for the semantic text used by the bridge demonstration."""
    return _semantic_text(course)


def _bloom_note(o: SyllabusOutcome) -> str | None:
    if o.bloom_inferred:
        return (
            f"Bloom level {o.bloom_level if o.bloom_level is not None else 'None'} "
            f"inferred by {o.bloom_inference_method}; NOT faculty-approved."
        )
    return None


def _weekly_ltp(course: SyllabusCourse) -> dict[str, Any]:
    return {
        "lecture_hours": course.lecture_hours,
        "tutorial_hours": course.tutorial_hours,
        "practical_hours": course.practical_hours,
    }


def _supporting_modules(
    target_co: SyllabusOutcome, modules: list[Any], limit: int = 3
) -> list[dict[str, Any]]:
    ranked = []
    for m in modules:
        text = " ".join(x for x in (m.title, m.content) if x)
        detail = compare_texts(target_co.description, text)
        if detail.get("status") != "ok":
            continue
        ranked.append({
            "module_index": m.module_index,
            "module_type": m.module_type,
            "title": m.title,
            "source_page": m.source_page,
            "overlap": detail.get("bounded_score"),
            "method": detail.get("method"),
        })
    ranked.sort(key=lambda r: (r["overlap"] or 0.0), reverse=True)
    for r in ranked:
        r["method"] = (r["method"] or "") + " (suggestion only)"
    return ranked[:limit]


def build_bridge(db: Session, pair: CoursePair | None = None) -> dict[str, Any]:
    """Build (or rebuild) the provisional CO-bridge demonstration.

    `pair` selects the audited source/target course pair. The DEFAULT pair is
    the DSA theory pair, so existing callers keep working unchanged. The same
    engines, thresholds and equations run for every pair — only the course
    selection changes.
    """
    pair = pair or get_pair(None)
    settings = dict(DEFAULT_SETTINGS)
    coverage_threshold = float(settings["coverage_threshold"])
    weights = settings["equivalence_weights"]

    src_course = _course(db, pair.source_year, pair.source_code)
    tgt_course = _course(db, pair.target_year, pair.target_code)
    src_doc = _doc_for(db, pair.source_year)
    tgt_doc = _doc_for(db, pair.target_year)

    src_outcomes = sorted(src_course.outcomes, key=lambda o: o.outcome_code)
    tgt_outcomes = sorted(tgt_course.outcomes, key=lambda o: o.outcome_code)
    src_payloads = [_outcome_payload(o) for o in src_outcomes]
    tgt_payloads = [_outcome_payload(o) for o in tgt_outcomes]

    # Best source per target via the EXISTING semantic matcher.
    best = match_outcomes(src_payloads, tgt_payloads, coverage_threshold)
    best_by_target = {m["target_outcome"]["id"]: m for m in best}

    # Full similarity matrix via the SAME engine (compare_texts): every
    # source-target pair (4x5), so alternatives such as target CO4 <- source
    # CO4 are inspectable. Stored suggestion rows remain best-match plus every
    # pair clearing the documented coverage threshold.
    matrix: dict[int, list[dict[str, Any]]] = {}
    full_pairs: dict[int, list[dict[str, Any]]] = {}
    for t in tgt_payloads:
        t_id = t["id"]
        best_src = best_by_target.get(t_id, {}).get("source_outcome_id")
        rows: list[dict[str, Any]] = []
        for s in src_payloads:
            s_o = next(o for o in src_outcomes if o.id == s["id"])
            detail = compare_texts(s["description"], t["description"])
            ok = detail.get("status") == "ok"
            sim = detail.get("bounded_score") if ok else None
            rows.append({
                "source_outcome_id": s["id"],
                "source_outcome_code": s_o.outcome_code,
                "source_description": s_o.description,
                "similarity": sim,
                "method": detail.get("method") if ok else None,
                "is_best": s["id"] == best_src,
                "clears_coverage_threshold": bool(
                    ok and (sim or 0.0) >= coverage_threshold
                ),
            })
        rows.sort(
            key=lambda r: r["similarity"] if r["similarity"] is not None else -1.0,
            reverse=True,
        )
        full_pairs[t_id] = rows
        matrix[t_id] = [r for r in rows if r["similarity"] is not None]

    # --- scenario upsert (stable id across reruns) --------------------------
    scenario = db.query(OutcomeBridgeScenario).filter(
        OutcomeBridgeScenario.name == pair.scenario_name
    ).first()
    if scenario is None:
        scenario = OutcomeBridgeScenario(name=pair.scenario_name)
        db.add(scenario)
    scenario.source_syllabus_document_id = src_doc.id
    scenario.target_syllabus_document_id = tgt_doc.id
    scenario.source_course_code = src_course.course_code
    scenario.target_course_code = tgt_course.course_code
    scenario.source_provenance = PROVENANCE_2023
    scenario.target_provenance = PROVENANCE_2026
    scenario.source_sha256 = src_doc.sha256
    scenario.target_sha256 = tgt_doc.sha256
    scenario.source_page_count = src_doc.page_count
    scenario.target_page_count = tgt_doc.page_count
    scenario.coverage_threshold = coverage_threshold
    scenario.status = "provisional_research_demo"
    scenario.notes = DEMO_DISCLAIMER
    db.flush()

    # --- suggestion upserts on the stable triple key ------------------------
    stored: list[dict[str, Any]] = []
    for t_payload in tgt_payloads:
        t_id = t_payload["id"]
        best_src = best_by_target.get(t_id, {}).get("source_outcome_id")
        for row in matrix.get(t_id, []):
            if row["source_outcome_id"] != best_src and (
                row["similarity"] or 0.0
            ) < coverage_threshold:
                continue
            sug = db.query(OutcomeBridgeSuggestion).filter(
                OutcomeBridgeSuggestion.scenario_id == scenario.id,
                OutcomeBridgeSuggestion.source_outcome_id == row["source_outcome_id"],
                OutcomeBridgeSuggestion.target_outcome_id == t_id,
            ).first()
            if sug is None:
                sug = OutcomeBridgeSuggestion(
                    scenario_id=scenario.id,
                    source_outcome_id=row["source_outcome_id"],
                    target_outcome_id=t_id,
                )
                db.add(sug)
            sug.similarity = row["similarity"]
            sug.method = row["method"]
            sug.is_best_match = row["source_outcome_id"] == best_src
            # one row per target feeds coverage; the target is counted once
            sug.counts_toward_coverage = sug.is_best_match
            src_o = next(o for o in src_outcomes if o.id == row["source_outcome_id"])
            tgt_o = next(o for o in tgt_outcomes if o.id == t_id)
            sug.source_bloom_level = src_o.bloom_level
            sug.target_bloom_level = tgt_o.bloom_level
            notes = [n for n in (_bloom_note(src_o), _bloom_note(tgt_o)) if n]
            sug.bloom_uncertainty_note = "\n".join(notes) or None
            sug.supporting_modules_json = json.dumps(
                _supporting_modules(tgt_o, list(tgt_course.modules)),
                ensure_ascii=False,
            )
            sug.faculty_adjudication_pending = True
            sug.coverage_status = "pending_faculty_adjudication"
            sug.covered_flag = None
            sug.evidence = (
                f"similarity={row['similarity']} method={row['method']}; "
                "engine suggestion only — faculty adjudication pending"
            )
            stored.append({
                "source_outcome_id": row["source_outcome_id"],
                "target_outcome_id": t_id,
                "similarity": row["similarity"],
                "method": row["method"],
                "is_best_match": sug.is_best_match,
                "counts_toward_coverage": sug.counts_toward_coverage,
            })
    db.flush()
    db.commit()

    # --- equations (existing engines, real imported data only) --------------
    src_ltp = _weekly_ltp(src_course)
    tgt_ltp = _weekly_ltp(tgt_course)
    src_declares_hours = any(v is not None for v in src_ltp.values())
    tgt_declares_hours = any(v is not None for v in tgt_ltp.values())
    ws = sum(v or 0.0 for v in src_ltp.values())
    wt = sum(v or 0.0 for v in tgt_ltp.values())
    if not src_declares_hours or not tgt_declares_hours:
        # A source/target that declares no weekly L/T/P in the imported
        # syllabus has NO workload evidence. Eq.1 stays unscored — a zero is
        # never inferred from absent data (and 0/0 would be an artefact).
        eq1 = {
            "status": "insufficient_evidence",
            "value": None,
            "basis": (
                "weekly L/T/P not declared in the imported syllabus — workload "
                "compatibility is UNSCORED, never inferred as zero"
            ),
            "source_weekly_ltp": src_ltp,
            "target_weekly_ltp": tgt_ltp,
        }
    else:
        eq1 = compute_workload_compatibility(
            {"total_workload_hours": ws}, {"total_workload_hours": wt}
        )
        eq1["basis"] = "official weekly L/T/P summed per side (syllabus structure)"
        eq1["source_weekly_ltp"] = src_ltp
        eq1["target_weekly_ltp"] = tgt_ltp

    eq2 = compare_texts(_semantic_text(src_course), _semantic_text(tgt_course))

    unresolved_rows = [
        {
            "target_outcome_id": m["target_outcome"]["id"],
            "source_outcome_id": m["source_outcome_id"],
            "covered_flag": None,
            "importance_weight": None,
        }
        for m in best
    ]
    eq34 = compute_coverage_from_mappings(unresolved_rows)

    s_sem = eq2.get("bounded_score") if eq2.get("status") == "ok" else None
    s_work = eq1.get("value") if eq1.get("status") == "ok" else None
    eq5_strict = build_equivalence(s_sem, None, None, s_work, None, weights, "strict")
    eq5_partial = build_equivalence(
        s_sem, None, None, s_work, None, weights, "partial"
    )

    simulated = None
    if best:
        simulated_rows = [
            {
                "target_outcome_id": m["target_outcome"]["id"],
                "source_outcome_id": m["source_outcome_id"],
                "covered_flag": True,
                "importance_weight": None,
            }
            for m in best
        ]
        cov = compute_coverage_from_mappings(simulated_rows)
        simulated = {
            "label": SIMULATED_LABEL,
            "note": (
                "Every best-match suggestion hypothetically adjudicated covered. "
                "Shown for demonstration of the calculation only; the real "
                "status stays pending_faculty_adjudication and covered_flag "
                "remains NULL in the stored suggestions."
            ),
            "equation3": cov.get("equation3"),
            "equation4": cov.get("equation4"),
            "status": cov.get("status"),
        }

    # --- per-target payload (texts + page citations preserved) --------------
    target_blocks: list[dict[str, Any]] = []
    for t_payload in tgt_payloads:
        t_id = t_payload["id"]
        t_o = next(o for o in tgt_outcomes if o.id == t_id)
        best_src = best_by_target.get(t_id, {}).get("source_outcome_id")
        suggestions = []
        for row in matrix.get(t_id, []):
            sid = row["source_outcome_id"]
            if not any(
                st["source_outcome_id"] == sid and st["target_outcome_id"] == t_id
                for st in stored
            ):
                continue
            s_o = next(o for o in src_outcomes if o.id == sid)
            suggestions.append({
                "source_outcome_id": sid,
                "source_outcome_code": s_o.outcome_code,
                "source_description": s_o.description,
                "source_page": s_o.source_page,
                "similarity": row["similarity"],
                "method": row["method"],
                "is_best_match": sid == best_src,
                "counts_toward_coverage": sid == best_src,
                "source_bloom_level": s_o.bloom_level,
                "source_bloom_inferred": s_o.bloom_inferred,
                "bloom_uncertainty": bool(s_o.bloom_inferred),
            })
        best_row = db.query(OutcomeBridgeSuggestion).filter(
            OutcomeBridgeSuggestion.scenario_id == scenario.id,
            OutcomeBridgeSuggestion.target_outcome_id == t_id,
            OutcomeBridgeSuggestion.is_best_match.is_(True),
        ).first()
        target_blocks.append({
            "outcome_id": t_id,
            "outcome_code": t_o.outcome_code,
            "description": t_o.description,
            "source_page": t_o.source_page,
            "bloom_level": t_o.bloom_level,
            "bloom_inferred": t_o.bloom_inferred,
            "bloom_uncertainty_note": _bloom_note(t_o),
            "suggested_source_outcomes": suggestions,
            "supporting_modules": (
                json.loads(best_row.supporting_modules_json)
                if best_row and best_row.supporting_modules_json else []
            ),
            "faculty_adjudication_pending": True,
            "coverage_status": "pending_faculty_adjudication",
            "covered_flag": None,
        })

    # --- AI-assisted advisory recommendations (read-only, never persisted) ---
    ai_recommendations = generate_recommendations(db, pair)

    pair_block = pair.as_dict()
    pair_block["scenario_name"] = pair.scenario_name
    pair_block["source_credits"] = src_course.credits
    pair_block["target_credits"] = tgt_course.credits
    pair_block["source_course_name"] = src_course.course_name
    pair_block["target_course_name"] = tgt_course.course_name
    pair_block["source_course_type"] = src_course.course_type
    pair_block["target_course_type"] = tgt_course.course_type
    pair_block["source_outcome_count"] = len(src_outcomes)
    pair_block["target_outcome_count"] = len(tgt_outcomes)

    credit_transfer_note = (
        "Zero-credit audit course pair: analysed for learning evidence only. "
        "No transferable academic credit is involved and none is implied."
        if not pair.credit_bearing else
        "Source and target credits are reported as syllabus facts only. No "
        "credit transfer is approved, implied or evaluated by this "
        "demonstration."
    )

    payload: dict[str, Any] = {
        "experimental": True,
        "provisional_label": PROVISIONAL_LABEL,
        "disclaimer": DEMO_DISCLAIMER,
        "pair": pair_block,
        "credit_awarded": False,
        "credit_transfer_note": credit_transfer_note,
        "scenario": {
            "id": scenario.id,
            "name": scenario.name,
            "status": scenario.status,
            "coverage_threshold": coverage_threshold,
            "created_at": (
                scenario.created_at.isoformat() if scenario.created_at else None
            ),
        },
        "source": {
            "provenance": PROVENANCE_2023,
            "authority_class": src_doc.authority_class,
            "sha256": src_doc.sha256,
            "page_count": src_doc.page_count,
            "course_code": src_course.course_code,
            "course_name": src_course.course_name,
            "credits": src_course.credits,
            "weekly_ltp": src_ltp,
            "outcome_count": len(src_outcomes),
        },
        "target": {
            "provenance": PROVENANCE_2026,
            "authority_class": tgt_doc.authority_class,
            "sha256": tgt_doc.sha256,
            "page_count": tgt_doc.page_count,
            "course_code": tgt_course.course_code,
            "course_name": tgt_course.course_name,
            "credits": tgt_course.credits,
            "weekly_ltp": tgt_ltp,
            "outcome_count": len(tgt_outcomes),
            "label": PROVISIONAL_LABEL,
        },
        "target_outcomes": target_blocks,
        "ai_recommendations": ai_recommendations,
        "ai_recommendation_label": RECOMMENDATION_LABEL,
        "ai_recommendation_disclaimer": RECOMMENDATION_DISCLAIMER,
        "ai_recommendation_credit_awarded": False,
        "ai_recommendation_approves_outcomes": False,
        "ai_recommendation_summary": {
            "likely_covered": sum(
                1 for r in ai_recommendations
                if r["recommendation"] == "LIKELY_COVERED"
            ),
            "possible_gap": sum(
                1 for r in ai_recommendations
                if r["recommendation"] == "POSSIBLE_GAP"
            ),
            "uncertain": sum(
                1 for r in ai_recommendations
                if r["recommendation"] == "UNCERTAIN"
            ),
            "note": (
                "AI-estimated distribution of evidence strength — NOT an "
                "Equation 3 coverage value. Eq.3/Eq.4 stay bound to explicit "
                "simulated or faculty-adjudicated decisions."
            ),
        },
        "similarity_matrix": [
            {
                "target_outcome_id": t["id"],
                "target_outcome_code": next(
                    o.outcome_code for o in tgt_outcomes if o.id == t["id"]
                ),
                "pairs": full_pairs[t["id"]],
            }
            for t in tgt_payloads
        ],
        "default_outcome_weights": {
            "value": DEFAULT_IMPORTANCE_WEIGHT,
            "label": "assumption_default_not_university_weight",
            "note": (
                "Documented default outcome weight applied equally to every "
                "target outcome for this research demonstration. This is a "
                "documented assumption of the demo, NOT a university-approved "
                "weight."
            ),
            "per_target": {
                str(t["id"]): DEFAULT_IMPORTANCE_WEIGHT for t in tgt_payloads
            },
        },
        "equations": {
            "equation1": eq1,
            "equation2": eq2,
            "equation3": eq34.get("equation3"),
            "equation4": eq34.get("equation4"),
            "equation3_status": eq34.get("status"),
            "equation3_explanation": eq34.get("explanation"),
            "unresolved_outcome_ids": eq34.get("unresolved_outcome_ids"),
            "equation5_strict": eq5_strict,
            "equation5_partial": eq5_partial,
            "missing_eq5_components": ["S_lo", "S_cog", "S_pre"],
            "simulated_faculty_decision_demo": simulated,
        },
        "adjudication": {
            "pending": True,
            "note": (
                "All mappings are engine suggestions awaiting faculty decision. "
                "Unknown mapping status is NOT covered=false and is NOT a "
                "confirmed learning gap."
            ),
        },
        "stored_suggestions": stored,
    }
    return payload


def build_semester_summary(db: Session) -> dict[str, Any]:
    """Semester-level evidence summary across every audited course pair.

    READ-ONLY: it computes the recommendations in memory and writes nothing.
    The summary is an evidence report, NOT an eligibility decision: it does
    not determine official Semester 4 eligibility and awards no credit.
    """
    from app.services.outcome_pair_registry import PAIRS

    pair_rows: list[dict[str, Any]] = []
    by_recommendation = {
        "LIKELY_COVERED": 0,
        "POSSIBLE_GAP": 0,
        "UNCERTAIN": 0,
    }
    additional_learning: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    source_credit_total = 0.0
    target_credit_total = 0.0
    target_outcome_total = 0

    for pair in PAIRS:
        payload = build_bridge(db, pair)
        recs = payload["ai_recommendations"]
        target_outcome_total += len(recs)
        counts = {"LIKELY_COVERED": 0, "POSSIBLE_GAP": 0, "UNCERTAIN": 0}
        pair_unresolved = []
        for r in recs:
            counts[r["recommendation"]] += 1
            by_recommendation[r["recommendation"]] += 1
            if r["recommendation"] in ("UNCERTAIN", "POSSIBLE_GAP"):
                pair_unresolved.append({
                    "target_outcome_code": r["target_outcome_code"],
                    "recommendation": r["recommendation"],
                    "suggested_simulation_state": r["suggested_simulation_state"],
                })
            if r["recommendation"] == "POSSIBLE_GAP":
                basis = (
                    "absent academic concept(s): "
                    + ", ".join(r["concept_support"]["absent_concepts"])
                    if r["concept_support"]["absent_concepts"]
                    else "unmet cognitive depth (no source outcome demonstrates "
                         "the required operation level)"
                )
                additional_learning.append({
                    "pair_id": pair.pair_id,
                    "source_course_code": pair.source_code,
                    "target_course_code": pair.target_code,
                    "target_outcome_code": r["target_outcome_code"],
                    "target_description": r["target_description"],
                    "basis": basis,
                    "recommendation": r["recommendation"],
                    "note": (
                        "Possible additional-learning topic derived from a "
                        "documented gap. It is a provisional suggestion for "
                        "faculty review, NOT a prescribed bridge course and "
                        "NOT a credit-transfer condition."
                    ),
                })
            for c in r.get("evidence_conflicts") or []:
                conflicts.append({
                    "pair_id": pair.pair_id,
                    "target_outcome_code": r["target_outcome_code"],
                    **c,
                })
        src_credits = payload["source"].get("credits")
        tgt_credits = payload["target"].get("credits")
        source_credit_total += float(src_credits or 0.0)
        target_credit_total += float(tgt_credits or 0.0)
        unresolved.append({
            "pair_id": pair.pair_id,
            "source_course_code": pair.source_code,
            "target_course_code": pair.target_code,
            "outcomes": pair_unresolved,
        })
        pair_rows.append({
            **pair.as_dict(),
            "source_course_name": payload["source"]["course_name"],
            "target_course_name": payload["target"]["course_name"],
            "source_credits": src_credits,
            "target_credits": tgt_credits,
            "source_outcome_count": payload["source"]["outcome_count"],
            "target_outcome_count": payload["target"]["outcome_count"],
            "recommendation_counts": counts,
            "unresolved_outcomes": pair_unresolved,
            "equation1_workload": payload["equations"]["equation1"].get("value"),
            "equation1_status": payload["equations"]["equation1"].get("status"),
            "equation2_semantic": payload["equations"]["equation2"].get("bounded_score"),
            "equation3_status": payload["equations"]["equation3_status"],
        })

    # 2026 courses with NO analysed 2023 source: official 2026 evidence that
    # exists but cannot be compared, or that has no 2023 counterpart at all.
    paired_targets = {p.target_code for p in PAIRS}
    missing_2026: list[dict[str, Any]] = []
    for course in (
        db.query(SyllabusCourse)
        .join(
            SyllabusDocument,
            SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
        )
        .filter(SyllabusDocument.year == 2026)
        .all()
    ):
        if course.course_code in paired_targets:
            continue
        missing_2026.append({
            "course_code": course.course_code,
            "course_name": course.course_name,
            "credits": course.credits,
            "outcome_count": len(course.outcomes),
            "module_count": len(course.modules),
            "reason": (
                "No audited 2023 source course with detailed syllabus evidence "
                "exists for this 2026 course; no pair can be created from a "
                "syllabus alone."
            ),
        })

    # Metadata gaps inside the analysed pairs.
    metadata_gaps: list[dict[str, Any]] = []
    for pair in PAIRS:
        src_course = _course(db, pair.source_year, pair.source_code)
        if src_course.credits is None or not any(
            v is not None
            for v in (
                src_course.lecture_hours,
                src_course.tutorial_hours,
                src_course.practical_hours,
            )
        ):
            metadata_gaps.append({
                "pair_id": pair.pair_id,
                "course_code": pair.source_code,
                "missing": ["credits", "weekly L/T/P"],
                "note": (
                    "The imported detailed-syllabus row declares no credits and "
                    "no weekly L/T/P, so Eq.1 workload is left UNSCORED for "
                    "this pair. The value is never inferred from the audited "
                    "mapping record."
                ),
            })
        if not src_course.course_name or src_course.course_name == pair.source_code:
            metadata_gaps.append({
                "pair_id": pair.pair_id,
                "course_code": pair.source_code,
                "missing": ["course name"],
                "note": (
                    "The imported detailed-syllabus row carries the course code "
                    "as its name; the audited mapping supplies the real title."
                ),
            })

    return {
        "experimental": True,
        "provisional_label": PROVISIONAL_LABEL,
        "disclaimer": DEMO_DISCLAIMER,
        "semester": "III",
        "analysed_pair_count": len(PAIRS),
        "credit_bearing_pair_count": sum(1 for p in PAIRS if p.credit_bearing),
        "audit_pair_count": sum(1 for p in PAIRS if not p.credit_bearing),
        "target_outcome_total": target_outcome_total,
        "by_recommendation": by_recommendation,
        "pairs": pair_rows,
        "unresolved_outcomes": unresolved,
        "evidence_conflicts": conflicts,
        "additional_learning_topics": additional_learning,
        "missing_2026_evidence": missing_2026,
        "metadata_gaps": metadata_gaps,
        "source_credit_total": round(source_credit_total, 3),
        "target_credit_total": round(target_credit_total, 3),
        "credit_awarded": False,
        "credit_note": (
            "Source and target credits are reported as syllabus facts only. "
            "No credit transfer is approved, implied or evaluated, and the "
            "zero-credit audit pair is reported separately from the "
            "credit-bearing pairs."
        ),
        "eligibility_note": (
            "This summary is an evidence report generated from AI-reconstructed "
            "provisional 2026 syllabi. It does NOT determine official Semester 4 "
            "eligibility, and it is not an institutional finding."
        ),
    }


def simulate_decisions(
    db: Session, decisions: dict[str, Any], pair: CoursePair | None = None
) -> dict[str, Any]:
    """Compute simulated Eq.3/Eq.4 from explicit research-simulation states.

    READ-ONLY: never flushes, never commits, writes nothing. Decisions are
    ephemeral research simulation states — they grant no academic credit.

    Eq.3/Eq.4 are computed ONLY when every target outcome carries an explicit
    "covered" or "not_covered" state. Any "unresolved" (or missing) state makes
    the result insufficient_evidence — unresolved outcomes are never counted as
    not covered. Missing keys default to "unresolved".

    `pair` selects the audited course pair; decisions that belong to another
    pair are rejected.
    """
    pair = pair or get_pair(None)
    allowed = {"covered", "not_covered", "unresolved"}
    src_course = _course(db, pair.source_year, pair.source_code)
    tgt_course = _course(db, pair.target_year, pair.target_code)
    src_doc = _doc_for(db, pair.source_year)
    tgt_doc = _doc_for(db, pair.target_year)

    src_outcomes = sorted(src_course.outcomes, key=lambda o: o.outcome_code)
    tgt_outcomes = sorted(tgt_course.outcomes, key=lambda o: o.outcome_code)
    target_ids = {o.id for o in tgt_outcomes}

    unknown_keys = [k for k in decisions if k not in {str(i) for i in target_ids}]
    if unknown_keys:
        raise ValueError(
            f"Unknown target outcome id(s) in decisions: {', '.join(unknown_keys)}"
        )
    bad_values = sorted(
        {str(v) for v in decisions.values() if str(v) not in allowed}
    )
    if bad_values:
        raise ValueError(
            f"Invalid decision value(s): {', '.join(bad_values)}; "
            f"expected one of {sorted(allowed)}"
        )

    normalized: dict[str, str] = {}
    unresolved_ids: list[int] = []
    for o in tgt_outcomes:
        state = str(decisions.get(str(o.id), "unresolved"))
        normalized[str(o.id)] = state
        if state == "unresolved":
            unresolved_ids.append(o.id)

    all_resolved = not unresolved_ids
    rows = []
    for o in tgt_outcomes:
        state = normalized[str(o.id)]
        rows.append({
            "target_outcome_id": o.id,
            "source_outcome_id": None,
            "covered_flag": (
                None if state == "unresolved" else state == "covered"
            ),
            "importance_weight": DEFAULT_IMPORTANCE_WEIGHT,
        })
    # Engine guard: any covered_flag=None -> insufficient_evidence, so partial
    # resolution can never silently count unresolved outcomes as not covered.
    eq34 = compute_coverage_from_mappings(rows)

    # Simulated Eq.5 components — only genuinely available evidence is used.
    settings = dict(DEFAULT_SETTINGS)
    weights = settings["equivalence_weights"]
    src_ltp = _weekly_ltp(src_course)
    tgt_ltp = _weekly_ltp(tgt_course)
    src_declares_hours = any(v is not None for v in src_ltp.values())
    tgt_declares_hours = any(v is not None for v in tgt_ltp.values())
    if not src_declares_hours or not tgt_declares_hours:
        s_work = None
        work_note = (
            "weekly L/T/P not declared in the imported syllabus — workload "
            "compatibility is UNSCORED, never inferred as zero"
        )
    else:
        eq1 = compute_workload_compatibility(
            {"total_workload_hours": sum(v or 0.0 for v in src_ltp.values())},
            {"total_workload_hours": sum(v or 0.0 for v in tgt_ltp.values())},
        )
        s_work = eq1.get("value") if eq1.get("status") == "ok" else None
        work_note = "Eq.1 workload compatibility"
    s_sem = None
    eq2 = compare_texts(_semantic_text(src_course), _semantic_text(tgt_course))
    if eq2.get("status") == "ok":
        s_sem = eq2.get("bounded_score")


    src_payloads = [_outcome_payload(o) for o in src_outcomes]
    tgt_payloads = [_outcome_payload(o) for o in tgt_outcomes]
    best = match_outcomes(src_payloads, tgt_payloads, 0.0)
    cog = cognitive_from_outcomes(src_payloads, best)
    s_cog = cog.get("value") if cog.get("status") == "ok" else None

    pre = prerequisite_compatibility(
        src_course.prerequisites_text,
        tgt_course.prerequisites_text,
        student_completed_codes=None,
        target_prerequisite_status=None,
    )
    s_pre = pre.get("value") if pre.get("status") == "ok" else None
    eq3_result = eq34.get("equation3")
    s_lo = eq3_result.get("value") if eq3_result else None

    components = {
        "S_sem": s_sem,
        "S_lo": s_lo,
        "S_cog": s_cog,
        "S_work": s_work,
        "S_pre": s_pre,
    }
    missing = [k for k, v in components.items() if v is None]
    simulated_eq5 = None
    if not missing:
        simulated_eq5 = build_equivalence(
            s_sem, s_lo, s_cog, s_work, s_pre, weights, "strict"
        )

    return {
        "experimental": True,
        "provisional_label": PROVISIONAL_LABEL,
        "simulation_label": SIMULATION_LABEL,
        "disclaimer": DEMO_DISCLAIMER,
        "credit_awarded": False,
        "db_writes": False,
        "pair": pair.as_dict(),
        "decisions": normalized,
        "resolved_count": len(tgt_outcomes) - len(unresolved_ids),
        "unresolved_count": len(unresolved_ids),
        "all_resolved": all_resolved,
        "unresolved_outcome_ids": unresolved_ids,
        "weights_assumption": {
            "value": DEFAULT_IMPORTANCE_WEIGHT,
            "label": "assumption_default_not_university_weight",
            "note": (
                "Documented default outcome weight applied equally to every "
                "target outcome. Assumption of this research simulation, "
                "NOT a university-approved weight."
            ),
        },
        "equation3": eq34.get("equation3"),
        "equation4": eq34.get("equation4"),
        "equation3_status": eq34.get("status"),
        "equation3_explanation": eq34.get("explanation"),
        "simulated_eq5": simulated_eq5,
        "simulated_eq5_missing_components": missing,
        "simulated_eq5_note": (
            "Simulated Eq.5 shown only when ALL five component scores "
            "(S_sem, S_lo, S_cog, S_work, S_pre) come from genuine evidence."
            if simulated_eq5 is not None else
            "Simulated Eq.5 NOT shown — missing component evidence: "
            f"{', '.join(missing)}. Missing evidence is never invented "
            "(prerequisite compatibility stays unscored; Bloom levels stay "
            "inferred and unapproved)."
        ),
        "components": {
            "S_sem": {"value": s_sem, "source": "Eq.2 course-level semantic"},
            "S_lo": {"value": s_lo, "source": "simulated Eq.3 coverage"},
            "S_cog": {
                "value": s_cog,
                "status": cog.get("status"),
                "source": (
                    "computed from INFERRED Bloom levels — uncertain, "
                    "NOT faculty-approved"
                ),
            },
            "S_work": {
                "value": s_work,
                "source": work_note,
            },
            "S_pre": {
                "value": s_pre,
                "status": pre.get("status"),
                "source": (
                    "prerequisite text engine — unknown/unscoreable "
                    "prerequisites stay unscored, never invented"
                ),
            },
        },
        "source": {
            "provenance": PROVENANCE_2023,
            "course_code": src_course.course_code,
            "sha256": src_doc.sha256,
            "page_count": src_doc.page_count,
        },
        "target": {
            "provenance": PROVENANCE_2026,
            "course_code": tgt_course.course_code,
            "sha256": tgt_doc.sha256,
            "page_count": tgt_doc.page_count,
            "label": PROVISIONAL_LABEL,
        },
    }
