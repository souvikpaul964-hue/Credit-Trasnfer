"""Course equivalence mapping between curriculum offerings (advisory only).

Guardrails:
- content_status stays 'pending_detailed_syllabus' for every row: the PDFs
  contain no unit-wise syllabus, so content equivalence is never claimed.
- requires_faculty_review stays True for every row (no auto-approval).
- Rows are only created for plausible pairs (same code, exact title match,
  or title similarity above threshold) — never an all-pairs grid.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines.semantic_engine import compare_texts, model_status
from app.models import CourseEquivalenceMapping, CurriculumCourse, CurriculumVersion

STRONG_TITLE_SCORE = 0.90  # title-level only; still faculty-reviewable
PARTIAL_TITLE_SCORE = 0.65

METHOD = "title_level_v1"


def _norm(name: str) -> str:
    return " ".join((name or "").lower().split())


def _offerings(v: CurriculumVersion):
    return [c for s in sorted(v.semesters, key=lambda s: s.number) for c in s.offerings]


def build_mappings(
    db: Session, source: CurriculumVersion, target: CurriculumVersion, refresh: bool = False
) -> dict[str, Any]:
    if source.id == target.id:
        raise ValueError("source and target must differ")
    existing = {
        (m.source_offering_id, m.target_offering_id)
        for m in db.query(CourseEquivalenceMapping)
        .filter(
            CourseEquivalenceMapping.source_offering_id.in_(
                [c.id for c in _offerings(source)]
            )
        )
        .all()
    }
    if existing and not refresh:
        rows = _rows_for(db, source, target)
        return {"created": 0, "cached": True, "mappings": rows}

    if refresh:
        db.query(CourseEquivalenceMapping).filter(
            CourseEquivalenceMapping.source_offering_id.in_(
                [c.id for c in _offerings(source)]
            ),
            CourseEquivalenceMapping.target_offering_id.in_(
                [c.id for c in _offerings(target)]
            ),
        ).delete(synchronize_session=False)
        db.flush()

    # Phase 3: thresholds from centralized settings (validated at write;
    # tampered legacy values surface as an explicit error, never a guess).
    from app.services.analysis_state import load_settings

    _thr = load_settings(db).get("pairing_thresholds") or {}
    try:
        strong_thr = float(_thr.get("strong", STRONG_TITLE_SCORE))
        partial_thr = float(_thr.get("partial", PARTIAL_TITLE_SCORE))
    except (TypeError, ValueError):
        raise ValueError("pairing_thresholds settings are not numeric")
    if not (0.0 <= partial_thr < strong_thr <= 1.0):
        raise ValueError(
            "pairing_thresholds must satisfy 0 <= partial < strong <= 1"
        )
    tgt_by_code = {c.course_code: c for c in _offerings(target)}
    tgt_by_name: dict[str, list] = {}
    for c in _offerings(target):
        tgt_by_name.setdefault(_norm(c.course_name), []).append(c)

    created = 0
    for sc in _offerings(source):
        tc = tgt_by_code.get(sc.course_code)
        matched_by = "same_code" if tc else None
        if tc is None:
            candidates = tgt_by_name.get(_norm(sc.course_name))
            if candidates:
                tc = candidates[0]
                matched_by = "exact_title"
        if tc is None:
            continue  # no plausible pair -> no row (gaps handled elsewhere)
        sim = compare_texts(sc.course_name, tc.course_name)
        score = sim.get("bounded_score")
        same_title = _norm(sc.course_name) == _norm(tc.course_name)
        if matched_by == "same_code" and same_title:
            classification = "exact_match"
        elif same_title or (score is not None and score >= strong_thr):
            classification = "strong_match"
        elif score is not None and score >= partial_thr:
            classification = "partial_match"
        else:
            classification = "weak_match"
        key = (sc.id, tc.id)
        if key in existing:
            continue
        db.add(
            CourseEquivalenceMapping(
                source_offering_id=sc.id,
                target_offering_id=tc.id,
                classification=classification,
                requires_faculty_review=True,  # always advisory
                content_status="pending_detailed_syllabus",
                scores_json=json.dumps(
                    {
                        "title_similarity": score,
                        "semantic_method": sim.get("method"),
                        "raw_cosine": sim.get("raw_cosine"),
                    }
                ),
                evidence_json=json.dumps(
                    {
                        "matched_by": matched_by,
                        "source": {
                            "code": sc.course_code,
                            "name": sc.course_name,
                            "page": sc.source_page,
                            "document": sc.source_document,
                        },
                        "target": {
                            "code": tc.course_code,
                            "name": tc.course_name,
                            "page": tc.source_page,
                            "document": tc.source_document,
                        },
                    },
                    ensure_ascii=False,
                ),
                method=METHOD,
            )
        )
        created += 1
    db.commit()
    return {
        "created": created,
        "cached": False,
        "mappings": _rows_for(db, source, target),
        "semantic_method": model_status()["semantic_method"],
    }


def _rows_for(db: Session, source: CurriculumVersion, target: CurriculumVersion) -> list[dict[str, Any]]:
    src_ids = [c.id for c in _offerings(source)]
    tgt_ids = [c.id for c in _offerings(target)]
    rows = (
        db.query(CourseEquivalenceMapping)
        .filter(
            CourseEquivalenceMapping.source_offering_id.in_(src_ids),
            CourseEquivalenceMapping.target_offering_id.in_(tgt_ids),
        )
        .all()
    )
    out = []
    for m in rows:
        sc = db.get(CurriculumCourse, m.source_offering_id)
        tc = db.get(CurriculumCourse, m.target_offering_id)
        out.append(
            {
                "id": m.id,
                "source": {"id": sc.id, "code": sc.course_code, "name": sc.course_name},
                "target": {"id": tc.id, "code": tc.course_code, "name": tc.course_name},
                "classification": m.classification,
                "requires_faculty_review": m.requires_faculty_review,
                "content_status": m.content_status,
                "scores": json.loads(m.scores_json or "{}"),
                "method": m.method,
            }
        )
    return sorted(out, key=lambda r: r["source"]["code"])
