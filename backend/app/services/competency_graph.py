"""Canonical competency knowledge-graph projection (Phase 5).

Builds a deterministic graph from existing relational academic records:

    CourseVersion -has_outcome-> LearningOutcome
    LearningOutcome -outcome_requires_competency-> Competency
    CourseVersion -course_requires_competency-> Competency
    CourseVersion -prerequisite_course-> CourseVersion (same curriculum version)

No relationships are invented: configured requirements come from
``CompetencyRequirement`` rows, prerequisites only from explicitly
``listed`` prerequisite text resolving to offerings in the same
curriculum version, and outcomes only from stored ``LearningOutcome``
rows. Unknown/missing evidence stays explicit (``unresolved`` entries),
never an absent edge masquerading as "no dependency".

Authority separation:
- ``institution_confirmed`` — admin/faculty-configured requirement whose
  competency is not illustrative-demo.
- ``provisional`` — illustrative-demo (AI-derived) competency requirements.
- ``documented`` — syllabus/course-version text evidence.
- ``unknown`` — no authority evidence available.

The projection is recomputed from source rows on every call (no stale
cache); ``fingerprint`` hashes the edge-defining fields so callers can
detect change. Traversal is BFS with visited-set cycle detection and
resource bounds (safety limits, not academic weights).
"""
from __future__ import annotations

import json
from collections import deque
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines.equivalence_engine import parse_prereq_codes
from app.models import (
    Competency,
    CompetencyAssessment,
    CompetencyGap,
    CompetencyRequirement,
    CourseVersion,
    CurriculumCourse,
    CurriculumVersion,
    LearningOutcome,
    SyllabusCourse,
)
from app.services.analysis_state import _hash_json

MAX_GRAPH_NODES = 2000
MAX_TRAVERSAL_DEPTH = 12


def _authority_for_requirement(db: Session, req: CompetencyRequirement) -> dict[str, Any]:
    comp = req.competency
    if comp is not None and getattr(comp, "is_illustrative_demo", False):
        return {"authority": "provisional", "review_status": "ai_suggested",
                "evidence_source": f"competency_requirement:{req.id} (illustrative-demo competency)"}
    return {"authority": "institution_confirmed", "review_status": "configured",
            "evidence_source": f"competency_requirement:{req.id}"}


def _syllabus_authority(db: Session, cv: CourseVersion) -> str:
    sc_id = getattr(cv, "syllabus_course_id", None)
    if sc_id:
        sc = db.get(SyllabusCourse, sc_id)
        if sc is not None and sc.authority_class:
            return str(sc.authority_class)
    return "unknown"


