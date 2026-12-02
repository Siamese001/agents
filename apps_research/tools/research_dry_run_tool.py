"""Preflight validation CLI for live apps_research hop pipeline configuration."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from apps_research.config.hop_pipeline import REGISTRY
from apps_research.integrations.searxng_readiness import runtime_base_url


def main(argv: Sequence[str] | None = None) -> int:
    """Validate live hop pipeline stage registration and SearXNG runtime URL."""
    parser = argparse.ArgumentParser(description="Validate apps_research hop pipeline registration.")
    parser.add_argument("--json", action="store_true", help="Emit JSON readiness summary.")
    args = parser.parse_args(list(argv) if argv is not None else [])

    stages = REGISTRY.stages()
    stage_names = [s.stage_name for s in stages]
    if "research_retrieval" not in stage_names or "company_brief" not in stage_names:
        return 1

    payload = {
        "app_name": REGISTRY.app_name,
        "stages": stage_names,
        "searxng_base_url": runtime_base_url(),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
