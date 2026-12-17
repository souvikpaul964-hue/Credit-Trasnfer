"""Detailed-syllabus extraction, validation and idempotent import (Phase B-D).

Authority classes (preserved on every row):
  university_provided               - university-issued PDF (2023)
  ai_reconstructed_provisional_2026 - AI-reconstructed draft, NOT university-issued

Isolation: content is stored ONLY in syllabus_* tables. Analysis-facing
columns (course_versions.syllabus_text/objectives_text/prerequisites_text/
description, learning_outcomes, outcome_mappings) are never written, so
pairing/semantic/equation behaviour and CASE-001 decision data are untouched.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

import fitz
from sqlalchemy.orm import Session

from app.models import (
    CurriculumCourse,
    CurriculumSource,
    CurriculumVersion,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusModule,
    SyllabusOutcome,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

DOCS = [
    {
        "path": (
            "data/curriculum/brainware_university/cse_data_science_semwise/"
            "2023/sem_3/599_B.Tech.(CSE)-DS Semester-3.pdf"
        ),
        "year": 2023,
        "authority_class": "university_provided",
        "format": "legacy2023",
        "semester_number": 3,
    },
    {
        "path": (
            "data/curriculum/brainware_university/cse_data_science_semwise/"
            "2026/sem_3/"
            "Brainware_CSE_Data_Science_Sem3_2026_Provisional_Detailed_Syllabus.pdf"
        ),
        "year": 2026,
        "authority_class": "ai_reconstructed_provisional_2026",
        "format": "provisional2026",
        "semester_number": 3,
    },
]

# Parser-ready expanded syllabi for Sem1/Sem2 (added 2026-12-16). These are
# reconstructed research documents (their own headers state so), hence the
# ai_reconstructed authority classes — never university_provided. Kept in a
# separate list so existing Sem3-focused tests/fixtures using DOCS[0]/[1]
# and looping DOCS keep their original behaviour; run_import uses ALL_DOCS.
EXPANDED_DOCS = [
    {
        "path": (
            "data/curriculum/brainware_university/cse_data_science_semwise/"
            "2023/sem_1/Credit_Curriculum_2023_Semester_1_Parser_Ready.pdf"
        ),
        "year": 2023,
        "authority_class": "ai_reconstructed_provisional_2023",
        "format": "expanded",
        "semester_number": 1,
    },
    {
        "path": (
            "data/curriculum/brainware_university/cse_data_science_semwise/"
            "2023/sem_2/Credit_Curriculum_2023_Semester_2_Parser_Ready.pdf"
        ),
        "year": 2023,
        "authority_class": "ai_reconstructed_provisional_2023",
        "format": "expanded",
        "semester_number": 2,
    },
    {
        "path": (
            "data/curriculum/brainware_university/cse_data_science_semwise/"
            "2026/sem_1/Credit_Curriculum_2026_Semester_1_Parser_Ready.pdf"
        ),
        "year": 2026,
        "authority_class": "ai_reconstructed_provisional_2026",
        "format": "expanded",
        "semester_number": 1,
    },
    {
        "path": (
            "data/curriculum/brainware_university/cse_data_science_semwise/"
            "2026/sem_2/Credit_Curriculum_2026_Semester_2_Parser_Ready.pdf"
        ),
        "year": 2026,
        "authority_class": "ai_reconstructed_provisional_2026",
        "format": "expanded",
        "semester_number": 2,
    },
]

ALL_DOCS = DOCS + EXPANDED_DOCS

BLOOM_METHOD = (
    "verb_lexicon_v1: first Bloom-verb hit in outcome text order; tiers 0 "
    "remember, 1 understand, 2 apply, 3 analyze, 4 evaluate, 5 create; "
    "no hit -> NULL. Inference only, never faculty-approved."
)

_BLOOM_LEXICON: dict[int, set[str]] = {
    0: {
        "define", "remember", "recall", "name", "state", "list", "mention",
        "enumerate", "recognise", "recognize", "underline",
    },
    1: {
        "discuss", "outline", "illustrate", "describe", "relate", "identify",
        "classify", "summarise", "summarize", "understand", "explain",
        "interpret",
    },
    2: {
        "practice", "execute", "compute", "applies", "perform", "prepare",
        "demonstrate", "solves", "use", "calculate", "implement", "implements",
        "using", "solve", "apply",
    },
    3: {
        "infer", "examine", "differentiate", "analyse", "distinguish",
        "correlate", "investigate", "break", "compare", "analyze",
    },
    4: {
        "estimate", "appraise", "defend", "critique", "recommend", "assess",
        "evaluate", "judge", "justify",
    },
    5: {
        "build", "devise", "develop", "compose", "design", "invent",
        "formulate", "create", "generate", "construct",
    },
}

# Course codes come in shapes like BSCD101, PCC-CSD391 and AUD-1: a letter
# prefix, an optional hyphenated letter segment, then digits. The hyphen
# segment may be empty (AUD-1) — requiring letters there silently dropped
# every audit course from the summary-table parse.
_CODE_RE = re.compile(r"^[A-Z]{2,6}(?:-(?:[A-Z]{1,6})?\d{1,5}|\d{1,5})$")
_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
# Module hour markers are session-typed in the sources: [5H] (hours),
# [6L] (lectures), [3P] (practicals), [2T] (tutorials), and compound
# [8L + 2T]. Accepting only a bare [nH] dropped the hours from every
# L/P/T-marked module; the marker total is the sum of its components.
_HOURS_RE = re.compile(
    r"[(\[]((?:\d+(?:\.\d+)?)\s*[HLRTP]"
    r"(?:\s*\+\s*\d+(?:\.\d+)?\s*[HLRTP])*)\s*[)\]]",
    re.IGNORECASE,
)
_TYPE_MAP_2023 = {"BS": "BSC", "ES": "ESC", "PC": "PCC", "AU": "AUC", "HS": "HSMC"}

_BOILERPLATE_PREFIXES = (
    "brainware university",
    "school of engineering",
    "department of computer science",
    "bachelor of technology in computer science",
    "provisional project reconstruction",
    "2026 subject structure supplied by requester",
    "b.tech cse - data science",
    "reconstructed syllabus",
)


def _is_boilerplate(line: str) -> bool:
    """True for running headers, footers, page numbers and document-id
    boilerplate that repeat on every page and are not academic content."""
    s = line.strip()
    if not s or s == "\uf0b7":
        return True
    if re.fullmatch(r"\d{1,3}", s):
        return True
    low = s.lower()
    return any(low.startswith(p) for p in _BOILERPLATE_PREFIXES)

_2023_HEADER_PREFIXES = (
    "brainware university",
    "school of engineering",
    "department of computer science",
    "bachelor of technology in computer science",
)
_2026_HEADER_PREFIXES = (
    "b.tech cse - data science",
    "2026 structure aligned",
    "provisional project draft",
    "brainware university / school of engineering",
)

_CO_RE = re.compile(r"^(CO\d+)[.:]\s*(.*)$")
_MODULE_RE = re.compile(
    r"^(Module|Practical(?:\s+Module)?|Tutorial|Stage)\s+"
    r"([IVX]+|\d+)[.:]?\s*(.*)$"
)
_COURSE_HEADER_2026_RE = re.compile(r"^COURSE \d+ / [A-Z0-9\-]+$")


def infer_bloom(text: str) -> tuple[Optional[int], str]:
    """Infer a Bloom tier from the first known verb. Inference only."""
    tokens = re.findall(r"[a-z']+", (text or "").lower())
    for tok in tokens:
        cand = tok[:-1] if tok.endswith("s") else tok
        for level, words in _BLOOM_LEXICON.items():
            if cand in words:
                return (level, BLOOM_METHOD)
    return (None, BLOOM_METHOD)


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_num(s: str) -> bool:
    return bool(_NUM_RE.match(s.strip()))


def _clean(lines: list[str]) -> list[str]:
    out = []
    for ln in lines:
        s = ln.rstrip()
        if s.strip():
            out.append(s)
    return out


def _norm_name(s: str) -> str:
    return " ".join(s.lower().replace("*", "").split())


def _parse_structure_2023(page_text: str, page_no: int) -> list[dict[str, Any]]:
    """Parse the 2023 summary table (code, name, type, L, T, P, credits, total)."""
    lines = [ln.rstrip() for ln in page_text.splitlines()]
    rows: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        code = lines[i].strip()
        if _CODE_RE.match(code) and i + 7 < len(lines):
            name = lines[i + 1].strip()
            typ = lines[i + 2].strip()
            nums: list[float] = []
            j = i + 3
            while j < len(lines) and len(nums) < 5 and _is_num(lines[j]):
                nums.append(float(lines[j].strip()))
                j += 1
            if len(nums) == 5 and name and typ and not _is_num(typ):
                rows.append({
                    "course_code": code,
                    "course_name": name,
                    "course_type": _TYPE_MAP_2023.get(typ, typ),
                    "lecture_hours": nums[0],
                    "tutorial_hours": nums[1],
                    "practical_hours": nums[2],
                    "credits": nums[3],
                    "cia_marks": 0.0,
                    "tee_marks": 0.0,
                    "total_marks": nums[4],
                    "page": page_no,
                })
                i = j
                continue
        i += 1
    return rows


def _parse_structure_2026(page_text: str, page_no: int) -> list[dict[str, Any]]:
    """Parse the 2026 summary table (code, name, L,T,P,CIA,TEE,Total,Credit,Type)."""
    lines = [ln.rstrip() for ln in page_text.splitlines()]
    rows: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        code = lines[i].strip()
        if _CODE_RE.match(code):
            j = i + 1
            name_parts: list[str] = []
            while j < len(lines) and not _is_num(lines[j]) and lines[j].strip():
                name_parts.append(lines[j].strip())
                j += 1
            nums: list[float] = []
            while j < len(lines) and len(nums) < 7 and _is_num(lines[j]):
                nums.append(float(lines[j].strip()))
                j += 1
            typ = lines[j].strip() if j < len(lines) else ""
            if len(nums) == 7 and name_parts and typ and not _is_num(typ):
                rows.append({
                    "course_code": code,
                    "course_name": " ".join(name_parts),
                    "course_type": typ,
                    "lecture_hours": nums[0],
                    "tutorial_hours": nums[1],
                    "practical_hours": nums[2],
                    "cia_marks": nums[3],
                    "tee_marks": nums[4],
                    "total_marks": nums[5],
                    "credits": nums[6],
                    "page": page_no,
                })
                i = j
                continue
        i += 1
    return rows


def _parse_structure_expanded2026(page_text: str, page_no: int) -> list[dict[str, Any]]:
    """Parse the 2026 expanded summary table.

    Column order (cell-per-line): code, name..., type, L, T, P, CIA, TEE,
    Credits, Marks — differs from the provisional2026 Sem-3 layout
    (L,T,P,CIA,TEE,Total,Credit,Type), so it needs its own mapping.
    """
    lines = [ln.rstrip() for ln in page_text.splitlines()]
    rows: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        code = lines[i].strip()
        if _CODE_RE.match(code):
            j = i + 1
            name_parts: list[str] = []
            while (
                j < len(lines)
                and lines[j].strip()
                and not _is_num(lines[j])
                and not re.fullmatch(r"[A-Z]{2,4}", lines[j].strip())
            ):
                name_parts.append(lines[j].strip())
                j += 1
            if j < len(lines) and re.fullmatch(r"[A-Z]{2,4}", lines[j].strip()):
                typ = lines[j].strip()
                j += 1
                nums: list[float] = []
                while j < len(lines) and len(nums) < 7 and _is_num(lines[j]):
                    nums.append(float(lines[j].strip()))
                    j += 1
                if len(nums) == 7 and name_parts:
                    rows.append({
                        "course_code": code,
                        "course_name": " ".join(name_parts),
                        "course_type": typ,
                        "lecture_hours": nums[0],
                        "tutorial_hours": nums[1],
                        "practical_hours": nums[2],
                        "cia_marks": nums[3],
                        "tee_marks": nums[4],
                        "credits": nums[5],
                        "total_marks": nums[6],
                        "page": page_no,
                    })
                    i = j
                    continue
        i += 1
    return rows


def _line_stream(doc: "fitz.Document", fmt: str) -> list[tuple[int, str, int]]:
    """Return a flat list of (page_no, line, raw_line_index_on_page) with
    running headers, footers, page numbers and document-identification
    boilerplate removed, so content spanning page boundaries stays clean."""
    stream: list[tuple[int, str, int]] = []
    for page_no in range(1, doc.page_count + 1):
        text = doc[page_no - 1].get_text()
        for raw_idx, line in enumerate(text.splitlines(), start=1):
            if _is_boilerplate(line):
                continue
            stream.append((page_no, line, raw_idx))
    return stream


def _section_starts(stream: list[tuple[int, str, int]], fmt: str) -> list[int]:
    """Index positions in `stream` where a new course section begins.

    A section header is a Course Code / Course Name pair in either order:
    most documents print Code then Name, but some print Name then Code.
    Starting a section only at the Code line would attach the preceding
    Name line to the *previous* section (which then overwrites its own
    name) and leave the reversed section nameless. A Name line immediately
    followed by a Code line therefore also starts a section, at the Name.
    """
    starts: list[int] = []
    for idx, (_page, line, _raw) in enumerate(stream):
        stripped = line.strip()
        is_code_start = stripped.startswith("Course Code:") or (
            fmt not in ("legacy2023", "expanded")
            and _COURSE_HEADER_2026_RE.match(stripped)
        )
        is_name_before_code = (
            stripped.startswith("Course Name:")
            and idx + 1 < len(stream)
            and stream[idx + 1][1].strip().startswith("Course Code:")
        )
        if is_name_before_code:
            starts.append(idx)
        elif is_code_start and not (
            starts and starts[-1] == idx - 1 and is_name_before_code
        ):
            # A Code line directly after a Name-before-Code start belongs
            # to that same section — do not start a duplicate section.
            if not (
                idx > 0
                and starts and starts[-1] == idx - 1
                and stream[idx - 1][1].strip().startswith("Course Name:")
            ):
                starts.append(idx)
    return starts


def _find_idx(lines: list[str], needle: str) -> Optional[int]:
    for idx, line in enumerate(lines):
        if needle.lower() in line.lower():
            return idx
    return None


def _parse_modules(region: list[str], start_page: int) -> list[dict[str, Any]]:
    modules: list[dict[str, Any]] = []
    i = 0
    n = len(region)
    while i < n:
        m = _MODULE_RE.match(region[i])
        if not m:
            i += 1
            continue
        mtype = m.group(1)
        title = (m.group(3) or "").strip()
        hours = None
        text = title
        look = i + 1
        while look < n and look <= i + 3:
            text += " " + region[look].strip()
            look += 1
        hm = _HOURS_RE.search(text)
        if hm:
            hours = sum(
                float(n) for n in re.findall(r"\d+(?:\.\d+)?", hm.group(1))
            )
            title = re.sub(r"\s{2,}", " ", _HOURS_RE.sub("", title)).strip()
        k = i + 1
        content_lines: list[str] = []
        while k < n and not _MODULE_RE.match(region[k]):
            ln = region[k].strip()
            low = ln.lower()
            if low.startswith(
                ("text book", "reference book", "project data note",
                 "reconstruction note", "course code:", "course name:",
                 "contact:", "credit:", "allotted hour:")
            ):
                break
            content_lines.append(ln)
            k += 1
        content = " ".join(x for x in content_lines if x)
        content = _HOURS_RE.sub("", content).strip()
        modules.append({
            "module_type": mtype,
            "title": title or None,
            "hours": hours,
            "content": content or None,
            "source_page": start_page,
        })
        i = k
    return modules


def _parse_cos(region: list[str], start_page: int) -> list[dict[str, Any]]:
    cos: list[dict[str, Any]] = []
    cur: Optional[dict[str, Any]] = None
    for line in region:
        s = line.strip()
        m = _CO_RE.match(s)
        if m:
            cur = {
                "outcome_code": m.group(1),
                "description": m.group(2).strip(),
                "source_page": start_page,
            }
            cos.append(cur)
            continue
        if cur is None or not s:
            continue
        low = s.lower()
        if _MODULE_RE.match(s) or low.startswith(
            ("text book", "reference book", "course code:", "course name:",
             "contact:", "credit:", "allotted hour:", "course outcome",
             "course objective", "prerequisite", "pre-requisite",
             "project data note", "reconstruction note")
        ):
            cur = None
            continue
        cur["description"] = (cur["description"] + " " + s).strip()
    return cos


def _parse_section(
    stream: list[tuple[int, str, int]], start: int, end: int, fmt: str,
) -> dict[str, Any]:
    chunk = stream[start:end]
    lines = [item[1] for item in chunk]
    first_page = chunk[0][0] if chunk else None

    sec: dict[str, Any] = {
        "course_code": None,
        "course_name": None,
        "source_page": first_page,
        "header": {},
        "objectives_text": None,
        "prerequisites_text": None,
        "textbooks_text": None,
        "references_text": None,
        "reconstruction_note": None,
        "outcomes": [],
        "modules": [],
    }

    def _after(label_idx: int, stop_labels: tuple[str, ...]) -> str:
        buf: list[str] = []
        k = label_idx + 1
        while k < len(lines):
            ln = lines[k].strip()
            low = ln.lower()
            if any(low.startswith(s) for s in stop_labels):
                break
            if ln:
                buf.append(ln)
            k += 1
        return "\n".join(buf).strip()

    def _labelled_after(label_idx: int, stop_labels: tuple[str, ...]) -> str:
        buf: list[str] = []
        line = lines[label_idx]
        if ":" in line:
            tail = line.split(":", 1)[1].strip()
            if tail:
                buf.append(tail)
        k = label_idx + 1
        while k < len(lines):
            ln = lines[k].strip()
            low = ln.lower()
            if any(low.startswith(s) for s in stop_labels):
                break
            if ln:
                buf.append(ln)
            k += 1
        return "\n".join(buf).strip()

    if fmt == "legacy2023":
        for idx, raw in enumerate(lines):
            line = raw.strip()
            # First header wins: a stray adjacent-section header can never
            # overwrite this section's own code/name (see _section_starts).
            if line.startswith("Course Code:") and sec["course_code"] is None:
                sec["course_code"] = line.split(":", 1)[1].strip()
            elif line.startswith("Course Name:") and sec["course_name"] is None:
                sec["course_name"] = line.split(":", 1)[1].strip()
            elif line.lower().startswith("contact:"):
                sec["header"]["contact"] = line.split(":", 1)[1].strip()
            elif line.lower().startswith("credit:"):
                sec["header"]["credits"] = line.split(":", 1)[1].strip()
            elif line.lower().startswith("allotted hour:"):
                sec["header"]["allotted_hour"] = line.split(":", 1)[1].strip()

        obj_i = _find_idx(lines, "Course Objective")
        if obj_i is not None:
            sec["objectives_text"] = _after(
                obj_i, ("pre-requisite", "prerequisite", "course outcome")
            ) or None
        pre_i = _find_idx(lines, "Pre-requisite")
        if pre_i is None:
            pre_i = _find_idx(lines, "Prerequisite")
        if pre_i is not None:
            sec["prerequisites_text"] = _after(
                pre_i, ("course outcome", "text book", "reference book")
            ) or None
        tb_i = _find_idx(lines, "Text Book")
        if tb_i is not None:
            sec["textbooks_text"] = _after(
                tb_i, ("reference book", "course code:")
            ) or None
        rb_i = _find_idx(lines, "Reference Book")
        if rb_i is not None:
            sec["references_text"] = _after(rb_i, ("course code:",)) or None
        sec["outcomes"] = _parse_cos(lines, first_page)
        sec["modules"] = _parse_modules(lines, first_page)
    else:
        # 2026 provisional draft: colon-labelled header lines, CO list,
        # Module/Stage blocks, Text/Reference books, "Project data note".
        for raw in lines:
            line = raw.strip()
            if fmt == "expanded" and line.startswith("Course Code:"):
                # "Course Code: HSMCD101 | Course Type: HS" (old Expanded) or
                # clean "Course Code: HSMCD101" (Parser_Ready): keep code only.
                # First header wins (adjacent sections never overwrite).
                if sec["course_code"] is None:
                    tail = line.split(":", 1)[1]
                    sec["course_code"] = tail.split("|")[0].strip()
                tm = re.search(r"Course Type:\s*([A-Z]+)", line)
                if tm and "course_type" not in sec["header"]:
                    sec["header"]["course_type"] = tm.group(1)
            elif line.startswith("Course Code:") and sec["course_code"] is None:
                sec["course_code"] = line.split(":", 1)[1].strip()
            elif line.startswith("Course Name:") and sec["course_name"] is None:
                sec["course_name"] = line.split(":", 1)[1].strip()
            elif line.lower().startswith("contact:"):
                sec["header"]["contact"] = line.split(":", 1)[1].strip()
            elif line.lower().startswith("credit:"):
                sec["header"]["credits"] = line.split(":", 1)[1].strip()
            elif line.lower().startswith("allotted hour:"):
                sec["header"]["allotted_hour"] = line.split(":", 1)[1].strip()

        obj_i = _find_idx(lines, "Course Objective")
        if obj_i is not None:
            sec["objectives_text"] = _labelled_after(
                obj_i, ("pre-requisite", "prerequisite", "course outcome")
            ) or None
        pre_i = _find_idx(lines, "Pre-requisite")
        if pre_i is None:
            pre_i = _find_idx(lines, "Prerequisite")
        if pre_i is not None:
            sec["prerequisites_text"] = _labelled_after(
                pre_i, ("course outcome", "module")
            ) or None
        tb_i = _find_idx(lines, "Text Books")
        if tb_i is None:
            tb_i = _find_idx(lines, "Text Book")
        if tb_i is not None:
            sec["textbooks_text"] = _labelled_after(
                tb_i, ("reference book", "project data note",
                       "reconstruction note", "course code:")
            ) or None
        rb_i = _find_idx(lines, "Reference Books")
        if rb_i is None:
            rb_i = _find_idx(lines, "Reference Book")
        if rb_i is not None:
            sec["references_text"] = _labelled_after(
                rb_i, ("project data note", "reconstruction note", "course code:")
            ) or None
        rn_i = _find_idx(lines, "Project data note")
        if rn_i is None:
            rn_i = _find_idx(lines, "Reconstruction note")
        if rn_i is not None:
            sec["reconstruction_note"] = _labelled_after(rn_i, ()) or None
        sec["outcomes"] = _parse_cos(lines, first_page)
        sec["modules"] = _parse_modules(lines, first_page)

    return sec


def _extract_with_fmt(
    path: Path,
    display_path: str,
    *,
    year: int,
    authority_class: str,
    semester_number: int,
    fmt: str,
) -> dict[str, Any]:
    pdf = fitz.open(str(path))
    try:
        if fmt == "legacy2023" or (fmt == "expanded" and year == 2023):
            structure_rows = _parse_structure_2023(pdf[0].get_text(), 1)
        elif fmt == "expanded":
            structure_rows = _parse_structure_expanded2026(pdf[0].get_text(), 1)
        else:
            structure_rows = []
            for page_idx in range(min(3, pdf.page_count)):
                structure_rows = _parse_structure_2026(
                    pdf[page_idx].get_text(), page_idx + 1
                )
                if structure_rows:
                    break
        stream = _line_stream(pdf, fmt)
        starts = _section_starts(stream, fmt)
        sections: list[dict[str, Any]] = []
        for i, s in enumerate(starts):
            e = starts[i + 1] if i + 1 < len(starts) else len(stream)
            sections.append(_parse_section(stream, s, e, fmt))
        return {
            "file_path": display_path,
            "file_name": Path(display_path).name,
            "sha256": sha256_file(str(path)),
            "file_size": path.stat().st_size,
            "page_count": pdf.page_count,
            "year": year,
            "authority_class": authority_class,
            "semester_number": semester_number,
            "format": fmt,
            "structure_rows": structure_rows,
            "sections": sections,
        }
    finally:
        pdf.close()


def _resolve_spec_path(spec: dict[str, Any]) -> Path:
    """Resolve a CLI/research spec path.

    Runtime specs point at ``data/curriculum/...``. When the test suite (or
    an external research checkout) sets ``ACADEMIC_CURRICULUM_ROOT``, the
    same relative suffix is looked up under that root first — this is how
    original-document tests run against ``backend/tests/fixtures`` without
    any runtime PDFs being present.
    """
    rel = str(spec["path"])
    env_root = os.environ.get("ACADEMIC_CURRICULUM_ROOT")
    if env_root:
        suffix = rel[len("data/curriculum/"):] if rel.startswith("data/curriculum/") else rel
        candidate = Path(env_root) / suffix
        if candidate.exists():
            return candidate
    return REPO_ROOT / rel


def extract_document(spec: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_spec_path(spec)
    if not path.exists():
        raise FileNotFoundError(f"detailed syllabus not found: {path}")
    return _extract_with_fmt(
        path,
        str(spec["path"]),
        year=spec["year"],
        authority_class=spec["authority_class"],
        semester_number=spec.get("semester_number", 3),
        fmt=spec["format"],
    )


def extract_uploaded(
    path: str | Path,
    *,
    display_path: str,
    year: int,
    authority_class: str,
    semester_number: int,
    fmt: Optional[str] = None,
) -> dict[str, Any]:
    """Extract a browser-uploaded syllabus PDF (Phase 6 import).

    With ``fmt=None`` the existing format parsers are tried in turn and the
    result with the most parsed course sections (then structure rows) wins —
    no new parser is introduced. Raises ValueError when no supported format
    yields any course sections.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"uploaded syllabus not found: {p}")
    if fmt:
        extracted = _extract_with_fmt(
            p, display_path, year=year, authority_class=authority_class,
            semester_number=semester_number, fmt=fmt,
        )
        if not [s for s in extracted["sections"] if s.get("course_code")]:
            raise ValueError(
                "No course sections could be parsed from this PDF (unsupported format)."
            )
        return extracted
    best: Optional[dict[str, Any]] = None
    best_score: tuple[int, int] = (-1, -1)
    last_error: Optional[Exception] = None
    for cand in ("expanded", "legacy2023", "provisional2026"):
        try:
            got = _extract_with_fmt(
                p, display_path, year=year, authority_class=authority_class,
                semester_number=semester_number, fmt=cand,
            )
        except Exception as exc:  # noqa: BLE001 - try next known format
            last_error = exc
            continue
        score = (
            len([s for s in got["sections"] if s.get("course_code")]),
            len(got["structure_rows"]),
        )
        if score > best_score:
            best, best_score = got, score
    if best is None or best_score[0] == 0:
        raise ValueError(
            "No course sections could be parsed from this PDF "
            "(unsupported format; text-layer PDFs in a known syllabus layout are required)."
        ) from last_error
    return best


