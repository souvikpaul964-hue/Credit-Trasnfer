"""Regression tests: case deletion must never destroy marksheet evidence.

Covers the incident where ``DELETE /api/students/{id}`` cascaded through
``StudentCase.records -> AcademicRecord.evidence`` and erased 24 evidence rows.
"""
from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from app.services.credit_metrics import compute_case_credit_metrics
from app.services.evidence_restore import (
    EvidenceRestoreError,
    build_expected_rows,
    restore_evidence,
)
from app.services.records_summary import compute_records_summary

MARKSHEET_CODE = "HSMCD101"


def _payload(record_id: int, *, grade: str = "A", credit: float = 3.0) -> dict:
    return {
        "academic_record_id": record_id,
        "course_code": MARKSHEET_CODE,
        "course_name": "COMMUNICATION SKILLS",
        "semester_number": 1,
        "academic_year": "2023-2024",
        "exam_name": "FIRST YEAR FIRST SEMESTER EXAMINATION OF 2023-2024 (Regular Mode)",
        "semester_result": "PP",
        "letter_grade": grade,
        "grade_point": 8.0,
        "marks_obtained": None,
        "marks_full": None,
        "credit_earned": credit,
        "credit_points": 24.0,
        "pass_status": "pass",
        "source_filename": "marksheet_2023_sem1.pdf",
        "source_page": 1,
    }


def _case_with_evidence(env, *, credits=3.0, verified=True):
    """A case with one source record (marksheet-matched offering) + evidence."""
    from app.models import AcademicResultEvidence

    case = env["make_case"]()
    record, _cv = env["add_version"](
        case,
        code=MARKSHEET_CODE,
        title="Communication Skills",
        role="source",
        credits=credits,
        verified=verified,
        course_type="Theory",
    )
    env["db"].flush()
    report = restore_evidence(
        env["db"], case.id, dry_run=False, rows=[_payload(record.id, credit=credits)]
    )
    assert report["created"] == 1
    assert (
        env["db"].query(AcademicResultEvidence)
        .filter_by(academic_record_id=record.id)
        .count()
        == 1
    )
    return case, record


def _counts(db, case_id):
    from sqlalchemy import select

    from app.models import AcademicRecord, AcademicResultEvidence, StudentCase

    rec_ids = [r.id for r in db.query(AcademicRecord).filter_by(case_id=case_id)]
    ev = (
        db.query(AcademicResultEvidence)
        .filter(AcademicResultEvidence.academic_record_id.in_(rec_ids))
        .count()
        if rec_ids
        else 0
    )
    row = db.execute(
        select(StudentCase.id, StudentCase.archived_at).where(StudentCase.id == case_id)
    ).first()
    if row is None:
        # Row removed (purge): drop the stale identity-map instance so the
        # session never tries to refresh a deleted StudentCase. Read the
        # identity key from the instance state — never via an attribute, which
        # would trigger a refresh and raise ObjectDeletedError.
        from sqlalchemy import inspect as sa_inspect

        for obj in list(db):
            if not isinstance(obj, StudentCase):
                continue
            try:
                ident = sa_inspect(obj).identity
            except Exception:
                ident = None
            if ident is not None and ident[0] == case_id:
                db.expunge(obj)
        return {"case": 0, "archived": False, "records": len(rec_ids), "evidence": ev}
    return {
        "case": 1,
        "archived": row.archived_at is not None,
        "records": len(rec_ids),
        "evidence": ev,
    }


# --------------------------------------------------------------------------
# 1. Deleting / archiving a case must not destroy evidence
# --------------------------------------------------------------------------
def test_delete_archives_case_and_preserves_evidence(client, env):
    case, record = _case_with_evidence(env)
    db = env["db"]
    before = _counts(db, case.id)
    assert before == {"case": 1, "archived": False, "records": 1, "evidence": 1}

    r = client.delete(f"/api/students/{case.id}")
    assert r.status_code == 204

    db.expire_all()
    after = _counts(db, case.id)
    assert after["case"] == 1, "case must still exist after DELETE"
    assert after["archived"] is True, "DELETE must archive, not remove"
    assert after["records"] == before["records"], "academic records destroyed"
    assert after["evidence"] == before["evidence"], "marksheet evidence destroyed"


def test_delete_is_idempotent_and_keeps_evidence(client, env):
    case, _ = _case_with_evidence(env)
    assert client.delete(f"/api/students/{case.id}").status_code == 204
    assert client.delete(f"/api/students/{case.id}").status_code == 204
    env["db"].expire_all()
    assert _counts(env["db"], case.id)["evidence"] == 1


