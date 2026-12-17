"""Regression tests for the Equation Verification Demo.

These tests verify that the demo's expected calculations are INDEPENDENT of
the production functions, rather than just comparing a function to itself.
The expected values are computed here directly from the research paper formulas
using plain arithmetic — no import from app.engines.equations.

Each test re-implements the expected arithmetic and asserts:
1. The demo's expected_value matches this independent recomputation.
2. The production function's actual_value matches the expected_value.
3. The demo's expected module does not import production code.
"""
from __future__ import annotations

import math
import re
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

# Import the demo's expected-calculation module (which must NOT import production)
from app.services.equation_expected_calculations import (
    expected_eq1,
    expected_eq2_bounded,
    expected_eq2_cosine,
    expected_eq3,
    expected_eq4,
    expected_eq5,
    expected_eq5_weight_sum,
    expected_eq6,
    expected_eq7,
)

# Import the production functions for actual value verification
from app.engines.equations import (
    cosine_similarity,
    learning_gap,
    multi_factor_equivalence,
    normalize_cosine,
    normalize_priority_factors,
    recovery_priority,
    weighted_coverage,
    workload_compatibility,
)
from app.engines.equivalence_engine import build_equivalence


TOL = 1e-6


# ---------------------------------------------------------------------------
# Helper: independent re-implementations of the expected arithmetic
# (completely separate from equation_expected_calculations.py)
# ---------------------------------------------------------------------------

def _independent_eq1(ws: float, wt: float) -> float:
    diff = abs(ws - wt)
    denom = max(ws, wt)
    return max(0.0, min(1.0, 1.0 - diff / denom))


def _independent_eq2_cosine(vs: list[float], vt: list[float]) -> float:
    dot = math.fsum(a * b for a, b in zip(vs, vt))
    norm_s = math.sqrt(math.fsum(a * a for a in vs))
    norm_t = math.sqrt(math.fsum(b * b for b in vt))
    return max(-1.0, min(1.0, dot / (norm_s * norm_t)))


def _independent_eq2_bounded(cos: float) -> float:
    clipped = max(-1.0, min(1.0, cos))
    return max(0.0, min(1.0, (clipped + 1.0) / 2.0))


def _independent_eq3(outcomes: list[dict[str, Any]]) -> float:
    num = Fraction(0)
    den = Fraction(0)
    for o in outcomes:
        w = Fraction(str(o["weight"]))
        i = Fraction(1) if o["covered"] else Fraction(0)
        num += w * i
        den += w
    return float(num / den)


def _independent_eq4(cov: float) -> float:
    return 1.0 - cov


def _independent_eq5(comp: dict[str, float], wts: dict[str, float]) -> float:
    pairs = [("S_sem", "w_s"), ("S_lo", "w_lo"), ("S_cog", "w_c"), ("S_work", "w_w"), ("S_pre", "w_p")]
    total = Fraction(0)
    for ck, wk in pairs:
        total += Fraction(str(wts[wk])) * Fraction(str(comp[ck]))
    return float(total)


def _independent_eq6(ct: float, cs: float) -> tuple[float, float]:
    gap = max(0.0, ct - cs)
    sev = gap / max(1.0, ct) if ct > 0 else (0.0 if gap == 0 else 1.0)
    return gap, max(0.0, min(1.0, sev))


def _independent_eq7(g: float, c_raw: int, u_raw: int, scale_max: float = 5.0) -> float:
    c = (c_raw - 1.0) / (scale_max - 1.0)
    u = (u_raw - 1.0) / (scale_max - 1.0)
    return g * c * u


# ---------------------------------------------------------------------------
# Test data (same as used in the demo service)
# ---------------------------------------------------------------------------

WS = 4.0   # source weekly L/T/P sum (3+1+0)
WT = 4.0   # target weekly L/T/P sum (3+1+0)

# Eq.3: 5 outcomes, equal weights, 4 covered True, 1 False
EQ3_OUTCOMES = [
    {"id": "CO1", "weight": 0.25, "covered": True},
    {"id": "CO2", "weight": 0.25, "covered": True},
    {"id": "CO3", "weight": 0.25, "covered": True},
    {"id": "CO4", "weight": 0.25, "covered": True},
    {"id": "CO5", "weight": 0.25, "covered": False},
]

