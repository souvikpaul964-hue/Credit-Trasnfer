"""Phase 8 focused final verification: authorized allocation, PDF/snapshot
consistency, concurrent publication atomicity, recommendation/approver
separation, historical explainability. Synthetic fixtures only."""
from __future__ import annotations

import json
import threading

import pytest

from app.models import Competency, CompetencyAssessment, Setting
from tests.test_phase3_decision import _approve, _as, _assign_case, _lab, _run_eligible, _setup_users


def _eligible_lab(env, client, admin_token, name):
    users = _setup_users(client, admin_token)
    lab = _lab(env, name)
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
    lab.case.is_illustrative_demo = False
    env["db"].commit()
    a = _run_eligible(env, lab)
    return users, lab, a


def test_split_allocation_requires_authorized_rule(env, client, admin_token):
    """§1: free-text justification + source cap alone must NOT establish a
    split allocation. Without an authorized allocation rule in institutional
    configuration the split stays rejected; with one (in scope) it publishes."""
    users, lab, a = _eligible_lab(env, client, admin_token, "P8FVSplit")
    pair = a.pairs[0]
    source_id = pair.source_record_id
    source_credits = float(pair.source_credits or 4.0)
    split_items = [
        {"source_record_id": source_id, "pair_id": pair.id,
         "course_code": pair.target_code, "course_title": "T1",
         "credits": source_credits / 2, "basis": "Approver free-text justification."},
        {"source_record_id": source_id, "pair_id": pair.id,
         "course_code": "XX999", "course_title": "T2",
         "credits": source_credits / 2, "basis": "Approver free-text justification."},
    ]

    _as(client, users["approver"]["token"])
    r = _approve(client, lab.case.id, recognized_items=split_items)
    assert r.status_code == 400, r.text
    assert "allocation rule" in r.text

    # Authorized rule configured (institution-scoped, active, stored row).
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        _row = db.query(Setting).filter_by(key="shared_source_allocation_rules").first()
        _val = json.dumps([{
            "code": "P8FV-RULE", "title": "Focused split rule", "active": True,
            "applicable_institutions": [lab.case.target_institution],
            "justification_required": True,
        }])
        if _row is None:
            db.add(Setting(
                key="shared_source_allocation_rules", value_json=_val,
                is_illustrative_default=False,
            ))
        else:
            _row.value_json = _val
            _row.is_illustrative_default = False
        db.commit()
    finally:
        db.close()
    try:
        r = _approve(client, lab.case.id, recognized_items=split_items)
        assert r.status_code == 201, r.text
        assert r.json()["recognized_total"] == source_credits
    finally:
        db = SessionLocal()
        try:
            db.query(Setting).filter_by(key="shared_source_allocation_rules").delete()
            db.commit()
        finally:
            db.close()


def test_concurrent_publication_exactly_one_terminal(env, client, admin_token):
    """§3: simultaneous conflicting publishes leave exactly one terminal
    decision, no duplicates, no partial state."""
    users, lab, a = _eligible_lab(env, client, admin_token, "P8FVConc")
    approver_id = users["approver"]["id"]
    barrier = threading.Barrier(2)
    outcomes: list = []

    def attempt():
        from app.database import SessionLocal
        from app.models import User
        from app.services.decision_service import publish_decision

        db = SessionLocal()
        try:
            user = db.get(User, approver_id)
            case = db.get(type(lab.case), lab.case.id)
            barrier.wait(timeout=10)
            out = publish_decision(db, user, case, {
                "decision": "approved", "reentry_semester": "2026 Sem 1",
            })
            outcomes.append(("ok", out["recognized_total"]))
        except Exception as exc:  # noqa: BLE001 - recorded for assertion
            db.rollback()
            outcomes.append(("err", f"{type(exc).__name__}:{getattr(exc, 'status_code', '')}:{exc}"))
        finally:
            db.close()

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    oks = [o for o in outcomes if o[0] == "ok"]
    errs = [o for o in outcomes if o[0] == "err"]
    assert len(oks) == 1, outcomes
    assert len(errs) == 1, outcomes
    assert "409" in errs[0][1], outcomes

    from app.database import SessionLocal
    from app.models import FinalDecision, RecognizedCredit

    db = SessionLocal()
    try:
        decisions = db.query(FinalDecision).filter_by(case_id=lab.case.id).all()
        assert len(decisions) == 1
        assert decisions[0].snapshot_json
        credits = db.query(RecognizedCredit).filter_by(case_id=lab.case.id).all()
        snap = json.loads(decisions[0].snapshot_json)
        assert round(sum(c.credits for c in credits), 3) == snap["decision"]["recognized_total"]
        assert len(credits) == len(snap["recognized_items"])
    finally:
        db.close()


