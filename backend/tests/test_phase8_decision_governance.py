"""Phase 8 decision governance: canonical decision context, Phase 7
validation-integrity consumption, shared-source allocation guard, and
historical snapshot preservation. Synthetic fixtures only (inherited Lab /
Phase 7 helpers); isolated shared test DB via conftest."""
from __future__ import annotations

import pytest

from app.models import CompetencyAssessment, Setting
from app.services.decision_service import mandatory_incomplete_items
from tests.test_phase3_decision import _approve, _as, _assign_case, _lab, _run_eligible, _setup_users
from tests.test_phase6_pathways import _snap  # noqa: F401  (registers snapshot fixture)
from tests.test_phase7_recovery_cycle import (  # noqa: F401
    _generate_and_authorize,
    _select_pathway,
    _set_list_setting,
    _setup,
)


@pytest.fixture(autouse=True)
def _restore_pathway_settings():
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        before = {
            key: db.query(Setting).filter(Setting.key == key).first()
            for key in ("alternative_pathways", "competency_assessment_mechanisms")
        }
        snapshots = {
            key: (row.value_json if row is not None else None)
            for key, row in before.items()
        }
        yield
    finally:
        for key, value in snapshots.items():
            row = db.query(Setting).filter(Setting.key == key).first()
            if value is None:
                if row is not None:
                    db.delete(row)
            elif row is None:
                db.add(Setting(key=key, value_json=value, is_illustrative_default=False))
            else:
                row.value_json = value
        db.commit()
        db.close()


def _register_p7_cleanup(env, ctx):
    """Remove the Phase 7 _setup chain (case, 2093/2094 curricula, comp,
    resource) at env teardown so later modules see a clean catalog."""
    case = ctx["case"]
    cv_s_id = case.source_curriculum_version_id
    cv_t_id = case.target_curriculum_version_id
    comp_id = ctx["comp"].id
    res_id = ctx["resource"].id
    case_id = case.id

    def _clean(db):
        from app.models import (
            Competency,
            CompetencyRequirement,
            CourseVersion,
            CurriculumCourse,
            CurriculumVersion,
            Programme,
            RecoveryResource,
            Semester,
            StudentCase,
            University,
        )

        case_row = db.get(StudentCase, case_id)
        prog_id = None
        if case_row is not None:
            for cv_id in (cv_s_id, cv_t_id):
                cv = db.get(CurriculumVersion, cv_id) if cv_id else None
                if cv is not None:
                    prog_id = cv.programme_id
            db.delete(case_row)
            db.flush()
        db.query(CompetencyRequirement).filter_by(competency_id=comp_id).delete()
        db.flush()
        for rid in (comp_id,):
            row = db.get(Competency, rid)
            if row is not None:
                db.delete(row)
        row = db.get(RecoveryResource, res_id)
        if row is not None:
            db.delete(row)
        db.flush()
        for cv_id in (cv_s_id, cv_t_id):
            if not cv_id:
                continue
            offerings = (
                db.query(CurriculumCourse)
                .filter_by(curriculum_version_id=cv_id)
                .all()
            )
            for off in offerings:
                for cov in db.query(CourseVersion).filter_by(curriculum_offering_id=off.id).all():
                    db.delete(cov)
                db.flush()
                db.delete(off)
            db.flush()
            for sem in db.query(Semester).filter_by(curriculum_version_id=cv_id).all():
                db.delete(sem)
            db.flush()
            cv = db.get(CurriculumVersion, cv_id)
            if cv is not None:
                db.delete(cv)
            db.flush()
        if prog_id:
            prog = db.get(Programme, prog_id)
            if prog is not None:
                uni_id = prog.university_id
                db.delete(prog)
                db.flush()
                uni = db.get(University, uni_id)
                if uni is not None and not uni.programmes:
                    db.delete(uni)
        db.flush()

    env["created"].setdefault("finalizers", []).append(_clean)


def _p7_validated(env, client):
    """Phase 7 Scenario A up to a validated competency; returns ctx + item."""
    ctx = _setup(env, client)
    _register_p7_cleanup(env, ctx)
    db = ctx["db"]
    _select_pathway(client, ctx)
    plan = _generate_and_authorize(client, ctx)
    item = plan["items"][0]
    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "Phase 8 validation evidence"},
    )
    assert r.status_code == 201, r.text
    submission_id = r.json()["submissions"][-1]["id"]
    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={"outcome": "sufficient", "explanation": "Phase 8: criteria met."},
    )
    assert r.status_code == 201, r.text
    assert r.json()["competency_validation_status"] == "validated"
    return ctx, item


