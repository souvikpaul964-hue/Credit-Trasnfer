"""Phase 3 §§3-7 regressions: grading policy, settings governance,
guest assessment parity/safety, historical preservation, perf no-load."""
from __future__ import annotations

import json
import uuid

import pytest

from tests.test_phase3_pins import _versions
from tests.test_student_eligibility import _as, _login, _mini_case, _src_rec


def test_guest_matches_registered_for_equivalent_inputs(client, env):
    """Same qualified taps -> same categories guest vs registered student."""
    from app.models import AcademicResultEvidence, PreliminaryGrade, StudentCase

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)

    _as(client, _login(client, stu["username"], pw))
    reg = client.get(f"/api/students/{case.id}/eligibility").json()
    reg_cats = {s["course_code"]: s["category"] for s in reg["subjects"]}

    cases_before = db.query(StudentCase).count()
    prelim_before = db.query(PreliminaryGrade).count()
    ev_before = db.query(AcademicResultEvidence).count()

    # Guest endpoint is public: drop auth header.
    client.headers.pop("Authorization", None)
    r = client.post("/api/public/curriculum/guest-assessment", json={
        "source_version_id": v23.id,
        "target_version_id": v26.id,
        "completed_semester": 1,
        "grades": [
            {"course_code": "GRPH101", "grade": "A"},
            {"course_code": "COMM101", "grade": "B"},
            {"course_code": "MATH101", "grade": "A"},
            {"course_code": "WRIT101", "grade": "B"},
        ],
    })
    assert r.status_code == 200, r.text
    guest = r.json()
    assert guest["indicative"] is True
    assert guest["totals"]["credits_officially_recognized"] == 0.0
    guest_cats = {s["course_code"]: s["category"] for s in guest["subjects"]}
    assert guest_cats == reg_cats, (guest_cats, reg_cats)
    # Unverified scale: SGPA explicitly unavailable, never prototype-computed.
    assert guest["grading_scale_status"] == "unverified_prototype_scale"
    assert all(s["computed_sgpa"] is None for s in guest["semester_summaries"])
    assert all(s["sgpa_status"] == "unverified_scale" for s in guest["semester_summaries"])
    # No permanent records created by a guest request.
    assert db.query(StudentCase).count() == cases_before
    assert db.query(PreliminaryGrade).count() == prelim_before
    assert db.query(AcademicResultEvidence).count() == ev_before


def test_guest_validation_and_programmes_catalogue(client, env):
    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)
    client.headers.pop("Authorization", None)

    prog = client.get("/api/public/curriculum/programmes")
    assert prog.status_code == 200, prog.text
    mine = [p for p in prog.json()["programmes"] if p["programme_id"] == v23.programme_id]
    assert mine and {v["id"] for v in mine[0]["versions"]} >= {v23.id, v26.id}

    base = {"source_version_id": v23.id, "target_version_id": v26.id,
            "completed_semester": 1}
    # Unknown course code for the selected source version.
    r = client.post("/api/public/curriculum/guest-assessment", json={
        **base, "grades": [{"course_code": "NOPE999", "grade": "A"}]})
    assert r.status_code == 400
    # Duplicate code.
    r = client.post("/api/public/curriculum/guest-assessment", json={
        **base, "grades": [{"course_code": "GRPH101", "grade": "A"},
                           {"course_code": "GRPH101", "grade": "B"}]})
    assert r.status_code == 400
    # Phase 3A: a recorded grade outside the (unestablished) scale is
    # transcribed as recorded and stays unclassified — accepted, but it
    # contributes no transfer credit and invents no pass.
    r = client.post("/api/public/curriculum/guest-assessment", json={
        **base, "grades": [{"course_code": "GRPH101", "grade": "Z"}]})
    assert r.status_code == 200, r.text
    subj = next(s for s in r.json()["subjects"]
               if s.get("source_course_code") == "GRPH101" or s.get("source_grade") == "Z")
    assert subj["source_grade"] == "Z"
    assert r.json()["totals"]["direct_transfer_credits"] == 0
    # Same version both sides.
    r = client.post("/api/public/curriculum/guest-assessment", json={
        **base, "target_version_id": v23.id, "grades": []})
    assert r.status_code == 400
    # Oversized grade list rejected by schema (resource protection).
    r = client.post("/api/public/curriculum/guest-assessment", json={
        **base, "grades": [{"course_code": f"X{i}", "grade": "A"} for i in range(81)]})
    assert r.status_code == 422


