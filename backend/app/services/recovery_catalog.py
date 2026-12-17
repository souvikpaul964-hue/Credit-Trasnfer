"""Canonical production recovery-catalogue applicability.

A recovery resource may support feasibility only when every recorded
constraint is satisfied:

* the catalogue entry is active and not illustrative/demo;
* its provenance is production authority (never provisional/demo);
* its institution/programme/curriculum scope matches the target context;
* its competency codes overlap the competencies being supported.

Blank scope fields mean *explicitly general*, not unknown. A resource scoped
to another institution, programme or curriculum therefore never leaks into
another case's feasibility or ranking.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from app.models import CurriculumVersion, RecoveryResource

# Authorized production authority classes. Unknown/empty fails closed.
_PRODUCTION_AUTHORITY_CLASSES = frozenset({
    "institution_configured",
    "university_provided",
})


def _norm(value: Optional[str]) -> str:
    return " ".join((value or "").strip().casefold().split())


def production_provenance(resource: RecoveryResource) -> bool:
    authority = _norm(getattr(resource, "authority_class", ""))
    if not authority:
        return False
    if getattr(resource, "is_illustrative_demo", False):
        return False
    return authority in _PRODUCTION_AUTHORITY_CLASSES


def competency_codes(resource: RecoveryResource) -> set[str]:
    raw = resource.competency_codes or ""
    return {code.strip().upper() for code in raw.split(",") if code.strip()}


def target_scope(
    db: Session,
    *,
    target_version_id: Optional[int] = None,
    institution: Optional[str] = None,
    programme: Optional[str] = None,
) -> dict[str, Any]:
    """Resolve the authoritative scope used to filter catalogue entries."""
    version = db.get(CurriculumVersion, target_version_id) if target_version_id else None
    if version is not None:
        prog = version.programme
        university = prog.university.name if prog and prog.university else None
        return {
            "curriculum_version_id": version.id,
            "institution": _norm(university or institution),
            "programme": _norm(prog.name if prog else programme),
            "resolved_from": "curriculum_version",
        }
    return {
        "curriculum_version_id": None,
        "institution": _norm(institution),
        "programme": _norm(programme),
        "resolved_from": "case_fields" if institution or programme else "unresolved",
    }


def resource_matches_scope(
    resource: RecoveryResource, scope: dict[str, Any]
) -> bool:
    resource_version = getattr(resource, "curriculum_version_id", None)
    if resource_version is not None:
        if scope.get("curriculum_version_id") is None:
            return False
        if int(resource_version) != int(scope["curriculum_version_id"]):
            return False

    resource_institution = _norm(getattr(resource, "institution", ""))
    if resource_institution:
        target_institution = _norm(scope.get("institution"))
        if not target_institution or resource_institution != target_institution:
            return False

    resource_programme = _norm(getattr(resource, "programme", ""))
    if resource_programme:
        target_programme = _norm(scope.get("programme"))
        if not target_programme or resource_programme != target_programme:
            return False
    return True


def applicable_resources(
    db: Session,
    *,
    scope: dict[str, Any],
    competency_codes_required: Optional[Iterable[str]] = None,
) -> list[RecoveryResource]:
    """Return production resources valid for the scope and competencies."""
    required = {
        code.strip().upper()
        for code in (competency_codes_required or [])
        if code and code.strip()
    }
    rows = (
        db.query(RecoveryResource)
        .filter(RecoveryResource.is_active.is_(True))
        .order_by(RecoveryResource.id)
        .all()
    )
    out: list[RecoveryResource] = []
    for resource in rows:
        if getattr(resource, "is_illustrative_demo", False):
            continue
        if not production_provenance(resource):
            continue
        if not resource_matches_scope(resource, scope):
            continue
        if required and not (competency_codes(resource) & required):
            continue
        out.append(resource)
    return out
