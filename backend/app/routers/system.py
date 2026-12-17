from __future__ import annotations

from fastapi import APIRouter

from app.engines.semantic_engine import model_status

router = APIRouter(tags=["system"])


@router.get("/status")
def status() -> dict:
    from app.routers.students import PURGE_ENV_FLAG, purge_enabled

    st = model_status()
    return {
        "status": "ok",
        **st,
        # Deleting a case only archives it. The destructive purge endpoint is
        # exposed here so the UI can decide whether to offer it at all.
        "case_purge_enabled": purge_enabled(),
        "case_purge_env_flag": PURGE_ENV_FLAG,
        "demo_data_notice": (
            "Curriculum data is imported from official university PDFs; "
            "any illustrative fixture records are flagged per record."
        ),
        "disclaimer": (
            "Research prototype. Recommendations are decision-support only; "
            "final academic decisions require authorised human review."
        ),
    }
