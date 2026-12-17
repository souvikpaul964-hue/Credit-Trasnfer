"""Phase 7 adaptive recovery cycle: pathway selection -> authorized plan ->
student submission -> faculty assessment -> competency validation ->
revision on insufficient evidence. Synthetic fixtures only; the live DB is
never touched (shared conftest temp DB)."""
from __future__ import annotations

import pytest

from app import auth as auth_lib
from app.models import (
    Competency,
    CompetencyAssessment,
    CompetencyGap,
    CompetencyRequirement,
    PathwaySelection,
    RecoveryItem,
    RecoveryPlan,
    RecoveryResource,
    Setting,
)
from app.services.decision_service import mandatory_incomplete_items
from tests.test_phase6_pathways import (  # noqa: F401  (_snap registers the fixture)
    _case_with_source,
    _pin,
    _set_list_setting,
    _snap,
    _source,
    _two_version_chain,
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


def _user(db, role, label):
    import uuid

    username = f"p7{label}{uuid.uuid4().hex[:6]}"
    user = auth_lib.create_user(db, username, "p7-password-123", role, full_name=label)
    return user, auth_lib.create_session(db, user)


def _as(client, token):
    client.headers["Authorization"] = f"Bearer {token}"


def _setup(env, client, *, demo=False):
    """Production chain + competency requirement + gap + users + case.

    Returns dict with db, case, gap, resource, faculty/student tokens.
    """
    db = env["db"]
    uni, prog, cv_s, cv_t, sv, tv = _two_version_chain(db)

    import uuid

    comp = Competency(code=f"P7-{uuid.uuid4().hex[:6]}", name="P7 Competency")
    db.add(comp)
    db.flush()
    db.add(CompetencyRequirement(
        competency_id=comp.id, course_version_id=tv.id,
        outcome_id=tv.outcomes[0].id, required_level=3.0,
        criticality=5, urgency=4,
    ))
    resource = RecoveryResource(
        code=f"P7R-{uuid.uuid4().hex[:6]}", title="Bridge module",
        activity_type="bridge_module", competency_codes=comp.code,
        is_illustrative_demo=False, is_active=True, estimated_hours=10,
        validation_method="Practical demonstration",
    )
    db.add(resource)
    _set_list_setting(db, "competency_assessment_mechanisms", [{
        "code": "P7-MECH", "title": "Authorized practical",
        "assessment_type": "practical", "competency_codes": [comp.code],
        "rubric": "P7 rubric", "required_score": 60, "active": True,
    }])

    gap = CompetencyGap(
        case_id=0,  # patched below once the case exists
        competency_id=comp.id,
        required_level=3.0, demonstrated_level=1.0,
        raw_gap=2.0, normalized_severity=0.667,
        criticality=5, urgency=4, priority_score=0.5,
        gap_status="assessed_gap", validation_status="pending",
        evidence_source="synthetic_phase7_fixture",
    )

    case = _case_with_source(db, uni.name)
    if demo:
        case.is_illustrative_demo = True
    _source(db, case, sv, "CS101", grade="A")
    _pin(db, case, cv_s, cv_t)

    gap.case_id = case.id
    db.add(gap)
    db.flush()

    student, student_token = _user(db, "student", "stu")
    faculty, faculty_token = _user(db, "faculty", "fac")
    case.user_id = student.id
    case.assigned_faculty_id = faculty.id
    db.commit()
    return {
        "db": db, "case": case, "gap": gap, "comp": comp, "resource": resource,
        "student": student, "student_token": student_token,
        "faculty": faculty, "faculty_token": faculty_token,
        "cv_t": cv_t,
    }


def _select_pathway(client, ctx):
    _as(client, ctx["faculty_token"])
    ctx_body = client.get(f"/api/pathways/cases/{ctx['case'].id}").json()
    candidates = ctx_body["case_pathway"]["candidate_pathways"]
    assert candidates, ctx_body["case_pathway"]
    candidate = candidates[0]
    r = client.post(
        f"/api/pathways/cases/{ctx['case'].id}/selection",
        json={"pathway_id": candidate["pathway_id"], "fingerprint": ctx_body["fingerprint"]},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _generate_and_authorize(client, ctx, *, with_criteria=True):
    _as(client, ctx["faculty_token"])
    r = client.post(f"/api/recovery/plans/generate/{ctx['case'].id}", json={})
    assert r.status_code == 201, r.text
    plan = r.json()
    item = plan["items"][0]
    if with_criteria:
        r = client.patch(
            f"/api/recovery/items/{item['id']}/criteria",
            json={"assessment_criteria": "Demonstrate the competency in a practical task."},
        )
        assert r.status_code == 200, r.text
    r = client.post(f"/api/recovery/plans/{plan['id']}/authorize", json={})
    assert r.status_code == 200, r.text
    return r.json()


def test_scenario_a_successful_recovery_cycle(env, client, _snap):
    ctx = _setup(env, client)
    db = ctx["db"]
    case = ctx["case"]

    selection = _select_pathway(client, ctx)
    assert selection["selection_status"] == "selected"
    # Selection alone creates no plan/obligations.
    assert db.query(RecoveryPlan).filter_by(case_id=case.id).count() == 0

    plan = _generate_and_authorize(client, ctx)
    assert plan["status"] == "authorized"
    assert plan["pathway_selection_id"] == selection["id"]
    item = plan["items"][0]

    incomplete = mandatory_incomplete_items(db, case)
    assert [i["item_id"] for i in incomplete] == [item["id"]]

    # Student cannot self-complete via progress PATCH.
    _as(client, ctx["student_token"])
    r = client.patch(f"/api/recovery/items/{item['id']}/status", json={"completion_status": "completed"})
    assert r.status_code == 403

    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "My bridge work evidence v1"},
    )
    assert r.status_code == 201, r.text
    view = r.json()
    assert view["submission_state"] == "awaiting_assessment"
    assert view["verified"] is False
    assert view["competency_validation_status"] == "pending"
    submission_id = view["submissions"][-1]["id"]

    # Duplicate identical submission while awaiting assessment -> 409.
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "My bridge work evidence v1"},
    )
    assert r.status_code == 409

    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={"outcome": "sufficient", "explanation": "Criteria met in the practical task."},
    )
    assert r.status_code == 201, r.text
    view = r.json()
    assert view["verified"] is True
    assert view["competency_validation_status"] == "validated"

    # Competency track bridged: validated assessment + gap closed via Eq.6.
    comp_assessment = (
        db.query(CompetencyAssessment)
        .filter_by(case_id=case.id, competency_id=ctx["comp"].id, validation_outcome="sufficient")
        .first()
    )
    assert comp_assessment is not None
    assert comp_assessment.demonstrated_proficiency == 3.0
    db.expire_all()
    gap = db.get(CompetencyGap, ctx["gap"].id)
    assert gap.gap_status == "no_gap_assessed"
    assert gap.validation_status == "validated"

    # Decision blocker cleared for this obligation.
    assert mandatory_incomplete_items(db, case) == []


