"""Audited course-pair registry for the multi-course outcome analysis.

The pair list is NOT invented here. Every entry is taken from the previously
audited 2023 -> 2026 course mapping in
``COURSE_MAPPING_AUDIT_2023_2026.md`` (pass 2, 2026-11-14) and must have
BOTH a detailed 2023 syllabus document and a detailed 2026 provisional syllabus
document available in the imported syllabus tables.

Rules enforced by this registry:

- Only pairs with real source AND target syllabus evidence are analysed.
- A zero-credit audit is never mixed with credit-bearing courses; it carries
  ``credit_bearing=False`` and is reported separately.
- Cross-type equivalences are never created (a lab is never a theory).
- The withdrawn "COA lab absorbed into BTI30101" hypothesis (audit section
  3.3) is NOT present and must never be added: the target declares P=0 and the
  2026 programme has no COA lab in any semester.
- ``audited_similarity`` is the COURSE-level mapping-engine similarity from
  the audit. It is NOT an outcome-level cosine and NOT a coverage value.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

SOURCE_YEAR = 2023
TARGET_YEAR = 2026


@dataclass(frozen=True)
class CoursePair:
    """One audited source-course -> target-course pair."""

    pair_id: str
    source_code: str
    target_code: str
    kind: str
    credit_bearing: bool
    audited_similarity: Optional[float]
    audit_class: str
    audit_reference: str
    rationale: str
    scenario_name: str
    source_year: int = SOURCE_YEAR
    target_year: int = TARGET_YEAR

    def as_dict(self) -> dict:
        return {
            "pair_id": self.pair_id,
            "source_course_code": self.source_code,
            "target_course_code": self.target_code,
            "source_year": self.source_year,
            "target_year": self.target_year,
            "kind": self.kind,
            "credit_bearing": self.credit_bearing,
            "audited_similarity": self.audited_similarity,
            "audited_similarity_label": (
                "course-level mapping-engine similarity from the audited "
                "2023->2026 mapping — NOT an outcome-level cosine and NOT a "
                "coverage value"
            ),
            "audit_class": self.audit_class,
            "audit_reference": self.audit_reference,
            "rationale": self.rationale,
        }


AUDIT_DOC = "COURSE_MAPPING_AUDIT_2023_2026.md"

PAIRS: tuple[CoursePair, ...] = (
    CoursePair(
        pair_id="escd302-bes00023",
        source_code="ESCD302",
        target_code="BES00023",
        kind="theory",
        credit_bearing=True,
        audited_similarity=0.939899,
        audit_class="A",
        audit_reference=f"{AUDIT_DOC} section 4 (pair 13) and section 7.3",
        rationale=(
            "Distinctive shared DSA subject terms; identical credits (4.0) and "
            "identical weekly L/T/P (3/1/0). Class A direct pair."
        ),
        scenario_name="DSA-ESCD302-2023-to-BES00023-2026",
    ),
    CoursePair(
        pair_id="escd392-bes09024",
        source_code="ESCD392",
        target_code="BES09024",
        kind="lab",
        credit_bearing=True,
        audited_similarity=0.959996,
        audit_class="A",
        audit_reference=f"{AUDIT_DOC} section 4 (pair 14) and section 7.3",
        rationale=(
            "Laboratory counterpart of the DSA theory pair; identical credits "
            "(1.5) and identical weekly L/T/P (0/0/3). Class A direct pair."
        ),
        scenario_name="LAB-ESCD392-2023-to-BES09024-2026",
    ),
    CoursePair(
        pair_id="escd303-bes00020",
        source_code="ESCD303",
        target_code="BES00020",
        kind="theory",
        credit_bearing=True,
        audited_similarity=0.830610,
        audit_class="A (audit error E-1: currently rejected by the engine)",
        audit_reference=f"{AUDIT_DOC} section 11.1 (Python theory hypothesis)",
        rationale=(
            "Shared distinctive subject term 'python'; same course kind; "
            "identical credits (4.0) and L/T/P (3/1/0). The audit records the "
            "engine rejection 'insufficient_subject_term_overlap' as a "
            "high-confidence discovery error, so the pair is analysed here on "
            "syllabus evidence rather than on the title term."
        ),
        scenario_name="PYTHON-THEORY-ESCD303-2023-to-BES00020-2026",
    ),
    CoursePair(
        pair_id="escd393-bes09021",
        source_code="ESCD393",
        target_code="BES09021",
        kind="lab",
        credit_bearing=True,
        audited_similarity=0.873247,
        audit_class="A (audit error E-2: currently rejected by the engine)",
        audit_reference=f"{AUDIT_DOC} section 11.2 (Python lab hypothesis)",
        rationale=(
            "Laboratory counterpart of the Python theory pair; shared "
            "distinctive subject term 'python'; same course kind. The audit "
            "records the engine rejection as a high-confidence discovery "
            "error, so the pair is analysed here on syllabus evidence."
        ),
        scenario_name="PYTHON-LAB-ESCD393-2023-to-BES09021-2026",
    ),
    CoursePair(
        pair_id="pcc-csd301-bti30101",
        source_code="PCC-CSD301",
        target_code="BTI30101",
        kind="theory",
        credit_bearing=True,
        audited_similarity=0.992211,
        audit_class="A",
        audit_reference=f"{AUDIT_DOC} section 4 (pair 15) and section 7.3",
        rationale=(
            "Identical course title (ampersand only); same course kind (PCC); "
            "same semester. Direct theory pair only. The withdrawn COA lab "
            "absorption hypothesis is NOT part of this pair."
        ),
        scenario_name="COA-PCC-CSD301-2023-to-BTI30101-2026",
    ),
    CoursePair(
        pair_id="aud-3-bau00001",
        source_code="AUD-3",
        target_code="BAU00001",
        kind="audit",
        credit_bearing=False,
        audited_similarity=0.977850,
        audit_class="A / E2 (audit)",
        audit_reference=f"{AUDIT_DOC} section 4 (audit pair) and section 7.3",
        rationale=(
            "Identical audit title; both sides are zero-credit audit courses "
            "(audit category E2). Reported separately from credit-bearing "
            "courses: no transferable credit is involved."
        ),
        scenario_name="AUDIT-AUD-3-2023-to-BAU00001-2026",
    ),
)

PAIRS_BY_ID: dict[str, CoursePair] = {p.pair_id: p for p in PAIRS}
DEFAULT_PAIR_ID = "escd302-bes00023"


def get_pair(pair_id: Optional[str]) -> CoursePair:
    """Return the registered pair or raise KeyError with a usable message."""
    key = pair_id or DEFAULT_PAIR_ID
    try:
        return PAIRS_BY_ID[key]
    except KeyError as exc:
        raise KeyError(
            f"Unknown course pair id '{key}'. Known pairs: "
            f"{', '.join(sorted(PAIRS_BY_ID))}"
        ) from exc


def credit_bearing_pairs() -> list[CoursePair]:
    return [p for p in PAIRS if p.credit_bearing]


def audit_pairs() -> list[CoursePair]:
    return [p for p in PAIRS if not p.credit_bearing]
