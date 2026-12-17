"""Focused regression tests — last three academic-reporting PDF corrections.

1. Credit scope: requirement/remaining labels say "evaluated Semesters 1–3"
   (PDF, CSV labels, payload note, UI source); values are untouched.
2. Curriculum context: case profile nulls stay "not recorded" while linked
   record curriculum versions are shown separately, derived dynamically.
3. Student privacy: share=public PDF pseudonymises the student everywhere
   (body, headers, appendix, metadata, filename); the internal copy keeps
   the designated name.

SYNTHETIC TEST DATA ONLY — nothing here changes stored identity or credits.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _case001_analysis(client):
    cases = client.get("/api/students").json()
    case = next(c for c in cases if c["case_code"] == "CASE-001")
    r = client.post("/api/analysis/run", json={"case_id": case["id"]})
    assert r.status_code in (200, 201), r.text
    return case["id"], r.json()["id"]


def _pdf(client, cid, aid, qs=""):
    r = client.get(f"/api/reports/case/{cid}/pdf?analysis_id={aid}{qs}")
    assert r.status_code == 200, r.status_code
    assert r.content[:4] == b"%PDF"
    import fitz

    with fitz.open(stream=r.content, filetype="pdf") as d:
        text = "\n".join(p.get_text() for p in d)
        meta = d.metadata or {}
    flat = re.sub(r"\s+", "", text)
    return r, text, flat, meta


def test_credit_scope_labels_evaluated_semesters(client):
    cid, aid = _case001_analysis(client)
    payload = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()
    ap = payload["reentry_assessment"]["academic_position"]
    m = payload["credit_context"]["metrics"]

    # Labels only — the numeric contract is unchanged.
    req = ap["target_requirement_credits"]
    appr = ap["faculty_approved_transferable_credits"]
    assert ap["target_credits_still_required_confirmed"] == round(max(req - appr, 0.0), 3)
    assert "Semesters 1–3" in payload["credit_context"]["note"]
    assert "Semesters 1–3" in ap["note"]
    assert m["target_requirement_credits"]["label"] == (
        "Target credits in evaluated Semesters 1–3"
    )
    assert "evaluated Semesters 1–3" in m[
        "target_credits_still_required_confirmed"
    ]["label"]
    assert "evaluated Semesters 1–3" in m[
        "target_credits_still_required_if_potential_approved"
    ]["label"]

    # PDF: new scope wording present (wrap-safe), old ambiguous label gone.
    _, text, flat, _ = _pdf(client, cid, aid)
    low = flat.lower()
    assert "targetcreditsinevaluatedsemesters1–3" in low
    assert "Target requirement (total)" not in text
    assert "targetrequirement(total)" not in low
    assert "evaluatedsemesters1–3scope" in low  # remaining rows carry the scope

    # CSV shows the same measure with the same label.
    csv = client.get(f"/api/reports/case/{cid}/csv?analysis_id={aid}").text
    assert "label=Target credits in evaluated Semesters 1–3" in csv
    assert "evaluated Semesters 1–3 scope" in csv

    # UI source uses the same terminology.
    tsx = (_FRONTEND_SRC / "pages" / "Report.tsx").read_text(encoding="utf-8")
    assert "Target credits in evaluated Semesters 1–3" in tsx
    assert "Target requirement (total)" not in tsx
    assert "(evaluated Semesters 1–3)" in tsx


def test_curriculum_context_from_linked_records(client):
    cid, aid = _case001_analysis(client)
    payload = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()
    recs = payload["records"]
    src = sorted({
        r["curriculum_version"] for r in recs
        if r["role"] == "source" and r.get("curriculum_version")
    })
    tgt = sorted({
        r["curriculum_version"] for r in recs
        if r["role"] == "target" and r.get("curriculum_version")
    })
    assert src and tgt, "linked records must carry curriculum versions"

    _, _, flat, _ = _pdf(client, cid, aid)
    # Derived dynamically from the record rows (no hardcoded IDs in code).
    assert f"Sourcecurriculuminlinkedrecords:{','.join(src)}" in flat
    assert f"Targetcurriculuminlinkedrecords:{','.join(tgt)}" in flat
    # Profile fields preserved exactly as stored (null → "not recorded").
    prof_s = payload["case"]["source_curriculum_version"]
    prof_t = payload["case"]["target_curriculum_version"]
    assert f"Sourcecurriculum(caseprofile):{prof_s or 'notrecorded'}" in flat
    assert f"Targetcurriculum(caseprofile):{prof_t or 'notrecorded'}" in flat


def test_public_pdf_omits_student_identifiers(client):
    cid, aid = _case001_analysis(client)
    payload = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()
    name = payload["case"]["name_or_alias"]
    assert name and name != f"Pseudonymised student (CASE-001)"

    internal_r, internal_text, internal_flat, internal_meta = _pdf(client, cid, aid)
    public_r, public_text, public_flat, public_meta = _pdf(
        client, cid, aid, qs="&share=public"
    )
    name_flat = re.sub(r"\s+", "", name)

    # Filenames: internal keeps its name; public copy is clearly designated.
    assert 'review_CASE-001.pdf' in internal_r.headers.get("content-disposition", "")
    assert 'review_CASE-001_public.pdf' in public_r.headers.get(
        "content-disposition", ""
    )

    # Internal copy still shows the designated student identity.
    assert name_flat in internal_flat
    assert "INTERNAL copy" in internal_text

    # Public copy: no direct identifier anywhere — body, running headers,
    # appendix and PDF metadata.
    assert name_flat not in public_flat
    assert name not in json.dumps(public_meta, default=str)
    assert "Pseudonymised student (CASE-001)" in public_text
    assert "CASE-001" in public_text
    assert "PUBLIC copy" in public_text
    # Concise executive report: conclusion + limitations present, technical
    # appendix deliberately removed from THIS export.
    assert "Conclusion" in public_text
    assert "Limitations" in public_text
    assert "Technical appendix" not in public_text
    assert "Appendix A" not in public_text
    # Case code retained in metadata; no name in any metadata field.
    assert "CASE-001" in str(public_meta.values())
    # Identity is display-only: stored record untouched in the payload.
    payload_again = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()
    assert payload_again["case"]["name_or_alias"] == name