def test_scenario_b_insufficient_then_revision(env, client, _snap):
    ctx = _setup(env, client)
    db = ctx["db"]
    case = ctx["case"]
    _select_pathway(client, ctx)
    plan = _generate_and_authorize(client, ctx)
    item = plan["items"][0]

    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "First attempt evidence"},
    )
    assert r.status_code == 201, r.text
    submission_id = r.json()["submissions"][-1]["id"]

    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={
            "outcome": "insufficient",
            "explanation": "Core concept not yet demonstrated.",
            "request_resubmission": True,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["verified"] is False

    # Insufficient attempt preserved + competency still a gap.
    insufficient = (
        db.query(CompetencyAssessment)
        .filter_by(case_id=case.id, competency_id=ctx["comp"].id, validation_outcome="insufficient")
        .all()
    )
    assert len(insufficient) == 1
    db.expire_all()
    gap = db.get(CompetencyGap, ctx["gap"].id)
    assert gap.validation_status == "still_gap"

    # Adaptive revision proposed automatically, scoped to remaining gaps.
    revisions = (
        db.query(RecoveryPlan)
        .filter_by(case_id=case.id, supersedes_id=plan["id"])
        .all()
    )
    assert len(revisions) == 1
    revision = revisions[0]
    assert revision.status == "proposed"
    # Old plan/history preserved (submission + assessments intact).
    old_item = db.get(RecoveryItem, item["id"])
    assert len(old_item.submissions) == 1
    assert len(old_item.assessments) == 1

    # Faculty authorizes revision -> predecessor superseded.
    _as(client, ctx["faculty_token"])
    r = client.post(f"/api/recovery/plans/{revision.id}/authorize", json={})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(RecoveryPlan, plan["id"]).status == "superseded"

    # Old item no longer accepts work; new item is the live obligation.
    rev_item = revision.items[0]
    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "work on superseded plan"},
    )
    assert r.status_code == 409
    r = client.patch(
        f"/api/recovery/items/{rev_item.id}/criteria",
        json={"assessment_criteria": "Demonstrate the competency in a practical task."},
    )
    assert r.status_code == 403  # student cannot set criteria (faculty only)
    _as(client, ctx["faculty_token"])
    r = client.patch(
        f"/api/recovery/items/{rev_item.id}/criteria",
        json={"assessment_criteria": "Demonstrate the competency in a practical task."},
    )
    assert r.status_code == 200, r.text

    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{rev_item.id}/submissions",
        json={"content": "Second attempt evidence"},
    )
    assert r.status_code == 201, r.text
    rev_submission = r.json()["submissions"][-1]["id"]

    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{rev_submission}/assessments",
        json={"outcome": "sufficient", "explanation": "Now demonstrated."},
    )
    assert r.status_code == 201, r.text
    assert r.json()["verified"] is True
    db.expire_all()
    assert mandatory_incomplete_items(db, case) == []
    # Both attempts remain in history.
    assert db.get(RecoveryItem, item["id"]).assessments[0].outcome == "insufficient"


