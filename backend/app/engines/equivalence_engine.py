"""Prerequisite compatibility + Equation 5 orchestration."""
from __future__ import annotations

import re
from typing import Any, Optional

from app.engines.equations import multi_factor_equivalence, normalize_weights

PREREQUISITE_STATUSES = ("unknown", "confirmed_none", "listed")
"""Explicit prerequisite-data states.

- unknown: prerequisite information missing/unusable — never scored.
- confirmed_none: the course is explicitly recorded as having no prerequisites.
- listed: a coded prerequisite set is recorded and parsed.
"""

# Explicit textual confirmations of "no prerequisites" used only to derive a
# status for legacy callers that do not supply prerequisite_status.
_CONFIRMED_NONE_PHRASES = {
    "none",
    "no prerequisite",
    "no prerequisites",
    "no pre-requisite",
    "no pre-requisites",
    "nil",
    "not applicable",
    "does not apply",
    "no prior study required",
}
# Ambiguous placeholders that must NOT be interpreted as confirmed absence.
_AMBIGUOUS_PLACEHOLDERS = {"n/a", "na", "n.a.", "-", "--", "?"}


def derive_prerequisite_status(prerequisites_text: Optional[str]) -> str:
    """Legacy derivation when no explicit status field is available.

    Explicit no-prerequisite phrasing -> confirmed_none. Ambiguous placeholders
    (e.g. bare 'N/A') -> unknown — never inferred as confirmed absence.
    Empty/None -> unknown. Anything else -> listed.
    """
    if prerequisites_text is None:
        return "unknown"
    text = str(prerequisites_text).strip().lower()
    if not text:
        return "unknown"
    if text in _AMBIGUOUS_PLACEHOLDERS:
        return "unknown"
    if text in _CONFIRMED_NONE_PHRASES:
        return "confirmed_none"
    return "listed"


def parse_prereq_codes(text: Optional[str]) -> list[str]:
    if not text:
        return []
    parts = re.split(r"[,;\n]+", text)
    return [p.strip().upper() for p in parts if p.strip()]


def prerequisite_compatibility(
    source_prereqs_text: Optional[str],
    target_prereqs_text: Optional[str],
    student_completed_codes: Optional[list[str]] = None,
    target_prerequisite_status: Optional[str] = None,
) -> dict[str, Any]:
    """Score = satisfied verified target prereqs / total target prereqs.

    Prerequisite-data semantics (explicit three-state model):
    - confirmed_none -> score 1.0 (explicitly confirmed absence; nothing to satisfy).
    - unknown -> insufficient_evidence (missing information is never scored as
      perfect compatibility).
    - listed -> parse coded prerequisites and score against completed courses.

    target_prerequisite_status is authoritative when supplied; otherwise it is
    derived from the text via derive_prerequisite_status (legacy path).
    Documented limitation: relies on listed codes; free-text prereqs reduce
    precision.
    """
    if target_prerequisite_status is None:
        status = derive_prerequisite_status(target_prereqs_text)
        status_source = "derived_from_text"
    else:
        status = target_prerequisite_status
        status_source = "explicit_field"
    if status not in PREREQUISITE_STATUSES:
        return {
            "status": "insufficient_evidence",
            "value": None,
            "prerequisite_status": status,
            "explanation": (
                f"Unrecognised prerequisite_status {status!r}; "
                f"expected one of {PREREQUISITE_STATUSES}."
            ),
            "satisfied": [],
            "missing": [],
        }
    if status == "unknown":
        return {
            "status": "insufficient_evidence",
            "value": None,
            "prerequisite_status": "unknown",
            "prerequisite_status_source": status_source,
            "explanation": (
                "Target course prerequisite information is unknown or missing. "
                "Unknown prerequisite data is never treated as confirmed absence "
                "or perfect compatibility."
            ),
            "satisfied": [],
            "missing": [],
        }
    if status == "confirmed_none":
        return {
            "status": "ok",
            "value": 1.0,
            "prerequisite_status": "confirmed_none",
            "prerequisite_status_source": status_source,
            "explanation": (
                "Target course is explicitly confirmed to have no prerequisites; "
                "nothing to satisfy (score 1.0 reflects confirmed absence only)."
            ),
            "satisfied": [],
            "missing": [],
        }
    target_codes = parse_prereq_codes(target_prereqs_text)
    if not target_codes:
        return {
            "status": "insufficient_evidence",
            "value": None,
            "prerequisite_status": "listed",
            "prerequisite_status_source": status_source,
            "explanation": (
                "Prerequisite status is 'listed' but no coded prerequisites could "
                "be parsed from the text; insufficient evidence."
            ),
            "satisfied": [],
            "missing": [],
        }
    completed = {c.strip().upper() for c in (student_completed_codes or [])}
    satisfied = [c for c in target_codes if c in completed]
    missing = [c for c in target_codes if c not in completed]
    score = len(satisfied) / len(target_codes)
    note = ""
    if not completed:
        note = (
            "Student completed-course list empty or unavailable; score reflects "
            "unverified satisfaction and should be treated cautiously."
        )
    return {
        "status": "ok" if completed else "insufficient_evidence",
        "value": round(score, 6) if completed else None,
        "prerequisite_status": "listed",
        "prerequisite_status_source": status_source,
        "raw_ratio": round(score, 6),
        "explanation": (
            f"{len(satisfied)}/{len(target_codes)} coded prerequisites matched. {note}"
        ).strip(),
        "satisfied": satisfied,
        "missing": missing,
    }


