"""FastAPI application entrypoint."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import auth as auth_lib
from app.database import init_db
from app.routers import (
    analysis,
    auth,
    competencies,
    courses,
    credits,
    curriculum,
    decisions,
    documents,
    eligibility,
    evaluation,
    equation_verification,
    marksheet,
    pathways,
    policies,
    public_curriculum,
    rpl,
    recovery,
    records,
    reports,
    settings,
    students,
    syllabus,
    system,
)
app = FastAPI(
    title="AI-Driven Academic Recovery & Credit Transfer API",
    description=(
        "Research prototype decision-support system. "
        "Not an official credit-transfer approval system."
    ),
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:5176",
        "http://localhost:5176",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    init_db()
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        auth_lib.ensure_bootstrap_admin(db)
    finally:
        db.close()


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


for router, prefix in [
    (auth.router, "/api/auth"),
    (system.router, "/api/system"),
    (settings.router, "/api/settings"),
    (students.router, "/api/students"),
    (eligibility.router, "/api/students"),
    (public_curriculum.router, "/api/public/curriculum"),
    (documents.router, "/api/cases"),
    (records.router, "/api/records"),
    (credits.router, "/api/credits"),
    (courses.router, "/api/courses"),
    (policies.router, "/api/policies"),
    (analysis.router, "/api/analysis"),
    (competencies.router, "/api/competencies"),
    (pathways.router, "/api/pathways"),
    (recovery.router, "/api/recovery"),
    (decisions.router, "/api/decisions"),
    (curriculum.router, "/api/curriculum"),
    (evaluation.router, "/api/evaluation"),
    (reports.router, "/api/reports"),
    (rpl.router, "/api/rpl"),
    (marksheet.router, "/api/marksheet"),
    (syllabus.router, "/api/syllabus"),
    (equation_verification.router, "/api/equations"),
]:
    app.include_router(router, prefix=prefix)
