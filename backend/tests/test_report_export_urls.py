"""Focused regression tests — Final Case Report PDF/CSV export URLs.

Bug: export links appended /pdf|/csv AFTER the query string
(/api/reports/case/1?analysis_id=1/pdf) so FastAPI received
analysis_id="1/pdf" and answered HTTP 422.

Guards: (1) frontend sources must build path-first URLs via the shared
apiUrl() builder; (2) the exact corrected URLs export the SELECTED
case_id/analysis_id with correct content types, while the broken URL 422s.
"""
from __future__ import annotations

from pathlib import Path

_FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def test_report_export_urls_are_path_before_query():
    report_tsx = (_FRONTEND_SRC / "pages" / "Report.tsx").read_text(encoding="utf-8")
    api_ts = (_FRONTEND_SRC / "lib" / "api.ts").read_text(encoding="utf-8")

    # The original bug: query string built BEFORE the /pdf|/csv segment.
    assert ': ""}/pdf' not in report_tsx, "PDF link appends /pdf after query"
    assert ': ""}/csv' not in report_tsx, "CSV link appends /csv after query"
    assert "?analysis_id=${analysisId}/pdf" not in report_tsx
    assert "?analysis_id=${analysisId}/csv" not in report_tsx

    # Shared builder: path first, URLSearchParams query last, empty omitted.
    assert "export function apiUrl" in api_ts
    assert "new URLSearchParams" in api_ts
    assert "return s ? `${path}?${s}` : path;" in api_ts

    # Both export links (and the payload fetch) go through the builder.
    assert "apiUrl(`/api/reports/case/${caseId}/pdf`" in report_tsx
    assert "apiUrl(`/api/reports/case/${caseId}/csv`" in report_tsx
    assert "apiUrl(`/reports/case/${c}`" in report_tsx


def test_export_endpoints_honour_query_param_case001(client):
    import fitz

    cases = client.get("/api/students").json()
    case = next(c for c in cases if c["case_code"] == "CASE-001")
    cid = case["id"]

    r1 = client.post("/api/analysis/run", json={"case_id": cid})
    assert r1.status_code in (200, 201), r1.text
    a1 = r1.json()["id"]
    # Phase 2: an identical retry returns the SAME stored analysis (no
    # duplicate rows). A different eq5 mode is a different operation and
    # always runs fresh — used here to obtain a second analysis row.
    r_retry = client.post("/api/analysis/run", json={"case_id": cid})
    assert r_retry.status_code in (200, 201), r_retry.text
    assert r_retry.json()["id"] == a1, "identical retry must reuse the analysis"
    r2 = client.post(
        "/api/analysis/run", json={"case_id": cid, "eq5_mode": "partial"}
    )
    assert r2.status_code in (200, 201), r2.text
    a2 = r2.json()["id"]
    assert a2 != a1, "need two analyses to prove selection is honoured"

    def pdf_text(qs: str) -> str:
        r = client.get(f"/api/reports/case/{cid}/pdf{qs}")
        assert r.status_code == 200, r.status_code
        assert r.headers["content-type"].startswith("application/pdf")
        assert r.content[:4] == b"%PDF"
        with fitz.open(stream=r.content, filetype="pdf") as d:
            return "".join(p.get_text() for p in d)

    # Corrected URL (exactly what apiUrl builds): path first, query last.
    text_a1 = pdf_text(f"?analysis_id={a1}")
    assert "CASE-001" in text_a1
    assert f"/ analysis {a1} (" in text_a1

    # Default (no param) exports the LATEST analysis — selection is honoured.
    text_latest = pdf_text("")
    assert f"/ analysis {a2} (" in text_latest
    assert f"/ analysis {a1} (" not in text_latest

    # CSV: same URL shape, correct content type and exported case.
    csv = client.get(f"/api/reports/case/{cid}/csv?analysis_id={a1}")
    assert csv.status_code == 200
    assert csv.headers["content-type"].startswith("text/csv")
    assert "CASE-001" in csv.text
    assert "equations_scope" in csv.text

    # The ORIGINAL broken URL: /pdf folded into the query value -> 422.
    bad = client.get(f"/api/reports/case/{cid}?analysis_id={a1}/pdf")
    assert bad.status_code == 422
