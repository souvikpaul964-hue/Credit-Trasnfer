"""Read-only extraction of curriculum course structures from official PDFs.

Design rules (non-negotiable):
- Source PDFs are never opened for writing, renamed, moved or deleted.
- Nothing is fabricated: absent cells stay None, non-numeric declared totals
  (e.g. "15+2*") are kept verbatim as raw strings, and unit-wise syllabus /
  descriptions / outcomes simply do not exist in these PDFs — they are never
  invented.
- Every extracted course keeps its source filename and 1-based page number.
- Extraction is deterministic for identical file bytes (reproducible).
- PDFs are auto-discovered from the curriculum root; no academic year or PDF
  count is hardcoded.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

import pymupdf

REPO_ROOT = Path(__file__).resolve().parents[3]


def _default_curriculum_root() -> Path:
    """Runtime curriculum root, overridable for tests/external fixtures.

    ``ACADEMIC_CURRICULUM_ROOT`` (set by the test suite to
    ``backend/tests/fixtures/curriculum``) keeps automated tests fully
    independent of the runtime ``data/curriculum`` tree.
    """
    env = os.environ.get("ACADEMIC_CURRICULUM_ROOT")
    return Path(env) if env else REPO_ROOT / "data" / "curriculum"


DEFAULT_CURRICULUM_ROOT = _default_curriculum_root()

SEMESTER_RE = re.compile(
    r"SEMESTER\s*[-\u2013\u2014]+\s*(IX|IV|VIII|VII|VI|V|III|II|I)\b",
    re.IGNORECASE,
)
ROMAN_VALUES = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5,
                "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}
YEAR_RE = re.compile(r"(?:19|20)\d{2}")
TITLE_RE = re.compile(
    r"(?:Bachelor of (?:Technology|Engineering|Science|Arts|Commerce)|Master of "
    r"(?:Technology|Engineering|Science))[^\n]*|B\.?\s?Tech\.?[^\n]*",
    re.IGNORECASE,
)
DEPT_RE = re.compile(r"DEPARTMENT OF[^\n]*", re.IGNORECASE)
# Generic institution header: an all-caps-ish line ending in UNIVERSITY.
# Never defaults to any specific institution (see extract_curriculum).
UNIVERSITY_RE = re.compile(r"[A-Z][A-Z &'.-]{2,60}UNIVERSITY\b")
TOTAL_CREDIT_RE = re.compile(r"Total\s+Credit\s*:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
TOTAL_MARKS_RE = re.compile(r"Total\s+Marks\s*:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
TOTAL_HOURS_RE = re.compile(r"Total\s+hours\s*:\s*([0-9]+)", re.IGNORECASE)
OPTION_LINE_RE = re.compile(r"([A-D])\.\s*")
SECTION_RE = re.compile(
    r"(PROFESSIONAL|OPEN)\s+ELECTIVE\s+COURSES\s*\[\s*([A-Z]+)\s*-\s*([IVX]+)\s*\]",
    re.IGNORECASE,
)
ELECTIVE_SLOT_RE = re.compile(r"^\s*(?:Open\s+)?Elective\b", re.IGNORECASE)
INDUCTION_RE = re.compile(r"Mandatory\s+Induction\s+Program", re.IGNORECASE)
FOOTNOTE_RE = re.compile(r"^[*#].*MOOC", re.IGNORECASE)

# Canonical course-type labels (source forms are preserved separately).
TYPE_MAP = {
    "HS": "HSMC", "HSMC": "HSMC",
    "BS": "BSC", "BSC": "BSC",
    "ES": "ESC", "ESC": "ESC",
    "PC": "PCC", "PCC": "PCC",
    "PE": "PEC", "PEC": "PEC",
    "OE": "OEC", "OEC": "OEC",
    "AU": "AUC", "AUC": "AUC",
    "PROJ": "PROJ",
    "GPC": "GPC",
}

CODE_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9\-]*\d[A-Za-z0-9\-]*$")


class ExtractionError(RuntimeError):
    """Raised when a PDF cannot be parsed into a usable curriculum structure."""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ExtractedOption:
    option_label: str
    title: str
    source_page: int
    lecture_hours: Optional[float] = None
    tutorial_hours: Optional[float] = None
    practical_hours: Optional[float] = None
    credits: Optional[float] = None
    credit_hours: Optional[float] = None
    sort_order: Optional[int] = None


@dataclass
class ExtractedElectiveGroup:
    course_code: str
    label: str
    group_kind: str  # PEC | OEC | OTHER
    source_page: int
    options: list[ExtractedOption] = field(default_factory=list)


@dataclass
class ExtractedCourse:
    course_code: str
    course_name: str
    source_page: int
    source_row_index: int
    credits: float
    lecture_hours: Optional[float] = None
    tutorial_hours: Optional[float] = None
    practical_hours: Optional[float] = None
    cia_marks: Optional[float] = None
    tee_marks: Optional[float] = None
    total_marks: Optional[float] = None
    marks_scheme: str = "total_only"
    course_type: Optional[str] = None
    course_type_source: Optional[str] = None
    component_kind: str = "theory"
    is_elective_group: bool = False
    is_audit: bool = False
    elective_group_label: Optional[str] = None
    sort_order: Optional[int] = None
    notes: Optional[str] = None
    # Verbatim multi-line name cell (elective slot + option lines) for
    # traceability; course_name holds the printable first-line name.
    raw_name_text: Optional[str] = None


@dataclass
class ExtractedSemester:
    number: int
    label: str
    source_page: int
    courses: list[ExtractedCourse] = field(default_factory=list)
    declared_total_credits: Optional[float] = None
    declared_total_marks: Optional[float] = None
    declared_cia_total: Optional[float] = None
    declared_tee_total: Optional[float] = None
    computed_total_credits: Optional[float] = None
    computed_total_marks: Optional[float] = None
    declared_l_hours_raw: Optional[str] = None
    declared_t_hours_raw: Optional[str] = None
    declared_p_hours_raw: Optional[str] = None
    total_hours_raw: Optional[str] = None


@dataclass
class ExtractedCurriculum:
    university_name: Optional[str]
    programme_title: str
    source_filename: str
    source_path: str  # repo-relative, POSIX separators
    sha256: str
    page_count: int
    format: str  # legacy | modern
    marks_scheme: str  # total_only | cia_tee
    year_hint: Optional[int]
    year_detected: Optional[int]
    department_original: Optional[str] = None
    university_address: Optional[str] = None
    declared_total_credits: Optional[float] = None
    declared_total_marks: Optional[float] = None
    semesters: list[ExtractedSemester] = field(default_factory=list)
    elective_groups: list[ExtractedElectiveGroup] = field(default_factory=list)
    components: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


@dataclass
class DiscoveredPdf:
    path: Path
    year: Optional[int]  # from the containing <year>/ folder, if any
    rel_path: str  # repo-relative POSIX


def discover_pdfs(root: Optional[Path] = None) -> list[DiscoveredPdf]:
    """Find every PDF under the curriculum root; year taken from folder name.

    No year list and no expected file count are hardcoded — future curriculum
    additions are picked up automatically. The ``*_semwise`` subtree holds
    per-semester detailed-syllabus documents, which are separate artifacts and
    are intentionally excluded from whole-curriculum structure discovery.
    """
    base = Path(root) if root else DEFAULT_CURRICULUM_ROOT
    if not base.exists():
        return []
    out: list[DiscoveredPdf] = []
    for path in sorted(base.rglob("*.pdf")):
        if any(p.name.endswith("_semwise") for p in path.parents):
            continue
        year: Optional[int] = None
        for parent in path.parents:
            if parent == base or parent == base.parent:
                break
            if re.fullmatch(r"(?:19|20)\d{2}", parent.name):
                year = int(parent.name)
                break
        try:
            rel = path.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            rel = path.resolve().as_posix()
        out.append(DiscoveredPdf(path=path, year=year, rel_path=rel))
    return out


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Cell / value helpers
# ---------------------------------------------------------------------------


def _clean_cell(text: Optional[str]) -> str:
    if not text:
        return ""
    return re.sub(r"[ \t]+", " ", text.replace("\u00a0", " ")).strip()


def parse_number(raw: Optional[str]) -> tuple[Optional[float], Optional[str]]:
    """Parse a numeric cell. Returns (value, note).

    Non-numeric declared totals (e.g. "15+2*") return (None, raw_text) — the
    raw text is preserved by the caller and never coerced to a number.
    """
    text = _clean_cell(raw)
    if text in ("", "-", "\u2013", "\u2014"):
        return None, None
    starred = "*" in text
    candidate = text.replace("*", "").strip()
    try:
        value = float(candidate)
    except ValueError:
        return None, text
    note = "value marked with '*' in source" if starred else None
    return value, note


def normalize_course_code(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Return (code, stray_note). Keeps original hyphenation, drops junk."""
    text = _clean_cell(raw).replace("\n", " ")
    if not text:
        return None, None
    tokens = text.split()
    for token in tokens:
        stripped = token.strip(",;:")
        if CODE_TOKEN_RE.match(stripped):
            stray = " ".join(t for t in tokens if t != token)
            return stripped.upper() if stripped.islower() else stripped, (
                f"stray text in code cell: {stray!r}" if stray else None
            )
    # Fallback: strip everything but letters/digits/hyphen from first token.
    cleaned = re.sub(r"[^A-Za-z0-9\-]", "", tokens[0])
    if CODE_TOKEN_RE.match(cleaned):
        stray = " ".join(tokens[1:])
        return cleaned, (f"stray text in code cell: {stray!r}" if stray else None)
    return None, f"unrecognised course code cell: {text!r}"


