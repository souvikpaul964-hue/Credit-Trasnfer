from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import PolicyRule, StudentCase, User
from app.schemas import PolicyEvaluationOut, PolicyRuleIn, PolicyRuleOut
from app.engines.policy_engine import RULE_TYPES, evaluate_rules

router = APIRouter(
    tags=["policies"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


@router.get("", response_model=list[PolicyRuleOut])
def list_rules(db: Session = Depends(get_db)):
    return db.query(PolicyRule).order_by(PolicyRule.id).all()


def _bump_version(version: str) -> str:
    """Next policy version after a substantive change (never a downgrade)."""
    v = (version or "").strip()
    if v.isdigit():
        return str(int(v) + 1)
    head, sep, tail = v.rpartition(".")
    if sep and tail.isdigit():
        return f"{head}.{int(tail) + 1}"
    return f"{v}.1" if v else "2"


def _invalidate_analyses(db: Session, reason: str) -> None:
    """Mark every live analysis stale after a policy mutation.

    Policy is an input fingerprint component, so affected analyses must
    never be reused or published against superseded rules. Caller commits.
    """
    from app.models import Analysis
    from app.services.analysis_state import mark_analyses_stale

    case_ids = {
        cid
        for (cid,) in db.query(Analysis.case_id).filter(Analysis.stale.is_(False)).distinct().all()
    }
    for cid in case_ids:
        mark_analyses_stale(db, cid, reason)


@router.post("", response_model=PolicyRuleOut, status_code=201)
def create_rule(
    body: PolicyRuleIn,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    if body.rule_type not in RULE_TYPES:
        raise HTTPException(400, f"rule_type must be one of {sorted(RULE_TYPES)}")
    if not isinstance(body.config, dict):
        raise HTTPException(400, "config must be an object")
    if db.query(PolicyRule).filter(PolicyRule.rule_code == body.rule_code).first():
        raise HTTPException(400, "rule_code already exists")
    obj = PolicyRule(
        rule_code=body.rule_code,
        name=body.name,
        description=body.description,
        institution=body.institution,
        programme=body.programme,
        rule_type=body.rule_type,
        config_json=json.dumps(body.config, sort_keys=True),
        version=body.version,
        enabled=body.enabled,
        mandatory=body.mandatory,
        source_reference=body.source_reference,
        is_illustrative_demo=body.is_illustrative_demo,
    )
    db.add(obj)
    db.flush()
    _invalidate_analyses(db, f"policy rule created: {obj.rule_code}")
    db.commit()
    db.refresh(obj)
    return obj


@router.patch("/{rule_id}", response_model=PolicyRuleOut)
def update_rule(
    rule_id: int,
    body: PolicyRuleIn,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    obj = db.get(PolicyRule, rule_id)
    if not obj:
        raise HTTPException(404, "Rule not found")
    if body.rule_type not in RULE_TYPES:
        raise HTTPException(400, f"rule_type must be one of {sorted(RULE_TYPES)}")
    if not isinstance(body.config, dict):
        raise HTTPException(400, "config must be an object")
    substantive = (
        obj.institution != body.institution
        or obj.programme != body.programme
        or obj.rule_type != body.rule_type
        or obj.config_json != json.dumps(body.config, sort_keys=True)
        or obj.enabled != body.enabled
        or obj.mandatory != body.mandatory
        or obj.is_illustrative_demo != body.is_illustrative_demo
    )
    obj.name = body.name
    obj.description = body.description
    obj.institution = body.institution
    obj.programme = body.programme
    obj.rule_type = body.rule_type
    obj.config_json = json.dumps(body.config, sort_keys=True)
    # Versioning: a substantive change under the same client-supplied
    # version is bumped by the server so pinned analyses can never claim
    # they consumed rules that have since changed.
    obj.version = (
        _bump_version(body.version)
        if substantive and body.version == obj.version
        else body.version
    )
    obj.enabled = body.enabled
    obj.mandatory = body.mandatory
    obj.source_reference = body.source_reference
    obj.is_illustrative_demo = body.is_illustrative_demo
    db.flush()
    if substantive:
        _invalidate_analyses(db, f"policy rule changed: {obj.rule_code} v{obj.version}")
    db.commit()
    db.refresh(obj)
    return obj


@router.delete("/{rule_id}", status_code=204)
def delete_rule(
    rule_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
):
    obj = db.get(PolicyRule, rule_id)
    if not obj:
        raise HTTPException(404, "Rule not found")
    code = obj.rule_code
    db.delete(obj)
    db.flush()
    _invalidate_analyses(db, f"policy rule deleted: {code}")
    db.commit()


@router.post("/evaluate/{case_id}", response_model=PolicyEvaluationOut)
def evaluate_case(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    from app.services.analysis_service import (  # noqa: F401
        applicable_policy_rules,
        build_policy_context,
    )

    case = auth_lib.ensure_case_access(db, user, case_id)
    # Shared context builder AND shared rule resolver: same verified-pass
    # completion predicate, same aggregate transferable-credit amount, same
    # applicable rules (with versions) as the analysis pipeline.
    ctx = build_policy_context(db, case)
    rules = applicable_policy_rules(db, case)
    return evaluate_rules(rules, ctx)
