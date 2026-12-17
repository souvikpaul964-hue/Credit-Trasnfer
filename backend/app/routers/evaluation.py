from __future__ import annotations

from app import auth as auth_lib
import io
import json
from typing import Optional

from pydantic import BaseModel, Field
import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.engines.evaluation_engine import (
    CALIBRATION_SPLITS,
    CLASS_LABELS,
    VALID_SPLITS,
    assert_no_group_leakage,
    canonical_config,
    config_diff,
    compute_dataset_identity,
    config_snapshot,
    make_group_key,
    run_evaluation,
    validate_score_thresholds,
)
from app.engines.semantic_engine import model_status
from app.models import EvaluationAnnotation, EvaluationCase, EvaluationRun, Setting, User
from app.schemas import (
    EvaluationAnnotationOut,
    EvaluationCaseIn,
    EvaluationCaseOut,
    EvaluationRunIn,
    EvaluationRunOut,
)
from app.services.analysis_service import _get_settings

router = APIRouter(tags=["evaluation"], dependencies=[Depends(auth_lib.get_current_user), Depends(auth_lib.require_admin)])


def _dataset_locked(db: Session, dataset_id: str, dataset_version: str) -> bool:
    """A dataset version is immutable once any evaluation run exists for it."""
    return (
        db.query(EvaluationRun)
        .filter(
            EvaluationRun.dataset_id == dataset_id,
            EvaluationRun.dataset_version == dataset_version,
        )
        .count()
        > 0
    )


@router.get("/cases", response_model=list[EvaluationCaseOut])
def list_cases(db: Session = Depends(get_db), dataset_id: str | None = None):
    q = db.query(EvaluationCase)
    if dataset_id:
        q = q.filter(EvaluationCase.dataset_id == dataset_id)
    return q.order_by(EvaluationCase.id).all()


@router.post("/cases", response_model=EvaluationCaseOut, status_code=201)
def create_case(body: EvaluationCaseIn, db: Session = Depends(get_db)):
    if _dataset_locked(db, body.dataset_id, body.dataset_version):
        raise HTTPException(
            409,
            f"Dataset '{body.dataset_id}' version '{body.dataset_version}' has "
            "evaluation runs and is immutable. Create a new explicitly versioned "
            "dataset instead of modifying a completed experiment's data.",
        )
    gk = body.group_key or make_group_key(
        body.source_title, body.target_title, body.source_institution, body.target_institution
    )
    obj = EvaluationCase(**body.model_dump(exclude={"group_key"}), group_key=gk)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


