"""Phase 2: evidence revisions, policy version pinning, stale/retry semantics,
faculty workspace, role denial, CSRF and explicit admin provisioning.

Covers the verify-and-stop specification for the Evidence, Policy and
Faculty Review phase:
- policy + curriculum versions pinned per analysis; missing policy rules ->
  insufficient_information with a clear reason; mandatory failures block with
  an explicit reason;
- evidence changes mark stored analyses stale; an identical retry reuses the
  stored analysis (no duplicate rows) while a changed-evidence run carries the
  faculty reviewer history forward;
- evidence decisions are linked to the exact document revision and the
  reviewer identity comes from the authenticated session;
- one assigned-case faculty workspace aggregating evidence, policy, pairs,
  outcomes, prerequisites and on-demand Eq.1-7 endpoints;
- students and unassigned faculty are denied on cases they cannot access;
- cookie writes require the CSRF header, logout invalidates the session and
  the admin password is explicitly provisioned (no fixed default).
"""
from __future__ import annotations

import json
import os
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
            "full_name": f"Phase2 {role} {tag}",
        },
    )
    assert r.status_code == 201, r.text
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


def _case001(client) -> int:
    cases = client.get("/api/students").json()
    return next(c["id"] for c in cases if c["case_code"] == "CASE-001")


