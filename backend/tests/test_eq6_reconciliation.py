"""Eq.6 demonstration-record reconciliation regression tests.

Runs against the isolated temp database through the real API endpoints
(production workflow, authentic curriculum structure built by ``Lab``):

* duplicate requirement rows are PRESERVED (never silently deleted) and each
  row yields its own correctly-computed Eq. 6 gap — recompute is idempotent;
* multiple assessment selection rule: latest VALIDATED assessment wins —
  newest ``assessment_date`` first, undated rows sort first so a later
  insert with no date cannot beat a dated row (documents why an undated
  trailing row can dominate when every row is undated);
* evidence status: ``pending`` / ``insufficient`` assessments NEVER
  demonstrate proficiency (demonstrated stays None → unassessed, priority
  blocked — not zero), while a later ``sufficient`` assessment does;
* no credit approval and no official competence validation ever occur from
  the gaps workflow (auto_approved stays False, faculty-approved credits
  stay 0.0, computed gap validation_status is never ``validated``).

Eq. 6 / Eq. 7 formulas and evidence gates are not modified by these tests.
"""
from __future__ import annotations

from app.models import Competency
from tests.test_phase3_end_to_end import Lab

COS = [
    "Describe stack and queue operations.",
    "Implement linked list traversal.",
    "Analyse binary tree traversal costs.",
    "Construct hash table collision strategies.",
    "Evaluate sorting algorithm complexity.",
]


def _setup(env, tag):
    """One isolated source/target DSA pair + analysis (production workflow)."""
    lab = Lab(env, tag)
    lab.add_course(
        "source", "DSA101", "Data Structures & Algorithms", year=2023,
        verified=True, grade="A",
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting",
        outcomes=list(COS), prereq_status="confirmed_none",
    )
    lab.add_course(
        "target", "DSA101", "Data Structures & Algorithms", year=2026,
        description="Data structures and algorithms.",
        syllabus="stacks queues lists trees hashing sorting",
        outcomes=list(COS), prereq_status="confirmed_none",
    )
    analysis = lab.run()
    return lab, analysis


def _competency(env):
    comp = env["db"].query(Competency).order_by(Competency.id).first()
    assert comp is not None, "seed must provide at least one competency"
    return comp


def _target_cv(lab):
    return lab.courses["target:DSA101:2026"]["cv"]