def test_archive_endpoint_reports_archived_flag(client, env):
    case, _ = _case_with_evidence(env)
    body = client.post(f"/api/students/{case.id}/archive").json()
    assert body["archived"] is True and body["archived_at"] is not None
    listed = client.get(f"/api/students/{case.id}").json()
    assert listed["archived"] is True
    active = client.get("/api/students", params={"archived": "false"}).json()
    assert all(not c["archived"] for c in active)
    assert case.id not in [c["id"] for c in active]
    archived = client.get("/api/students", params={"archived": "true"}).json()
    assert case.id in [c["id"] for c in archived]
    everything = client.get("/api/students").json()
    assert case.id in [c["id"] for c in everything], "default list must be unchanged"


# --------------------------------------------------------------------------
# 2. Records and evidence stay recoverable
# --------------------------------------------------------------------------
def test_unarchive_restores_full_visibility(client, env):
    from app.models import AcademicResultEvidence

    case, record = _case_with_evidence(env)
    db = env["db"]

    client.delete(f"/api/students/{case.id}")
    db.expire_all()
    assert _counts(db, case.id)["evidence"] == 1
    # still readable while archived
    graded = [r for r in compute_records_summary(db, case.id)["sections"]["credit_bearing"]["rows"]
              if r.get("letter_grade")]
    assert len(graded) == 1, "evidence must stay readable on an archived case"

    body = client.post(f"/api/students/{case.id}/unarchive").json()
    assert body["archived"] is False and body["archived_at"] is None
    db.expire_all()
    after = _counts(db, case.id)
    assert after == {"case": 1, "archived": False, "records": 1, "evidence": 1}
    assert (
        db.query(AcademicResultEvidence).filter_by(academic_record_id=record.id).count() == 1
    )


def test_archived_case_keeps_records_in_records_api(client, env):
    case, _ = _case_with_evidence(env)
    client.delete(f"/api/students/{case.id}")
    payload = client.get(
        "/api/credits/records-summary", params={"case_id": case.id}
    ).json()
    rows = [r for sec in payload["sections"].values() for r in sec["rows"]]
    assert len(rows) == 1
    assert rows[0]["letter_grade"] == "A", "evidence lost from the records summary"
    assert rows[0]["source_filename"] == "marksheet_2023_sem1.pdf"


