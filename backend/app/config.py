"""Application configuration and default (illustrative, unvalidated) settings."""
from __future__ import annotations

import json
from typing import Any

DEFAULT_SETTINGS: dict[str, Any] = {
    "equivalence_weights": {
        "w_s": 0.3,
        "w_lo": 0.3,
        "w_c": 0.1,
        "w_w": 0.1,
        "w_p": 0.2,
    },
    "equivalence_mode": "strict",  # strict | partial
    "decision_bands": {
        "equivalent_threshold": 0.80,
        "partial_threshold": 0.55,
        "unvalidated": True,
    },
    "coverage_threshold": 0.75,
    "partial_policy": "treat_as_not_covered",  # treat_as_not_covered | treat_as_covered | require_review
    "evaluation_thresholds": {
        "equivalent_threshold": 0.80,
        "not_equivalent_threshold": 0.55,
    },
    "semantic_model_name": "all-MiniLM-L6-v2",
    "proficiency_scale_max": 4,
    # Candidate-generation thresholds (candidate != equivalence).
    "pairing_thresholds": {
        "strong": 0.90,
        "partial": 0.65,
    },
    # Explicitly established unified tracks (configuration, not code): a
    # detected university+title matching an entry resolves to that track
    # programme instead of a fresh slug programme. The production default
    # is EMPTY — no institution-specific track is baked into the product.
    # Administrators configure tracks explicitly (Settings) or select an
    # existing programme at import time.
    "unified_tracks": [],
    # Authorized alternative pathway configurations (Phase 6). Empty by
    # default: no institution-supported alternative is presumed available.
    # Optional scope fields restrict an entry to curriculum version ids,
    # institutions, programmes or course codes; omitted scope means general.
    # "alternative_pathways": [
    #     {"code": "SUMMER_INTENSIVE", "title": "Summer Intensive Bridge",
    #      "description": "Approved 8-week summer program for credit gaps",
    #      "required_additional_learning": true,
    #      "applicable_course_codes": ["CS101"],
    #      "applicable_curriculum_version_ids": [1],
    #      "applicable_institutions": ["Example University"],
    #      "applicable_programmes": ["B.Tech Computer Science"],
    #      "active": true}
    # ],
    "alternative_pathways": [],
    # Authorized competency-assessment mechanisms (Phase 6). A requirement
    # alone never establishes an assessment route: an active mechanism must
    # cover the required competency and match the target scope.
    "competency_assessment_mechanisms": [],
    # Authorized shared-source credit allocation rules (Phase 8/9). Empty by
    # default: splitting one source course across multiple targets is then
    # unauthorized and publication fails closed. Entries need code, title
    # and an explicit active flag; optional applicability scope fields
    # (institutions/programmes/curriculum versions) restrict where a rule
    # applies. No default rule is presumed.
    "shared_source_allocation_rules": [],
    # Exploratory syllabus token-overlap gates (NOT Equation 3).
    "content_token_thresholds": {
        "potential_min": 0.60,
        "partial_min": 0.35,
    },
    # Institutional grading scale: established ONLY by authorized admin
    # configuration (established=true + points + fail_grades). The default
    # below establishes nothing — SGPA stays explicitly unavailable.
    "grading_scale": {
        "established": False,
    },
    # Conservative matching gates. A candidate needs EVIDENCE, not just a
    # component-type match or a weak sentence-transformer score.
    "matching_thresholds": {
        # minimum semantic score when real course text (description / syllabus /
        # objectives) is available on at least one side
        "content_semantic_min": 0.85,
        # minimum semantic score for a "needs more data" (title-only) hypothesis
        "needs_data_semantic_min": 0.75,
        # minimum number of shared distinctive subject terms for a direct candidate
        "min_subject_terms_direct": 1,
        # minimum number of shared distinctive subject terms for a needs-data hypothesis
        "min_subject_terms_needs_data": 2,
    },
}

SETTINGS_NOTES = {
    "equivalence_weights": "Unvalidated prototype defaults; calibrate on development/validation data only.",
    "decision_bands": "Illustrative bands — not official credit-transfer thresholds.",
    "coverage_threshold": "Illustrative auto-resolution threshold for Equation 3 binary indicator.",
    "partial_policy": "Documented extension mapping partial support into the binary coverage indicator.",
    "pairing_thresholds": (
        "Prototype candidate-generation thresholds (NOT empirically validated). "
        "They only decide whether a candidate pair is generated; they never "
        "establish equivalence."
    ),
    "matching_thresholds": (
        "Conservative matching gates (prototype defaults, NOT empirically "
        "validated). Title-only similarity never creates a candidate: without "
        "course text or outcome evidence a pair is marked 'needs more data'."
    ),
    "alternative_pathways": (
        "Institution-authorized alternative routes. Empty means no alternative "
        "pathway is available; every configured scope is checked before use."
    ),
    "competency_assessment_mechanisms": (
        "Institution-authorized assessment routes by competency and scope. "
        "Empty means competency assessment is unavailable, even when a "
        "competency requirement exists."
    ),
    "shared_source_allocation_rules": (
        "Institution-authorized rules permitting one source course's credits "
        "to be split across multiple targets. Empty means split allocation "
        "is unauthorized and stays an unresolved blocker."
    ),
}


def settings_as_json() -> str:
    return json.dumps(DEFAULT_SETTINGS)