def build_graph(
    db: Session,
    *,
    curriculum_version_id: Optional[int] = None,
    programme_id: Optional[int] = None,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Project the canonical graph for one curriculum version (or programme)."""
    if curriculum_version_id is not None:
        versions = [v for v in [db.get(CurriculumVersion, curriculum_version_id)] if v is not None]
    elif programme_id is not None:
        versions = (
            db.query(CurriculumVersion)
            .filter(CurriculumVersion.programme_id == programme_id)
            .order_by(CurriculumVersion.id)
            .all()
        )
    else:
        versions = db.query(CurriculumVersion).order_by(CurriculumVersion.id).all()

    cv_ids = [v.id for v in versions]
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []

    def node(kind: str, nid: Any, **fields: Any) -> str:
        key = f"{kind}:{nid}"
        if key not in nodes:
            nodes[key] = {"id": key, "kind": kind, **fields}
        return key

    def edge(src: str, dst: str, etype: str, **fields: Any) -> None:
        edges.append({"source": src, "target": dst, "type": etype, **fields})

    if not cv_ids:
        return {"nodes": [], "edges": [], "unresolved": [], "fingerprint": _hash_json([]),
                "scope": {"curriculum_version_id": curriculum_version_id, "programme_id": programme_id}}

    course_versions = (
        db.query(CourseVersion)
        .filter(CourseVersion.curriculum_offering_id.in_(
            [o.id for o in db.query(CurriculumCourse.id).filter(
                CurriculumCourse.curriculum_version_id.in_(cv_ids)).all()]
        ))
        .order_by(CourseVersion.id)
        .all()
    ) if cv_ids else []
    # Offering lookup (curriculum_version_id, code) -> offering/course_version
    offerings = db.query(CurriculumCourse).filter(
        CurriculumCourse.curriculum_version_id.in_(cv_ids)).all()
    off_by_cv_code: dict[tuple[int, str], CurriculumCourse] = {}
    cv_by_offering: dict[int, CourseVersion] = {}
    for cvv in course_versions:
        if cvv.curriculum_offering_id:
            cv_by_offering[cvv.curriculum_offering_id] = cvv
    for off in offerings:
        off_by_cv_code[(off.curriculum_version_id, (off.course_code or "").strip().upper())] = off
        node("curriculum_version", off.curriculum_version_id,
             curriculum_version_id=off.curriculum_version_id)
    for v in versions:
        node("curriculum_version", v.id, curriculum_version_id=v.id, year=v.year,
             programme_id=v.programme_id, title_original=v.title_original)

    outcomes_by_cv: dict[int, list[LearningOutcome]] = {}
    outcome_ids = [o.id for cvv in course_versions for o in (cvv.outcomes or [])]
    if outcome_ids:
        for o in db.query(LearningOutcome).filter(LearningOutcome.id.in_(outcome_ids)).all():
            outcomes_by_cv.setdefault(o.course_version_id, []).append(o)
            node("learning_outcome", o.id, outcome_code=o.outcome_code,
                 description=o.description, bloom_level=o.bloom_level,
                 course_version_id=o.course_version_id,
                 source_kind="materialized_learning_outcome",
                 syllabus_outcome_id=o.syllabus_outcome_id)

    from app.services.syllabus_linkage import syllabus_course_for_version

    for cvv in course_versions:
        src_node = node("course_version_row", cvv.id, course_version_id=cvv.id,
                        version_label=cvv.version_label, credits=cvv.credits)
        off = db.get(CurriculumCourse, cvv.curriculum_offering_id) if cvv.curriculum_offering_id else None
        auth = _syllabus_authority(db, cvv)
        # Phase 6 §5 linkage: detailed syllabus outcomes are canonical records;
        # materialised LearningOutcome rows exist only after per-case linkage.
        # Fall back to the linked SyllabusCourse's outcomes (read-only) so the
        # graph is not empty merely because materialisation has not run.
        sc = syllabus_course_for_version(db, cvv)
        cv_outcomes = outcomes_by_cv.get(cvv.id, [])
        materialized_syllabus_ids = {
            o.syllabus_outcome_id
            for o in cv_outcomes
            if o.syllabus_outcome_id is not None
        }
        materialized_codes = {
            (o.outcome_code or "").strip().upper()
            for o in cv_outcomes
            if (o.outcome_code or "").strip()
        }
        materialized_code_descriptions = {
            (
                (o.outcome_code or "").strip().upper(),
                " ".join((o.description or "").casefold().split()),
            )
            for o in cv_outcomes
        }
        for o in cv_outcomes:
            onode = node(
                "learning_outcome",
                o.id,
                outcome_code=o.outcome_code,
                description=o.description,
                bloom_level=o.bloom_level,
                course_version_id=cvv.id,
                source_kind="materialized_learning_outcome",
                syllabus_outcome_id=o.syllabus_outcome_id,
            )
            edge(src_node, onode, "has_outcome",
                 authority="documented", review_status="documented",
                 syllabus_authority_class=auth,
                 source_kind="materialized_learning_outcome",
                 syllabus_outcome_id=o.syllabus_outcome_id,
                 evidence_source=f"learning_outcome:{o.id}")
        if sc is not None:
            for so in sc.outcomes or []:
                # Partial materialisation must not duplicate the outcome that
                # was already copied. Match by stable syllabus row id first.
                # Legacy rows without a provenance link fall back to code +
                # description (or a blank description on either side): distinct
                # syllabus outcomes that merely share a code are preserved.
                if so.id in materialized_syllabus_ids:
                    continue
                _so_code = (so.outcome_code or "").strip().upper()
                _so_desc = " ".join((so.description or "").casefold().split())
                if (_so_code, _so_desc) in materialized_code_descriptions:
                    continue
                if _so_code in materialized_codes and (
                    not _so_desc
                    or any(
                        code == _so_code and not desc
                        for code, desc in materialized_code_descriptions
                    )
                ):
                    continue
                nid = node("learning_outcome", f"syllabus:{so.id}",
                           outcome_code=so.outcome_code, description=so.description,
                           bloom_level=so.bloom_level, course_version_id=cvv.id,
                           source_kind="syllabus_outcome", syllabus_outcome_id=so.id)
                edge(src_node, nid, "has_outcome",
                     authority="documented", review_status="documented",
                     syllabus_authority_class=getattr(sc, "authority_class", None) or auth,
                     source_kind="syllabus_outcome",
                     syllabus_outcome_id=so.id,
                     evidence_source=f"syllabus_outcome:{so.id}")
        # Prerequisites (documented only when status == listed)
        status = (cvv.prerequisite_status or "unknown").strip().lower()
        prereq_text = cvv.prerequisites_text
        prereq_source = f"course_version:{cvv.id}.prerequisites_text"
        if status == "unknown" and sc is not None:
            sc_status = (getattr(sc, "prerequisite_status", None) or "unknown").strip().lower()
            if sc_status == "listed" and getattr(sc, "prerequisites_text", None):
                status = "listed"
                prereq_text = sc.prerequisites_text
                prereq_source = f"syllabus_course:{sc.id}.prerequisites_text"
        if status == "listed":
            for code in parse_prereq_codes(prereq_text):
                key_code = code.strip().upper()
                off_key = None
                if off is not None:
                    off_key = (off.curriculum_version_id, key_code)
                tgt_off = off_by_cv_code.get(off_key) if off_key else None
                tgt_cv = cv_by_offering.get(tgt_off.id) if tgt_off else None
                if tgt_cv is not None:
                    edge(src_node, f"course_version_row:{tgt_cv.id}", "prerequisite_course",
                         authority="documented", review_status="documented",
                         prerequisite_code=code,
                         evidence_source=prereq_source)
                else:
                    unresolved.append({
                        "kind": "unresolved_prerequisite",
                        "course_version_id": cvv.id,
                        "prerequisite_code": code,
                        "reason": "code does not resolve to an offering in the same curriculum version",
                    })
        elif status == "unknown":
            unresolved.append({
                "kind": "unknown_prerequisites",
                "course_version_id": cvv.id,
                "reason": "prerequisite status unknown — dependency neither asserted nor denied",
            })

    cv_row_ids = {c.id for c in course_versions}
    reqs = (
        db.query(CompetencyRequirement)
        .filter(CompetencyRequirement.course_version_id.in_(list(cv_row_ids or {0})))
        .order_by(CompetencyRequirement.id)
        .all()
    ) if cv_row_ids else []
    for req in reqs:
        comp = req.competency or db.get(Competency, req.competency_id)
        if comp is None:
            unresolved.append({"kind": "orphaned_requirement", "requirement_id": req.id,
                               "reason": "competency record missing"})
            continue
        cnode = node("competency", comp.id, code=comp.code, name=comp.name,
                     subject_area=comp.subject_area, is_illustrative_demo=bool(comp.is_illustrative_demo))
        auth = _authority_for_requirement(db, req)
        active = bool(getattr(req, "is_active", True))
        if not active and not include_inactive:
            continue
        edge(f"course_version_row:{req.course_version_id}", cnode, "course_requires_competency",
             requirement_id=req.id, required_level=req.required_level,
             criticality=req.criticality, urgency=req.urgency, active=active, **auth)
        if req.outcome_id:
            onode = f"learning_outcome:{req.outcome_id}"
            if onode not in nodes and db.get(LearningOutcome, req.outcome_id) is None:
                unresolved.append({"kind": "orphaned_requirement_outcome",
                                   "requirement_id": req.id, "outcome_id": req.outcome_id,
                                   "reason": "learning outcome record missing"})
            else:
                edge(onode, cnode, "outcome_requires_competency",
                     requirement_id=req.id, required_level=req.required_level,
                     criticality=req.criticality, urgency=req.urgency, active=active, **auth)

    # Deterministic ordering + duplicate detection
    edges.sort(key=lambda e: (e["source"], e["target"], e["type"], e.get("requirement_id") or 0))
    seen: set[tuple] = set()
    deduped: list[dict[str, Any]] = []
    duplicates = 0
    for e in edges:
        k = (e["source"], e["target"], e["type"], e.get("requirement_id"))
        if k in seen:
            duplicates += 1
            continue
        seen.add(k)
        deduped.append(e)
    node_list = [nodes[k] for k in sorted(nodes)]
    fp = _hash_json({
        "nodes": [
            [
                n["id"],
                n.get("outcome_code"),
                n.get("code"),
                n.get("source_kind"),
                n.get("syllabus_outcome_id"),
            ]
            for n in node_list
        ],
        "edges": [
            [
                e["source"],
                e["target"],
                e["type"],
                e.get("requirement_id"),
                e.get("authority"),
                e.get("source_kind"),
                e.get("syllabus_outcome_id"),
                e.get("active"),
                e.get("evidence_source"),
                e.get("prerequisite_code"),
                e.get("syllabus_authority_class"),
            ]
            for e in deduped
        ],
    })
    return {
        "nodes": node_list,
        "edges": deduped,
        "unresolved": unresolved,
        "duplicate_edges_removed": duplicates,
        "fingerprint": fp,
        "scope": {"curriculum_version_id": curriculum_version_id, "programme_id": programme_id},
    }


def traverse_dependencies(
    db: Session,
    *,
    target_course_version_id: int,
    case_id: Optional[int] = None,
    max_depth: int = MAX_TRAVERSAL_DEPTH,
    max_nodes: int = MAX_GRAPH_NODES,
) -> dict[str, Any]:
    """Evidence-backed dependency traversal from a target course version.

    Returns direct/indirect prerequisites (with all distinct paths),
    required competencies with outcomes, cycle reports, unresolved
    prerequisites, and — when ``case_id`` is given — the student's
    evidence overlay (demonstrated / confirmed & potential gaps from
    stored rows only). No scores are invented.
    """
    target = db.get(CourseVersion, target_course_version_id)
    if target is None:
        return {"status": "not_found", "target_course_version_id": target_course_version_id}
    off = db.get(CurriculumCourse, target.curriculum_offering_id) if target.curriculum_offering_id else None
    cv_id = off.curriculum_version_id if off else None

    graph = build_graph(db, curriculum_version_id=cv_id) if cv_id else build_graph(db)
    adj: dict[str, list[dict[str, Any]]] = {}
    for e in graph["edges"]:
        adj.setdefault(e["source"], []).append(e)

    start = f"course_version_row:{target.id}"
    # BFS over prerequisite + competency edges; record every distinct path to each node.
    paths: dict[str, list[list[str]]] = {start: [[start]]}
    depth_of: dict[str, int] = {start: 0}
    queue: deque[str] = deque([start])
    cycles: list[list[str]] = []
    truncated = False
    visited_count = 0
    while queue:
        cur = queue.popleft()
        visited_count += 1
        if visited_count > max_nodes:
            truncated = True
            break
        d = depth_of[cur]
        if d >= max_depth:
            if any(e["type"] in ("prerequisite_course", "course_requires_competency", "has_outcome")
                   for e in adj.get(cur, [])):
                truncated = True
            continue
        for e in adj.get(cur, []):
            if e["type"] not in ("prerequisite_course", "course_requires_competency", "has_outcome"):
                continue
            nxt = e["target"]
            # Cycle: next already on some current path
            new_paths = []
            for p in paths.get(cur, []):
                if nxt in p:
                    cycles.append(p[p.index(nxt):] + [nxt])
                else:
                    new_paths.append(p + [nxt])
            if new_paths:
                existing = paths.setdefault(nxt, [])
                for np_ in new_paths:
                    if np_ not in existing:
                        existing.append(np_)
                if nxt not in depth_of:
                    depth_of[nxt] = d + 1
                    queue.append(nxt)

    node_by_id = {n["id"]: n for n in graph["nodes"]}
    prereq_ids = sorted({n for n, ps in paths.items() if any(
        "course_version_row:" in step for step in ps[0][1:]) or n.startswith("course_version_row:")} - {start})
    # Direct prerequisites are neighbours via prerequisite_course edges.
    direct = [e["target"] for e in adj.get(start, []) if e["type"] == "prerequisite_course"]
    indirect = [n for n in prereq_ids if n not in direct]
    competencies = []
    for e in graph["edges"]:
        if e["source"] == start and e["type"] == "course_requires_competency":
            cnode = node_by_id.get(e["target"], {})
            outs = sorted({x["source"] for x in graph["edges"]
                           if x["target"] == e["target"] and x["type"] == "outcome_requires_competency"})
            competencies.append({
                "competency_id": int(e["target"].split(":")[1]) if ":" in e["target"] else None,
                "competency_code": cnode.get("code"),
                "competency_name": cnode.get("name"),
                "requirement_id": e.get("requirement_id"),
                "authority": e.get("authority"),
                "review_status": e.get("review_status"),
                "required_level": e.get("required_level"),
                "outcome_node_ids": outs,
                "paths": paths.get(e["target"], []),
            })

    result: dict[str, Any] = {
        "status": "ok",
        "target_course_version_id": target.id,
        "curriculum_version_id": cv_id,
        "graph_fingerprint": graph["fingerprint"],
        "direct_prerequisites": [
            {"course_version_row_id": int(x.split(":")[1]), "node": node_by_id.get(x), "paths": paths.get(x, [])}
            for x in sorted(set(direct))
        ],
        "indirect_prerequisites": [
            {"course_version_row_id": int(x.split(":")[1]), "node": node_by_id.get(x), "paths": paths.get(x, [])}
            for x in sorted(set(indirect))
        ],
        "competencies_required": competencies,
        "dependency_paths": {k: v for k, v in sorted(paths.items()) if len(v[0]) > 1},
        "cycles": cycles,
        "has_cycle": bool(cycles),
        "unresolved": [u for u in graph["unresolved"]
                       if u.get("course_version_id") == target.id],
        "truncated": truncated,
        "bounds": {"max_depth": max_depth, "max_nodes": max_nodes},
    }

    if case_id is not None:
        result["student_evidence"] = _student_overlay(db, case_id, competencies)
    return result


def _student_overlay(db: Session, case_id: int, competencies: list[dict[str, Any]]) -> dict[str, Any]:
    """Case-scoped evidence: demonstrated only from validated assessments;
    gaps only from stored rows; preliminary/pass evidence stays context."""
    from app.models import StudentCase

    case = db.get(StudentCase, case_id)
    if case is None:
        return {"status": "case_not_found"}
    comp_ids = [c["competency_id"] for c in competencies if c.get("competency_id")]
    demonstrated: dict[int, Any] = {}
    if comp_ids:
        for a in db.query(CompetencyAssessment).filter(
            CompetencyAssessment.case_id == case_id,
            CompetencyAssessment.competency_id.in_(comp_ids),
            CompetencyAssessment.validation_outcome == "sufficient",
        ).all():
            demonstrated[a.competency_id] = a.demonstrated_proficiency
    gaps: dict[int, dict[str, Any]] = {}
    if comp_ids:
        rows = (
            db.query(CompetencyGap)
            .filter(CompetencyGap.case_id == case_id, CompetencyGap.competency_id.in_(comp_ids))
            .order_by(CompetencyGap.id.desc())
            .all()
        )
        for g in rows:
            gaps.setdefault(g.competency_id, {
                "gap_status": g.gap_status,
                "validation_status": g.validation_status,
                "analysis_id": g.analysis_id,
            })
    from app.services.evolution_advisory import evolution_context_for_pair

    evo_context = None
    try:
        from app.models import Analysis

        an = (
            db.query(Analysis)
            .filter(Analysis.case_id == case_id, Analysis.stale.is_(False))
            .order_by(Analysis.id.desc())
            .first()
        )
        if an is not None:
            for pair in an.pairs or []:
                ctx = evolution_context_for_pair(getattr(pair, "evolution_json", None))
                if ctx:
                    evo_context = ctx
                    break
    except Exception:
        evo_context = None

    per_competency = []
    for c in competencies:
        cid = c.get("competency_id")
        if cid in demonstrated:
            state = "demonstrated"
        elif cid in gaps:
            state = gaps[cid]["gap_status"] or "potential_gap"
        else:
            state = "unknown_evidence"
        per_competency.append({**c, "evidence_state": state,
                               "demonstrated_level": demonstrated.get(cid),
                               "stored_gap": gaps.get(cid)})
    return {
        "status": "ok",
        "per_competency": per_competency,
        "note": (
            "Demonstrated only from faculty-validated assessments; stored gaps "
            "come from the latest non-stale analysis. Course passes/semantic "
            "matches alone never establish achievement here."
        ),
        "evolution_context": evo_context,
    }
