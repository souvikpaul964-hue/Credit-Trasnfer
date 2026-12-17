"""Phase 6: academic pathway recommendation context (advisory only).

Reuses canonical services end-to-end (eligibility classification, policy
engine, competency graph, Phase 4 evolution evidence, Eq.6 gap rows,
recovery catalogue). It **creates no** academic records of its own.

Pathway categories (supported, never presumed available):
  direct_reentry, partial_bridge, competency_assessment,
  full_course_completion, alternative_pathway, further_review

Feasibility is policy-constrained first: a failed institutional policy
blocks every pathway regardless of equivalence scores. Missing academic
configuration yields ``unavailable_missing_configuration`` — never
eligibility. Ranking uses transparent criteria dominance only (no invented
weights/scores); ties and incomparable alternatives are reported as such.

The registered and guest entry points share this module. Guest output is
ephemeral: no case, assessment, evidence row or privileged record is
created.

Phase 7 consumes candidate pathways under
``docs/PHASE6_PATHWAY_INTEGRATION_CONTRACT.md``: candidates are always
``candidate_unselected`` here, potential recovery interventions derive only
from a candidate's selected options, and confirmed recovery requirements /
missing evidence are reported separately — never as simultaneous obligations.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from app.models import (
    CourseVersion,
    CurriculumVersion,
    RecoveryResource,
    Setting,
    StudentCase,
)
from app.services.analysis_state import _hash_json
from app.services.competency_graph import build_graph
from app.services.curriculum_pins import resolve_case_versions_detailed
from app.services.recovery_catalog import (
    applicable_resources,
    competency_codes as resource_competency_codes,
    target_scope,
)

RANKING_CRITERIA = (
    "policy_clear",
    "credits_at_stake",
    "prerequisite_satisfied",
    "competency_evidence_configured",
    "recovery_resources_available",
    "learning_savings",
)

# These states are not academic alternatives. They are retained in the
# response for transparency but never enter candidate synthesis or ranking.
NON_RANKING_FEASIBILITY = {
    "unavailable_missing_configuration",
    "unavailable_missing_authorized_mechanism",
    "blocked_policy",
    "blocked_missing_prerequisites",
    "blocked_missing_competency_evidence",
    "review_required",
    "insufficient_information",
}

MAX_CANDIDATE_PATHWAYS = 50


def _policy_state(eligibility: dict[str, Any]) -> dict[str, Any]:
    block = eligibility.get("policy") or {}
    status = (block.get("overall_status") or "").strip().lower()
    blocking = block.get("blocking_failures") or []
    if blocking or status in ("blocked", "fail", "failed", "ineligible"):
        state = "blocked_policy"
    elif status in ("eligible", "pass", "passed", "ok"):
        state = "clear"
    else:
        state = "insufficient_information"
    return {
        "state": state,
        "overall_status": block.get("overall_status"),
        "blocking_failures": blocking,
        "policy_version": block.get("policy_version"),
    }


def _dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Criteria dominance over the complete, canonical criterion set.

    ``None``/missing means *unknown*, never zero. An unknown criterion makes
    the pair incomparable unless both sides are unknown on that criterion;
    strict dominance then requires every known comparison to be >= and at
    least one to be >.
    """
    compared = 0
    strictly_better = False
    for key in RANKING_CRITERIA:
        av = a.get(key)
        bv = b.get(key)
        if av is None or bv is None:
            if av is not None or bv is not None:
                return False
            continue
        compared += 1
        if av < bv:
            return False
        if av > bv:
            strictly_better = True
    return compared > 0 and strictly_better


def _rank_dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Ranking guard: non-academic states never dominate another option."""
    if a.get("feasibility") in NON_RANKING_FEASIBILITY:
        return False
    if b.get("feasibility") in NON_RANKING_FEASIBILITY:
        return False
    return _dominates(a.get("criteria") or {}, b.get("criteria") or {})


def _setting_list(db: Session, key: str) -> list[dict[str, Any]]:
    """Read one authorized list setting; malformed stored data fails closed.
    Illustrative/default settings are never treated as authorized configuration.
    """
    from app.config import DEFAULT_SETTINGS

    row = db.query(Setting).filter(Setting.key == key).first()
    if row is not None:
        if getattr(row, "is_illustrative_default", True):
            return []
        try:
            value = json.loads(row.value_json) if row.value_json else []
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
    elif key in ("alternative_pathways", "competency_assessment_mechanisms"):
        # Pathway authorization must come from a stored, non-illustrative row.
        # Code defaults are never treated as authorized configuration.
        return []
    else:
        value = DEFAULT_SETTINGS.get(key, [])
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _mechanism_has_criteria(entry: dict[str, Any]) -> bool:
    """An assessment mechanism needs authorized criteria, not just a title.

    Accepts a non-empty rubric, a required_score, or a named criteria field.
    Presence of scores is checked by type so ``0`` still counts as defined.
    """
    rubric = entry.get("rubric")
    if isinstance(rubric, str) and rubric.strip():
        return True
    if entry.get("required_score") is not None:
        return True
    for key in ("criteria", "pass_criteria", "assessment_criteria"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, list) and value:
            return True
        if isinstance(value, dict) and value:
            return True
    return False


def _norm(value: Optional[str]) -> str:
    return " ".join((value or "").strip().casefold().split())


def _list_of_strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _scope_matches(
    entry: dict[str, Any],
    *,
    course_code: str,
    scope: dict[str, Any],
) -> bool:
    """Apply every recorded applicability restriction without guessing."""
    codes = _list_of_strings(entry.get("applicable_course_codes"))
    if codes and course_code.strip().upper() not in {c.upper() for c in codes}:
        return False

    version_ids = entry.get("applicable_curriculum_version_ids")
    if isinstance(version_ids, list) and version_ids:
        target_id = scope.get("curriculum_version_id")
        if target_id is None or int(target_id) not in {int(v) for v in version_ids}:
            return False

    institutions = _list_of_strings(entry.get("applicable_institutions"))
    if institutions:
        target_institution = _norm(scope.get("institution"))
        if not target_institution or target_institution not in {_norm(v) for v in institutions}:
            return False

    programmes = _list_of_strings(entry.get("applicable_programmes"))
    if programmes:
        target_programme = _norm(scope.get("programme"))
        if not target_programme or target_programme not in {_norm(v) for v in programmes}:
            return False
    return True


def _get_alternative_pathways_config(
    db: Session,
    *,
    course_code: str,
    scope: dict[str, Any],
    required_competency_codes: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Return active, scope-applicable alternative-pathway configurations."""
    required = {code.strip().upper() for code in required_competency_codes if code.strip()}
    result: list[dict[str, Any]] = []
    for entry in _setting_list(db, "alternative_pathways"):
        if entry.get("active") is not True:
            continue
        if not _scope_matches(entry, course_code=course_code, scope=scope):
            continue
        # A competency-scoped alternative applies only when every required
        # production competency is inside its recorded scope.
        scoped_codes = {code.upper() for code in _list_of_strings(entry.get("competency_codes"))}
        if scoped_codes and not required.issubset(scoped_codes):
            continue
        code = str(entry.get("code") or "").strip()
        title = str(entry.get("title") or "").strip()
        if not code or not title:
            continue
        result.append({
            "code": code,
            "title": title,
            "description": str(entry.get("description") or "").strip(),
            "competency_codes": sorted(scoped_codes),
            "requires_additional_learning": bool(
                entry.get(
                    "required_additional_learning",
                    entry.get("requires_additional_learning", False),
                )
            ),
        })
    return result