def normalize_course_type(source: Optional[str]) -> Optional[str]:
    text = _clean_cell(source).upper().replace("*", "")
    if not text:
        return None
    return TYPE_MAP.get(text, text)


def infer_component_kind(
    name: str, type_canon: Optional[str], is_elective: bool, is_audit: bool
) -> str:
    lowered = name.lower()
    if is_audit:
        return "audit"
    if type_canon == "GPC":
        return "gpc"
    if "lab" in lowered:
        return "lab"
    if type_canon == "PROJ":
        if "internship" in lowered or "industrial training" in lowered:
            return "internship"
        if "seminar" in lowered:
            return "seminar"
        if "viva" in lowered:
            return "viva"
        return "project"
    if is_elective:
        return "elective_group"
    return "theory"


def _parse_option_lines(lines: list[str], page: int) -> list[ExtractedOption]:
    options: list[ExtractedOption] = []
    for line in lines:
        text = _clean_cell(line)
        if not text:
            continue
        match = OPTION_LINE_RE.search(text)
        if match:
            label = match.group(1).upper()
            title = _clean_cell(text[match.end():])
            if title:
                options.append(
                    ExtractedOption(
                        option_label=label,
                        title=title,
                        source_page=page,
                        sort_order=len(options),
                    )
                )
        elif options and len(text) >= 3:
            # Continuation of the previous option title (wrapped cell text).
            options[-1].title = _clean_cell(f"{options[-1].title} {text}")
        # Very short unlabelled fragments (<3 chars) are dropped: they are
        # clipped glyphs from cell overlap, not syllabus content. Recorded by
        # the caller as a warning when encountered.
    return options


