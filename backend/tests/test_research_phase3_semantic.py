"""Research Phase 3 final: explicit semantic assessments + shared LO/prereq.

Guards the context separation: default dashboard/preview paths stay lexical
and never load SBERT (existing test_dashboard_requests_do_not_load_sbert);
only EXPLICIT detailed assessments (student ?semantic=true, guest
semantic=true) use batched embeddings with honest lexical fallback.
Outcome suggestions must never adjudicate mappings or produce Eq.3, and
unknown prerequisites must never score as confirmed-none.
"""
from __future__ import annotations

import pytest

from app.models import OutcomeMapping
from tests.test_phase3_end_to_end import Lab
from tests.test_research_phase3_shared import (
    _guest_versions,
    _lab,
    _source_version_id,
    _target_version_id,
)
from tests.test_student_eligibility import _as, _login, _mini_case


def test_batch_compare_matches_single_compare_under_lexical():
    import app.engines.semantic_engine as se

    se.force_lexical_mode()
    try:
        pairs = [("Data Structures", "Data Structure"), ("Cooking Basics", "Quantum Physics")]
        batch = se.compare_texts_batch(pairs)
        singles = [se.compare_texts(a, b, force_method="lexical") for a, b in pairs]
        for b, s in zip(batch, singles):
            assert b["status"] == s["status"] == "ok"
            assert b["method"] == s["method"] == "lexical_baseline"
            assert b["bounded_score"] == s["bounded_score"]
    finally:
        se._load_error = None


def test_batch_compare_actual_embeddings_where_available():
    import app.engines.semantic_engine as se

    if se.peek_model_status()["semantic_method"] != "sentence-transformers":
        pytest.skip("SBERT not available in this environment")
    se._load_error = None
    r = se.compare_texts_batch([("data structures and algorithms", "algorithms and data structures")])
    assert r[0]["status"] == "ok"
    assert r[0]["method"] == "sentence-transformers"
    assert r[0]["raw_cosine"] is not None and r[0]["bounded_score"] is not None
    # Embed cache: identical text is not re-encoded (same vector object values).
    assert se.embed_texts(["data structures and algorithms"])["vectors"] == \
        se.embed_texts(["data structures and algorithms"])["vectors"]


def test_student_explicit_semantic_surfaces_suggestions_without_eq3(client, env):
    import app.engines.semantic_engine as se

    se.force_lexical_mode()
    try:
        lab = _lab(env, "P3-SemStudent")
        lab.add_course(
            "source", "P3EXTRA", "Extra Source", year=2023, verified=True, grade="A",
            outcomes=["Describe stack operations."], prereq_status="unknown",
        )
        # Lab source/target curricula sit under different programmes, so the
        # legacy same-programme label resolution cannot find the target.
        # Pin both version ids directly (resolver step 1) for this fixture.
        lab.case.source_curriculum_version_id = _source_version_id(lab)
        lab.case.target_curriculum_version_id = _target_version_id(lab)
        env["db"].commit()
        assert lab.case.target_curriculum_version_id is not None
        db = env["db"]
        before = db.query(OutcomeMapping).count()
        r = client.get(f"/api/students/{lab.case.id}/eligibility?semantic=true")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["semantic"]["requested"] is True
        subj = next(s for s in body["subjects"]
                    if s["outcome_suggestions_status"] == "suggested_not_adjudicated")
        # Suggestions exist (Lab courses carry outcomes) but Eq.3 stays
        # unavailable without a valid adjudicated analysis run.
        assert subj["outcome_suggestions_status"] == "suggested_not_adjudicated"
        assert subj["outcome_suggestions"]
        assert all(s["method"] == "lexical_baseline" for s in subj["outcome_suggestions"])
        assert subj["eq3_status"] != "ok" and subj["eq3_coverage"] is None
        # Prerequisite three-state honesty for the Lab target (confirmed_none).
        assert subj["prerequisite_preliminary"]["prerequisite_status"] == "confirmed_none"
        # No adjudication rows were created by the preview.
        db.expire_all()
        assert db.query(OutcomeMapping).count() == before

        # Default dashboard path: no suggestions requested, no model load.
        r2 = client.get(f"/api/students/{lab.case.id}/eligibility")
        subj2 = next(s for s in r2.json()["subjects"] if s["course_code"] == subj["course_code"])
        assert subj2["outcome_suggestions_status"] == "unavailable_not_requested"
        assert subj2["outcome_suggestions"] is None
        assert r2.json()["semantic"]["mode"] == "lexical"
    finally:
        se._load_error = None