# ---------------------------------------------------------------------------
# Evidence-linked prerequisite assessment workflow (S_pre)
# ---------------------------------------------------------------------------
# Documented prerequisites may be course codes ("CS101, MA201") or free-text
# topics ("Programming fundamentals, basic mathematics ..."). Topic criteria
# cannot be concluded by literal code matching, so they are assessed through
# explicit reviewer decisions linked to source-record evidence. Nothing here
# infers satisfaction from similar course names — candidates are suggestions
# only; only a stored reviewer assessment changes S_pre.

_CODE_CRITERION_RE = re.compile(r"^[A-Za-z]{1,6}[-\s]?\d{2,4}[A-Za-z]?$")
_TOKEN_STOPWORDS = {
    "and", "or", "the", "of", "for", "to", "a", "an", "in", "on", "with",
    "at", "by", "is", "are",
}


def parse_prerequisite_criteria(text: Optional[str]) -> list[str]:
    """Split documented prerequisite text into ordered criteria (original case).

    Separators match the coded-prerequisite parser (, ; newline) plus the
    sentence period used by free-text topic descriptions. Empty fragments are
    dropped; duplicates are kept only once (first occurrence wins).
    """
    if not text:
        return []
    parts = re.split(r"[,;\n.]+", str(text))
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        c = p.strip()
        if not c:
            continue
        key = c.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def is_code_criterion(criterion: str) -> bool:
    """True for course-code-shaped criteria (e.g. 'CS101', 'MA-201')."""
    return bool(_CODE_CRITERION_RE.match((criterion or "").strip()))


def is_topic_based_criteria(criteria: list[str]) -> bool:
    """True when ANY criterion is free-text (literal matching can't conclude)."""
    return any(not is_code_criterion(c) for c in criteria)


def _tokens(text: Optional[str]) -> set[str]:
    return {
        t for t in re.findall(r"[a-z0-9]+", (text or "").lower())
        if t not in _TOKEN_STOPWORDS
    }


_SUBJECT_AREAS: dict[str, set[str]] = {
    "mathematics": {
        "mathematics", "mathematical", "math", "calculus", "algebra", "linear",
        "statistics", "statistical", "probability", "discrete", "arithmetic",
        "geometry", "geometry", "numerical", "matrix", "matrices", "trigonometry",
        "differential", "integral", "theorem", "proof", "equations", "equation",
    },
    "programming": {
        "programming", "program", "programme", "code", "coding", "software",
        "python", "java", "syntax", "loop", "loops",
        "function", "functions", "debugging", "compiler", "ide", "script",
        "scripting",
    },
    "algorithms": {
        "algorithm", "algorithms", "algorithmic", "complexity", "optimization",
        "recursion", "sorting", "searching", "traversal", "hashing", "greedy",
        "dynamic", "graph", "tree", "trees", "graphical",
    },
    "data_structures": {
        "data", "structure", "structures", "stack", "stacks", "queue", "queues",
        "list", "lists", "linked", "array", "arrays", "tree", "trees", "hash",
        "hashing", "graph", "graphs", "heap", "stack",
    },
    "theory": {
        "theory", "theoretical", "discrete", "automata", "compiler", "formal",
        "computability", "logic", "proof", "theorem",
    },
    "software_engineering": {
        "software", "sdlc",
    },
    "networking": {
        "network", "networking", "protocol", "protocols", "tcp", "ip", "routing",
        "http", "lan", "wan",
    },
    "databases": {
        "database", "databases", "sql", "relational", "transaction", "schema",
        "query", "queries", "normalization", "indexing",
    },
    "web": {
        "web", "html", "css", "javascript", "react", "frontend", "backend",
        "server", "client", "browser",
    },
}
"""Controlled subject-area vocabulary used for prerequisite candidate ranking.

This is a generic academic taxonomy (no course codes, titles or case-specific
values), so a criterion such as "basic mathematics" can retrieve a course whose
title uses domain vocabulary ("Calculus & Linear Algebra") without repeating
the criterion wording.
"""