def _logical_label(cell_text: str) -> Optional[str]:
    norm = re.sub(r"[^a-z0-9]", "", cell_text.lower())
    if not norm:
        return None
    table = {
        "slno": "sl_no",
        "courseno": "sl_no",
        "coursecod": "code",
        "coursecodes": "code",
        "coursename": "name",
        "coursetype": "type",
        "cia": "cia",
        "cie": "cia",  # source variant: one 2024 table headers CIE instead of CIA
        "tee": "tee",
        "credits": "credits",
        "credithours": "credit_hours",
        "totalmarks": "marks",
    }
    if norm in table:
        return table[norm]
    if norm == "coursecode":
        return "code"
    if norm in ("l", "t", "p"):
        return norm
    return None  # spanners (Hours per week, Evaluation Scheme, ...) ignored


# ---------------------------------------------------------------------------
# Table parsing
# ---------------------------------------------------------------------------


@dataclass
class _RowCells:
    values: dict[str, str]  # logical column -> joined text


def _assign_row_cells(page: "pymupdf.Page", row, ranges: dict[str, tuple[float, float]]) -> dict[str, list[str]]:
    """Map physical cells of one row to logical columns via header x-ranges."""
    parts: dict[str, list[str]] = {}
    if not row.cells:
        return parts
    # Pre-compute nearest-range centres for fallback assignment.
    centres = {k: (v[0] + v[1]) / 2 for k, v in ranges.items()}
    for cell in row.cells:
        if cell is None:
            continue
        rect = pymupdf.Rect(cell)
        text = _clean_cell(page.get_text("text", clip=rect))
        if not text:
            continue
        cx = (rect.x0 + rect.x1) / 2
        target = None
        for key, (x0, x1) in ranges.items():
            if x0 - 1 <= cx <= x1 + 1:
                target = key
                break
        if target is None and centres:
            target = min(centres, key=lambda k: abs(centres[k] - cx))
        if target is None:
            continue
        parts.setdefault(target, []).append(text)
    return parts


