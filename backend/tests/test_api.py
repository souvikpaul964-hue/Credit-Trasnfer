"""API + pipeline integration tests."""
from __future__ import annotations


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_system_status_discloses_method(client):
    r = client.get("/api/system/status")
    assert r.status_code == 200
    data = r.json()
    assert data["semantic_method"] in ("sentence-transformers", "lexical_baseline")
    assert "disclaimer" in data


def test_list_seeded_cases(client):
    r = client.get("/api/students")
    assert r.status_code == 200
    cases = r.json()
    assert len(cases) >= 6
    assert all(c["is_illustrative_demo"] for c in cases)


def test_full_pipeline_case1(client):
    """CASE-001: analyse -> coverage -> gaps -> recovery -> report."""
    cases = client.get("/api/students").json()
    case = next(c for c in cases if c["case_code"] == "CASE-001")
    r = client.post("/api/analysis/run", json={"case_id": case["id"]})
    assert r.status_code in (200, 201), r.text
    analysis = r.json()
    assert analysis["policy_status"] in (
        "eligible",
        "not_eligible",
        "requires_review",
        "insufficient_information",
    )
    assert analysis["recommendation_category"]
    assert analysis["active_semantic_method"] in ("sentence-transformers", "lexical_baseline")

    detail = client.get(f"/api/analysis/{analysis['id']}/detail").json()
    # Eq5 present
    e5 = detail["equivalence"]["equation5"]
    assert e5["status"] in ("ok", "incomplete", "provisional_incomplete", "insufficient_evidence")
    # Missing never zero-filled
    if e5["status"] == "incomplete":
        assert e5["value"] is None
        assert e5["inputs"]["missing_components"]

    # Policy gate: not_eligible cannot claim equivalent
    if detail["analysis"]["policy_status"] == "not_eligible":
        assert detail["analysis"]["recommendation_category"] != "equivalent_review_required"

    # Coverage / Eq3-4 if resolved
    cov = detail.get("coverage") or {}
    if cov.get("status") == "ok":
        assert 0 <= cov["equation3"]["value"] <= 1
        assert abs(cov["equation4"]["value"] - (1 - cov["equation3"]["value"])) < 1e-4

    # Gaps
    gaps = client.get(f"/api/competencies/gaps", params={"case_id": case["id"]}).json()
    for g in gaps:
        assert g["gap_status"] in (
            "assessed_gap",
            "no_gap_assessed",
            "potential_gap",
            "unassessed",
            "insufficient_evidence",
        )

    # Recovery plan
    r = client.post(f"/api/recovery/plans/generate/{case['id']}")
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["summary"]

    # Report payload + CSV
    rep = client.get(f"/api/reports/case/{case['id']}")
    assert rep.status_code == 200
    assert rep.json()["case"]["case_code"] == "CASE-001"
    csv_r = client.get(f"/api/reports/case/{case['id']}/csv")
    assert csv_r.status_code == 200 and b"case_code" in csv_r.content


def test_policy_endpoint(client):
    cases = client.get("/api/students").json()
    case = next(c for c in cases if c["case_code"] == "CASE-004")
    r = client.post(f"/api/policies/evaluate/{case['id']}")
    assert r.status_code == 200
    data = r.json()
    assert "overall_status" in data
    assert isinstance(data["results"], list)
    assert len(data["results"]) > 0


