"""SQLite database engine/session (local-first)."""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

BASE_DIR = Path(__file__).resolve().parents[1]
# Permanent local default (user preference, 2026-12-15): the live staging DB
# (admin account + real CASE-001 live there). This makes EVERY launch method
# (plain uvicorn in any terminal, provision_admin, IDE run config) hit the
# same DB without needing ACADEMIC_DB_PATH set — env still overrides when
# present (tests set it to an isolated temp DB; set it to
# backend/academic_recovery.db to use the preserved working DB instead).
DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "staging" / "staging_academic.db"

DB_PATH = Path(os.environ.get("ACADEMIC_DB_PATH", str(DEFAULT_DB_PATH)))
DB_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False},
    future=True,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):  # pragma: no cover
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from app import models  # noqa: F401

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    _run_migrations()


def _rebuild_curriculum_versions_without_unique() -> None:
    """Phase 4 final gate: drop UNIQUE(programme_id, year) via table rebuild.

    Same-year revisions are distinct CurriculumVersion rows selected by
    stable id. Idempotent: no-op when the constraint is already absent.
    Uses a raw connection so PRAGMA foreign_keys=OFF applies outside any
    transaction; verifies row counts and FK integrity before committing.
    """
    import re
    import sqlite3

    conn = sqlite3.connect(str(DB_PATH))
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='curriculum_versions'"
        ).fetchone()
        if not row or not row[0]:
            return
        sql = row[0]
        if not re.search(r"UNIQUE\s*\(\s*programme_id\s*,\s*year\s*\)", sql):
            return
        indexes = [
            r[0]
            for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND tbl_name='curriculum_versions' AND sql IS NOT NULL"
            ).fetchall()
        ]
        cols = [r[1] for r in conn.execute("PRAGMA table_info(curriculum_versions)").fetchall()]
        col_list = ", ".join(cols)
        before = conn.execute("SELECT COUNT(*) FROM curriculum_versions").fetchone()[0]
        new_sql = re.sub(r",\s*UNIQUE\s*\(\s*programme_id\s*,\s*year\s*\)", "", sql)
        new_sql = new_sql.replace("CREATE TABLE curriculum_versions", "CREATE TABLE curriculum_versions_new", 1)
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        try:
            conn.execute(new_sql)
            conn.execute(
                f"INSERT INTO curriculum_versions_new ({col_list}) "
                f"SELECT {col_list} FROM curriculum_versions"
            )
            after = conn.execute("SELECT COUNT(*) FROM curriculum_versions_new").fetchone()[0]
            if after != before:
                raise RuntimeError(f"curriculum_versions rebuild row mismatch: {before} != {after}")
            conn.execute("DROP TABLE curriculum_versions")
            conn.execute("ALTER TABLE curriculum_versions_new RENAME TO curriculum_versions")
            for idx_sql in indexes:
                conn.execute(idx_sql)
            fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_violations:
                raise RuntimeError(f"curriculum_versions rebuild FK violations: {fk_violations[:5]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
    finally:
        conn.close()


def _run_migrations() -> None:
    """Safe, idempotent, additive-only migrations for existing SQLite files."""
    from sqlalchemy import inspect, text

    if "curriculum_versions" in inspect(engine).get_table_names():
        _rebuild_curriculum_versions_without_unique()

    inspector = inspect(engine)
    if "course_versions" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("course_versions")}
    case_columns = (
        {col["name"] for col in inspector.get_columns("student_cases")}
        if "student_cases" in inspector.get_table_names()
        else set()
    )
    with engine.begin() as conn:
        if "prerequisite_status" not in columns:
            conn.execute(
                text(
                    "ALTER TABLE course_versions "
                    "ADD COLUMN prerequisite_status VARCHAR(16) NOT NULL DEFAULT 'unknown'"
                )
            )
        # Curriculum-bridge provenance (nullable, additive only).
        if "title" not in columns:
            conn.execute(
                text("ALTER TABLE course_versions ADD COLUMN title VARCHAR(512)")
            )
        if "source_document" not in columns:
            conn.execute(
                text(
                    "ALTER TABLE course_versions "
                    "ADD COLUMN source_document VARCHAR(255)"
                )
            )
        if "source_page" not in columns:
            conn.execute(
                text("ALTER TABLE course_versions ADD COLUMN source_page INTEGER")
            )
        if "curriculum_offering_id" not in columns:
            conn.execute(
                text(
                    "ALTER TABLE course_versions "
                    "ADD COLUMN curriculum_offering_id INTEGER"
                )
            )
        # Detailed-syllabus linkage provenance (additive, nullable).
        if "syllabus_course_id" not in columns:
            conn.execute(
                text(
                    "ALTER TABLE course_versions "
                    "ADD COLUMN syllabus_course_id INTEGER"
                )
            )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_course_versions_offering "
                "ON course_versions (curriculum_offering_id) "
                "WHERE curriculum_offering_id IS NOT NULL"
            )
        )
        # Optional ABC (Academic Bank of Credits) ID on applications.
        if case_columns and "abc_id" not in case_columns:
            conn.execute(
                text("ALTER TABLE student_cases ADD COLUMN abc_id VARCHAR(16)")
            )
        # Preliminary grade provenance (student tap vs upload extraction).
        if "preliminary_grades" in inspector.get_table_names():
            pcols = {
                col["name"] for col in inspector.get_columns("preliminary_grades")
            }
            if "source" not in pcols:
                conn.execute(
                    text(
                        "ALTER TABLE preliminary_grades "
                        "ADD COLUMN source VARCHAR(32) NOT NULL DEFAULT 'student_tap'"
                    )
                )
            for _col, _ddl in (
                ("document_id", "INTEGER"),
                ("confidence", "FLOAT"),
                ("page_number", "INTEGER"),
                ("printed_credit", "FLOAT"),
                ("printed_marks", "FLOAT"),
                ("semester_number", "INTEGER"),
            ):
                if _col not in pcols:
                    conn.execute(
                        text(f"ALTER TABLE preliminary_grades ADD COLUMN {_col} {_ddl}")
                    )
        # Persistent per-document extraction diagnostics (additive only).
        if "case_documents" in inspector.get_table_names():
            _dcols = {
                col["name"] for col in inspector.get_columns("case_documents")
            }
            if "extraction_diagnostics" not in _dcols:
                conn.execute(
                    text(
                        "ALTER TABLE case_documents "
                        "ADD COLUMN extraction_diagnostics TEXT"
                    )
                )
        # Grade-card evidence provenance / verification state (additive only).
        if "academic_result_evidence" in inspector.get_table_names():
            ev_columns = {
                col["name"]
                for col in inspector.get_columns("academic_result_evidence")
            }
            if "provenance" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN provenance VARCHAR(32) NOT NULL DEFAULT 'marksheet-transcribed'"
                    )
                )
            if "verification_state" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN verification_state VARCHAR(32) NOT NULL DEFAULT 'marksheet_transcribed'"
                    )
                )
            if "source_pdf_path" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN source_pdf_path TEXT"
                    )
                )
            if "source_pdf_sha256" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN source_pdf_sha256 VARCHAR(64)"
                    )
                )
            if "imported_by" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN imported_by VARCHAR(128)"
                    )
                )
            if "transcription_note" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN transcription_note TEXT"
                    )
                )
            if "review_decision" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN review_decision VARCHAR(32)"
                    )
                )
            if "reviewed_by" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN reviewed_by VARCHAR(128)"
                    )
                )
            if "reviewed_at" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN reviewed_at DATETIME"
                    )
                )
            if "attested_by" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN attested_by VARCHAR(128)"
                    )
                )
            if "attested_institution" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN attested_institution VARCHAR(255)"
                    )
                )
            if "attestation_reference" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN attestation_reference VARCHAR(255)"
                    )
                )
            if "attested_at" not in ev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN attested_at DATETIME"
                    )
                )
        if "learning_outcomes" in inspector.get_table_names():
            lo_columns = {
                col["name"]
                for col in inspector.get_columns("learning_outcomes")
            }
            if "syllabus_outcome_id" not in lo_columns:
                conn.execute(
                    text(
                        "ALTER TABLE learning_outcomes "
                        "ADD COLUMN syllabus_outcome_id INTEGER"
                    )
                )
        # Curriculum tables created by an intermediate schema revision may
        # predate the final Phase-A columns (additive only, never destructive).
        if "curriculum_versions" in inspector.get_table_names():
            cv_columns = {
                col["name"]
                for col in inspector.get_columns("curriculum_versions")
            }
            if "department_original" not in cv_columns:
                conn.execute(
                    text(
                        "ALTER TABLE curriculum_versions "
                        "ADD COLUMN department_original VARCHAR(512)"
                    )
                )
            if "components_json" not in cv_columns:
                conn.execute(
                    text(
                        "ALTER TABLE curriculum_versions "
                        "ADD COLUMN components_json TEXT"
                    )
                )
        # Semester CIA/TEE totals (added with modern-format support).
        if "semesters" in inspector.get_table_names():
            sem_columns = {
                col["name"] for col in inspector.get_columns("semesters")
            }
            if "declared_cia_total" not in sem_columns:
                conn.execute(
                    text(
                        "ALTER TABLE semesters "
                        "ADD COLUMN declared_cia_total FLOAT"
                    )
                )
            if "declared_tee_total" not in sem_columns:
                conn.execute(
                    text(
                        "ALTER TABLE semesters "
                        "ADD COLUMN declared_tee_total FLOAT"
                    )
                )
        # Multi-course analysis (additive only; new table comes from create_all).
        if "analyses" in inspector.get_table_names():
            analysis_columns = {
                col["name"] for col in inspector.get_columns("analyses")
            }
            if "summary_json" not in analysis_columns:
                conn.execute(
                    text("ALTER TABLE analyses ADD COLUMN summary_json TEXT")
                )
            # Phase 2: reproducibility pins + staleness (additive only).
            if "policy_version" not in analysis_columns:
                conn.execute(
                    text("ALTER TABLE analyses ADD COLUMN policy_version VARCHAR(128)")
                )
            if "source_curriculum_version" not in analysis_columns:
                conn.execute(
                    text(
                        "ALTER TABLE analyses "
                        "ADD COLUMN source_curriculum_version VARCHAR(64)"
                    )
                )
            if "target_curriculum_version" not in analysis_columns:
                conn.execute(
                    text(
                        "ALTER TABLE analyses "
                        "ADD COLUMN target_curriculum_version VARCHAR(64)"
                    )
                )
            if "evidence_fingerprint" not in analysis_columns:
                conn.execute(
                    text(
                        "ALTER TABLE analyses "
                        "ADD COLUMN evidence_fingerprint VARCHAR(64)"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_analyses_evidence_fingerprint "
                        "ON analyses (evidence_fingerprint)"
                    )
                )
            if "stale" not in analysis_columns:
                conn.execute(
                    text(
                        "ALTER TABLE analyses "
                        "ADD COLUMN stale BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
            if "stale_reason" not in analysis_columns:
                conn.execute(
                    text("ALTER TABLE analyses ADD COLUMN stale_reason TEXT")
                )
            # Phase 3 reproducibility pins (additive only).
            for _col, _ddl in (
                ("source_curriculum_version_id", "INTEGER"),
                ("target_curriculum_version_id", "INTEGER"),
                ("settings_fingerprint", "VARCHAR(64)"),
                ("input_fingerprint", "VARCHAR(64)"),
            ):
                if _col not in analysis_columns:
                    conn.execute(
                        text(f"ALTER TABLE analyses ADD COLUMN {_col} {_ddl}")
                    )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_analyses_input_fingerprint "
                    "ON analyses (input_fingerprint)"
                )
            )
        # Phase 2: evidence document revisions (table comes from create_all;
        # the counter column and the review links are additive).
        if "academic_result_evidence" in inspector.get_table_names():
            ev2_columns = {
                col["name"]
                for col in inspector.get_columns("academic_result_evidence")
            }
            if "current_revision" not in ev2_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence "
                        "ADD COLUMN current_revision INTEGER NOT NULL DEFAULT 1"
                    )
                )
        if "academic_result_evidence_reviews" in inspector.get_table_names():
            rev_columns = {
                col["name"]
                for col in inspector.get_columns("academic_result_evidence_reviews")
            }
            if "evidence_revision_id" not in rev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence_reviews "
                        "ADD COLUMN evidence_revision_id INTEGER "
                        "REFERENCES academic_result_evidence_revisions(id) "
                        "ON DELETE SET NULL"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS "
                        "ix_academic_result_evidence_reviews_evidence_revision_id "
                        "ON academic_result_evidence_reviews (evidence_revision_id)"
                    )
                )
            if "reviewer_user_id" not in rev_columns:
                conn.execute(
                    text(
                        "ALTER TABLE academic_result_evidence_reviews "
                        "ADD COLUMN reviewer_user_id INTEGER "
                        "REFERENCES users(id) ON DELETE SET NULL"
                    )
                )
        if "outcome_mappings" in inspector.get_table_names():
            mapping_columns = {
                col["name"] for col in inspector.get_columns("outcome_mappings")
            }
            if "pair_id" not in mapping_columns:
                conn.execute(
                    text("ALTER TABLE outcome_mappings ADD COLUMN pair_id INTEGER")
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_outcome_mappings_pair_id "
                    "ON outcome_mappings (pair_id)"
                )
            )
        # Phase 4: evolution evidence on analysis pairs (additive only).
        if "analysis_pairs" in inspector.get_table_names():
            pair_columns = {
                col["name"] for col in inspector.get_columns("analysis_pairs")
            }
            if "evolution_json" not in pair_columns:
                conn.execute(
                    text("ALTER TABLE analysis_pairs ADD COLUMN evolution_json TEXT")
                )
        # Candidate exclusion ledger (additive only; the table itself comes
        # from create_all). The bucket column separates rejected pairs from
        # "needs more data" hypotheses.
        if "analysis_pair_exclusions" in inspector.get_table_names():
            exclusion_columns = {
                col["name"]
                for col in inspector.get_columns("analysis_pair_exclusions")
            }
            if "bucket" not in exclusion_columns:
                conn.execute(
                    text(
                        "ALTER TABLE analysis_pair_exclusions "
                        "ADD COLUMN bucket VARCHAR(16) NOT NULL DEFAULT 'rejected'"
                    )
                )
        # Detailed-syllabus tables (create_all); additive column for builds
        # that created the table before textbooks_text existed.
        if "syllabus_courses" in inspector.get_table_names():
            syllabus_columns = {
                col["name"] for col in inspector.get_columns("syllabus_courses")
            }
            if "textbooks_text" not in syllabus_columns:
                conn.execute(
                    text("ALTER TABLE syllabus_courses ADD COLUMN textbooks_text TEXT")
                )
            # Phase 2: explicit prerequisite status on syllabus courses
            # (additive, idempotent). Existing rows with documented text are
            # 'listed'; rows without text stay 'unknown' (never assumed none).
            if "prerequisite_status" not in syllabus_columns:
                conn.execute(
                    text(
                        "ALTER TABLE syllabus_courses ADD COLUMN "
                        "prerequisite_status VARCHAR(16) NOT NULL DEFAULT 'unknown'"
                    )
                )
                conn.execute(
                    text(
                        "UPDATE syllabus_courses SET prerequisite_status = 'listed' "
                        "WHERE prerequisites_text IS NOT NULL "
                        "AND TRIM(prerequisites_text) <> ''"
                    )
                )
        # Explicit document authority on curriculum structure sources
        # (additive only; legacy rows keep NULL = unknown, never official).
        if "curriculum_sources" in inspector.get_table_names():
            _src_columns = {
                col["name"] for col in inspector.get_columns("curriculum_sources")
            }
            if "authority_class" not in _src_columns:
                conn.execute(
                    text(
                        "ALTER TABLE curriculum_sources "
                        "ADD COLUMN authority_class VARCHAR(64)"
                    )
                )
        # Phase 3 config lifecycle (additive only; legacy rows stay active).
        for _tbl in ("competency_requirements", "recovery_resources"):
            if _tbl in inspector.get_table_names():
                _cols = {c["name"] for c in inspector.get_columns(_tbl)}
                if "is_active" not in _cols:
                    conn.execute(
                        text(
                            f"ALTER TABLE {_tbl} ADD COLUMN is_active "
                            "BOOLEAN NOT NULL DEFAULT 1"
                        )
                    )
        # Phase 6 recovery-resource applicability (additive only). Legacy
        # rows remain institution/programme/curriculum agnostic and keep
        # their existing production provenance; demo rows stay excluded by
        # the existing illustrative flag.
        if "recovery_resources" in inspector.get_table_names():
            _resource_columns = {
                c["name"] for c in inspector.get_columns("recovery_resources")
            }
            for _col, _ddl in (
                ("institution", "VARCHAR(255)"),
                ("programme", "VARCHAR(255)"),
                ("curriculum_version_id", "INTEGER REFERENCES curriculum_versions(id) ON DELETE SET NULL"),
                ("authority_class", "VARCHAR(64) NOT NULL DEFAULT 'institution_configured'"),
            ):
                if _col not in _resource_columns:
                    conn.execute(
                        text(
                            f"ALTER TABLE recovery_resources ADD COLUMN {_col} {_ddl}"
                        )
                    )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_recovery_resources_curriculum_version_id "
                    "ON recovery_resources (curriculum_version_id)"
                )
            )
        # Soft-delete / archival marker for student cases (additive only).
        # Archiving never removes dependent rows; only the separately
        # authorised purge endpoint does.
        if "student_cases" in inspector.get_table_names() and "archived_at" not in case_columns:
            conn.execute(
                text("ALTER TABLE student_cases ADD COLUMN archived_at DATETIME")
            )
        # Phase 6: optional student pathway preference note (additive only).
        if "student_cases" in inspector.get_table_names() and "pathway_preference_note" not in case_columns:
            conn.execute(
                text("ALTER TABLE student_cases ADD COLUMN pathway_preference_note TEXT")
            )
        # Phase 3 explicit curriculum pins (additive only; legacy NULLs stay
        # unpinned until the reliable-association backfill pins them).
        if "student_cases" in inspector.get_table_names():
            for _col, _ddl in (
                ("source_curriculum_version_id", "INTEGER"),
                ("target_curriculum_version_id", "INTEGER"),
                (
                    "curriculum_pin_status",
                    "VARCHAR(16) NOT NULL DEFAULT 'unpinned'",
                ),
                ("curriculum_pin_note", "TEXT"),
            ):
                if _col not in case_columns:
                    conn.execute(
                        text(f"ALTER TABLE student_cases ADD COLUMN {_col} {_ddl}")
                    )
        # Phase 1 application lifecycle (additive only; legacy rows stay NULL).
        if "student_cases" in inspector.get_table_names() and "user_id" not in case_columns:
            conn.execute(
                text(
                    "ALTER TABLE student_cases "
                    "ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE SET NULL"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_student_cases_user_id "
                    "ON student_cases (user_id)"
                )
            )
        if "student_cases" in inspector.get_table_names() and "assigned_faculty_id" not in case_columns:
            conn.execute(
                text(
                    "ALTER TABLE student_cases ADD COLUMN assigned_faculty_id INTEGER"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_student_cases_assigned_faculty_id "
                    "ON student_cases (assigned_faculty_id)"
                )
            )
        if "student_cases" in inspector.get_table_names() and "correction_reason" not in case_columns:
            conn.execute(
                text("ALTER TABLE student_cases ADD COLUMN correction_reason TEXT")
            )
        # Phase 3: explicit approver permission (additive only). The role
        # alone never grants publication authority — the flag must be set.
        if "users" in inspector.get_table_names():
            user_columns = {col["name"] for col in inspector.get_columns("users")}
            if "can_approve" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users "
                        "ADD COLUMN can_approve BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
            # Phase 6 pre-merge: temporary-credential flag (additive only).
            if "must_change_password" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users "
                        "ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
        # Phase 3: faculty-linked bridge task criteria (additive only).
        # Verified state stays DERIVED from the append-only assessment
        # history, so no verification column is ever added or backfilled.
        if "recovery_items" in inspector.get_table_names():
            item_columns = {col["name"] for col in inspector.get_columns("recovery_items")}
            if "assessment_criteria" not in item_columns:
                conn.execute(
                    text("ALTER TABLE recovery_items ADD COLUMN assessment_criteria TEXT")
                )
            if "mandatory" not in item_columns:
                conn.execute(
                    text(
                        "ALTER TABLE recovery_items "
                        "ADD COLUMN mandatory BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
        # Phase 7: recovery plan authorization + revision lineage (additive
        # only; legacy plans stay 'proposed' with NULL lineage). The
        # pathway_selections table itself comes from create_all.
        if "recovery_plans" in inspector.get_table_names():
            plan_columns = {col["name"] for col in inspector.get_columns("recovery_plans")}
            for _col, _ddl in (
                ("authorized_by", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
                ("authorized_by_username", "VARCHAR(128)"),
                ("authorized_at", "DATETIME"),
                ("supersedes_id", "INTEGER REFERENCES recovery_plans(id) ON DELETE SET NULL"),
                ("pathway_selection_id", "INTEGER REFERENCES pathway_selections(id) ON DELETE SET NULL"),
                ("generation_fingerprint", "VARCHAR(64)"),
            ):
                if _col not in plan_columns:
                    conn.execute(
                        text(f"ALTER TABLE recovery_plans ADD COLUMN {_col} {_ddl}")
                    )
        if "pathway_selections" in inspector.get_table_names():
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_pathway_selections_active_case "
                    "ON pathway_selections (case_id) "
                    "WHERE selection_status = 'selected'"
                )
            )
        # Phase 3: at most ONE terminal (approved|declined) decision per case.
        # Duplicate or concurrent publish requests hit this index and leave
        # exactly one published decision. (Table itself comes from create_all.)
        if "final_decisions" in inspector.get_table_names():
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_final_decisions_terminal_case "
                    "ON final_decisions (case_id) "
                    "WHERE decision IN ('approved','declined') "
                    "AND published_at IS NOT NULL"
                )
            )
        # Backfill: explicit text that is not an ambiguous placeholder was
        # historically treated as a listed prerequisite set. Ambiguous
        # placeholders (e.g. bare 'N/A') stay 'unknown' — never 'confirmed_none'.
        conn.execute(
            text(
                """
                UPDATE course_versions
                SET prerequisite_status = 'listed'
                WHERE prerequisite_status = 'unknown'
                  AND prerequisites_text IS NOT NULL
                  AND TRIM(prerequisites_text) != ''
                  AND LOWER(TRIM(prerequisites_text)) NOT IN
                      ('n/a', 'na', 'n.a.', '-', '--', '?')
                """
            )
        )