def test_missing_recorded_rubric_does_not_satisfy_mandatory_criteria(env, client, _snap):
    """§8: a sufficient assessment with NO recorded rubric/provenance must
    not silently satisfy a currently mandatory assessment criterion."""
    ctx, item = _p7_validated(env, client)
    db = ctx["db"]
    case = ctx["case"]
    assert mandatory_incomplete_items(db, case) == []

    row = (
        db.query(CompetencyAssessment)
        .filter_by(case_id=case.id, competency_id=ctx["comp"].id, validation_outcome="sufficient")
        .one()
    )
    assert row.rubric  # bridge recorded the authorized criteria
    row.rubric = None  # simulate legacy/provenance-less sufficient row
    db.commit()

    incomplete = mandatory_incomplete_items(db, case)
    assert len(incomplete) == 1, incomplete
    assert incomplete[0]["incomplete_reason"] == "competency_not_validated"
    # Historical row preserved, not deleted or rewritten away.
    assert db.get(CompetencyAssessment, row.id) is not None


def test_later_insufficient_supersedes_earlier_sufficient(env, client, _snap):
    """§8: an earlier sufficient assessment cannot bypass a later applicable
    insufficient assessment for the same competency."""
    ctx, item = _p7_validated(env, client)
    db = ctx["db"]
    case = ctx["case"]
    assert mandatory_incomplete_items(db, case) == []

    from datetime import date

    db.add(CompetencyAssessment(
        case_id=case.id,
        competency_id=ctx["comp"].id,
        assessment_type="practical",
        rubric=(item["assessment_criteria"] or ""),
        required_score=None,
        demonstrated_result=None,
        demonstrated_proficiency=1.0,
        assessment_date=date.today().isoformat(),
        reviewer=ctx["faculty"].username,
        evidence_notes="Phase 8: later insufficient judgement.",
        validation_outcome="insufficient",
    ))
    db.commit()

    incomplete = mandatory_incomplete_items(db, case)
    assert len(incomplete) == 1, incomplete
    assert incomplete[0]["incomplete_reason"] == "competency_not_validated"


def test_decision_context_ready_and_explainable(env, client, admin_token):
    users = _setup_users(client, admin_token)
    lab = _lab(env, "P8Ctx")
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
    lab.case.is_illustrative_demo = False
    env["db"].commit()
    a = _run_eligible(env, lab)

    _as(client, users["approver"]["token"])
    r = client.get(f"/api/decisions/case/{lab.case.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ready"] is True and body["blockers"] == []

    ctx = body["decision_context"]
    assert ctx["readiness"]["state"] == "ready_for_decision"
    assert ctx["readiness"]["blockers"] == []
    assert ctx["analysis"]["id"] == a.id
    assert ctx["credits"]["recognized"] is not None  # proposed total pre-publish
    assert "selected_pathway" in ctx and "recovery" in ctx
    assert "shared_source_conflicts" in ctx and "unresolved_gaps" in ctx
    explanations = ctx["explanations"]
    assert isinstance(explanations, list) and explanations
    joined = "\n".join(str(e) for e in explanations)
    assert "policy" in joined.lower()
    # No fabricated confidence percentages anywhere in the context payload.
    assert "confidence" not in str(ctx).lower()


def test_decision_context_categories(env, client, admin_token):
    users = _setup_users(client, admin_token)

    # Policy-blocked: mandatory min_grade rule fails (grade A < required O+ synthetic).
    lab = _lab(env, "P8Pol", grade="A", min_grade="O")
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
    lab.case.is_illustrative_demo = False
    env["db"].commit()
    _run_eligible(env, lab)
    _as(client, users["approver"]["token"])
    ctx = client.get(f"/api/decisions/case/{lab.case.id}").json()["decision_context"]
    assert ctx["readiness"]["state"] == "policy_blocked", ctx["readiness"]

    # Recovery-pending: Phase 7 case with mandatory incomplete recovery.
    p7 = _setup(env, client)
    _register_p7_cleanup(env, p7)
    _select_pathway(client, p7)
    _generate_and_authorize(client, p7)
    _as(client, p7["faculty_token"])
    ctx = client.get(f"/api/decisions/case/{p7['case'].id}").json()["decision_context"]
    assert ctx["readiness"]["state"] == "recovery_pending", ctx["readiness"]
    assert ctx["selected_pathway"] is not None
    assert ctx["recovery"]["mandatory_incomplete"]