def test_grading_scale_establishment_enables_sgpa(client, env, admin_token):
    case, stu, pw = _mini_case(env, client)
    db = env["db"]

    _as(client, _login(client, stu["username"], pw))
    before = client.get(f"/api/students/{case.id}/eligibility").json()
    sem1 = [s for s in before["semester_summaries"] if s["semester"] == 1][0]
    assert sem1["computed_sgpa"] is None
    assert sem1["sgpa_status"] == "unverified_scale"

    _as(client, admin_token)
    r = client.post("/api/settings/grading_scale", json={"value": {
        "established": True,
        "points": {"O": 10, "A+": 9, "A": 8, "B+": 7, "B": 6, "C": 5, "P": 4, "F": 0},
        "fail_grades": ["F"],
    }})
    assert r.status_code == 200, r.text
    try:
        _as(client, _login(client, stu["username"], pw))
        after = client.get(f"/api/students/{case.id}/eligibility").json()
        sem1b = [s for s in after["semester_summaries"] if s["semester"] == 1][0]
        # GRPH101 A(8)x2 + COMM101 B(6)x3 + MATH101 A(8)x4 + WRIT101 B(6)x3
        # = (16+18+32+18)/12 = 7.0
        assert sem1b["computed_sgpa"] == 7.0
        assert sem1b["sgpa_status"] == "ok"
    finally:
        _as(client, admin_token)
        rr = client.post("/api/settings/grading_scale", json={
            "value": {"established": False}})
        assert rr.status_code == 200
        db.expire_all()


def test_settings_governance_auth_validation_revision(client, env, admin_token):
    case, stu, pw = _mini_case(env, client)

    # Student cannot change settings (router requires admin).
    _as(client, _login(client, stu["username"], pw))
    r = client.post("/api/settings/equivalence_weights", json={
        "value": {"w_s": 1, "w_lo": 0, "w_c": 0, "w_w": 0, "w_p": 0}})
    assert r.status_code == 403

    _as(client, admin_token)
    # Invalid weights rejected (all-zero / negative).
    r = client.post("/api/settings/equivalence_weights", json={
        "value": {"w_s": -1, "w_lo": 0, "w_c": 0, "w_w": 0, "w_p": 0}})
    assert r.status_code == 422
    # Valid change recorded as a revision (restore originals after).
    from app.config import DEFAULT_SETTINGS

    orig = DEFAULT_SETTINGS["equivalence_weights"]
    new_weights = {"w_s": 0.34, "w_lo": 0.3, "w_c": 0.1, "w_w": 0.1, "w_p": 0.16}
    r = client.post("/api/settings/equivalence_weights", json={"value": new_weights})
    assert r.status_code == 200, r.text
    try:
        revs = client.get("/api/settings/revisions").json()
        mine = [x for x in revs if x["key"] == "equivalence_weights" and x["new_value"] == new_weights]
        assert mine and mine[0]["changed_by"]
    finally:
        client.post("/api/settings/equivalence_weights", json={"value": orig})


def test_historical_decision_survives_settings_and_pin_changes(client, env, admin_token):
    from datetime import datetime, timezone

    from app.models import FinalDecision
    from app.services.curriculum_pins import set_case_pins

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)
    decision = FinalDecision(
        case_id=case.id, decision="approved",
        reentry_semester="2026 Sem 2", decided_by_username="reviewer",
        published_at=datetime.now(timezone.utc),
        snapshot_json=json.dumps({"recognized": 12.0}),
    )
    db.add(decision)
    db.commit()
    snapshot_before = decision.snapshot_json

    _as(client, admin_token)
    r = client.post("/api/settings/coverage_threshold", json={"value": 0.5})
    assert r.status_code == 200
    try:
        set_case_pins(db, case, source_version_id=v23.id, target_version_id=v26.id)
        db.commit()
        db.refresh(decision)
        assert decision.snapshot_json == snapshot_before
        assert decision.decision == "approved"
        assert decision.published_at is not None
    finally:
        client.post("/api/settings/coverage_threshold", json={"value": 0.75})
        db.expire_all()


def test_dashboard_requests_do_not_load_sbert(client, env, monkeypatch):
    """Repeated eligibility calls must not initialize heavyweight models."""
    import app.engines.semantic_engine as se

    calls = {"n": 0}
    orig = se._try_load_model

    def counting():
        calls["n"] += 1
        return orig()

    monkeypatch.setattr(se, "_try_load_model", counting)
    case, stu, pw = _mini_case(env, client)
    _as(client, _login(client, stu["username"], pw))
    for _ in range(2):
        body = client.get(f"/api/students/{case.id}/eligibility")
        assert body.status_code == 200, body.text
    assert calls["n"] == 0


def test_syllabus_fingerprint_is_content_addressed(env, client):
    from app.models import SyllabusCourse
    from app.services.analysis_state import syllabus_fingerprint

    case, stu, pw = _mini_case(env, client)
    db = env["db"]
    v23, v26 = _versions(db, case)
    fp1 = syllabus_fingerprint(db, [v23.id, v26.id])
    sc = (
        db.query(SyllabusCourse)
        .filter_by(course_code="CALC201")
        .order_by(SyllabusCourse.id.desc())
        .first()
    )
    assert sc is not None and sc.modules
    sc.modules[0].content = "utterly different content after the fact"
    db.commit()
    fp2 = syllabus_fingerprint(db, [v23.id, v26.id])
    assert fp1 != fp2
    _ = uuid  # keep linters quiet about fixture-only import parity
