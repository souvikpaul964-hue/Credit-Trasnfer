"""Real-data academic workflow — detailed-syllabus linkage + AI integration.

SYNTHETIC / ILLUSTRATIVE DATA ONLY. Every syllabus document, course, outcome
and student record created here is fabricated for pipeline testing. Nothing
here is real institutional evidence and nothing here constitutes an official
credit decision.

Covered invariants (see REAL_ACADEMIC_WORKFLOW_FIX_REPORT.md):

  * Semester-3 syllabus rows link INTO the analysis engines additively:
    empty CourseVersion text is filled, LearningOutcomes are materialised
    with syllabus provenance, prerequisite_status is derived only from real
    printed text — and existing content / historical analyses never change;
  * Semester 1-2 records stay structure-only: no detailed syllabus, no
    fabricated outcomes, Eq.2/Eq.3 keep their missing-evidence reasons;
  * Eq.1-Eq.7 report honest statuses (S3 pairs compute Eq.2/Eq.3; Eq.5
    strict stays INCOMPLETE with the exact missing components);
  * the syllabus-intel endpoint exposes provenance + advisory AI
    recommendations for audited pairs, and an honest reason otherwise;
  * reviewer decisions + recompute change Eq. 3 without touching Eq. 5's
    credit gate;
  * every pair stays auto_approved=False and faculty-approved credit 0.0.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SessionLocal  # noqa: E402
from app.engines.report_service import (  # noqa: E402
    case_report_payload,
    report_csv_bytes,
)
from app.models import (  # noqa: E402
    CurriculumCourse,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusModule,
    SyllabusOutcome,
)
from app.services.credit_metrics import compute_case_credit_metrics  # noqa: E402
from app.services.syllabus_linkage import (  # noqa: E402
    link_case_syllabus,
    syllabus_course_for_version,
)
from tests.test_phase3_end_to_end import Lab, _LAB_REGISTRY  # noqa: E402

_SYLLABUS_DOC_IDS: list[int] = []
_SYLLABUS_COURSE_IDS: list[int] = []


@pytest.fixture(autouse=True)
def _cleanup():
    """Drain Lab rows first, then the syllabus fixtures they reference."""
    yield
    db = SessionLocal()
    try:
        for lab in list(_LAB_REGISTRY):
            lab.cleanup(db)
        _LAB_REGISTRY.clear()
        db.flush()
        # course_versions / learning_outcomes are gone — syllabus rows are
        # now unreferenced and safe to remove (never touches live DB data:
        # this session is bound to the isolated test database).
        for cid in list(_SYLLABUS_COURSE_IDS):
            row = db.get(SyllabusCourse, cid)
            if row is not None:
                db.delete(row)
        for did in list(_SYLLABUS_DOC_IDS):
            row = db.get(SyllabusDocument, did)
            if row is not None:
                db.delete(row)
        db.commit()
    finally:
        db.close()
        _SYLLABUS_DOC_IDS.clear()
        _SYLLABUS_COURSE_IDS.clear()


# ---------------------------------------------------------------------------
# Synthetic detailed-syllabus fixtures (never written to official tables)
# ---------------------------------------------------------------------------

def _make_syllabus(
    db,
    *,
    year: int,
    authority: str,
    curriculum_version_id: int,
    code: str,
    name: str,
    outcomes: list[str],
    modules: list[tuple[str, str]],
    objectives: str | None = None,
    prereqs: str | None = None,
    textbooks: str | None = None,
    semester: int = 3,
    curriculum_course_id: int | None = None,
) -> SyllabusCourse:
    doc = SyllabusDocument(
        file_path=f"tests/synthetic_{year}_{uuid.uuid4().hex[:6]}.pdf",
        file_name=f"synthetic_{year}.pdf",
        sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        year=year,
        authority_class=authority,
        status="imported",
        curriculum_version_id=curriculum_version_id,
    )
    db.add(doc)
    db.flush()
    _SYLLABUS_DOC_IDS.append(doc.id)

    sc = SyllabusCourse(
        syllabus_document_id=doc.id,
        curriculum_version_id=curriculum_version_id,
        curriculum_course_id=curriculum_course_id,
        course_code=code,
        course_name=name,
        semester_number=semester,
        authority_class=authority,
        objectives_text=objectives,
        prerequisites_text=prereqs,
        textbooks_text=textbooks,
    )
    db.add(sc)
    db.flush()
    _SYLLABUS_COURSE_IDS.append(sc.id)

    for i, desc in enumerate(outcomes, 1):
        db.add(
            SyllabusOutcome(
                syllabus_course_id=sc.id,
                outcome_code=f"CO{i}",
                description=desc,
                bloom_level=3,
                bloom_inferred=True,
                bloom_inference_method="lexicon",
                source_page=i,
            )
        )
    for i, (title, content) in enumerate(modules, 1):
        db.add(
            SyllabusModule(
                syllabus_course_id=sc.id,
                module_index=i,
                module_type="module",
                title=title,
                hours=10,
                content=content,
                source_page=i,
            )
        )
    db.flush()
    return sc


def _build_s3_lab(env, name: str, *, target_extra: bool = True) -> tuple[Lab, dict]:
    """Registry-shaped S3 pair (ESCD302 2023 → BES00023 2026) with REAL
    detailed syllabus rows attached to both offerings by exact offering id.

    Unverified records, no grades, no evidence — the CASE-001 posture.
    """
    lab = Lab(env, name)
    src = lab.add_course(
        "source", "ESCD302", "Data Structures and Algorithms", year=2023,
        verified=False, grade=None,
    )
    tgt = lab.add_course(
        "target", "BES00023", "Data Structures and Algorithms", year=2026,
        verified=False, grade=None,
    )
    db = lab.db

    src_syllabus = _make_syllabus(
        db,
        year=2023,
        authority="university_provided",
        curriculum_version_id=src["curr_id"],
        code="ESCD302",
        name="Data Structures and Algorithms",
        curriculum_course_id=src["offering_id"],
        outcomes=[
            "Describe linear data structures including stacks, queues and linked lists.",
            "Apply sorting and searching algorithms to solve problems.",
        ],
        modules=[
            ("Linear structures", "Stacks, queues, linked lists and their operations."),
            ("Sorting", "Insertion sort, searching and algorithm analysis."),
        ],
        objectives="Understand and apply core data structures and algorithms.",
        textbooks="Core Data Structures, University Press.",
    )
    tgt_outcomes = [
        "Explain linear data structures including stacks, queues and linked lists.",
        "Apply sorting and searching algorithms to real-world problems.",
    ]
    if target_extra:
        # A target outcome with NO source counterpart (lexically disjoint —
        # no shared subject terms) → forces an unresolved mapping that only
        # a reviewer decision can resolve (Eq. 3 gate).
        tgt_outcomes.append(
            "Document laboratory safety procedures and maintain experiment records."
        )
    tgt_syllabus = _make_syllabus(
        db,
        year=2026,
        authority="ai_reconstructed_provisional_2026",
        curriculum_version_id=tgt["curr_id"],
        code="BES00023",
        name="Data Structures and Algorithms",
        curriculum_course_id=tgt["offering_id"],
        outcomes=tgt_outcomes,
        modules=[
            ("Linear structures", "Stacks, queues, linked lists and their operations."),
            ("Sorting and graphs", "Sorting, searching, graph algorithms and analysis."),
        ],
        objectives="Explain and apply data structures, sorting and graph algorithms.",
        prereqs="Programming fundamentals, basic mathematics and elementary problem solving.",
        textbooks="Algorithms Handbook, Tech Books.",
    )
    return lab, {"src": src, "tgt": tgt, "src_syllabus": src_syllabus, "tgt_syllabus": tgt_syllabus}


def _build_structure_only_lab(env, name: str) -> Lab:
    """Semester 1-2 style pair: no detailed syllabus rows exist at all."""
    lab = Lab(env, name)
    lab.add_course(
        "source", "S1C101", "Foundation Mathematics", year=2023,
        verified=False, grade=None, description=None, syllabus=None,
    )
    lab.add_course(
        "target", "S1C101", "Foundation Mathematics", year=2026,
        verified=False, grade=None, description=None, syllabus=None,
    )
    return lab


def _pair(analysis, src_code: str, tgt_code: str):
    for p in analysis.pairs:
        if p.source_code == src_code and p.target_code == tgt_code:
            return p
    return None


def _eq5(pair) -> dict:
    return json.loads(pair.equivalence_json)["equation5"]


# ---------------------------------------------------------------------------
# 1. S3 linkage — text, outcomes, provenance, idempotence, year safety
# ---------------------------------------------------------------------------

class TestSemester3SyllabusLinkage:
    def test_linkage_fills_text_outcomes_and_keeps_provenance(self, env):
        lab, fx = _build_s3_lab(env, "S3-Link", target_extra=False)
        a = lab.run()

        for entry in (fx["src"], fx["tgt"]):
            cv = entry["cv"]
            db = lab.db
            db.refresh(cv)
            assert cv.syllabus_course_id is not None, "version must link to its syllabus row"
            assert cv.syllabus_text and len(cv.syllabus_text) > 50
            assert cv.objectives_text
            if entry is fx["tgt"]:
                assert cv.prerequisites_text, "printed target prereqs must link"
            else:
                # The source syllabus prints no prerequisites section —
                # nothing is ever invented for it.
                assert cv.prerequisites_text is None
            # Materialised outcomes carry provenance back to the syllabus CO.
            assert cv.outcomes, "LearningOutcomes must be materialised for Eq. 3"
            for o in cv.outcomes:
                assert o.syllabus_outcome_id is not None
                assert o.description  # verbatim copy, never invented

        # Target prerequisite status derived ONLY from printed prerequisite text.
        assert fx["tgt"]["cv"].prerequisite_status == "listed"
        # Source syllabus prints no prerequisites → stays unknown (never
        # inferred as "confirmed none").
        assert fx["src"]["cv"].prerequisite_status == "unknown"

        # Pair equations: Eq. 2 computes from the real text; Eq. 3 stays
        # gated — the automatic match is a suggestion only and no reviewer
        # has adjudicated any row, so Eq. 3 must refuse with equation3=None.
        p = _pair(a, "ESCD302", "BES00023")
        assert p is not None
        sem = json.loads(p.semantic_json)
        assert sem["status"] == "ok" and sem["bounded_score"] > 0.5
        cov = json.loads(p.coverage_json)
        assert cov["status"] == "insufficient_evidence"
        assert cov["equation3"] is None
        pending = [
            m for m in p.outcome_mappings
            if m.coverage_status == "pending_faculty_adjudication"
            and m.covered_flag is None
        ]
        assert len(pending) == 2, "every suggested row must await adjudication"
        assert len(pending) == len(p.outcome_mappings), "no row may be silently decided"
        eq5 = _eq5(p)
        assert eq5["status"] == "incomplete" and eq5["value"] is None
        missing = eq5["inputs"]["missing_components"]
        assert "S_lo" in missing, f"unqualified Eq. 3 blocks S_lo: {missing}"
        assert "S_pre" in missing, f"unverified records block S_pre: {missing}"
        assert "S_pre" in eq5["explanation"]
        # Never auto-approved, never evidence-supported without verification.
        assert p.auto_approved is False
        assert p.pair_status != "evidence_supported"

    def test_linkage_is_idempotent_and_never_crosses_years(self, env):
        lab, fx = _build_s3_lab(env, "S3-Idem")
        # Decoy: a 2026 syllabus row carrying the SOURCE code — must never be
        # selected for the 2023 source version (no cross-year matching).
        decoy = _make_syllabus(
            lab.db,
            year=2026,
            authority="ai_reconstructed_provisional_2026",
            curriculum_version_id=fx["tgt"]["curr_id"],
            code="ESCD302",  # source code, wrong year
            name="Data Structures and Algorithms (2026 decoy)",
            outcomes=["Decoy outcome that must never be linked."],
            modules=[("Decoy", "Decoy content.")],
        )
        a1 = lab.run()
        db = lab.db
        src_cv = fx["src"]["cv"]
        db.refresh(src_cv)
        assert src_cv.syllabus_course_id == fx["src_syllabus"].id
        assert src_cv.syllabus_course_id != decoy.id
        n_outcomes = sum(len(e["cv"].outcomes) for e in (fx["src"], fx["tgt"]))
        n_text = (fx["src"]["cv"].syllabus_text, fx["tgt"]["cv"].syllabus_text)

        # Re-running an IDENTICAL analysis is idempotent (Phase 2): the
        # existing non-stale analysis with the same evidence fingerprint is
        # reused — no duplicate row — and the linkage changes nothing.
        a2 = lab.run()
        assert a2.id == a1.id, "an identical retry must reuse the existing analysis"
        db.refresh(src_cv)
        assert src_cv.syllabus_course_id == fx["src_syllabus"].id
        assert sum(len(e["cv"].outcomes) for e in (fx["src"], fx["tgt"])) == n_outcomes
        assert (fx["src"]["cv"].syllabus_text, fx["tgt"]["cv"].syllabus_text) == n_text

        # A direct second linkage call is also a no-op.
        summary = link_case_syllabus(db, lab.case)
        db.commit()
        assert summary["outcomes_materialised"] == 0
        assert summary["versions_linked"] == 0

        # The historical analysis keeps its stored equations untouched.
        db.refresh(a1)
        p1 = _pair(a1, "ESCD302", "BES00023")
        assert json.loads(p1.semantic_json)["status"] == "ok"
        assert _eq5(p1)["status"] == "incomplete"

    def test_fallback_year_code_semester_match_without_offering_id(self, env):
        lab, fx = _build_s3_lab(env, "S3-Fallback")
        src_cv = fx["src"]["cv"]
        src_cv.curriculum_offering_id = None  # force the fallback path
        lab.db.flush()
        resolved = syllabus_course_for_version(lab.db, src_cv)
        assert resolved is not None
        assert resolved.id == fx["src_syllabus"].id
        assert resolved.document.year == 2023  # never the 2026 decoy year


# ---------------------------------------------------------------------------
# 2. Semester 1-2 stay structure-only — no fabricated detail
# ---------------------------------------------------------------------------

class TestStructureOnlyRecordsStayHonest:
    def test_no_syllabus_no_text_no_outcomes_and_equations_stay_blocked(self, env):
        lab = _build_structure_only_lab(env, "S12-Structure")
        a = lab.run()

        for rec in lab.case.records:
            cv = rec.course_version
            assert cv.syllabus_course_id is None
            assert cv.syllabus_text is None, "structure-only text must never be invented"
            assert cv.objectives_text is None
            assert cv.outcomes == [], "no learning outcomes may be fabricated"

        p = a.pairs[0]
        sem = json.loads(p.semantic_json)
        assert sem["status"] == "insufficient_evidence"
        assert "text is empty" in sem["explanation"]
        cov = json.loads(p.coverage_json)
        assert cov["equation3"]["status"] == "insufficient_evidence"
        assert "No target learning outcomes" in cov["equation3"]["explanation"]
        eq5 = _eq5(p)
        assert eq5["status"] == "incomplete" and eq5["value"] is None
        assert "S_sem" in eq5["inputs"]["missing_components"]
        assert p.auto_approved is False

    def test_link_case_syllabus_reports_unlinked_without_writing(self, env):
        lab = _build_structure_only_lab(env, "S12-LinkNoop")
        summary = link_case_syllabus(lab.db, lab.case)
        lab.db.commit()
        assert summary["versions_linked"] == 0
        assert summary["texts_filled"] == 0
        assert summary["outcomes_materialised"] == 0
        assert summary["unlinked"] == len(lab.case.records)


# ---------------------------------------------------------------------------
# 3. Eq.5 confirmed-none path — score computes, credit still gated
# ---------------------------------------------------------------------------

class TestConfirmedNonePrerequisitePath:
    def test_confirmed_none_scores_pre_but_never_approves(self, env, client):
        lab = Lab(env, "S3-NoPre")
        lab.add_course(
            "source", "ESCD303", "Database Systems", year=2023,
            verified=False, grade=None,
        )
        lab.add_course(
            "target", "BES00020", "Database Systems", year=2026,
            verified=False, grade=None,
        )
        db = lab.db
        src = next(r for r in lab.case.records if r.role == "source")
        tgt = next(r for r in lab.case.records if r.role == "target")
        src_off = db.get(CurriculumCourse, src.course_version.curriculum_offering_id)
        tgt_off = db.get(CurriculumCourse, tgt.course_version.curriculum_offering_id)
        _make_syllabus(
            db,
            year=2023,
            authority="university_provided",
            curriculum_version_id=src_off.curriculum_version_id,
            code="ESCD303",
            name="Database Systems",
            curriculum_course_id=src_off.id,
            outcomes=["Design relational schemas and write SQL queries."],
            modules=[("Relational model", "ER model, relational algebra, SQL, normalisation.")],
            objectives="Design and query relational databases.",
            prereqs=None,  # printed absence of a prerequisites section
        )
        _make_syllabus(
            db,
            year=2026,
            authority="ai_reconstructed_provisional_2026",
            curriculum_version_id=tgt_off.curriculum_version_id,
            code="BES00020",
            name="Database Systems",
            curriculum_course_id=tgt_off.id,
            outcomes=["Design relational schemas and write SQL queries."],
            modules=[("Relational model", "ER model, SQL, normalisation and transactions.")],
            objectives="Design and query relational databases.",
            prereqs="None",  # explicit no-prerequisite phrasing → confirmed_none
        )
        a = lab.run()

        # Explicit review is required before Eq. 3 qualifies: adjudicate
        # every suggested row for this pair as Covered (production path).
        p0 = _pair(a, "ESCD303", "BES00020")
        assert p0 is not None
        for m in list(p0.outcome_mappings):
            r = client.post(
                f"/api/analysis/mappings/{m.id}/resolve",
                json={"covered": True, "reviewer_notes": "explicit reviewer decision (test)"},
            )
            assert r.status_code == 200, r.text
        db.expire_all()

        tgt_cv = tgt.course_version
        db.refresh(tgt_cv)
        assert tgt_cv.prerequisite_status == "confirmed_none"
        p = _pair(a, "ESCD303", "BES00020")
        assert p is not None
        eq5 = _eq5(p)
        comps = eq5["inputs"]["components"]
        assert comps["S_pre"] == 1.0, "confirmed_none has nothing to satisfy"
        # All five components present → the score computes…
        assert eq5["status"] == "ok" and eq5["value"] is not None
        # …but an UNVERIFIED source can never become an equivalence or credit.
        assert p.auto_approved is False
        assert p.pair_status != "evidence_supported"
        metrics = compute_case_credit_metrics(db, lab.case.id)["metrics"]
        assert metrics["faculty_approved_transferable_credits"]["value"] == 0.0


# ---------------------------------------------------------------------------
# 4. Syllabus-intel endpoint — provenance + advisory AI recommendations
# ---------------------------------------------------------------------------

class TestSyllabusIntelEndpoint:
    def test_linked_registry_pair_returns_content_and_ai_recommendations(
        self, env, client
    ):
        lab, fx = _build_s3_lab(env, "S3-Intel")
        a = lab.run()
        p = _pair(a, "ESCD302", "BES00023")
        assert p is not None

        r = client.get(f"/api/analysis/pairs/{p.id}/syllabus-intel")
        assert r.status_code == 200
        body = r.json()

        # Scope: same pair, same analysis, same case.
        assert body["pair_id"] == p.id
        assert body["analysis_id"] == a.id
        assert body["case_id"] == lab.case.id
        assert body["auto_approved"] is False
        assert body["requires_faculty_review"] is True

        # Source side: official 2023 document with real content.
        src = body["source"]
        assert src["linked"] is True
        assert src["syllabus"]["authority_class"] == "university_provided"
        assert src["syllabus"]["provisional"] is False
        assert src["syllabus"]["document_year"] == 2023
        assert src["syllabus"]["outcomes"], "CO list must come from the syllabus"
        assert src["syllabus"]["module_count"] >= 1

        # Target side: clearly marked PROVISIONAL.
        tgt = body["target"]
        assert tgt["linked"] is True
        assert tgt["syllabus"]["provisional"] is True
        assert tgt["syllabus"]["document_year"] == 2026
        assert body["provisional_warning"].lower().startswith("the 2026")

        # AI recommendations: advisory only, one row per target outcome.
        ai = body["ai_recommendations"]
        assert ai["available"] is True
        assert ai["pair_id"] == "escd302-bes00023"
        recs = ai["recommendations"]
        assert len(recs) == len(tgt["syllabus"]["outcomes"])
        assert ai["summary"]["total_target_outcomes"] == len(recs)
        assert set(ai["summary"]["by_recommendation"]) <= {
            "LIKELY_COVERED", "POSSIBLE_GAP", "UNCERTAIN",
        }
        for row in recs:
            assert row["target_outcome_code"]
            assert row["recommendation"] in {
                "LIKELY_COVERED", "POSSIBLE_GAP", "UNCERTAIN",
            }
            assert row["disclaimer"], "every advisory row carries its disclaimer"
        assert "never approve credit" in body["note"]

    def test_unlinked_pair_reports_unavailable_reason(self, env, client):
        lab = _build_structure_only_lab(env, "S12-Intel")
        a = lab.run()
        p = a.pairs[0]
        r = client.get(f"/api/analysis/pairs/{p.id}/syllabus-intel")
        assert r.status_code == 200
        body = r.json()
        assert body["source"]["linked"] is False
        assert "structure-only" in body["source"]["reason"]
        assert body["target"]["linked"] is False
        assert body["ai_recommendations"]["available"] is False
        assert "unavailable" in body["ai_recommendations"]["reason"].lower()

    def test_unknown_pair_id_is_404(self, client):
        r = client.get("/api/analysis/pairs/99999999/syllabus-intel")
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# 5. Reviewer decisions + recompute — Eq. 3 moves, Eq. 5 gate stays
# ---------------------------------------------------------------------------

class TestReviewerFlowOnLinkedOutcomes:
    def test_unresolved_mapping_blocks_eq3_until_reviewer_resolves(self, env, client):
        """Structure-only SOURCE (no outcomes) + syllabus-linked TARGET:
        every target CO is unresolved → Eq. 3 refuses until a reviewer
        decides; the decisions then qualify Eq. 3 without ever touching
        Eq. 5's missing-evidence gate."""
        lab = Lab(env, "S12-S3-Reviewer")
        lab.add_course(
            "source", "HSMCD201", "Cloud Platforms", year=2023,
            verified=False, grade=None, description=None, syllabus=None,
        )
        tgt = lab.add_course(
            "target", "BHS07008", "Cloud Platforms", year=2026,
            verified=False, grade=None,
        )
        tgt_off = lab.db.get(CurriculumCourse, tgt["offering_id"])
        _make_syllabus(
            lab.db,
            year=2026,
            authority="ai_reconstructed_provisional_2026",
            curriculum_version_id=tgt_off.curriculum_version_id,
            code="BHS07008",
            name="Cloud Platforms",
            curriculum_course_id=tgt_off.id,
            outcomes=[
                "Provision virtual machines on a cloud platform.",
                "Monitor cloud resources and autoscale workloads.",
            ],
            modules=[
                ("Virtual machines", "Provisioning, images and storage."),
                ("Scaling", "Monitoring, alerts and autoscaling."),
            ],
            objectives="Provision, monitor and scale cloud platforms.",
            prereqs="None",
        )
        a = lab.run()
        p = _pair(a, "HSMCD201", "BHS07008")
        assert p is not None

        # Source has no outcomes → no comparable evidence → Eq. 3 refuses
        # with equation3=None and the unresolved ids at the top level.
        cov = json.loads(p.coverage_json)
        assert cov["status"] == "insufficient_evidence"
        assert cov["equation3"] is None
        assert len(cov.get("unresolved_outcome_ids") or []) == 2
        unresolved = [m for m in p.outcome_mappings if m.covered_flag is None]
        assert len(unresolved) == 2, "both target COs must be unresolved"

        # Reviewer decides (Not covered) — no source evidence exists.
        for m in unresolved:
            resp = client.post(
                f"/api/analysis/mappings/{m.id}/resolve",
                json={"covered": False, "reviewer_notes": "no source evidence"},
            )
            assert resp.status_code == 200
            assert resp.json()["coverage_status"] == "reviewer_not_covered"

        # Recompute — Eq. 3 now qualifies from the resolved decisions.
        re = client.post(f"/api/analysis/{a.id}/recompute-coverage")
        assert re.status_code == 200
        lab.db.refresh(p)
        cov2 = json.loads(p.coverage_json)
        assert cov2["equation3"]["status"] == "ok"
        assert cov2["equation3"]["value"] == 0.0  # nothing covered — a real 0

        # Eq. 5 re-ran after review but stays INCOMPLETE on the components
        # the evidence cannot supply (structure-only source has no text).
        eq5 = _eq5(p)
        assert eq5["status"] == "incomplete"
        assert "S_sem" in eq5["inputs"]["missing_components"]
        assert "S_sem" in eq5["explanation"]
        assert p.auto_approved is False

        # Report mirrors the per-pair equation state for THIS analysis.
        payload = case_report_payload(lab.db, lab.case, analysis_id=a.id)
        match = next(m for m in payload["course_matches"] if m["pair_id"] == p.id)
        assert match["eq2"]["status"] == "insufficient_evidence"
        assert match["eq3"]["status"] == "ok"
        assert match["eq5"]["status"] == "incomplete"
        assert match["auto_approved"] is False
        assert report_csv_bytes(payload)


