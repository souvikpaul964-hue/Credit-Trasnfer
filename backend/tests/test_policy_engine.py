"""Policy engine unit tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engines.policy_engine import evaluate_rules, similarity_gate_override_check  # noqa: E402


ESTABLISHED_SCALE = {
    "established": True,
    "points": {"O": 10, "A+": 9, "A": 8, "B+": 7, "B": 6, "C": 5, "P": 4, "F": 0},
    "fail_grades": ["F"],
}


def test_min_grade_pass_fail():
    rules = [
        {"id": 1, "rule_code": "G", "name": "min grade", "rule_type": "min_grade", "enabled": True, "mandatory": True, "config": {"min_grade": "C"}}
    ]
    ok = evaluate_rules(rules, {"source_grade": "B", "grading_scale": ESTABLISHED_SCALE})
    assert ok["overall_status"] == "eligible"
    bad = evaluate_rules(rules, {"source_grade": "F", "grading_scale": ESTABLISHED_SCALE})
    assert bad["overall_status"] == "not_eligible"
    assert bad["blocking_failures"] == ["G"]


def test_min_grade_requires_established_scale():
    # Phase 1 safety: without an established grading scale (or with only
    # the unverified prototype), min_grade must never pass/fail a case.
    rules = [
        {"id": 1, "rule_code": "G", "name": "min grade", "rule_type": "min_grade", "enabled": True, "mandatory": True, "config": {"min_grade": "C"}}
    ]
    no_scale = evaluate_rules(rules, {"source_grade": "B"})
    assert no_scale["overall_status"] == "insufficient_information"
    proto = evaluate_rules(
        rules,
        {"source_grade": "B", "grading_scale": {"established": False, "points": {"B": 6, "C": 5}}},
    )
    assert proto["overall_status"] == "insufficient_information"


def test_max_credits_review():
    rules = [
        {"id": 1, "rule_code": "M", "name": "max", "rule_type": "max_transfer_credits", "enabled": True, "mandatory": False, "config": {"max_credits": 12}}
    ]
    r = evaluate_rules(rules, {"source_credits": 20})
    assert r["overall_status"] == "requires_review"


def test_prerequisite_missing():
    rules = [
        {"id": 1, "rule_code": "P", "name": "pre", "rule_type": "prerequisite", "enabled": True, "mandatory": True, "config": {}}
    ]
    r = evaluate_rules(rules, {"source_prerequisites_text": "CS101, CS102", "student_completed_codes": ["CS101"]})
    assert r["overall_status"] == "not_eligible"
    assert "CS102" in r["results"][0]["explanation"]


def test_evidence_required():
    rules = [
        {"id": 1, "rule_code": "E", "name": "ev", "rule_type": "evidence_required", "enabled": True, "mandatory": True, "config": {}}
    ]
    assert evaluate_rules(rules, {"student_has_verified_records": False})["overall_status"] == "not_eligible"
    assert evaluate_rules(rules, {"student_has_verified_records": True})["overall_status"] == "eligible"


def test_disabled_rule_skipped():
    rules = [
        {"id": 1, "rule_code": "X", "name": "x", "rule_type": "min_grade", "enabled": False, "mandatory": True, "config": {"min_grade": "A"}}
    ]
    r = evaluate_rules(rules, {"source_grade": "F"})
    assert r["overall_status"] == "insufficient_information"


def test_high_score_never_overrides_policy():
    note = similarity_gate_override_check("not_eligible", 0.97)
    assert "cannot be 'equivalent'" in note
    assert similarity_gate_override_check("eligible", 0.97) == ""


def test_unknown_rule_type_insufficient():
    rules = [{"id": 1, "rule_code": "U", "name": "u", "rule_type": "nope", "enabled": True, "config": {}}]
    r = evaluate_rules(rules, {})
    assert r["results"][0]["status"] == "insufficient_information"