# --------------------------------------------------------------------------
# 3. Explicit purge is a separate, protected operation
# --------------------------------------------------------------------------
def test_purge_enabled_by_default(client, env, monkeypatch):
    """Delete works out of the box: purge is on unless explicitly switched off."""
    monkeypatch.delenv("ACADEMIC_ALLOW_CASE_PURGE", raising=False)
    case, _ = _case_with_evidence(env)
    db = env["db"]
    # Capture the plain id before the row is destroyed.
    case_id, case_code = case.id, case.case_code

    status = client.get("/api/system/status").json()
    assert status["case_purge_enabled"] is True
    assert status["case_purge_env_flag"] == "ACADEMIC_ALLOW_CASE_PURGE"

    r = client.post(
        f"/api/students/{case_id}/purge",
        json={"confirm_case_code": case_code, "purge_scope": "permanent"},
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    assert _counts(db, case_id)["case"] == 0


def test_purge_can_be_switched_off(client, env, monkeypatch):
    monkeypatch.setenv("ACADEMIC_ALLOW_CASE_PURGE", "0")
    case, _ = _case_with_evidence(env)
    db = env["db"]

    r = client.post(
        f"/api/students/{case.id}/purge",
        json={"confirm_case_code": case.case_code, "purge_scope": "permanent"},
    )
    assert r.status_code == 403, r.text
    assert "purge is disabled" in r.json()["detail"].lower()
    db.expire_all()
    assert _counts(db, case.id)["evidence"] == 1

    status = client.get("/api/system/status").json()
    assert status["case_purge_enabled"] is False
    assert status["case_purge_env_flag"] == "ACADEMIC_ALLOW_CASE_PURGE"


def test_purge_requires_exact_case_code_and_scope(client, env, monkeypatch):
    monkeypatch.setenv("ACADEMIC_ALLOW_CASE_PURGE", "true")
    case, _ = _case_with_evidence(env)
    db = env["db"]

    wrong_code = client.post(
        f"/api/students/{case.id}/purge",
        json={"confirm_case_code": "WRONG", "purge_scope": "permanent"},
    )
    assert wrong_code.status_code == 400
    assert "confirm_case_code" in wrong_code.json()["detail"]

    wrong_scope = client.post(
        f"/api/students/{case.id}/purge",
        json={"confirm_case_code": case.case_code, "purge_scope": "maybe"},
    )
    assert wrong_scope.status_code == 400
    assert "purge_scope" in wrong_scope.json()["detail"]

    missing = client.post(f"/api/students/{case.id}/purge", json={})
    assert missing.status_code == 422, "both acknowledgement fields are mandatory"

    db.expire_all()
    assert _counts(db, case.id) == {"case": 1, "archived": False, "records": 1, "evidence": 1}


def test_normal_operations_cannot_purge(client, env, monkeypatch):
    """With the flag ON, ordinary API calls still cannot destroy evidence."""
    monkeypatch.setenv("ACADEMIC_ALLOW_CASE_PURGE", "true")
    case, _ = _case_with_evidence(env)
    db = env["db"]

    assert client.delete(f"/api/students/{case.id}").status_code == 204
    assert client.patch(f"/api/students/{case.id}", json={"status": "closed"}).status_code == 200
    assert client.post(f"/api/students/{case.id}/archive").status_code == 200

    db.expire_all()
    assert _counts(db, case.id)["evidence"] == 1


def test_authorised_purge_removes_everything_consistently(client, env, monkeypatch):
    monkeypatch.setenv("ACADEMIC_ALLOW_CASE_PURGE", "true")
    case, record = _case_with_evidence(env)
    db = env["db"]
    # Capture plain values before the row is destroyed.
    case_id, case_code = case.id, case.case_code

    r = client.post(
        f"/api/students/{case_id}/purge",
        json={"confirm_case_code": case_code, "purge_scope": "permanent"},
    )
    assert r.status_code == 200, r.text
    purged = r.json()["purged"]
    assert purged["case_code"] == case_code
    assert purged["academic_records"] == 1
    assert purged["academic_result_evidence"] == 1

    db.expire_all()
    assert _counts(db, case_id) == {"case": 0, "archived": False, "records": 0, "evidence": 0}
    assert client.get(f"/api/students/{case_id}").status_code == 404


# --------------------------------------------------------------------------
# 4. Evidence restoration is idempotent
# --------------------------------------------------------------------------
def test_restore_is_idempotent_per_case(client, env):
    from app.models import AcademicResultEvidence, PreliminaryGrade

    case = env["make_case"]()
    record, _cv = env["add_version"](
        case,
        code=MARKSHEET_CODE,
        title="Communication Skills",
        role="source",
        credits=3.0,
        verified=True,
        course_type="Theory",
    )
    # Per-case transcription row (the only restore source now — no global file).
    env["db"].add(
        PreliminaryGrade(
            case_id=case.id,
            academic_record_id=record.id,
            course_code=MARKSHEET_CODE,
            grade="A",
            source="office_entry",
            printed_credit=3.0,
            semester_number=1,
        )
    )
    env["db"].flush()
    db = env["db"]

    rows, unmatched = build_expected_rows(db, case.id)
    # Only this case's own preliminary entry exists, so exactly one row matches.
    assert len(rows) == 1, "the single per-case subject must match"
    assert rows[0]["course_code"] == MARKSHEET_CODE
    assert unmatched == []

    first = restore_evidence(db, case.id, dry_run=False)
    assert first["created"] == 1 and first["matched"] == 1

    second = restore_evidence(db, case.id, dry_run=False)
    assert second["created"] == 0, "second run must not create anything"
    assert second["already_present"] == 1

    third = restore_evidence(db, case.id, dry_run=True)
    assert third["to_create"] == 0 and third["created"] == 0

    assert db.query(AcademicResultEvidence).filter_by(academic_record_id=rows[0]["academic_record_id"]).count() == 1


def test_dry_run_writes_nothing(client, env):
    from app.models import AcademicResultEvidence, PreliminaryGrade

    case = env["make_case"]()
    record, _cv = env["add_version"](
        case, code=MARKSHEET_CODE, title="Communication Skills",
        role="source", credits=3.0, course_type="Theory",
    )
    env["db"].add(
        PreliminaryGrade(
            case_id=case.id,
            academic_record_id=record.id,
            course_code=MARKSHEET_CODE,
            grade="A",
            source="office_entry",
            printed_credit=3.0,
            semester_number=1,
        )
    )
    env["db"].flush()
    # Baseline-relative (shared session DB may hold other modules' rows):
    # a dry run must not change the evidence count at all.
    before = env["db"].query(AcademicResultEvidence).count()
    report = restore_evidence(env["db"], case.id, dry_run=True)
    assert report["dry_run"] is True and report["to_create"] == 1
    assert env["db"].query(AcademicResultEvidence).count() == before
    env["db"].rollback()


# --------------------------------------------------------------------------
# 5. Duplicate evidence cannot be created
# --------------------------------------------------------------------------
def test_duplicate_evidence_row_rejected_by_database(client, env):
    from app.models import AcademicResultEvidence

    _case_with_evidence(env)
    db = env["db"]
    existing = db.query(AcademicResultEvidence).first()
    assert existing is not None

    db.add(
        AcademicResultEvidence(
            academic_record_id=existing.academic_record_id,
            course_code=MARKSHEET_CODE,
            letter_grade="B",
            pass_status="pass",
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_restore_never_duplicates_existing_evidence(client, env):
    from app.models import AcademicResultEvidence

    case, record = _case_with_evidence(env)
    db = env["db"]
    before = db.query(AcademicResultEvidence).count()

    report = restore_evidence(db, case.id, dry_run=False, rows=[_payload(record.id)])
    assert report["created"] == 0 and report["already_present"] == 1
    assert db.query(AcademicResultEvidence).count() == before


# --------------------------------------------------------------------------
# 6. Invalid academic_record_id references are rejected
# --------------------------------------------------------------------------
def test_unknown_record_id_is_rejected(client, env):
    case, record = _case_with_evidence(env)
    db = env["db"]
    from app.models import AcademicResultEvidence

    before = db.query(AcademicResultEvidence).count()
    with pytest.raises(EvidenceRestoreError) as exc:
        restore_evidence(db, case.id, dry_run=False, rows=[_payload(999999)])
    assert "does not exist" in str(exc.value)
    # nothing was written (baseline-relative; this record keeps its 1 row)
    assert db.query(AcademicResultEvidence).count() == before
    assert (
        db.query(AcademicResultEvidence)
        .filter_by(academic_record_id=record.id)
        .count()
        == 1
    )


def test_record_from_another_case_is_rejected(client, env):
    case_a, _ = _case_with_evidence(env)
    case_b, rec_b = _case_with_evidence(env)
    db = env["db"]
    with pytest.raises(EvidenceRestoreError) as exc:
        restore_evidence(db, case_a.id, dry_run=False, rows=[_payload(rec_b.id)])
    assert "belongs to case" in str(exc.value)


def test_target_role_record_is_rejected(client, env):
    case = env["make_case"]()
    target, _cv = env["add_version"](
        case, code="TGT-1", title="Target Course", role="target",
        credits=3.0, course_type="Theory",
    )
    env["db"].flush()
    with pytest.raises(EvidenceRestoreError) as exc:
        restore_evidence(env["db"], case.id, dry_run=False, rows=[_payload(target.id)])
    assert "role" in str(exc.value)


def test_duplicate_ids_in_payload_are_rejected(client, env):
    case, record = _case_with_evidence(env)
    row = _payload(record.id)
    with pytest.raises(EvidenceRestoreError) as exc:
        restore_evidence(env["db"], case.id, dry_run=False, rows=[row, dict(row)])
    assert "duplicate" in str(exc.value)


# --------------------------------------------------------------------------
# 7. Existing credit calculations remain correct
# --------------------------------------------------------------------------
def test_credit_calcs_survive_archive_cycle(client, env, established_grading_scale):
    case = env["make_case"]()
    src, _ = env["add_version"](
        case, code=MARKSHEET_CODE, title="Communication Skills",
        role="source", credits=3.0, verified=True, course_type="Theory",
    )
    env["add_version"](
        case, code="AUD-X", title="Yoga and Sports", role="source",
        credits=0.0, verified=True, is_audit=True, component_kind="audit",
        course_type="AUC",
    )
    env["add_version"](
        case, code="TGT-1", title="Target Theory", role="target",
        credits=4.0, course_type="Theory",
    )
    env["add_version"](
        case, code="TGT-AUD", title="Yoga and Sports", role="target",
        credits=0.0, is_audit=True, component_kind="audit", course_type="AUC",
    )
    env["db"].flush()
    db = env["db"]
    restore_evidence(db, case.id, dry_run=False, rows=[_payload(src.id)])

    before = compute_case_credit_metrics(db, case.id)
    assert before["metrics"]["source_curriculum_credits"]["value"] == 3.0
    assert before["metrics"]["verified_earned_credits"]["value"] == 3.0
    assert before["metrics"]["target_requirement_credits"]["value"] == 4.0
    assert before["metrics"]["zero_credit_audit_requirements"]["value"] == 1
    assert before["counts"]["source_zero_credit_audit"] == 1
    assert before["counts"]["target_zero_credit_audit"] == 1
    assert before["counts"]["classification_review_records"] == 0
    # no automatic approval of any kind
    assert before["metrics"]["potential_transferable_credits"]["value"] == 0.0
    assert before["metrics"]["faculty_approved_transferable_credits"]["value"] == 0.0

    assert client.delete(f"/api/students/{case.id}").status_code == 204
    db.expire_all()

    after = compute_case_credit_metrics(db, case.id)
    assert after["metrics"]["verified_earned_credits"]["value"] == 3.0
    assert after["metrics"]["source_curriculum_credits"]["value"] == 3.0
    assert after["metrics"]["target_requirement_credits"]["value"] == 4.0
    assert after["metrics"]["potential_transferable_credits"]["value"] == 0.0
    assert after["metrics"]["faculty_approved_transferable_credits"]["value"] == 0.0

    client.post(f"/api/students/{case.id}/unarchive")
    db.expire_all()
    final = compute_case_credit_metrics(db, case.id)
    assert final["metrics"]["verified_earned_credits"]["value"] == 3.0
    assert final["counts"] == after["counts"]


# --------------------------------------------------------------------------
# Phase 4: the supporting note must never claim evidence that does not exist
# --------------------------------------------------------------------------
def test_metric_note_never_claims_evidence_when_table_is_empty(client, env):
    case = env["make_case"]()
    env["add_version"](
        case, code=MARKSHEET_CODE, title="Communication Skills",
        role="source", credits=3.0, verified=True, course_type="Theory",
    )
    env["db"].flush()
    m = compute_case_credit_metrics(env["db"], case.id)

    assert m["metrics"]["verified_earned_credits"]["value"] == 0.0
    note = m["supporting"]["unverified_earned_credits_note"]
    assert "Pass evidence exists" not in note, "false claim with an empty evidence table"
    assert "No examination evidence is stored" in note
    assert "empty for this case" in note
    cov = m["supporting"]["evidence_coverage"]
    assert cov == {
        "credit_bearing_source_records": 1,
        "records_with_evidence": 0,
        "records_with_pass_evidence": 0,
        "records_without_evidence": 1,
    }


def test_metric_note_reports_actual_state_when_evidence_is_unverified(client, env):
    case, record = _case_with_evidence(env, verified=False)
    m = compute_case_credit_metrics(env["db"], case.id)

    assert m["metrics"]["verified_earned_credits"]["value"] == 0.0
    assert m["supporting"]["earned_credits_on_unverified_records"] == 3.0
    note = m["supporting"]["unverified_earned_credits_note"]
    assert "not verified" in note
    cov = m["supporting"]["evidence_coverage"]
    assert cov["records_with_evidence"] == 1 and cov["records_without_evidence"] == 0


def test_metric_note_reports_verified_state_when_all_evidence_present(client, env, established_grading_scale):
    case, record = _case_with_evidence(env, verified=True)
    m = compute_case_credit_metrics(env["db"], case.id)

    assert m["metrics"]["verified_earned_credits"]["value"] == 3.0
    note = m["supporting"]["unverified_earned_credits_note"]
    assert "are verified" in note
    assert "Pass evidence exists on these source records, but" not in note
    assert (
        m["supporting"]["evidence_coverage"]["records_with_pass_evidence"] == 1
    )


def test_metric_note_warns_about_partial_evidence(client, env):
    from app.models import AcademicResultEvidence

    case = env["make_case"]()
    with_ev, _ = env["add_version"](
        case, code=MARKSHEET_CODE, title="Communication Skills",
        role="source", credits=3.0, verified=True, course_type="Theory",
    )
    env["add_version"](
        case, code="BSCD101", title="Semiconductor Physics",
        role="source", credits=3.0, verified=True, course_type="Theory",
    )
    env["db"].flush()
    db = env["db"]
    before = db.query(AcademicResultEvidence).count()
    restore_evidence(db, case.id, dry_run=False, rows=[_payload(with_ev.id)])
    assert db.query(AcademicResultEvidence).count() == before + 1

    m = compute_case_credit_metrics(db, case.id)
    cov = m["supporting"]["evidence_coverage"]
    assert cov["credit_bearing_source_records"] == 2
    assert cov["records_with_evidence"] == 1
    assert cov["records_without_evidence"] == 1
    note = m["supporting"]["unverified_earned_credits_note"]
    assert "1 of 2" in note
    assert "no stored evidence" in note