# ---------------------------------------------------------------------------
# 6. Report sections — comparison, S3 analysis, student learning gaps
# ---------------------------------------------------------------------------

class TestReportSectionsForRealData:
    def test_report_carries_comparison_syllabus_and_gap_sections(self, env, client):
        lab, fx = _build_s3_lab(env, "S3-Report")
        a = lab.run()
        r = client.get(
            f"/api/reports/case/{lab.case.id}?analysis_id={a.id}"
        )
        assert r.status_code == 200
        body = r.json()

        # Scope keeps ONE case + ONE analysis.
        assert body["scope"]["case_id"] == lab.case.id
        assert body["scope"]["analysis_id"] == a.id

        # Curriculum comparison (Semester 1–3 structure, both curricula).
        cc = body["curriculum_comparison"]
        assert cc["available"] is True
        assert "totals" in cc and "credits_delta" in cc["totals"]

        # S3 detailed outcome analysis: linked counts + honest notes.
        soa = body["syllabus_outcome_analysis"]
        assert soa["linked_source_count"] == 1
        assert soa["linked_target_count"] == 1
        assert "structure-only" in soa["note"]
        # Dynamic provenance: generated from stored authority counts, not a
        # hardcoded year sentence (2 linked courses here are provisional).
        assert "provisional/reconstructed" in soa["provisional_warning"]
        assert "not university verified" in soa["provisional_warning"]
        linked_tgt = [c for c in soa["target_courses"] if c["linked"]]
        assert linked_tgt[0]["provisional"] is True
        # Every structure-only record reports the honest reason (none in
        # this lab — all records are linked S3 rows).
        for c in soa["source_courses"] + soa["target_courses"]:
            if not c["linked"]:
                assert "structure-only" in c["reason"]

        # Student learning gaps — advisory, faculty approval required.
        gaps = body["student_learning_gaps"]
        assert gaps["available"] is True
        assert gaps["faculty_approval_required"] is True
        assert gaps["auto_approved"] is False
        assert "summary" in gaps

        # Equations + per-pair rows for THIS analysis only.
        eq = {e["equation"]: e for e in body["equations"]}
        assert len(eq) == 7
        assert body["course_matches"]

        # CSV export carries the new sections.
        csv_r = client.get(
            f"/api/reports/case/{lab.case.id}/csv?analysis_id={a.id}"
        )
        assert csv_r.status_code == 200
        text = csv_r.content.decode("utf-8")
        assert "curriculum_comparison" in text
        assert "syllabus_outcome_analysis" in text
        assert "student_learning_gaps" in text
        assert "faculty_approval_required" in text
