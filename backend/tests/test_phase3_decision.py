"""Phase 3 — Bridge recovery tasks and the final decision workflow.

SYNTHETIC / ILLUSTRATIVE DATA ONLY. Every case, course, grade, policy rule,
competency, task and approver fixture in this file is fabricated for
pipeline testing. Nothing here is a real institutional decision; Brainware
approval rules stay flagged ``is_illustrative_demo`` until confirmed.

Covers the Phase 3 verify-and-stop specification:
- direct re-entry (no recovery required) end to end;
- bridge-required re-entry: insufficient assessment -> resubmission ->
  verified pass -> approval, with earlier submissions/assessments kept;
- server-enforced approval blocks: mandatory policy failure, unresolved
  policy information, stale analysis, incomplete mandatory recovery;
- explicit approver permission (role alone is never enough) and
  duplicate publication leaving exactly one published decision;
- published decisions agreeing with report totals, and later analysis or
  evidence changes never altering a published report;
- existing case permissions preserved on every new route.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_phase3_end_to_end import OUT, Lab, _adjudicate_all, _LAB_REGISTRY


@pytest.fixture(autouse=True)
def _p3d_cleanup():
    yield
    if not _LAB_REGISTRY:
        return
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        for lab in list(_LAB_REGISTRY):
            lab.cleanup(db)
        db.commit()
    finally:
        db.close()
        _LAB_REGISTRY.clear()


# ----- helpers ---------------------------------------------------------------


def _as(client, token: str) -> None:
    client.headers["Authorization"] = f"Bearer {token}"


def _setup_users(client, admin_token: str) -> dict[str, dict]:
    """Create the Phase 3 cast and grant the approver permission explicitly.

    ``admin`` (plain API-created administrator) deliberately has NO approver
    permission — role alone must never grant publication authority.
    """
    tag = uuid.uuid4().hex[:8]

    def mk(key: str, role: str) -> dict:
        username = f"{key}_{tag}"
        password = f"pw-{tag}"
        r = client.post(
            "/api/auth/users",
            json={
                "username": username,
                "password": password,
                "role": role,
                "full_name": f"Phase3 {key} {tag}",
            },
        )
        assert r.status_code == 201, r.text
        uid = r.json()["id"]
        assert r.json().get("can_approve") is False
        # Phase 6: treat test actors as having completed the forced change
        # of their admin-issued temporary credential.
        from app.database import SessionLocal as _SL
        from app.models import User as _U

        _db = _SL()
        try:
            _u = _db.get(_U, uid)
            _u.must_change_password = False
            _db.commit()
        finally:
            _db.close()
        r = client.post(
            "/api/auth/login", json={"username": username, "password": password}
        )
        assert r.status_code == 200, r.text
        return {"id": uid, "token": r.json()["token"], "username": username}

    users = {
        "student": mk("p3student", "student"),
        "stranger": mk("p3stranger", "student"),
        "faculty": mk("p3faculty", "faculty"),
        "faculty2": mk("p3faculty2", "faculty"),
        "admin": mk("p3admin", "admin"),
        "approver": mk("p3approver", "admin"),
    }
    _as(client, admin_token)
    r = client.patch(
        f"/api/auth/users/{users['approver']['id']}/approver",
        json={"can_approve": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["can_approve"] is True
    return users


def _assign_case(case_id: int, student_id: int, faculty_id: int) -> None:
    from app.database import SessionLocal
    from app.models import StudentCase

    db = SessionLocal()
    try:
        case = db.get(StudentCase, case_id)
        assert case is not None
        case.user_id = student_id
        case.assigned_faculty_id = faculty_id
        db.commit()
    finally:
        db.close()


def _fresh():
    from app.database import SessionLocal

    return SessionLocal()


def _lab(
    env,
    name: str,
    *,
    grade: str = "A",
    min_grade: str | None = None,
    rules: bool = True,
    with_gap: bool = False,
) -> Lab:
    # Phase 4: min_grade semantics are unsupported, so the GRADE rule is
    # added only when a caller explicitly requests it (PolFail scenarios).
    """Isolated eligible-by-default case: one source/target pair + policy."""
    lab = Lab(env, name)
    code = f"{name.replace('-', '')[:8].upper()}1"
    desc = "variables, loops, functions, arrays"
    src = lab.add_course(
        "source",
        code,
        "Bridge Algorithms",
        year=2023,
        verified=True,
        grade=grade,
        description=desc,
        syllabus=desc,
        outcomes=[OUT],
        prereq_status="confirmed_none",
    )
    lab.evidence(
        src,
        letter_grade=grade,
        credit_earned=0 if grade == "F" else 4,
    )
    tgt = lab.add_course(
        "target",
        code,
        "Bridge Algorithms",
        year=2026,
        description=desc,
        syllabus=desc,
        outcomes=[OUT],
        prereq_status="confirmed_none",
    )
    if rules:
        lab.rule(f"{name}-EVID", "evidence_required", {}, mandatory=True)
        if min_grade is not None:
            lab.rule(f"{name}-GRADE", "min_grade", {"min_grade": min_grade}, mandatory=True)
    if with_gap:
        comp = lab.competency(f"{name}-COMP", "Bridge Competency")
        lab.requirement(tgt, comp, required_level=3, criticality=5, urgency=4)
        lab.assessment(comp, proficiency=1, outcome="sufficient")
    return lab


def _run_eligible(env, lab: Lab):
    a = lab.run()
    _adjudicate_all(env, a)
    return a


def _first_gap_id(case_id: int, analysis_id: int) -> int:
    from app.database import SessionLocal
    from app.models import CompetencyGap

    db = SessionLocal()
    try:
        gap = (
            db.query(CompetencyGap)
            .filter(
                CompetencyGap.case_id == case_id,
                CompetencyGap.analysis_id == analysis_id,
            )
            .order_by(CompetencyGap.id)
            .first()
        )
        assert gap is not None, "expected a competency gap for the bridge scenario"
        return int(gap.id)
    finally:
        db.close()


def _approve(client, case_id: int, **extra):
    return client.post(
        f"/api/decisions/case/{case_id}",
        json={"decision": "approved", "reentry_semester": "2026 Sem 1", **extra},
    )


def _codes(blocks) -> set[str]:
    return {b.get("code") for b in blocks}


# ---------------------------------------------------------------------------
# End-to-end: direct re-entry (no recovery required)
# ---------------------------------------------------------------------------


class TestDirectReentry:
    def test_direct_reentry_end_to_end(self, env, client, admin_token, established_grading_scale):
        lab = _lab(env, "P3D-Direct")
        a = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id

        # Direct path: no recovery tasks exist, nothing to verify.
        _as(client, users["approver"]["token"])
        r = client.get(f"/api/recovery/case/{case_id}")
        assert r.status_code == 200 and r.json()["tasks"] == []

        r = _approve(client, case_id, reason="Direct re-entry: all requirements satisfied.")
        assert r.status_code == 201, r.text
        d = r.json()
        assert d["decision"] == "approved"
        assert d["reentry_semester"] == "2026 Sem 1"
        assert d["has_snapshot"] is True
        assert d["analysis_id"] == a.id
        # Server-proposed recognized credits from the evidence-supported pair.
        assert d["recognized_items"], d
        assert d["recognized_total"] == pytest.approx(
            sum(float(i["credits"]) for i in d["recognized_items"])
        )
        # Credit separation: earned vs candidate vs recognized stay distinct.
        assert d["credits"]["recognized"] == pytest.approx(d["recognized_total"])
        assert d["credits"]["earned"] == pytest.approx(4.0)
        assert d["credits"]["candidate"] == pytest.approx(4.0)

        db = _fresh()
        try:
            from app.models import CaseEvent, FinalDecision, StudentCase

            case = db.get(StudentCase, case_id)
            assert case.status == "approved"
            rows = (
                db.query(FinalDecision)
                .filter(FinalDecision.case_id == case_id, FinalDecision.published_at.isnot(None))
                .all()
            )
            assert len(rows) == 1
            assert rows[0].snapshot_json
            events = (
                db.query(CaseEvent)
                .filter(CaseEvent.case_id == case_id, CaseEvent.event_type == "decision_published")
                .all()
            )
            assert len(events) == 1
            assert events[0].actor_username == users["approver"]["username"]
        finally:
            db.close()

        # Student decision view + frozen snapshot + final report.
        r = client.get(f"/api/decisions/case/{case_id}")
        assert r.status_code == 200
        view = r.json()
        assert view["terminal"] is True
        assert view["ready"] is False  # already decided
        assert view["blockers"] == []
        assert view["latest"]["decision"] == "approved"
        assert view["decisions"] and view["decisions"][0]["id"] == view["latest"]["id"]

        r = client.get(f"/api/decisions/case/{case_id}/snapshot")
        assert r.status_code == 200
        snap = r.json()
        assert snap["decision"]["decision"] == "approved"
        assert snap["report"]["scope"]["case_id"] == case_id
        assert snap["report"]["analysis"]["id"] == a.id
        assert snap["credits"]["recognized"] == pytest.approx(d["recognized_total"])

        r = client.get(f"/api/reports/case/{case_id}/final/pdf")
        assert r.status_code == 200, r.text
        assert r.content[:5] == b"%PDF-"

    def test_approval_requires_reason_on_decline_and_return(
        self, env, client, admin_token
    ):
        lab = _lab(env, "P3D-Reason")
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        _as(client, users["approver"]["token"])

        r = client.post(
            f"/api/decisions/case/{lab.case.id}", json={"decision": "declined"}
        )
        assert r.status_code == 400
        r = client.post(
            f"/api/decisions/case/{lab.case.id}", json={"decision": "returned"}
        )
        assert r.status_code == 400
        r = client.post(
            f"/api/decisions/case/{lab.case.id}",
            json={"decision": "approved"},  # missing re-entry semester
        )
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# End-to-end: bridge-required re-entry
# ---------------------------------------------------------------------------


class TestBridgeRequiredReentry:
    def test_bridge_task_resubmission_verification_then_approval(
        self, env, client, admin_token
    ):
        lab = _lab(env, "P3D-Bridge", with_gap=True)
        a = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id
        gap_id = _first_gap_id(case_id, a.id)

        # Assigned faculty links a bridge task to the gap with criteria.
        _as(client, users["faculty"]["token"])
        r = client.post(
            "/api/recovery/tasks",
            json={
                "case_id": case_id,
                "gap_id": gap_id,
                "title": "Bridge: Data structures studio",
                "assessment_criteria": (
                    "Invigilated quiz >= 60% AND a reviewed coding task covering "
                    "stacks, queues and linked lists."
                ),
                "mandatory": True,
                "estimated_hours": 20,
                "learning_objective": "Demonstrate required proficiency level 3.",
            },
        )
        assert r.status_code == 201, r.text
        task = r.json()
        task_id = task["id"]
        assert task["gap_id"] == gap_id
        assert task["mandatory"] is True
        assert task["assessment_criteria"].startswith("Invigilated quiz")
        assert task["verified"] is False
        assert task["submission_state"] == "not_submitted"
        assert task["submission_count"] == 0

        # Approval blocked: mandatory recovery incomplete.
        _as(client, users["approver"]["token"])
        r = _approve(client, case_id)
        assert r.status_code == 409, r.text
        blocks = r.json()["detail"]["blocks"]
        assert "mandatory_recovery_incomplete" in _codes(blocks)
        assert any(
            b.get("code") == "mandatory_recovery_incomplete"
            and any(i["item_id"] == task_id for i in b.get("items", []))
            for b in blocks
        )

        # Student submits work (submission tracked, NOT verification).
        _as(client, users["student"]["token"])
        r = client.post(
            f"/api/recovery/items/{task_id}/submissions",
            json={
                "content": "Quiz score 78%. Repository: example.invalid/bridge-task",
                "attachment_note": "synthetic submission",
            },
        )
        assert r.status_code == 201, r.text
        task = r.json()
        assert task["submission_state"] == "awaiting_assessment"
        assert task["verified"] is False
        assert task["submission_count"] == 1
        first_submission_id = task["submissions"][-1]["id"]
        first_content = task["submissions"][-1]["content"]

        # Faculty assessment: insufficient + resubmission requested.
        _as(client, users["faculty"]["token"])
        r = client.post(
            f"/api/recovery/submissions/{first_submission_id}/assessments",
            json={
                "outcome": "insufficient",
                "explanation": "Coding task missing edge-case tests.",
                "request_resubmission": True,
            },
        )
        assert r.status_code == 201, r.text
        task = r.json()
        assert task["verified"] is False
        assert task["submission_state"] == "assessed_insufficient"
        assert task["resubmission_requested"] is True
        assert (
            task["submissions"][-1]["assessments"][-1]["explanation"]
            == "Coding task missing edge-case tests."
        )

        # Still blocked after the insufficient assessment.
        _as(client, users["approver"]["token"])
        r = _approve(client, case_id)
        assert r.status_code == 409
        assert "mandatory_recovery_incomplete" in _codes(r.json()["detail"]["blocks"])

        # Student resubmits — earlier submission and assessment are preserved.
        _as(client, users["student"]["token"])
        r = client.post(
            f"/api/recovery/items/{task_id}/submissions",
            json={"content": "Revised repository with edge-case tests added."},
        )
        assert r.status_code == 201, r.text
        task = r.json()
        assert task["submission_count"] == 2
        assert task["assessment_count"] == 1
        assert task["submissions"][0]["content"] == first_content

        # Faculty verifies the resubmission.
        _as(client, users["faculty"]["token"])
        second_submission_id = task["submissions"][-1]["id"]
        r = client.post(
            f"/api/recovery/submissions/{second_submission_id}/assessments",
            json={
                "outcome": "sufficient",
                "explanation": "All criteria met: quiz 78%, tests reviewed.",
                "score": 78.0,
            },
        )
        assert r.status_code == 201, r.text
        task = r.json()
        assert task["verified"] is True
        assert task["submission_state"] == "verified"
        assert task["completion_status"] == "completed"
        # Full history preserved: 2 submissions, 2 assessments.
        assert task["submission_count"] == 2
        assert task["assessment_count"] == 2
        assert [s["content"] for s in task["submissions"]][0] == first_content

        # Verified -> approval now succeeds on the direct path.
        _as(client, users["approver"]["token"])
        r = _approve(client, case_id)
        assert r.status_code == 201, r.text
        assert r.json()["decision"] == "approved"

        # Verified task accepts no further submissions.
        _as(client, users["student"]["token"])
        r = client.post(
            f"/api/recovery/items/{task_id}/submissions",
            json={"content": "Another attempt"},
        )
        assert r.status_code == 409

    def test_duplicate_gap_link_is_rejected(self, env, client, admin_token):
        lab = _lab(env, "P3D-DupTask", with_gap=True)
        a = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        gap_id = _first_gap_id(lab.case.id, a.id)

        _as(client, users["faculty"]["token"])
        payload = {
            "case_id": lab.case.id,
            "gap_id": gap_id,
            "title": "Bridge: one per gap",
            "assessment_criteria": "Pass the invigilated quiz with >= 60%.",
            "mandatory": True,
        }
        r = client.post("/api/recovery/tasks", json=payload)
        assert r.status_code == 201, r.text
        r = client.post("/api/recovery/tasks", json=payload)
        assert r.status_code == 409
        assert "already exists" in r.json()["detail"]


# ---------------------------------------------------------------------------
# Server-enforced approval blocks
# ---------------------------------------------------------------------------


class TestApprovalBlocks:
    def test_block_mandatory_policy_failure(self, env, client, admin_token):
        # Phase 4: min_grade semantics unsupported -> mandatory rule is
        # insufficient_information and approval stays blocked (409).
        lab = _lab(env, "P3D-PolFail", grade="B", min_grade="A")
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        _as(client, users["approver"]["token"])

        r = _approve(client, lab.case.id)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert "blocked" in detail["message"].lower()
        codes = _codes(detail["blocks"])
        assert "policy_not_eligible" in codes
        assert "mandatory_policy_rule" in codes
        rule_block = next(
            b for b in detail["blocks"] if b["code"] == "mandatory_policy_rule"
        )
        assert rule_block["rule_status"] == "insufficient_information"
        assert "not established" in rule_block["message"]

        # Decline and return stay possible while approval is blocked.
        r = client.post(
            f"/api/decisions/case/{lab.case.id}",
            json={"decision": "returned", "reason": "Policy gate failed; fix evidence."},
        )
        assert r.status_code == 201, r.text

    def test_block_unresolved_policy_information(self, env, client, admin_token):
        # No applicable policy rules -> insufficient_information, never a pass.
        lab = _lab(env, "P3D-PolUnres", rules=False)
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        _as(client, users["approver"]["token"])

        r = _approve(client, lab.case.id)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        policy_block = next(
            b for b in detail["blocks"] if b["code"] == "policy_not_eligible"
        )
        assert policy_block["policy_status"] == "insufficient_information"

    def test_block_stale_analysis(self, env, client, admin_token):
        from app.services.analysis_state import mark_analyses_stale

        lab = _lab(env, "P3D-Stale")
        a = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])

        db = _fresh()
        try:
            n = mark_analyses_stale(db, lab.case.id, "evidence revision after review")
            assert n >= 1
            db.commit()  # mark_analyses_stale leaves the commit to the caller
        finally:
            db.close()

        _as(client, users["approver"]["token"])
        r = _approve(client, lab.case.id, analysis_id=a.id)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        stale = next(b for b in detail["blocks"] if b["code"] == "stale_analysis")
        assert stale["analysis_id"] == a.id
        # The live report export of the stale analysis is refused (Phase 2),
        # while the final report only exists after an unblocked publish.
        r = client.get(f"/api/reports/case/{lab.case.id}/pdf?analysis_id={a.id}")
        assert r.status_code == 409

    def test_block_incomplete_mandatory_recovery(self, env, client, admin_token):
        lab = _lab(env, "P3D-RecBlock", with_gap=True)
        a = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        gap_id = _first_gap_id(lab.case.id, a.id)

        _as(client, users["faculty"]["token"])
        r = client.post(
            "/api/recovery/tasks",
            json={
                "case_id": lab.case.id,
                "gap_id": gap_id,
                "title": "Bridge: mandatory, never submitted",
                "assessment_criteria": "Pass the practical exam.",
                "mandatory": True,
            },
        )
        assert r.status_code == 201, r.text

        _as(client, users["approver"]["token"])
        r = _approve(client, lab.case.id)
        assert r.status_code == 409
        blocks = r.json()["detail"]["blocks"]
        assert "mandatory_recovery_incomplete" in _codes(blocks)

        # A NON-mandatory task never blocks approval.
        _as(client, users["faculty"]["token"])
        r = client.post(
            "/api/recovery/tasks",
            json={
                "case_id": lab.case.id,
                "gap_id": None,
                "title": "Optional enrichment reading",
                "assessment_criteria": "Optional reading reflection.",
                "mandatory": False,
            },
        )
        assert r.status_code == 201, r.text
        _as(client, users["approver"]["token"])
        # Still blocked by the mandatory task only — codes prove the scope.
        r = _approve(client, lab.case.id)
        assert r.status_code == 409
        for b in r.json()["detail"]["blocks"]:
            if b["code"] == "mandatory_recovery_incomplete":
                assert all(i["title"] != "Optional enrichment reading" for i in b["items"])

    def test_block_missing_analysis(self, env, client, admin_token):
        lab = _lab(env, "P3D-NoAna")  # never run
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        _as(client, users["approver"]["token"])

        r = _approve(client, lab.case.id)
        assert r.status_code == 409
        assert "no_analysis" in _codes(r.json()["detail"]["blocks"])


# ---------------------------------------------------------------------------
# Approver permission, case permissions, duplicate publication
# ---------------------------------------------------------------------------


class TestAuthorisationAndUniqueness:
    def test_role_alone_never_grants_publication(
        self, env, client, admin_token
    ):
        lab = _lab(env, "P3D-Auth")
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id
        payload = {"decision": "approved", "reentry_semester": "2026 Sem 1"}

        # Case owner (student) — denied.
        _as(client, users["student"]["token"])
        r = client.post(f"/api/decisions/case/{case_id}", json=payload)
        assert r.status_code == 403
        assert "Approver permission required" in r.json()["detail"]

        # Assigned faculty WITHOUT the permission — denied.
        _as(client, users["faculty"]["token"])
        r = client.post(f"/api/decisions/case/{case_id}", json=payload)
        assert r.status_code == 403
        assert "Approver permission required" in r.json()["detail"]

        # Administrator role WITHOUT the permission — denied (role alone).
        _as(client, users["admin"]["token"])
        me = client.get("/api/auth/me").json()
        assert me["can_approve"] is False
        r = client.post(f"/api/decisions/case/{case_id}", json=payload)
        assert r.status_code == 403
        assert "Approver permission required" in r.json()["detail"]

        # Queue is equally protected.
        r = client.get("/api/decisions/queue")
        assert r.status_code == 403

        # Only an administrator may grant the permission.
        _as(client, users["faculty"]["token"])
        r = client.patch(
            f"/api/auth/users/{users['faculty']['id']}/approver",
            json={"can_approve": True},
        )
        assert r.status_code == 403

        # Explicit grant -> the assigned faculty may now publish.
        _as(client, admin_token)
        r = client.patch(
            f"/api/auth/users/{users['faculty']['id']}/approver",
            json={"can_approve": True},
        )
        assert r.status_code == 200 and r.json()["can_approve"] is True
        _as(client, users["faculty"]["token"])
        r = client.post(f"/api/decisions/case/{case_id}", json=payload)
        assert r.status_code == 201, r.text

    def test_approver_still_needs_case_access(self, env, client, admin_token):
        lab = _lab(env, "P3D-Access")
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])

        # faculty2 is granted publication authority but NOT assigned here.
        _as(client, admin_token)
        r = client.patch(
            f"/api/auth/users/{users['faculty2']['id']}/approver",
            json={"can_approve": True},
        )
        assert r.status_code == 200
        _as(client, users["faculty2"]["token"])
        payload = {"decision": "approved", "reentry_semester": "2026 Sem 1"}
        r = client.post(f"/api/decisions/case/{lab.case.id}", json=payload)
        assert r.status_code == 403
        assert "do not have access" in r.json()["detail"]
        r = client.get(f"/api/decisions/case/{lab.case.id}")
        assert r.status_code == 403
        r = client.get(f"/api/recovery/case/{lab.case.id}")
        assert r.status_code == 403

    def test_duplicate_publish_leaves_exactly_one_decision(
        self, env, client, admin_token
    ):
        lab = _lab(env, "P3D-Dup")
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id

        _as(client, users["approver"]["token"])
        r = _approve(client, case_id)
        assert r.status_code == 201, r.text
        first_id = r.json()["id"]

        # Duplicate (identical) publish -> clean 409, no second row.
        r = _approve(client, case_id)
        assert r.status_code == 409
        assert "already has a published final decision" in r.json()["detail"]

        # A different terminal decision after the fact is refused too.
        r = client.post(
            f"/api/decisions/case/{case_id}",
            json={"decision": "declined", "reason": "changed my mind"},
        )
        assert r.status_code == 409

        db = _fresh()
        try:
            from app.models import FinalDecision

            rows = (
                db.query(FinalDecision)
                .filter(
                    FinalDecision.case_id == case_id,
                    FinalDecision.decision.in_(("approved", "declined")),
                    FinalDecision.published_at.isnot(None),
                )
                .all()
            )
            assert len(rows) == 1
            assert rows[0].id == first_id
        finally:
            db.close()

    def test_return_for_review_keeps_case_decidable(
        self, env, client, admin_token
    ):
        lab = _lab(env, "P3D-Return")
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id

        _as(client, users["approver"]["token"])
        r = client.post(
            f"/api/decisions/case/{case_id}",
            json={"decision": "returned", "reason": "Please attach the transcript."},
        )
        assert r.status_code == 201, r.text
        assert r.json()["decision"] == "returned"

        db = _fresh()
        try:
            from app.models import StudentCase

            assert db.get(StudentCase, case_id).status == "awaiting_review"
        finally:
            db.close()

        view = client.get(f"/api/decisions/case/{case_id}").json()
        assert view["terminal"] is False
        assert view["ready"] is True  # blockers still empty -> direct path
        assert view["latest"]["decision"] == "returned"

        # Returned cases stay in the approver queue with their history.
        queue = client.get("/api/decisions/queue").json()["items"]
        item = next((i for i in queue if i["case"]["id"] == case_id), None)
        assert item is not None
        assert item["latest_decision"]["decision"] == "returned"

        # A later approval succeeds — return is non-terminal.
        r = _approve(client, case_id)
        assert r.status_code == 201, r.text
        assert r.json()["decision"] == "approved"

        # ...and the finished case leaves the queue.
        queue = client.get("/api/decisions/queue").json()["items"]
        assert all(i["case"]["id"] != case_id for i in queue)

    def test_queue_reports_readiness_and_blocks(
        self, env, client, admin_token
    ):
        lab = _lab(env, "P3D-Queue", with_gap=True)
        a = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id

        _as(client, users["approver"]["token"])
        queue = client.get("/api/decisions/queue").json()["items"]
        item = next(i for i in queue if i["case"]["id"] == case_id)
        assert item["ready"] is True
        assert item["blockers"] == []
        assert item["analysis"]["id"] == a.id
        assert item["recovery"]["mandatory_total"] == 0

        # Linking a mandatory task flips readiness off, with the reason.
        gap_id = _first_gap_id(case_id, a.id)
        _as(client, users["faculty"]["token"])
        r = client.post(
            "/api/recovery/tasks",
            json={
                "case_id": case_id,
                "gap_id": gap_id,
                "title": "Bridge: queue flip",
                "assessment_criteria": "Pass the quiz.",
                "mandatory": True,
            },
        )
        assert r.status_code == 201, r.text
        _as(client, users["approver"]["token"])
        queue = client.get("/api/decisions/queue").json()["items"]
        item = next(i for i in queue if i["case"]["id"] == case_id)
        assert item["ready"] is False
        assert "mandatory_recovery_incomplete" in _codes(item["blockers"])
        assert item["recovery"] == {
            "mandatory_total": 1,
            "mandatory_verified": 0,
            "mandatory_incomplete": 1,
        }


# ---------------------------------------------------------------------------
# Published snapshot: totals agreement + immutability
# ---------------------------------------------------------------------------


class TestPublishedSnapshot:
    def test_published_decision_totals_agree_everywhere(
        self, env, client, admin_token, established_grading_scale
    ):
        lab = _lab(env, "P3D-Totals")
        _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id

        items = [
            {
                "course_code": "CS101",
                "course_title": "Programming Fundamentals",
                "credits": 3.5,
                "basis": "Faculty-reviewed equivalence",
            },
            {"course_code": "CS201", "credits": 2.0, "basis": "Direct match"},
        ]
        _as(client, users["approver"]["token"])
        r = _approve(client, case_id, recognized_items=items)
        assert r.status_code == 201, r.text
        d = r.json()
        assert d["recognized_total"] == pytest.approx(5.5)
        assert [i["course_code"] for i in d["recognized_items"]] == ["CS101", "CS201"]

        # Decision view.
        view = client.get(f"/api/decisions/case/{case_id}").json()
        assert view["latest"]["recognized_total"] == pytest.approx(5.5)
        assert sum(i["credits"] for i in view["latest"]["recognized_items"]) == pytest.approx(5.5)

        # Published snapshot.
        snap = client.get(f"/api/decisions/case/{case_id}/snapshot").json()
        assert snap["decision"]["recognized_total"] == pytest.approx(5.5)
        assert snap["credits"]["recognized"] == pytest.approx(5.5)
        assert len(snap["recognized_items"]) == 2
        # Earned stays separate from recognized in the frozen report too.
        assert snap["credits"]["earned"] == pytest.approx(4.0)
        assert snap["report"]["credit_context"]["metrics"][
            "verified_earned_credits"
        ]["value"] == pytest.approx(4.0)
        assert snap["report"]["credit_context"]["metrics"][
            "potential_transferable_credits"
        ]["value"] == pytest.approx(4.0)

        # Stored recognized rows.
        db = _fresh()
        try:
            from sqlalchemy import func

            from app.models import RecognizedCredit

            total, count = (
                db.query(func.sum(RecognizedCredit.credits), func.count(RecognizedCredit.id))
                .filter(RecognizedCredit.case_id == case_id)
                .one()
            )
            assert float(total) == pytest.approx(5.5)
            assert count == 2
        finally:
            db.close()

        # Final report renders and is downloadable.
        r = client.get(f"/api/reports/case/{case_id}/final/pdf")
        assert r.status_code == 200 and r.content[:5] == b"%PDF-"

        # Without a decision another case has no final report.
        other = _lab(env, "P3D-Totals2")
        _run_eligible(env, other)
        r = client.get(f"/api/reports/case/{other.case.id}/final/pdf")
        assert r.status_code == 404

    def test_later_analysis_and_evidence_never_alter_published_report(
        self, env, client, admin_token
    ):
        from app.services.analysis_state import mark_analyses_stale

        lab = _lab(env, "P3D-Immutable")
        a1 = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id

        _as(client, users["approver"]["token"])
        r = _approve(client, case_id)
        assert r.status_code == 201, r.text

        pdf_before = client.get(f"/api/reports/case/{case_id}/final/pdf").content
        snap_before = client.get(f"/api/decisions/case/{case_id}/snapshot").json()
        assert pdf_before[:5] == b"%PDF-"

        # Later evidence change -> stored analysis goes stale, a NEW analysis
        # is produced by the next run (different id, same case).
        db = _fresh()
        try:
            n = mark_analyses_stale(db, case_id, "new evidence revision")
            assert n >= 1, "expected the published analysis to go stale"
            db.commit()  # caller commits per analysis_state contract
        finally:
            db.close()
        lab.db.rollback()  # end any open snapshot so the stale flag is visible
        lab.db.expire_all()
        a2 = lab.run()
        assert a2.id != a1.id

        # The published decision stays pinned to the decided analysis...
        view = client.get(f"/api/decisions/case/{case_id}").json()
        assert view["latest"]["analysis_id"] == a1.id
        assert view["terminal"] is True

        # ...and the frozen snapshot + final report are byte-identical.
        pdf_after = client.get(f"/api/reports/case/{case_id}/final/pdf").content
        snap_after = client.get(f"/api/decisions/case/{case_id}/snapshot").json()
        assert pdf_after == pdf_before
        assert snap_after == snap_before

        # The LIVE export of the now-stale analysis stays refused (Phase 2),
        # proving the two publication paths are independent.
        r = client.get(f"/api/reports/case/{case_id}/pdf?analysis_id={a1.id}")
        assert r.status_code == 409

        # The new analysis never reaches into the published record.
        r = _approve(client, case_id, analysis_id=a2.id)
        assert r.status_code == 409  # terminal decision already exists
        snap_final = client.get(f"/api/decisions/case/{case_id}/snapshot").json()
        assert snap_final == snap_before


# ---------------------------------------------------------------------------
# Case permissions on the new routes
# ---------------------------------------------------------------------------


class TestCasePermissionsOnNewRoutes:
    def test_students_and_foreign_users_are_scoped(
        self, env, client, admin_token
    ):
        lab = _lab(env, "P3D-Perm", with_gap=True)
        a = _run_eligible(env, lab)
        users = _setup_users(client, admin_token)
        _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
        case_id = lab.case.id
        gap_id = _first_gap_id(case_id, a.id)

        # A faculty member links a task (assigned faculty).
        _as(client, users["faculty"]["token"])
        r = client.post(
            "/api/recovery/tasks",
            json={
                "case_id": case_id,
                "gap_id": gap_id,
                "title": "Bridge: permission probe",
                "assessment_criteria": "Pass the quiz.",
                "mandatory": False,
            },
        )
        assert r.status_code == 201, r.text
        task_id = r.json()["id"]

        # Owner student: full access to their own task view and submission.
        _as(client, users["student"]["token"])
        assert client.get(f"/api/recovery/case/{case_id}").status_code == 200
        assert client.get(f"/api/decisions/case/{case_id}").status_code == 200
        r = client.post(
            f"/api/recovery/items/{task_id}/submissions",
            json={"content": "Owner submission for the permission probe."},
        )
        assert r.status_code == 201, r.text
        submission_id = r.json()["submissions"][-1]["id"]

        # The owner student may NOT assess their own work.
        r = client.post(
            f"/api/recovery/submissions/{submission_id}/assessments",
            json={"outcome": "sufficient", "explanation": "self-assessed"},
        )
        assert r.status_code == 403

        # Nor link tasks (faculty-only action).
        r = client.post(
            "/api/recovery/tasks",
            json={
                "case_id": case_id,
                "title": "Student-linked task",
                "assessment_criteria": "should be refused",
            },
        )
        assert r.status_code == 403

        # A foreign student sees nothing of this case on the new routes.
        _as(client, users["stranger"]["token"])
        assert client.get(f"/api/recovery/case/{case_id}").status_code == 403
        assert client.get(f"/api/decisions/case/{case_id}").status_code == 403
        assert client.get(f"/api/decisions/case/{case_id}/snapshot").status_code == 403
        r = client.post(
            f"/api/recovery/items/{task_id}/submissions",
            json={"content": "foreign submission attempt"},
        )
        assert r.status_code == 403
        r = client.post(
            f"/api/recovery/submissions/{submission_id}/assessments",
            json={"outcome": "sufficient", "explanation": "foreign assessment"},
        )
        assert r.status_code == 403

        # Unassigned faculty may not assess either.
        _as(client, users["faculty2"]["token"])
        r = client.post(
            f"/api/recovery/submissions/{submission_id}/assessments",
            json={"outcome": "sufficient", "explanation": "unassigned assessment"},
        )
        assert r.status_code == 403

        # The assigned faculty may.
        _as(client, users["faculty"]["token"])
        r = client.post(
            f"/api/recovery/submissions/{submission_id}/assessments",
            json={
                "outcome": "insufficient",
                "explanation": "Needs more work on edge cases.",
                "request_resubmission": True,
            },
        )
        assert r.status_code == 201, r.text
