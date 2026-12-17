"""Extract draft grades from an uploaded marksheet PDF.

Two paths, same output shape:
- text layer (e.g. DigiLocker-issued PDFs): words from PyMuPDF;
- scanned image PDFs (Brainware paper cards): RapidOCR on 200-DPI renders.

Drafts are matched only against course codes already attached to the
student's case, with grades read from the closed printed scale
(O/A+/A/B+/B/C/F). A draft is a *preliminary* student-side suggestion —
it is never verified evidence. The reviewer still checks the photo.

Benchmark (2026-12-16, owner's Sem1+Sem2 scans): RapidOCR found 16/16
printed course codes; letter grades matched transcription except O read
as 0, which the adjacent grade-point token (10) resolves.
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any, Optional

# Single source of truth: derive the OCR-recognizable letters/points from
# the grading-policy prototype map (services/grading_policy.py) instead of
# maintaining a second independent ladder here. Draft-only either way —
# OCR output is a preliminary suggestion, never verified evidence, and
# authoritative SGPA/verified totals require an established scale.
from app.services.grading_policy import PROTOTYPE_POINTS as _PROTO_POINTS

GRADE_LETTERS = {g for g in _PROTO_POINTS if "(" not in g}
POINT_TO_LETTER: dict[int, str] = {}
for _letter, _pts in _PROTO_POINTS.items():
    if "(" not in _letter:
        POINT_TO_LETTER.setdefault(int(_pts), _letter)

_ROMAN_SEM = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8}
_ORDINAL_SEM = {
    "first": 1, "second": 2, "third": 3, "fourth": 4,
    "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
}


def _sem_from_token(tok: str) -> Optional[int]:
    t = (tok or "").strip().upper()
    if t.isdigit():
        n = int(t)
        return n if 1 <= n <= 12 else None
    return _ROMAN_SEM.get(t)


def parse_semester_label(text: str) -> tuple[Optional[int], Optional[str]]:
    """Explicit printed semester label -> (number, matched text) or (None, None).

    Recognises: Semester 1, Semester I, SEM-III, Sem 2, "Third Semester",
    "1st Semester". Only explicit labels count — nothing is inferred from
    dates or codes. Callers must apply this per text LINE, never to a
    whole page joined across lines (that invents phantom matches such as
    "Semester" at a line end followed by an unrelated "8" on the next).
    """
    if not text:
        return None, None
    patterns = [
        r"(\d{1,2})(?:st|nd|rd|th)\s+semester\b",
        r"semester\s*[-#:]?\s*(\d{1,2}|VIII|VII|VI|IV|V|III|II|I)\b",
        r"\bsem\s*[- ]\s*(\d{1,2}|VIII|VII|VI|IV|V|III|II|I)\b",
        r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth)\s+semester\b",
    ]
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        tok = m.group(1)
        num = _ORDINAL_SEM.get(tok.lower()) if tok.isalpha() and tok.lower() in _ORDINAL_SEM else _sem_from_token(tok)
        if num is not None:
            return num, m.group(0).strip()
    return None, None


def _lines_of(boxes: list[dict[str, Any]]) -> list[tuple[int, float, float, str]]:
    """Group boxes into text lines per page: (page, cy_rel, cy_abs, text).

    cy_rel is the line centre as a fraction of the PAGE height (from the
    per-box page_height recorded by the producers), used only to
    distinguish header-zone labels from body/footer text. Boxes without
    page_height (unit fixtures) fall back to line-index fraction.
    """
    pages: dict[int, list[dict[str, Any]]] = {}
    for b in boxes:
        pages.setdefault(int((b.get("y", 0) or 0) // 10000), []).append(b)
    lines: list[tuple[int, float, float, str]] = []
    for pno in sorted(pages):
        pboxes = pages[pno]
        page_height = next(
            (b.get("page_height") for b in pboxes if b.get("page_height")), None
        )
        ordered = sorted(pboxes, key=lambda b: (b.get("y", 0), b.get("x", 0)))
        # Line-band tolerance in the boxes' own units (OCR px vs PDF pt).
        tol = 20 if (page_height or 0) > 1500 else 8
        raw_lines: list[tuple[float, str]] = []
        cur: list[dict[str, Any]] = []
        cur_cy: Optional[float] = None
        def _flush() -> None:
            if cur:
                text = " ".join((b.get("text") or "") for b in sorted(cur, key=lambda b: b.get("x", 0)))
                raw_lines.append((cur_cy or 0, text))
        for b in ordered:
            cy = ((b.get("y", 0) + b.get("y1", b.get("y", 0))) / 2) - pno * 10000
            if cur_cy is None or abs(cy - cur_cy) <= tol:
                cur.append(b)
                cur_cy = cy if cur_cy is None else cur_cy
            else:
                _flush()
                cur = [b]
                cur_cy = cy
        _flush()
        n = len(raw_lines)
        for idx, (cy, text) in enumerate(raw_lines):
            if page_height:
                rel = cy / page_height
            else:
                rel = (idx / (n - 1)) if n > 1 else 0.0
            lines.append((pno, rel, cy, text))
    return lines


def detect_printed_semester(boxes: list[dict[str, Any]]) -> dict[str, Any]:
    """Best explicit semester label, line by line, with zone + candidates.

    Header-zone lines (top ~30% of a page — examination headers) win over
    body/footer mentions (SGPA summaries, legends, instructions), which
    may reference other semesters. Within a zone the earliest line wins.
    Returns {semester, label, page_number, zone, candidates}.
    """
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[int, str, int]] = set()
    for pno, rel, _cy, text in _lines_of(boxes):
        num, label = parse_semester_label(text)
        if num is None:
            continue
        zone = "header" if rel <= 0.30 else "body"
        key = (num, zone, pno)
        if key in seen:
            continue
        seen.add(key)
        candidates.append({
            "semester": num, "label": label, "page_number": pno + 1, "zone": zone,
        })
    if not candidates:
        return {"semester": None, "label": None, "page_number": None,
                "zone": None, "candidates": []}
    best = next((c for c in candidates if c["zone"] == "header"), candidates[0])
    return {**best, "candidates": candidates}

_engine = None


def _norm_code(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def _num_clean(token: str) -> str:
    """Numeric token without surrounding punctuation: '(6)' -> '6', '[3]' -> '3'.

    Text-layer words often carry the parentheses printed around a grade
    point; OCR boxes usually strip them. Treat both forms identically.
    """
    return (token or "").strip().strip("()[]{}")


def _letter_from_token(token: str) -> Optional[str]:
    t = (token or "").strip().upper()
    if t in GRADE_LETTERS:
        return t
    return None


def parse_boxes(boxes: list[dict[str, Any]], known_codes: list[str]) -> list[dict[str, Any]]:
    """Pure parser: OCR/text boxes -> draft grades for known codes."""
    drafts, _ambiguous = _parse_boxes_full(boxes, known_codes)
    return drafts


def _parse_boxes_full(
    boxes: list[dict[str, Any]], known_codes: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parser returning (drafts, ambiguous_rows).

    boxes: [{x, y, x1, y1, text, score?}] top-left origin per page set
    (y already offset per page by caller). Row = same y band as the code.
    Ambiguous rows are code-like rows that fail the generic result-row
    shape check: preserved for inspection/provenance, never subjects.
    """
    known = {}
    for code in known_codes:
        known.setdefault(_norm_code(code), code)
    drafts: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    seen: set[str] = set()
    for b in boxes:
        code = known.get(_norm_code(b.get("text", "")))
        is_known = code is not None
        if code is None:
            # Preserve code-like subjects that are not in the known list:
            # they become unmatched drafts for student review instead of
            # being silently discarded. Requires a grade in the same row
            # (enforced below) so stray words do not become subjects.
            raw = (b.get("text", "") or "").strip().upper()
            if re.fullmatch(r"[A-Z]{2,7}\d{2,5}", _norm_code(raw)):
                code = raw
            else:
                continue
        if code in seen:
            continue
        cy = (b.get("y", 0) + b.get("y1", b.get("y", 0))) / 2
        # Tight row band: printed rows are ~55px apart at 200 DPI, so 45px
        # leaked neighbouring rows (a grade was picked from the row above).
        row = [
            o
            for o in boxes
            if o is not b
            and abs(((o.get("y", 0) + o.get("y1", o.get("y", 0))) / 2) - cy) <= 30
            and o.get("x", 0) >= b.get("x1", b.get("x", 0)) - 5
        ]
        row.sort(key=lambda o: o.get("x", 0))
        grade: Optional[str] = None
        confidence = float(b.get("score") or 0.9)
        # 1) Letter token closest in y (the printed letter-grade column).
        letter_cands = []
        for o in row:
            letter = _letter_from_token(o.get("text", ""))
            if letter is not None:
                ocy = (o.get("y", 0) + o.get("y1", o.get("y", 0))) / 2
                letter_cands.append((abs(ocy - cy), o.get("x", 0), letter, o))
        if letter_cands:
            letter_cands.sort(key=lambda t: (t[0], t[1]))
            _, _, grade, chosen = letter_cands[0]
            confidence = float(chosen.get("score") or confidence)
        else:
            # 2) No letter token: "0" is O misread (confirm via point 10);
            # a bare grade-point integer (10/9/8/7/6/5) also maps to a letter.
            tentative_o = any(_num_clean(o.get("text")) == "0" for o in row)
            for o in row:
                tok = _num_clean(o.get("text"))
                if tok == "0":
                    continue  # the misread letter itself, not a point token
                if re.fullmatch(r"\d{1,2}", tok) and int(tok) in POINT_TO_LETTER:
                    if tentative_o or int(tok) >= 5:
                        grade = POINT_TO_LETTER[int(tok)]
                        confidence = float(o.get("score") or confidence)
                    break
            if grade is None and tentative_o:
                grade = "O"
        if grade is not None:
            # Printed numeric marks: an integer token (0-100) in the row
            # before the grade/point token, closest to it. Only captured
            # when explicitly present — never derived or converted.
            marks = None
            anchor_x = None
            if letter_cands:
                anchor_x = letter_cands[0][1]
            else:
                for o in row:
                    tok0 = _num_clean(o.get("text"))
                    if re.fullmatch(r"\d{1,2}", tok0) and int(tok0) in POINT_TO_LETTER and int(tok0) != 0:
                        anchor_x = o.get("x", 0)
                        break
            if anchor_x is not None:
                best = None
                for o in row:
                    tok = _num_clean(o.get("text"))
                    if not re.fullmatch(r"\d{1,3}", tok):
                        continue
                    if o.get("x", 0) >= anchor_x:
                        continue
                    val = int(tok)
                    if val <= 100 and (best is None or o.get("x", 0) > best[0]):
                        best = (o.get("x", 0), float(val))
                if best is not None:
                    marks = best[1]
            # Credit token: first numeric after the grade-point token whose
            # value fits a printed credit (<= 12; credit-points totals and
            # years are larger and excluded by the bound).
            credit = None
            seen_point = False
            for o in row:
                tok = _num_clean(o.get("text"))
                if not re.fullmatch(r"\d+(?:\.\d+)?", tok):
                    continue
                try:
                    val = float(tok)
                except ValueError:
                    continue
                if not seen_point:
                    seen_point = True  # skip the grade-point token itself
                    continue
                if val <= 12:
                    credit = val
                    break
            # Best-effort printed subject name: word tokens in the row
            # between the code and the grade, excluding the code itself.
            # Display-only provenance for unmatched subjects; never used
            # for matching (curriculum title wins for matched subjects).
            name_tokens = [
                (o.get("text") or "").strip()
                for o in row
                if re.fullmatch(r"[A-Za-z][A-Za-z&'.\-]{2,}", (o.get("text") or "").strip())
                and _norm_code(o.get("text")) != _norm_code(code)
                and (o.get("text") or "").strip().upper() not in GRADE_LETTERS
            ]
            if not is_known and credit is None and marks is None:
                # Generic result-row shape check for codes we cannot verify
                # against the curriculum: a real subject row carries either
                # a printed credit after the grade-point token or numeric
                # marks before the grade. Grading legends / threshold notes
                # (e.g. a "below N" fail row with only a letter and a point
                # value) have neither and must never become subject records.
                # Known codes are exempt — the curriculum vouches for them.
                # The row is preserved as an ambiguous row (inspectable
                # provenance), never silently lost and never a subject.
                ambiguous.append({
                    "course_code": code,
                    "grade": grade,
                    "confidence": round(confidence, 2),
                    "name": " ".join(name_tokens[:6]) or None,
                    "page_number": int(cy // 10000) + 1,
                    "reason": "row has no printed credit or numeric marks structure — not counted as a subject (may be a grading legend or an unusual layout)",
                })
                seen.add(code)
                continue
            drafts.append(
                {
                    "course_code": code,
                    "grade": grade,
                    "confidence": round(confidence, 2),
                    "credit": credit,
                    "marks": marks,
                    "name": " ".join(name_tokens[:6]) or None,
                    "page_number": int(cy // 10000) + 1,
                }
            )
            seen.add(code)
    return drafts, ambiguous


def _text_boxes(doc) -> list[dict[str, Any]]:
    boxes = []
    for pno, page in enumerate(doc):
        for w in page.get_text("words"):
            # x0, y0, x1, y1, word, block_no, line_no, word_no
            boxes.append(
                {"x": w[0], "y": w[1] + pno * 10000, "x1": w[2], "y1": w[3] + pno * 10000,
                 "text": w[4], "score": 0.95, "page_height": page.rect.height}
            )
    return boxes


def _ocr_boxes(pdf_path: Path) -> list[dict[str, Any]]:
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _engine = RapidOCR()
    import pymupdf

    boxes: list[dict[str, Any]] = []
    doc = pymupdf.open(pdf_path)
    try:
        for pno, page in enumerate(doc):
            pix = page.get_pixmap(dpi=200)
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp.write(pix.tobytes("png"))
                tmp_path = tmp.name
            try:
                result, _elapse = _engine(tmp_path)
            finally:
                Path(tmp_path).unlink(missing_ok=True)
            for box, text, score in result or []:
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                boxes.append(
                    {
                        "x": min(xs),
                        "y": min(ys) + pno * 10000,
                        "x1": max(xs),
                        "y1": max(ys) + pno * 10000,
                        "text": text,
                        "score": float(score),
                        "page_height": pix.height,
                    }
                )
    finally:
        doc.close()
    return boxes


def extract_draft(pdf_path: str | Path, known_codes: list[str]) -> dict[str, Any]:
    """Return {available, method, drafts, message} for one uploaded PDF."""
    import pymupdf

    path = Path(pdf_path)
    if not path.exists():
        return {"available": False, "method": "none", "drafts": [],
                "message": "Uploaded file not found on the server."}
    doc = pymupdf.open(path)
    try:
        total_text = sum(len(p.get_text()) for p in doc)
    finally:
        doc.close()
    if total_text > 0:
        # Any embedded text layer: try it first (DigiLocker/text PDFs read
        # perfectly this way). Fall through to OCR only if it yields nothing
        # (e.g. a scanned table with a stamped text header).
        text_doc = pymupdf.open(path)
        try:
            tboxes = _text_boxes(text_doc)
        finally:
            text_doc.close()
        drafts, ambiguous = _parse_boxes_full(tboxes, known_codes)
        if drafts:
            return {"available": True, "method": "text", "drafts": drafts,
                    "ambiguous_rows": ambiguous,
                    "printed_semester": detect_printed_semester(tboxes), "message": ""}
    try:
        boxes = _ocr_boxes(path)
    except ImportError:
        return {"available": False, "method": "none", "drafts": [],
                "message": "Scan reading is not installed on the server. "
                           "The office will check your marksheet photo."}
    drafts, ambiguous = _parse_boxes_full(boxes, known_codes)
    return {
        "available": bool(drafts),
        "method": "ocr",
        "drafts": drafts,
        "ambiguous_rows": ambiguous,
        "printed_semester": detect_printed_semester(boxes),
        "message": "" if drafts else "Grades could not be read from this scan. "
                                     "Please tap grades manually or try a clearer photo.",
    }