def _authority_family(value: Optional[str]) -> Optional[str]:
    """Coarse authority family for comparison: 'official', 'provisional',
    or None when unknown. Year-suffixed provisional classes are one family."""
    if not value:
        return None
    v = str(value).strip().lower()
    if v in ("", "unknown"):
        return None
    if v.startswith("ai_reconstructed") or v == "reconstructed_provisional":
        return "provisional"
    if v == "university_provided":
        return "official"
    return v


def _parse_contact_ltp(contact: Optional[str]) -> dict[str, Optional[float]]:
    """Parse a header Contact value like '3L+1T' / '0L+0T+3P' into L/T/P.
    Components not stated stay None (missing), never invented as 0."""
    out: dict[str, Optional[float]] = {
        "lecture_hours": None, "tutorial_hours": None, "practical_hours": None,
    }
    if not contact:
        return out
    key = {"L": "lecture_hours", "T": "tutorial_hours", "P": "practical_hours"}
    for num, letter in re.findall(r"(\d+(?:\.\d+)?)\s*([LTP])", str(contact).upper()):
        out[key[letter]] = float(num)
    return out


def validate_extracted(
    extracted: dict[str, Any], db: Session,
    curriculum_version_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Compare extracted courses against official curriculum_courses rows.

    Official values stay authoritative: this only computes mismatches.
    With ``curriculum_version_id`` the comparison is scoped to that exact
    version (browser import); without it the legacy unique-year lookup runs.

    Every course seen in either the PDF structure table OR a detail
    section is validated (a course missing from one side is reported, not
    silently skipped — the old structure-only loop left audit courses
    'unchecked'). Each mismatch entry is classified: ``conflict`` (both
    sides present and different), ``missing_extracted`` (official present,
    extracted missing), ``missing_official`` (extracted present, official
    missing) or ``not_applicable`` (scheme/header makes the field N/A).
    Only conflict / missing_extracted flip the status to 'mismatch';
    0.0 is a real value and is never conflated with None (missing).
    """
    year = extracted["year"]
    if curriculum_version_id is not None:
        cv = db.get(CurriculumVersion, curriculum_version_id)
        if cv is None:
            raise ValueError(f"curriculum version {curriculum_version_id} not found")
    else:
        cvs = db.query(CurriculumVersion).filter(CurriculumVersion.year == year).all()
        if len(cvs) != 1:
            raise ValueError(
                f"expected exactly 1 curriculum version for {year}, found {len(cvs)}"
            )
        cv = cvs[0]
    struct_by_code = {r["course_code"]: r for r in extracted["structure_rows"]}
    section_by_code = {
        (s.get("course_code") or "").strip(): s
        for s in extracted.get("sections") or []
        if (s.get("course_code") or "").strip()
    }
    # Union, structure-table order first, then section-only codes.
    codes = list(struct_by_code) + [
        c for c in section_by_code if c not in struct_by_code
    ]

    # Official document authority for this version, if known (never assumed:
    # sources stored with NULL/'unknown' authority stay unknown).
    official_authority = None
    for src in db.query(CurriculumSource).filter(
        CurriculumSource.curriculum_version_id == cv.id
    ).all():
        if _authority_family(src.authority_class) is not None:
            official_authority = src.authority_class
            break

    results: list[dict[str, Any]] = []

    for code in codes:
        struct = struct_by_code.get(code) or {}
        sec = section_by_code.get(code) or {}
        header = sec.get("header") or {}
        cc = db.query(CurriculumCourse).filter(
            CurriculumCourse.curriculum_version_id == cv.id,
            CurriculumCourse.course_code == code,
        ).first()
        if cc is None:
            results.append({
                "course_code": code,
                "curriculum_version_id": cv.id,
                "curriculum_course_id": None,
                "status": "unmatched",
                "mismatches": [{
                    "field": "course_code", "official": None,
                    "extracted": code, "kind": "missing_official",
                }],
            })
            continue

        mismatches: list[dict[str, Any]] = []

        def cmp2(
            field: str, official: Any, extracted_val: Any,
            *, not_applicable: bool = False,
        ) -> None:
            if not_applicable:
                mismatches.append({
                    "field": field, "official": official,
                    "extracted": extracted_val, "kind": "not_applicable",
                })
                return
            if official is None and extracted_val is None:
                return
            if official is None:
                mismatches.append({
                    "field": field, "official": None,
                    "extracted": extracted_val, "kind": "missing_official",
                })
                return
            if extracted_val is None:
                mismatches.append({
                    "field": field, "official": official,
                    "extracted": None, "kind": "missing_extracted",
                })
                return
            if isinstance(official, (int, float)) and \
                    isinstance(extracted_val, (int, float)) and \
                    not isinstance(official, bool):
                differs = abs(float(official) - float(extracted_val)) > 1e-6
            elif field == "course_name":
                differs = _norm_name(str(official)) != _norm_name(str(extracted_val))
            else:
                differs = str(official).strip().lower() != \
                    str(extracted_val).strip().lower()
            if differs:
                mismatches.append({
                    "field": field, "official": official,
                    "extracted": extracted_val, "kind": "conflict",
                })

        # Extracted values: structure table first, then section header.
        contact_ltp = _parse_contact_ltp(header.get("contact"))
        ex_name = sec.get("course_name") or struct.get("course_name")
        ex_type = struct.get("course_type") or header.get("course_type")
        if ex_type and struct.get("course_type") is None:
            ex_type = _TYPE_MAP_2023.get(str(ex_type).strip(), ex_type)
        ex_credits = struct.get("credits")
        if ex_credits is None and header.get("credits"):
            try:
                ex_credits = float(str(header["credits"]).strip())
            except ValueError:
                ex_credits = None

        cmp2("course_name", cc.course_name, ex_name)
        cmp2("credits", cc.credits, ex_credits)
        cmp2("lecture_hours", cc.lecture_hours,
             struct.get("lecture_hours", contact_ltp["lecture_hours"])
             if struct else contact_ltp["lecture_hours"])
        cmp2("tutorial_hours", cc.tutorial_hours,
             struct.get("tutorial_hours", contact_ltp["tutorial_hours"])
             if struct else contact_ltp["tutorial_hours"])
        cmp2("practical_hours", cc.practical_hours,
             struct.get("practical_hours", contact_ltp["practical_hours"])
             if struct else contact_ltp["practical_hours"])
        cmp2("course_type", cc.course_type, ex_type)
        cmp2("total_marks", cc.total_marks, struct.get("total_marks"))
        total_only = (cv.marks_scheme or "") == "total_only"
        cmp2("cia_marks", cc.cia_marks, struct.get("cia_marks"),
             not_applicable=total_only)
        cmp2("tee_marks", cc.tee_marks, struct.get("tee_marks"),
             not_applicable=total_only)
        cmp2("semester_number",
             cc.semester.number if cc.semester is not None else None,
             extracted.get("semester_number"))
        ex_family = _authority_family(extracted.get("authority_class"))
        off_family = _authority_family(official_authority)
        if ex_family is None or off_family is None:
            cmp2("authority_class", official_authority,
                 extracted.get("authority_class"),
                 not_applicable=not (ex_family and off_family))
        elif ex_family != off_family:
            # A provisional syllabus against an official structure (or vice
            # versa) is expected provenance, not a data conflict: record it
            # for visibility without flipping the match status.
            mismatches.append({
                "field": "authority_class", "official": official_authority,
                "extracted": extracted.get("authority_class"),
                "kind": "not_applicable",
            })

        # Backwards-compatible keys are kept; 'kind' classifies each entry.
        # Status flips only on genuine discrepancies (conflict / extracted
        # missing where an official value exists).
        status = "mismatch" if any(
            m["kind"] in ("conflict", "missing_extracted") for m in mismatches
        ) else "matched"
        results.append({
            "course_code": code,
            "curriculum_version_id": cv.id,
            "curriculum_course_id": cc.id,
            "status": status,
            "mismatches": mismatches,
        })
    return results


def fmt_is_2023(extracted: dict[str, Any]) -> bool:
    return extracted["format"] == "legacy2023"


def import_document(
    db: Session, extracted: dict[str, Any], validation: list[dict[str, Any]],
    apply: bool = False,
    curriculum_version_id: Optional[int] = None,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "document_inserted": 0, "document_updated": 0,
        "courses_inserted": 0, "courses_updated": 0,
        "outcomes_written": 0, "modules_written": 0,
        "unmatched": [], "mismatched": [], "applied": bool(apply),
    }
    val_by_code = {v["course_code"]: v for v in validation}

    doc = db.query(SyllabusDocument).filter(
        SyllabusDocument.sha256 == extracted["sha256"]
    ).first()
    if curriculum_version_id is not None:
        cv = db.get(CurriculumVersion, curriculum_version_id)
        if cv is None:
            raise ValueError(f"curriculum version {curriculum_version_id} not found")
    else:
        cv = db.query(CurriculumVersion).filter(
            CurriculumVersion.year == extracted["year"]
        ).one()
    if doc is None:
        doc = SyllabusDocument(
            file_path=extracted["file_path"],
            file_name=extracted["file_name"],
            sha256=extracted["sha256"],
            file_size=extracted["file_size"],
            page_count=extracted["page_count"],
            year=extracted["year"],
            authority_class=extracted["authority_class"],
            status="discovered",
            curriculum_version_id=cv.id,
            notes=(
                f"Detailed Semester-{extracted.get('semester_number', 3)} syllabus. "
                "Authority class is fixed at import; provisional documents are "
                "never university-issued."
            ),
        )
        db.add(doc)
        stats["document_inserted"] = 1
    else:
        doc.file_path = extracted["file_path"]
        doc.file_name = extracted["file_name"]
        doc.file_size = extracted["file_size"]
        doc.page_count = extracted["page_count"]
        doc.authority_class = extracted["authority_class"]
        doc.curriculum_version_id = cv.id
        stats["document_updated"] = 1
    db.flush()

    for sec in extracted["sections"]:
        code = sec["course_code"]
        if not code:
            continue
        val = val_by_code.get(code, {})
        struct = next(
            (r for r in extracted["structure_rows"] if r["course_code"] == code),
            {},
        )

        cur_course = db.query(CurriculumCourse).filter(
            CurriculumCourse.curriculum_version_id == cv.id,
            CurriculumCourse.course_code == code,
        ).first()
        if cur_course is None:
            stats["unmatched"].append(code)
            continue

        sc = db.query(SyllabusCourse).filter(
            SyllabusCourse.curriculum_version_id == cv.id,
            SyllabusCourse.course_code == code,
        ).first()

        # Reconciliation: values extracted from the syllabus PDF stay the
        # record's primary values (0.0 is a genuine zero, kept distinct
        # from None/missing). Only where extraction yielded nothing does
        # the authoritative curriculum offering supply the resolved value,
        # and that provenance is recorded in header_json so source-extracted
        # and canonical values remain distinguishable. Official curriculum
        # rows themselves are never modified here.
        resolved_from: dict[str, str] = {}

        def _res(field: str, extracted_val: Any) -> Any:
            if extracted_val is not None:
                resolved_from[field] = "extracted"
                return extracted_val
            official_val = getattr(cur_course, field)
            resolved_from[field] = (
                "curriculum_offering" if official_val is not None else "missing"
            )
            return official_val

        ex_type = struct.get("course_type") or (
            sec.get("header") or {}
        ).get("course_type")
        header_out = dict(sec.get("header") or {})
        header_out["extracted_course_name"] = sec.get("course_name")
        header_out["structure_course_name"] = struct.get("course_name")
        header_out["canonical_course_name"] = cur_course.course_name
        fields = dict(
            syllabus_document_id=doc.id,
            curriculum_version_id=cv.id,
            curriculum_course_id=cur_course.id,
            course_name=sec.get("course_name") or struct.get("course_name")
            or cur_course.course_name or code,
            semester_number=extracted["semester_number"],
            credits=_res("credits", struct.get("credits")),
            lecture_hours=_res("lecture_hours", struct.get("lecture_hours")),
            tutorial_hours=_res("tutorial_hours", struct.get("tutorial_hours")),
            practical_hours=_res("practical_hours", struct.get("practical_hours")),
            course_type=_res("course_type", ex_type),
            cia_marks=_res("cia_marks", struct.get("cia_marks")),
            tee_marks=_res("tee_marks", struct.get("tee_marks")),
            total_marks=_res("total_marks", struct.get("total_marks")),
            objectives_text=sec.get("objectives_text"),
            prerequisites_text=sec.get("prerequisites_text"),
            textbooks_text=sec.get("textbooks_text"),
            references_text=sec.get("references_text"),
            header_json=json.dumps(
                {**header_out, "resolved_fields": resolved_from},
                ensure_ascii=False,
            ),
            reconstruction_note=sec.get("reconstruction_note"),
            authority_class=extracted["authority_class"],
            source_page=sec.get("source_page"),
            structure_match_status=val.get("status", "unchecked"),
            structure_mismatch_json=json.dumps(
                val.get("mismatches") or [], ensure_ascii=False
            ),
        )

        if sc is None:
            sc = SyllabusCourse(course_code=code, **fields)
            db.add(sc)
            stats["courses_inserted"] += 1
        else:
            for k, v in fields.items():
                setattr(sc, k, v)
            stats["courses_updated"] += 1
        db.flush()

        if val.get("status") == "unmatched":
            stats["unmatched"].append(code)
        elif val.get("status") == "mismatch":
            stats["mismatched"].append(
                {"course_code": code, "mismatches": val["mismatches"]}
            )

        db.query(SyllabusOutcome).filter(
            SyllabusOutcome.syllabus_course_id == sc.id
        ).delete(synchronize_session=False)
        db.query(SyllabusModule).filter(
            SyllabusModule.syllabus_course_id == sc.id
        ).delete(synchronize_session=False)

        for o in sec.get("outcomes") or []:
            level, method = infer_bloom(o["description"])
            db.add(SyllabusOutcome(
                syllabus_course_id=sc.id,
                outcome_code=o["outcome_code"],
                description=o["description"],
                bloom_level=level,
                bloom_inferred=True,
                bloom_inference_method=method,
                source_page=o.get("source_page"),
            ))
            stats["outcomes_written"] += 1
        for idx, m in enumerate(sec.get("modules") or [], start=1):
            db.add(SyllabusModule(
                syllabus_course_id=sc.id,
                module_index=idx,
                module_type=m["module_type"],
                title=m.get("title"),
                hours=m.get("hours"),
                content=m.get("content"),
                source_page=m.get("source_page") or sec.get("source_page"),
            ))
            stats["modules_written"] += 1

    doc.status = "imported" if apply else "discovered"
    db.flush()
    if apply:
        db.commit()
    else:
        db.rollback()
    return stats


def run_import(apply: bool = False, year: Optional[int] = None) -> list[dict[str, Any]]:
    from app.database import SessionLocal, init_db

    init_db()
    results: list[dict[str, Any]] = []
    db = SessionLocal()
    try:
        for spec in ALL_DOCS:
            if year is not None and spec["year"] != year:
                continue
            extracted = extract_document(spec)
            validation = validate_extracted(extracted, db)
            stats = import_document(db, extracted, validation, apply=apply)
            results.append({
                "spec": spec,
                "extracted": extracted,
                "validation": validation,
                "stats": stats,
            })
    finally:
        db.close()
    return results


def _main() -> None:
    ap = argparse.ArgumentParser(
        description="Import detailed Semester-3 syllabi (default: dry run)."
    )
    ap.add_argument(
        "--apply", action="store_true",
        help="commit (default is a dry run that rolls back)",
    )
    ap.add_argument(
        "--year", type=int, default=None,
        help="import only this curriculum year (default: all)",
    )
    args = ap.parse_args()
    results = run_import(apply=args.apply, year=args.year)
    mode = "APPLY" if args.apply else "DRY-RUN (rolled back)"
    print(f"mode: {mode}")
    for r in results:
        e, s = r["extracted"], r["stats"]
        print(
            f"\n== {e['file_name']} ({e['year']}, {e['authority_class']}) "
            f"sha256={e['sha256'][:16]}… pages={e['page_count']} =="
        )
        print(
            f"   structure rows: {len(e['structure_rows'])}  "
            f"detail sections: {len(e['sections'])}"
        )
        print(
            f"   courses inserted={s['courses_inserted']} "
            f"updated={s['courses_updated']}  outcomes={s['outcomes_written']} "
            f"modules={s['modules_written']}"
        )
        print(f"   unmatched={s['unmatched']}  mismatched={s['mismatched']}")
        for v in r["validation"]:
            print(f"   [{v['status']:>9}] {v['course_code']}")


if __name__ == "__main__":
    _main()
