"""Focused regression tests — one-click AI-provisional pipeline.

Advisory only: AI suggestions are stored SEPARATELY from human decisions,
production Eq.1-7 values are never overwritten, and the semantic method
actually used (sentence-transformers vs lexical_baseline) is reported
honestly. No hardcoded scores: every asserted value is read back from the
stored production result or the live pipeline response.
"""
from __future__ import annotations

import json

import fitz
from app.database import SessionLocal
from app.models import AcademicRecord, AcademicResultEvidence
from app.services.marksheet_evidence import import_marksheet_evidence_automated


def _case001_analysis(client):
    cases = client.get("/api/students").json()
    case = next(c for c in cases if c["case_code"] == "CASE-001")
    r = client.post("/api/analysis/run", json={"case_id": case["id"]})
    assert r.status_code in (200, 201), r.text
    return case["id"], r.json()["id"]


def test_one_click_pipeline_runs_and_is_idempotent(client):
    cid, aid = _case001_analysis(client)
    r1 = client.post("/api/analysis/ai/run", json={"case_id": cid})
    assert r1.status_code == 200, r1.text
    data = r1.json()
    assert data["analysis_id"] == aid
    names = {s["name"] for s in data["stages"]}
    assert {
        "evidence_reconciliation", "course_matching", "ai_outcome_suggestions",
        "ai_eq3eq4_provisional", "ai_prerequisite_suggestions", "ai_eq5_provisional",
        "competency_eq6", "recovery_eq7", "report_available",
    } <= names
    assert data["semantic_method"] in ("sentence-transformers", "lexical_baseline")
    assert all(s["status"] != "failed" for s in data["stages"])
    # idempotent rerun: same analysis, stable suggestion count
    r2 = client.post("/api/analysis/ai/run", json={"case_id": cid})
    assert r2.status_code == 200
    assert r2.json()["analysis_id"] == aid
    assert len(r2.json()["suggestions"]) == len(data["suggestions"])
    assert len(client.get(f"/api/analysis?case_id={cid}").json()) == 1


def test_ai_suggestions_never_overwrite_human_decisions(client):
    cid, aid = _case001_analysis(client)
    before = client.get(f"/api/analysis/{aid}/detail").json()
    flags_before = sorted((m["id"], m.get("covered_flag")) for m in before["outcome_mappings"])

    assert client.post("/api/analysis/ai/run", json={"case_id": cid}).status_code == 200

    after = client.get(f"/api/analysis/{aid}/detail").json()
    flags_after = sorted((m["id"], m.get("covered_flag")) for m in after["outcome_mappings"])
    assert flags_before == flags_after

    ai = client.get(f"/api/analysis/{aid}/ai-suggestions").json()
    kinds = {s["kind"] for s in ai["suggestions"]}
    assert "outcome" in kinds
    assert ai["run"]["status"] == "completed"
    # suggestions are advisory and carry the active method honestly
    for s in ai["suggestions"]:
        assert s["kind"] and s["state"]
    outcome_sugs = [s for s in ai["suggestions"] if s["kind"] == "outcome"]
    assert outcome_sugs
    assert all(s["method"] in ("sentence-transformers", "lexical_baseline")
               for s in outcome_sugs if s["method"])


def test_equation_trace_uses_production_values(client):
    cid, aid = _case001_analysis(client)
    assert client.post("/api/analysis/ai/run", json={"case_id": cid}).status_code == 200
    tr = client.get(f"/api/analysis/{aid}/equation-trace").json()
    eqs = {e["equation"]: e for e in tr["equations"]}
    assert set(eqs) == {"Eq.1", "Eq.2", "Eq.3", "Eq.4", "Eq.5", "Eq.6", "Eq.7"}

    # consistency with stored production results (no fabricated numbers)
    detail = client.get(f"/api/analysis/{aid}/detail").json()
    pairs = detail.get("pairs", [])
    stored = next((p for p in pairs if p.get("eq5_status") == "ok"),
                  pairs[0] if pairs else None)
    if stored:
        sem = stored.get("semantic_json") or {}
        if isinstance(sem, str):
            sem = json.loads(sem)
        assert eqs["Eq.2"]["value"] == sem.get("bounded_score")
        eq5 = (stored.get("equivalence_json") or {})
        if isinstance(eq5, str):
            eq5 = json.loads(eq5)
        eq5 = (eq5 or {}).get("equation5", {})
        assert eqs["Eq.5"]["value"] == eq5.get("value")

    for e in tr["equations"]:
        assert e["scope"] and e["state"] and e["explanation"]
        assert "missing_factors" in e


def test_pdf_distinguishes_ai_provisional(client):
    cid, aid = _case001_analysis(client)
    assert client.post("/api/analysis/ai/run", json={"case_id": cid}).status_code == 200
    ai = client.get(f"/api/analysis/{aid}/ai-suggestions").json()
    assert ai["run"]["status"] == "completed"
    assert len(ai["suggestions"]) > 0
    r = client.get(f"/api/reports/case/{cid}/pdf?analysis_id={aid}")
    assert r.status_code == 200
    with fitz.open(stream=r.content, filetype="pdf") as d:
        assert d.page_count <= 2
        text = "\n".join(p.get_text() for p in d)
    flat = " ".join(text.split())
    assert "AI-provisional suggestions stored separately" in flat
    assert "FINAL INSTITUTIONAL DECISION" in text