def _build_header_ranges(page, rows, upto: int) -> dict[str, tuple[float, float]]:
    ranges: dict[str, tuple[float, float]] = {}
    for idx in range(upto):
        row = rows[idx]
        if not row.cells:
            continue
        for cell in row.cells:
            if cell is None:
                continue
            rect = pymupdf.Rect(cell)
            text = _clean_cell(page.get_text("text", clip=rect))
            label = _logical_label(text)
            if not label:
                continue
            if label in ranges:
                x0, x1 = ranges[label]
                ranges[label] = (min(x0, rect.x0), max(x1, rect.x1))
            else:
                ranges[label] = (rect.x0, rect.x1)
    return ranges


def _is_code_like(text: str) -> bool:
    code, _ = normalize_course_code(text)
    return code is not None


def _first_data_index(page, rows) -> int:
    for idx, row in enumerate(rows):
        if not row.cells:
            continue
        for cell in row.cells:
            if cell is None:
                continue
            text = _clean_cell(page.get_text("text", clip=pymupdf.Rect(cell)))
            if text and _is_code_like(text):
                return idx
    return -1


def _joined(parts: Optional[list[str]]) -> str:
    if not parts:
        return ""
    return "\n".join(parts)


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# Main extraction
# ---------------------------------------------------------------------------


def extract_curriculum(
    pdf_path: str | Path,
    *,
    year_hint: Optional[int] = None,
    repo_root: Optional[Path] = None,
) -> ExtractedCurriculum:
    """Extract the full course structure of one curriculum PDF (read-only)."""
    path = Path(pdf_path)
    if not path.is_file():
        raise ExtractionError(f"PDF not found: {path}")
    root = Path(repo_root) if repo_root else REPO_ROOT
    try:
        rel_path = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel_path = path.resolve().as_posix()

    digest = sha256_of(path)
    doc = pymupdf.open(path)  # read-only usage
    try:
        page_texts = [doc[i].get_text("text") for i in range(doc.page_count)]
        full_text = "\n".join(page_texts)

        title_match = TITLE_RE.search(full_text)
        if not title_match:
            raise ExtractionError(
                "Programme title line ('Bachelor of Technology ...') not found "
                "in PDF; cannot identify the curriculum."
            )
        programme_title = _collapse(title_match.group(0))
        years_found = YEAR_RE.findall(programme_title)
        year_detected = int(years_found[-1]) if years_found else None

        dept_match = DEPT_RE.search(full_text)
        department = _collapse(dept_match.group(0)) if dept_match else None

        # Institution from the document header only — never guessed. None
        # here surfaces as a clear import failure unless the administrator
        # supplied institution_name explicitly (upload metadata override).
        university_name: Optional[str] = None
        uni_match = UNIVERSITY_RE.search(page_texts[0]) if page_texts else None
        if uni_match:
            university_name = _collapse(uni_match.group(0)).upper()
        address = _extract_address(page_texts[0] if page_texts else "")

        fmt, marks_scheme = _detect_format(full_text)
        warnings: list[str] = []
        if year_hint is not None and year_detected is not None and year_hint != year_detected:
            warnings.append(
                f"folder year {year_hint} != title year {year_detected}; "
                "both values preserved for review"
            )

        declared_credits = _first_float(TOTAL_CREDIT_RE, full_text)
        declared_marks = _first_float(TOTAL_MARKS_RE, full_text)

        semesters, groups, components, parse_warnings = _parse_pages(doc)
        warnings.extend(parse_warnings)

        # Assign per-semester "Total hours:" raw values (legacy format) in
        # document order when the count matches the semester count.
        total_hours = TOTAL_HOURS_RE.findall(full_text)
        if total_hours and len(total_hours) == len(semesters):
            for sem, hours in zip(semesters, total_hours):
                sem.total_hours_raw = hours
        elif total_hours:
            warnings.append(
                f"found {len(total_hours)} 'Total hours' lines for "
                f"{len(semesters)} semesters; not auto-assigned"
            )

        if not semesters:
            raise ExtractionError("No semester sections with course tables found.")

        # Duplicate course codes within one curriculum would violate identity.
        seen: dict[str, int] = {}
        for sem in semesters:
            for course in sem.courses:
                if course.course_code in seen:
                    raise ExtractionError(
                        f"Duplicate course code {course.course_code!r} in one "
                        f"curriculum (semesters {seen[course.course_code]} and "
                        f"{sem.number}); refusing ambiguous import."
                    )
                seen[course.course_code] = sem.number

        # Merge inline + option-table elective groups by course code.
        merged_groups: dict[str, ExtractedElectiveGroup] = {}
        for group in groups:
            existing = merged_groups.get(group.course_code)
            if existing is None:
                merged_groups[group.course_code] = group
            else:
                have = {o.option_label for o in existing.options}
                for opt in group.options:
                    if opt.option_label not in have:
                        existing.options.append(opt)
                if len(group.options) > len(existing.options):
                    existing.options = group.options
        # Stable order: option labels A.. within group.
        for group in merged_groups.values():
            group.options.sort(key=lambda o: (o.sort_order if o.sort_order is not None else 0, o.option_label))

        components.extend(_footnote_components(page_texts))

        return ExtractedCurriculum(
            university_name=university_name,
            programme_title=programme_title,
            source_filename=path.name,
            source_path=rel_path,
            sha256=digest,
            page_count=doc.page_count,
            format=fmt,
            marks_scheme=marks_scheme,
            year_hint=year_hint,
            year_detected=year_detected,
            department_original=department,
            university_address=address,
            declared_total_credits=declared_credits,
            declared_total_marks=declared_marks,
            semesters=semesters,
            elective_groups=sorted(merged_groups.values(), key=lambda g: g.course_code),
            components=components,
            warnings=warnings,
        )
    finally:
        doc.close()


