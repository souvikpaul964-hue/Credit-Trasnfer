"""Settings API — read/overwrite illustrative runtime configuration.

Settings are stored as `Setting` rows and merged over `DEFAULT_SETTINGS`.
Only whitelisted keys are writable; values are validated before storage.
All defaults are illustrative and unvalidated.
"""
from __future__ import annotations

from app import auth as auth_lib
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import DEFAULT_SETTINGS, SETTINGS_NOTES
from app.database import get_db
from app.models import Setting, SettingRevision, User

router = APIRouter(tags=["settings"], dependencies=[Depends(auth_lib.get_current_user), Depends(auth_lib.require_admin)])

EDITABLE_KEYS = {
    "equivalence_weights",
    "equivalence_mode",
    "decision_bands",
    "coverage_threshold",
    "partial_policy",
    "evaluation_thresholds",
    "pairing_thresholds",
    "matching_thresholds",
    "content_token_thresholds",
    "proficiency_scale_max",
    "grading_scale",
    "unified_tracks",
    "alternative_pathways",
    "competency_assessment_mechanisms",
    "shared_source_allocation_rules",
}


class SettingOut(BaseModel):
    key: str
    value: Any
    description: str | None = None
    is_illustrative_default: bool = True
    source: str = "default"  # default | stored


class SettingUpdateIn(BaseModel):
    value: Any


def _validate_scope_lists(entry: dict[str, Any]) -> None:
    """Validate optional applicability scopes shared by pathway settings."""
    for key in (
        "applicable_course_codes",
        "applicable_institutions",
        "applicable_programmes",
        "competency_codes",
    ):
        if key not in entry:
            continue
        values = entry[key]
        if not isinstance(values, list) or not all(
            isinstance(value, str) and value.strip() for value in values
        ):
            raise ValueError(f"{key} must be a list of non-empty strings")
    if "applicable_curriculum_version_ids" in entry:
        values = entry["applicable_curriculum_version_ids"]
        if not isinstance(values, list) or not all(
            isinstance(value, int) and not isinstance(value, bool) and value > 0
            for value in values
        ):
            raise ValueError(
                "applicable_curriculum_version_ids must be a list of positive integers"
            )


def _validate_pathway_config_entry(entry: Any, *, mechanism: bool) -> None:
    if not isinstance(entry, dict):
        raise ValueError("each pathway configuration entry must be an object")
    for key in ("code", "title"):
        value = entry.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"pathway configuration requires a non-empty {key}")
    if "description" in entry and not isinstance(entry["description"], str):
        raise ValueError("pathway description must be a string")
    # `active` must be explicit: an omitted flag must never silently mean live.
    if not isinstance(entry.get("active"), bool):
        raise ValueError("pathway configuration requires an explicit boolean active")
    _validate_scope_lists(entry)
    if mechanism:
        assessment_type = entry.get("assessment_type")
        if assessment_type not in ("theoretical", "practical"):
            raise ValueError(
                "assessment mechanism assessment_type must be 'theoretical' or 'practical'"
            )
        if not entry.get("competency_codes"):
            raise ValueError("assessment mechanism requires competency_codes")
        if "rubric" in entry and entry["rubric"] is not None and not isinstance(entry["rubric"], str):
            raise ValueError("assessment mechanism rubric must be a string")
        if "required_score" in entry and entry["required_score"] is not None:
            score = entry["required_score"]
            if isinstance(score, bool) or not isinstance(score, (int, float)) or score < 0:
                raise ValueError("assessment mechanism required_score must be >= 0")
        # Authorized assessment criteria are mandatory: a rubric, a required
        # score, or a named criteria field must be present and non-empty.
        has_criteria = False
        rubric = entry.get("rubric")
        if isinstance(rubric, str) and rubric.strip():
            has_criteria = True
        if entry.get("required_score") is not None:
            has_criteria = True
        for criteria_key in ("criteria", "pass_criteria", "assessment_criteria"):
            value = entry.get(criteria_key)
            if isinstance(value, str) and value.strip():
                has_criteria = True
            elif isinstance(value, (list, dict)) and value:
                has_criteria = True
            elif value is not None and not isinstance(value, (str, list, dict)):
                raise ValueError(f"assessment mechanism {criteria_key} must be a string, list or object")
        if not has_criteria:
            raise ValueError(
                "assessment mechanism requires authorized criteria "
                "(non-empty rubric, required_score, or criteria field)"
            )
    elif "required_additional_learning" in entry and not isinstance(
        entry["required_additional_learning"], bool
    ):
        raise ValueError("required_additional_learning must be a boolean")