def test_scenario_c_missing_criteria_blocks_competency_validation(env, client, _snap):
    ctx = _setup(env, client)
    db = ctx["db"]
    case = ctx["case"]
    # No authorized assessment mechanism configured -> nothing to inherit.
    _set_list_setting(db, "competency_assessment_mechanisms", [])
    db.commit()
    plan = _generate_and_authorize(client, ctx, with_criteria=False)
    item = plan["items"][0]

    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "Work without configured criteria"},
    )
    assert r.status_code == 201, r.text
    submission_id = r.json()["submissions"][-1]["id"]

    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={"outcome": "sufficient", "explanation": "Looks fine."},
    )
    assert r.status_code == 201, r.text
    view = r.json()
    # Task verified, competency NOT validated: no fabricated evidence.
    assert view["verified"] is True
    assert view["competency_validation_status"] == "missing_assessment_criteria"
    assert (
        db.query(CompetencyAssessment)
        .filter_by(case_id=case.id, competency_id=ctx["comp"].id)
        .count()
        == 0
    )
    incomplete = mandatory_incomplete_items(db, case)
    assert len(incomplete) == 1
    assert incomplete[0]["incomplete_reason"] == "missing_assessment_criteria"


def test_pathway_selection_governance(env, client, _snap):
    ctx = _setup(env, client)
    case = ctx["case"]

    _as(client, ctx["faculty_token"])
    body = client.get(f"/api/pathways/cases/{case.id}").json()
    candidate = body["case_pathway"]["candidate_pathways"][0]

    # Student cannot select.
    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/pathways/cases/{case.id}/selection",
        json={"pathway_id": candidate["pathway_id"], "fingerprint": body["fingerprint"]},
    )
    assert r.status_code == 403

    # Stale fingerprint rejected.
    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/pathways/cases/{case.id}/selection",
        json={"pathway_id": candidate["pathway_id"], "fingerprint": "stale"},
    )
    assert r.status_code == 409

    # Unknown candidate rejected.
    r = client.post(
        f"/api/pathways/cases/{case.id}/selection",
        json={"pathway_id": "candidate-999", "fingerprint": body["fingerprint"]},
    )
    assert r.status_code == 404

    # Student cannot authorize a plan.
    r = client.post(f"/api/recovery/plans/generate/{case.id}", json={})
    assert r.status_code == 201, r.text
    plan_id = r.json()["id"]
    _as(client, ctx["student_token"])
    r = client.post(f"/api/recovery/plans/{plan_id}/authorize", json={})
    assert r.status_code == 403


