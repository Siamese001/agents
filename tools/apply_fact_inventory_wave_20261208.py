#!/usr/bin/env python3
"""Operator CLI for the 20261208 fact-inventory graph waves (apps_rg keeps no entrypoints).

- ``curation``: engineering-organization leadership skill, fraud evidence link, bundle attachments.
- ``section-eligibility``: employer-lane ``allowed_sections`` derived from verified facts.

Both are idempotent; rebuild the SQLite projection afterwards with
``python -m apps_rg.fact_inventory.run_materialize_augmented_skills_graph_sqlite``.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
RGE_SRC = REPO_ROOT / "resume_graph_engine" / "src"
for _p in (str(REPO_ROOT), str(RGE_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from apps_rg.fact_inventory import (  # noqa: E402
    apply_competencies_curation_20261208 as curation,
    apply_skill_section_eligibility_from_facts_20261208 as section_eligibility,
)

WAVES = {"curation": curation.apply, "section-eligibility": section_eligibility.apply}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wave", choices=sorted(WAVES))
    parser.add_argument("--dry-run", action="store_true", help="Validate and report without writing.")
    args = parser.parse_args(argv)
    try:
        receipt = WAVES[args.wave](dry_run=args.dry_run)
    except ValueError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({k: v for k, v in receipt.items() if k != "changes"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