def _extract_address(page_text: str) -> Optional[str]:
    # Generic (first-page) institution-name line — any university, never a
    # specific institution literal. The following non-empty lines up to a
    # school/department heading are the printed address block.
    lines = [ln.strip() for ln in page_text.splitlines()]
    for i, line in enumerate(lines):
        if "UNIVERSITY" in line.upper():
            collected: list[str] = []
            for nxt in lines[i + 1:]:
                up = nxt.upper()
                if "SCHOOL OF ENGINEERING" in up or "DEPARTMENT OF" in up:
                    break
                if nxt:
                    collected.append(nxt)
            if collected:
                return _collapse(" ".join(collected))
            return None
    return None


def _first_float(pattern: re.Pattern, text: str) -> Optional[float]:
    m = pattern.search(text)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _detect_format(full_text: str) -> tuple[str, str]:
    has_cia = bool(re.search(r"\bCIA\b", full_text))
    has_tee = bool(re.search(r"\bTEE\b", full_text))
    if has_cia and has_tee:
        return "modern", "cia_tee"
    return "legacy", "total_only"


def _footnote_components(page_texts: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page_no, text in enumerate(page_texts, start=1):
        for line in text.splitlines():
            stripped = _clean_cell(line)
            if FOOTNOTE_RE.match(stripped):
                key = _collapse(stripped).lower()
                if key in seen:
                    continue
                seen.add(key)
                out.append({"kind": "footnote", "page": page_no, "text": stripped})
    return out


def _parse_pages(doc) -> tuple[list[ExtractedSemester], list[ExtractedElectiveGroup], list[dict[str, Any]], list[str]]:
    semesters: list[ExtractedSemester] = []
    groups: list[ExtractedElectiveGroup] = []
    components: list[dict[str, Any]] = []
    warnings: list[str] = []
    inline_scanned: set[tuple[int, str]] = set()

    for page_index in range(doc.page_count):
        page = doc[page_index]
        page_no = page_index + 1
        lines = _page_lines(page)

        # Curriculum components: induction programme (captured verbatim).
        for i, (y, text) in enumerate(lines):
            if INDUCTION_RE.search(text):
                collected = [text]
                for _y2, t2 in lines[i + 1:]:
                    if SEMESTER_RE.search(t2):
                        break
                    collected.append(t2)
                components.append(
                    {
                        "kind": "induction_program",
                        "page": page_no,
                        "text": _collapse(" ".join(collected)),
                    }
                )
                break

        headings = [
            (y, m.group(0).strip(), ROMAN_VALUES[m.group(1).upper()])
            for y, text in lines
            if (m := SEMESTER_RE.search(text))
        ]

        finder = page.find_tables()
        for table in finder.tables:
            if not table.rows:
                continue
            header_probe = _table_header_probe(page, table)
            if _is_option_table(header_probe, page, table):
                groups.extend(_parse_option_table(page, table, page_no, warnings))
                continue

            found = _nearest_semester(headings, table, page_no)
            if found is None:
                warnings.append(
                    f"page {page_no}: table with course data has no preceding "
                    "SEMESTER heading on the same page; skipped"
                )
                continue
            number, label = found
            existing = next((s for s in semesters if s.number == number), None)
            if existing is None:
                existing = ExtractedSemester(
                    number=number, label=label, source_page=page_no
                )
                semesters.append(existing)
            _parse_semester_table(page, table, page_no, existing, warnings)

        # Detect elective groups inline (legacy name cells); each course once.
        for semester in semesters:
            for course in semester.courses:
                key = (semester.number, course.course_code)
                if key in inline_scanned:
                    continue
                inline_scanned.add(key)
                if course.is_elective_group and course.raw_name_text:
                    name_lines = [
                        ln for ln in course.raw_name_text.splitlines() if _clean_cell(ln)
                    ]
                    label_text = _collapse(name_lines[0]) if name_lines else course.course_name
                    opts = _parse_option_lines(name_lines[1:], course.source_page)
                    if opts:
                        ctype = course.course_type or ""
                        kind = "PEC" if ctype == "PEC" else (
                            "OEC" if ctype == "OEC" else "OTHER"
                        )
                        groups.append(
                            ExtractedElectiveGroup(
                                course_code=course.course_code,
                                label=label_text,
                                group_kind=kind,
                                source_page=course.source_page,
                                options=opts,
                            )
                        )

    # Semester order + numbering sanity.
    semesters.sort(key=lambda s: s.number)
    numbers = [s.number for s in semesters]
    expected = list(range(1, max(numbers) + 1)) if numbers else []
    if numbers != expected:
        warnings.append(f"semester numbers found: {numbers} (expected contiguous {expected})")

    # Per-semester computed totals: GPC rows are excluded because the source
    # TOTAL rows exclude them (verified against declared totals).
    for semester in semesters:
        credits = 0.0
        marks = 0.0
        for course in semester.courses:
            if course.component_kind == "gpc":
                continue
            credits += course.credits or 0.0
            marks += course.total_marks or 0.0
        semester.computed_total_credits = round(credits, 3)
        semester.computed_total_marks = round(marks, 3)

    return semesters, groups, components, warnings


def _page_lines(page) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line.get("spans", []))
            text = _clean_cell(text)
            if text:
                out.append((line["bbox"][1], text))
    out.sort(key=lambda t: t[0])
    return out