def test_guest_semantic_opt_in_bounded_and_labelled(client, env):
    import app.engines.semantic_engine as se

    se.force_lexical_mode()
    try:
        src_v, tgt_v = _guest_versions(env)
        base = {"source_version_id": src_v, "target_version_id": tgt_v,
                "completed_semester": 1,
                "grades": [{"course_code": "P3DSA101", "grade": "A"}]}
        r = client.post("/api/public/curriculum/guest-assessment", json=base)
        assert r.status_code == 200, r.text
        assert r.json()["semantic"] == {"requested": False, "mode": "lexical", "status": None}
        assert r.json()["subjects"][0]["outcome_suggestions_status"] == "unavailable_not_requested"

        r = client.post("/api/public/curriculum/guest-assessment",
                        json={**base, "semantic": True})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["semantic"]["requested"] is True
        assert body["semantic"]["mode"] == "auto"
        # Forced lexical in tests -> honestly labelled, never SBERT-claimed.
        for s in body["subjects"]:
            if s.get("title_semantic_method"):
                assert s["title_semantic_method"] == "lexical_baseline"
        assert body["totals"]["credits_officially_recognized"] == 0.0
    finally:
        se._load_error = None


def test_lifecycle_field_edits_audit_and_stale(client, env):
    """Phase 3A lifecycle edits EXISTING fields (not only retire/reactivate):
    a requirement level change and a resource catalogue change must persist,
    write a SettingRevision with the new values, and mark analyses stale."""
    import json as _json
    import uuid

    from app.models import Competency, SettingRevision

    lab = _lab(env, "P3-SemLife")
    analysis = lab.run()
    db = env["db"]
    comp = db.query(Competency).order_by(Competency.id).first()
    cv = lab.courses["target:P3DSA101:2026"]["cv"]
    r1 = client.post("/api/competencies/requirements", json={
        "competency_id": comp.id, "course_version_id": cv.id,
        "required_level": 3, "criticality": 5, "urgency": 4,
    })
    assert r1.status_code == 201, r1.text
    req_id = r1.json()["id"]
    client.post("/api/competencies/gaps/compute", json={
        "case_id": lab.case.id, "analysis_id": analysis.id})

    patched = client.patch(f"/api/competencies/requirements/{req_id}",
                           json={"required_level": 4, "criticality": 2})
    assert patched.status_code == 200, patched.text
    assert patched.json()["required_level"] == 4
    assert patched.json()["criticality"] == 2
    assert patched.json()["is_active"] is True  # field edit, not retirement
    db.expire_all()
    assert db.get(type(analysis), analysis.id).stale is True
    rev = (db.query(SettingRevision)
           .filter_by(key=f"competency_requirement:{req_id}").first())
    assert rev is not None
    new_vals = _json.loads(rev.new_value_json)
    assert new_vals["required_level"] == 4 and new_vals["criticality"] == 2

    code = f"P3RES-{uuid.uuid4().hex[:6]}"
    res = client.post("/api/recovery/resources", json={
        "code": code, "title": "before", "activity_type": "bridge_module",
    })
    assert res.status_code == 201, res.text
    res_id = res.json()["id"]
    try:
        patched_r = client.patch(
            f"/api/recovery/resources/{res_id}",
            json={"title": "after edit", "estimated_hours": 6.5})
        assert patched_r.status_code == 200, patched_r.text
        assert patched_r.json()["title"] == "after edit"
        assert patched_r.json()["estimated_hours"] == 6.5
        rev_r = (db.query(SettingRevision)
                 .filter_by(key=f"recovery_resource:{res_id}").first())
        assert rev_r is not None
        assert _json.loads(rev_r.new_value_json)["title"] == "after edit"
    finally:
        from app.models import RecoveryResource

        row = db.get(RecoveryResource, res_id)
        if row is not None:
            db.delete(row)
        db.commit()
    # Test isolation: remove this test's requirement/gaps/revisions so later
    # tests reusing the same ids cannot observe stale audit rows.
    from app.models import CompetencyGap, CompetencyRequirement

    db.query(CompetencyGap).filter_by(requirement_id=req_id).delete()
    req_row = db.get(CompetencyRequirement, req_id)
    if req_row is not None:
        db.delete(req_row)
    db.query(SettingRevision).filter_by(
        key=f"competency_requirement:{req_id}").delete()
    db.query(SettingRevision).filter_by(
        key=f"recovery_resource:{res_id}").delete()
    db.commit()


def test_unknown_prerequisite_never_scores_as_none():
    from app.engines.equivalence_engine import prerequisite_compatibility

    unknown = prerequisite_compatibility(None, None, student_completed_codes=["X101"],
                                         target_prerequisite_status="unknown")
    assert unknown["status"] == "insufficient_evidence"
    assert unknown["value"] is None
    none_ok = prerequisite_compatibility(None, None, student_completed_codes=[],
                                         target_prerequisite_status="confirmed_none")
    assert none_ok["status"] == "ok" and none_ok["value"] == 1.0