def _get_assessment_mechanisms(
    db: Session,
    *,
    course_code: str,
    required_competency_codes: Iterable[str],
    scope: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return authorized assessment mechanisms that cover ALL required competencies."""
    required = {code.strip().upper() for code in required_competency_codes if code.strip()}
    result: list[dict[str, Any]] = []
    for entry in _setting_list(db, "competency_assessment_mechanisms"):
        if entry.get("active") is not True:
            continue
        if not _mechanism_has_criteria(entry):
            # A configured requirement plus a bare mechanism label is not an
            # available assessment pathway: authorized criteria are required.
            continue
        if not _scope_matches(entry, course_code=course_code, scope=scope):
            continue
        mechanism_codes = {
            code.upper() for code in _list_of_strings(entry.get("competency_codes"))
        }
        if not mechanism_codes:
            continue
        # Mechanism must cover ALL required competencies for this subject.
        # Partial coverage is reported but does not establish a whole-subject route.
        uncovered = required - mechanism_codes
        if uncovered:
            continue
        code = str(entry.get("code") or "").strip()
        title = str(entry.get("title") or "").strip()
        if not code or not title:
            continue
        result.append({
            "code": code,
            "title": title,
            "assessment_type": entry.get("assessment_type"),
            "rubric": entry.get("rubric"),
            "required_score": entry.get("required_score"),
            "criteria_present": True,
            "competency_codes": sorted(mechanism_codes & required),
        })
    return result


def _course_code_for_version(db: Session, course_version_id: int) -> Optional[str]:
    version = db.get(CourseVersion, course_version_id)
    if version is None:
        return None
    if version.course is not None and version.course.course_code:
        return version.course.course_code.strip()
    if version.curriculum_offering_id:
        from app.models import CurriculumCourse

        offering = db.get(CurriculumCourse, version.curriculum_offering_id)
        if offering is not None:
            return (offering.course_code or "").strip()
    return None


def build_pathway_recommendations(db: Session, case: StudentCase) -> dict[str, Any]:
    """Build the canonical registered-student pathway context."""
    from app.routers.eligibility import compute_eligibility, _source_rows

    eligibility = compute_eligibility(db, case, semantic=False)
    source_version, target_version, via = resolve_case_versions_detailed(db, case)
    completed_codes = {
        (row.get("code") or "").strip().upper()
        for row in _source_rows(db, case.id)
        if row.get("grade_tier") in (
            "verified_pass",
            "transcribed_pass",
            "preliminary_pass",
        )
    }
    return _build_pathway_context(
        db,
        subjects=eligibility.get("subjects") or [],
        policy_eligibility=eligibility,
        source_version=source_version,
        target_version=target_version,
        completed_codes=completed_codes,
        case_id=case.id,
        preference_note=getattr(case, "pathway_preference_note", None),
        institution=getattr(case, "target_institution", None),
        programme=getattr(case, "programme", None),
        audience="registered",
        resolved_via=via,
    )


def build_guest_pathway_recommendations(
    db: Session,
    *,
    subjects: list[dict[str, Any]],
    policy: dict[str, Any],
    source_version: CurriculumVersion,
    target_version: CurriculumVersion,
    completed_codes: Iterable[str],
) -> dict[str, Any]:
    """Build the same canonical pathway context from ephemeral guest inputs.

    No case or academic row is created. The caller supplies the existing
    guest assessment context (classification, policy, target course-version
    ids and preliminary pass codes).
    """
    return _build_pathway_context(
        db,
        subjects=subjects,
        policy_eligibility={"policy": policy},
        source_version=source_version,
        target_version=target_version,
        completed_codes=completed_codes,
        case_id=None,
        preference_note=None,
        institution=(
            target_version.programme.university.name
            if target_version.programme and target_version.programme.university
            else None
        ),
        programme=target_version.programme.name if target_version.programme else None,
        audience="guest",
        resolved_via="guest_ephemeral_context",
    )


def _build_pathway_context(
    db: Session,
    *,
    subjects: list[dict[str, Any]],
    policy_eligibility: dict[str, Any],
    source_version: Optional[CurriculumVersion],
    target_version: Optional[CurriculumVersion],
    completed_codes: Iterable[str],
    case_id: Optional[int],
    preference_note: Optional[str],
    institution: Optional[str],
    programme: Optional[str],
    audience: str,
    resolved_via: Any,
) -> dict[str, Any]:
    policy = _policy_state(policy_eligibility)
    completed = {str(code).strip().upper() for code in completed_codes if str(code).strip()}
    scope = target_scope(
        db,
        target_version_id=target_version.id if target_version else None,
        institution=institution,
        programme=programme,
    )

    graph: dict[str, Any] = {
        "edges": [],
        "nodes": [],
        "unresolved": [],
        "fingerprint": None,
        "duplicate_edges_removed": 0,
    }
    edges_by_source: dict[str, list[dict[str, Any]]] = {}
    if target_version is not None:
        graph = build_graph(db, curriculum_version_id=target_version.id)
        for edge in graph["edges"]:
            edges_by_source.setdefault(edge["source"], []).append(edge)
    node_by_id = {node["id"]: node for node in graph.get("nodes") or []}

    gap_rows = policy_eligibility.get("competency_gaps") or {}
    evolution_advisory = policy_eligibility.get("evolution_advisory") or {}
    evo_by_target: dict[str, Any] = {}
    if evolution_advisory.get("status") == "available":
        for pair in evolution_advisory.get("pairs") or []:
            if pair.get("target_code"):
                evo_by_target[pair["target_code"].strip().upper()] = pair.get("advisory")

    alternative_configs = _setting_list(db, "alternative_pathways")
    mechanism_configs = _setting_list(db, "competency_assessment_mechanisms")
    resource_cache: dict[tuple[str, ...], list[RecoveryResource]] = {}

    per_subject: list[dict[str, Any]] = []
    for subject in subjects:
        course_code = (subject.get("course_code") or "").strip()
        target_cv_id = subject.get("target_course_version_id")
        canonical_status = subject.get("canonical_status") or ""
        category = subject.get("category") or ""

        competency_edges: list[dict[str, Any]] = []
        prerequisite_edges: list[dict[str, Any]] = []
        unresolved_here: list[dict[str, Any]] = []
        if target_cv_id:
            node_key = f"course_version_row:{target_cv_id}"
            competency_edges = [
                edge
                for edge in edges_by_source.get(node_key, [])
                if edge["type"] == "course_requires_competency"
            ]
            prerequisite_edges = [
                edge
                for edge in edges_by_source.get(node_key, [])
                if edge["type"] == "prerequisite_course"
            ]
            unresolved_here = [
                row
                for row in graph.get("unresolved", [])
                if row.get("course_version_id") == target_cv_id
            ]

        production_requirements = [
            edge
            for edge in competency_edges
            if edge.get("authority") == "institution_confirmed"
            and edge.get("active", True)
        ]
        # Provisional/demo (non-confirmed authority) and inactive-confirmed
        # requirements are distinct states and must not be conflated.
        provisional_requirements = [
            edge
            for edge in competency_edges
            if edge.get("authority") != "institution_confirmed"
        ]
        inactive_requirements = [
            edge
            for edge in competency_edges
            if edge.get("authority") == "institution_confirmed"
            and not edge.get("active", True)
        ]
        required_competency_codes = sorted({
            str(node_by_id.get(edge.get("target"), {}).get("code") or "").strip().upper()
            for edge in production_requirements
            if node_by_id.get(edge.get("target"), {}).get("code")
        })

        prerequisite_codes = [
            str(edge.get("prerequisite_code") or "").strip().upper()
            for edge in prerequisite_edges
            if edge.get("prerequisite_code")
        ]
        prerequisite_satisfied: Optional[bool]
        if prerequisite_codes:
            prerequisite_satisfied = all(code in completed for code in prerequisite_codes)
        elif target_cv_id:
            version = db.get(CourseVersion, target_cv_id)
            status = (getattr(version, "prerequisite_status", None) or "unknown").strip().lower()
            if status == "confirmed_none":
                prerequisite_satisfied = True
            elif unresolved_here:
                prerequisite_satisfied = None
            else:
                prerequisite_satisfied = None
        else:
            prerequisite_satisfied = None

        prerequisite_dependencies: list[str] = []
        for edge in prerequisite_edges:
            target_node = str(edge.get("target") or "")
            if target_node.startswith("course_version_row:"):
                try:
                    dependency_id = int(target_node.rsplit(":", 1)[1])
                except (TypeError, ValueError):
                    continue
                dependency_code = _course_code_for_version(db, dependency_id)
                if dependency_code:
                    prerequisite_dependencies.append(dependency_code)

        cache_key = tuple(required_competency_codes)
        if cache_key not in resource_cache:
            resource_cache[cache_key] = applicable_resources(
                db,
                scope=scope,
                competency_codes_required=required_competency_codes,
            )
        matching_resources = resource_cache[cache_key]
        matching_resource_codes = sorted({
            resource.code
            for resource in matching_resources
            if any(
                code in required_competency_codes
                for code in resource_competency_codes(resource)
            )
        })
        has_resources = bool(matching_resource_codes)
        # Union of competencies actually covered by applicable resources.
        resource_covered_codes = {
            code.strip().upper()
            for resource in matching_resources
            for code in resource_competency_codes(resource)
            if code.strip()
        }

        assessment_mechanisms = _get_assessment_mechanisms(
            db,
            course_code=course_code,
            required_competency_codes=required_competency_codes,
            scope=scope,
        )
        applicable_alternatives = _get_alternative_pathways_config(
            db,
            course_code=course_code,
            scope=scope,
            required_competency_codes=required_competency_codes,
        )

        options: list[dict[str, Any]] = []

        def add_option(
            kind: str,
            feasibility: str,
            explanation: str,
            criteria: dict[str, Any],
            **extra: Any,
        ) -> None:
            options.append({
                "pathway": kind,
                "feasibility": feasibility,
                "explanation": explanation,
                "criteria": criteria,
                "requires_faculty_review": True,
                "confirmed": False,
                "mutually_exclusive_group": f"subject:{course_code}",
                **extra,
            })

        base_criteria: dict[str, Any] = {
            "policy_clear": 1 if policy["state"] == "clear" else 0,
            "credits_at_stake": float(subject.get("credits") or 0),
            "prerequisite_satisfied": (
                (1 if prerequisite_satisfied else 0)
                if prerequisite_satisfied is not None
                else None
            ),
            "competency_evidence_configured": 1 if production_requirements else 0,
            "recovery_resources_available": 1 if has_resources else 0,
            "learning_savings": 1,
        }
        pending_policy = policy["state"] != "clear"
        policy_suffix = (
            " Pending institutional policy confirmation."
            if pending_policy
            else ""
        )

        if policy["state"] == "blocked_policy":
            policy_reason = (
                "; ".join(policy["blocking_failures"][:3])
                or str(policy.get("overall_status") or "failed")
            )
            for kind in (
                "direct_reentry",
                "partial_bridge",
                "competency_assessment",
                "full_course_completion",
                "alternative_pathway",
            ):
                add_option(
                    kind,
                    "blocked_policy",
                    (
                        f"Blocked by institutional policy ({policy_reason}). "
                        "Similarity, equivalence or academic configuration cannot override policy."
                    ),
                    dict(base_criteria),
                )
        else:
            if (
                canonical_status == "matched_pass_pending_review"
                or category in ("direct_transfer", "potential_transfer")
            ):
                if prerequisite_satisfied is False:
                    feasibility = "blocked_missing_prerequisites"
                    explanation = (
                        f"Prior learning supports re-entry for {course_code}, but a documented "
                        "prerequisite is not evidenced as completed."
                    )
                elif prerequisite_satisfied is None:
                    feasibility = "potentially_feasible_pending_evidence"
                    explanation = (
                        f"Prior learning supports re-entry for {course_code}, but prerequisite "
                        "evidence is unresolved; faculty must confirm the dependency."
                    )
                else:
                    feasibility = (
                        "potentially_feasible_pending_evidence"
                        if pending_policy
                        else "academically_feasible"
                    )
                    explanation = (
                        f"Matched prior learning supports direct re-entry for {course_code} "
                        f"(classification {canonical_status or category}), subject to faculty review."
                        f"{policy_suffix}"
                    )
                add_option(
                    "direct_reentry",
                    feasibility,
                    explanation,
                    dict(base_criteria, learning_savings=1),
                )

            if canonical_status == "partial_coverage" or category == "partial_bridge":
                if prerequisite_satisfied is False:
                    feasibility = "blocked_missing_prerequisites"
                    explanation = (
                        f"Partial coverage for {course_code}, but a documented prerequisite "
                        "is not evidenced as completed."
                    )
                elif has_resources:
                    feasibility = "potentially_feasible_pending_evidence"
                    explanation = (
                        f"Partial coverage for {course_code}: specific additional learning can "
                        "be addressed through applicable configured recovery resources."
                        f"{policy_suffix}"
                    )
                elif production_requirements:
                    feasibility = "blocked_missing_competency_evidence"
                    explanation = (
                        f"Partial coverage for {course_code}, but no applicable production "
                        "recovery resource matches its required competencies."
                    )
                else:
                    feasibility = "unavailable_missing_configuration"
                    explanation = (
                        f"Partial coverage for {course_code}, but no production competency "
                        "requirements/resources are configured to scope bridge learning."
                    )
                add_option(
                    "partial_bridge",
                    feasibility,
                    explanation,
                    dict(base_criteria, learning_savings=0),
                )

            if not production_requirements:
                if provisional_requirements and inactive_requirements:
                    assessment_explanation = (
                        f"{course_code} has only provisional/demo and inactive confirmed competency "
                        "requirements; neither establishes a production assessment route."
                    )
                elif provisional_requirements:
                    assessment_explanation = (
                        f"{course_code} has only provisional/demo competency requirements; "
                        "they do not establish a production assessment route."
                    )
                elif inactive_requirements:
                    assessment_explanation = (
                        f"{course_code} has only inactive confirmed competency requirements; "
                        "they do not establish a production assessment route."
                    )
                else:
                    assessment_explanation = (
                        f"No production competency requirements are configured for {course_code}; "
                        "an assessment pathway cannot be scoped without authorized configuration."
                    )
                assessment_feasibility = "unavailable_missing_configuration"
                assessment_criteria = dict(base_criteria, learning_savings=0)
            elif not assessment_mechanisms:
                assessment_explanation = (
                    f"{course_code} has production competency requirement(s), but no authorized, "
                    "scope-applicable assessment mechanism is configured for the required competencies."
                )
                assessment_feasibility = "unavailable_missing_authorized_mechanism"
                assessment_criteria = dict(base_criteria, learning_savings=0)
            elif prerequisite_satisfied is False:
                assessment_explanation = (
                    f"{course_code} has an applicable assessment mechanism, but a documented "
                    "prerequisite is not evidenced as completed."
                )
                assessment_feasibility = "blocked_missing_prerequisites"
                assessment_criteria = dict(base_criteria, learning_savings=0)
            elif prerequisite_satisfied is None:
                assessment_explanation = (
                    f"{course_code} has an applicable assessment mechanism, but prerequisite "
                    "evidence is unresolved; faculty must confirm the dependency before "
                    "this route is viable."
                )
                assessment_feasibility = "review_required"
                assessment_criteria = dict(base_criteria, learning_savings=0)
            else:
                assessment_explanation = (
                    f"{course_code} has {len(production_requirements)} production competency "
                    f"requirement(s) and {len(assessment_mechanisms)} applicable authorized "
                    "assessment mechanism(s); competency must be evidenced and validated before "
                    f"recognition.{policy_suffix}"
                )
                assessment_feasibility = "potentially_feasible_pending_evidence"
                assessment_criteria = dict(base_criteria, learning_savings=0)
            add_option(
                "competency_assessment",
                assessment_feasibility,
                assessment_explanation,
                assessment_criteria,
                assessment_mechanisms=[
                    {
                        "code": mechanism["code"],
                        "title": mechanism["title"],
                        "assessment_type": mechanism["assessment_type"],
                        "rubric": mechanism["rubric"],
                        "required_score": mechanism["required_score"],
                        "criteria_present": mechanism["criteria_present"],
                        "competency_codes": mechanism["competency_codes"],
                    }
                    for mechanism in assessment_mechanisms
                ],
            )

            if (
                canonical_status
                in ("uncovered_target_requirement", "failed_grade", "low_equivalence_signal")
                or category in ("new_subject_needed", "not_equivalent")
            ):
                if prerequisite_satisfied is False:
                    fc_feasibility = "blocked_missing_prerequisites"
                    fc_explanation = (
                        f"No recognized prior-learning basis for {course_code}, "
                        "and a documented prerequisite is not evidenced as completed."
                    )
                elif prerequisite_satisfied is None:
                    fc_feasibility = "potentially_feasible_pending_evidence"
                    fc_explanation = (
                        f"No recognized prior-learning basis for {course_code}, "
                        "but prerequisite evidence is unresolved; faculty must confirm "
                        f"the dependency.{policy_suffix}"
                    )
                else:
                    fc_feasibility = (
                        "potentially_feasible_pending_evidence"
                        if pending_policy
                        else "academically_feasible"
                    )
                    fc_explanation = (
                        f"No recognized prior-learning basis for {course_code} "
                        f"({canonical_status or category}); full course completion is the "
                        f"supported route.{policy_suffix}"
                    )
                add_option(
                    "full_course_completion",
                    fc_feasibility,
                    fc_explanation,
                    dict(base_criteria, learning_savings=0),
                )

            if canonical_status == "insufficient_evidence" or category == "insufficient_evidence":
                add_option(
                    "further_review",
                    "review_required",
                    (
                        f"Evidence for {course_code} is insufficient ({canonical_status}); "
                        "faculty review and/or verified evidence is required before any pathway "
                        "can be scoped."
                    ),
                    dict(base_criteria, learning_savings=0),
                )

            if not applicable_alternatives:
                add_option(
                    "alternative_pathway",
                    "unavailable_missing_configuration",
                    (
                        "No active, scope-applicable institution-supported alternative pathway "
                        "is configured for this subject."
                    ),
                    dict(base_criteria, learning_savings=1),
                    alternatives=[],
                )
            else:
                recognized_evidence = (
                    canonical_status == "matched_pass_pending_review"
                    or category in ("direct_transfer", "potential_transfer", "partial_bridge")
                )
                # Whole-subject alternative basis: resources/mechanisms must
                # cover ALL required production competencies, not merely overlap.
                resources_cover_all = bool(required_competency_codes) and set(
                    required_competency_codes
                ).issubset(resource_covered_codes)
                competency_evidence = bool(production_requirements) and bool(
                    assessment_mechanisms or resources_cover_all
                )
                if not (recognized_evidence or competency_evidence):
                    alternative_feasibility = "unavailable_missing_configuration"
                    alternative_explanation = (
                        "An institution-supported alternative is authorized for this subject, but "
                        "no recognized prior-learning evidence or applicable competency "
                        "configuration currently establishes an academic basis for it."
                    )
                elif prerequisite_satisfied is False:
                    alternative_feasibility = "blocked_missing_prerequisites"
                    alternative_explanation = (
                        "An institution-supported alternative applies, but a documented target "
                        "prerequisite is not evidenced as completed."
                    )
                elif prerequisite_satisfied is None:
                    alternative_feasibility = "review_required"
                    alternative_explanation = (
                        "An institution-supported alternative applies, but prerequisite evidence "
                        "is unresolved; faculty must confirm the dependency before it is viable."
                    )
                else:
                    alternative_feasibility = "potentially_feasible_pending_evidence"
                    alternative_explanation = (
                        "An institution-supported alternative applies and has an academic basis "
                        "in the available evidence/configuration; faculty review and verified "
                        f"evidence are still required.{policy_suffix}"
                    )
                titles = "; ".join(item["title"] for item in applicable_alternatives)
                add_option(
                    "alternative_pathway",
                    alternative_feasibility,
                    f"{alternative_explanation} Configured option(s): {titles}.",
                    dict(
                        base_criteria,
                        learning_savings=(
                            0
                            if any(item["requires_additional_learning"] for item in applicable_alternatives)
                            else 1
                        ),
                    ),
                    alternatives=applicable_alternatives,
                )

        if not any(option["pathway"] == "further_review" for option in options):
            if (
                not production_requirements
                and canonical_status
                not in (
                    "matched_pass_pending_review",
                    "partial_coverage",
                    "uncovered_target_requirement",
                )
                and not any(
                    option["pathway"] in ("direct_reentry", "full_course_completion")
                    and option["feasibility"] not in NON_RANKING_FEASIBILITY
                    for option in options
                )
            ):
                add_option(
                    "further_review",
                    "review_required",
                    (
                        f"No academically scoped pathway is supported by current evidence for "
                        f"{course_code}; faculty review required."
                    ),
                    dict(base_criteria, learning_savings=0),
                )

        ranked: list[dict[str, Any]] = []
        for option in options:
            dominated_by = [
                other["pathway"]
                for other in options
                if other is not option and _rank_dominates(other, option)
            ]
            dominates = [
                other["pathway"]
                for other in options
                if other is not option and _rank_dominates(option, other)
            ]
            if option["feasibility"] in NON_RANKING_FEASIBILITY:
                rank_note = "not ranked — unavailable, blocked or unresolved academic state"
            elif dominated_by:
                rank_note = "dominated on available criteria"
            elif dominates:
                rank_note = "dominates other option(s) on available criteria"
            else:
                rank_note = (
                    "tied or incomparable on available criteria — no authorized weights to rank"
                )
            ranked.append({
                **option,
                "dominates": dominates,
                "dominated_by": dominated_by,
                "rank_note": rank_note,
            })

        per_subject.append({
            "course_code": course_code,
            "title": subject.get("title"),
            "credits": subject.get("credits"),
            "target_course_version_id": target_cv_id,
            "canonical_status": canonical_status,
            "category": category,
            "source_course_code": subject.get("source_course_code"),
            "shared_source_match": bool(subject.get("shared_source_match")),
            "shared_source_use_count": subject.get("shared_source_use_count"),
            "source_grade": subject.get("source_grade"),
            "eq5_status": subject.get("eq5_status"),
            "pathway_options": ranked,
            "prerequisite_satisfied": prerequisite_satisfied,
            "prerequisite_codes": prerequisite_codes,
            "prerequisite_dependencies": sorted(set(prerequisite_dependencies)),
            "unresolved": unresolved_here,
            "evolution_context": evo_by_target.get(course_code.upper()),
            "competency_requirements": [
                {
                    "requirement_id": edge.get("requirement_id"),
                    "authority": edge.get("authority"),
                    "review_status": edge.get("review_status"),
                    "required_level": edge.get("required_level"),
                    "active": bool(edge.get("active", True)),
                    "competency_code": node_by_id.get(edge.get("target"), {}).get("code"),
                }
                for edge in competency_edges
            ],
            "provisional_requirements": [
                {
                    "requirement_id": edge.get("requirement_id"),
                    "authority": edge.get("authority"),
                    "competency_code": node_by_id.get(edge.get("target"), {}).get("code"),
                }
                for edge in provisional_requirements
            ],
            "inactive_requirements": [
                {
                    "requirement_id": edge.get("requirement_id"),
                    "authority": edge.get("authority"),
                    "competency_code": node_by_id.get(edge.get("target"), {}).get("code"),
                }
                for edge in inactive_requirements
            ],
            "applicable_recovery_resources": matching_resource_codes,
            "applicable_assessment_mechanisms": [
                mechanism["code"] for mechanism in assessment_mechanisms
            ],
        })

    applicable_resource_fingerprint: list[dict[str, Any]] = []
    seen_resource_ids: set[int] = set()
    for resources in resource_cache.values():
        for resource in resources:
            if resource.id in seen_resource_ids:
                continue
            seen_resource_ids.add(resource.id)
            applicable_resource_fingerprint.append({
                "id": resource.id,
                "code": resource.code,
                "activity_type": resource.activity_type,
                "competency_codes": sorted(resource_competency_codes(resource)),
                "institution": resource.institution,
                "programme": resource.programme,
                "curriculum_version_id": resource.curriculum_version_id,
                "authority_class": resource.authority_class,
                "is_active": resource.is_active,
                "is_illustrative_demo": resource.is_illustrative_demo,
            })

    fingerprint = _hash_json({
        "case_id": case_id,
        "audience": audience,
        "source_version_id": source_version.id if source_version else None,
        "target_version_id": target_version.id if target_version else None,
        "policy_version": policy["policy_version"],
        "policy_state": policy["state"],
        "policy_blocking_failures": policy.get("blocking_failures"),
        "policy_overall_status": policy.get("overall_status"),
        "analysis": policy_eligibility.get("analysis_summary") or {},
        "competency_gaps_summary": gap_rows,
        "graph_unresolved": graph.get("unresolved") or [],
        "completed_codes": sorted(completed),
        "preference_note": (preference_note or "").strip(),
        "scope": {
            "institution": institution,
            "programme": programme,
            "target_version_id": target_version.id if target_version else None,
        },
        "subjects": [
            [
                subject.get("course_code"),
                subject.get("title"),
                subject.get("credits"),
                subject.get("canonical_status"),
                subject.get("category"),
                subject.get("eq5_status"),
                subject.get("source_grade"),
                subject.get("source_course_code"),
                subject.get("shared_source_match"),
                subject.get("shared_source_use_count"),
                subject.get("evolution_context"),
                subject.get("unresolved"),
                subject.get("target_course_version_id"),
                subject.get("prerequisite_satisfied"),
                subject.get("prerequisite_codes"),
                subject.get("prerequisite_dependencies"),
                [
                    (requirement.get("requirement_id"), requirement.get("authority"),
                     requirement.get("required_level"), requirement.get("review_status"))
                    for requirement in subject.get("competency_requirements") or []
                ],
            ]
            for subject in per_subject
        ],
        "graph_fingerprint": graph.get("fingerprint"),
        "alternative_pathways": alternative_configs,
        "assessment_mechanisms": mechanism_configs,
        "recovery_resources": sorted(
            applicable_resource_fingerprint,
            key=lambda row: (str(row.get("code")), int(row.get("id") or 0)),
        ),
    })

    counts: dict[str, int] = {}
    for subject in per_subject:
        for option in subject["pathway_options"]:
            counts[option["feasibility"]] = counts.get(option["feasibility"], 0) + 1

    case_coherence = _build_case_pathway(per_subject)
    analysis_summary = policy_eligibility.get("analysis_summary")
    return {
        "case_id": case_id,
        "audience": audience,
        "status": (
            "analysis_backed"
            if audience == "registered" and (analysis_summary or {}).get("available")
            else "preliminary"
        ),
        "confirmed": False,
        "requires_faculty_review": True,
        "policy": policy,
        "versions": {
            "source_version_id": source_version.id if source_version else None,
            "target_version_id": target_version.id if target_version else None,
            "resolved_via": resolved_via,
        },
        "analysis_summary": analysis_summary,
        "competency_gaps_summary": gap_rows,
        "graph_fingerprint": graph.get("fingerprint"),
        "option_counts_by_feasibility": counts,
        "subjects": per_subject,
        "case_pathway": case_coherence,
        "ranking_method": {
            "method": "criteria_dominance",
            "provenance": (
                "No authorized institutional ranking weights are configured; dominance over "
                "transparent criteria only. Unknown is not zero, unavailable/blocked/unresolved "
                "options are not ranked, and ties/incomparable options are reported."
            ),
            "criteria": list(RANKING_CRITERIA),
        },
        "fingerprint": fingerprint,
    }


def _build_case_pathway(per_subject: list[dict[str, Any]]) -> dict[str, Any]:
    """Synthesize coherent, bounded candidate pathways from subject options."""
    feasibility_counts: dict[str, int] = {}
    for subject in per_subject:
        for option in subject.get("pathway_options", []):
            feasibility_counts[option["feasibility"]] = (
                feasibility_counts.get(option["feasibility"], 0) + 1
            )

    shared_conflicts = [
        subject["course_code"]
        for subject in per_subject
        if subject.get("shared_source_match")
        and subject.get("category") in ("direct_transfer", "potential_transfer")
    ]

    candidate_pathways, incomplete_subjects, generation_truncated = (
        _generate_candidate_pathways(per_subject)
    )
    viable_pathways = _filter_viable_pathways(candidate_pathways, per_subject)

    subject_by_code = {
        str(subject.get("course_code") or "").strip(): subject for subject in per_subject
    }
    incomplete_reasons = {
        str(subject.get("course_code") or "").strip(): [
            f"{option.get('pathway')}: {option.get('feasibility')}"
            for option in subject.get("pathway_options", [])
        ]
        for subject in per_subject
        if str(subject.get("course_code") or "").strip() in set(incomplete_subjects)
    }

    pathway_learning: list[dict[str, Any]] = []
    for index, candidate in enumerate(viable_pathways):
        selected = candidate.get("selected_options", {})
        additional_learning_raw = sum(
            max(0, 1 - float(option.get("criteria", {}).get("learning_savings", 0)))
            for option in selected.values()
        )
        additional_learning = (
            int(additional_learning_raw)
            if additional_learning_raw.is_integer()
            else additional_learning_raw
        )
        conditional_reasons: list[str] = []

        # Shared-source conflicts inside THIS candidate: one source matched to
        # several selected subjects. Credits are pending faculty allocation,
        # never silently summed as independently earned.
        candidate_shared_conflicts = [
            code
            for code, option in selected.items()
            if subject_by_code.get(code, {}).get("shared_source_match")
            and option.get("pathway") == "direct_reentry"
        ]
        shared_pending_credits = round(
            sum(
                float(subject_by_code.get(code, {}).get("credits") or 0)
                for code in candidate_shared_conflicts
            ),
            2,
        )
        if candidate_shared_conflicts:
            conditional_reasons.append(
                "shared-source credit conflict unresolved for "
                + ", ".join(sorted(candidate_shared_conflicts))
                + "; source credits are pending faculty allocation and are not "
                "counted as independently earned for each subject"
            )

        # Prerequisite dependencies preserved with their actual status:
        # completed prior learning, present in-pathway (conditional), or missing.
        prerequisite_dependencies_preserved: list[dict[str, Any]] = []
        for course_code, option in selected.items():
            subject = subject_by_code.get(course_code, {})
            for dependency in subject.get("prerequisite_dependencies") or []:
                if dependency in selected:
                    dep_option = selected[dependency]
                    prerequisite_dependencies_preserved.append({
                        "course_code": course_code,
                        "dependency_code": dependency,
                        "status": "in_pathway_unconfirmed",
                        "dependency_selected_pathway": dep_option.get("pathway"),
                        "dependency_selected_feasibility": dep_option.get("feasibility"),
                    })
                elif subject.get("prerequisite_satisfied"):
                    prerequisite_dependencies_preserved.append({
                        "course_code": course_code,
                        "dependency_code": dependency,
                        "status": "completed_prior_learning",
                    })
                else:
                    prerequisite_dependencies_preserved.append({
                        "course_code": course_code,
                        "dependency_code": dependency,
                        "status": "unresolved",
                    })
            feasibility = option.get("feasibility") or ""
            if feasibility.startswith("potentially_feasible") or feasibility == "review_required":
                conditional_reasons.append(f"{course_code}: pending faculty/evidence review")
            if option.get("criteria", {}).get("prerequisite_satisfied") is None:
                conditional_reasons.append(f"{course_code}: prerequisite evidence unresolved")
            if option.get("conditional_prerequisite_dependency"):
                conditional_reasons.append(
                    f"{course_code}: prerequisite dependency is satisfied only within this "
                    "candidate pathway; sequencing/completion is not confirmed and "
                    "requires faculty confirmation"
                )
        for entry in prerequisite_dependencies_preserved:
            if entry["status"] == "in_pathway_unconfirmed":
                conditional_reasons.append(
                    f"{entry['course_code']}: depends on {entry['dependency_code']} "
                    "in the same pathway (in-pathway, not yet completed)"
                )
            elif entry["status"] == "unresolved":
                conditional_reasons.append(
                    f"{entry['course_code']}: prerequisite {entry['dependency_code']} unresolved"
                )

        # Phase 7 contract fields (see docs/PHASE6_PATHWAY_INTEGRATION_CONTRACT.md).
        # Interventions derive ONLY from this candidate's selected options —
        # unselected alternatives never become recovery obligations.
        potential_interventions: list[dict[str, Any]] = []
        confirmed_requirements: list[dict[str, Any]] = []
        missing_evidence: list[dict[str, Any]] = []
        for course_code, option in selected.items():
            subject = subject_by_code.get(course_code, {})
            kind = option.get("pathway")
            if kind == "partial_bridge":
                for code in subject.get("applicable_recovery_resources") or []:
                    potential_interventions.append({
                        "course_code": course_code,
                        "kind": "recovery_resource",
                        "code": code,
                        "status": "potential",
                    })
            elif kind == "competency_assessment":
                for mechanism in option.get("assessment_mechanisms") or []:
                    potential_interventions.append({
                        "course_code": course_code,
                        "kind": "assessment_mechanism",
                        "code": mechanism.get("code"),
                        "status": "potential",
                    })
            elif kind == "alternative_pathway":
                for alt in option.get("alternatives") or []:
                    potential_interventions.append({
                        "course_code": course_code,
                        "kind": "alternative_configuration",
                        "code": alt.get("code"),
                        "status": "potential",
                    })
            for requirement in subject.get("competency_requirements") or []:
                if (
                    requirement.get("authority") == "institution_confirmed"
                    and requirement.get("active", True)
                ):
                    confirmed_requirements.append({
                        "course_code": course_code,
                        "competency_code": requirement.get("competency_code"),
                        "requirement_id": requirement.get("requirement_id"),
                        "status": "confirmed_requirement",
                    })
            for unresolved in subject.get("unresolved") or []:
                missing_evidence.append({
                    "course_code": course_code,
                    "kind": unresolved.get("kind"),
                    "reason": unresolved.get("reason"),
                    "status": "unresolved",
                })
        deduped_interventions = {
            (item["course_code"], item["kind"], item["code"]): item
            for item in potential_interventions
        }

        pathway_learning.append({
            "pathway_id": f"candidate-{index + 1}",
            # No faculty selection exists at synthesis time; Phase 7 owns
            # adjudication. Every candidate starts explicitly unselected.
            "selection_status": "candidate_unselected",
            "selected_options": selected,
            "additional_learning": additional_learning,
            "feasible_subjects": sorted(selected),
            "conditional": bool(conditional_reasons),
            "conditional_reasons": sorted(set(conditional_reasons)),
            "shared_source_conflicts": sorted(candidate_shared_conflicts),
            "shared_source_pending_credits": shared_pending_credits,
            "prerequisite_dependencies_preserved": prerequisite_dependencies_preserved,
            "potential_recovery_interventions": sorted(
                deduped_interventions.values(),
                key=lambda row: (str(row["course_code"]), str(row["kind"]), str(row["code"])),
            ),
            "confirmed_recovery_requirements": confirmed_requirements,
            "missing_or_unresolved_evidence": missing_evidence,
        })

    return {
        "feasibility_distribution": feasibility_counts,
        "shared_source_conflicts": sorted(set(shared_conflicts)),
        "candidate_pathways": pathway_learning,
        "incomplete_subjects": incomplete_subjects,
        "incomplete_subject_reasons": incomplete_reasons,
        "candidate_limit": MAX_CANDIDATE_PATHWAYS,
        "candidate_generation_truncated": generation_truncated,
        "prerequisite_ordering_notes": (
            "Candidate options preserve each target course's documented prerequisite codes. "
            "A dependency fulfilled only by another candidate remains conditional and must be "
            "sequenced by faculty."
        ),
        "notes": [
            "This synthesis does not override individual subject feasibility.",
            "Exactly one mutually exclusive option is selected per subject.",
            "Alternative pathways are never summed with another option for the same subject.",
            "Shared-source conflicts must be resolved by faculty before credits are allocated.",
            "Candidate pathways are advisory combinations — faculty must validate each.",
            "Candidate generation is bounded; when truncated, retention follows the "
            "documented feasibility order and not all combinations are enumerated.",
        ],
    }


def _candidate_option_sort_key(option: dict[str, Any]) -> tuple[int, str]:
    order = {
        "academically_feasible": 0,
        "potentially_feasible_pending_evidence": 1,
        "blocked_missing_competency_evidence": 2,
        "blocked_missing_prerequisites": 3,
    }
    return order.get(option.get("feasibility") or "", 99), str(option.get("pathway") or "")


def _generate_candidate_pathways(
    per_subject: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str], bool]:
    """Generate bounded, complete candidates with one option per subject.

    The candidate set is built for all subjects, then limited to
    MAX_CANDIDATE_PATHWAYS. Subjects are processed in order of fewest options
    to maximize early bounding. If any subject has zero eligible options,
    candidate synthesis stops and the subject is reported as incomplete.

    A subject whose only options are blocked solely by prerequisites that are
    themselves subjects in this case may enter candidates as a *conditional*
    option (``conditional_prerequisite_dependency``): the dependency is
    preserved and labelled, never asserted as completed or sequenced.

    Returns ``(candidates, incomplete_subjects, truncated)`` where
    ``truncated`` discloses that bounded retention dropped combinations.
    """
    all_codes = {
        str(subject.get("course_code") or "").strip() for subject in per_subject
    }
    eligible: dict[str, list[dict[str, Any]]] = {}
    incomplete_subjects: list[str] = []
    for subject in per_subject:
        code = str(subject.get("course_code") or "").strip()
        options = [
            option
            for option in subject.get("pathway_options", [])
            if option.get("feasibility") not in NON_RANKING_FEASIBILITY
            and option.get("feasibility") != "review_required"
        ]
        if not options:
            prerequisite_codes = {
                str(value).strip().upper()
                for value in subject.get("prerequisite_codes") or []
            }
            case_codes_upper = {value.upper() for value in all_codes}
            if prerequisite_codes and prerequisite_codes.issubset(case_codes_upper):
                options = [
                    {
                        **option,
                        "conditional_prerequisite_dependency": True,
                        "conditional_prerequisite_codes": sorted(prerequisite_codes),
                    }
                    for option in subject.get("pathway_options", [])
                    if option.get("feasibility") == "blocked_missing_prerequisites"
                ]
        options.sort(key=_candidate_option_sort_key)
        if options:
            eligible[code] = options
        else:
            incomplete_subjects.append(code)

    if not eligible or incomplete_subjects:
        return [], sorted(incomplete_subjects), False

    # Exact combination count when computable without enumeration blow-up.
    total_combinations = 1
    for options in eligible.values():
        total_combinations *= len(options)
        if total_combinations > MAX_CANDIDATE_PATHWAYS:
            break
    truncated = total_combinations > MAX_CANDIDATE_PATHWAYS

    subject_codes = sorted(eligible, key=lambda code: (len(eligible[code]), code))
    candidates: list[dict[str, Any]] = [{}]
    for code in subject_codes:
        next_candidates: list[dict[str, Any]] = []
        for candidate in candidates:
            for option in eligible[code]:
                proposed = {**candidate, code: option}
                if _compatible_options(proposed):
                    next_candidates.append(proposed)
        # Prune to the bound while preserving diversity (first options per subject)
        if len(next_candidates) > MAX_CANDIDATE_PATHWAYS:
            truncated = True
            next_candidates = next_candidates[:MAX_CANDIDATE_PATHWAYS]
        candidates = next_candidates

    return [
        {"selected_options": candidate}
        for candidate in candidates[:MAX_CANDIDATE_PATHWAYS]
    ], [], truncated


def _compatible_options(selected: dict[str, dict[str, Any]]) -> bool:
    """Enforce mutually exclusive option groups inside a candidate."""
    groups: set[str] = set()
    for option in selected.values():
        group = option.get("mutually_exclusive_group")
        if not group:
            continue
        if group in groups:
            return False
        groups.add(group)
    return True


def _filter_viable_pathways(
    candidates: list[dict[str, Any]],
    per_subject: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep candidates whose documented target dependencies remain represented."""
    subject_codes = {
        str(subject.get("course_code") or "").strip()
        for subject in per_subject
    }
    viable: list[dict[str, Any]] = []
    for candidate in candidates:
        selected = candidate.get("selected_options", {})
        missing_dependency = False
        for subject in per_subject:
            selected_option = selected.get(str(subject.get("course_code") or "").strip())
            if selected_option is None:
                missing_dependency = True
                break
            for dependency in subject.get("prerequisite_dependencies") or []:
                if dependency in subject_codes and dependency not in selected:
                    missing_dependency = True
                    break
            if missing_dependency:
                break
        if not missing_dependency:
            viable.append(candidate)
    return viable
