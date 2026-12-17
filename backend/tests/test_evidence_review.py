"""Course-wise evidence review: states, audit trail, idempotency, conflicts.

Focused tests for the Academic Records evidence-review workflow:
marksheet_transcribed -> human_reviewed / rejected / institution_verified,
explicit attestation only, append-only audit trail, idempotent submissions,
refused conflicting decisions, no automatic record verification, unchanged
verified_pass_state gate, and the Eq.5 evidence-backed selection list.
"""
from __future__ import annotations

import pytest

from app.services.evidence_review import (
    STATE_HUMAN,
    STATE_INSTITUTION,
    STATE_REJECTED,
    STATE_TRANSCRIBED,
    EvidenceReviewError,
    attest_institution,
    human_review,
    review_workspace,
)
from app.services.grade_evidence import verified_pass_state


def _case_with_evidence(env, *, verified=False, role="source", code="EV101"):
    from app.models import (
        AcademicRecord,
        AcademicResultEvidence,
        Course,
        CourseVersion,
        StudentCase,
    )

    db = env["db"]
    import uuid

    tag = uuid.uuid4().hex[:8]
    case = StudentCase(
        case_code=f"EV-{tag}",
        name_or_alias="Evidence Review Test",
        previous_institution="EV Previous",
        target_institution="EV Target",
        programme="B.Tech CS",
        is_illustrative_demo=True,
    )
    db.add(case)
    db.flush()
    course = Course(course_code=code, title="Reviewed Course", institution="EV Previous")
    db.add(course)
    db.flush()
    cv = CourseVersion(
        course_id=course.id,
        version_label="2023",
        credits=3.0,
        total_workload_hours=90.0,
        curriculum_version="BW-2023",
        prerequisite_status="unknown",
    )
    db.add(cv)
    db.flush()
    rec = AcademicRecord(
        case_id=case.id, course_version_id=cv.id, role=role, verified=verified
    )
    db.add(rec)
    db.flush()
    ev = AcademicResultEvidence(
        academic_record_id=rec.id,
        course_code=code,
        course_name="Reviewed Course",
        semester_number=1,
        academic_year="2023-2024",
        letter_grade="A",
        grade_point=8,
        credit_earned=3.0,
        pass_status="pass",
        source_filename="marksheet_2023_sem1.pdf",
        source_page=None,
        provenance="marksheet-transcribed",
        verification_state=STATE_TRANSCRIBED,
        source_pdf_path="data/marksheet/2023_sem1/marksheet_2023_sem1.pdf",
        source_pdf_sha256="abc123def456",
        imported_by="pytest importer",
    )
    db.add(ev)
    db.commit()
    return case, rec, ev


def test_human_review_sets_state_and_appends_audit(env):
    case, rec, ev = _case_with_evidence(env)
    db = env["db"]
    res = human_review(db, rec.id, "Dr Reviewer", "checked against PDF page 1")
    assert res["state"] == STATE_HUMAN
    assert res["previous_state"] == STATE_TRANSCRIBED
    db.refresh(ev)
    assert ev.verification_state == STATE_HUMAN
    assert ev.reviewed_by == "Dr Reviewer"
    assert ev.reviewed_at is not None
    assert ev.attested_by is None  # human review is NOT institutional verification
    ws = review_workspace(db, case.id)
    row = ws["rows"][0]
    assert row["state"] == STATE_HUMAN
    assert len(row["audit"]) == 1
    audit = row["audit"][0]
    assert audit["reviewer"] == "Dr Reviewer"
    assert audit["decision"] == STATE_HUMAN
    assert "marksheet_2023_sem1.pdf" in (audit["evidence_reference"] or "")
    assert audit["resulting_state"] == STATE_HUMAN
    # review never verifies the academic record
    db.refresh(rec)
    assert rec.verified is False


def test_review_is_idempotent_and_audit_trail_is_append_only(env):
    case, rec, ev = _case_with_evidence(env)
    db = env["db"]
    human_review(db, rec.id, "Dr Reviewer")
    res2 = human_review(db, rec.id, "Dr Reviewer")
    assert res2["status"] == "already_recorded"
    ws = review_workspace(db, case.id)
    assert len(ws["rows"][0]["audit"]) == 1
    # a different reviewer recording the same decision is a new, audited entry
    human_review(db, rec.id, "Second Reviewer")
    ws = review_workspace(db, case.id)
    assert len(ws["rows"][0]["audit"]) == 2