@router.post("/import-cases")
def import_cases(file: UploadFile = File(...), db: Session = Depends(get_db)):
    try:
        df = pd.read_csv(io.BytesIO(file.file.read()))
    except Exception as exc:
        raise HTTPException(400, f"Could not parse CSV: {exc}")
    errors = []
    created = 0
    valid_splits = set(VALID_SPLITS)
    valid_labels = set(CLASS_LABELS) | {"insufficient_evidence"}
    locked_versions: set[tuple[str, str]] = set()
    for idx, row in df.iterrows():
        rn = int(idx) + 2
        # Normalise missing markers (NaN/None/blank/whitespace) to None BEFORE
        # string conversion so blank cells are never stored as literal "nan".
        dataset_id = _ident(row, "dataset_id")
        dataset_version = _ident(row, "dataset_version") or "v1"
        split = _ident(row, "split")
        st = _opt(row, "source_title")
        tt = _opt(row, "target_title")
        label = _ident(row, "expert_label")
        if not dataset_id:
            errors.append({"row": rn, "column": "dataset_id", "message": "required"})
            continue
        if split not in valid_splits:
            errors.append({"row": rn, "column": "split", "message": f"must be one of {sorted(valid_splits)}"})
            continue
        if not st or not tt:
            errors.append({"row": rn, "column": "source/target_title", "message": "required"})
            continue
        if not label:
            errors.append({"row": rn, "column": "expert_label", "message": "required"})
            continue
        if label not in valid_labels:
            errors.append({"row": rn, "column": "expert_label", "message": f"unrecognised label '{label}'"})
            continue
        lock_key = (dataset_id, dataset_version)
        if lock_key not in locked_versions and _dataset_locked(db, dataset_id, dataset_version):
            locked_versions.add(lock_key)
        if lock_key in locked_versions:
            errors.append(
                {
                    "row": rn,
                    "column": "dataset_id/dataset_version",
                    "message": (
                        f"dataset '{dataset_id}' version '{dataset_version}' already has "
                        "evaluation runs and is immutable — use a new version"
                    ),
                }
            )
            continue
        gk = _ident(row, "group_key") or make_group_key(
            st, tt, _ident(row, "source_institution") or "", _ident(row, "target_institution") or ""
        )
        exists = (
            db.query(EvaluationCase)
            .filter(
                EvaluationCase.dataset_id == dataset_id,
                EvaluationCase.dataset_version == dataset_version,
                EvaluationCase.source_title == st,
                EvaluationCase.target_title == tt,
            )
            .first()
        )
        if exists:
            errors.append({"row": rn, "column": "source_title/target_title", "message": "duplicate pair in dataset version"})
            continue
        comps = _opt(row, "components_json")
        if comps:
            try:
                parsed = json.loads(comps)
                if not isinstance(parsed, dict):
                    raise ValueError("must be a JSON object")
            except ValueError as exc:
                errors.append({"row": rn, "column": "components_json", "message": f"invalid JSON: {exc}"})
                continue
        sd = row.get("source_description")
        td = row.get("target_description")
        db.add(
            EvaluationCase(
                dataset_id=dataset_id,
                dataset_version=dataset_version,
                group_key=gk,
                split=split,
                source_title=st,
                target_title=tt,
                source_description=None if pd.isna(sd) else str(sd),
                target_description=None if pd.isna(td) else str(td),
                expert_label=label,
                is_illustrative_demo=(_opt(row, "is_illustrative_demo") or "false").lower()
                in ("1", "true", "yes"),
                source_institution=_opt(row, "source_institution"),
                target_institution=_opt(row, "target_institution"),
                components_json=comps,
            )
        )
        created += 1
    db.commit()
    if errors:
        return {"detail": f"Validation failed for {len(errors)} row(s)", "row_errors": errors, "imported": created}
    return {"imported": created, "row_errors": []}


@router.get("/export-cases")
def export_cases(db: Session = Depends(get_db), dataset_id: str | None = None):
    q = db.query(EvaluationCase)
    if dataset_id:
        q = q.filter(EvaluationCase.dataset_id == dataset_id)
    rows = q.all()
    buf = io.StringIO()
    w = pd.DataFrame(
        [
            {
                "dataset_id": r.dataset_id,
                "dataset_version": r.dataset_version,
                "group_key": r.group_key,
                "split": r.split,
                "source_title": r.source_title,
                "target_title": r.target_title,
                "source_description": r.source_description,
                "target_description": r.target_description,
                "expert_label": r.expert_label,
                "is_illustrative_demo": r.is_illustrative_demo,
                "source_institution": r.source_institution,
                "target_institution": r.target_institution,
                "components_json": r.components_json,
            }
            for r in rows
        ]
    ).to_csv(buf, index=False)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=evaluation_cases.csv"},
    )


def _load_run_config(run: EvaluationRun) -> dict:
    try:
        return json.loads(run.config_json) or {}
    except json.JSONDecodeError:
        return {}


def _frozen_calibration_config(
    db: Session, dataset_id: str, dataset_version: str, content_fingerprint: str
) -> tuple[Optional[EvaluationRun], Optional[dict]]:
    """Latest successful calibration run for this immutable dataset identity."""
    runs = (
        db.query(EvaluationRun)
        .filter(
            EvaluationRun.dataset_id == dataset_id,
            EvaluationRun.dataset_version == dataset_version,
            EvaluationRun.purpose == "calibration",
        )
        .order_by(EvaluationRun.id.desc())
        .all()
    )
    for run in runs:  # newest first
        cfg = _load_run_config(run)
        ident = cfg.get("dataset_identity") or {}
        if ident.get("content_fingerprint") == content_fingerprint:
            return run, cfg
    return None, None


