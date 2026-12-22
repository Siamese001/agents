"""Unmocked regression & counterfactual tests for DIE-parity graph hygiene, dedup, consolidation & promotion."""
from __future__ import annotations

import hashlib
import itertools
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from apps_rg.fact_inventory.skills_graph.materializer import (
    materialize_augmented_skills_graph_sqlite,
)

from infrastructure.sdks_mcps.openai_cli_transport import OpenAICliResult
from infrastructure.sdks_mcps.drafting_model_ssot import (
    approved_openai_cli_judge_model_label,
    approved_drafting_model_label,
)
from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeResult
import tools.graph_hygiene_judge_v3 as _ghj
from apps_eval.graders.judge import blind_protocol as _bp
from tools.apply_graph_hygiene_remediation import (
    DEFAULT_LEDGER_REL,
    apply_graph_hygiene_remediation,
)
from tools.audit_graph_hygiene_and_consolidation import (
    DEFAULT_GRAPH_REL,
    DEFAULT_SENIORITY_PROPOSALS_REL,
    SKILL_SENIORITY_CLUSTER_ID,
    compute_string_similarity,
    load_skill_seniority_proposals,
    normalize_text,
    open_readonly_sqlite,
    run_graph_hygiene_audit,
    run_pre_promotion_regression_gates,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
# The first graph build in a process encodes about 600 texts on the local model; use pytest.ini's own limit.
cold_graph_build = pytest.mark.timeout(180)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_graph_hygiene_audit_runs_readonly_and_detects_real_clusters() -> None:
    report = run_graph_hygiene_audit(repo_root=REPO_ROOT)
    assert report["read_only"] is True
    assert report["schema_version"] == "agents.graph_hygiene_consolidation_audit.v1"
    assert report["baseline_counts"]["node_count"] > 300
    assert report["pre_promotion_regression_gates"]["status"] == "PASS"
    assert report["pre_promotion_regression_gates"]["fts_exact_active_parity"]["leaks"] == 0
    assert report["pre_promotion_regression_gates"]["quarantine_semantic_unit_isolation"]["leaks"] == 0

    if report["is_clean"]:
        # Clean means no P0/P1 defect; a P2 operator review queue (skill seniority triage) may remain open.
        assert all(c["severity"] == "P2" for c in report["hitl_clusters"])
        assert report["baseline_counts"]["exact_skill_twins_count"] == 0
        assert report["baseline_counts"]["stranded_verified_metrics_count"] == 0
        assert report["baseline_counts"]["draft_structural_count"] == 0
    else:
        assert len(report["hitl_clusters"]) > 0
        for c in report["hitl_clusters"]:
            assert "council_debate" not in c
            assert c["judge_metadata"]["panel_mode"] == "judge_v3_two_stage_cached"
            assert c["item_count"] == len(c["items"]) > 0


def test_02a_and_02b_disjointness_and_07_repo_stub_path_enrichment(tmp_path: Path) -> None:
    report = run_graph_hygiene_audit(repo_root=REPO_ROOT)
    dup_scan = report["scanners"]["duplicate_and_near_duplicate_nodes"]

    twins_02a = dup_scan["exact_skill_twins"]
    groups_02b = dup_scan["verbatim_clone_groups"]

    retired_02a = {str(t["retired_node_id"]) for t in twins_02a}
    members_02b = {str(mid) for g in groups_02b for mid in g["member_ids"]}

    # Zero overlap between 02A retired twins and 02B clone groups
    assert retired_02a.isdisjoint(members_02b)
    assert "skill_quant_multi_greek_hedging" not in members_02b
    assert "skill_p2_gtm_joint_vendor_roadmaps" not in members_02b

    # Counterfactual verification of CLUSTER-07 hex repo_evidence stub enrichment in an isolated sandbox DB
    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    with sqlite3.connect(str(sandbox_db)) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO graph_nodes (node_id, node_type, label, description, activation_status, created_at, updated_at) "
            "VALUES ('repo_abc123', 'repo_evidence', 'abc123', 'repo evidence: apps_rg/fact_inventory/candidate_fact_ledger.py', 'ACTIVE', '2026-11-27T00:00:00Z', '2026-11-27T00:00:00Z')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO graph_nodes (node_id, node_type, label, description, activation_status, created_at, updated_at) "
            "VALUES ('repo_def456', 'repo_evidence', 'def456', 'repo evidence: .codex/stale_missing_doc.md', 'ACTIVE', '2026-11-27T00:00:00Z', '2026-11-27T00:00:00Z')"
        )
        conn.commit()

    sandbox_report = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    hex_stubs = sandbox_report["scanners"]["evidence_and_stub_hygiene"]["hex_repo_evidence_stubs"]
    by_id = {s["node_id"]: s for s in hex_stubs}
    assert "repo_abc123" in by_id and "repo_def456" in by_id
    for sid in ("repo_abc123", "repo_def456"):
        stub = by_id[sid]
        assert isinstance(stub.get("target_relpath"), str) and stub["target_relpath"] != ""
        assert isinstance(stub.get("suggested_label"), str) and stub["suggested_label"] != ""
        assert isinstance(stub.get("path_exists"), bool)
    assert by_id["repo_abc123"]["path_exists"] is True
    assert by_id["repo_def456"]["path_exists"] is False
    assert by_id["repo_def456"]["target_relpath"].startswith(".codex/")


def test_counterfactual_fts_and_quarantine_leak_triggers_fail_closed_gate(tmp_path: Path) -> None:
    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)

    # Inject a synthetic quarantined node directly into graph_nodes_fts to prove fail-closed detection
    with sqlite3.connect(str(sandbox_db)) as conn:
        q_row = conn.execute(
            "SELECT node_id, node_type, label, description FROM graph_nodes "
            "WHERE activation_status = 'QUARANTINED_UNVERIFIED_SYNTHETIC' LIMIT 1"
        ).fetchone()
        assert q_row is not None
        conn.execute(
            "INSERT INTO graph_nodes_fts (node_id, node_type, label, description) VALUES (?, ?, ?, ?)",
            q_row,
        )
        conn.commit()

    gates = run_pre_promotion_regression_gates(sandbox_db)
    assert gates["status"] == "FAIL"
    assert gates["fts_exact_active_parity"]["status"] == "FAIL"
    assert gates["fts_exact_active_parity"]["leaks"] >= 1


def test_dry_run_remediation_never_mutates_graph_or_ledger() -> None:
    receipt = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        decisions_payload={
            "items": {
                "dry_run_relabel_probe": {
                    "cluster_id": "CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS",
                    "action_kind": "relabel_skill",
                    "decision": "APPROVE",
                    "params": {
                        "skill_id": "skill_capital_pricing_actuarial",
                        "new_label": "Actuarial Derivative Pricing",
                    },
                }
            }
        },
        apply_changes=False,
    )
    assert receipt["mode"] == "DRY_RUN"
    assert receipt["status"] == "DRY_RUN_READY"
    assert receipt["mutated"] is False
    assert len(receipt["projected_actions"]) > 0