def test_automated_marksheet_import_in_pipeline(client):
    cid, aid = _case001_analysis(client)
    res = client.post("/api/analysis/ai/run", json={"case_id": cid}).json()
    stage = next(
        s for s in res["stages"] if s["name"] == "automated_marksheet_import"
    )
    assert stage["status"] in ("completed", "insufficient_evidence")
    assert "imported" in stage["detail"]
    assert "marksheet-transcribed" in stage["detail"]
    # preview consistency: every exact match is safely importable and counted
    preview = client.get(f"/api/records/marksheet/preview?case_id={cid}").json()
    if preview.get("available"):
        exact = [
            m for m in preview.get("matches", [])
            if m.get("status") == "exact_match"
        ]
        assert len(exact) == preview["totals"]["importable_count"]
        assert preview["totals"]["conflict_count"] >= 0


def test_automated_import_provenance_and_idempotency(client):
    cid, aid = _case001_analysis(client)
    assert client.post("/api/analysis/ai/run", json={"case_id": cid}).status_code == 200
    preview = client.get(f"/api/records/marksheet/preview?case_id={cid}").json()
    exact_codes = {
        _norm_code(m["course_code"])
        for m in preview.get("matches", [])
        if m.get("status") == "exact_match"
    }
    db = SessionLocal()
    try:
        evs = (
            db.query(AcademicResultEvidence)
            .join(AcademicRecord, AcademicResultEvidence.academic_record_id == AcademicRecord.id)
            .filter(AcademicRecord.case_id == cid, AcademicRecord.role == "source")
            .all()
        )
        auto = [
            e for e in evs
            if e.imported_by is None and e.verification_state == "marksheet_transcribed"
        ]
        assert len(auto) == len(exact_codes), (len(auto), len(exact_codes))
        assert all(e.provenance == "marksheet-transcribed" for e in evs)
        # rerun: no duplicate rows
        before = len(evs)
        assert client.post("/api/analysis/ai/run", json={"case_id": cid}).status_code == 200
        evs2 = (
            db.query(AcademicResultEvidence)
            .join(AcademicRecord, AcademicResultEvidence.academic_record_id == AcademicRecord.id)
            .filter(AcademicRecord.case_id == cid, AcademicRecord.role == "source")
            .all()
        )
        assert len(evs2) == before
    finally:
        db.close()


def test_ai_provisional_pairwise_eq5(client):
    cid, aid = _case001_analysis(client)
    res = client.post("/api/analysis/ai/run", json={"case_id": cid}).json()
    stage = next(
        s for s in res["stages"] if s["name"] == "ai_eq5_pairwise_provisional"
    )
    ai = client.get(f"/api/analysis/{aid}/ai-suggestions").json()
    rows = [s for s in ai["suggestions"] if s["kind"] == "eq5_ai_provisional"]
    # counts in the stage detail must match stored suggestions
    detail = stage["detail"]
    evaluated = int(detail.split("evaluated ")[1].split(";")[0])
    n_evidence = int(detail.split("evidence-supported complete ")[1].split(";")[0])
    n_prov = int(detail.split("provisional estimates (lower-bound inputs) ")[1].split(";")[0])
    n_insuff = int(detail.split("insufficient-evidence ")[1].split(";")[0])
    human_q = int(detail.split("human-qualified ")[1].split(" ")[0])
    assert evaluated == len(rows)
    assert n_evidence + n_prov + n_insuff == evaluated
    assert human_q == 0
    by_state = {"evidence_supported_complete": 0, "provisional_estimate": 0,
                "insufficient_evidence": 0}
    for row in rows:
        p = row["payload"]
        assert p["method"] in ("sentence-transformers", "lexical_baseline")
        assert p["state"] in by_state
        by_state[p["state"]] += 1
        # never fully evidence-qualified; gate failures explicitly excluded
        assert p["evidence_qualified"] is False
        assert p["qualification"] in (
            "ai_provisional_only_never_auto_qualifies",
            "excluded_source_evidence_gate",
        )
        assert all("source" in f for f in p["factors"].values())
        if p["state"] == "insufficient_evidence":
            assert p["score"] is None and len(p["missing_factors"]) > 0
            assert p["assumptions"] == []
            continue
        # scored: lower-bound or observed, never subset-as-full coverage
        assert p["score"] is not None and 0.0 <= p["score"] <= 1.0
        assert p["missing_factors"] == []
        assert all(f["value"] is not None for f in p["factors"].values())
        assert p["score_lower"] == p["score"]
        assert p["score_upper"] is None or p["score"] <= p["score_upper"] + 1e-9
        if p["state"] == "provisional_estimate":
            assert p["score_basis"] == "lower_bound"
            assert len(p["assumptions"]) > 0  # assumptions explicitly listed
        else:
            assert p["score_basis"] == "observed"
            assert p["assumptions"] == []
    assert by_state["evidence_supported_complete"] == n_evidence
    assert by_state["provisional_estimate"] == n_prov
    assert by_state["insufficient_evidence"] == n_insuff
    # human Eq.5 qualification untouched
    assert all(
        r["payload"].get("human_eq5_score") is None
        for r in rows
        if r["payload"]["human_eq5_status"] != "ok"
    )


def _norm_code(code: str) -> str:
    import re
    return re.sub(r"[^A-Z0-9]", "", str(code).upper())