def _config_fields(cfg: dict) -> dict:
    """Relevant configuration fields used for freeze comparison."""
    return {
        "thresholds": cfg.get("thresholds"),
        "weights": cfg.get("weights"),
        "eq5_mode": cfg.get("eq5_mode"),
        "semantic_method": cfg.get("semantic_method"),
        "model_name": cfg.get("model_name"),
    }


def _build_run_audit(db: Session, run: EvaluationRun, cfg: dict) -> dict:
    """Reproducibility/audit metadata for a stored evaluation run.

    Computed from immutable stored state (config snapshot + run rows), never
    from live settings, so it describes exactly what this run did.
    """
    ident = cfg.get("dataset_identity") or {}
    fingerprint = ident.get("content_fingerprint")
    splits_used = cfg.get("splits_used") or []
    selected_case_ids = cfg.get("selected_case_ids") or []

    n_dataset_cases = (
        db.query(EvaluationCase)
        .filter(
            EvaluationCase.dataset_id == run.dataset_id,
            EvaluationCase.dataset_version == run.dataset_version,
        )
        .count()
    )

    cal_run = None
    if fingerprint:
        cal_run, _ = _frozen_calibration_config(
            db, run.dataset_id, run.dataset_version, fingerprint
        )

    is_frozen = False
    if fingerprint:
        heldout_runs = (
            db.query(EvaluationRun)
            .filter(
                EvaluationRun.dataset_id == run.dataset_id,
                EvaluationRun.dataset_version == run.dataset_version,
                EvaluationRun.purpose == "heldout_test",
            )
            .all()
        )
        for h in heldout_runs:
            h_ident = _load_run_config(h).get("dataset_identity") or {}
            if h_ident.get("content_fingerprint") == fingerprint:
                is_frozen = True
                break

    calibration_run_id = cal_run.id if (run.purpose == "heldout_test" and cal_run) else None
    tuning_permitted = run.purpose == "calibration" and not is_frozen

    if not fingerprint:
        readiness = {
            "ready": False,
            "reason": (
                "Run config has no dataset identity (legacy or incomplete snapshot); "
                "freeze prerequisites cannot be verified for this run."
            ),
        }
    elif cal_run is None:
        readiness = {
            "ready": False,
            "reason": (
                "No successful calibration run exists for this dataset identity; "
                "a held-out test run must never be the first run — run calibration first."
            ),
        }
    elif is_frozen:
        readiness = {
            "ready": True,
            "reason": (
                "Held-out evaluation already completed for this dataset identity; "
                "tuning is frozen — identical re-runs only."
            ),
        }
    elif cal_run.id == run.id:
        readiness = {
            "ready": True,
            "reason": (
                "This calibration run establishes the frozen configuration; "
                "held-out evaluation is permitted with an identical configuration."
            ),
        }
    else:
        readiness = {
            "ready": True,
            "reason": (
                f"Calibration run #{cal_run.id} exists for this dataset identity; "
                "held-out evaluation is permitted with an identical configuration."
            ),
        }

    return {
        "dataset_id": run.dataset_id,
        "dataset_version": run.dataset_version,
        "content_fingerprint": fingerprint,
        "purpose": run.purpose,
        "splits_used": splits_used,
        "selected_case_ids": selected_case_ids,
        "n_selected_cases": len(selected_case_ids),
        "n_dataset_cases": n_dataset_cases,
        "thresholds": cfg.get("thresholds"),
        "weights": cfg.get("weights"),
        "eq5_mode": cfg.get("eq5_mode"),
        "semantic_method": cfg.get("semantic_method"),
        "model_name": cfg.get("model_name"),
        "calibration_run_id": calibration_run_id,
        "is_frozen": is_frozen,
        "tuning_permitted": tuning_permitted,
        "heldout_readiness": readiness,
    }