_SYNONYM_GROUPS: list[set[str]] = [
    {"mathematics", "mathematical", "math", "calculus", "algebra", "statistics",
     "probability", "discrete", "arithmetic", "numerical"},
    {"programming", "program", "code", "coding", "script", "scripting"},
    {"algorithm", "algorithms", "algorithmic"},
    {"structure", "structures", "data"},
    {"problem", "problems", "solving", "solve", "solution", "solutions"},
    {"fundamental", "fundamentals", "basic", "basics"},
    {"introductory", "introduction", "intro"},
]
"""Generic equivalence groups used to bridge wording differences."""


def _expand(tokens: set[str]) -> set[str]:
    """Add generic synonym equivalents to a token set."""
    out = set(tokens)
    for group in _SYNONYM_GROUPS:
        if tokens & group:
            out |= group
    return out


def _areas(tokens: set[str]) -> set[str]:
    """Subject areas implied by a token set."""
    out: set[str] = set()
    for area, area_tokens in _SUBJECT_AREAS.items():
        if tokens & area_tokens:
            out.add(area)
    return out


_LAB_TOKENS = {
    "lab", "labs", "laboratory", "practical", "practicals", "workshop",
    "experiment", "experiments", "hands", "exercise", "exercises",
}
"""Tokens marking a practice/lab variant of a course."""


def _is_lab_course(sc: dict[str, Any]) -> bool:
    title_tokens = _tokens(sc.get("course_title"))
    if title_tokens & _LAB_TOKENS:
        return True
    lab_hours = sc.get("lab_hours")
    try:
        return float(lab_hours or 0) > 0
    except (TypeError, ValueError):
        return False


def criterion_aspects(criterion: str) -> list[str]:
    """Split a compound criterion ('X and Y') into its constituent aspects."""
    parts = [p.strip() for p in re.split(r"\s+and\s+", criterion or "", flags=re.I)]
    return [p for p in parts if p]


def aspect_content_support(
    aspect: str, source_course: dict[str, Any]
) -> dict[str, Any]:
    """Stored-content support for ONE aspect of a criterion against a course.

    Never uses the grade, the record verification flag or a reviewer label as
    coverage proof — only the stored course content and title wording:

    - ``stored_content`` — the syllabus / objectives / description evidences
      the aspect;
    - ``title_only``      — only the title wording matches (a reviewer
      justification is required);
    - ``none``            — no stored support at all (a reviewer justification
      is required).
    """
    a_tokens = _tokens(aspect)
    a_exp = _expand(a_tokens)
    a_areas = _areas(a_exp)
    area_pool: set[str] = set()
    for ar in a_areas:
        area_pool |= _SUBJECT_AREAS.get(ar, set())
    title_tokens = _tokens(source_course.get("course_title"))
    content_tokens = (
        _tokens(source_course.get("syllabus_text"))
        | _tokens(source_course.get("objectives_text"))
        | _tokens(source_course.get("description"))
    )
    content_hit = ((a_exp | area_pool) & content_tokens) - _GENERIC_LEVEL_TOKENS
    title_hit = ((a_exp | area_pool) & title_tokens) - _GENERIC_LEVEL_TOKENS
    if content_hit:
        support, terms = "stored_content", sorted(content_hit)
    elif title_hit:
        support, terms = "title_only", sorted(title_hit)
    else:
        support, terms = "none", []
    return {
        "support": support,
        "matched_terms": terms,
        "areas": sorted(a_areas),
    }