def test_shared_source_split_requires_justification_and_source_cap(env, client, admin_token):
    """§9: reusing one source record for two targets at full value each is
    rejected; a justified split within the source credits publishes once."""
    users = _setup_users(client, admin_token)
    lab = _lab(env, "P8Split")
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
    lab.case.is_illustrative_demo = False
    env["db"].commit()
    a = _run_eligible(env, lab)
    pair = a.pairs[0]
    source_id = pair.source_record_id
    target_code = pair.target_code
    source_credits = float(pair.source_credits) if pair.source_credits else 4.0

    _as(client, users["approver"]["token"])
    # Double-spend: same source, two full-value targets, no justification.
    r = _approve(
        client, lab.case.id,
        recognized_items=[
            {"source_record_id": source_id, "pair_id": pair.id,
             "course_code": target_code, "course_title": "T1",
             "credits": source_credits, "basis": ""},
            {"source_record_id": source_id, "pair_id": pair.id,
             "course_code": "XX999", "course_title": "T2",
             "credits": source_credits, "basis": ""},
        ],
    )
    assert r.status_code == 400, r.text

    # Phase 8 focused §1: free-text justification alone (even within the
    # source cap) does not establish an allocation — an authorized rule in
    # institutional configuration is also required.
    justified_split = [
        {"source_record_id": source_id, "pair_id": pair.id,
         "course_code": target_code, "course_title": "T1",
         "credits": source_credits / 2, "basis": "Authorized split part 1 (evidence)."},
        {"source_record_id": source_id, "pair_id": pair.id,
         "course_code": "XX999", "course_title": "T2",
         "credits": source_credits / 2, "basis": "Authorized split part 2 (evidence)."},
    ]
    r = _approve(client, lab.case.id, recognized_items=justified_split)
    assert r.status_code == 400, r.text
    assert "allocation rule" in r.text

    # With an authorized, in-scope allocation rule configured, the
    # justified split within the source credits publishes exactly once.
    import json as _json

    from app.database import SessionLocal as _SL
    from app.models import Setting as _Setting

    _db = _SL()
    try:
        _row = _db.query(_Setting).filter_by(key="shared_source_allocation_rules").first()
        _val = _json.dumps([{
            "code": "P8-SPLIT-RULE", "title": "Focused split rule", "active": True,
            "applicable_institutions": [lab.case.target_institution],
        }])
        if _row is None:
            _db.add(_Setting(
                key="shared_source_allocation_rules", value_json=_val,
                is_illustrative_default=False,
            ))
        else:
            _row.value_json = _val
            _row.is_illustrative_default = False
        _db.commit()
    finally:
        _db.close()
    try:
        r = _approve(client, lab.case.id, recognized_items=justified_split)
        assert r.status_code == 201, r.text
        assert r.json()["recognized_total"] == source_credits
    finally:
        _db = _SL()
        try:
            _db.query(_Setting).filter_by(key="shared_source_allocation_rules").delete()
            _db.commit()
        finally:
            _db.close()

    # Repeated publication cannot duplicate the decision or credits.
    r = _approve(client, lab.case.id)
    assert r.status_code == 409, r.text


def test_historical_snapshot_survives_configuration_change(env, client, admin_token):
    """§13/Scenario F: after publication, curriculum/policy/recovery
    configuration changes never rewrite the frozen decision or its PDF."""
    users = _setup_users(client, admin_token)
    lab = _lab(env, "P8Hist")
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
    lab.case.is_illustrative_demo = False
    env["db"].commit()
    a = _run_eligible(env, lab)

    _as(client, users["approver"]["token"])
    r = _approve(client, lab.case.id)
    assert r.status_code == 201, r.text
    snap_before = client.get(f"/api/decisions/case/{lab.case.id}/snapshot").json()
    total_before = snap_before["decision"]["recognized_total"]

    # Mutate live configuration/evidence state after publication.
    db = env["db"]
    a.stale = True
    a.stale_reason = "phase8 synthetic post-publish change"
    db.commit()

    snap_after = client.get(f"/api/decisions/case/{lab.case.id}/snapshot").json()
    assert snap_after == snap_before
    assert snap_after["decision"]["recognized_total"] == total_before

    pdf = client.get(f"/api/reports/case/{lab.case.id}/final/pdf")
    assert pdf.status_code == 200, pdf.text[:200]
    assert pdf.content[:4] == b"%PDF"


def test_unauthorized_publication_rejected(env, client, admin_token):
    """§11: student and non-approver faculty cannot publish; admin role
    alone (without can_approve) cannot publish either."""
    users = _setup_users(client, admin_token)
    lab = _lab(env, "P8Auth")
    _assign_case(lab.case.id, users["student"]["id"], users["faculty"]["id"])
    lab.case.is_illustrative_demo = False
    env["db"].commit()
    _run_eligible(env, lab)

    for token in (users["student"]["token"], users["faculty"]["token"], users["admin"]["token"]):
        _as(client, token)
        r = _approve(client, lab.case.id)
        assert r.status_code == 403, (r.status_code, r.text)