def _validate(key: str, value: Any) -> None:
    import math

    def _num(x: Any) -> float:
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise ValueError("must be a number")
        fv = float(x)
        if not math.isfinite(fv):
            raise ValueError("must be a finite number")
        return fv

    if key == "equivalence_weights":
        if not isinstance(value, dict) or not value:
            raise ValueError("weights must be a non-empty object")
        total = 0.0
        for k, v in value.items():
            n = _num(v)
            if n < 0:
                raise ValueError(f"weight {k} must be >= 0")
            total += n
        if total <= 0:
            raise ValueError("weights must sum to a positive value")
    elif key == "equivalence_mode":
        if value not in ("strict", "partial"):
            raise ValueError("must be 'strict' or 'partial'")
    elif key == "partial_policy":
        if value not in ("treat_as_not_covered", "treat_as_covered", "require_review"):
            raise ValueError("unrecognised partial_policy")
    elif key == "coverage_threshold":
        n = _num(value)
        if not 0 <= n <= 1:
            raise ValueError("coverage_threshold must be in [0, 1]")
    elif key == "decision_bands":
        if not isinstance(value, dict):
            raise ValueError("decision_bands must be an object")
        eq = _num(value.get("equivalent_threshold"))
        pt = _num(value.get("partial_threshold"))
        if not (0 <= pt <= 1 and 0 <= eq <= 1):
            raise ValueError("bands must be in [0, 1]")
        if eq <= pt:
            raise ValueError(
                "equivalent_threshold must be strictly greater than "
                "partial_threshold (overlapping/equal bands are rejected)"
            )
    elif key == "evaluation_thresholds":
        if not isinstance(value, dict):
            raise ValueError("evaluation_thresholds must be an object")
        eq = _num(value.get("equivalent_threshold"))
        ne = _num(value.get("not_equivalent_threshold"))
        if not (0 <= ne <= 1 and 0 <= eq <= 1):
            raise ValueError("thresholds must be in [0, 1]")
        if eq <= ne:
            raise ValueError(
                "equivalent_threshold must be strictly greater than "
                "not_equivalent_threshold (overlapping/equal bands are rejected)"
            )
    elif key == "pairing_thresholds":
        if not isinstance(value, dict):
            raise ValueError("pairing_thresholds must be an object")
        strong = _num(value.get("strong"))
        partial = _num(value.get("partial"))
        if not (0 <= partial <= 1 and 0 <= strong <= 1):
            raise ValueError("pairing thresholds must be in [0, 1]")
        if strong <= partial:
            raise ValueError(
                "pairing strong threshold must be strictly greater than partial"
            )
    elif key == "matching_thresholds":
        if not isinstance(value, dict):
            raise ValueError("matching_thresholds must be an object")
        for k in (
            "content_semantic_min",
            "needs_data_semantic_min",
        ):
            v = _num(value.get(k))
            if not (0 <= v <= 1):
                raise ValueError(f"matching threshold {k} must be in [0, 1]")
        for k in ("min_subject_terms_direct", "min_subject_terms_needs_data"):
            v = _num(value.get(k))
            if v < 0 or v != int(v):
                raise ValueError(f"matching threshold {k} must be a non-negative integer")
        if _num(value.get("min_subject_terms_needs_data")) < _num(
            value.get("min_subject_terms_direct")
        ):
            raise ValueError(
                "min_subject_terms_needs_data must be >= min_subject_terms_direct"
            )
    elif key == "content_token_thresholds":
        if not isinstance(value, dict):
            raise ValueError("content_token_thresholds must be an object")
        potential = _num(value.get("potential_min"))
        partial = _num(value.get("partial_min"))
        if not (0 <= partial <= 1 and 0 <= potential <= 1):
            raise ValueError("content token thresholds must be in [0, 1]")
        if potential <= partial:
            raise ValueError("potential_min must be > partial_min")
    elif key == "unified_tracks":
        if not isinstance(value, list):
            raise ValueError("unified_tracks must be a list")
        for entry in value:
            if not isinstance(entry, dict):
                raise ValueError("each unified track must be an object")
            for req in ("track_code", "name", "university_contains", "title_contains_any"):
                if req not in entry:
                    raise ValueError(f"unified track entry missing '{req}'")
            if not isinstance(entry["track_code"], str) or not entry["track_code"].strip():
                raise ValueError("unified track_code must be a non-empty string")
            if not isinstance(entry["name"], str) or not entry["name"].strip():
                raise ValueError("unified track name must be a non-empty string")
            if not isinstance(entry["university_contains"], str):
                raise ValueError("unified university_contains must be a string")
            if not isinstance(entry["title_contains_any"], list) or not all(
                isinstance(s, str) for s in entry["title_contains_any"]
            ):
                raise ValueError("unified title_contains_any must be a list of strings")
    elif key == "proficiency_scale_max":
        n = _num(value)
        if n <= 0:
            raise ValueError("proficiency_scale_max must be > 0")
    elif key == "grading_scale":
        if not isinstance(value, dict):
            raise ValueError("grading_scale must be an object")
        established = value.get("established", False)
        if not isinstance(established, bool):
            raise ValueError("grading_scale.established must be a boolean")
        if established:
            points = value.get("points")
            if not isinstance(points, dict) or not points:
                raise ValueError(
                    "established grading scale requires a non-empty points map"
                )
            for letter, pts in points.items():
                if not isinstance(letter, str) or not letter.strip():
                    raise ValueError("grading scale letters must be non-empty strings")
                n = _num(pts)
                if not (0 <= n <= 20):
                    raise ValueError("grading scale points must be in [0, 20]")
            fail = value.get("fail_grades")
            if fail is not None and (
                not isinstance(fail, list)
                or not all(isinstance(g, str) for g in fail)
            ):
                raise ValueError("grading_scale.fail_grades must be a list of strings")
    elif key == "alternative_pathways":
        if not isinstance(value, list):
            raise ValueError("alternative_pathways must be a list")
        seen_codes: set[str] = set()
        for entry in value:
            _validate_pathway_config_entry(entry, mechanism=False)
            code = entry["code"].strip()
            if code in seen_codes:
                raise ValueError(f"duplicate alternative pathway code: {code}")
            seen_codes.add(code)
    elif key == "competency_assessment_mechanisms":
        if not isinstance(value, list):
            raise ValueError("competency_assessment_mechanisms must be a list")
        seen_codes: set[str] = set()
        for entry in value:
            _validate_pathway_config_entry(entry, mechanism=True)
            code = entry["code"].strip()
            if code in seen_codes:
                raise ValueError(f"duplicate assessment mechanism code: {code}")
            seen_codes.add(code)
    elif key == "shared_source_allocation_rules":
        if not isinstance(value, list):
            raise ValueError("shared_source_allocation_rules must be a list")
        seen_codes = set()
        for entry in value:
            _validate_pathway_config_entry(entry, mechanism=False)
            if "justification_required" in entry and not isinstance(
                entry["justification_required"], bool
            ):
                raise ValueError("justification_required must be a boolean")
            code = entry["code"].strip()
            if code in seen_codes:
                raise ValueError(f"duplicate allocation rule code: {code}")
            seen_codes.add(code)