def derive_criterion_status_from_aspects(
    aspects: list[dict[str, Any]],
) -> tuple[str, str]:
    """Criterion status implied by its per-aspect decisions.

    matched    — every required aspect has qualified evidence;
    provisional— an aspect is decided but its evidence is not verified;
    unmatched  — every aspect was explicitly found unsupported (definitive);
    missing    — at least one aspect is still unresolved.
    """
    if not aspects:
        return "missing", "No aspect decisions recorded."
    statuses = [a.get("status") for a in aspects]
    names = ", ".join(f"'{a.get('aspect')}'" for a in aspects)
    if all(s == "matched" for s in statuses):
        return (
            "matched",
            "All required aspects have reviewer-confirmed, verified evidence: "
            f"{names}.",
        )
    if any(s == "provisional" for s in statuses):
        pending = [a.get("aspect") for a in aspects if a.get("status") == "provisional"]
        return (
            "provisional",
            "Aspect(s) "
            + ", ".join(f"'{p}'" for p in pending)
            + " are decided but the linked evidence is not independently verified; "
            "not counted toward S_pre.",
        )
    if all(s == "unsupported" for s in statuses):
        return (
            "unmatched",
            "Reviewer found no supporting evidence for aspect(s) "
            f"{names} (definitive not-satisfied verdict).",
        )
    unresolved = [a.get("aspect") for a in aspects if a.get("status") in ("missing", "ambiguous")]
    return (
        "missing",
        "Aspect(s) "
        + ", ".join(f"'{u}'" for u in unresolved)
        + " still need an explicit reviewer decision with linked evidence.",
    )


_GENERIC_LEVEL_TOKENS = {
    "fundamental", "fundamentals", "basic", "basics", "introductory",
    "introduction", "intro", "elementary", "general", "core",
}
"""Level words carry no subject meaning on their own — never evidence."""


def _aspect_evidence(
    aspect: str,
    title_tokens: set[str],
    content_tokens: set[str],
    course_areas: set[str],
) -> dict[str, Any]:
    """Evidence for one aspect of a criterion against one course."""
    a_tokens = _tokens(aspect)
    a_exp = _expand(a_tokens)
    a_areas = _areas(a_exp)
    area_pool: set[str] = set()
    for ar in a_areas:
        area_pool |= _SUBJECT_AREAS.get(ar, set())
    t_hit = (a_exp & title_tokens) | (area_pool & title_tokens)
    c_hit = (a_exp & content_tokens) | (area_pool & content_tokens)
    t_hit -= _GENERIC_LEVEL_TOKENS
    c_hit -= _GENERIC_LEVEL_TOKENS
    concepts = a_tokens - _GENERIC_LEVEL_TOKENS
    denom = max(1, len(concepts))
    score = 0.6 * min(1.0, len(t_hit) / denom) + 0.4 * min(1.0, len(c_hit) / denom)
    area_hit = a_areas & course_areas
    if area_hit and score < 0.45:
        score = 0.45
    return {
        "aspect": aspect,
        "score": score,
        "title_hit": sorted(t_hit),
        "content_hit": sorted(c_hit),
        "area_hit": sorted(area_hit),
        "weight": 2.0 if a_areas else 1.0,
    }