def test_final_pdf_matches_snapshot(env, client, admin_token):
    """§2: generated final PDF text agrees with the immutable snapshot on
    outcome, courses, credits, reason, authority and totals — including
    after later configuration/evidence changes."""
    users, lab, a = _eligible_lab(env, client, admin_token, "P8FVPdf")
    reason = "Phase8 focused verification reason."
    _as(client, users["approver"]["token"])
    r = _approve(client, lab.case.id, reason=reason)
    assert r.status_code == 201, r.text
    snap = client.get(f"/api/decisions/case/{lab.case.id}/snapshot").json()
    pub = snap["decision"]
    items = snap["recognized_items"]

    def pdf_text():
        resp = client.get(f"/api/reports/case/{lab.case.id}/final/pdf")
        assert resp.status_code == 200, resp.text[:200]
        import fitz

        doc = fitz.open(stream=resp.content, filetype="pdf")
        return "\n".join(page.get_text() for page in doc)

    text = pdf_text()
    assert "APPROVED" in text
    for it in items:
        if it.get("course_code"):
            assert it["course_code"] in text
    assert str(pub["recognized_total"]) in text or f"{pub['recognized_total']:.0f}" in text or \
        f"{pub['recognized_total']:.1f}" in text
    assert reason in text
    assert users["approver"]["username"] in text

    # Historical consistency: stale marking afterwards changes nothing.
    db = env["db"]
    a.stale = True
    a.stale_reason = "phase8 focused synthetic post-publish change"
    db.commit()
    snap_after = client.get(f"/api/decisions/case/{lab.case.id}/snapshot").json()
    assert snap_after == snap
    text_after = pdf_text()
    assert "APPROVED" in text_after and reason in text_after


def test_terminal_context_frozen_from_snapshot(env, client, admin_token):
    """§5: after publication, decision_context credits/explanations come
    from the frozen snapshot — later gap/policy changes do not rewrite it."""
    users, lab, a = _eligible_lab(env, client, admin_token, "P8FVHist")
    _as(client, users["approver"]["token"])
    r = _approve(client, lab.case.id)
    assert r.status_code == 201, r.text
    snap = client.get(f"/api/decisions/case/{lab.case.id}/snapshot").json()

    ctx1 = client.get(f"/api/decisions/case/{lab.case.id}").json()["decision_context"]
    assert ctx1["readiness"]["state"] == "decision_published"
    assert ctx1["credits"] == snap["credits"]

    db = env["db"]
    a.stale = True
    a.stale_reason = "phase8 focused synthetic change"
    comp = Competency(code="P8FV-COMP", name="Post-publish gap comp")
    db.add(comp)
    db.flush()
    from app.models import CompetencyGap

    db.add(CompetencyGap(
        case_id=lab.case.id, competency_id=comp.id, required_level=3.0,
        demonstrated_level=0.0, gap_status="assessed_gap", validation_status="pending",
        evidence_source="phase8_focused_synthetic",
    ))
    db.commit()

    ctx2 = client.get(f"/api/decisions/case/{lab.case.id}").json()["decision_context"]
    assert ctx2["credits"] == snap["credits"]
    joined = "\n".join(ctx2["explanations"])
    assert "snapshot" in joined.lower()
    assert str(snap["decision"]["recognized_total"]) in joined
    # Post-publish synthetic gap must not rewrite historical unresolved gaps.
    assert all(g.get("competency_id") != comp.id for g in ctx2["unresolved_gaps"])


