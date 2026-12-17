"""Phase 1: sign-in, server-enforced case permissions, application lifecycle.

Covers the Draft -> Submitted -> correction -> resubmit flow, append-only
history, role denial matrix and the unauthenticated baseline.
"""
from __future__ import annotations

import json
import uuid


# ----- helpers ---------------------------------------------------------------


def _mkuser(client, role: str) -> tuple[dict, str]:
    tag = uuid.uuid4().hex[:8]
    username = f"{role}_{tag}"
    password = f"pw-{tag}"
    r = client.post(
        "/api/auth/users",
        json={
            "username": username,
            "password": password,
            "role": role,
            "full_name": f"Test {role} {tag}",
        },
    )
    assert r.status_code == 201, r.text
    # Phase 6: admin-issued credentials are temporary — test actors are
    # treated as having completed their forced change.
    from app.database import SessionLocal as _SL
    from app.models import User as _U

    _db = _SL()
    try:
        _u = _db.get(_U, r.json()["id"])
        _u.must_change_password = False
        _db.commit()
    finally:
        _db.close()
    return r.json(), password


def _login(client, username: str, password: str) -> str:
    r = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _as(client, token: str) -> None:
    client.headers["Authorization"] = f"Bearer {token}"


def _new_case(client) -> dict:
    tag = uuid.uuid4().hex[:8]
    r = client.post(
        "/api/students",
        json={
            "case_code": f"P1-{tag}",
            "name_or_alias": "Phase 1 Lifecycle",
            "previous_institution": "Old University",
            "target_institution": "New University",
            "programme": "B.Tech Computer Science",
            "status": "open",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


# ----- lifecycle -------------------------------------------------------------


def test_full_lifecycle_draft_submit_assign_correct_resubmit(client, admin_token):
    stu, stu_pw = _mkuser(client, "student")
    fac, fac_pw = _mkuser(client, "faculty")

    stu_token = _login(client, stu["username"], stu_pw)
    _as(client, stu_token)

    # 1. Student creates a draft owned by themselves (status forced).
    case = _new_case(client)
    cid = case["id"]
    assert case["status"] == "draft"
    assert case["user_id"] == stu["id"]
    assert case["assigned_faculty_id"] is None
    assert case["correction_reason"] is None

    # Owner sees it; the status field is not directly settable via PATCH.
    assert any(c["id"] == cid for c in client.get("/api/students").json())
    r = client.patch(f"/api/students/{cid}", json={"status": "closed"})
    assert r.status_code == 200
    assert r.json()["status"] == "draft"

    # 2. Submit the draft.
    r = client.post(
        f"/api/students/{cid}/submit", json={"notes": "first submission"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "submitted"
    # Submitting twice from 'submitted' is rejected.
    assert client.post(f"/api/students/{cid}/submit", json={}).status_code == 409
    # No edits while submitted.
    assert (
        client.patch(f"/api/students/{cid}", json={"name_or_alias": "x"}).status_code
        == 409
    )

    # 3. Admin assigns the faculty reviewer.
    _as(client, admin_token)
    r = client.post(
        f"/api/students/{cid}/assign", json={"faculty_user_id": fac["id"]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["assigned_faculty_id"] == fac["id"]

    # 4. Assigned faculty requests a correction with a reason.
    _as(client, _login(client, fac["username"], fac_pw))
    r = client.post(
        f"/api/students/{cid}/request-correction",
        json={"reason": "Please clarify semester 3 marks."},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "action_required"
    assert "clarify" in body["correction_reason"]

    # 5. Student edits while in correction, then resubmits.
    _as(client, stu_token)
    r = client.patch(
        f"/api/students/{cid}", json={"learning_evidence_notes": "answered"}
    )
    assert r.status_code == 200
    r = client.post(
        f"/api/students/{cid}/submit",
        json={"notes": "corrected", "learning_evidence_notes": "answered"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "submitted"
    assert body["correction_reason"] is None

    # 6. Append-only history: exact event order, both snapshots retained.
    events = client.get(f"/api/students/{cid}/events").json()
    assert [e["event_type"] for e in events] == [
        "created",
        "submitted",
        "assigned",
        "correction_requested",
        "resubmitted",
    ]
    assert events[0]["actor_username"] == stu["username"]
    assert events[3]["actor_username"] == fac["username"]
    subs = client.get(f"/api/students/{cid}/submissions").json()
    assert [s["submission_no"] for s in subs] == [1, 2]
    payload1 = json.loads(subs[0]["payload_json"])
    payload2 = json.loads(subs[1]["payload_json"])
    assert payload1["case_code"] == case["case_code"]
    assert payload1["status"] == "submitted"
    assert payload2["status"] == "submitted"
    assert subs[1]["submitted_by_username"] == stu["username"]


def test_student_cannot_access_another_students_case(client, admin_token):
    a, a_pw = _mkuser(client, "student")
    b, b_pw = _mkuser(client, "student")

    _as(client, _login(client, a["username"], a_pw))
    case = _new_case(client)
    cid = case["id"]

    _as(client, _login(client, b["username"], b_pw))
    # List filtering: B never sees A's case.
    assert all(c["id"] != cid for c in client.get("/api/students").json())
    # Direct access is denied across every case-scoped route.
    assert client.get(f"/api/students/{cid}").status_code == 403
    assert (
        client.patch(f"/api/students/{cid}", json={"name_or_alias": "hax"}).status_code
        == 403
    )
    assert client.post(f"/api/students/{cid}/submit", json={}).status_code == 403
    assert client.get(f"/api/students/{cid}/events").status_code == 403
    assert client.get(f"/api/students/{cid}/submissions").status_code == 403
    assert client.get(f"/api/reports/case/{cid}").status_code == 403
    assert (
        client.get(f"/api/credits/case-metrics?case_id={cid}").status_code == 403
    )
    assert (
        client.get(f"/api/analysis/case-summary?case_id={cid}").status_code == 403
    )
    assert (
        client.post(f"/api/policies/evaluate/{cid}").status_code == 403
    )
    assert (
        client.get(
            f"/api/curriculum/student-gaps?case_id={cid}&source=1&target=1"
        ).status_code
        == 403
    )
    # Record listings are denied for a foreign case_id, filtered otherwise.
    assert client.get(f"/api/records?case_id={cid}").status_code == 403
    assert client.get("/api/records").json() == []
    # Unknown case stays 404 even for a valid session.
    assert client.get("/api/students/999999").status_code == 404


def test_unassigned_faculty_denied_until_assigned(client, admin_token):
    fac1, fac1_pw = _mkuser(client, "faculty")
    fac2, fac2_pw = _mkuser(client, "faculty")
    stu, stu_pw = _mkuser(client, "student")

    _as(client, _login(client, stu["username"], stu_pw))
    cid = _new_case(client)["id"]
    assert client.post(f"/api/students/{cid}/submit", json={}).status_code == 200

    # Neither faculty has access yet.
    _as(client, _login(client, fac1["username"], fac1_pw))
    assert client.get(f"/api/students/{cid}").status_code == 403
    assert (
        client.post(
            f"/api/students/{cid}/request-correction", json={"reason": "x"}
        ).status_code
        == 403
    )

    # Admin assigns fac1 only.
    _as(client, admin_token)
    assert (
        client.post(
            f"/api/students/{cid}/assign", json={"faculty_user_id": fac1["id"]}
        ).status_code
        == 200
    )

    # fac2 (unassigned) stays denied; fac1 gains read + correction rights.
    _as(client, _login(client, fac2["username"], fac2_pw))
    assert client.get(f"/api/students/{cid}").status_code == 403
    assert client.get(f"/api/reports/case/{cid}").status_code == 403

    _as(client, _login(client, fac1["username"], fac1_pw))
    assert client.get(f"/api/students/{cid}").status_code == 200
    assert client.get(f"/api/reports/case/{cid}").status_code == 200
    # Faculty reviewers never edit case details.
    assert (
        client.patch(f"/api/students/{cid}", json={"name_or_alias": "x"}).status_code
        == 403
    )
    # Correction on an already-submitted case succeeds for the assignee.
    assert (
        client.post(
            f"/api/students/{cid}/request-correction", json={"reason": "need docs"}
        ).status_code
        == 200
    )
    # ...but a second correction from 'action_required' is a conflict.
    assert (
        client.post(
            f"/api/students/{cid}/request-correction", json={"reason": "again"}
        ).status_code
        == 409
    )


# ----- role denial matrix ----------------------------------------------------


def test_admin_only_endpoints_reject_non_admin(client, admin_token):
    stu, stu_pw = _mkuser(client, "student")
    _as(client, _login(client, stu["username"], stu_pw))
    cid = _new_case(client)["id"]

    assert client.get("/api/auth/users").status_code == 403
    assert (
        client.post(
            f"/api/students/{cid}/assign", json={"faculty_user_id": 1}
        ).status_code
        == 403
    )
    assert client.get("/api/students/export/csv").status_code == 403
    assert client.get("/api/records/export/csv").status_code == 403
    assert (
        client.post(
            f"/api/students/{cid}/purge",
            json={"confirm_case_code": "x", "purge_scope": "x"},
        ).status_code
        == 403
    )
    assert client.post(f"/api/students/{cid}/archive").status_code == 403

    # The same routes succeed for the admin session.
    _as(client, admin_token)
    assert client.get("/api/auth/users").status_code == 200
    assert client.get("/api/students/export/csv").status_code == 200
    assert client.get("/api/records/export/csv").status_code == 200


def test_unauthenticated_rejected_and_health_public(client):
    from fastapi.testclient import TestClient

    from app.main import app

    anon = TestClient(app)
    anon.headers["Authorization"] = ""

    assert anon.get("/api/health").status_code == 200
    assert anon.get("/api/auth/me").status_code == 401
    assert anon.get("/api/students").status_code == 401
    assert anon.get("/api/settings").status_code == 401
    assert (
        anon.post(
            "/api/students",
            json={"case_code": "NOPE-1", "name_or_alias": "x"},
        ).status_code
        == 401
    )


def test_login_logout_and_bad_credentials(client):
    stu, stu_pw = _mkuser(client, "student")

    # Wrong password is rejected.
    r = client.post(
        "/api/auth/login",
        json={"username": stu["username"], "password": "wrong-password"},
    )
    assert r.status_code == 401

    token = _login(client, stu["username"], stu_pw)

    from fastapi.testclient import TestClient

    from app.main import app

    c2 = TestClient(app)
    c2.headers["Authorization"] = f"Bearer {token}"
    me = c2.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["role"] == "student"

    # Logout destroys the session server-side; the token stops working.
    assert c2.post("/api/auth/logout").status_code == 204
    assert c2.get("/api/auth/me").status_code == 401


def test_student_case_creation_ignores_status_and_keeps_draft_queue(
    client, admin_token
):
    stu, stu_pw = _mkuser(client, "student")

    # Admin-created case (default path) enters the submitted queue.
    _as(client, admin_token)
    case = _new_case(client)
    assert case["status"] == "submitted"
    assert case["user_id"] is None

    # Student-created case stays a draft regardless of requested status.
    _as(client, _login(client, stu["username"], stu_pw))
    case = _new_case(client)
    assert case["status"] == "draft"
    assert case["user_id"] == stu["id"]