def _post_req(client, comp_id, cv_id, level=3, crit=5, urg=4):
    r = client.post(
        "/api/competencies/requirements",
        json={
            "competency_id": comp_id,
            "course_version_id": cv_id,
            "required_level": level,
            "criticality": crit,
            "urgency": urg,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _post_asm(client, case_id, comp_id, demo, outcome, date=None):
    r = client.post(
        "/api/competencies/assessments",
        json={
            "case_id": case_id,
            "competency_id": comp_id,
            "assessment_type": "theoretical",
            "demonstrated_proficiency": demo,
            "validation_outcome": outcome,
            "assessment_date": date,
            "reviewer": "pytest — TEST ONLY (not institution-verified)",
            "evidence_notes": "TEST ONLY — simulated assessment input.",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def _compute(client, case_id, analysis_id):
    r = client.post(
        "/api/competencies/gaps/compute",
        json={"case_id": case_id, "analysis_id": analysis_id},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _gaps(client, case_id, analysis_id):
    r = client.get(
        "/api/competencies/gaps",
        params={"case_id": case_id, "analysis_id": analysis_id},
    )
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Duplicate requirements
# ---------------------------------------------------------------------------

def test_duplicate_requirement_rejected_and_single_gap_row(client, env):
    """Identical logical requirements (same competency + target course +
    outcome) are rejected with 409; ONE Eq.6 gap row per logical identity;
    legacy duplicate rows are never deleted by recompute but never multiply
    gap rows either; recompute is idempotent. Eq.6/Eq.7 math and pending
    validation are unchanged."""
    lab, a = _setup(env, "EQ6-DupReq")
    comp = _competency(env)
    cv = _target_cv(lab)

    r1 = _post_req(client, comp.id, cv.id)   # level 3, criticality 5, urgency 4
    dup = client.post(
        "/api/competencies/requirements",
        json={
            "competency_id": comp.id,
            "course_version_id": cv.id,
            "required_level": 3.0,
            "criticality": 5,
            "urgency": 4,
        },
    )
    assert dup.status_code == 409, dup.text
    assert str(r1["id"]) in dup.json()["detail"]

    _post_asm(client, lab.case.id, comp.id, 1.0, "sufficient")
    gaps = _compute(client, lab.case.id, a.id)

    # ONE gap row for the single logical requirement — duplicates never
    # surface as extra Eq.6 rows.
    assert len(gaps) == 1, gaps
    g = gaps[0]
    assert g["requirement_id"] == r1["id"]
    assert g["required_level"] == 3.0
    assert g["demonstrated_level"] == 1.0
    assert g["raw_gap"] == 2.0            # max(0, 3 - 1)
    assert g["gap_status"] == "assessed_gap"
    assert g["criticality"] == 5 and g["urgency"] == 4
    # Eq. 7 actual normalization: severity 2/max(1,3)=0.666667,
    # C_norm=(5-1)/4=1, U_norm=(4-1)/4=0.75 -> 0.5
    assert g["normalized_severity"] == 0.666667
    assert g["priority_score"] == 0.5
    assert g["validation_status"] == "pending"   # never auto-validated

    reqs = client.get(
        "/api/competencies/requirements",
        params={"course_version_id": cv.id},
    ).json()
    assert len(reqs) == 1, reqs

    # Legacy duplicates (inserted outside the API) are preserved, but a
    # recompute still yields exactly ONE gap row per logical identity.
    from app.models import CompetencyRequirement

    db = env["db"]
    db.add(
        CompetencyRequirement(
            course_version_id=cv.id,
            competency_id=comp.id,
            required_level=3.0,
            criticality=5,
            urgency=4,
        )
    )
    db.commit()
    gaps2 = _compute(client, lab.case.id, a.id)
    assert len(gaps2) == 1
    assert gaps2[0]["requirement_id"] == r1["id"]
    assert gaps2[0]["raw_gap"] == 2.0
    assert gaps2[0]["normalized_severity"] == 0.666667
    assert gaps2[0]["priority_score"] == 0.5
    assert gaps2[0]["validation_status"] == "pending"
    stored = client.get(
        "/api/competencies/requirements",
        params={"course_version_id": cv.id},
    ).json()
    assert len(stored) == 2   # legacy row preserved, not silently deleted

    # Idempotent: a further recompute changes nothing.
    gaps3 = _compute(client, lab.case.id, a.id)
    assert len(gaps3) == 1
    assert gaps3[0]["raw_gap"] == 2.0


# ---------------------------------------------------------------------------
# Multiple assessments — selection rule
# ---------------------------------------------------------------------------

def test_undated_assessments_last_inserted_wins(client, env):
    """All rows undated: stable order keeps insert order, so the LAST
    validated row dominates (the CASE-001 #1/#2/#3 shape)."""
    lab, a = _setup(env, "EQ6-Undated")
    comp = _competency(env)
    _post_req(client, comp.id, _target_cv(lab).id)

    _post_asm(client, lab.case.id, comp.id, 1.0, "sufficient")
    _post_asm(client, lab.case.id, comp.id, 1.0, "sufficient")
    _post_asm(client, lab.case.id, comp.id, 0.0, "sufficient")   # trailing row

    gaps = _compute(client, lab.case.id, a.id)
    assert len(gaps) == 1
    g = gaps[0]
    assert g["demonstrated_level"] == 0.0     # last inserted undated row wins
    assert g["raw_gap"] == 3.0                # max(0, 3 - 0)
    assert g["gap_status"] == "assessed_gap"


def test_newer_assessment_date_beats_insert_order(client, env):
    """A dated row wins over an undated row inserted after it; among dated
    rows the newest date wins."""
    lab, a = _setup(env, "EQ6-Dated")
    comp = _competency(env)
    _post_req(client, comp.id, _target_cv(lab).id)

    _post_asm(client, lab.case.id, comp.id, 1.0, "sufficient", date="2026-01-01")
    _post_asm(client, lab.case.id, comp.id, 2.0, "sufficient", date="2026-06-01")
    _post_asm(client, lab.case.id, comp.id, 0.0, "sufficient", date=None)  # last

    gaps = _compute(client, lab.case.id, a.id)
    assert len(gaps) == 1
    g = gaps[0]
    assert g["demonstrated_level"] == 2.0     # newest dated row, not the trailing insert
    assert g["raw_gap"] == 1.0                # max(0, 3 - 2)


# ---------------------------------------------------------------------------
# Evidence status
# ---------------------------------------------------------------------------

def test_evidence_status_gate_pending_insufficient_never_demonstrate(client, env):
    """pending / insufficient assessments never demonstrate (no evidence
    bypass): gap stays unassessed with priority blocked (None, not 0).
    A later sufficient assessment legitimately demonstrates via the
    assessment-update path, which still never auto-validates an open gap."""
    lab, a = _setup(env, "EQ6-Evidence")
    comp = _competency(env)
    _post_req(client, comp.id, _target_cv(lab).id)

    _post_asm(client, lab.case.id, comp.id, 1.0, "pending")
    _post_asm(client, lab.case.id, comp.id, 4.0, "insufficient")

    gaps = _compute(client, lab.case.id, a.id)
    assert len(gaps) == 1
    g = gaps[0]
    assert g["demonstrated_level"] is None
    assert g["gap_status"] == "unassessed"
    assert g["raw_gap"] is None
    assert g["priority_score"] is None        # blocked — never fabricated 0
    assert g["validation_status"] == "pending"

    # Evidence gate opens only for outcome=sufficient.
    _post_asm(client, lab.case.id, comp.id, 1.0, "sufficient")
    gaps2 = _gaps(client, lab.case.id, a.id)
    g2 = next(x for x in gaps2 if x["competency_id"] == comp.id)
    assert g2["demonstrated_level"] == 1.0
    assert g2["raw_gap"] == 2.0
    assert g2["gap_status"] == "assessed_gap"
    assert g2["validation_status"] == "still_gap"   # open gap → not "validated"


# ---------------------------------------------------------------------------
# No credit approval / no official competence validation
# ---------------------------------------------------------------------------

def test_gaps_workflow_never_approves_credit_or_validates_competence(client, env):
    lab, a = _setup(env, "EQ6-NoApproval")
    comp = _competency(env)
    _post_req(client, comp.id, _target_cv(lab).id)
    _post_asm(client, lab.case.id, comp.id, 1.0, "sufficient")
    _compute(client, lab.case.id, a.id)

    gaps = _gaps(client, lab.case.id, a.id)
    assert gaps and all(g["validation_status"] != "validated" for g in gaps)

    detail = client.get(f"/api/analysis/{a.id}/detail").json()
    assert detail["pairs"], detail
    assert all(p["auto_approved"] is False for p in detail["pairs"])

    metrics = lab.metrics()
    approved = metrics["metrics"]["faculty_approved_transferable_credits"]
    assert approved["value"] == 0.0