def test_allocation_rule_via_settings_api(env, client, admin_token):
    """§14: administrators configure allocation rules through the governed
    settings API (validated, revision-audited); invalid entries fail 422
    and an in-scope active rule enables the justified split."""
    users, lab, a = _eligible_lab(env, client, admin_token, "P8FVRule")
    pair = a.pairs[0]
    source_id = pair.source_record_id
    source_credits = float(pair.source_credits or 4.0)
    split_items = [
        {"source_record_id": source_id, "pair_id": pair.id,
         "course_code": pair.target_code, "course_title": "T1",
         "credits": source_credits / 2, "basis": "Justified split part 1."},
        {"source_record_id": source_id, "pair_id": pair.id,
         "course_code": "XX999", "course_title": "T2",
         "credits": source_credits / 2, "basis": "Justified split part 2."},
    ]
    _as(client, users["approver"]["token"])
    r = _approve(client, lab.case.id, recognized_items=split_items)
    assert r.status_code == 400 and "allocation rule" in r.text

    _as(client, users["admin"]["token"])
    # Missing explicit active flag -> rejected (never silently live).
    r = client.post("/api/settings/shared_source_allocation_rules", json={
        "value": [{"code": "R1", "title": "Rule One"}],
    })
    assert r.status_code == 422, r.text

    r = client.post("/api/settings/shared_source_allocation_rules", json={
        "value": [{
            "code": "P8FV-RULE", "title": "Focused split rule", "active": True,
            "applicable_institutions": [lab.case.target_institution],
        }],
    })
    assert r.status_code == 200, r.text
    try:
        _as(client, users["approver"]["token"])
        r = _approve(client, lab.case.id, recognized_items=split_items)
        assert r.status_code == 201, r.text
        assert r.json()["recognized_total"] == source_credits
    finally:
        from app.database import SessionLocal
        from app.models import Setting

        db = SessionLocal()
        try:
            db.query(Setting).filter_by(key="shared_source_allocation_rules").delete()
            db.commit()
        finally:
            db.close()


def test_terminal_validated_competencies_frozen(env, client, admin_token):
    """§14: assessments appended AFTER publication do not enter the
    historical decision context's validated competencies."""
    users, lab, a = _eligible_lab(env, client, admin_token, "P8FVVal")
    _as(client, users["approver"]["token"])
    assert _approve(client, lab.case.id).status_code == 201

    db = env["db"]
    late = Competency(code="P8FV-LATE", name="Late comp")
    db.add(late)
    db.flush()
    from datetime import date

    db.add(CompetencyAssessment(
        case_id=lab.case.id, competency_id=late.id, assessment_type="practical",
        rubric="late rubric", demonstrated_proficiency=3.0,
        assessment_date=date.today().isoformat(), reviewer="late-reviewer",
        validation_outcome="sufficient",
    ))
    db.commit()

    ctx = client.get(f"/api/decisions/case/{lab.case.id}").json()["decision_context"]
    assert all(v.get("competency_name") != "Late comp" for v in ctx["validated_competencies"])
    assert all(v.get("competency_id") != late.id for v in ctx["validated_competencies"])


def test_returned_for_review_keeps_case_decidable(env, client, admin_token):
    """§4: returned-for-review is a recorded non-terminal outcome with a
    reason; the case remains decidable and the later approval is separate."""
    users, lab, a = _eligible_lab(env, client, admin_token, "P8FVRet")
    _as(client, users["approver"]["token"])
    r = client.post(f"/api/decisions/case/{lab.case.id}", json={
        "decision": "returned", "reason": "Phase8: further evidence requested.",
    })
    assert r.status_code == 201, r.text
    db = env["db"]
    db.expire_all()
    assert lab.case.status == "awaiting_review"
    assert lab.case.correction_reason == "Phase8: further evidence requested."

    view = client.get(f"/api/decisions/case/{lab.case.id}").json()
    assert view["terminal"] is False
    assert view["latest"]["decision"] == "returned"

    r = _approve(client, lab.case.id)
    assert r.status_code == 201, r.text
    view = client.get(f"/api/decisions/case/{lab.case.id}").json()
    assert view["terminal"] is True
    assert [d["decision"] for d in view["decisions"]] == ["returned", "approved"]
