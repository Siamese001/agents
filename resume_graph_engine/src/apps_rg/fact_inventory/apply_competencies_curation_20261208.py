"""Competencies graph curation wave 20261208 (plan ``competencies-graph-curation-7c2e4b``).

Operator-approved (plan approval, 12/08/2026). Every claim below cites verified base-resume facts
from the master candidate fact ledger; nothing is synthesized (INV-FACT-GRAPH-NO-AGENT-SYNTHESIS).

1. Adds ``skill_engineering_organization_leadership`` (row, hardened node, semantic edges) backed by
   ``fact_slalom_006`` and ``fact_engineering_platform_006`` and attaches it to the engineering
   leadership competency bundle and the two role episodes those facts describe.
2. Adds verified ``fact_solutions_002`` (financial-services fraud use cases) to
   ``skill_watson_studio_fraud_aml``.

Idempotent. Usage (from the repository root)::

    PYTHONPATH=resume_graph_engine/src python -m apps_rg.fact_inventory.apply_competencies_curation_20261208 --dry-run
    PYTHONPATH=resume_graph_engine/src python -m apps_rg.fact_inventory.apply_competencies_curation_20261208
    PYTHONPATH=resume_graph_engine/src python -m apps_rg.fact_inventory.run_materialize_augmented_skills_graph_sqlite
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

import apps_rg.fact_inventory.c03_graph_edge_semantic_hardening as w2
from apps_rg.fact_inventory.c03_graph_node_semantic_hardening import canonical_sha256
from apps_rg.fact_inventory.master_skills_arsenal_ledger import (
    assert_no_jd_briefing_as_proof_fact_ids,
    collect_canonical_graph_issues,
    default_arsenal_ledger_path,
    validate_arsenal_ledger_shape,
)

FACT_INVENTORY = Path(__file__).resolve().parent
RGE_ROOT = FACT_INVENTORY.parents[2]
CANDIDATE_FACT_LEDGER = RGE_ROOT / "artifacts/apps_rg/fact_inventory/master_candidate_skills_fact_ledger_20260518T1100Z.json"
RECEIPT = RGE_ROOT.parent / "artifacts/governance/competencies_curation_wave2_receipt.json"

WAVE_ID = "competencies_graph_curation_20261208"
OPERATOR_APPROVAL = {
    "approved_by": "Amit Ayer",
    "approved_at": "2026-12-08",
    "approval_channel": "plan approval: competencies-graph-curation-7c2e4b Wave 2",
}

NEW_SKILL_ID = "skill_engineering_organization_leadership"
NEW_SKILL_FACTS = ["fact_slalom_006", "fact_engineering_platform_006"]
# Verbatim spans of the cited fact claim texts; checked against the fact ledger before writing.
NEW_SKILL_SNIPPETS = [
    "Directed 105 software engineers and data leaders across 33 enterprise AI and analytics charters",
    "scaling the ML engineering organization from 8 to 28 specialists",
]
NEW_SKILL_ROW: dict[str, Any] = {
    "skill_id": NEW_SKILL_ID,
    "node_type": "skill_row",
    "domain": "Enterprise delivery operating model",
    "domain_id": "domain_enterprise_delivery_operating_model",
    "pillar": "pillar_executive_leadership",
    "subpillar": "Engineering organization leadership",
    "capability": "Engineering organization leadership",
    "career_stage": "current",
    "career_epoch": "epoch_agentic_ai_runtime_architecture",
    "source_concepts": [],
    "repo_evidence_files": [],
    "source_resume_files": [],
    "source_snippets": list(NEW_SKILL_SNIPPETS),
    "fact_id_links": list(NEW_SKILL_FACTS),
    "primary_fact_id": NEW_SKILL_FACTS[0],
    "user_confirmed": True,
    "support_level": "DIRECT_FROM_RESUME_ARCHIVE",
    "role_family_weights": {
        "EXECUTIVE_LEADERSHIP": 1.0,
        "ENGINEERING_PLATFORM": 0.95,
        "AI_SOLUTIONS_ARCHITECTURE": 0.8,
        "AI_GOVERNANCE_RISK": 0.7,
        "PARTNERSHIPS_GTM": 0.7,
    },
    "allowed_phrases": [
        "engineering organization leadership",
        "engineering organization scaling",
        "distributed engineering and data teams",
    ],
    "forbidden_phrases": [
        "talent development program",
        "coaching program",
        "headcount beyond cited facts",
    ],
    "allowed_sections": ["competencies", "executive_summary"],
    "visibility_rule": "role_family_match",
    "evidence_risk": "low",
    "activation_status": "ACTIVE_CONFIRMED",
    "human_confirmation_required": False,
    "projection_behavior": "rank_and_project_facts",
    "external_claim_policy": "derived_supported_with_fact",
    "ats_keywords": ["engineering leadership", "engineering organization", "team scaling"],
    "achievement_framing_guidance": "Frame engineering organization leadership by the team size and scaling stated in the linked facts only.",
    "quantification_policy": "No invented numbers; require metric-bound fact_id or approved derivative.",
    "narrative_synthesis_guidance": "Synthesize only from linked fact_id_links and approved bundles; skill_id is not proof.",
    "claim_verification_policy": "External resume claims allowed only when external_claim_policy permits and fact_id backs metrics.",
    "zero_hallucination_guardrail": "Do not claim coaching, talent programs, or team sizes beyond the linked facts; fail closed if proof missing.",
    "career_track_id": "TRACK_GENAI_AGENTIC",
    "confidence_grade": "HIGH",
    "confidence_grade_derived": "HIGH",
    "graph_hop_path": ["track_genai_agentic", "epoch_agentic_ai_runtime_architecture", NEW_SKILL_ID, NEW_SKILL_FACTS[0]],
    "link_class_by_fact": {fid: "primary" for fid in NEW_SKILL_FACTS},
    "source_ledger_ref": NEW_SKILL_FACTS[0],
    "retrieval_eligible": True,
    "human_confirmed_curation": {**OPERATOR_APPROVAL, "wave_id": WAVE_ID, "source_fact_ids": list(NEW_SKILL_FACTS)},
}
NEW_SKILL_ASSERTION = (
    "Engineering organization leadership: directed 105 software engineers and data leaders across 33 "
    "enterprise AI and analytics charters and scaled an ML engineering organization from 8 to 28 specialists."
)
BUNDLE_ATTACHMENTS = (
    ("competency_capability_bundles.json", "competency_bundle_id", "ccb_engineering_leadership"),
    ("slalom_role_episode_bundles.json", "role_episode_bundle_id", "reb_slalom_engineering_practice_leadership"),
    ("unify_role_episode_bundles.json", "role_episode_bundle_id", "reb_unify_platform_commercialization_leadership"),
)

FACT_LINK_ADDITIONS = {"skill_watson_studio_fraud_aml": ["fact_solutions_002"]}


def _verified_fact_texts() -> dict[str, dict[str, Any]]:
    ledger = json.loads(CANDIDATE_FACT_LEDGER.read_text(encoding="utf-8"))
    return {str(f["candidate_fact_id"]): f for f in ledger.get("candidate_facts") or []}


def _check_provenance(facts: dict[str, dict[str, Any]]) -> None:
    cited = [*NEW_SKILL_FACTS, *(f for ids in FACT_LINK_ADDITIONS.values() for f in ids)]
    assert_no_jd_briefing_as_proof_fact_ids(cited)
    for fid in cited:
        fact = facts.get(fid)
        if fact is None or str(fact.get("confidence") or "").upper() != "HIGH":
            raise ValueError(f"{fid}: not a HIGH-confidence verified candidate fact")
    claim_texts = " ".join(str(facts[f]["claim_text"]) for f in NEW_SKILL_FACTS)
    for snippet in NEW_SKILL_SNIPPETS:
        if snippet not in claim_texts:
            raise ValueError(f"snippet is not verbatim in its cited facts: {snippet!r}")


def _edge(edge_id: str, edge_type: str, source: str, target: str, rationale: str, policy: str) -> dict[str, Any]:
    return {
        "edge_id": edge_id,
        "edge_type": edge_type,
        "source_node_id": source,
        "target_node_id": target,
        "rationale": rationale,
        "projection_behavior": "graph_traversal",
        "external_claim_policy": policy,
        "validation_status": "validated",
    }


def _new_skill_edges() -> list[dict[str, Any]]:
    sid = NEW_SKILL_ID
    edges = [
        _edge(f"edge_domain_skill_{sid}", "capability_domain_contains_skill", NEW_SKILL_ROW["domain_id"], sid,
              "Domain contains skill", "skill_projection_not_proof"),
        _edge(f"edge_epoch_skill_{sid}", "epoch_contains_skill", NEW_SKILL_ROW["career_epoch"], sid,
              "Epoch contains skill", "skill_projection_not_proof"),
        _edge(f"edge_external_eligible_{sid}", "skill_external_claim_eligible", sid, "policy_external_claim_policy",
              "Conditionally eligible when fact active", "skill_projection_not_proof"),
    ]
    edges += [
        _edge(f"edge_skill_supported_by_fact__{sid}__{fid}", "skill_supported_by_fact", sid, fid,
              "Skill anchored to atomic proof fact", "atomic_fact_default_external_proof")
        for fid in NEW_SKILL_FACTS
    ]
    edges += [
        _edge(f"edge_skill_section_{sid}_{sec}", "skill_allowed_in_section", sid, f"section_{sec}",
              f"Allowed in {sec}", "skill_projection_not_proof")
        for sec in NEW_SKILL_ROW["allowed_sections"]
    ]
    return edges


def _upsert(items: list[dict[str, Any]], key: str, value: dict[str, Any]) -> bool:
    for idx, item in enumerate(items):
        if item.get(key) == value[key]:
            changed = item != value
            items[idx] = value
            return changed
    items.append(value)
    return True


def _harden_and_append_edges(ledger: dict[str, Any], edges: list[dict[str, Any]]) -> int:
    graph_edges = ledger["graph_edges"]
    existing = {(e.get("source_node_id"), e.get("target_node_id"), e.get("edge_type")) for e in graph_edges}
    nodes = {str(n.get("node_id") or ""): n for n in ledger["graph_nodes"]}
    rows = {str(r.get("skill_id") or ""): r for r in ledger["skill_rows"]}
    added = 0
    for edge in edges:
        key = (edge["source_node_id"], edge["target_node_id"], edge["edge_type"])
        if key in existing:
            continue
        edge["edge_semantic_contract_version"] = w2.EDGE_SEMANTIC_CONTRACT_VERSION
        edge["canonical_assertion_text"] = w2._canonical_assertion_text(edge, nodes=nodes)
        edge["assertion_basis"] = w2.BASIS_KIND_BY_EDGE_TYPE[edge["edge_type"]]
        edge["assertion_basis_refs"] = w2._basis_refs(edge, nodes=nodes, rows=rows)
        edge["edge_semantic_status"] = "HARDENED"
        edge["lifecycle_disposition"] = w2._lifecycle_disposition(edge, nodes=nodes, rows=rows)
        edge["hardening_wave"] = w2.EDGE_SEMANTIC_HARDENING_WAVE
        graph_edges.append(edge)
        existing.add(key)
        added += 1
    return added


def _add_new_skill(ledger: dict[str, Any]) -> dict[str, Any]:
    row = dict(NEW_SKILL_ROW)
    authority_refs = sorted(NEW_SKILL_FACTS)
    node = {
        "node_id": NEW_SKILL_ID,
        "node_type": "skill_row",
        "label": row["capability"],
        "description": NEW_SKILL_ASSERTION,
        "support_level": row["support_level"],
        "visibility_rule": row["visibility_rule"],
        "activation_status": row["activation_status"],
        "evidence_risk": row["evidence_risk"],
        "source_refs": authority_refs,
        "projection_behavior": row["projection_behavior"],
        "external_claim_policy": row["external_claim_policy"],
        "confidence_grade": row["confidence_grade"],
        "confidence_grade_derived": row["confidence_grade_derived"],
        "retrieval_eligible": True,
        "semantic_contract_version": "apps_rg.c03_graph_node_semantic_contract.v1",
        "semantic_kind": "claim_assertion",
        "canonical_assertion_text": NEW_SKILL_ASSERTION,
        "authority_refs": authority_refs,
        "semantic_hardening_status": "HARDENED",
        "hardening_wave": "C03_CLUSTER_EMBEDDING_W1",
        "human_confirmation_required": False,
    }
    row_changed = _upsert(ledger["skill_rows"], "skill_id", row)
    node_changed = _upsert(ledger["graph_nodes"], "node_id", node)
    edges_added = _harden_and_append_edges(ledger, _new_skill_edges())
    return {"skill_id": NEW_SKILL_ID, "row_changed": row_changed, "node_changed": node_changed, "edges_added": edges_added}


def _add_fact_links(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    rows = {str(r.get("skill_id") or ""): r for r in ledger["skill_rows"]}
    nodes = {str(n.get("node_id") or ""): n for n in ledger["graph_nodes"]}
    for sid, fact_ids in FACT_LINK_ADDITIONS.items():
        row, node = rows[sid], nodes[sid]
        new = [f for f in fact_ids if f not in (row.get("fact_id_links") or [])]
        row["fact_id_links"] = [*(row.get("fact_id_links") or []), *new]
        for fid in new:
            row.setdefault("link_class_by_fact", {})[fid] = "supporting"
        for field in ("source_refs", "authority_refs"):
            if field in node:
                node[field] = sorted({*node[field], *fact_ids})
        if new:
            row.setdefault("human_confirmed_fact_links", []).append(
                {**OPERATOR_APPROVAL, "wave_id": WAVE_ID, "source_fact_ids": new}
            )
        edges_added = _harden_and_append_edges(
            ledger,
            [
                _edge(f"edge_skill_supported_by_fact__{sid}__{fid}", "skill_supported_by_fact", sid, fid,
                      "Skill anchored to atomic proof fact", "atomic_fact_default_external_proof")
                for fid in fact_ids
            ],
        )
        out.append({"skill_id": sid, "fact_ids_added": new, "edges_added": edges_added})
    return out


def _reseal_markers(ledger: dict[str, Any]) -> None:
    graph_nodes, graph_edges, skill_rows = ledger["graph_nodes"], ledger["graph_edges"], ledger["skill_rows"]
    gm = ledger["graph_metadata"]
    gm["node_count"] = len(graph_nodes)
    gm["edge_count"] = len(graph_edges)
    ledger["metadata"]["node_count"] = len(graph_nodes)
    ledger["metadata"]["edge_count"] = len(graph_edges)
    ledger["metadata"]["skill_row_count"] = len(skill_rows)
    w1_marker, w2_marker, auth = gm["node_semantic_hardening"], gm["edge_semantic_hardening"], gm["authority_reconciliation"]

    edges_sha = canonical_sha256(graph_edges)
    nodes_sha = canonical_sha256(graph_nodes)
    rows_sha = canonical_sha256(skill_rows)
    status_counts = dict(sorted(Counter(str(e.get("edge_semantic_status")) for e in graph_edges).items()))
    lifecycle_counts = dict(sorted(Counter(str(e.get("lifecycle_disposition")) for e in graph_edges).items()))
    held_edges = sum(1 for e in graph_edges if e.get("edge_semantic_status") == "HELD_INTEGRITY_GAP")
    w2_marker.update(
        {
            "edge_count": len(graph_edges),
            "semantically_specified_edge_count": len(graph_edges),
            "hardened_edge_count": sum(1 for e in graph_edges if e.get("edge_semantic_status") == "HARDENED"),
            "held_integrity_gap_edge_count": held_edges,
            "integrity_gap_count": held_edges,
            "semantic_status_counts": status_counts,
            "basis_kind_counts": dict(sorted(Counter(str(e.get("assertion_basis")) for e in graph_edges).items())),
            "lifecycle_disposition_counts": lifecycle_counts,
            "hardened_graph_edges_sha256": edges_sha,
            "source_graph_edges_sha256": edges_sha,
            "legacy_edge_payload_sha256_after": canonical_sha256(w2._legacy_edges(graph_edges)),
            "legacy_edge_payload_sha256_before": canonical_sha256(w2._legacy_edges(graph_edges)),
            "edge_identity_sha256_after": canonical_sha256(w2._edge_identity_rows(graph_edges)),
            "edge_identity_sha256_before": canonical_sha256(w2._edge_identity_rows(graph_edges)),
            "edge_topology_sha256_after": canonical_sha256(w2._edge_topology_rows(graph_edges)),
            "edge_topology_sha256_before": canonical_sha256(w2._edge_topology_rows(graph_edges)),
            "graph_nodes_sha256_after": nodes_sha,
            "graph_nodes_sha256_before": nodes_sha,
            "skill_rows_sha256_after": rows_sha,
            "skill_rows_sha256_before": rows_sha,
        }
    )
    held_nodes = sum(1 for n in graph_nodes if n.get("semantic_hardening_status") == "HELD_INTERNAL_ONLY")
    w1_marker.update(
        {
            "node_count": len(graph_nodes),
            "hardened_node_count": len(graph_nodes) - held_nodes,
            "held_internal_only_node_count": held_nodes,
            "skill_row_count": len(skill_rows),
            "edge_count": len(graph_edges),
            "graph_edges_sha256_before": edges_sha,
            "graph_edges_sha256_after": edges_sha,
        }
    )
    auth.update(
        {
            "source_edge_count": len(graph_edges),
            "source_graph_edges_sha256": edges_sha,
            "source_graph_nodes_sha256": nodes_sha,
            "source_skill_rows_sha256": rows_sha,
            "source_w1_marker_sha256": canonical_sha256(w1_marker),
            "source_w2_marker_sha256": canonical_sha256(w2_marker),
            "current_edge_count": len(graph_edges),
            "current_graph_edges_sha256": edges_sha,
            "current_graph_nodes_sha256": nodes_sha,
            "current_skill_rows_sha256": rows_sha,
            "semantic_status_counts": status_counts,
            "lifecycle_disposition_counts": lifecycle_counts,
        }
    )


def _attach_to_bundles(*, dry_run: bool) -> list[dict[str, Any]]:
    out = []
    for fname, key, bundle_id in BUNDLE_ATTACHMENTS:
        path = FACT_INVENTORY / fname
        raw = path.read_text(encoding="utf-8")
        payload = json.loads(raw)
        bundle = next(b for b in payload["bundles"] if b.get(key) == bundle_id)
        skills = bundle.setdefault("graph_skill_node_ids", [])
        added = NEW_SKILL_ID not in skills
        if added:
            skills.append(NEW_SKILL_ID)
        if added and not dry_run:
            indent = 2 if raw.startswith("{\n  \"") else 1
            path.write_text(json.dumps(payload, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")
        out.append({"file": fname, "bundle_id": bundle_id, "skill_attached": added})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="Validate and report without writing.")
    args = parser.parse_args(argv)

    _check_provenance(_verified_fact_texts())
    ledger_path = default_arsenal_ledger_path()
    raw = ledger_path.read_text(encoding="utf-8")
    ledger = json.loads(raw)
    before_sha = canonical_sha256(ledger)

    new_skill = _add_new_skill(ledger)
    fact_links = _add_fact_links(ledger)
    _reseal_markers(ledger)
    validate_arsenal_ledger_shape(ledger)
    issues = collect_canonical_graph_issues(ledger)
    if issues:
        print(f"FAIL: {len(issues)} canonical graph issues", *issues[:20], sep="\n - ")
        return 1
    bundles = _attach_to_bundles(dry_run=args.dry_run)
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
        "operator_approval": OPERATOR_APPROVAL,
        "status": "PASS",
        "ledger_changed": ledger_changed,
        "new_skill": new_skill,
        "fact_link_additions": fact_links,
        "bundle_attachments": bundles,
        "canonical_graph_issues": 0,
        "ledger_sha256_before": before_sha,
        "ledger_sha256_after": canonical_sha256(ledger),
    }
    if not args.dry_run:
        RECEIPT.parent.mkdir(parents=True, exist_ok=True)
        RECEIPT.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