def test_rejection_and_conflicting_decisions(env):
    case, rec, ev = _case_with_evidence(env)
    db = env["db"]
    res = human_review(db, rec.id, "Dr Reviewer", "credit mismatch", decision="rejected")
    assert res["state"] == STATE_REJECTED
    db.refresh(ev)
    assert ev.verification_state == STATE_REJECTED
    # a reviewer may overturn a rejection
    res2 = human_review(db, rec.id, "Dr Reviewer")
    assert res2["state"] == STATE_HUMAN
    # institution attestation is refused once the state is institution_verified
    attest_institution(db, rec.id, "Registrar", "Brainware University", "ATT-001")
    with pytest.raises(EvidenceReviewError):
        human_review(db, rec.id, "Dr Reviewer")
    with pytest.raises(EvidenceReviewError):
        human_review(db, rec.id, "Dr Reviewer", decision="rejected")


def test_institution_attestation_requires_explicit_authority(env):
    case, rec, ev = _case_with_evidence(env)
    db = env["db"]
    with pytest.raises(EvidenceReviewError):
        attest_institution(db, rec.id, "Registrar", "Brainware University", "")
    res = attest_institution(
        db, rec.id, "Registrar", "Brainware University", "ATT-001", "verified with registrar copy"
    )
    assert res["state"] == STATE_INSTITUTION
    db.refresh(ev)
    assert ev.verification_state == STATE_INSTITUTION
    assert ev.attested_by == "Registrar"
    assert ev.attested_institution == "Brainware University"
    assert ev.attestation_reference == "ATT-001"
    # duplicate attestation is idempotent, a different reference conflicts
    again = attest_institution(db, rec.id, "Registrar", "Brainware University", "ATT-001")
    assert again["status"] == "already_recorded"
    with pytest.raises(EvidenceReviewError):
        attest_institution(db, rec.id, "Registrar", "Brainware University", "ATT-002")


def test_pass_state_gate_is_unchanged_by_review(env):
    case, rec, ev = _case_with_evidence(env)
    db = env["db"]
    human_review(db, rec.id, "Dr Reviewer")
    db.refresh(rec)
    passed, basis = verified_pass_state(rec, rec.course_version, rec.evidence)
    assert passed is False
    assert basis == "record unverified"
    # explicit record verification (existing gate) unlocks it — no gate change
    rec.verified = True
    db.commit()
    db.refresh(rec)
    passed, basis = verified_pass_state(rec, rec.course_version, rec.evidence)
    assert passed is True
    assert "printed pass grade" in basis


def test_target_records_cannot_be_reviewed(env):
    case, rec, ev = _case_with_evidence(env, role="target")
    db = env["db"]
    with pytest.raises(EvidenceReviewError):
        human_review(db, rec.id, "Dr Reviewer")


def test_records_without_evidence_are_not_reviewable(env):
    from app.models import AcademicRecord, Course, CourseVersion, StudentCase

    db = env["db"]
    import uuid

    tag = uuid.uuid4().hex[:8]
    case = StudentCase(
        case_code=f"EV-NO-{tag}",
        name_or_alias="No Evidence",
        previous_institution="EV Previous",
        target_institution="EV Target",
        programme="B.Tech CS",
        is_illustrative_demo=True,
    )
    db.add(case)
    db.flush()
    course = Course(course_code="AUDX", title="Audit", institution="EV Previous")
    db.add(course)
    db.flush()
    cv = CourseVersion(
        course_id=course.id,
        version_label="2023",
        credits=0.0,
        total_workload_hours=0.0,
        curriculum_version="BW-2023",
        prerequisite_status="unknown",
    )
    db.add(cv)
    db.flush()
    rec = AcademicRecord(case_id=case.id, course_version_id=cv.id, role="source")
    db.add(rec)
    db.commit()
    with pytest.raises(EvidenceReviewError):
        human_review(db, rec.id, "Dr Reviewer")
    ws = review_workspace(db, case.id)
    assert ws["rows"][0]["has_evidence"] is False
    assert ws["rows"][0]["state"] == "none"
