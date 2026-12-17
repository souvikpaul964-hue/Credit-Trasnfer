"""Year-wise curriculum comparison (structural + title-level signals only).

No unit-wise syllabus exists in the PDFs: content equivalence is never
claimed here — only code/name structure, credits, and disclosed title
similarity (method always reported by semantic_engine).
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from app.engines.semantic_engine import compare_texts, model_status
from app.models import CurriculumVersion, CurriculumVersionComparison
from app.services.analysis_state import _hash_json


def structural_fingerprint(
    source: CurriculumVersion, target: CurriculumVersion
) -> str:
    """Content hash of the version-pair structure this comparison reads.

    Any offering edit (code/name/credits/hours/marks/type/kind/semester)
    changes the fingerprint, so a cached comparison can never silently
    outlive the curricula it was computed from (Phase 4 cache integrity).
    """

    def rows(v: CurriculumVersion) -> list[list[Any]]:
        out = []
        for s in sorted(v.semesters or [], key=lambda x: x.number or 0):
            for c in sorted(s.offerings or [], key=lambda x: x.course_code or ""):
                out.append([
                    c.course_code, c.course_name, s.number, c.credits,
                    c.lecture_hours, c.tutorial_hours, c.practical_hours,
                    c.cia_marks, c.tee_marks, c.total_marks, c.marks_scheme,
                    c.course_type, c.component_kind, bool(c.is_audit),
                    bool(c.is_elective_group),
                ])
        return out

    return _hash_json([
        [source.id, source.programme_id, source.year, source.marks_scheme, rows(source)],
        [target.id, target.programme_id, target.year, target.marks_scheme, rows(target)],
    ])


def _norm(name: str) -> str:
    return " ".join((name or "").lower().split())


def compare_year_pair(
    db: Session, source: CurriculumVersion, target: CurriculumVersion
) -> dict[str, Any]:
    src = {c.course_code: c for s in source.semesters for c in s.offerings}
    tgt = {c.course_code: c for s in target.semesters for c in s.offerings}
    tgt_by_name: dict[str, list[str]] = {}
    for code, c in tgt.items():
        tgt_by_name.setdefault(_norm(c.course_name), []).append(code)
    src_by_name: dict[str, list[str]] = {}
    for code, c in src.items():
        src_by_name.setdefault(_norm(c.course_name), []).append(code)

    unchanged: list[dict[str, Any]] = []
    code_reuse_conflicts: list[dict[str, Any]] = []
    recoded: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    matched_target: set[str] = set()

    for code, sc in sorted(src.items()):
        tc = tgt.get(code)
        if tc is not None:
            matched_target.add(code)
            same = _norm(sc.course_name) == _norm(tc.course_name)
            sim = compare_texts(sc.course_name, tc.course_name)
            row = {
                "course_code": code,
                "source_name": sc.course_name,
                "target_name": tc.course_name,
                "source_credits": sc.credits,
                "target_credits": tc.credits,
                "title_similarity": sim.get("bounded_score"),
            }
            if same:
                unchanged.append(row)
            else:
                # Same code, different content — codes are NOT identity.
                code_reuse_conflicts.append(row)
            continue
        # Code absent in target: exact title match under another code?
        candidates = [
            c for c in tgt_by_name.get(_norm(sc.course_name), []) if c not in matched_target
        ]
        if candidates:
            new_code = candidates[0]
            matched_target.add(new_code)
            recoded.append(
                {
                    "source_code": code,
                    "target_code": new_code,
                    "course_name": sc.course_name,
                    "source_credits": sc.credits,
                    "target_credits": tgt[new_code].credits,
                }
            )
        else:
            removed.append(
                {"course_code": code, "course_name": sc.course_name, "credits": sc.credits}
            )

    added = [
        {"course_code": c, "course_name": x.course_name, "credits": x.credits}
        for c, x in sorted(tgt.items())
        if c not in matched_target
    ]

    # Elective option titles (whole-curriculum union).
    def opt_titles(v: CurriculumVersion) -> set[str]:
        out: set[str] = set()
        for g in (c.elective_group for s in v.semesters for c in s.offerings):
            if g:
                out.update(_norm(o.title) for o in g.options)
        return out

    src_opts, tgt_opts = opt_titles(source), opt_titles(target)

    src_credits = sum(c.credits for s in source.semesters for c in s.offerings if c.component_kind != "gpc")
    tgt_credits = sum(c.credits for s in target.semesters for c in s.offerings if c.component_kind != "gpc")

    return {
        "source": {
            "id": source.id,
            "year": source.year,
            "title_original": source.title_original,
            "declared_total_credits": source.declared_total_credits,
            "declared_total_marks": source.declared_total_marks,
        },
        "target": {
            "id": target.id,
            "year": target.year,
            "title_original": target.title_original,
            "declared_total_credits": target.declared_total_credits,
            "declared_total_marks": target.declared_total_marks,
        },
        "totals": {
            "source_computed_credits": round(src_credits, 3),
            "target_computed_credits": round(tgt_credits, 3),
            "credits_delta": round(tgt_credits - src_credits, 3),
            "marks_scheme_changed": source.marks_scheme != target.marks_scheme,
        },
        "counts": {
            "unchanged": len(unchanged),
            "code_reuse_conflicts": len(code_reuse_conflicts),
            "recoded": len(recoded),
            "added": len(added),
            "removed": len(removed),
        },
        "unchanged": unchanged,
        "code_reuse_conflicts": code_reuse_conflicts,
        "recoded": recoded,
        "added": added,
        "removed": removed,
        "elective_options": {
            "source_count": len(src_opts),
            "target_count": len(tgt_opts),
            "added": sorted(tgt_opts - src_opts),
            "removed": sorted(src_opts - tgt_opts),
        },
        "semantic_method": model_status()["semantic_method"],
        "content_status": "title_level_only_pending_detailed_syllabus",
        "disclaimer": (
            "Title-level structural comparison only. Unit-wise syllabus is not "
            "present in the source PDFs; no content equivalence is claimed."
        ),
    }


def get_or_compute(
    db: Session, source_id: int, target_id: int, refresh: bool = False
) -> dict[str, Any]:
    source = db.get(CurriculumVersion, source_id)
    target = db.get(CurriculumVersion, target_id)
    if not source or not target:
        raise ValueError("Curriculum version not found")
    if source.id == target.id:
        raise ValueError("source and target must differ")
    rec = (
        db.query(CurriculumVersionComparison)
        .filter_by(source_version_id=source.id, target_version_id=target.id)
        .first()
    )
    fingerprint = structural_fingerprint(source, target)
    if rec and not refresh:
        cached_result = json.loads(rec.result_json)
        # Phase 4: a cached diff whose structural fingerprint no longer
        # matches the stored curricula is stale — recompute instead of
        # serving it (legacy rows without a fingerprint recompute once).
        if cached_result.get("_structural_fingerprint") == fingerprint:
            return {
                "cached": True,
                "comparison_id": rec.id,
                "fingerprint": fingerprint,
                **{k: v for k, v in cached_result.items()
                   if k != "_structural_fingerprint"},
            }
    result = compare_year_pair(db, source, target)
    result["_structural_fingerprint"] = fingerprint
    if rec is None:
        rec = CurriculumVersionComparison(
            source_version_id=source.id, target_version_id=target.id
        )
        db.add(rec)
    rec.result_json = json.dumps(result, ensure_ascii=False)
    rec.semantic_method = result["semantic_method"]
    db.commit()
    return {"cached": False, "comparison_id": rec.id, **result}