def test_competency_assessment_updates_gap(client):
    cases = client.get("/api/students").json()
    case = next(c for c in cases if c["case_code"] == "CASE-002")
    # ensure analysis + gaps exist
    client.post("/api/analysis/run", json={"case_id": case["id"]})
    client.post("/api/competencies/gaps/compute", json={"case_id": case["id"]})
    gaps = client.get("/api/competencies/gaps", params={"case_id": case["id"]}).json()
    assert gaps
    target = next(g for g in gaps if g["gap_status"] in ("assessed_gap", "potential_gap", "unassessed"))
    r = client.post(
        "/api/competencies/assessments",
        json={
            "case_id": case["id"],
            "competency_id": target["competency_id"],
            "assessment_type": "practical",
            "demonstrated_proficiency": float(target["required_level"]),
            "assessment_date": "2026-02-01",
            "reviewer": "pytest",
            "evidence_notes": "Practical exam (test)",
            "validation_outcome": "sufficient",
        },
    )
    assert r.status_code == 201, r.text
    gaps2 = client.get("/api/competencies/gaps", params={"case_id": case["id"]}).json()
    updated = next(g for g in gaps2 if g["competency_id"] == target["competency_id"])
    assert updated["gap_status"] == "no_gap_assessed"
    assert updated["raw_gap"] == 0.0
    assert updated["validation_status"] == "validated"


def test_evaluation_summary_and_run(client):
    s = client.get("/api/evaluation/summary").json()
    assert s["n_cases"] >= 8
    assert s["leakage_violations"] == []
    r = client.post(
        "/api/evaluation/runs",
        json={
            "name": "pytest calibration",
            "dataset_id": "demo-v1",
            "purpose": "calibration",
            "splits": ["development", "validation"],
        },
    )
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["purpose"] == "calibration"
    detail = client.get(f"/api/evaluation/runs/{run['id']}").json()
    results = detail["results"]
    assert results["status"] == "ok"
    methods = results["methods"]
    assert set(methods.keys()) == {"baseline_title", "baseline_semantic", "proposed_multifactor"}
    assert set(results["splits_included"]) == {"development", "validation"}
    for name, m in methods.items():
        assert set(m["by_split"].keys()) == {"development", "validation"}, name
        # metrics never combined across splits
        assert "metrics" not in m and "n_abstained" not in m
        for split, block in m["by_split"].items():
            assert "n_abstained" in block
            assert "prediction_coverage" in block
            assert "n_expert_insufficient_evidence" in block
    # config snapshot stored
    assert "weights" in detail["config"]
    assert detail["config"]["semantic_method"] in ("sentence-transformers", "lexical_baseline")
    assert "dataset_identity" in detail["config"]
    assert "content_fingerprint" in detail["config"]["dataset_identity"]


def test_evaluation_heldout(client):
    r = client.post(
        "/api/evaluation/runs",
        json={
            "name": "pytest heldout",
            "dataset_id": "demo-v1",
            "purpose": "heldout_test",
        },
    )
    assert r.status_code == 201
    detail = client.get(f"/api/evaluation/runs/{r.json()['id']}").json()
    assert detail["config"]["purpose"] == "heldout_test"
    assert "heldout_test" in detail["config"]["splits_used"]