def test_demo_case_cannot_select_or_authorize(env, client, _snap):
    ctx = _setup(env, client, demo=True)
    case = ctx["case"]
    _as(client, ctx["faculty_token"])
    body = client.get(f"/api/pathways/cases/{case.id}").json()
    candidates = body["case_pathway"]["candidate_pathways"]
    assert candidates
    r = client.post(
        f"/api/pathways/cases/{case.id}/selection",
        json={
            "pathway_id": candidates[0]["pathway_id"],
            "fingerprint": body["fingerprint"],
        },
    )
    assert r.status_code == 409

    r = client.post(f"/api/recovery/plans/generate/{case.id}", json={})
    assert r.status_code == 201, r.text
    r = client.post(f"/api/recovery/plans/{r.json()['id']}/authorize", json={})
    assert r.status_code == 409


def test_generated_items_inherit_authorized_mechanism_criteria(env, client, _snap):
    """§7/§11: generation copies criteria from an authorized mechanism
    (active + rubric/score + scope + competency coverage) — faculty do not
    retype configured criteria, and validation works without manual PATCH."""
    ctx = _setup(env, client)
    _select_pathway(client, ctx)
    _as(client, ctx["faculty_token"])
    r = client.post(f"/api/recovery/plans/generate/{ctx['case'].id}", json={})
    assert r.status_code == 201, r.text
    item = r.json()["items"][0]
    assert item["assessment_criteria"], r.json()
    assert "P7 rubric" in item["assessment_criteria"]
    assert "60" in item["assessment_criteria"]

    r = client.post(f"/api/recovery/plans/{r.json()['id']}/authorize", json={})
    assert r.status_code == 200, r.text
    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "Evidence judged against configured criteria"},
    )
    assert r.status_code == 201, r.text
    submission_id = r.json()["submissions"][-1]["id"]
    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={"outcome": "sufficient", "explanation": "Meets the configured rubric."},
    )
    assert r.status_code == 201, r.text
    assert r.json()["competency_validation_status"] == "validated"


def test_stale_selection_blocks_authorization(env, client, _snap):
    """§5: superseding the bound selection makes the plan's authorization
    fail until faculty review the current selection — no silent obligations."""
    ctx = _setup(env, client)
    first = _select_pathway(client, ctx)
    _as(client, ctx["faculty_token"])
    r = client.post(f"/api/recovery/plans/generate/{ctx['case'].id}", json={})
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["pathway_selection_id"] == first["id"]

    # Re-selecting (even the same candidate) supersedes the bound selection.
    second = _select_pathway(client, ctx)
    assert second["id"] != first["id"]

    _as(client, ctx["faculty_token"])
    r = client.post(f"/api/recovery/plans/{plan['id']}/authorize", json={})
    assert r.status_code == 409, r.text
    assert "superseded" in r.text


def test_revise_with_nothing_unresolved_conflicts(env, client, _snap):
    """§13: when every gap is validated, revise proposes nothing (409) and
    persists no empty plan."""
    ctx = _setup(env, client)
    db = ctx["db"]
    case = ctx["case"]
    _select_pathway(client, ctx)
    plan = _generate_and_authorize(client, ctx)
    item = plan["items"][0]

    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "Complete evidence"},
    )
    submission_id = r.json()["submissions"][-1]["id"]
    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={"outcome": "sufficient", "explanation": "Validated."},
    )
    assert r.status_code == 201, r.text

    before = db.query(RecoveryPlan).filter_by(case_id=case.id).count()
    r = client.post(f"/api/recovery/plans/{plan['id']}/revise", json={})
    assert r.status_code == 409, r.text
    db.expire_all()
    assert db.query(RecoveryPlan).filter_by(case_id=case.id).count() == before


def test_criteria_change_invalidates_validation_but_preserves_history(env, client, _snap):
    """§2: a validation recorded against superseded criteria no longer
    satisfies the blocker once faculty change the authorized criteria —
    but the historical assessment row is preserved, never deleted."""
    ctx = _setup(env, client)
    db = ctx["db"]
    case = ctx["case"]
    _select_pathway(client, ctx)
    plan = _generate_and_authorize(client, ctx)
    item = plan["items"][0]

    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item['id']}/submissions",
        json={"content": "Evidence under criteria v1"},
    )
    submission_id = r.json()["submissions"][-1]["id"]
    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={"outcome": "sufficient", "explanation": "Meets criteria v1."},
    )
    assert r.status_code == 201, r.text
    assert r.json()["competency_validation_status"] == "validated"
    assert mandatory_incomplete_items(db, case) == []

    # Faculty revise the authorized criteria after validation.
    r = client.patch(
        f"/api/recovery/items/{item['id']}/criteria",
        json={"assessment_criteria": "Demonstrate the competency under revised criteria v2."},
    )
    assert r.status_code == 200, r.text

    db.expire_all()
    incomplete = mandatory_incomplete_items(db, case)
    assert len(incomplete) == 1, incomplete
    assert incomplete[0]["incomplete_reason"] == "competency_not_validated"
    # History preserved: the v1 sufficient assessment still exists.
    rows = (
        db.query(CompetencyAssessment)
        .filter_by(case_id=case.id, competency_id=ctx["comp"].id, validation_outcome="sufficient")
        .all()
    )
    assert len(rows) == 1


