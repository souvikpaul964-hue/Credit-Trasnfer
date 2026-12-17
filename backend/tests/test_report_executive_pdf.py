"""Focused regression tests — maximum two-page Academic Recovery Executive PDF.

1. Page count: internal + public exports render exactly 1–2 A4 pages (never 3+).
2. Numeric accuracy: credit-snapshot and equation values printed in the PDF are
   derived from the live payload (no hardcoded numbers).
3. Missing data: absent fields render "Not available" — never blank, never None.
4. Export privacy: public copy is name-free in text AND metadata while both
   copies keep the same case/analysis scope and page count.

SYNTHETIC TEST DATA ONLY — nothing here changes stored identity or credits.
"""
from __future__ import annotations

import json
import re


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
        pages = d.page_count
        text = "\n".join(p.get_text() for p in d)
        meta = d.metadata or {}
    flat = re.sub(r"\s+", "", text)
    return r, pages, text, flat, meta


def test_pdf_fits_one_or_two_pages(client):
    cid, aid = _case001_analysis(client)
    for qs in ("", "&share=public"):
        _, pages, _, _, _ = _pdf(client, cid, aid, qs)
        assert 1 <= pages <= 2, f"pages={pages} for qs={qs!r}"


def test_numeric_values_match_payload(client):
    cid, aid = _case001_analysis(client)
    payload = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()
    ap = payload["reentry_assessment"]["academic_position"]
    _, _, text, flat, _ = _pdf(client, cid, aid)
    low = flat.lower()

    def fmt(v):
        if isinstance(v, float):
            return f"{v:.1f}" if v.is_integer() else str(v)
        return str(v)

    # Credit snapshot: every printed figure equals the payload value.
    for key in ("verified_earned_credits", "potential_transferable_credits",
                "faculty_approved_transferable_credits",
                "target_requirement_credits",
                "target_credits_still_required_confirmed",
                "target_credits_still_required_if_potential_approved"):
        assert fmt(ap[key]) in flat, key

    # Equation strip: status + value for each equation of THIS analysis.
    eqs = payload.get("equations") or []
    assert eqs, "payload must carry equations"
    for e in eqs:
        status = str(e.get("status")).replace("_", " ")
        assert status in text, e.get("equation")
        v = e.get("value")
        if v is not None:
            assert fmt(v) in flat, e.get("equation")

    # Selected-pair Eq. 5 value is present when a pair exists.
    scope = payload.get("equations_scope") or {}
    eq5 = next((e for e in eqs if e.get("equation") == "eq5"), None)
    if scope.get("source_code") and eq5 and eq5.get("value") is not None:
        assert scope["source_code"] in text
        assert scope["target_code"] in text

    # Scope line: same case/analysis as requested.
    code = payload["scope"]["case_code"]
    assert code in text
    assert f"/ analysis {payload['scope']['analysis_id']} (" in text
    assert "CONFIRMED" in flat and "PROJECTED" in flat
    # No raw Python literals leaked into the report.
    assert "value=None" not in text
    assert re.search(r"\bTrue\b|\bFalse\b", text) is None


def test_missing_data_renders_not_available(client):
    cid, aid = _case001_analysis(client)
    payload = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()

    # Strip optional structures to simulate an incomplete analysis.
    payload["equations_scope"] = {}
    payload["recovery_topics"] = []
    payload["competency_gaps"] = []
    payload["course_matches"] = []
    case = dict(payload["case"])
    case["interruption_months"] = None
    payload["case"] = case

    from app.engines.report_service import report_pdf_bytes

    content = report_pdf_bytes(payload)
    assert content[:4] == b"%PDF"
    import fitz

    with fitz.open(stream=content, filetype="pdf") as d:
        assert 1 <= d.page_count <= 2
        text = "\n".join(p.get_text() for p in d)
    assert "Not available" in text
    assert "Representative pair: Not available" in text
    assert "Not available" in text.split("Study interruption")[1][:60]
    assert re.search(r"\bNone\b", text) is None


def test_export_privacy_modes(client):
    cid, aid = _case001_analysis(client)
    payload = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()
    name = payload["case"]["name_or_alias"]
    assert name and name != "Pseudonymised student (CASE-001)"
    name_flat = re.sub(r"\s+", "", name)

    internal = _pdf(client, cid, aid)
    public = _pdf(client, cid, aid, "&share=public")
    _, ip, itext, iflat, imeta = internal
    _, pp, ptext, pflat, pmeta = public

    # Same scope, same length — privacy differs, content does not.
    assert ip == pp
    assert 1 <= ip <= 2
    assert "CASE-001" in ptext and "CASE-001" in itext

    # Internal copy keeps the designated name; public copy never leaks it.
    assert name_flat in iflat
    assert name_flat not in pflat
    assert name not in json.dumps(pmeta, default=str)
    assert name not in ptext
    assert name_flat not in re.sub(r"\s+", "", ptext)
    assert "Pseudonymised student (CASE-001)" in ptext
    assert "PUBLIC copy" in ptext
    assert "INTERNAL copy" in itext

    # Filenames match the mode.
    assert 'review_CASE-001.pdf' in internal[0].headers.get(
        "content-disposition", "")
    assert 'review_CASE-001_public.pdf' in public[0].headers.get(
        "content-disposition", "")

    # Stored identity untouched.
    again = client.get(f"/api/reports/case/{cid}?analysis_id={aid}").json()
    assert again["case"]["name_or_alias"] == name