def test_csv_import_validation_errors(client):
    csv_body = (
        "dataset_id,split,source_title,target_title,expert_label\n"
        "x,bad_split,A,B,equivalent\n"
        "x,development,C,D,maybe\n"
    ).encode()
    r = client.post(
        "/api/evaluation/import-cases",
        files={"file": ("cases.csv", csv_body, "text/csv")},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["imported"] == 0
    assert len(data["row_errors"]) == 2
    assert data["row_errors"][0]["row"] == 2


def test_curriculum_compare(client):
    courses = client.get("/api/courses").json()
    course = next(c for c in courses if c["course_code"] == "CS250")
    labels = [v["version_label"] for v in course["versions"]]
    assert len(labels) >= 2
    r = client.post(
        "/api/curriculum/compare",
        json={
            "course_id": course["id"],
            "source_version_label": labels[0],
            "target_version_label": labels[1],
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert "topics" in data and "outcomes" in data
    assert data["disclaimer"]


def test_student_crud(client):
    r = client.post(
        "/api/students",
        json={
            "case_code": "CASE-TEST-1",
            "name_or_alias": "T",
            "previous_institution": "A",
            "target_institution": "B",
            "programme": "B.Tech",
        },
    )
    assert r.status_code == 201
    cid = r.json()["id"]
    r2 = client.patch(f"/api/students/{cid}", json={"status": "closed"})
    assert r2.json()["status"] == "closed"
    assert client.delete(f"/api/students/{cid}").status_code == 204


def test_rpl_disclaimer(client):
    d = client.get("/api/rpl/disclaimer").json()
    assert "does not automatically convert" in d["disclaimer"]


def test_prerequisite_status_propagation(client):
    # invalid explicit status rejected by schema validation
    bad = client.post(
        "/api/courses",
        json={
            "course_code": "PRQ-BAD",
            "title": "Prereq Bad",
            "institution": "X",
            "version": {"credits": 3, "total_workload_hours": 40, "prerequisite_status": "maybe"},
        },
    )
    assert bad.status_code == 422

    # explicit valid status persisted and exposed on the version
    good = client.post(
        "/api/courses",
        json={
            "course_code": "PRQ-OK",
            "title": "Prereq OK",
            "institution": "X",
            "version": {
                "credits": 3,
                "total_workload_hours": 40,
                "prerequisites_text": "CS101",
                "prerequisite_status": "listed",
            },
        },
    )
    assert good.status_code == 201, good.text
    got = client.get(f"/api/courses/{good.json()['id']}").json()
    assert got["versions"][0]["prerequisite_status"] == "listed"

    # seeded courses expose a valid status on every version
    courses = client.get("/api/courses").json()
    course = next(c for c in courses if c["course_code"] == "CS250")
    valid = ("unknown", "confirmed_none", "listed")
    assert all(v["prerequisite_status"] in valid for v in course["versions"])

    # curriculum compare reports prerequisite statuses (never an empty-set claim
    # when either side is unknown/confirmed_none)
    labels = [v["version_label"] for v in course["versions"]]
    r = client.post(
        "/api/curriculum/compare",
        json={
            "course_id": course["id"],
            "source_version_label": labels[0],
            "target_version_label": labels[1],
        },
    )
    assert r.status_code == 200, r.text
    pre = r.json()["prerequisites"]
    assert pre["source_status"] in valid and pre["target_status"] in valid
    both_listed = pre["source_status"] == "listed" and pre["target_status"] == "listed"
    if both_listed:
        assert pre["note"] is None
        assert isinstance(pre["added"], list) and isinstance(pre["removed"], list)
    else:
        assert pre["added"] is None and pre["removed"] is None
        assert pre["note"]


def test_records_csv_export_includes_prerequisite_status(client):
    r = client.get("/api/records/export/csv")
    assert r.status_code == 200
    header = r.content.split(b"\n", 1)[0].decode()
    assert "prerequisite_status" in header


def test_zero_credit_course_versions_serializable(client):
    """0-credit audit/GPC versions exist by design; list must not 500."""
    from app.database import SessionLocal
    from app.models import CourseVersion

    db = SessionLocal()
    try:
        v = db.query(CourseVersion).first()
        assert v is not None
        original = v.credits
        v.credits = 0.0
        db.commit()
        vid, cid = v.id, v.course_id
    finally:
        db.close()

    try:
        r = client.get("/api/courses")
        assert r.status_code == 200, r.text
        data = r.json()
        course = next(c for c in data if c["id"] == cid)
        version = next(x for x in course["versions"] if x["id"] == vid)
        assert version["credits"] == 0.0

        r2 = client.get(f"/api/courses/{cid}")
        assert r2.status_code == 200, r2.text
    finally:
        db = SessionLocal()
        try:
            v = db.get(CourseVersion, vid)
            v.credits = original
            db.commit()
        finally:
            db.close()

    # input validation still rejects credits <= 0
    bad = client.post(
        "/api/courses",
        json={
            "course_code": "ZERO-BAD",
            "title": "Zero",
            "institution": "X",
            "version": {"credits": 0, "total_workload_hours": 10},
        },
    )
    assert bad.status_code == 422