@router.post("/runs", response_model=EvaluationRunOut, status_code=201)
def create_run(body: EvaluationRunIn, db: Session = Depends(get_db)):
    settings = _get_settings(db)
    raw_thresholds = body.thresholds or settings.get("evaluation_thresholds", {})
    thresholds, terr = validate_score_thresholds(raw_thresholds)
    if thresholds is None:
        raise HTTPException(422, f"Invalid evaluation thresholds: {terr}")
    weights = body.weights or settings.get("equivalence_weights", {})
    eq5_mode = body.eq5_mode or settings.get("equivalence_mode", "strict")
    if eq5_mode not in ("strict", "partial"):
        # Settings values are validated on write; this guards legacy/tampered
        # state. No silent fallback to another mode is ever applied.
        raise HTTPException(
            422,
            f"Invalid eq5_mode '{eq5_mode}': must be 'strict' or 'partial'. "
            "No fallback mode is applied.",
        )
    st = model_status()
    semantic_method = st["semantic_method"]
    model_name = st.get("model_name")

    # --- Purpose / split policy (strict isolation) ---
    if body.purpose == "calibration":
        splits = body.splits or list(CALIBRATION_SPLITS)
        illegal = [s for s in splits if s not in CALIBRATION_SPLITS]
        if illegal or not splits:
            raise HTTPException(
                400,
                f"Calibration runs may only use splits {sorted(CALIBRATION_SPLITS)}; "
                f"got {splits}. Held-out test data must never enter tuning.",
            )
    else:
        splits = body.splits or ["heldout_test"]
        if splits != ["heldout_test"]:
            raise HTTPException(
                400,
                f"Held-out evaluation must use exactly ['heldout_test']; got {splits}. "
                "Splits are reported separately and never combined.",
            )

    all_dataset_rows = (
        db.query(EvaluationCase).filter(EvaluationCase.dataset_id == body.dataset_id).all()
    )
    if not all_dataset_rows:
        raise HTTPException(400, "No evaluation cases found for dataset")

    def _case_dict(r: EvaluationCase) -> dict:
        return {
            "id": r.id,
            "group_key": r.group_key,
            "split": r.split,
            "source_title": r.source_title,
            "target_title": r.target_title,
            "source_description": r.source_description,
            "target_description": r.target_description,
            "expert_label": r.expert_label,
            "components": json.loads(r.components_json) if r.components_json else None,
        }

    # --- Dataset version resolution (multi-version datasets) ---
    versions = sorted({r.dataset_version for r in all_dataset_rows})
    requested_version = (body.dataset_version or "").strip() or None
    if requested_version is not None:
        if requested_version not in versions:
            raise HTTPException(
                400,
                f"Unknown dataset_version '{requested_version}' for dataset "
                f"'{body.dataset_id}'; available versions: {versions}.",
            )
        dataset_version = requested_version
    elif len(versions) == 1:
        dataset_version = versions[0]
    else:
        raise HTTPException(
            400,
            f"dataset_version required: dataset '{body.dataset_id}' spans multiple "
            f"versions {versions}; pass dataset_version explicitly so runs target "
            "a single immutable dataset version.",
        )
    version_rows = [r for r in all_dataset_rows if r.dataset_version == dataset_version]

    # --- Group-leakage check over ALL splits of this version (before any
    # split selection, so a group straddling dev/heldout can never hide from
    # a run that selects only one side) ---
    violations = sorted(assert_no_group_leakage([_case_dict(r) for r in version_rows]))
    if violations:
        raise HTTPException(
            400,
            "Group leakage detected in dataset '%s' version '%s': %s. Each "
            "evaluation group must live in exactly one split."
            % (body.dataset_id, dataset_version, "; ".join(violations)),
        )

    # --- Split selection within the resolved version ---
    cases_rows = [r for r in version_rows if r.split in splits]
    if not cases_rows:
        raise HTTPException(400, "No evaluation cases found for dataset/splits")

    # --- Immutable dataset identity over ALL splits of this version ---
    identity = compute_dataset_identity([_case_dict(r) for r in version_rows])
    content_fingerprint = identity["content_fingerprint"]

    # --- Freeze / calibration-prerequisite rules ---
    if body.purpose == "calibration":
        heldout = (
            db.query(EvaluationRun)
            .filter(
                EvaluationRun.dataset_id == body.dataset_id,
                EvaluationRun.dataset_version == dataset_version,
                EvaluationRun.purpose == "heldout_test",
            )
            .all()
        )
        for run in heldout:
            cfg = _load_run_config(run)
            ident = cfg.get("dataset_identity") or {}
            if ident.get("content_fingerprint") == content_fingerprint:
                raise HTTPException(
                    409,
                    "Configuration frozen: a held-out test run already exists for "
                    f"dataset '{body.dataset_id}' version '{dataset_version}' "
                    f"(fingerprint {content_fingerprint[:12]}…). Further calibration "
                    "on this dataset identity is rejected.",
                )
    else:
        cal_run, cal_cfg = _frozen_calibration_config(
            db, body.dataset_id, dataset_version, content_fingerprint
        )
        if cal_run is None or cal_cfg is None:
            raise HTTPException(
                409,
                "Calibration prerequisite not met: no successful calibration run "
                f"exists for dataset '{body.dataset_id}' version '{dataset_version}' "
                f"with content fingerprint {content_fingerprint[:12]}…. A held-out "
                "test run must never be the first evaluation run for a dataset "
                "version. Run a calibration first.",
            )
        requested = canonical_config(
            thresholds,
            weights,
            eq5_mode,
            semantic_method,
            model_name,
        )
        frozen = _config_fields(cal_cfg)
        diff = config_diff(frozen, requested)
        if diff:
            raise HTTPException(
                409,
                "Configuration drift rejected: held-out configuration must match "
                f"the frozen calibration configuration of run #{cal_run.id}. "
                f"Differences: {json.dumps(diff, sort_keys=True)}",
            )
        # Identical re-runs of a stored held-out config are allowed; a
        # different held-out config is rejected above via the calibration
        # freeze comparison. Prior held-out configs are checked for consistency.
        prior_heldout = (
            db.query(EvaluationRun)
            .filter(
                EvaluationRun.dataset_id == body.dataset_id,
                EvaluationRun.dataset_version == dataset_version,
                EvaluationRun.purpose == "heldout_test",
            )
            .order_by(EvaluationRun.id)
            .all()
        )
        for run in prior_heldout:
            cfg = _load_run_config(run)
            ident = cfg.get("dataset_identity") or {}
            if ident.get("content_fingerprint") != content_fingerprint:
                continue
            prior_diff = config_diff(_config_fields(cfg), requested)
            if prior_diff:
                raise HTTPException(
                    409,
                    "Configuration drift rejected: a held-out run with a different "
                    f"configuration already exists for this dataset identity (run #{run.id}). "
                    f"Differences: {json.dumps(prior_diff, sort_keys=True)}",
                )

    cases = [_case_dict(r) for r in cases_rows]
    result = run_evaluation(cases, thresholds, weights, eq5_mode)
    if result.get("status") == "rejected":
        raise HTTPException(400, f"Rejected: {result.get('reason')} — {result.get('violations')}")

    snap = config_snapshot(
        body.dataset_id,
        dataset_version,
        body.purpose,
        thresholds,
        weights,
        eq5_mode,
        semantic_method,
        model_name,
        splits,
        dataset_identity=identity,
        selected_case_ids=[r.id for r in cases_rows],
    )
    run = EvaluationRun(
        name=body.name,
        dataset_id=body.dataset_id,
        dataset_version=dataset_version,
        purpose=body.purpose,
        config_json=snap,
        results_json=json.dumps(result),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


@router.get("/runs", response_model=list[EvaluationRunOut])
def list_runs(db: Session = Depends(get_db)):
    return db.query(EvaluationRun).order_by(EvaluationRun.id.desc()).all()


@router.get("/runs/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_db)):
    r = db.get(EvaluationRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    cfg = json.loads(r.config_json)
    return {
        "id": r.id,
        "name": r.name,
        "dataset_id": r.dataset_id,
        "dataset_version": r.dataset_version,
        "purpose": r.purpose,
        "config": cfg,
        "results": json.loads(r.results_json),
        "created_at": r.created_at,
        "audit": _build_run_audit(db, r, cfg),
    }


@router.get("/summary")
def summary(db: Session = Depends(get_db)):
    rows = db.query(EvaluationCase).all()
    by_split: dict[str, int] = {}
    by_label: dict[str, int] = {}
    demo = 0
    # Leakage is a property of ONE dataset version: identical group labels in
    # unrelated datasets (or in another version of the same dataset) are NOT
    # cross-split leakage and must not be counted here.
    groups: dict[tuple[str, str, str], set[str]] = {}
    for r in rows:
        by_split[r.split] = by_split.get(r.split, 0) + 1
        by_label[r.expert_label] = by_label.get(r.expert_label, 0) + 1
        if r.is_illustrative_demo:
            demo += 1
        groups.setdefault((r.dataset_id, r.dataset_version, r.group_key), set()).add(r.split)
    leakage = sorted(
        f"{dataset_id}@{version}: {gk}"
        for (dataset_id, version, gk), splits in groups.items()
        if len({x for x in splits if x}) > 1
    )
    return {
        "n_cases": len(rows),
        "by_split": by_split,
        "by_label": by_label,
        "illustrative_count": demo,
        "leakage_violations": leakage,
        "semantic_method": model_status()["semantic_method"],
        "disclaimer": "Demo pairs are illustrative fixtures only; they do not establish scientific validity.",
    }


def _opt(row, key):
    v = row.get(key)
    if v is None or (isinstance(v, float) and v != v):
        return None
    s = str(v).strip()
    return s or None


# Placeholder tokens that must never be accepted as identifiers. pandas parses
# some of these ("nan", "None") as missing automatically; others ("none",
# "n/a") survive as literal strings and are rejected here.
_PLACEHOLDER_IDS = {"nan", "none", "null", "n/a", "na", "n.a."}


def _ident(row, key):
    """Identifier cell: missing/placeholder -> None (never a literal identifier)."""
    s = _opt(row, key)
    if s is not None and s.lower() in _PLACEHOLDER_IDS:
        return None
    return s


# ========================================================================
# Phase 9: Expert annotation endpoints
# ========================================================================

class EvaluationAnnotationCreate(BaseModel):
    label: str = Field(
        pattern="^(equivalent|partial_bridge_needed|not_equivalent|insufficient_evidence)$"
    )
    rationale: Optional[str] = Field(None, max_length=8000)
    insufficient_evidence: bool = False
    hidden_during_review: bool = False


class EvaluationAnnotationUpdate(BaseModel):
    label: Optional[str] = Field(
        None, pattern="^(equivalent|partial_bridge_needed|not_equivalent|insufficient_evidence)$"
    )
    rationale: Optional[str] = Field(None, max_length=8000)
    insufficient_evidence: Optional[bool] = None


@router.get("/cases/{case_id}/annotations", response_model=list[EvaluationAnnotationOut])
def list_annotations(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """List all expert annotations for a case."""
    case = db.get(EvaluationCase, case_id)
    if case is None:
        raise HTTPException(404, "Evaluation case not found")
    # No additional access check needed — evaluation is admin-only
    anns = (
        db.query(EvaluationAnnotation)
        .filter(EvaluationAnnotation.case_id == case_id)
        .order_by(EvaluationAnnotation.created_at)
        .all()
    )
    return [
        EvaluationAnnotationOut(
            id=a.id,
            case_id=a.case_id,
            reviewer_id=a.reviewer_id,
            reviewer_username=a.reviewer.username if a.reviewer else None,
            label=a.label,
            rationale=a.rationale,
            insufficient_evidence=a.insufficient_evidence,
            hidden_during_review=a.hidden_during_review,
            created_at=a.created_at,
        )
        for a in anns
    ]


@router.post("/cases/{case_id}/annotations", response_model=EvaluationAnnotationOut, status_code=201)
def create_annotation(
    case_id: int,
    body: EvaluationAnnotationCreate,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Record an expert's independent academic equivalence judgment."""
    case = db.get(EvaluationCase, case_id)
    if case is None:
        raise HTTPException(404, "Evaluation case not found")
    # Prevent duplicate annotation by same reviewer
    existing = (
        db.query(EvaluationAnnotation)
        .filter(EvaluationAnnotation.case_id == case_id, EvaluationAnnotation.reviewer_id == user.id)
        .first()
    )
    if existing:
        raise HTTPException(
            409, "This reviewer has already annotated this case. Use PATCH to update."
        )
    ann = EvaluationAnnotation(
        case_id=case_id,
        reviewer_id=user.id,
        label=body.label,
        rationale=body.rationale,
        insufficient_evidence=body.insufficient_evidence,
        hidden_during_review=body.hidden_during_review,
    )
    db.add(ann)
    db.commit()
    db.refresh(ann)
    return EvaluationAnnotationOut(
        id=ann.id,
        case_id=ann.case_id,
        reviewer_id=ann.reviewer_id,
        reviewer_username=user.username,
        label=ann.label,
        rationale=ann.rationale,
        insufficient_evidence=ann.insufficient_evidence,
        hidden_during_review=ann.hidden_during_review,
        created_at=ann.created_at,
    )


@router.patch("/cases/{case_id}/annotations", response_model=EvaluationAnnotationOut)
def update_annotation(
    case_id: int,
    body: EvaluationAnnotationUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Update the reviewer's own annotation for a case."""
    ann = (
        db.query(EvaluationAnnotation)
        .filter(EvaluationAnnotation.case_id == case_id, EvaluationAnnotation.reviewer_id == user.id)
        .first()
    )
    if ann is None:
        raise HTTPException(404, "Annotation not found for this reviewer")
    if body.label is not None:
        ann.label = body.label
    if body.rationale is not None:
        ann.rationale = body.rationale
    if body.insufficient_evidence is not None:
        ann.insufficient_evidence = body.insufficient_evidence
    db.commit()
    db.refresh(ann)
    return EvaluationAnnotationOut(
        id=ann.id,
        case_id=ann.case_id,
        reviewer_id=ann.reviewer_id,
        reviewer_username=user.username,
        label=ann.label,
        rationale=ann.rationale,
        insufficient_evidence=ann.insufficient_evidence,
        hidden_during_review=ann.hidden_during_review,
        created_at=ann.created_at,
    )


@router.post("/cases/{case_id}/adjudicate", response_model=EvaluationCaseOut)
def adjudicate_case(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Authorized reviewer adjudicates the case's final expert_label from annotations.

    Disagreements resolved through authorized process; the final label replaces
    the case's expert_label. Original annotations are preserved.
    """
    case = db.get(EvaluationCase, case_id)
    if case is None:
        raise HTTPException(404, "Evaluation case not found")
    anns = db.query(EvaluationAnnotation).filter(EvaluationAnnotation.case_id == case_id).all()
    if not anns:
        raise HTTPException(400, "No annotations exist for this case — cannot adjudicate")
    # Require at least 2 reviewers for disagreement resolution (research design)
    if len(anns) < 2:
        raise HTTPException(400, "Adjudication requires at least two independent annotations")
    # Simple majority; tie -> insufficient_evidence (conservative)
    labels = [a.label for a in anns]
    from collections import Counter

    cnt = Counter(labels)
    most_common = cnt.most_common(2)
    if len(most_common) > 1 and most_common[0][1] == most_common[1][1]:
        final_label = "insufficient_evidence"
    else:
        final_label = most_common[0][0]
    case.expert_label = final_label
    db.commit()
    db.refresh(case)
    return case


# Phase 9: Detailed evaluation results export
@router.get("/runs/{run_id}/export")
def export_run_results(
    run_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Export detailed per-case predictions, ground truth, and scores for a run.

    CSV columns: run_id, method, split, case_id, expert_label, prediction, score,
    provisional, correct, method_meta (JSON).
    """
    run = db.get(EvaluationRun, run_id)
    if run is None:
        raise HTTPException(404, "Evaluation run not found")
    try:
        results = json.loads(run.results_json) if run.results_json else {}
    except json.JSONDecodeError:
        results = {}

    import pandas as pd

    rows = []
    methods = results.get("methods", {})
    for mname, mdata in methods.items():
        for split, block in mdata.get("by_split", {}).items():
            for r in block.get("rows", []):
                if r.get("prediction") not in (None, "abstain"):
                    rows.append({
                        "run_id": run_id,
                        "method": mname,
                        "split": split,
                        "case_id": r.get("case_id"),
                        "expert_label": r.get("expert_label"),
                        "prediction": r.get("prediction"),
                        "score": r.get("score"),
                        "provisional": r.get("provisional", False),
                        "correct": r.get("prediction") == r.get("expert_label"),
                        "method_meta": json.dumps(r.get("method_meta", {})),
                    })
    if not rows:
        return Response(content="No evaluated predictions to export", media_type="text/plain")
    import pandas as pd

    buf = io.StringIO()
    pd.DataFrame(rows).to_csv(buf, index=False)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="run_{run_id}_detailed_results.csv"'},
    )
