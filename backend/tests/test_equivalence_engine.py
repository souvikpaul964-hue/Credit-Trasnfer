"""Equivalence engine: prerequisite-data three-state semantics."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engines.equivalence_engine import (  # noqa: E402
    derive_prerequisite_status,
    parse_prereq_codes,
    prerequisite_compatibility,
)


class TestPrerequisiteTrichotomy:
    def test_confirmed_none_scores_one(self):
        r = prerequisite_compatibility(
            "CS101", None, ["CS101"], target_prerequisite_status="confirmed_none"
        )
        assert r["status"] == "ok" and r["value"] == 1.0
        assert r["prerequisite_status"] == "confirmed_none"
        assert r["prerequisite_status_source"] == "explicit_field"

    def test_unknown_is_insufficient_not_perfect(self):
        r = prerequisite_compatibility(
            "CS101", None, ["CS101"], target_prerequisite_status="unknown"
        )
        assert r["status"] == "insufficient_evidence"
        assert r["value"] is None
        assert r["prerequisite_status"] == "unknown"
        assert "never treated as confirmed absence" in r["explanation"]

    def test_unknown_with_text_still_unknown_when_explicit(self):
        # Explicit status wins over text: unknown never becomes a score.
        r = prerequisite_compatibility(
            "CS101", "CS210", ["CS210"], target_prerequisite_status="unknown"
        )
        assert r["status"] == "insufficient_evidence" and r["value"] is None

    def test_listed_parsed_and_scored(self):
        r = prerequisite_compatibility(
            "CS101", "CS101, CS210", ["CS101", "CS210"], target_prerequisite_status="listed"
        )
        assert r["status"] == "ok" and r["value"] == 1.0
        assert r["prerequisite_status"] == "listed"

    def test_listed_partial_match(self):
        r = prerequisite_compatibility(
            None, "CS101,CS210", ["CS101"], target_prerequisite_status="listed"
        )
        assert r["status"] == "ok" and abs(r["value"] - 0.5) < 1e-9
        assert r["missing"] == ["CS210"]

    def test_listed_with_empty_completed_insufficient(self):
        r = prerequisite_compatibility(
            None, "CS101", [], target_prerequisite_status="listed"
        )
        assert r["status"] == "insufficient_evidence" and r["value"] is None

    def test_listed_but_unparseable_text_insufficient(self):
        r = prerequisite_compatibility(None, "", ["CS101"], target_prerequisite_status="listed")
        assert r["status"] == "insufficient_evidence"

    def test_unrecognised_status_rejected(self):
        r = prerequisite_compatibility(None, "CS101", ["CS101"], target_prerequisite_status="??")
        assert r["status"] == "insufficient_evidence"


class TestDerivePrerequisiteStatus:
    def test_none_and_empty_are_unknown(self):
        assert derive_prerequisite_status(None) == "unknown"
        assert derive_prerequisite_status("") == "unknown"
        assert derive_prerequisite_status("   ") == "unknown"

    def test_ambiguous_na_is_unknown_not_confirmed_none(self):
        for placeholder in ("N/A", "n/a", "NA", "-", "?"):
            assert derive_prerequisite_status(placeholder) == "unknown", placeholder

    def test_explicit_phrases_are_confirmed_none(self):
        for phrase in ("None", "no prerequisites", "No Prerequisites", "nil", "Not Applicable"):
            assert derive_prerequisite_status(phrase) == "confirmed_none", phrase

    def test_coded_text_is_listed(self):
        assert derive_prerequisite_status("CS101, CS210") == "listed"

    def test_legacy_path_uses_derivation(self):
        # No explicit status + empty text -> unknown (was previously 1.0!)
        r = prerequisite_compatibility(None, None, ["CS101"])
        assert r["status"] == "insufficient_evidence" and r["value"] is None
        assert r["prerequisite_status_source"] == "derived_from_text"

    def test_legacy_confirmed_none_text_scores_one(self):
        r = prerequisite_compatibility(None, "none", ["CS101"])
        assert r["status"] == "ok" and r["value"] == 1.0
        assert r["prerequisite_status_source"] == "derived_from_text"


class TestParsePrereqCodes:
    def test_separators(self):
        assert parse_prereq_codes("CS101, ma201;CS300\nCS400") == [
            "CS101",
            "MA201",
            "CS300",
            "CS400",
        ]

    def test_empty(self):
        assert parse_prereq_codes(None) == []
        assert parse_prereq_codes("") == []
