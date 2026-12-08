"""Derive employer-lane section eligibility for skills from their verified facts (wave 20261208).

A skill row's ``allowed_sections`` was authored once and never followed the role episodes the
skill was later bound to, so selection ignored it. Before the selector enforces it, each skill
gains an employer lane's bullet/narrative sections only when (a) a role episode of that employer
binds the skill, (b) that episode is eligible for those sections, and (c) one of the skill's own
``fact_id_links`` is a verified candidate fact attributed to that employer. Shared sections
(headline, executive summary, competencies) are never widened. Nothing is synthesized: the change
only re-states where existing verified evidence already applies (INV-FACT-GRAPH-NO-AGENT-SYNTHESIS).

Idempotent. Usage (from the repository root)::

    PYTHONPATH=resume_graph_engine/src python -m apps_rg.fact_inventory.apply_skill_section_eligibility_from_facts_20261208 --dry-run
    PYTHONPATH=resume_graph_engine/src python -m apps_rg.fact_inventory.apply_skill_section_eligibility_from_facts_20261208
    PYTHONPATH=resume_graph_engine/src python -m apps_rg.fact_inventory.run_materialize_augmented_skills_graph_sqlite
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

from apps_rg.fact_inventory.apply_competencies_curation_20261208 import (
    CANDIDATE_FACT_LEDGER,
    FACT_INVENTORY,
    _edge,
    _harden_and_append_edges,
    _reseal_markers,
)
from apps_rg.fact_inventory.c03_graph_node_semantic_hardening import canonical_sha256
from apps_rg.fact_inventory.master_skills_arsenal_ledger import (
    collect_canonical_graph_issues,
    default_arsenal_ledger_path,
    validate_arsenal_ledger_shape,
)

WAVE_ID = "skill_section_eligibility_from_facts_20261208"
RECEIPT = FACT_INVENTORY.parents[3] / "artifacts/governance/skill_section_eligibility_from_facts_receipt.json"
LANE_SECTION_SUFFIXES = ("_bullets", "_narrative")
# Candidate-fact ``company`` tokens (split on "/") -> employer lane of the role-episode bundle files.
COMPANY_LANES = {
    "slalom": "slalom",
    "unify consulting": "unify",
    "ibm": "ibm",
    "ernst & young": "ey",
    "ey": "ey",
    "insurtech cloud solutions": "insurtech",
    "early career": "early_career",
    "early career - actuarial": "early_career",
}


def _fact_lanes() -> dict[str, frozenset[str]]:
    ledger = json.loads(CANDIDATE_FACT_LEDGER.read_text(encoding="utf-8"))
    out: dict[str, frozenset[str]] = {}
    for fact in ledger.get("candidate_facts") or []:
        tokens = [t.strip().lower() for t in str(fact.get("company") or "").split("/")]
        out[str(fact["candidate_fact_id"])] = frozenset(COMPANY_LANES[t] for t in tokens if t in COMPANY_LANES)
    return out


def _lane_sections_by_skill() -> dict[str, dict[str, set[str]]]:
    """skill_id -> employer lane -> lane-specific sections its binding role episodes are eligible for."""
    out: dict[str, dict[str, set[str]]] = {}
    for path in sorted(FACT_INVENTORY.glob("*_role_episode_bundles.json")):
        lane = path.name.removesuffix("_role_episode_bundles.json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        for bundle in payload.get("bundles") or []:
            sections = {
                str(s) for s in bundle.get("section_eligibility") or []
                if str(s).startswith(f"{lane}_") and str(s).endswith(LANE_SECTION_SUFFIXES)
            }
            for sid in bundle.get("graph_skill_node_ids") or []:
                out.setdefault(str(sid), {}).setdefault(lane, set()).update(sections)
    return out


def widen_allowed_sections(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    fact_lanes = _fact_lanes()
    lane_sections = _lane_sections_by_skill()
    changes: list[dict[str, Any]] = []
    for row in ledger["skill_rows"]:
        sid = str(row.get("skill_id") or "")
        allowed = list(row.get("allowed_sections") or [])
        if not allowed or sid not in lane_sections:
            continue  # an empty list already means "no row-level restriction"
        evidenced_lanes = set().union(*(fact_lanes.get(f, frozenset()) for f in row.get("fact_id_links") or []))
        added = sorted(
            sec
            for lane, sections in lane_sections[sid].items()
            if lane in evidenced_lanes
            for sec in sections
            if sec not in allowed
        )
        if not added:
            continue
        row["allowed_sections"] = [*allowed, *added]
        changes.append({"skill_id": sid, "sections_added": added})
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="Validate and report without writing.")
    args = parser.parse_args(argv)

    ledger_path = default_arsenal_ledger_path()
    raw = ledger_path.read_text(encoding="utf-8")
    ledger = json.loads(raw)
    before_sha = canonical_sha256(ledger)

    changes = widen_allowed_sections(ledger)
    edges_added = _harden_and_append_edges(
        ledger,
        [
            _edge(f"edge_skill_section_{c['skill_id']}_{sec}", "skill_allowed_in_section", c["skill_id"],
                  f"section_{sec}", f"Allowed in {sec}", "skill_projection_not_proof")
            for c in changes
            for sec in c["sections_added"]
        ],
    )
    _reseal_markers(ledger)
    validate_arsenal_ledger_shape(ledger)
    issues = collect_canonical_graph_issues(ledger)
    if issues:
        print(f"FAIL: {len(issues)} canonical graph issues", *issues[:20], sep="\n - ")
        return 1
    ledger_changed = canonical_sha256(ledger) != before_sha
    if not args.dry_run and ledger_changed:
        indent = 2 if raw.startswith("{\n  \"") else 1
        tmp = ledger_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(ledger_path)

    receipt = {
        "wave_id": WAVE_ID,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dry_run": args.dry_run,
        "status": "PASS",
        "ledger_changed": ledger_changed,
        "skills_widened": len(changes),
        "sections_added": sum(len(c["sections_added"]) for c in changes),
        "edges_added": edges_added,
        "changes": changes,
        "canonical_graph_issues": 0,
        "ledger_sha256_before": before_sha,
        "ledger_sha256_after": canonical_sha256(ledger),
    }
    if not args.dry_run:
        RECEIPT.parent.mkdir(parents=True, exist_ok=True)
        RECEIPT.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in receipt.items() if k != "changes"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
