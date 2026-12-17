"""CLI for on-demand curriculum import (never runs at startup).

Usage (from backend/):
    python -m app.curriculum_import                # import all discovered PDFs
    python -m app.curriculum_import --year 2026    # one year only
    python -m app.curriculum_import --force        # re-import (replaces rows)
"""
from __future__ import annotations

import argparse
import sys

from app.database import init_db
from app.services.curriculum_import import import_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.curriculum_import",
        description="Import curriculum PDFs into the database (idempotent).",
    )
    parser.add_argument("--year", type=int, default=None, help="only this year")
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-import even if the file sha256 was already imported",
    )
    args = parser.parse_args(argv)

    init_db()
    results = import_all(
        triggered_by="cli", force=args.force, only_year=args.year
    )
    if not results:
        print("No curriculum PDFs discovered.")
        return 1

    failed = 0
    for r in results:
        line = (
            f"[{r.status:>17}] {r.source_path} | "
            f"courses={r.courses_imported} semesters={r.semesters_imported} "
            f"options={r.options_imported}"
        )
        if r.status == "failed":
            failed += 1
            line += f" | error={r.message}"
        elif r.status == "imported":
            v = r.validation
            line += (
                f" | footer {v.get('footer_declared_credits')}/"
                f"{v.get('footer_declared_marks')} vs semesters "
                f"{v.get('semester_sum_credits')}/{v.get('semester_sum_marks')}"
            )
            if v.get("warnings"):
                line += f" | warnings={len(v['warnings'])}"
        print(line)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