def _table_header_probe(page, table) -> str:
    texts: list[str] = []
    for row in table.rows[:3]:
        if not row.cells:
            continue
        for cell in row.cells:
            if cell is None:
                continue
            t = _clean_cell(page.get_text("text", clip=pymupdf.Rect(cell)))
            if t:
                texts.append(t)
    return " | ".join(texts)


def _is_option_table(probe: str, page, table) -> bool:
    low = probe.lower()
    if "professional elective courses" in low or "open elective courses" in low:
        return True
    if "credithours" in re.sub(r"[^a-z0-9]", "", low):
        return True
    return False


def _nearest_semester(
    headings, table, page_no: int
) -> Optional[tuple[int, str]]:
    """Return (number, label) of the SEMESTER heading above this table."""
    y0 = table.bbox[1]
    candidates = [h for h in headings if h[0] < y0]
    if not candidates:
        return None
    _y, label, number = max(candidates, key=lambda h: h[0])
    return number, label


def _parse_semester_table(page, table, page_no: int, semester: ExtractedSemester, warnings: list[str]) -> None:
    rows = table.rows
    first_data = _first_data_index(page, rows)
    if first_data < 0:
        warnings.append(f"page {page_no}: semester table has no recognisable course rows")
        return
    ranges = _build_header_ranges(page, rows, first_data)
    if "name" not in ranges and "code" not in ranges:
        warnings.append(
            f"page {page_no}: semester table header lacks Course Code/Name "
            "columns; skipped"
        )
        return

    current: Optional[dict[str, Any]] = None

    def finish() -> None:
        nonlocal current
        if current is None:
            return
        parts = current["name_parts"]
        raw_text = "\n".join(parts)
        raw_lines = [ln for ln in raw_text.splitlines() if _clean_cell(ln)]
        first_line = _collapse(raw_lines[0]) if raw_lines else ""
        full_name = _collapse(" ".join(parts))
        name = first_line if current["elective"] else full_name
        if not name:
            warnings.append(
                f"page {page_no}: course {current['code']} has no name in source; skipped"
            )
            current = None
            return
        notes = [n for n in current["notes"] if n]
        is_elective = current["elective"]
        kind = infer_component_kind(
            name, current["type_canon"], is_elective, current["audit"]
        )
        course = ExtractedCourse(
            course_code=current["code"],
            course_name=name,
            source_page=page_no,
            source_row_index=current["row_index"],
            credits=current["credits"] or 0.0,
            lecture_hours=current["l"],
            tutorial_hours=current["t"],
            practical_hours=current["p"],
            cia_marks=current["cia"],
            tee_marks=current["tee"],
            total_marks=current["marks"],
            marks_scheme=semester_marks_scheme(current),
            course_type=current["type_canon"],
            course_type_source=current["type_source"],
            component_kind=kind,
            is_elective_group=is_elective,
            is_audit=current["audit"],
            elective_group_label=name if is_elective else None,
            sort_order=current["sort_order"],
            notes="; ".join(notes) if notes else None,
            raw_name_text=raw_text if is_elective else None,
        )
        semester.courses.append(course)
        current = None

    for idx in range(first_data, len(rows)):
        row = rows[idx]
        parts_map = _assign_row_cells(page, row, ranges)
        code_cell = _joined(parts_map.get("code"))
        name_cell = _joined(parts_map.get("name"))
        code_clean = _clean_cell(code_cell)

        if not code_clean and not name_cell:
            continue
        # TOTAL row: the label sits in the name column in every format here.
        name_first = _collapse(name_cell.splitlines()[0]).lower() if name_cell else ""
        if code_clean.startswith("#") or name_cell.lstrip().startswith("#"):
            continue  # in-table footnote row (e.g. MOOC note)
        if code_clean.lower() in ("total", "totals") or name_first in ("total", "totals"):
            finish()
            _record_total(semester, parts_map, warnings, page_no)
            continue

        code, stray = normalize_course_code(code_cell)
        if code:
            finish()
            notes: list[str] = []
            if stray:
                notes.append(stray)
            l_val, l_note = parse_number(_joined(parts_map.get("l")))
            t_val, _ = parse_number(_joined(parts_map.get("t")))
            p_val, _ = parse_number(_joined(parts_map.get("p")))
            cia_val, _ = parse_number(_joined(parts_map.get("cia")))
            tee_val, _ = parse_number(_joined(parts_map.get("tee")))
            marks_val, _ = parse_number(_joined(parts_map.get("marks")))
            credits_val, credit_note = parse_number(_joined(parts_map.get("credits")))
            if l_note:
                notes.append(l_note)
            if credit_note:
                notes.append(credit_note)
            type_source = _clean_cell(_joined(parts_map.get("type"))) or None
            type_canon = normalize_course_type(type_source)
            sl_no = _clean_cell(_joined(parts_map.get("sl_no")))
            sort_order: Optional[int] = None
            if sl_no:
                m = re.match(r"(\d+)", sl_no)
                if m:
                    sort_order = int(m.group(1))
            name_for_kind = _collapse(name_cell.splitlines()[0]) if name_cell else code
            is_audit = bool(
                type_canon == "AUC"
                or re.match(r"^(?:AUD|BAU)", code, re.IGNORECASE)
            )
            is_elective = bool(
                type_canon in ("PEC", "OEC")
                or ELECTIVE_SLOT_RE.search(name_for_kind)
            )
            current = {
                "code": code,
                "name_parts": [name_cell] if name_cell else [],
                "row_index": idx,
                "l": l_val, "t": t_val, "p": p_val,
                "cia": cia_val, "tee": tee_val, "marks": marks_val,
                "credits": credits_val,
                "type_source": type_source,
                "type_canon": type_canon,
                "sort_order": sort_order,
                "elective": is_elective,
                "audit": is_audit,
                "notes": notes,
                "marks_scheme": "cia_tee" if cia_val is not None or tee_val is not None else "total_only",
            }
            continue

        # No code: continuation of the previous row (wrapped name / option line).
        if current is not None and name_cell:
            has_numbers = any(
                _clean_cell(_joined(parts_map.get(k)))
                for k in ("l", "t", "p", "cia", "tee", "marks", "credits")
            )
            if not has_numbers:
                current["name_parts"].append(name_cell)
                continue
        warnings.append(
            f"page {page_no} semester {semester.number}: unrecognised table row "
            f"{idx} ({code_clean[:40]!r}); skipped"
        )

    finish()