@router.get("", response_model=list[SettingOut])
def list_settings(db: Session = Depends(get_db)):
    stored = {r.key: r for r in db.query(Setting).all()}
    out = []
    for key, default in DEFAULT_SETTINGS.items():
        row = stored.get(key)
        value = default
        source = "default"
        illustrative = True
        if row is not None:
            try:
                parsed = json.loads(row.value_json)
            except json.JSONDecodeError:
                parsed = None
            if parsed is not None:
                value = parsed
                source = "stored"
                illustrative = row.is_illustrative_default
        out.append(
            SettingOut(
                key=key,
                value=value,
                description=SETTINGS_NOTES.get(key, "Illustrative unvalidated prototype default."),
                is_illustrative_default=illustrative,
                source=source,
            )
        )
    return out


@router.get("/revisions")
def list_setting_revisions(db: Session = Depends(get_db), limit: int = 100):
    """Latest setting revisions (admin-only via router dependency)."""
    rows = (
        db.query(SettingRevision)
        .order_by(SettingRevision.id.desc())
        .limit(max(1, min(limit, 500)))
        .all()
    )
    return [
        {
            "id": r.id,
            "key": r.key,
            "old_value": json.loads(r.old_value_json) if r.old_value_json else None,
            "new_value": json.loads(r.new_value_json) if r.new_value_json else None,
            "changed_by": r.changed_by,
            "changed_by_role": r.changed_by_role,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def _store_setting(db: Session, key: str, value: Any, user: User) -> Setting:
    """Upsert one setting plus its revision audit row (no commit)."""
    row = db.get(Setting, key)
    _old_value = None
    if row is not None:
        try:
            _old_value = json.loads(row.value_json)
        except (TypeError, ValueError):
            _old_value = None
    if _old_value is None:
        _old_value = DEFAULT_SETTINGS.get(key)
    if row is None:
        row = Setting(
            key=key,
            value_json=json.dumps(value),
            description=SETTINGS_NOTES.get(key),
            is_illustrative_default=False,
        )
        db.add(row)
    else:
        row.value_json = json.dumps(value)
        row.is_illustrative_default = False
    # Phase 3 governance: append-only revision audit (who/when/old/new).
    db.add(SettingRevision(
        key=key,
        old_value_json=json.dumps(_old_value) if _old_value is not None else None,
        new_value_json=json.dumps(value),
        changed_by=getattr(user, "username", None),
        changed_by_role=getattr(user, "role", None),
    ))
    db.flush()
    return row


class PathwayConfigurationIn(BaseModel):
    alternative_pathways: Any
    competency_assessment_mechanisms: Any


@router.post("/pathway-configuration", response_model=list[SettingOut])
def update_pathway_configuration(
    body: PathwayConfigurationIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Atomically save both pathway settings: validate both, then commit once.

    A sequential pair of single-setting saves can leave the first committed
    when the second is rejected; this endpoint never does.
    """
    try:
        _validate("alternative_pathways", body.alternative_pathways)
        _validate("competency_assessment_mechanisms", body.competency_assessment_mechanisms)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    rows = [
        _store_setting(db, "alternative_pathways", body.alternative_pathways, user),
        _store_setting(
            db, "competency_assessment_mechanisms", body.competency_assessment_mechanisms, user
        ),
    ]
    db.commit()
    out = []
    for row, value in zip(rows, (body.alternative_pathways, body.competency_assessment_mechanisms)):
        db.refresh(row)
        out.append(SettingOut(
            key=row.key,
            value=value,
            description=SETTINGS_NOTES.get(row.key),
            is_illustrative_default=False,
            source="stored",
        ))
    return out


@router.post("/{key}", response_model=SettingOut)
def update_setting(
    key: str,
    body: SettingUpdateIn,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    if key not in EDITABLE_KEYS:
        raise HTTPException(404, f"Unknown or non-editable setting: {key}")
    try:
        _validate(key, body.value)
    except ValueError as exc:
        raise HTTPException(422, str(exc))

    row = _store_setting(db, key, body.value, user)
    db.commit()
    db.refresh(row)
    return SettingOut(
        key=key,
        value=body.value,
        description=SETTINGS_NOTES.get(key),
        is_illustrative_default=False,
        source="stored",
    )