def propose_prerequisite_candidates(
    criteria: list[str],
    source_courses: list[dict[str, Any]],
    threshold: float = 0.3,
    limit: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """ADVISORY topic-based candidate suggestions — never applied automatically.

    Ranking combines generic signals (course-code criteria match exact course
    codes only):

    1. wording overlap with the course title (weighted highest) and with the
       stored syllabus / objectives / description text (when present);
    2. subject-area agreement — a criterion implying an area (e.g.
       "mathematics") retrieves courses classified in that area even when the
       title uses different domain vocabulary ("Calculus & Linear Algebra");
    3. de-prioritisation of practice/lab variants when the criterion does not
       ask for hands-on work;
    4. a short human-readable reason per candidate, including which stored
       evidence field matched and the record's evidence provenance.

    A compound criterion ("X and Y") is scored per aspect: a course that
    evidences only one aspect stays visible (a second evidence course may be
    needed) but ranks below a course that evidences the more specific aspect.

    Candidates below ``threshold`` are omitted. The caller must display these
    as suggestions only — a reviewer decision is still required before anything
    counts toward S_pre.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for crit in criteria:
        cands: list[dict[str, Any]] = []
        crit_tokens = _tokens(crit)
        aspects = criterion_aspects(crit) or [crit]
        wants_lab = bool(crit_tokens & _LAB_TOKENS)
        code_crit = is_code_criterion(crit)
        for sc in source_courses:
            if code_crit:
                same_code = (
                    (sc.get("course_code") or "").strip().casefold()
                    == crit.strip().casefold()
                )
                if not same_code:
                    continue
                cands.append(
                    {
                        "record_id": sc.get("record_id"),
                        "course_code": sc.get("course_code"),
                        "course_title": sc.get("course_title"),
                        "similarity": 1.0,
                        "verified": bool(sc.get("verified")),
                        "evidence_basis": sc.get("evidence_basis"),
                        "grade": sc.get("grade"),
                        "reason": (
                            "Course code matches the documented prerequisite code "
                            f"({sc.get('evidence_basis') or 'no verified record evidence'})."
                        ),
                        "matched_aspects": [crit],
                        "missing_aspects": [],
                        "subject_areas": [],
                        "is_lab_variant": _is_lab_course(sc),
                        "evidence_provenance": sc.get("evidence_provenance"),
                        "evidence_state": sc.get("evidence_state"),
                        "letter_grade": sc.get("letter_grade"),
                        "grade_point": sc.get("grade_point"),
                        "credit_earned": sc.get("credit_earned"),
                        "pass_status": sc.get("pass_status"),
                        "suggestion_only": True,
                    }
                )
                continue

            title_tokens = _tokens(sc.get("course_title"))
            content_tokens = (
                _tokens(sc.get("syllabus_text"))
                | _tokens(sc.get("objectives_text"))
                | _tokens(sc.get("description"))
            )
            course_areas = _areas(_expand(title_tokens | content_tokens))
            evs = [
                _aspect_evidence(a, title_tokens, content_tokens, course_areas)
                for a in aspects
            ]
            best = max(evs, key=lambda e: e["score"])
            if best["score"] < threshold:
                continue
            total_weight = sum(e["weight"] for e in evs) or 1.0
            overall = sum(e["score"] * e["weight"] for e in evs) / total_weight

            reasons: list[str] = []
            crit_concepts = crit_tokens - _GENERIC_LEVEL_TOKENS
            raw_title_hit = crit_concepts & title_tokens
            raw_content_hit = crit_concepts & content_tokens
            domain_hit = set(best["title_hit"]) | set(best["content_hit"])
            domain_hit -= raw_title_hit | raw_content_hit
            if raw_title_hit:
                reasons.append(
                    "title matches "
                    + ", ".join(f"'{t}'" for t in sorted(raw_title_hit))
                )
            if raw_content_hit:
                reasons.append(
                    "stored course content matches "
                    + ", ".join(f"'{t}'" for t in sorted(raw_content_hit))
                )
            if domain_hit:
                reasons.append(
                    "domain vocabulary match "
                    + ", ".join(f"'{t}'" for t in sorted(domain_hit))
                )
            if best["area_hit"]:
                reasons.append(
                    "subject area " + "/".join(best["area_hit"]) + " agrees"
                )
            covered = [e["aspect"] for e in evs if e["score"] >= threshold]
            missing = [e["aspect"] for e in evs if e["score"] < threshold]
            if len(aspects) > 1 and missing:
                reasons.append(
                    "covers "
                    + (", ".join(f"'{a}'" for a in covered) if covered else "no aspect")
                    + "; not evidenced for "
                    + ", ".join(f"'{a}'" for a in missing)
                    + " (compound criterion may need a second evidence course)"
                )

            lab = _is_lab_course(sc)
            if lab and not wants_lab:
                overall *= 0.55
                reasons.append(
                    "practice/lab variant — de-prioritised for a theory criterion"
                )
            sim = min(0.95, overall)
            basis = sc.get("evidence_basis")
            prov = f"record evidence: {basis}" if basis else "no verified record evidence"
            cands.append(
                {
                    "record_id": sc.get("record_id"),
                    "course_code": sc.get("course_code"),
                    "course_title": sc.get("course_title"),
                    "similarity": round(sim, 4),
                    "verified": bool(sc.get("verified")),
                    "evidence_basis": basis,
                    "grade": sc.get("grade"),
                    "reason": "; ".join(reasons) + f" ({prov}).",
                    "matched_aspects": covered,
                    "missing_aspects": missing,
                    "subject_areas": sorted(course_areas),
                    "is_lab_variant": lab,
                    "evidence_provenance": sc.get("evidence_provenance"),
                    "evidence_state": sc.get("evidence_state"),
                    "letter_grade": sc.get("letter_grade"),
                    "grade_point": sc.get("grade_point"),
                    "credit_earned": sc.get("credit_earned"),
                    "pass_status": sc.get("pass_status"),
                    "suggestion_only": True,
                }
            )
        cands.sort(key=lambda c: (-c["similarity"], str(c.get("course_code") or "")))
        out[crit] = cands[:limit]
    return out


def _criterion_row(
    index: int,
    criterion: str,
    assessment: Optional[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    """Resolve one criterion's workflow status (display + scoring input)."""
    row: dict[str, Any] = {
        "index": index,
        "criterion": criterion,
        "is_code_criterion": is_code_criterion(criterion),
        "candidates": candidates,
        "assessment": assessment,
        "status": "missing",
        "explanation": "",
    }
    if assessment is not None:
        st = assessment.get("status")
        if st == "matched":
            row["status"] = "matched"
            row["explanation"] = (
                "Reviewer confirmed satisfied with verified source evidence "
                f"({assessment.get('evidence_basis') or 'verified pass evidence'})."
            )
        elif st == "provisional":
            row["status"] = "provisional"
            row["explanation"] = (
                "Reviewer marked satisfied, but the linked evidence is not "
                f"independently verified ({assessment.get('evidence_basis') or 'no verified pass evidence'}); "
                "not counted toward S_pre."
            )
        elif st == "unmatched":
            row["status"] = "unmatched"
            row["explanation"] = (
                "Reviewer's explicit verdict: criterion not satisfied "
                "(definitive decision, counted as not satisfied)."
            )
        else:
            row["status"] = "missing"
            row["explanation"] = "Stored assessment has an unrecognised status."
        return row
    if len(candidates) >= 2:
        row["status"] = "ambiguous"
        row["explanation"] = (
            f"{len(candidates)} suggested source-course candidates cover this "
            "criterion — suggestions only; a reviewer must disambiguate before "
            "anything counts."
        )
        return row
    if len(candidates) == 1:
        row["explanation"] = (
            "No reviewer assessment yet. One source course is suggested as a "
            "candidate (suggestion only — never auto-applied)."
        )
        return row
    row["explanation"] = (
        "No reviewer assessment yet and no source-course candidate matched "
        "this criterion."
    )
    return row


def prerequisite_evidence_detail(
    target_prereqs_text: Optional[str],
    target_prerequisite_status: Optional[str],
    assessments: list[dict[str, Any]],
    candidates: Optional[dict[str, list[dict[str, Any]]]] = None,
    aspects: Optional[dict[str, list[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """Evidence-linked S_pre detail for one pair (same output shape family as
    :func:`prerequisite_compatibility`, extended with per-criterion rows).

    Scoring rule (existing prerequisite formula, evidence-linked inputs):
    - unknown / unparseable -> insufficient_evidence (never scored);
    - confirmed_none -> 1.0 (confirmed absence only);
    - listed -> S_pre = satisfied / total ONLY when every criterion has a
      definitive reviewer verdict (matched or unmatched). Any missing,
      ambiguous or provisional criterion keeps S_pre INCOMPLETE (value None)
      with the exact per-criterion requirements listed.

    ``assessments`` rows carry {criterion, status, satisfied, reviewer,
    reviewed_at, notes, source_record_id, evidence_verified,
    evidence_basis, source_course_code, source_course_title}.
    """
    candidates = candidates or {}
    if target_prerequisite_status is None:
        status = derive_prerequisite_status(target_prereqs_text)
        status_source = "derived_from_text"
    else:
        status = target_prerequisite_status
        status_source = "explicit_field"

    criteria = parse_prerequisite_criteria(target_prereqs_text)
    by_crit: dict[str, dict[str, Any]] = {}
    for a in assessments:
        key = str(a.get("criterion") or "").strip().casefold()
        if key:
            by_crit[key] = a

    if status == "unknown":
        rows = [
            _criterion_row(i, c, by_crit.get(c.casefold()), candidates.get(c, []))
            for i, c in enumerate(criteria)
        ]
        return {
            "status": "insufficient_evidence",
            "value": None,
            "prerequisite_status": "unknown",
            "prerequisite_status_source": status_source,
            "workflow": "evidence_linked",
            "explanation": (
                "Target course prerequisite information is unknown or missing. "
                "Unknown prerequisite data is never treated as confirmed absence "
                "or perfect compatibility."
            ),
            "satisfied": [],
            "missing": [],
            "criteria": rows,
        }
    if status == "confirmed_none":
        return {
            "status": "ok",
            "value": 1.0,
            "prerequisite_status": "confirmed_none",
            "prerequisite_status_source": status_source,
            "workflow": "evidence_linked",
            "explanation": (
                "Target course is explicitly confirmed to have no prerequisites; "
                "nothing to satisfy (score 1.0 reflects confirmed absence only)."
            ),
            "satisfied": [],
            "missing": [],
            "criteria": [],
        }
    if status not in PREREQUISITE_STATUSES or not criteria:
        return {
            "status": "insufficient_evidence",
            "value": None,
            "prerequisite_status": status,
            "prerequisite_status_source": status_source,
            "workflow": "evidence_linked",
            "explanation": (
                "Prerequisite status is 'listed' but no criteria could be parsed "
                "from the documented text; insufficient evidence."
            ),
            "satisfied": [],
            "missing": [],
            "criteria": [],
        }

    rows = [
        _criterion_row(i, c, by_crit.get(c.casefold()), candidates.get(c, []))
        for i, c in enumerate(criteria)
    ]
    # Per-aspect reviewer decisions (multi-course compound prerequisites)
    # take precedence over a criterion-level row for that criterion.
    aspect_map = aspects or {}
    for r in rows:
        a_rows = aspect_map.get(r["criterion"]) or aspect_map.get(r["criterion"].casefold())
        if a_rows:
            r["aspects"] = a_rows
            status, explanation = derive_criterion_status_from_aspects(a_rows)
            r["status"] = status
            r["explanation"] = explanation
    final_statuses = {"matched", "unmatched"}
    non_final = [r for r in rows if r["status"] not in final_statuses]
    satisfied = [r["criterion"] for r in rows if r["status"] == "matched"]
    not_satisfied = [r for r in rows if r["status"] == "unmatched"]

    if non_final:
        needs: list[str] = []
        for r in non_final:
            if r["status"] == "provisional":
                needs.append(
                    f"'{r['criterion']}' — linked evidence not independently "
                    "verified (record verification / printed pass evidence required)"
                )
            elif r["status"] == "ambiguous":
                needs.append(
                    f"'{r['criterion']}' — multiple suggested candidates; "
                    "reviewer must select the qualifying source course"
                )
            else:
                needs.append(
                    f"'{r['criterion']}' — no reviewer assessment recorded"
                )
        return {
            "status": "insufficient_evidence",
            "value": None,
            "prerequisite_status": "listed",
            "prerequisite_status_source": status_source,
            "workflow": "evidence_linked",
            "explanation": (
                "S_pre INCOMPLETE — evidence-linked prerequisite assessment "
                "required: " + "; ".join(needs) + "."
            ),
            "satisfied": satisfied,
            "missing": [r["criterion"] for r in non_final],
            "criteria": rows,
        }

    score = len(satisfied) / len(rows)
    return {
        "status": "ok",
        "value": round(score, 6),
        "prerequisite_status": "listed",
        "prerequisite_status_source": status_source,
        "workflow": "evidence_linked",
        "raw_ratio": round(score, 6),
        "explanation": (
            f"{len(satisfied)}/{len(rows)} documented prerequisites satisfied by "
            "reviewer-confirmed verified evidence (existing prerequisite formula: "
            "satisfied / total)."
        ),
        "satisfied": satisfied,
        "missing": [r["criterion"] for r in not_satisfied],
        "criteria": rows,
    }


def build_equivalence(
    s_sem: Optional[float],
    s_lo: Optional[float],
    s_cog: Optional[float],
    s_work: Optional[float],
    s_pre: Optional[float],
    weights: dict[str, float],
    mode: str = "strict",
) -> dict[str, Any]:
    components = {
        "S_sem": s_sem,
        "S_lo": s_lo,
        "S_cog": s_cog,
        "S_work": s_work,
        "S_pre": s_pre,
    }
    eq5 = multi_factor_equivalence(components, weights, mode=mode)
    wnorm = normalize_weights(weights)
    return {
        "equation5": eq5.to_dict(),
        "weight_normalization": wnorm.to_dict(),
        "mode": mode,
    }