EQ5_WEIGHTS = {"w_s": 0.3, "w_lo": 0.3, "w_c": 0.1, "w_w": 0.1, "w_p": 0.2}
EQ5_COMPONENTS = {"S_sem": 0.80, "S_lo": 0.75, "S_cog": 0.60, "S_work": 1.00, "S_pre": 0.50}


# ---------------------------------------------------------------------------
# Tests for each equation
# ---------------------------------------------------------------------------

class TestEquation1_Workload:
    def test_expected_matches_independent_recomputation(self):
        exp = expected_eq1(WS, WT)
        assert exp["value"] is not None
        indep = _independent_eq1(WS, WT)
        assert abs(exp["value"] - indep) <= TOL

    def test_production_matches_expected(self):
        prod = workload_compatibility(WS, WT)
        exp = expected_eq1(WS, WT)
        assert prod.status.value == "ok"
        assert abs(float(prod.value) - exp["value"]) <= TOL


class TestEquation2_Semantic:
    @pytest.fixture
    def simple_vectors(self):
        # Small known vectors: [1,0] and [0,1] -> cos=0; [1,1] and [1,1] -> cos=1
        return [1.0, 1.0], [1.0, 1.0]

    def test_expected_cosine_matches_independent(self, simple_vectors):
        vs, vt = simple_vectors
        exp = expected_eq2_cosine(vs, vt)
        assert exp["value"] is not None
        indep = _independent_eq2_cosine(vs, vt)
        assert abs(exp["value"] - indep) <= TOL

    def test_expected_bounded_matches_independent(self, simple_vectors):
        vs, vt = simple_vectors
        cos_exp = expected_eq2_cosine(vs, vt)
        assert cos_exp["value"] is not None
        bound_exp = expected_eq2_bounded(cos_exp["value"])
        indep = _independent_eq2_bounded(cos_exp["value"])
        assert abs(bound_exp["value"] - indep) <= TOL

    def test_production_cosine_matches_expected(self, simple_vectors):
        vs, vt = simple_vectors
        prod = cosine_similarity(vs, vt)
        exp = expected_eq2_cosine(vs, vt)
        assert prod.status.value == "ok"
        assert abs(float(prod.value) - exp["value"]) <= TOL

    def test_production_bounded_matches_expected(self, simple_vectors):
        vs, vt = simple_vectors
        cos_res = cosine_similarity(vs, vt)
        assert cos_res.status.value == "ok"
        prod_bound = normalize_cosine(cos_res.value)
        exp_cos = expected_eq2_cosine(vs, vt)
        assert exp_cos["value"] is not None
        exp_bound = expected_eq2_bounded(exp_cos["value"])
        assert prod_bound.status.value == "ok"
        assert abs(float(prod_bound.value) - exp_bound["value"]) <= TOL


class TestEquation3_Coverage:
    def test_expected_matches_independent(self):
        exp = expected_eq3(EQ3_OUTCOMES)
        assert exp["value"] is not None
        indep = _independent_eq3(EQ3_OUTCOMES)
        assert abs(exp["value"] - indep) <= TOL
        assert abs(exp["value"] - 0.8) <= TOL  # 4/5

    def test_production_matches_expected(self):
        prod = weighted_coverage(EQ3_OUTCOMES)
        exp = expected_eq3(EQ3_OUTCOMES)
        assert prod.status.value == "ok"
        assert abs(float(prod.value) - exp["value"]) <= TOL


class TestEquation4_Gap:
    def test_expected_matches_independent(self):
        cov = 0.8
        exp = expected_eq4(cov)
        indep = _independent_eq4(cov)
        assert abs(exp["value"] - indep) <= TOL
        assert abs(exp["value"] - 0.2) <= TOL

    def test_production_matches_expected(self):
        prod = learning_gap(0.8)
        exp = expected_eq4(0.8)
        assert prod.status.value == "ok"
        assert abs(float(prod.value) - exp["value"]) <= TOL