def test_apply_remediation_requires_explicit_approved_clusters() -> None:
    with pytest.raises(ValueError, match="empty --approved-clusters"):
        apply_graph_hygiene_remediation(
            repo_root=REPO_ROOT,
            approved_clusters=(),
            apply_changes=True,
        )

    # Non-mutating item decisions alone with empty approved_clusters must also refuse --apply
    with pytest.raises(ValueError, match="empty --approved-clusters"):
        apply_graph_hygiene_remediation(
            repo_root=REPO_ROOT,
            approved_clusters=(),
            decisions_payload={
                "items": {
                    "grp_hold": {
                        "cluster_id": "CLUSTER-02B-VERBATIM-CLONE-SKILL-GROUPS",
                        "action_kind": "keep_distinct",
                        "decision": "KEEP_DISTINCT",
                    }
                }
            },
            apply_changes=True,
        )


def _hermetic_draft_fn(prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> ClaudeResult:
    marker = "SKILL_EVIDENCE_PACKETS:\n"
    raw = prompt.split(marker, 1)[1].split("\nPREVIOUS ATTEMPT", 1)[0].strip()
    packets = json.loads(raw)
    descriptions = []
    for idx, p in enumerate(packets, start=1):
        sid = p["skill_id"]
        lbl = p["label"]
        sub_raw = p.get("subpillar") or p.get("domain_id") or f"capability track {idx}"
        sub_clean = " ".join(str(sub_raw).replace("_", " ").split())
        descriptions.append(
            {
                "skill_id": sid,
                "description": (
                    f"Specialized {lbl} execution centered on {sub_clean} methodologies "
                    f"and enterprise program delivery (track {idx})."
                ),
            }
        )
    return ClaudeResult(
        model_requested=model,
        model_reported=model,
        drafting_model_label=approved_drafting_model_label(model),
        status="SUCCESS",
        response=json.dumps({"descriptions": descriptions}),
        structured_output={"descriptions": descriptions},
        usage={"input_tokens": 200, "output_tokens": 50},
        session_id=f"session-draft-{model}",
    )


# Every fake judge call is its own OpenAI CLI thread (two independent calls per jury).
_THREADS = itertools.count(1)


@pytest.fixture()
def _plugin_1_4_2_jury_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run under the core-governance 1.4.2 jury rule: a second, separate openai call is a second opinion.

    Until 1.4.2 is live the loaded router allows no same-family pair, so an OpenAI CLI-only jury fails closed; see
    test_openai_cli_only_promotion_jury_follows_the_plugin_same_family_rule.
    """
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", ("openai",), raising=False)
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_KIND", "same_family_openai_call", raising=False)


def _openai_cli_judge_result(model: str, effort: str, out: dict, *, thread_id: str, total_tokens: int) -> OpenAICliResult:
    return OpenAICliResult(
        model_requested=model,
        judge_model_label=approved_openai_cli_judge_model_label(model),
        effort=effort,
        status="SUCCESS",
        response=json.dumps(out),
        structured_output=out,
        usage={"total_tokens": total_tokens},
        thread_id=thread_id,
    )


def _hermetic_pass_judge_fn(prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> OpenAICliResult:
    schema = json_schema
    checks_spec = ((schema.get("properties") or {}).get("checks") or {}).get("properties") or {}
    checks = {cid: {"verdict": "YES", "evidence_span": ""} for cid in checks_spec}
    thread_id = f"thread-judge-{next(_THREADS)}"
    out = {
        # Each separate call answers in its own words (two byte-identical answers are one opinion).
        "cold_read_takeaway": f"All graph hygiene changes match observed facts and locked resume bullets cleanly ({thread_id}).",
        "checks": checks,
        "failure_tags": [],
    }
    if "recommended_option_id" in (schema.get("properties") or {}):
        out["recommended_option_id"] = "accept_grounded_drafts"
        out["forensic_rationale"] = "Grounded in verified evidence with zero fabrication."
    return _openai_cli_judge_result(model, effort, out, thread_id=thread_id, total_tokens=310)


@pytest.mark.usefixtures("_plugin_1_4_2_jury_rule")
@cold_graph_build
def test_sandbox_apply_skill_twin_merge_and_draft_promotion_preserves_redirects(tmp_path: Path) -> None:
    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    sandbox_ledger = tmp_path / "master_skills_arsenal_ledger.json"
    backup_dir = tmp_path / "backups"
    src_ledger = REPO_ROOT / DEFAULT_LEDGER_REL
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    shutil.copy2(src_ledger, sandbox_ledger)

    pre = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    pre_twins = pre["baseline_counts"]["exact_skill_twins_count"]
    pre_drafts = pre["baseline_counts"]["draft_structural_count"]

    if pre_twins == 0 and pre_drafts == 0:
        # Live graph already remediated CLUSTER-02A and CLUSTER-05: verify persisted redirects and test sandbox relabel + SQLite rebuild
        existing_ledger = json.loads(sandbox_ledger.read_text(encoding="utf-8"))
        redirects = existing_ledger.get("_graph_hygiene_redirects") or []
        assert len(redirects) >= 5
        receipt = apply_graph_hygiene_remediation(
            repo_root=REPO_ROOT,
            db_path=sandbox_db,
            ledger_path=sandbox_ledger,
            decisions_payload={
                "items": {
                    "relabel_probe": {
                        "cluster_id": "CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS",
                        "action_kind": "relabel_skill",
                        "decision": "APPROVE",
                        "params": {
                            "skill_id": "skill_capital_pricing_actuarial",
                            "new_label": "Actuarial Derivative Pricing",
                        },
                    }
                }
            },
            apply_changes=True,
            skip_rematerialize=True,
            backup_dir=backup_dir,
            run_judge_gate=True,
            judge_receipt_path=tmp_path / "judge_receipt.json",
            judge_artifact_path=tmp_path / "judge_artifact.json",
            judge_call_fn=_hermetic_pass_judge_fn,
        )
        assert receipt["status"] == "PASS"
        assert receipt["mutated"] is True
        assert (backup_dir / "master_skills_arsenal_ledger.json.bak").is_file()
        rebuilt_db = tmp_path / "rebuilt_graph.sqlite"
        materialize_augmented_skills_graph_sqlite(
            repo_root=REPO_ROOT / "resume_graph_engine",
            db_path=rebuilt_db,
            json_source_path=sandbox_ledger,
        )
        post = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=rebuilt_db)
        assert post["pre_promotion_regression_gates"]["status"] == "PASS"
        assert post["baseline_counts"]["exact_skill_twins_count"] == 0
        assert post["baseline_counts"]["draft_structural_count"] == 0
        conn = open_readonly_sqlite(rebuilt_db)
        try:
            lbl = conn.execute(
                "SELECT label FROM graph_nodes WHERE node_id = 'skill_capital_pricing_actuarial'"
            ).fetchone()[0]
            assert lbl == "Actuarial Derivative Pricing"
        finally:
            conn.close()
        return

    assert pre_twins > 0
    assert pre_drafts > 0

    receipt = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        db_path=sandbox_db,
        ledger_path=sandbox_ledger,
        approved_clusters=[
            "CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS",
            "CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS",
        ],
        apply_changes=True,
        skip_rematerialize=True,
        backup_dir=backup_dir,
        run_judge_gate=True,
        judge_receipt_path=tmp_path / "judge_receipt.json",
        judge_artifact_path=tmp_path / "judge_artifact.json",
        judge_call_fn=_hermetic_pass_judge_fn,
    )
    assert receipt["status"] == "PASS", json.dumps(
        {
            "gates": receipt["pre_promotion_regression_gates"],
            "pre": receipt["baseline_counts"],
            "post": receipt["post_counts"],
        },
        indent=2,
    )
    assert receipt["mutated"] is True
    assert (backup_dir / "master_skills_arsenal_ledger.json.bak").is_file()

    updated_ledger = json.loads(sandbox_ledger.read_text(encoding="utf-8"))
    redirects = updated_ledger.get("_graph_hygiene_redirects") or []
    assert len(redirects) == pre_twins
    assert receipt["applied_deltas"]["CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS"]["promoted_nodes"] > 0

    # Rebuild SQLite from the consolidated sandbox ledger and verify zero-regression & twin reduction
    rebuilt_db = tmp_path / "rebuilt_graph.sqlite"
    materialize_augmented_skills_graph_sqlite(
        repo_root=REPO_ROOT / "resume_graph_engine",
        db_path=rebuilt_db,
        json_source_path=sandbox_ledger,
    )
    post = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=rebuilt_db)
    assert post["pre_promotion_regression_gates"]["status"] == "PASS"
    assert post["baseline_counts"]["exact_skill_twins_count"] == 0
    assert post["baseline_counts"]["draft_structural_count"] == 0


@pytest.mark.usefixtures("_plugin_1_4_2_jury_rule")
@cold_graph_build
def test_item_granular_decisions_file_end_to_end_across_clusters_in_sandbox(tmp_path: Path) -> None:
    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    sandbox_ledger = tmp_path / "master_skills_arsenal_ledger.json"
    decisions_path = tmp_path / "decisions.json"
    backup_dir = tmp_path / "backups"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    shutil.copy2(REPO_ROOT / DEFAULT_LEDGER_REL, sandbox_ledger)

    pre = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    clusters_by_id = {c["cluster_id"]: c for c in pre["hitl_clusters"]}
    has_02a = "CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS" in clusters_by_id
    all_c05_ids = [
        it["node_id"]
        for it in (clusters_by_id.get("CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS") or {}).get("items", [])
    ]
    c04_ids = {
        it["node_id"]
        for it in (clusters_by_id.get("CLUSTER-04-ISOLATED-AND-RETIRED-NODES") or {}).get("items", [])
    }

    items_payload: dict[str, dict[str, object]] = {
        # CLUSTER-02B: differentiate one clone group, consolidate another, keep_distinct a third
        "02b_diff_greeks": {
            "cluster_id": "CLUSTER-02B-VERBATIM-CLONE-SKILL-GROUPS",
            "action_kind": "differentiate_skill_descriptions",
            "decision": "APPROVE",
            "params": {"skill_ids": ["skill_greeks_vega", "skill_greeks_theta"]},
        },
        "02b_consolidate_alliance": {
            "cluster_id": "CLUSTER-02B-VERBATIM-CLONE-SKILL-GROUPS",
            "action_kind": "consolidate_clone_group",
            "decision": "APPROVE",
            "params": {
                "survivor_id": "skill_partner_alliance_gtm_execution",
                "retired_ids": ["skill_partner_ai_architecture_advisory"],
            },
        },
        "02b_keep_distinct": {
            "cluster_id": "CLUSTER-02B-VERBATIM-CLONE-SKILL-GROUPS",
            "action_kind": "keep_distinct",
            "decision": "KEEP_DISTINCT",
        },
        # CLUSTER-02C: consolidate overlapping capability domain
        "02c_domain_merge": {
            "cluster_id": "CLUSTER-02C-CAPABILITY-DOMAIN-CONSOLIDATION",
            "action_kind": "consolidate_capability_domain",
            "decision": "APPROVE",
            "params": {
                "survivor_id": "domain_phase2_gtm_presales",
                "retired_id": "domain_gtm_presales_motion",
            },
        },
        # CLUSTER-04: archive isolated section node without resurrection
        "04_archive_section": {
            "cluster_id": "CLUSTER-04-ISOLATED-AND-RETIRED-NODES",
            "action_kind": "archive_isolated_node",
            "decision": "APPROVE",
            "params": {"node_id": "section_leadership"},
        },
        # CLUSTER-06: external promotion, portfolio hold, internal hold, and retirement
        "06_promote_ext": {
            "cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
            "action_kind": "promote_skill_external",
            "decision": "APPROVE",
            "params": {"skill_id": "skill_policycenter_workflow_mapping"},
        },
        "06_portfolio_hold": {
            "cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
            "action_kind": "set_skill_portfolio_only",
            "decision": "APPROVE",
            "params": {"skill_id": "skill_public_vs_private_cloud_tco_framing"},
        },
        "06_internal_hold": {
            "cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
            "action_kind": "lock_skill_internal_only",
            "decision": "APPROVE",
            "params": {"skill_id": "skill_reserved_instance_rightsizing_strategy"},
        },
        "06_retire_skill": {
            "cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
            "action_kind": "retire_skill",
            "decision": "APPROVE",
            "params": {"skill_id": "skill_sr_insurance_systems_resilience_internal"},
        },
        # CLUSTER-07: rename valid repo stub, remove stale .codex repo stub, and cap sibling fan-out
        "07_rename_stub": {
            "cluster_id": "CLUSTER-07-STUB-AND-SIBLING-BLOAT",
            "action_kind": "rename_repo_stub",
            "decision": "APPROVE",
            "params": {
                "node_id": "repo_f161d0",
                "new_label": "Candidate Fact Ledger Module",
                "target_relpath": "apps_rg/fact_inventory/candidate_fact_ledger.py",
            },
        },
        "07_remove_stale_stub": {
            "cluster_id": "CLUSTER-07-STUB-AND-SIBLING-BLOAT",
            "action_kind": "remove_stale_repo_stub",
            "decision": "APPROVE",
            "params": {"node_id": "repo_c303f9"},
        },
        "07_cap_siblings": {
            "cluster_id": "CLUSTER-07-STUB-AND-SIBLING-BLOAT",
            "action_kind": "cap_sibling_fanout",
            "decision": "APPROVE",
            "params": {"max_siblings_per_node": 10},
        },
    }
    if has_02a:
        items_payload["02a_flip"] = {
            "cluster_id": "CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS",
            "action_kind": "merge_skill_twin",
            "decision": "APPROVE",
            "params": {
                "survivor_id": "skill_p2_gtm_solution_mapping",
                "retired_id": "skill_partner_presales_sa_support",
                "rationale": "Operator survivor flip test",
            },
        }
        items_payload["02a_diff"] = {
            "cluster_id": "CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS",
            "action_kind": "differentiate_skill_descriptions",
            "decision": "APPROVE",
            "params": {
                "skill_ids": [
                    "skill_greeks_hedging_multi_greek_hedging",
                    "skill_quant_multi_greek_hedging",
                ]
            },
        }
    if "policy_executive_summary_high_confidence_only" in c04_ids:
        items_payload["04_archive_policy"] = {
            "cluster_id": "CLUSTER-04-ISOLATED-AND-RETIRED-NODES",
            "action_kind": "archive_isolated_node",
            "decision": "APPROVE",
            "params": {"node_id": "policy_executive_summary_high_confidence_only"},
        }
    # CLUSTER-05: promote any remaining structural nodes item-by-item (pillars, domains, employments, tracks)
    for nid in all_c05_ids:
        items_payload[f"05_prom_{nid}"] = {
            "cluster_id": "CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS",
            "action_kind": "promote_structural_node",
            "decision": "APPROVE",
            "params": {"node_id": nid},
        }

    decisions_path.write_text(json.dumps({"items": items_payload}, indent=2) + "\n", encoding="utf-8")

    # Dry-run first: must preview projected actions & skipped items with zero file mutation
    dry = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        db_path=sandbox_db,
        ledger_path=sandbox_ledger,
        decisions_file=decisions_path,
        apply_changes=False,
    )
    assert dry["status"] == "DRY_RUN_READY"
    assert dry["mutated"] is False
    assert len(dry["skipped_or_held_items"]) == 1

    # Full unmocked apply + SQLite rebuild + pre-promotion regression gates + two-model OpenAI CLI judge gate
    receipt = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        db_path=sandbox_db,
        ledger_path=sandbox_ledger,
        decisions_file=decisions_path,
        apply_changes=True,
        skip_rematerialize=False,
        backup_dir=backup_dir,
        run_judge_gate=True,
        judge_receipt_path=tmp_path / "judge_receipt.json",
        judge_artifact_path=tmp_path / "judge_artifact.json",
        draft_call_fn=_hermetic_draft_fn,
        judge_call_fn=_hermetic_pass_judge_fn,
    )
    assert receipt["status"] == "PASS", json.dumps(
        {
            "gates": receipt["pre_promotion_regression_gates"],
            "pre": receipt["baseline_counts"],
            "post": receipt["post_counts"],
        },
        indent=2,
    )
    assert receipt["pre_promotion_regression_gates"]["status"] == "PASS"

    post = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    assert post["pre_promotion_regression_gates"]["status"] == "PASS"
    assert post["baseline_counts"]["domain_near_duplicates_count"] == 0
    assert post["baseline_counts"]["draft_structural_count"] == 0

    stub_scan = post["scanners"]["evidence_and_stub_hygiene"]
    assert stub_scan["sibling_links_per_node"] <= 10.0
    assert stub_scan["sibling_bloat_detected"] is False
    remaining_hex_ids = {s["node_id"] for s in stub_scan["hex_repo_evidence_stubs"]}
    assert "repo_f161d0" not in remaining_hex_ids
    assert "repo_c303f9" not in remaining_hex_ids

    conn = open_readonly_sqlite(sandbox_db)
    try:
        # 02A survivor flip verified when 02A was active
        if has_02a:
            assert conn.execute(
                "SELECT COUNT(*) FROM graph_nodes WHERE node_id = 'skill_p2_gtm_solution_mapping'"
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT COUNT(*) FROM graph_nodes WHERE node_id = 'skill_partner_presales_sa_support'"
            ).fetchone()[0] == 0

        # 02A & 02B differentiated skills remain present with distinct descriptions
        vega_desc = conn.execute(
            "SELECT description FROM graph_nodes WHERE node_id = 'skill_greeks_vega'"
        ).fetchone()[0]
        theta_desc = conn.execute(
            "SELECT description FROM graph_nodes WHERE node_id = 'skill_greeks_theta'"
        ).fetchone()[0]
        assert len(vega_desc) >= 36 and len(theta_desc) >= 36
        assert vega_desc != theta_desc

        # 02B consolidated clone removed
        assert conn.execute(
            "SELECT COUNT(*) FROM graph_nodes WHERE node_id = 'skill_partner_ai_architecture_advisory'"
        ).fetchone()[0] == 0

        # 04 non-resurrection verified for both policy and section nodes
        assert conn.execute(
            "SELECT COUNT(*) FROM graph_nodes WHERE node_id IN "
            "('policy_executive_summary_high_confidence_only', 'section_leadership')"
        ).fetchone()[0] == 0

        # 05 all 4 structural types promoted to ACTIVE
        draft_cnt = conn.execute(
            "SELECT COUNT(*) FROM graph_nodes WHERE node_type IN "
            "('pillar', 'capability_domain', 'employment', 'career_track') AND activation_status = 'DRAFT'"
        ).fetchone()[0]
        assert draft_cnt == 0

        # 06 external promotion vs portfolio/internal/retired holds preserved without override
        ext_row = conn.execute(
            "SELECT activation_status, support_level, external_eligible FROM graph_nodes "
            "WHERE node_id = 'skill_policycenter_workflow_mapping'"
        ).fetchone()
        assert tuple(ext_row) == ("ACTIVE_CONFIRMED", "DIRECT_FROM_RESUME_ARCHIVE", 1)

        port_row = conn.execute(
            "SELECT support_level, external_eligible FROM graph_nodes "
            "WHERE node_id = 'skill_public_vs_private_cloud_tco_framing'"
        ).fetchone()
        assert tuple(port_row) == ("REPO_EVIDENCE_PORTFOLIO", 0)

        int_row = conn.execute(
            "SELECT support_level, external_eligible FROM graph_nodes "
            "WHERE node_id = 'skill_reserved_instance_rightsizing_strategy'"
        ).fetchone()
        assert tuple(int_row) == ("INTERNAL_ONLY", 0)

        ret_row = conn.execute(
            "SELECT activation_status, external_eligible FROM graph_nodes "
            "WHERE node_id = 'skill_sr_insurance_systems_resilience_internal'"
        ).fetchone()
        assert tuple(ret_row) == ("RETIRED", 0)
        assert conn.execute(
            "SELECT COUNT(*) FROM graph_nodes_fts WHERE node_id = 'skill_sr_insurance_systems_resilience_internal'"
        ).fetchone()[0] == 0

        # 07 renamed stub & removed stale stub & max 10 siblings per node
        stub_lbl = conn.execute(
            "SELECT label FROM graph_nodes WHERE node_id = 'repo_f161d0'"
        ).fetchone()[0]
        assert stub_lbl == "Resume Graph Candidate Fact Ledger"
        assert conn.execute(
            "SELECT COUNT(*) FROM graph_nodes WHERE node_id = 'repo_c303f9'"
        ).fetchone()[0] == 0
        max_per_node = conn.execute(
            "SELECT COALESCE(MAX(c), 0) FROM (SELECT COUNT(*) c FROM graph_sibling_links GROUP BY node_id)"
        ).fetchone()[0]
        assert max_per_node <= 10
    finally:
        conn.close()


@cold_graph_build
def test_item_granular_cluster_03_wire_metric_subset_never_touches_tracked_bundles(tmp_path: Path) -> None:
    tracked_bundle_dir = REPO_ROOT / "resume_graph_engine/src/apps_rg/fact_inventory"
    tracked_bundles = sorted(tracked_bundle_dir.glob("*_role_episode_bundles.json"))
    pre_bundle_hashes = {p.name: _sha256(p) for p in tracked_bundles}

    sandbox_bundles = tmp_path / "bundles"
    sandbox_bundles.mkdir(parents=True, exist_ok=True)
    for bfile in tracked_bundles:
        shutil.copy2(bfile, sandbox_bundles / bfile.name)

    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    sandbox_ledger = tmp_path / "master_skills_arsenal_ledger.json"
    backup_dir = tmp_path / "backups"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    shutil.copy2(REPO_ROOT / DEFAULT_LEDGER_REL, sandbox_ledger)

    pre = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    if pre["baseline_counts"]["stranded_verified_metrics_count"] < 2:
        # Counterfactual sandbox: unlink fact_engineering_platform_005 & clear Unify metric linked_skill_ids to prove AC2.4 closure end-to-end
        unify_file = sandbox_bundles / "unify_role_episode_bundles.json"
        unify_doc = json.loads(unify_file.read_text(encoding="utf-8"))
        for mid in (
            "metric_unify_cloud_data_runtime_integration_patterns",
            "metric_unify_high_availability_distributed_service_patterns",
        ):
            if mid in (unify_doc.get("metric_outcome_nodes") or {}):
                unify_doc["metric_outcome_nodes"][mid]["linked_skill_ids"] = []
        unify_file.write_text(json.dumps(unify_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        from tools.apply_graph_hygiene_remediation import _SKILL_MATRIX_KEYS, _reseal_ledger_hardening

        ledger_doc = json.loads(sandbox_ledger.read_text(encoding="utf-8"))
        for mkey in _SKILL_MATRIX_KEYS:
            for row in ledger_doc.get(mkey) or []:
                if isinstance(row, dict) and isinstance(row.get("fact_id_links"), list):
                    row["fact_id_links"] = [f for f in row["fact_id_links"] if f != "fact_engineering_platform_005"]
        for node in ledger_doc.get("graph_nodes") or []:
            if isinstance(node, dict) and isinstance(node.get("fact_id_links"), list):
                node["fact_id_links"] = [f for f in node["fact_id_links"] if f != "fact_engineering_platform_005"]
        ledger_doc["graph_edges"] = [
            e
            for e in (ledger_doc.get("graph_edges") or [])
            if not (
                isinstance(e, dict)
                and e.get("edge_type") == "skill_supported_by_fact"
                and e.get("target_node_id") == "fact_engineering_platform_005"
            )
        ]
        ledger_doc = _reseal_ledger_hardening(ledger_doc, REPO_ROOT)
        if isinstance(ledger_doc.get("graph_metadata"), dict):
            ledger_doc["graph_metadata"]["node_count"] = len(ledger_doc.get("graph_nodes") or [])
            ledger_doc["graph_metadata"]["edge_count"] = len(ledger_doc.get("graph_edges") or [])
        sandbox_ledger.write_text(json.dumps(ledger_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        materialize_augmented_skills_graph_sqlite(
            repo_root=REPO_ROOT / "resume_graph_engine",
            db_path=sandbox_db,
            json_source_path=sandbox_ledger,
            bundles_dir=sandbox_bundles,
        )
        pre = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)

    c03 = next(c for c in pre["hitl_clusters"] if c["cluster_id"] == "CLUSTER-03-STRANDED-VERIFIED-METRICS")
    linkable = [it for it in c03["items"] if it["auto_linkable"] and it["candidate_skill_ids"]]
    assert len(linkable) >= 2
    chosen = linkable[:2]

    decisions_payload = {
        "items": {
            it["metric_id"]: {
                "cluster_id": "CLUSTER-03-STRANDED-VERIFIED-METRICS",
                "action_kind": "wire_metric_to_skills",
                "decision": "APPROVE",
                "params": {
                    "metric_id": it["metric_id"],
                    "skill_ids": it["candidate_skill_ids"][:2],
                },
            }
            for it in chosen
        }
    }

    receipt = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        db_path=sandbox_db,
        ledger_path=sandbox_ledger,
        bundles_dir=sandbox_bundles,
        decisions_payload=decisions_payload,
        apply_changes=True,
        skip_rematerialize=False,
        backup_dir=backup_dir,
        run_judge_gate=False,
    )
    assert receipt["status"] == "PASS", json.dumps(
        {
            "gates": receipt["pre_promotion_regression_gates"],
            "pre": receipt["baseline_counts"],
            "post": receipt["post_counts"],
        },
        indent=2,
    )
    assert receipt["pre_promotion_regression_gates"]["status"] == "PASS"

    post = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    assert post["baseline_counts"]["stranded_verified_metrics_count"] == (
        pre["baseline_counts"]["stranded_verified_metrics_count"] - 2
    )

    conn = open_readonly_sqlite(sandbox_db)
    try:
        for it in chosen:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM graph_edges "
                "WHERE edge_type = 'skill_surfaces_metric_outcome' AND target_node_id = ?",
                (it["metric_id"],),
            ).fetchone()[0]
            assert cnt >= 1
    finally:
        conn.close()

    # Tracked bundle JSONs in the worktree must be 100% untouched
    post_bundle_hashes = {p.name: _sha256(p) for p in tracked_bundles}
    assert post_bundle_hashes == pre_bundle_hashes


@cold_graph_build
def test_legacy_approve_inference_cli_single_item_and_alias_edge_cases(tmp_path: Path) -> None:
    from tools.apply_graph_hygiene_remediation import main as remediator_cli_main

    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    sandbox_ledger = tmp_path / "master_skills_arsenal_ledger.json"
    decisions_path = tmp_path / "single_item_decisions.json"
    receipt_path = tmp_path / "receipt.json"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    shutil.copy2(REPO_ROOT / DEFAULT_LEDGER_REL, sandbox_ledger)

    # Single-item partial cluster apply via CLI --decisions-file + legacy "APPROVE" without action_kind
    # plus raw alias IDs (exp_ey_001 -> the combined early-career entry, pillar_agentic_runtime_governance)
    # and skill_risk_enterprise_risk_controls
    decisions_path.write_text(
        json.dumps(
            {
                "items": {
                    "exp_ey_001": {
                        "cluster_id": "CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS",
                        "decision": "APPROVE",
                    },
                    "pillar_agentic_runtime_governance": {
                        "cluster_id": "CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS",
                        "decision": "APPROVE",
                    },
                    "domain_healing_retry_resilience": {
                        "cluster_id": "CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS",
                        "action_kind": "retire_structural_node",
                        "decision": "APPROVE",
                        "params": {"node_id": "domain_healing_retry_resilience"},
                    },
                    "skill_risk_enterprise_risk_controls": {
                        "cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
                        "action_kind": "promote_skill_external",
                        "decision": "APPROVE",
                        "params": {"skill_id": "skill_risk_enterprise_risk_controls"},
                    },
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    rc = remediator_cli_main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--db",
            str(sandbox_db),
            "--ledger",
            str(sandbox_ledger),
            "--decisions-file",
            str(decisions_path),
            "--apply",
            "--skip-judge-gate",
            "--receipt",
            str(receipt_path),
        ]
    )
    assert rc == 0
    saved_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert saved_receipt["status"] == "PASS"

    conn = open_readonly_sqlite(sandbox_db)
    try:
        ey_status = conn.execute(
            "SELECT activation_status FROM graph_nodes WHERE node_id = 'employment_exp_early_career_001'"
        ).fetchone()[0]
        assert ey_status == "ACTIVE"
        pil_status = conn.execute(
            "SELECT activation_status FROM graph_nodes WHERE node_id = 'pillar_agentic_ai_platforms'"
        ).fetchone()[0]
        assert pil_status == "ACTIVE"
        dom_status = conn.execute(
            "SELECT activation_status FROM graph_nodes WHERE node_id = 'domain_healing_retry_resilience'"
        ).fetchone()[0]
        assert dom_status == "RETIRED"
        erc_row = conn.execute(
            "SELECT activation_status, external_eligible FROM graph_nodes "
            "WHERE node_id = 'skill_risk_enterprise_risk_controls'"
        ).fetchone()
        assert tuple(erc_row) == ("ACTIVE_CONFIRMED", 1)
    finally:
        conn.close()


def test_string_similarity_helper_matches_die_scan1_formula() -> None:
    n1 = normalize_text("Phase2 Gtm Presales")
    n2 = normalize_text("Gtm Presales Motion")
    sim, seq, jacc = compute_string_similarity(n1, n2)
    assert 0.65 <= sim <= 1.0
    assert sim == round(0.55 * seq + 0.45 * jacc, 4)


@pytest.mark.usefixtures("_plugin_1_4_2_jury_rule")
@cold_graph_build
def test_promote_skill_external_rejects_unbacked_skill_and_uses_real_locked_bullets_without_fabrication(
    tmp_path: Path,
) -> None:
    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    sandbox_ledger = tmp_path / "master_skills_arsenal_ledger.json"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    shutil.copy2(REPO_ROOT / DEFAULT_LEDGER_REL, sandbox_ledger)

    # 1. Skill with zero genuine fact links AND zero locked bullet edges (e.g. only exp_insurtech_001)
    # must fail closed with zero fabricated fact_insurtech_aws_001 fallback
    with pytest.raises(ValueError, match="zero verified career fact links and zero verified locked resume bullet"):
        apply_graph_hygiene_remediation(
            repo_root=REPO_ROOT,
            db_path=sandbox_db,
            ledger_path=sandbox_ledger,
            decisions_payload={
                "items": {
                    "skill_aws_modernization_pipeline_generation": {
                        "cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
                        "action_kind": "promote_skill_external",
                        "decision": "APPROVE",
                        "params": {"skill_id": "skill_aws_modernization_pipeline_generation"},
                    }
                }
            },
            apply_changes=True,
            skip_rematerialize=True,
            run_judge_gate=False,
        )

    # 2. Bullet-only skill promotes using its real locked bullet (bul_insurtech_002) with zero fabricated fact_id_links
    receipt = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        db_path=sandbox_db,
        ledger_path=sandbox_ledger,
        decisions_payload={
            "items": {
                "skill_aws_config_change_auditability": {
                    "cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
                    "action_kind": "promote_skill_external",
                    "decision": "APPROVE",
                    "params": {"skill_id": "skill_aws_config_change_auditability"},
                }
            }
        },
        apply_changes=True,
        skip_rematerialize=False,
        run_judge_gate=True,
        judge_receipt_path=tmp_path / "bullet_judge_receipt.json",
        judge_artifact_path=tmp_path / "bullet_judge_artifact.json",
        judge_call_fn=_hermetic_pass_judge_fn,
    )
    assert receipt["status"] == "PASS"
    assert receipt["judge_promotion_gate"]["independent_judge_calls"] == 2
    assert receipt["judge_promotion_gate"]["judge_transport"] == "openai_cli"
    assert receipt["judge_promotion_gate"]["provenance_verified"] is True

    updated_ledger = json.loads(sandbox_ledger.read_text(encoding="utf-8"))
    srow = next(r for r in updated_ledger["skill_rows"] if r.get("skill_id") == "skill_aws_config_change_auditability")
    assert srow["fact_id_links"] == ["bul_insurtech_002"]
    assert "fact_insurtech_aws_001" not in json.dumps(srow)
    promo = srow["human_confirmed_archive_promotion"]
    assert promo["source_locked_bullet_ids"] == ["bul_insurtech_002"]
    assert "source_fact_ids" not in promo

    conn = open_readonly_sqlite(sandbox_db)
    try:
        row = conn.execute(
            "SELECT activation_status, external_eligible FROM graph_nodes "
            "WHERE node_id = 'skill_aws_config_change_auditability'"
        ).fetchone()
        assert tuple(row) == ("ACTIVE_CONFIRMED", 1)
        fake_links = conn.execute(
            "SELECT COUNT(*) FROM skill_fact_links "
            "WHERE skill_id = 'skill_aws_config_change_auditability' AND fact_id = 'fact_insurtech_aws_001'"
        ).fetchone()[0]
        assert fake_links == 0
    finally:
        conn.close()


@pytest.mark.usefixtures("_plugin_1_4_2_jury_rule")
def test_counterfactual_failing_promotion_judge_and_draft_veto_fail_closed(tmp_path: Path) -> None:
    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    sandbox_ledger = tmp_path / "master_skills_arsenal_ledger.json"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    shutil.copy2(REPO_ROOT / DEFAULT_LEDGER_REL, sandbox_ledger)

    def _veto_judge_fn(prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> OpenAICliResult:
        schema = json_schema
        checks_spec = ((schema.get("properties") or {}).get("checks") or {}).get("properties") or {}
        first_cid = next(iter(checks_spec))
        marker = "<sealed_blind_evaluation_envelope order=\"draft_before_source\">\n"
        env_body = prompt.split(marker, 1)[1].split("</sealed_blind_evaluation_envelope>", 1)[0].strip() if marker in prompt else prompt
        snippet = "accept_grounded_drafts" if "accept_grounded_drafts" in env_body else env_body[40:80]
        checks = {
            cid: {"verdict": ("NO" if cid == first_cid else "YES"), "evidence_span": (snippet if cid == first_cid else "")}
            for cid in checks_spec
        }
        out = {
            "cold_read_takeaway": "Detected critical provenance or evidence defect.",
            "checks": checks,
            "failure_tags": ["HALLUCINATED_FACT"],
        }
        if "recommended_option_id" in (schema.get("properties") or {}):
            out["recommended_option_id"] = ""
            out["forensic_rationale"] = "Rejected due to ungrounded claim."
        return _openai_cli_judge_result(model, effort, out, thread_id=f"thread-veto-{next(_THREADS)}", total_tokens=220)

    # 1. Judge veto during grounded clone rewrite fails closed before writing ledger
    with pytest.raises(ValueError, match="Judge v3 vetoed drafted skill descriptions"):
        apply_graph_hygiene_remediation(
            repo_root=REPO_ROOT,
            db_path=sandbox_db,
            ledger_path=sandbox_ledger,
            decisions_payload={
                "items": {
                    "02b_veto": {
                        "cluster_id": "CLUSTER-02B-VERBATIM-CLONE-SKILL-GROUPS",
                        "action_kind": "differentiate_skill_descriptions",
                        "decision": "APPROVE",
                        "params": {"skill_ids": ["skill_greeks_vega", "skill_greeks_theta"]},
                    }
                }
            },
            apply_changes=True,
            skip_rematerialize=True,
            run_judge_gate=True,
            draft_call_fn=_hermetic_draft_fn,
            judge_call_fn=_veto_judge_fn,
        )

    # 2. Failing two-model OpenAI CLI promotion jury flips receipt status to FAIL fail-closed
    receipt = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        db_path=sandbox_db,
        ledger_path=sandbox_ledger,
        decisions_payload={
            "items": {
                "exp_ey_001": {
                    "cluster_id": "CLUSTER-05-DRAFT-STRUCTURAL-PROMOTIONS",
                    "action_kind": "promote_structural_node",
                    "decision": "APPROVE",
                    "params": {"node_id": "employment_exp_early_career_001"},
                }
            }
        },
        apply_changes=True,
        skip_rematerialize=True,
        run_judge_gate=True,
        judge_receipt_path=tmp_path / "fail_judge_receipt.json",
        judge_artifact_path=tmp_path / "fail_judge_artifact.json",
        judge_call_fn=_veto_judge_fn,
    )
    assert receipt["status"] == "FAIL"
    assert receipt["judge_promotion_gate"]["status"] == "FAIL"
    assert receipt["judge_promotion_gate"]["critical_veto_triggered"] is True


def test_plugin2_studio_hydrates_from_agent_audit_artifact_first(tmp_path: Path) -> None:
    """Verify Plugin 2 (02-agent-graph-hygiene) hydrates from .local/graph_hygiene/latest_agent_audit.json first when SHAs match."""
    import subprocess
    import sys

    plugin_server = Path.home() / ".gemini" / "config" / "plugins" / "02-agent-graph-hygiene" / "mcp" / "graph_hygiene_server.py"
    if not plugin_server.is_file():
        pytest.skip("02-agent-graph-hygiene plugin not installed locally")

    sandbox_repo = tmp_path / "agents_sandbox"
    db_dest = sandbox_repo / DEFAULT_GRAPH_REL
    ledger_dest = sandbox_repo / DEFAULT_LEDGER_REL
    db_dest.parent.mkdir(parents=True, exist_ok=True)
    ledger_dest.parent.mkdir(parents=True, exist_ok=True)
    (sandbox_repo / ".git").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / DEFAULT_GRAPH_REL, db_dest)
    shutil.copy2(REPO_ROOT / DEFAULT_LEDGER_REL, ledger_dest)

    # Generate canonical CLI artifact cleanly via audit_graph_hygiene_and_consolidation.py --output
    artifact_path = sandbox_repo / ".local" / "graph_hygiene" / "latest_agent_audit.json"
    subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "audit_graph_hygiene_and_consolidation.py"),
            "--repo-root",
            str(sandbox_repo),
            "--db",
            str(db_dest),
            "--read-only",
            "--output",
            str(artifact_path),
            "--json",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert artifact_path.is_file(), "Expected atomic CLI agent audit artifact"
    art_payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert len(str(art_payload.get("db_sha256") or "")) == 64

    data_dir = tmp_path / "plugin2_data"
    reqs = "\n".join(
        json.dumps(r)
        for r in [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "app_get_state", "arguments": {"repo_root": str(sandbox_repo), "force_rescan": False}},
            },
        ]
    ) + "\n"
    proc = subprocess.run(
        [sys.executable, "-u", str(plugin_server), "--data-dir", str(data_dir)],
        input=reqs,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    by_id = {r["id"]: r for r in (json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip())}
    state = by_id[2]["result"]["structuredContent"]
    assert state["status"] == "READY"
    assert state["telemetry_source"] == "agent_artifact"

    # Tampered db_sha256 invalidates agent artifact and forces clean live_rescan fallback
    (data_dir / "latest_audit_cache.json").unlink(missing_ok=True)
    art_payload["db_sha256"] = "0" * 64
    artifact_path.write_text(json.dumps(art_payload), encoding="utf-8")
    proc2 = subprocess.run(
        [sys.executable, "-u", str(plugin_server), "--data-dir", str(data_dir)],
        input=reqs,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    by_id2 = {r["id"]: r for r in (json.loads(ln) for ln in proc2.stdout.splitlines() if ln.strip())}
    state2 = by_id2[2]["result"]["structuredContent"]
    assert state2["telemetry_source"] == "live_rescan"


# --- CLUSTER-08 skill seniority triage -------------------------------------------------------------

_SENIORITY_FIELDS = ("seniority_tier", "seniority_confirmed_by", "seniority_confirmed_at")


def _sandbox_graph(tmp_path: Path) -> tuple[Path, Path]:
    sandbox_db = tmp_path / "augmented_skills_graph.sqlite"
    sandbox_ledger = tmp_path / "master_skills_arsenal_ledger.json"
    src_db = (REPO_ROOT / DEFAULT_GRAPH_REL) if (REPO_ROOT / DEFAULT_GRAPH_REL).is_file() else (REPO_ROOT.parent.parent / DEFAULT_GRAPH_REL)
    shutil.copy2(src_db, sandbox_db)
    shutil.copy2(REPO_ROOT / DEFAULT_LEDGER_REL, sandbox_ledger)
    # Start from the untagged state, so each test confirms only the tiers it names.
    ledger = json.loads(sandbox_ledger.read_text(encoding="utf-8"))
    for rows in ledger.values():
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    for field in _SENIORITY_FIELDS:
                        row.pop(field, None)
    sandbox_ledger.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with sqlite3.connect(sandbox_db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(c03_skill_selection_features)")}
        if set(_SENIORITY_FIELDS) <= cols:
            conn.execute(
                "UPDATE c03_skill_selection_features "
                "SET seniority_tier = '', seniority_confirmed_by = '', seniority_confirmed_at = ''"
            )
    return sandbox_db, sandbox_ledger


def _seniority_cluster(report: dict) -> dict:
    return next(c for c in report["hitl_clusters"] if c["cluster_id"] == SKILL_SENIORITY_CLUSTER_ID)


def test_seniority_proposals_load_and_reject_malformed_files(tmp_path: Path) -> None:
    proposals = load_skill_seniority_proposals(REPO_ROOT / DEFAULT_SENIORITY_PROPOSALS_REL)
    assert len(proposals) > 0
    assert {p["proposed_tier"] for p in proposals.values()} == {"executive", "hands_on"}
    assert load_skill_seniority_proposals(tmp_path / "absent.json") == {}
    payload = json.loads((REPO_ROOT / DEFAULT_SENIORITY_PROPOSALS_REL).read_text(encoding="utf-8"))
    for broken in (
        {**payload, "schema_version": "other.v0"},
        {**payload, "proposals": [{**payload["proposals"][0], "proposed_tier": "senior"}]},
        {**payload, "proposals": [{**payload["proposals"][0], "reason": ""}]},
        {**payload, "proposals": [payload["proposals"][0], payload["proposals"][0]]},
    ):
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(ValueError):
            load_skill_seniority_proposals(bad)


def test_seniority_cluster_lists_each_unconfirmed_eligible_skill_with_its_proposal(tmp_path: Path) -> None:
    sandbox_db, _ledger = _sandbox_graph(tmp_path)
    proposals_payload = json.loads((REPO_ROOT / DEFAULT_SENIORITY_PROPOSALS_REL).read_text(encoding="utf-8"))
    by_id = {p["skill_id"]: p for p in proposals_payload["proposals"]}
    executive_id = next(sid for sid, p in sorted(by_id.items()) if p["proposed_tier"] == "executive")

    before = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    cluster = _seniority_cluster(before)
    assert cluster["severity"] == "P2"
    assert cluster["requires_isolated_scrutiny"] is True
    assert cluster["item_count"] == len(cluster["items"]) == len(by_id)
    item = next(it for it in cluster["items"] if it["skill_id"] == executive_id)
    assert item["node_id"] == executive_id
    assert item["proposed_tier"] == "executive" and item["proposed_tier_label"] == "Executive capability"
    assert item["reason"] == by_id[executive_id]["reason"]
    scan = before["scanners"]["skill_seniority_triage"]
    assert scan["eligible_without_proposal"] == [] and scan["stale_proposal_ids"] == []
    assert before["baseline_counts"]["skill_seniority_pending_count"] == len(by_id)

    # A confirmed tier in the graph takes the skill out of the queue.
    with sqlite3.connect(sandbox_db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(c03_skill_selection_features)")}
        for col in _SENIORITY_FIELDS:
            if col not in cols:
                conn.execute(f"ALTER TABLE c03_skill_selection_features ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "UPDATE c03_skill_selection_features SET seniority_tier = 'executive', seniority_confirmed_by = 'operator', "
            "seniority_confirmed_at = '2026-12-16T12:00:00Z' WHERE skill_id = ?",
            (executive_id,),
        )
    after = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    assert after["baseline_counts"]["skill_seniority_pending_count"] == len(by_id) - 1
    assert after["baseline_counts"]["skill_seniority_confirmed_count"] == 1
    assert executive_id not in {it["skill_id"] for it in _seniority_cluster(after)["items"]}

    # A proposal for a skill that is not eligible is reported as stale, never queued.
    small = tmp_path / "proposals.json"
    small.write_text(
        json.dumps({**proposals_payload, "proposals": [by_id[executive_id], {**by_id[executive_id], "skill_id": "skill_not_in_graph"}]}),
        encoding="utf-8",
    )
    narrowed = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db, seniority_proposals_path=small)
    narrowed_scan = narrowed["scanners"]["skill_seniority_triage"]
    assert narrowed_scan["stale_proposal_ids"] == ["skill_not_in_graph"]
    assert len(narrowed_scan["eligible_without_proposal"]) == len(by_id) - 1
    assert not any(c["cluster_id"] == SKILL_SENIORITY_CLUSTER_ID for c in narrowed["hitl_clusters"])


@cold_graph_build
def test_seniority_apply_writes_operator_provenance_to_ledger_and_graph(tmp_path: Path) -> None:
    sandbox_db, sandbox_ledger = _sandbox_graph(tmp_path)
    before_ledger = json.loads(sandbox_ledger.read_text(encoding="utf-8"))
    pending_before = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)["baseline_counts"][
        "skill_seniority_pending_count"
    ]
    executive_id = "skill_operating_model_for_agentic_ai"
    hands_on_id = "skill_runtime_gate_mesh_design"
    skipped_id = "skill_context_engineering"
    receipt = apply_graph_hygiene_remediation(
        repo_root=REPO_ROOT,
        db_path=sandbox_db,
        ledger_path=sandbox_ledger,
        apply_changes=True,
        backup_dir=tmp_path / "backups",
        run_judge_gate=False,
        decisions_payload={
            "items": {
                f"{SKILL_SENIORITY_CLUSTER_ID}::{executive_id}": {
                    "cluster_id": SKILL_SENIORITY_CLUSTER_ID,
                    "action_kind": "set_skill_seniority_executive",
                    "decision": "APPROVE",
                    "params": {"skill_id": executive_id},
                },
                # A bare approval takes the item's proposed tier (hands-on for this skill).
                f"{SKILL_SENIORITY_CLUSTER_ID}::{hands_on_id}": {"cluster_id": SKILL_SENIORITY_CLUSTER_ID, "decision": "APPROVE"},
                f"{SKILL_SENIORITY_CLUSTER_ID}::{skipped_id}": {"cluster_id": SKILL_SENIORITY_CLUSTER_ID, "decision": "SKIP"},
            }
        },
    )
    assert receipt["status"] == "PASS"
    after_ledger = json.loads(sandbox_ledger.read_text(encoding="utf-8"))

    def _rows(ledger: dict, sid: str) -> list[dict]:
        out = [n for n in ledger["graph_nodes"] if n.get("node_id") == sid]
        for key, rows in ledger.items():
            if isinstance(rows, list) and key != "graph_nodes":
                out.extend(r for r in rows if isinstance(r, dict) and r.get("skill_id") == sid)
        return out

    for sid, tier in ((executive_id, "executive"), (hands_on_id, "hands_on")):
        rows = _rows(after_ledger, sid)
        assert len(rows) >= 2
        for row in rows:
            assert row["seniority_tier"] == tier
            assert row["seniority_confirmed_by"] == "operator"
            assert row["seniority_confirmed_at"]
        # The tag never rewrites the skill's own wording.
        for before_row, after_row in zip(_rows(before_ledger, sid), rows):
            for field in ("label", "description", "skill_label", "evidence_text"):
                assert before_row.get(field) == after_row.get(field)
    assert all(not row.get("seniority_tier") for row in _rows(after_ledger, skipped_id))

    with sqlite3.connect(sandbox_db) as conn:
        got = dict(
            conn.execute(
                "SELECT skill_id, seniority_tier FROM c03_skill_selection_features WHERE seniority_confirmed_by = 'operator'"
            ).fetchall()
        )
    assert got == {executive_id: "executive", hands_on_id: "hands_on"}
    post = run_graph_hygiene_audit(repo_root=REPO_ROOT, db_path=sandbox_db)
    assert post["baseline_counts"]["skill_seniority_pending_count"] == pending_before - 2
    assert post["baseline_counts"]["skill_seniority_confirmed_count"] == 2


@pytest.mark.parametrize(("allowed", "passes"), [((), False), (("openai",), True)], ids=["plugin_1_4_1", "plugin_1_4_2"])
def test_openai_cli_only_promotion_jury_follows_the_plugin_same_family_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allowed: tuple[str, ...], passes: bool
) -> None:
    """Two independent OpenAI CLI calls PASS only when core-governance counts a second openai call as an opinion."""
    assert _ghj.MIN_JURY_OPINIONS == 2
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", allowed, raising=False)
    receipt = _ghj.evaluate_hygiene_promotion_jury_v3(
        diff_packet={"approved_clusters": [], "applied_deltas": {}},
        repo_root=REPO_ROOT,
        receipt_path=tmp_path / "judge" / "receipt.json",
        artifact_path=tmp_path / "judge" / "artifact.json",
        call_fn=_hermetic_pass_judge_fn,
    )
    assert receipt["independent_judge_calls"] == 2
    assert receipt["judge_model_families"] == ["openai"]
    assert receipt["jury_opinions"] == (2 if passes else 1)
    assert receipt["passed"] is passes and receipt["status"] == ("PASS" if passes else "FAIL")