def semester_marks_scheme(current: dict[str, Any]) -> str:
    return current.get("marks_scheme") or "total_only"


def _record_total(semester: ExtractedSemester, parts_map: dict[str, list[str]], warnings: list[str], page_no: int) -> None:
    def val(key: str) -> Optional[float]:
        v, _ = parse_number(_joined(parts_map.get(key)))
        return v

    semester.declared_total_credits = val("credits")
    semester.declared_total_marks = val("marks")
    semester.declared_cia_total = val("cia")
    semester.declared_tee_total = val("tee")
    for key, attr in (
        ("l", "declared_l_hours_raw"),
        ("t", "declared_t_hours_raw"),
        ("p", "declared_p_hours_raw"),
    ):
        raw = _clean_cell(_joined(parts_map.get(key)))
        if raw:
            setattr(semester, attr, raw)


def _parse_option_table(page, table, page_no: int, warnings: list[str]) -> list[ExtractedElectiveGroup]:
    rows = table.rows
    first_data = _first_data_index(page, rows)
    # Header ranges still useful (code/name/L/T/P/credits/credit_hours).
    ranges = _build_header_ranges(page, rows, first_data) if first_data > 0 else {}
    if "name" not in ranges:
        # Fall back to positional inference from a synthetic header probe.
        ranges = _infer_option_ranges(page, table)

    groups: dict[str, ExtractedElectiveGroup] = {}
    current_kind: Optional[str] = None
    current_roman: Optional[str] = None
    current_code: Optional[str] = None
    current_group: Optional[ExtractedElectiveGroup] = None
    sort_counter = 0

    for idx, row in enumerate(rows):
        if not row.cells:
            continue
        cells_text: list[str] = []
        for cell in row.cells:
            if cell is None:
                continue
            t = _clean_cell(page.get_text("text", clip=pymupdf.Rect(cell)))
            if t:
                cells_text.append(t)
        joined = " ".join(cells_text)
        if not joined:
            continue

        sec = SECTION_RE.search(joined)
        if sec and not any(OPTION_LINE_RE.search(t) for t in cells_text):
            current_kind = sec.group(1).upper()
            current_roman = sec.group(3).upper()
            current_code = None
            current_group = None
            sort_counter = 0
            continue
        if "elective courses" in joined.lower() and not any(
            OPTION_LINE_RE.search(t) for t in cells_text
        ):
            continue  # preamble row like "PROFESSIONAL ELECTIVE COURSES [PEC]"

        values = _assign_row_cells(page, row, ranges)
        title_cell = _joined(values.get("name")) or (cells_text[1] if len(cells_text) > 1 else "")
        opt_match = OPTION_LINE_RE.search(title_cell)
        if not opt_match:
            continue  # header / spacer rows

        code, _stray = normalize_course_code(_joined(values.get("code")))
        if code:
            current_code = code
            label = f"{current_kind} - {current_roman}" if current_kind and current_roman else (
                f"{current_kind} - ?" if current_kind else "ELECTIVE"
            )
            current_group = groups.get(current_code)
            if current_group is None:
                current_group = ExtractedElectiveGroup(
                    course_code=current_code,
                    label=label,
                    group_kind=current_kind or "OTHER",
                    source_page=page_no,
                )
                groups[current_code] = current_group
            elif current_group.group_kind == "OTHER" and current_kind:
                current_group.group_kind = current_kind
        if current_group is None:
            warnings.append(
                f"page {page_no}: option row {idx} before any group code; skipped"
            )
            continue

        label = opt_match.group(1).upper()
        title = _clean_cell(title_cell[opt_match.end():])
        l_val, _ = parse_number(_joined(values.get("l")))
        t_val, _ = parse_number(_joined(values.get("t")))
        p_val, _ = parse_number(_joined(values.get("p")))
        credits_val, _ = parse_number(_joined(values.get("credits")))
        credit_hours_val, _ = parse_number(_joined(values.get("credit_hours")))
        if any(v is not None for v in (l_val, t_val, p_val, credits_val, credit_hours_val)):
            # Avoid duplicate labels within a group (re-import of same table).
            if not any(o.option_label == label for o in current_group.options):
                current_group.options.append(
                    ExtractedOption(
                        option_label=label,
                        title=title,
                        source_page=page_no,
                        lecture_hours=l_val,
                        tutorial_hours=t_val,
                        practical_hours=p_val,
                        credits=credits_val,
                        credit_hours=credit_hours_val,
                        sort_order=sort_counter,
                    )
                )
                sort_counter += 1

    return list(groups.values())


def _infer_option_ranges(page, table) -> dict[str, tuple[float, float]]:
    """Fallback header mapping for option tables (by header text positions)."""
    ranges: dict[str, tuple[float, float]] = {}
    for row in table.rows[:4]:
        if not row.cells:
            continue
        for cell in row.cells:
            if cell is None:
                continue
            rect = pymupdf.Rect(cell)
            text = _clean_cell(page.get_text("text", clip=rect))
            low = re.sub(r"[^a-z0-9]", "", text.lower())
            label = None
            if low == "coursecod" or low == "coursecode":
                label = "code"
            elif low == "coursename":
                label = "name"
            elif low in ("l", "t", "p"):
                label = low
            elif low == "credits":
                label = "credits"
            elif low == "credithours":
                label = "credit_hours"
            if label:
                if label in ranges:
                    x0, x1 = ranges[label]
                    ranges[label] = (min(x0, rect.x0), max(x1, rect.x1))
                else:
                    ranges[label] = (rect.x0, rect.x1)
    return ranges