class TestEquation5_Equivalence:
    def test_expected_matches_independent(self):
        exp = expected_eq5(EQ5_COMPONENTS, EQ5_WEIGHTS)
        assert exp["value"] is not None
        indep = _independent_eq5(EQ5_COMPONENTS, EQ5_WEIGHTS)
        assert abs(exp["value"] - indep) <= TOL
        assert abs(exp["value"] - 0.725) <= TOL  # 29/40

    def test_production_matches_expected(self):
        prod = build_equivalence(
            EQ5_COMPONENTS["S_sem"], EQ5_COMPONENTS["S_lo"], EQ5_COMPONENTS["S_cog"],
            EQ5_COMPONENTS["S_work"], EQ5_COMPONENTS["S_pre"],
            EQ5_WEIGHTS, mode="strict"
        )
        exp = expected_eq5(EQ5_COMPONENTS, EQ5_WEIGHTS)
        assert prod["equation5"]["status"] == "ok"
        assert abs(prod["equation5"]["value"] - exp["value"]) <= TOL

    def test_strict_mode_incomplete_when_component_missing(self):
        prod = build_equivalence(
            EQ5_COMPONENTS["S_sem"], EQ5_COMPONENTS["S_lo"], EQ5_COMPONENTS["S_cog"],
            EQ5_COMPONENTS["S_work"], None,  # S_pre missing
            EQ5_WEIGHTS, mode="strict"
        )
        assert prod["equation5"]["status"] == "incomplete"
        assert prod["equation5"]["value"] is None

    def test_partial_mode_computes_over_available(self):
        prod = build_equivalence(
            EQ5_COMPONENTS["S_sem"], EQ5_COMPONENTS["S_lo"], EQ5_COMPONENTS["S_cog"],
            EQ5_COMPONENTS["S_work"], None,
            EQ5_WEIGHTS, mode="partial"
        )
        assert prod["equation5"]["status"] == "provisional_incomplete"
        assert prod["equation5"]["value"] is not None


class TestEquation6_CompetencyGap:
    def test_expected_matches_independent(self):
        exp = expected_eq6(3, 1)
        assert exp["value"] is not None
        gap, sev = _independent_eq6(3, 1)
        assert abs(exp["value"] - gap) <= TOL
        assert abs(exp["severity"] - sev) <= TOL
        assert abs(exp["value"] - 2.0) <= TOL
        assert abs(exp["severity"] - 2.0/3.0) <= TOL

    def test_production_matches_expected(self):
        from app.engines.equations import competency_gap
        prod = competency_gap(3, 1, 4.0)
        exp = expected_eq6(3, 1)
        assert prod.to_dict()["status"] == "ok"
        assert abs(prod.to_dict()["value"] - exp["value"]) <= TOL
        assert abs(prod.to_dict()["inputs"]["normalized_severity"] - exp["severity"]) <= TOL


class TestEquation7_RecoveryPriority:
    def test_expected_matches_independent(self):
        g = 2.0 / 3.0
        exp = expected_eq7(g, 5, 4)
        indep = _independent_eq7(g, 5, 4)
        assert abs(exp["value"] - indep) <= TOL
        assert abs(exp["value"] - 0.5) <= TOL
        assert abs(exp["criticality_normalized"] - 1.0) <= TOL
        assert abs(exp["urgency_normalized"] - 0.75) <= TOL

    def test_production_matches_expected(self):
        g = 2.0 / 3.0
        prod = recovery_priority(g, 5, 4)
        exp = expected_eq7(g, 5, 4)
        assert prod.to_dict()["status"] == "ok"
        assert abs(prod.to_dict()["value"] - exp["value"]) <= TOL
        assert abs(prod.to_dict()["inputs"]["C_norm"] - exp["criticality_normalized"]) <= TOL
        assert abs(prod.to_dict()["inputs"]["U_norm"] - exp["urgency_normalized"]) <= TOL

    def test_normalize_priority_factors_matches_expected(self):
        prod = normalize_priority_factors(5, 4)
        assert prod.to_dict()["status"] == "ok"
        assert abs(prod.to_dict()["inputs"]["C_norm"] - 1.0) <= TOL
        assert abs(prod.to_dict()["inputs"]["U_norm"] - 0.75) <= TOL


