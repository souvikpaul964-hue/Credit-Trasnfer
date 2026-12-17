"""Single authoritative grading-policy source (Phase 3 §3).

The prototype letter->point map below is UNVERIFIED: letters such as
C=5 / P=4 are documented assumptions, not confirmed university rules.
Downstream surfaces (SGPA) must therefore report an explicit unverified
state until an authorized admin establishes the institutional scale via
the ``grading_scale`` setting (validated in the settings router).

Grade *conversion* (evidence grade_point at transcription time) uses the
prototype map mechanically through this module only; SGPA *reporting*
requires an established scale. Curriculum-level ``CourseVersion.grade``
is never consulted here or anywhere in student assessment.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy.orm import Session

# Prototype (unverified) scale — the ONLY definition site in the backend.
PROTOTYPE_POINTS: dict[str, float] = {
    "O": 10, "A+": 9, "A": 8, "B+": 7, "B": 6, "C": 5, "P": 4,
    "F": 0, "F(T)": 0, "F(P)": 0, "AB": 0, "I": 0, "I(T)": 0, "I(P)": 0,
}
PROTOTYPE_FAIL_GRADES: frozenset[str] = frozenset(
    {"F", "F(T)", "F(P)", "AB", "I", "I(T)", "I(P)"}
)

SCALE_UNVERIFIED = "unverified_prototype_scale"
SCALE_ESTABLISHED = "established"


def resolve_grading_scale(db: Session) -> dict[str, Any]:
    """Effective scale + establishment state for SGPA/reporting.

    Established only when an admin-stored (non-illustrative) ``grading_scale``
    setting parses, validates, and explicitly says ``established: true``.
    Otherwise the prototype map is returned labelled unverified — callers
    surface ``computed_sgpa=None`` with ``sgpa_status="unverified_scale"``.
    """
    prototype = {
        "points": dict(PROTOTYPE_POINTS),
        "fail_grades": sorted(PROTOTYPE_FAIL_GRADES),
        "established": False,
        "status": SCALE_UNVERIFIED,
        "source": "prototype_unverified",
    }
    try:
        from app.models import Setting

        row = db.get(Setting, "grading_scale")
    except Exception:
        return prototype
    if row is None or getattr(row, "is_illustrative_default", True):
        return prototype
    try:
        parsed = json.loads(row.value_json or "{}")
    except (TypeError, ValueError):
        return prototype
    if not isinstance(parsed, dict) or parsed.get("established") is not True:
        return prototype
    points = parsed.get("points")
    fail = parsed.get("fail_grades")
    if not isinstance(points, dict) or not points:
        return prototype
    clean_points: dict[str, float] = {}
    for letter, value in points.items():
        if not isinstance(letter, str) or isinstance(value, bool):
            return prototype
        try:
            fv = float(value)
        except (TypeError, ValueError):
            return prototype
        clean_points[str(letter).strip().upper()] = fv
    clean_fail = (
        [str(g).strip().upper() for g in fail if isinstance(g, str)]
        if isinstance(fail, list)
        else sorted(PROTOTYPE_FAIL_GRADES)
    )
    return {
        "points": clean_points,
        "fail_grades": clean_fail,
        "established": True,
        "status": SCALE_ESTABLISHED,
        "source": "settings:grading_scale",
    }


def grade_point(letter_grade: Optional[str], points: Optional[dict[str, float]] = None) -> Optional[float]:
    """Letter -> grade point under the given (or prototype) scale."""
    if not letter_grade:
        return None
    return (points or PROTOTYPE_POINTS).get(str(letter_grade).strip().upper())


def pass_status_for(
    letter_grade: Optional[str],
    fail_grades: Optional[Any] = None,
) -> Optional[str]:
    """pass | fail | None under the prototype (or supplied) fail set.

    NOTE: any non-fail-set string reads as "pass" here — this helper is for
    already-validated letters only. Production transcription paths must use
    ``recorded_pass_status`` (below), which returns None for letters that
    are not in the applicable scale instead of inventing a pass.
    """
    grade = (letter_grade or "").strip()
    if not grade:
        return None
    fails = {str(g).upper() for g in fail_grades} if fail_grades is not None else PROTOTYPE_FAIL_GRADES
    return "fail" if grade.upper() in fails else "pass"


def recorded_pass_status(letter_grade: Optional[str], scale: dict[str, Any]) -> Optional[str]:
    """Pass/fail for a grade *as recorded* in an academic document.

    Established scale: fail iff listed failing, pass iff listed in points,
    otherwise None (unclassified — never invented). Unestablished scale:
    the mechanical prototype conversion applies only to prototype-known
    letters (labelled unverified upstream; SGPA/verified totals remain
    gated), and unknown recorded letters stay None.
    """
    grade = (letter_grade or "").strip().upper()
    if not grade:
        return None
    points = scale.get("points") or {}
    fails = {str(g).upper() for g in (scale.get("fail_grades") or [])}
    if grade in fails:
        return "fail"
    if grade in points:
        return "pass"
    return None


def recorded_grade_point(letter_grade: Optional[str], scale: dict[str, Any]) -> Optional[float]:
    """Point for a recorded letter under the resolved scale (None if absent).

    The resolved scale dict carries the prototype map when unestablished,
    so this is the mechanical conversion only — reporting surfaces gate on
    ``scale['established']`` before presenting any total as official.
    """
    if not letter_grade:
        return None
    return (scale.get("points") or {}).get(str(letter_grade).strip().upper())


def grade_entry_info(scale: dict[str, Any]) -> dict[str, Any]:
    """Grade-entry information safe to expose to guests/students.

    Only an *established* (authorized) scale contributes symbols (ordered
    by configured points, descending — derived from configuration, never a
    hardcoded ordering). Without one, entry is free transcription of the
    grade exactly as recorded; no symbols, points or pass criteria are
    invented.
    """
    if not scale.get("established"):
        return {
            "established": False,
            "status": scale.get("status", SCALE_UNVERIFIED),
            "symbols": [],
            "free_text_allowed": True,
            "explanation": (
                "No authorized grading scale is established. Enter each "
                "grade exactly as printed in your academic document; the "
                "entry is stored as recorded and stays unverified until "
                "an authorized scale is configured."
            ),
        }
    fails = {str(g).upper() for g in (scale.get("fail_grades") or [])}
    symbols = [
        {"symbol": sym, "is_fail": sym in fails}
        for sym, _pts in sorted(
            (scale.get("points") or {}).items(), key=lambda kv: -float(kv[1])
        )
    ]
    return {
        "established": True,
        "status": SCALE_ESTABLISHED,
        "symbols": symbols,
        "free_text_allowed": True,
        "explanation": (
            "Symbols from the institution's established grading scale. "
            "Recorded grades outside this scale are stored as recorded "
            "and remain unclassified for pass/fail."
        ),
    }


def compute_sgpa(
    graded: list[tuple[Optional[str], Optional[float]]],
    scale: dict[str, Any],
) -> dict[str, Any]:
    """SGPA over (letter, credits) pairs.

    Unestablished scale -> value None + explicit unavailable status (the
    prototype number is never presented as an official SGPA). Established
    scale but unknown letters / no credits -> unavailable with reason.
    """
    if not scale.get("established"):
        return {
            "value": None,
            "status": "unverified_scale",
            "grading_scale_status": scale.get("status", SCALE_UNVERIFIED),
            "explanation": (
                "Institutional grading scale is not established; SGPA is "
                "unavailable rather than computed from unverified assumptions."
            ),
        }
    points = scale["points"]
    total_pts = 0.0
    total_cr = 0.0
    for letter, credits in graded:
        if letter is None or credits is None or float(credits) <= 0:
            continue
        gp = points.get(str(letter).strip().upper())
        if gp is None:
            return {
                "value": None,
                "status": "unavailable_unknown_grade",
                "grading_scale_status": SCALE_ESTABLISHED,
                "explanation": f"Grade {letter!r} is not in the established scale.",
            }
        total_pts += float(gp) * float(credits)
        total_cr += float(credits)
    if total_cr <= 0:
        return {
            "value": None,
            "status": "unavailable_no_graded_credits",
            "grading_scale_status": SCALE_ESTABLISHED,
            "explanation": "No graded credit-bearing subjects.",
        }
    return {
        "value": round(total_pts / total_cr, 2),
        "status": "ok",
        "grading_scale_status": SCALE_ESTABLISHED,
    }