def _run(client, case_id: int, **extra) -> dict:
    r = client.post("/api/analysis/run", json={"case_id": case_id, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _analyses(client, case_id: int) -> list[dict]:
    r = client.get("/api/analysis", params={"case_id": case_id})
    assert r.status_code == 200, r.text
    return r.json()


def _p2_case(
    *,
    tag: str,
    status: str = "open",
    with_outcomes: bool = False,
    prereq_text: str | None = None,
    with_evidence: bool = False,
    programme: str = "B.Tech Computer Science",
) -> dict:
    """Isolated case with a source + target record pair (direct DB fixture).

    Both records share one course code so pairing produces exactly one direct
    candidate. ``with_evidence`` attaches a transcribed marksheet result to
    the source record so evidence revisions / reviews have a target.
    """
    from app.database import SessionLocal
    from app.models import (
        AcademicRecord,
        AcademicResultEvidence,
        Course,
        CourseVersion,
        LearningOutcome,
        StudentCase,
    )
    from app.services.evidence_review import STATE_TRANSCRIBED

    db = SessionLocal()
    try:
        case = StudentCase(
            case_code=f"P2-{tag}",
            name_or_alias="Phase 2 Fixture",
            previous_institution="PT Source",
            target_institution="PT Target",
            programme=programme,
            status=status,
            is_illustrative_demo=True,
        )
        db.add(case)
        db.flush()
        code = f"P2C{tag}"[:32]
        course = Course(
            course_code=code,
            title="Phase 2 Fixture Course",
            institution="PT Source",
            is_illustrative_demo=True,
        )
        db.add(course)
        db.flush()

        def _side(role: str, grade: str | None = None):
            cv = CourseVersion(
                course_id=course.id,
                version_label=f"{role}-2023",
                credits=3.0,
                total_workload_hours=90.0,
                curriculum_version="P2-2023",
                prerequisite_status="explicit"
                if (role == "target" and prereq_text)
                else "unknown",
                prerequisites_text=prereq_text if role == "target" else None,
                grade=grade,
            )
            db.add(cv)
            db.flush()
            rec = AcademicRecord(
                case_id=case.id,
                course_version_id=cv.id,
                role=role,
                verified=True,
            )
            db.add(rec)
            db.flush()
            if with_outcomes:
                db.add(
                    LearningOutcome(
                        course_version_id=cv.id,
                        outcome_code="CLO1",
                        description="Apply core concepts.",
                        bloom_level=3,
                        importance_weight=1.0,
                    )
                )
                db.flush()
            return rec, cv

        src_rec, _ = _side("source", grade="B")
        tgt_rec, _ = _side("target")

        ev = None
        if with_evidence:
            ev = AcademicResultEvidence(
                academic_record_id=src_rec.id,
                course_code=code,
                course_name="Phase 2 Fixture Course",
                semester_number=1,
                academic_year="2023-2024",
                letter_grade="A",
                grade_point=8,
                credit_earned=3.0,
                pass_status="pass",
                source_filename=f"p2_{tag}.pdf",
                provenance="marksheet-transcribed",
                verification_state=STATE_TRANSCRIBED,
                source_pdf_path=f"data/marksheet/p2_{tag}.pdf",
                source_pdf_sha256=f"p2sha{tag}",
                imported_by="phase2 fixture",
            )
            db.add(ev)
            db.flush()

        db.commit()
        return {
            "case_id": case.id,
            "src_rec_id": src_rec.id,
            "tgt_rec_id": tgt_rec.id,
            "ev_id": ev.id if ev is not None else None,
            "code": code,
        }
    finally:
        db.close()


# ----- policy version pinning ------------------------------------------------


def test_analysis_pins_policy_and_curriculum_versions(client, admin_token):
    _as(client, admin_token)
    cid = _case001(client)

    a = _run(client, cid)
    assert a["stale"] is False
    assert a["evidence_fingerprint"] and len(a["evidence_fingerprint"]) == 64
    assert a["policy_version"] and a["policy_version"] != "no-applicable-rules"
    assert a["source_curriculum_version"]
    assert a["target_curriculum_version"]

    # The evaluation endpoint consumes the SAME rules with the SAME version.
    ev = client.post(f"/api/policies/evaluate/{cid}")
    assert ev.status_code == 200, ev.text
    body = ev.json()
    assert body["policy_version"] == a["policy_version"]
    assert body["policy_versions"], body
    for v in body["policy_versions"]:
        assert v.get("version")
        assert "is_illustrative_demo" in v
    for row in body["results"]:
        assert "version" in row
        assert "is_illustrative_demo" in row
    if body["overall_status"] == "not_eligible":
        assert body["reason"], "mandatory failures must carry an explicit reason"

    # An idempotent retry keeps the pin (no duplicate analysis row).
    a2 = _run(client, cid)
    assert a2["id"] == a["id"]
    assert a2["policy_version"] == a["policy_version"]


def test_missing_policy_rules_yield_insufficient_information(client, admin_token):
    _as(client, admin_token)
    tag = uuid.uuid4().hex[:8]
    # Institutions / programme outside every seeded (illustrative) rule scope.
    r = client.post(
        "/api/students",
        json={
            "case_code": f"P2NP-{tag}",
            "name_or_alias": "No Policy Case",
            "previous_institution": f"Independent Prev {tag}",
            "target_institution": f"Independent Target {tag}",
            "programme": "M.Sc Astrophysics",
            "status": "open",
        },
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]

    ev = client.post(f"/api/policies/evaluate/{cid}")
    assert ev.status_code == 200, ev.text
    body = ev.json()
    assert body["overall_status"] == "insufficient_information", body
    assert "No applicable institutional policy rules" in (body["reason"] or "")
    assert body["policy_version"] == "no-applicable-rules"
    assert body["policy_versions"] == []
    # No silent fallback: nothing is evaluated as eligible or not_eligible.
    assert body["blocking_failures"] == []


def test_mandatory_policy_rule_blocks_with_explicit_reason(client, admin_token):
    _as(client, admin_token)
    tag = uuid.uuid4().hex[:8]
    programme = f"P2 Prog {tag}"
    fx = _p2_case(tag=tag, programme=programme)

    rule_code = f"P2MAX-{tag}"
    r = client.post(
        "/api/policies",
        json={
            "rule_code": rule_code,
            "name": "Phase 2 compulsory course gate",
            "rule_type": "compulsory_courses",
            "config": {"compulsory_course_codes": [f"P2NEVER{tag}"]},
            "mandatory": True,
            "programme": programme,
            "enabled": True,
            "version": "1.0",
            "is_illustrative_demo": True,
        },
    )
    assert r.status_code == 201, r.text
    rule_id = r.json()["id"]
    try:
        ev = client.post(f"/api/policies/evaluate/{fx['case_id']}")
        assert ev.status_code == 200, ev.text
        body = ev.json()
        assert body["overall_status"] == "not_eligible", body
        assert rule_code in (body["reason"] or ""), body
        assert any(v["rule_code"] == rule_code for v in body["policy_versions"])
        assert body["policy_version"] != "no-applicable-rules"

        # The analysis pins the same policy version and inherits the gate.
        a = _run(client, fx["case_id"])
        assert a["policy_status"] == "not_eligible"
        assert a["policy_version"] == body["policy_version"]
    finally:
        assert client.delete(f"/api/policies/{rule_id}").status_code == 204


# ----- evidence revisions + stale/retry -------------------------------------


def test_evidence_revision_appended_and_review_links_exact_revision(
    client, admin_token
):
    _as(client, admin_token)
    tag = uuid.uuid4().hex[:8]
    fx = _p2_case(tag=tag, with_evidence=True)
    cid, rid = fx["case_id"], fx["src_rec_id"]

    a1 = _run(client, cid)
    assert a1["stale"] is False

    # 1. Append a corrected transcription as a NEW document revision.
    r = client.post(
        f"/api/records/{rid}/evidence/revision",
        json={"letter_grade": "B", "note": "corrected transcription"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revision"] == 2
    assert body["previous_revision"] == 1
    assert body["state"] == "marksheet_transcribed"
    assert body["submitted_by"] == "Administrator"  # session identity

    # The workspace keeps BOTH revisions (append-only).
    ws = client.get("/api/records/evidence-review", params={"case_id": cid}).json()
    row = next(x for x in ws["rows"] if x["record_id"] == rid)
    assert row["current_revision"] == 2
    assert [x["revision"] for x in row["revisions"]] == [1, 2]

    # The stored analysis becomes stale with a clear reason (never hidden).
    old = next(x for x in _analyses(client, cid) if x["id"] == a1["id"])
    assert old["stale"] is True
    assert "evidence revision" in (old["stale_reason"] or "")

    # 2. Human review decision: session reviewer wins over the request body
    #    and the audit row links the EXACT revision that was reviewed.
    r = client.post(
        f"/api/records/{rid}/evidence-review",
        json={
            "decision": "human_reviewed",
            "reviewer": "Body Spoof Name",
            "note": "checked against scan",
        },
    )
    assert r.status_code == 200, r.text
    decision = r.json()
    assert decision["status"] == "recorded"
    assert decision["reviewer"] == "Administrator"
    assert decision["evidence_revision"] == 2

    ws = client.get("/api/records/evidence-review", params={"case_id": cid}).json()
    row = next(x for x in ws["rows"] if x["record_id"] == rid)
    assert row["state"] == "human_reviewed"
    assert row["current_revision"] == 2
    audit = row["audit"][-1]
    assert audit["reviewer"] == "Administrator"
    assert audit["evidence_revision"] == 2
    assert audit["decision"] == "human_reviewed"


def test_evidence_change_marks_stale_and_retry_is_idempotent(client, admin_token):
    _as(client, admin_token)
    tag = uuid.uuid4().hex[:8]
    fx = _p2_case(tag=tag, with_evidence=True)
    cid = fx["case_id"]

    a1 = _run(client, cid)
    # Identical retry: same fingerprint -> same stored analysis, no duplicate.
    assert _run(client, cid)["id"] == a1["id"]

    # Evidence change -> every stored analysis of the case is marked stale.
    r = client.post(
        f"/api/records/{fx['src_rec_id']}/evidence/revision",
        json={"letter_grade": "C", "note": "second scan"},
    )
    assert r.status_code == 200, r.text
    old = next(x for x in _analyses(client, cid) if x["id"] == a1["id"])
    assert old["stale"] is True

    # A fresh run creates a NEW analysis; the stale one stays as history.
    a2 = _run(client, cid)
    assert a2["id"] != a1["id"]
    assert a2["stale"] is False
    assert len(_analyses(client, cid)) == 2

    # Retry after the fresh run reuses it (still idempotent).
    assert _run(client, cid)["id"] == a2["id"]
    assert len(_analyses(client, cid)) == 2


def test_retry_carries_faculty_review_history_forward(client, admin_token):
    _as(client, admin_token)
    tag = uuid.uuid4().hex[:8]
    fx = _p2_case(
        tag=tag, with_outcomes=True, prereq_text="CS101", with_evidence=True
    )
    cid = fx["case_id"]

    a1 = _run(client, cid)

    # Faculty decisions on a1: an outcome-mapping resolution + a stored
    # prerequisite assessment.
    ws0 = client.get(
        "/api/analysis/faculty-workspace", params={"case_id": cid}
    ).json()
    assert ws0["outcome_mappings"], "fixture must produce outcome mappings"
    pair_id = ws0["pairs"][0]["pair_id"]
    mapping_id = ws0["outcome_mappings"][0]["mapping_id"]

    r = client.post(
        f"/api/analysis/mappings/{mapping_id}/resolve",
        json={"covered": True, "reviewer_notes": "P2 carry note"},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        f"/api/analysis/pairs/{pair_id}/prerequisites/assess",
        json={
            "criterion": "CS101",
            "satisfied": False,
            "reviewer": "Dr Carry",
            "notes": "phase2 fixture",
        },
    )
    assert r.status_code == 201, r.text

    # Evidence revision -> stale -> fresh run carries the reviewer history.
    r = client.post(
        f"/api/records/{fx['src_rec_id']}/evidence/revision",
        json={"letter_grade": "B", "note": "scan v2"},
    )
    assert r.status_code == 200, r.text

    a2 = _run(client, cid)
    assert a2["id"] != a1["id"]
    assert a2["stale"] is False

    # Mapping decision carried onto the matching pair / outcome ids.
    maps = client.get(f"/api/analysis/{a2['id']}/mappings").json()
    carried = [m for m in maps if m.get("reviewer_notes") == "P2 carry note"]
    assert carried, maps
    assert carried[0]["covered_flag"] is True
    assert carried[0]["coverage_status"] == "reviewer_covered"

    # Prerequisite assessment carried onto the matching pair.
    ws1 = client.get(
        "/api/analysis/faculty-workspace", params={"case_id": cid}
    ).json()
    assessments = [a for p in ws1["prerequisites"] for a in p["assessments"]]
    assert any(
        a["criterion"] == "CS101" and a["reviewer"] == "Dr Carry"
        for a in assessments
    ), assessments

    # Append-only case history records the carry-forward.
    events = client.get(f"/api/students/{cid}/events").json()
    runs = [e for e in events if e["event_type"] == "analysis_run"]
    assert runs, events
    detail = json.loads(runs[-1]["detail_json"])
    assert detail["analysis_id"] == a2["id"]
    assert detail["previous_analysis_id"] == a1["id"]
    assert detail["previous_stale"] is True
    assert detail["carried_forward"]["mappings"] >= 1
    assert detail["carried_forward"]["prereq_assessments"] >= 1

    # Idempotent retry after the carry: no third analysis row.
    assert _run(client, cid)["id"] == a2["id"]
    assert len(_analyses(client, cid)) == 2


# ----- faculty workspace -----------------------------------------------------


def test_faculty_workspace_aggregates_case_state(client, admin_token):
    _as(client, admin_token)
    tag = uuid.uuid4().hex[:8]
    # Draft application status must survive the analysis run: the analysis
    # status is reported SEPARATELY from the application status.
    fx = _p2_case(
        tag=tag,
        status="draft",
        with_outcomes=True,
        prereq_text="CS101",
        with_evidence=True,
    )
    cid = fx["case_id"]
    a = _run(client, cid)

    r = client.get("/api/analysis/faculty-workspace", params={"case_id": cid})
    assert r.status_code == 200, r.text
    ws = r.json()
    for key in (
        "case",
        "analysis",
        "policy",
        "evidence",
        "pairs",
        "outcome_mappings",
        "prerequisites",
        "faculty_recommendations",
        "equation_endpoints",
        "note",
    ):
        assert key in ws, key

    # Application status vs analysis status stay separate.
    assert ws["case"]["application_status"] == "draft"
    assert ws["analysis"]["id"] == a["id"]
    assert ws["analysis"]["stale"] is False
    assert ws["analysis"]["policy_version"] == "no-applicable-rules"
    assert "status" in ws["analysis"]

    # Pinned policy block with per-rule versions and an explicit reason.
    assert ws["policy"]["overall_status"] == "insufficient_information"
    assert "No applicable institutional policy rules" in ws["policy"]["reason"]

    # Evidence review state for the case.
    assert ws["evidence"]["rows"]
    assert ws["evidence"]["rows"][0]["record_id"] == fx["src_rec_id"]

    # Pairs: incomplete Eq.5 lists its missing components WITHOUT changing
    # any scoring value.
    assert ws["pairs"], "fixture must produce a candidate pair"
    p = ws["pairs"][0]
    assert p["eq5_status"] != "ok"
    assert "S_lo" in p["eq5_missing_components"]
    assert p["eq5_score"] is None

    # Faculty recommendations (pair-level) are present and clearly advisory.
    assert ws["faculty_recommendations"]
    rec = ws["faculty_recommendations"][0]
    assert rec["pair_id"] == p["pair_id"]
    assert rec["requires_faculty_review"] is True
    assert rec["auto_approved"] is False

    # On-demand Eq.1-7 endpoints.
    assert (
        ws["equation_endpoints"]["equation_trace"]
        == f"/api/analysis/{a['id']}/equation-trace"
    )
    assert ws["equation_endpoints"]["run_analysis"] == "/api/analysis/run"

    # Explicit analysis selection + foreign analysis ids rejected.
    r2 = client.get(
        "/api/analysis/faculty-workspace",
        params={"case_id": cid, "analysis_id": a["id"]},
    )
    assert r2.status_code == 200
    assert r2.json()["analysis"]["id"] == a["id"]

    other = _p2_case(tag=uuid.uuid4().hex[:8])
    other_a = _run(client, other["case_id"])
    r3 = client.get(
        "/api/analysis/faculty-workspace",
        params={"case_id": cid, "analysis_id": other_a["id"]},
    )
    assert r3.status_code == 404


# ----- role denial -----------------------------------------------------------


def test_foreign_case_access_is_denied_by_role(client, admin_token):
    stu_a, pw_a = _mkuser(client, "student")
    stu_b, pw_b = _mkuser(client, "student")
    fac, pw_f = _mkuser(client, "faculty")

    # Student A owns the case.
    _as(client, _login(client, stu_a["username"], pw_a))
    tag = uuid.uuid4().hex[:8]
    r = client.post(
        "/api/students",
        json={
            "case_code": f"P2OWN-{tag}",
            "name_or_alias": "Owned Case",
            "previous_institution": "Old University",
            "target_institution": "New University",
            "programme": "B.Tech Computer Science",
            "status": "open",
        },
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]

    # The owner may read their own case workspace (no analysis yet -> null).
    assert (
        client.get("/api/analysis", params={"case_id": cid}).status_code == 200
    )
    assert (
        client.get(
            "/api/analysis/faculty-workspace", params={"case_id": cid}
        ).status_code
        == 200
    )

    # Another student: denied on every case-scoped Phase 2 surface.
    _as(client, _login(client, stu_b["username"], pw_b))
    assert client.get("/api/analysis", params={"case_id": cid}).status_code == 403
    assert client.post("/api/analysis/run", json={"case_id": cid}).status_code == 403
    assert (
        client.get(
            "/api/analysis/faculty-workspace", params={"case_id": cid}
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/records/evidence-review", params={"case_id": cid}
        ).status_code
        == 403
    )

    # Unassigned faculty: denied as well.
    _as(client, _login(client, fac["username"], pw_f))
    assert client.get("/api/analysis", params={"case_id": cid}).status_code == 403
    assert (
        client.get(
            "/api/analysis/faculty-workspace", params={"case_id": cid}
        ).status_code
        == 403
    )

    # After an explicit assignment the faculty member is allowed.
    _as(client, admin_token)
    r = client.post(
        f"/api/students/{cid}/assign", json={"faculty_user_id": fac["id"]}
    )
    assert r.status_code == 200, r.text
    _as(client, _login(client, fac["username"], pw_f))
    assert (
        client.get(
            "/api/analysis/faculty-workspace", params={"case_id": cid}
        ).status_code
        == 200
    )

    # Unknown cases are 404 for everyone (no existence oracle).
    _as(client, admin_token)
    assert (
        client.get(
            "/api/analysis/faculty-workspace", params={"case_id": 99999999}
        ).status_code
        == 404
    )


# ----- CSRF, logout, explicit provisioning -----------------------------------


def test_cookie_writes_require_csrf_header_and_logout_invalidates_session(
    client,
):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        c.headers.pop("Authorization", None)  # cookie-authenticated client

        r = c.post(
            "/api/auth/login",
            json={
                "username": "admin",
                "password": os.environ["ACADEMIC_ADMIN_PASSWORD"],
            },
        )
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        assert c.cookies.get("credit_session")

        # Safe method: no CSRF header needed.
        assert c.get("/api/auth/me").status_code == 200

        payload = {
            "case_code": f"P2CSRF-{uuid.uuid4().hex[:8]}",
            "name_or_alias": "CSRF Case",
            "previous_institution": "Old University",
            "target_institution": "New University",
            "programme": "B.Tech Computer Science",
            "status": "open",
        }

        # Cookie-authenticated write WITHOUT the custom header -> rejected.
        r = c.post("/api/students", json=payload)
        assert r.status_code == 403, r.text
        assert "CSRF" in r.json()["detail"]

        # Same write WITH X-Requested-With -> allowed.
        r = c.post(
            "/api/students",
            json=payload,
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert r.status_code == 201, r.text

        # Bearer-token writes are not ambient-credential CSRF: no header
        # required (this is what every API test relies on).
        payload2 = dict(payload, case_code=f"P2CSRF-{uuid.uuid4().hex[:8]}")
        r = c.post(
            "/api/students",
            json=payload2,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 201, r.text

        # Logout destroys the session (cookie AND the same token value).
        r = c.post(
            "/api/auth/logout",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert r.status_code == 204
        assert c.get("/api/auth/me").status_code == 401
        # The previously issued token is dead too.
        r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401


def test_admin_password_is_explicitly_provisioned(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import auth as auth_lib
    from app.database import Base

    # 1. Empty install + no env password -> NO admin is created silently.
    engine = create_engine(f"sqlite:///{tmp_path / 'boot.db'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        monkeypatch.delenv("ACADEMIC_ADMIN_PASSWORD", raising=False)
        assert auth_lib.ensure_bootstrap_admin(db) is None

        # 2. Explicit env password -> admin created with THAT password.
        monkeypatch.setenv("ACADEMIC_ADMIN_PASSWORD", "explicit-phase2-pw")
        admin = auth_lib.ensure_bootstrap_admin(db)
        assert admin is not None
        assert admin.username == "admin"
        assert auth_lib.verify_password(
            "explicit-phase2-pw", admin.password_hash
        )
        # Bootstrap runs only on an empty users table.
        assert auth_lib.ensure_bootstrap_admin(db) is None
    finally:
        db.close()

    # 3. The historical fixed default password never works.
    from app.database import SessionLocal

    s = SessionLocal()
    try:
        assert auth_lib.authenticate(s, "admin", "admin123") is None
    finally:
        s.close()


def test_provision_admin_cli_creates_and_resets_explicit_account(monkeypatch):
    from app import auth as auth_lib
    from app import provision_admin
    from app.database import SessionLocal
    from app.models import User

    tag = uuid.uuid4().hex[:8]
    username = f"p2cli_{tag}"
    password = f"cli-pw-{tag}"
    monkeypatch.setenv("ACADEMIC_ADMIN_PASSWORD", password)
    try:
        assert (
            provision_admin.main(["--username", username, "--role", "admin"])
            == 0
        )
        # Existing account without --force is refused (no silent overwrite).
        assert (
            provision_admin.main(["--username", username, "--role", "admin"])
            == 1
        )
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.username == username).first()
            assert user is not None
            assert user.role == "admin"
            assert auth_lib.verify_password(password, user.password_hash)
        finally:
            db.close()
    finally:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.username == username).first()
            if user is not None:
                db.delete(user)
                db.commit()
        finally:
            db.close()
