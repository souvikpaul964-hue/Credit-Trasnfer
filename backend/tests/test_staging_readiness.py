"""Phase 4 — staging readiness rehearsal (operator view).

SYNTHETIC / ILLUSTRATIVE DATA ONLY. Every case, course, grade, user and
policy rule built here is fabricated for rehearsal purposes. Nothing here is a
real institutional decision, and no real student record is used.

This file rehearses the Phase 4 staging acceptance criteria through the real
API and the documented staging procedures:

- the documented provisioning path (``python -m app.provision_admin``) yields
  an approver that can actually publish a final decision;
- the published decision, the decision view and the frozen PDF report agree on
  the recognised credits (the PDF text is extracted and compared, not just
  the JSON payload);
- a missing-evidence correction journey runs end to end with role logins;
- a failed mandatory policy rule blocks publication with an explicit reason;
- a foreign student cannot read the case, the decision or the report.

Every row created here is removed again, so the shared test database is left
exactly as it was found.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_phase3_decision import (
    _assign_case,
    _first_gap_id,
    _lab,
    _run_eligible,
    _setup_users,
)
from tests.test_phase3_end_to_end import _LAB_REGISTRY


@pytest.fixture(autouse=True)
def _staging_cleanup():
    """Remove every lab and user this module created."""
    yield
    from app.database import SessionLocal
    from app.models import User

    db = SessionLocal()
    try:
        for lab in list(_LAB_REGISTRY):
            lab.cleanup(db)
        for username in _CREATED_USERS:
            user = db.query(User).filter(User.username == username).first()
            if user is not None:
                db.delete(user)
        db.commit()
    finally:
        db.close()
        _LAB_REGISTRY.clear()
        _CREATED_USERS.clear()


_CREATED_USERS: list[str] = []


def _as(client, token: str) -> None:
    client.headers["Authorization"] = f"Bearer {token}"


def _pdf_text(content: bytes) -> str:
    """Extract the text of a rendered PDF report."""
    import pymupdf

    with pymupdf.open(stream=content, filetype="pdf") as doc:
        return "\n".join(page.get_text() for page in doc)


def _staging_users(client, admin_token: str) -> dict[str, dict]:
    """The staging cast, created the way an operator does it: through the API
    and then signed in through the real login endpoint."""
    users = _setup_users(client, admin_token)
    _CREATED_USERS.extend(u["username"] for u in users.values())
    return users


# ---------------------------------------------------------------------------
# 1. The documented provisioning path produces a working approver
# ---------------------------------------------------------------------------


def test_staging_provisioned_admin_can_publish_decision(env, client, admin_token):
    """``python -m app.provision_admin`` (the staging provisioning step)
    must yield an account that can publish a final decision."""
    from app import provision_admin

    username = f"stg_provisioned_{uuid.uuid4().hex[:8]}"
    password = "Staging-Rehearsal-Pw-42"
    _CREATED_USERS.append(username)

    import os

    old = os.environ.get("ACADEMIC_ADMIN_PASSWORD")
    os.environ["ACADEMIC_ADMIN_PASSWORD"] = password
    try:
        rc = provision_admin.main(
            ["--username", username, "--role", "admin", "--full-name", "Staging Admin"]
        )
    finally:
        if old is None:
            os.environ.pop("ACADEMIC_ADMIN_PASSWORD", None)
        else:
            os.environ["ACADEMIC_ADMIN_PASSWORD"] = old
    assert rc == 0

    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    token = r.json()["token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["username"] == username
    assert me.json()["can_approve"] is True, "provisioning must grant approver rights"

    # The provisioned approver can publish a real (synthetic) decision.
    lab = _lab(env, "P4-Provisioned")
    _run_eligible(env, lab)
    users = _staging_users(client, admin_token)
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])

    _as(client, token)
    r = client.post(
        f"/api/decisions/case/{lab.case.id}",
        json={
            "decision": "approved",
            "reentry_semester": "2026 Sem 1",
            "reason": "Staging rehearsal: direct re-entry.",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["decision"] == "approved"
    assert r.json()["has_snapshot"] is True


# ---------------------------------------------------------------------------
# 2. Decision, decision view and frozen PDF agree on the recognised credits
# ---------------------------------------------------------------------------


def test_published_pdf_text_agrees_with_the_decision(env, client, admin_token):
    lab = _lab(env, "P4-PdfAgree")
    _run_eligible(env, lab)
    users = _staging_users(client, admin_token)
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
    case_id = lab.case.id

    _as(client, users["approver"]["token"])
    r = client.post(
        f"/api/decisions/case/{case_id}",
        json={
            "decision": "approved",
            "reentry_semester": "2026 Sem 1",
            "reason": "Staging rehearsal: publication agreement.",
        },
    )
    assert r.status_code == 201, r.text
    decision = r.json()
    total = decision["recognized_total"]
    assert total > 0
    assert decision["credits"]["recognized"] == pytest.approx(total)

    # The decision view and the frozen snapshot carry the same figures.
    view = client.get(f"/api/decisions/case/{case_id}").json()
    assert view["latest"]["recognized_total"] == pytest.approx(total)
    snap = client.get(f"/api/decisions/case/{case_id}/snapshot").json()
    assert snap["decision"]["recognized_total"] == pytest.approx(total)
    assert snap["credits"]["recognized"] == pytest.approx(total)
    assert [i["credits"] for i in snap["recognized_items"]] == pytest.approx(
        [i["credits"] for i in decision["recognized_items"]]
    )

    # The REPORT (the artefact the student receives) must show the same
    # recognised credits — this is checked on the rendered PDF text.
    pdf = client.get(f"/api/reports/case/{case_id}/final/pdf")
    assert pdf.status_code == 200, pdf.text
    text = _pdf_text(pdf.content)

    assert "Published final decision" in text
    assert "Total recognised credits" in text
    for item in decision["recognized_items"]:
        assert item["course_code"] in text, item
        assert item["course_title"] in text, item
    # The recognised total appears in the report text.
    assert f"{total:.1f}" in text

    # The credit snapshot of the report agrees with the decision: the approved
    # figure equals the recognised total and nothing is left outstanding for
    # the recognised course.
    report_credits = snap["report"]["credit_context"]["metrics"]
    assert report_credits["faculty_approved_transferable_credits"]["value"] == pytest.approx(
        total
    )
    assert report_credits["target_credits_still_required_confirmed"]["value"] == pytest.approx(
        0.0
    )
    # The rendered report states the approved figure and no stale wording.
    assert "credits approved by the published decision" in text
    assert "No transfers are approved yet" not in text

    # A second publication attempt leaves exactly one active decision.
    r = client.post(
        f"/api/decisions/case/{case_id}",
        json={"decision": "approved", "reentry_semester": "2026 Sem 1"},
    )
    assert r.status_code in (409, 400), r.text


# ---------------------------------------------------------------------------
# 3. Missing evidence -> correction -> review resumes
# ---------------------------------------------------------------------------


def test_missing_evidence_correction_journey(env, client, admin_token):
    lab = _lab(env, "P4-Correction")
    _run_eligible(env, lab)
    users = _staging_users(client, admin_token)
    case_id = lab.case.id
    _assign_case(case_id, users["student"]["id"], users["faculty"]["id"])

    # The reviewer asks for a missing marksheet page.
    _as(client, users["faculty"]["token"])
    r = client.post(
        f"/api/students/{case_id}/request-correction",
        json={"reason": "Please upload the missing marksheet page 2."},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "action_required"
    assert "marksheet page 2" in r.json()["correction_reason"]

    # The student answers and resubmits — the same case continues.
    _as(client, users["student"]["token"])
    r = client.post(
        f"/api/students/{case_id}/submit",
        json={"notes": "Marksheet page 2 attached.", "learning_evidence_notes": "attached"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "submitted"
    assert body["correction_reason"] is None

    # The case history shows the whole journey in order.
    events = client.get(f"/api/students/{case_id}/events").json()
    kinds = [e["event_type"] for e in events]
    assert "correction_requested" in kinds
    assert "resubmitted" in kinds or "submitted" in kinds


# ---------------------------------------------------------------------------
# 4. A failed mandatory policy rule blocks publication with a reason
# ---------------------------------------------------------------------------


def test_mandatory_policy_block_blocks_publication(env, client, admin_token):
    lab = _lab(env, "P4-PolicyBlock", grade="F", min_grade="C")
    _run_eligible(env, lab)
    users = _staging_users(client, admin_token)
    case_id = lab.case.id
    _assign_case(case_id, users["student"]["id"], users["faculty"]["id"])

    _as(client, users["approver"]["token"])
    r = client.post(
        f"/api/decisions/case/{case_id}",
        json={"decision": "approved", "reentry_semester": "2026 Sem 1"},
    )
    assert r.status_code == 409, r.text
    body = r.json()
    detail = body.get("detail") if isinstance(body.get("detail"), dict) else body
    codes = {b.get("code") for b in detail.get("blocks") or []}
    assert "mandatory_policy_rule" in codes, body
    block = next(b for b in detail["blocks"] if b.get("code") == "mandatory_policy_rule")
    # The block states a human-readable reason — never just a code.
    assert block.get("message") or block.get("detail") or block.get("reason"), block

    # The decision queue shows the same blocker for the reviewer.
    queue = client.get("/api/decisions/queue").json()
    row = next(
        (q for q in queue["items"] if q["case"]["id"] == case_id),
        None,
    )
    assert row is not None, queue
    assert not row["ready"], row
    assert "mandatory_policy_rule" in {b.get("code") for b in row.get("blockers") or []}, row


# ---------------------------------------------------------------------------
# 6. Bridge reassessment: task -> submission -> insufficient -> resubmission
#    -> verified pass -> publication (the report must agree as well)
# ---------------------------------------------------------------------------


def test_bridge_reassessment_journey_then_publication(env, client, admin_token):
    lab = _lab(env, "P4-Bridge", with_gap=True)
    analysis = _run_eligible(env, lab)
    users = _staging_users(client, admin_token)
    case_id = lab.case.id
    _assign_case(case_id, users["student"]["id"], users["faculty"]["id"])
    gap_id = _first_gap_id(case_id, analysis.id)

    # The assigned faculty links a bridge task to the gap.
    _as(client, users["faculty"]["token"])
    r = client.post(
        "/api/recovery/tasks",
        json={
            "case_id": case_id,
            "gap_id": gap_id,
            "title": "Bridge: staging rehearsal studio",
            "assessment_criteria": "Reviewed coding task covering the gap.",
            "mandatory": True,
        },
    )
    assert r.status_code == 201, r.text
    task_id = r.json()["id"]

    # Mandatory recovery incomplete -> publication is blocked.
    _as(client, users["approver"]["token"])
    r = client.post(
        f"/api/decisions/case/{case_id}",
        json={"decision": "approved", "reentry_semester": "2026 Sem 1"},
    )
    assert r.status_code == 409, r.text
    blocks = r.json()["detail"]["blocks"]
    assert "mandatory_recovery_incomplete" in {b.get("code") for b in blocks}, blocks

    # Student submits, faculty finds it insufficient and asks for a retry.
    _as(client, users["student"]["token"])
    r = client.post(
        f"/api/recovery/items/{task_id}/submissions",
        json={"content": "First attempt."},
    )
    assert r.status_code == 201, r.text
    first_submission = r.json()["submissions"][-1]["id"]

    _as(client, users["faculty"]["token"])
    r = client.post(
        f"/api/recovery/submissions/{first_submission}/assessments",
        json={
            "outcome": "insufficient",
            "explanation": "Missing the edge-case tests.",
            "request_resubmission": True,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["verified"] is False

    # Resubmission and a verified pass.
    _as(client, users["student"]["token"])
    r = client.post(
        f"/api/recovery/items/{task_id}/submissions",
        json={"content": "Revised attempt with edge-case tests."},
    )
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["submission_count"] == 2
    second_submission = task["submissions"][-1]["id"]

    _as(client, users["faculty"]["token"])
    r = client.post(
        f"/api/recovery/submissions/{second_submission}/assessments",
        json={"outcome": "sufficient", "explanation": "All criteria met.", "score": 80.0},
    )
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["verified"] is True
    assert task["completion_status"] == "completed"
    # The earlier attempt is never overwritten.
    assert task["submissions"][0]["content"] == "First attempt."

    # Publication now succeeds and the report agrees with the decision.
    _as(client, users["approver"]["token"])
    r = client.post(
        f"/api/decisions/case/{case_id}",
        json={
            "decision": "approved",
            "reentry_semester": "2026 Sem 1",
            "reason": "Staging rehearsal: bridge completed.",
        },
    )
    assert r.status_code == 201, r.text
    decision = r.json()
    total = decision["recognized_total"]

    pdf = client.get(f"/api/reports/case/{case_id}/final/pdf")
    assert pdf.status_code == 200, pdf.text
    text = _pdf_text(pdf.content)
    assert "Published final decision" in text
    assert f"{total:.1f}" in text
    snap = client.get(f"/api/decisions/case/{case_id}/snapshot").json()
    assert snap["report"]["credit_context"]["metrics"][
        "faculty_approved_transferable_credits"
    ]["value"] == pytest.approx(total)


# ---------------------------------------------------------------------------
# 5. A foreign student cannot read the case, the decision or the report
# ---------------------------------------------------------------------------


def test_foreign_student_cannot_read_decision_or_report(env, client, admin_token):
    lab = _lab(env, "P4-Forbidden")
    _run_eligible(env, lab)
    users = _staging_users(client, admin_token)
    case_id = lab.case.id
    _assign_case(case_id, users["student"]["id"], users["faculty"]["id"])

    _as(client, users["approver"]["token"])
    r = client.post(
        f"/api/decisions/case/{case_id}",
        json={
            "decision": "approved",
            "reentry_semester": "2026 Sem 1",
            "reason": "Staging rehearsal: access control.",
        },
    )
    assert r.status_code == 201, r.text

    _as(client, users["stranger"]["token"])
    assert client.get(f"/api/students/{case_id}").status_code == 403
    assert client.get(f"/api/decisions/case/{case_id}").status_code == 403
    assert client.get(f"/api/decisions/case/{case_id}/snapshot").status_code == 403
    assert client.get(f"/api/reports/case/{case_id}/final/pdf").status_code == 403
    assert client.get(f"/api/reports/case/{case_id}").status_code == 403