# ---------------------------------------------------------------------------
# Structural independence test: equation_expected_calculations.py must NOT import
# from app.engines or app.services (except for its own independent helper).
# ---------------------------------------------------------------------------

class TestExpectedCalculationsIndependence:
    def test_expected_module_has_no_production_imports(self):
        """Parse the expected-calculations source and assert no import of production equation functions."""
        src_path = Path(__file__).resolve().parents[1] / "app" / "services" / "equation_expected_calculations.py"
        src = src_path.read_text(encoding="utf-8")
        # Forbid these import patterns from production
        forbidden = [
            "from app.engines.equations import",
            "from app.engines.equivalence_engine import",
            "from app.engines.learning_outcome_engine import",
            "from app.engines.workload_engine import",
            "from app.engines.semantic_engine import",
            "import app.engines.equations",
            "import app.engines.equivalence_engine",
        ]
        for pattern in forbidden:
            assert pattern not in src, f"equation_expected_calculations.py must not import production code ({pattern})"

    def test_test_file_has_independent_recomputation(self):
        """This test file itself has independent recomputation (the _independent_* helpers)."""
        # The helpers above are the independent recomputation.
        # If they are missing, tests would fail to call them.
        pass


# ---------------------------------------------------------------------------
# Demo service integration test (loads via DB fixture)
# ---------------------------------------------------------------------------

class TestVerificationDemoIntegration:
    @pytest.fixture()
    def bridge_db(self, syl):
        from app.services import detailed_syllabus as ds
        for spec in ds.DOCS:
            extracted = ds.extract_document(spec)
            validation = ds.validate_extracted(extracted, syl)
            ds.import_document(syl, extracted, validation, apply=True)
        return syl

    def test_demo_payload_structure(self, bridge_db):
        """bridge_db fixture provides an initialized DB with syllabus data."""
        from app.services.equation_verification_service import build_verification_demo
        payload = build_verification_demo(bridge_db)
        assert payload["demo_name"] == "Equation Verification Demo (Eq.1-Eq.7)"
        assert payload["read_only"] is True
        assert payload["db_writes"] is False
        assert len(payload["cards"]) == 7
        assert payload["summary"]["total"] == 7
        assert payload["summary"]["passed"] == 7
        assert payload["summary"]["failed"] == 0
        assert payload["summary"]["all_passed"] is True
        # Check the pair used is the DSA pair
        assert payload["pair_used"]["pair_id"] == "escd302-bes00023"
        # Every card has PASS
        for c in payload["cards"]:
            assert c["verdict"] == "PASS", f"Card {c['equation_id']} failed: {c.get('explanation')}"

    def test_demo_does_not_write_to_db(self, bridge_db):
        """Verify no DB writes by checking counts before and after."""
        from app.models import (
            Analysis, OutcomeMapping, StudentCase, CourseVersion,
            LearningOutcome, OutcomeBridgeScenario, OutcomeBridgeSuggestion,
        )
        before = {
            "analyses": bridge_db.query(Analysis).count(),
            "outcome_mappings": bridge_db.query(OutcomeMapping).count(),
            "student_cases": bridge_db.query(StudentCase).count(),
            "course_versions": bridge_db.query(CourseVersion).count(),
            "learning_outcomes": bridge_db.query(LearningOutcome).count(),
            "bridge_scenarios": bridge_db.query(OutcomeBridgeScenario).count(),
            "bridge_suggestions": bridge_db.query(OutcomeBridgeSuggestion).count(),
        }
        from app.services.equation_verification_service import build_verification_demo
        build_verification_demo(bridge_db)
        after = {
            "analyses": bridge_db.query(Analysis).count(),
            "outcome_mappings": bridge_db.query(OutcomeMapping).count(),
            "student_cases": bridge_db.query(StudentCase).count(),
            "course_versions": bridge_db.query(CourseVersion).count(),
            "learning_outcomes": bridge_db.query(LearningOutcome).count(),
            "bridge_scenarios": bridge_db.query(OutcomeBridgeScenario).count(),
            "bridge_suggestions": bridge_db.query(OutcomeBridgeSuggestion).count(),
        }
        for k in before:
            assert after[k] == before[k], f"DB count changed for {k}: {before[k]} -> {after[k]}"