def test_demo_assessment_creates_no_competency_evidence(env, client, _snap):
    """§4: a sufficient assessment inside a demo case establishes no
    production competency evidence (no CompetencyAssessment row)."""
    ctx = _setup(env, client, demo=True)
    db = ctx["db"]
    case = ctx["case"]
    _as(client, ctx["faculty_token"])
    # Faculty-linked bridge task is the demo workflow's authorized act.
    r = client.post(
        "/api/recovery/tasks",
        json={
            "case_id": case.id,
            "title": "Demo bridge task",
            "assessment_criteria": "Demo-only criteria.",
            "gap_id": ctx["gap"].id,
            "competency_id": ctx["comp"].id,
        },
    )
    assert r.status_code == 201, r.text
    demo_item_id = r.json()["id"]

    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{demo_item_id}/submissions",
        json={"content": "Demo evidence"},
    )
    assert r.status_code == 201, r.text
    submission_id = r.json()["submissions"][-1]["id"]
    _as(client, ctx["faculty_token"])
    r = client.post(
        f"/api/recovery/submissions/{submission_id}/assessments",
        json={"outcome": "sufficient", "explanation": "Demo looks fine."},
    )
    assert r.status_code == 201, r.text
    db.expire_all()
    assert (
        db.query(CompetencyAssessment).filter_by(case_id=case.id).count() == 0
    )


def test_phase8_contract_surface(env, client, _snap):
    """§6: the downstream Phase 8 contract fields are exposed by the
    existing APIs (selection, plan lineage, task validation state,
    blocker reasons) without any automatic approval."""
    ctx = _setup(env, client)
    case = ctx["case"]
    selection = _select_pathway(client, ctx)
    plan = _generate_and_authorize(client, ctx)

    _as(client, ctx["faculty_token"])
    r = client.get(f"/api/pathways/cases/{case.id}/selection")
    assert r.status_code == 200, r.text
    active = [s for s in r.json() if s["selection_status"] == "selected"]
    assert len(active) == 1 and active[0]["id"] == selection["id"]
    assert active[0]["fingerprint"] and "pathway_id" in active[0]

    r = client.get(f"/api/recovery/plans?case_id={case.id}")
    assert r.status_code == 200, r.text
    mine = [p for p in r.json() if p["id"] == plan["id"]]
    assert mine, r.json()
    assert mine[0]["status"] == "authorized"
    assert mine[0]["pathway_selection_id"] == selection["id"]
    assert mine[0]["generation_fingerprint"]
    assert mine[0]["authorized_by_username"]

    item = plan["items"][0]
    r = client.get(f"/api/recovery/case/{case.id}")
    assert r.status_code == 200, r.text
    tasks = r.json()["tasks"]
    task = next((t for t in tasks if t["id"] == item["id"]), None)
    assert task is not None, tasks
    for field in ("plan_status", "competency_validation_status", "assessment_criteria"):
        assert field in task, task.keys()

    incomplete = mandatory_incomplete_items(ctx["db"], case)
    assert incomplete and incomplete[0]["incomplete_reason"] in (
        "not_verified", "missing_assessment_criteria", "competency_not_validated",
    )


def test_unauthorized_submission_rejected(env, client, _snap):
    ctx = _setup(env, client)
    _as(client, ctx["faculty_token"])
    r = client.post(f"/api/recovery/plans/generate/{ctx['case'].id}", json={})
    assert r.status_code == 201, r.text
    item_id = r.json()["items"][0]["id"]
    # Proposed (unauthorized) generated plan accepts no submissions.
    _as(client, ctx["student_token"])
    r = client.post(
        f"/api/recovery/items/{item_id}/submissions",
        json={"content": "too early"},
    )
    assert r.status_code == 409
