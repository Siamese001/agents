"""Integration and sandbox unit tests for the 10-Dimension SSOT & Centralization Boundary Auditor (Wave 3)."""

from __future__ import annotations

import json
from pathlib import Path

from tools.ssot_boundary_auditor import REPO_ROOT, run_ssot_boundary_audit
from tools.validate_sidecar_separation import (
    DEFAULT_SIDECARS_ROOT,
    EXPECTED_AGENTS_SIDECARS,
    validate_sidecar_separation,
)
from tools.validate_turn_gates import REQUIRED_AGENTS_HEADERS, REQUIRED_TIER1_TOOLS


def _create_clean_sandbox(sandbox: Path) -> None:
    prompts_dir = sandbox / "automations" / "prompts"
    prompts_dir.mkdir(parents=True)
    for md_file in (REPO_ROOT / "automations" / "prompts").glob("*.md"):
        (prompts_dir / md_file.name).write_text(md_file.read_text(encoding="utf-8"), encoding="utf-8")

    tools_dir = sandbox / "tools"
    tools_dir.mkdir(parents=True)
    for ep in set(REQUIRED_TIER1_TOOLS) | {
        "storage_worktree_hygiene.py",
        "ssot_boundary_auditor.py",
        "ssot_sprawl_scanner.py",
        "ssot_hardcoding_scanner.py",
        "agent_runtime_auditor.py",
        "e2e_functionality_auditor.py",
        "retrieval_surface_auditor.py",
        "audit_qrels_coverage.py",
        "audit_resume_fact_provenance.py",
        "verify_graph_integrity_and_embeddings.py",
        "lint_prompt_validator_vocab_symmetry.py",
        "lint_apps_rg_domain_literals.py",
        "lint_no_jd_overfitting.py",
        "validate_eval_rubrics.py",
        "run_eval_flywheel_cycle.py",
        "audit_eval_construct_validity.py",
        "verify_fix_eval_pinning.py",
        "audit_governance_harmonization.py",
        "cost_token_budget_auditor.py",
        "testing_gaps_auditor.py",
        "audit_mock_reachability.py",
        "verify_main_readiness.py",
        "validate_sidecar_separation.py",
        "render_automation_catalog.py",
        "run_drift_gate.py",
        "validate_turn_gates.py",
        "zero_bugfix_constraint_gate.py",
        "hook_dispatch.py",
    }:
        (tools_dir / ep).write_text("# validate_word_budget_gate\n", encoding="utf-8")

    for spec in EXPECTED_AGENTS_SIDECARS.values():
        for rel_entry in (spec.get("deterministic_entrypoint"), *(spec.get("secondary_entrypoints") or ())):
            rel_str = str(rel_entry or "").strip()
            if not rel_str:
                continue
            target = sandbox / rel_str
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.write_text("# validate_word_budget_gate\n", encoding="utf-8")

    (sandbox / "pytest.ini").write_text("[pytest]\naddopts = --timeout=180\n", encoding="utf-8")
    (sandbox / "docs" / "architecture").mkdir(parents=True)
    (sandbox / "docs" / "refactoring-wave-protocol.md").write_text("# Wave Protocol\n", encoding="utf-8")
    (sandbox / "docs" / "architecture" / "skills_graph_asymmetric_granularity_adr.md").write_text(
        "# ADR\n", encoding="utf-8"
    )

    (sandbox / ".mcp.json").write_text(json.dumps({"mcpServers": {"filesystem": {"command": "npx"}}}), encoding="utf-8")
    (sandbox / ".agents" / "rules").mkdir(parents=True)
    for rule_name in (
        "conformance-map.md",
        "output-brevity-governance.md",
        "pr-governance.md",
        "hitl-decisions.md",
        "constitutional.md",
    ):
        (sandbox / ".agents" / "rules" / rule_name).write_text(
            f"---\ntrigger: model_decision\ndescription: Clean sandbox rule {rule_name}.\n---\n\n# {rule_name}\n",
            encoding="utf-8",
        )
    (sandbox / ".agents" / "rules" / "sidecar-automation-routing.md").write_text(
        (REPO_ROOT / ".agents" / "rules" / "sidecar-automation-routing.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    (sandbox / ".agents" / "skills" / "demo").mkdir(parents=True)
    (sandbox / ".agents" / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Short skill.\n---\n# Demo\n",
        encoding="utf-8",
    )
    (sandbox / ".agents" / "hooks.json").write_text(
        (REPO_ROOT / ".agents" / "hooks.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (sandbox / ".antigravity").mkdir()
    boundary_raw = (REPO_ROOT / ".antigravity" / "runtime-boundary.json").read_text(encoding="utf-8")
    (sandbox / ".antigravity" / "runtime-boundary.json").write_text(boundary_raw, encoding="utf-8")
    for sub in json.loads(boundary_raw).get("allowedSubsystems", []):
        if isinstance(sub, str):
            (sandbox / sub).mkdir(parents=True, exist_ok=True)

    headers_md = "\n\n".join(f"## {h}" for h in REQUIRED_AGENTS_HEADERS)
    (sandbox / "AGENTS.md").write_text(
        f"# Agents\n\nZero Blast-Radius Ceiling\n\n{headers_md}\n",
        encoding="utf-8",
    )

    gov_dir = sandbox / "config" / "governance"
    gov_dir.mkdir(parents=True, exist_ok=True)
    (sandbox / "config" / "provider_profiles.yaml").write_text(
        (REPO_ROOT / "config" / "provider_profiles.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (sandbox / "config" / "model_catalog.json").write_text(
        (REPO_ROOT / "config" / "model_catalog.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (gov_dir / "centralization_registry.yaml").write_text(
        "version: '1.0.0'\n"
        "domain_threshold_owners:\n"
        "  resume_executive_summary_shape:\n"
        "    canonical_symbols:\n"
        "      EXEC_SUMMARY_MAX_WORDS: 150\n"
        "      EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE: 45\n",
        encoding="utf-8",
    )
    policy_text = (REPO_ROOT / "config" / "governance" / "policy_registry.yaml").read_text(encoding="utf-8")
    (gov_dir / "policy_registry.yaml").write_text(policy_text, encoding="utf-8")
    import yaml  # type: ignore

    for pol in (yaml.safe_load(policy_text) or {}).get("policies", []):
        if not isinstance(pol, dict):
            continue
        for key in ("enforcer", "rule_reference"):
            rel = str(pol.get(key) or "").strip()
            if not rel or (sandbox / rel).exists():
                continue
            target = sandbox / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.suffix == ".md":
                if rel.startswith(".agents/rules/"):
                    target.write_text(
                        f"---\ntrigger: model_decision\ndescription: Sandbox rule {target.name}.\n---\n\n# {target.name}\n",
                        encoding="utf-8",
                    )
                elif target.name == "SKILL.md":
                    target.write_text(
                        f"---\nname: {target.parent.name}\ndescription: Short sandbox skill.\n---\n# {target.parent.name}\n",
                        encoding="utf-8",
                    )
                else:
                    target.write_text(f"# {target.name}\n", encoding="utf-8")
            else:
                target.write_text("# sandbox stub\n", encoding="utf-8")


def test_clean_sandbox_passes_all_ten_dimensions(tmp_path: Path) -> None:
    sandbox = tmp_path / "clean_repo"
    _create_clean_sandbox(sandbox)

    rep = run_ssot_boundary_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT)
    assert rep["is_clean"] is True, rep
    assert rep["status"] == "PASS"
    assert len(rep["dimension_status"]) == 10
    assert all(v == "PASS" for v in rep["dimension_status"].values())
    assert rep["total_centralization_defects"] == 0


def test_fault_injected_sandbox_fails_dims_7_to_10(tmp_path: Path) -> None:
    sandbox = tmp_path / "dirty_repo"
    _create_clean_sandbox(sandbox)

    # Dim 7: Multi-folder sprawl (60 vs 150 in rg_style_profile.yaml)
    rg_dir = sandbox / "resume_graph_engine" / "src" / "apps_rg"
    rg_dir.mkdir(parents=True)
    (rg_dir / "rg_style_profile.yaml").write_text(
        "section_style:\n  summary:\n    max_words: 60\n",
        encoding="utf-8",
    )

    # Dim 8: Policy registry bypass
    (sandbox / "tools" / "hook_dispatch.py").write_text("# missing live word budget call\n", encoding="utf-8")

    # Dim 9: Hardcoded threshold literal + unassigned split
    exec_dir = rg_dir / "runtime" / "sections" / "executive_summary"
    exec_dir.mkdir(parents=True)
    (exec_dir / "policy.py").write_text(
        "class VoiceRepairPolicy:\n"
        "    max_sentence_length: int = 35\n"
        "def check(s: str) -> None:\n"
        "    s.split()\n",
        encoding="utf-8",
    )

    # Dim 10: Prompt-to-code parity drift
    (exec_dir / "word_budget_repair.py").write_text(
        'PROMPT = "Rewrite at 105-120 words."\n',
        encoding="utf-8",
    )

    rep = run_ssot_boundary_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT)
    assert rep["is_clean"] is False
    assert rep["status"] == "FAIL"
    assert rep["dimension_status"]["dim_7_multi_folder_config_sprawl"] == "FAIL"
    assert rep["dimension_status"]["dim_8_policy_registry_synchronization"] == "FAIL"
    assert rep["dimension_status"]["dim_9_unowned_hardcoded_thresholds"] == "FAIL"
    assert rep["dimension_status"]["dim_10_prompt_to_code_numeric_parity"] == "FAIL"
    assert rep["total_centralization_defects"] >= 4


def test_revamped_ssot_prompt_passes_sidecar_separation_and_shared_contract() -> None:
    res = validate_sidecar_separation(repo_root=REPO_ROOT, sidecars_root=DEFAULT_SIDECARS_ROOT)
    assert res["status"] == "PASS", res["violations"]
    assert res["is_clean"] is True
    prompt_text = (REPO_ROOT / "automations" / "prompts" / "agents_architecture_cost_agent.md").read_text(encoding="utf-8")
    assert "10-Dimension" in prompt_text
    assert "ssot_sprawl_scanner.py" in prompt_text
    assert "ssot_hardcoding_scanner.py" in prompt_text
    assert "centralization_registry.yaml" in prompt_text


def test_include_ratchet_backlog_blocks_zero_defect_fast_exit_when_ratchets_exist(tmp_path: Path) -> None:
    sandbox = tmp_path / "ratchet_repo"
    _create_clean_sandbox(sandbox)
    (sandbox / "config" / "governance" / "env_lookup_ratchet.json").write_text(
        json.dumps({"schema_version": "1.0.0", "file_counts": {"resume_graph_engine/src/apps_rg/bare_pipeline.py": 5}}),
        encoding="utf-8",
    )

    rep_default = run_ssot_boundary_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT)
    assert rep_default["is_clean"] is True
    assert rep_default["status"] == "PASS"
    assert rep_default["ratchet_backlog"]["env_lookup_ratchet_files"] == 1

    rep_backlog = run_ssot_boundary_audit(
        repo_root=sandbox,
        sidecars_root=DEFAULT_SIDECARS_ROOT,
        include_ratchet_backlog=True,
    )
    assert rep_backlog["is_clean"] is False
    assert rep_backlog["status"] == "BACKLOG_ACTION_REQUIRED"
    assert rep_backlog["ratchet_backlog"]["total_backlog_items"] == 1


def test_live_provider_profiles_registry_sync_and_r1b_env_centralization() -> None:
    import yaml  # type: ignore
    from apps_rg.runtime.validators.executive_summary_x2 import (
        EXEC_SUMMARY_MAX_SENTENCES,
        EXEC_SUMMARY_MAX_WORDS,
        EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE,
        EXEC_SUMMARY_MIN_SENTENCES,
    )
    from tools.ssot_hardcoding_scanner import scan_ast_hygiene_and_env_sprawl
    from tools.ssot_sprawl_scanner import scan_cross_format_bound_drift, scan_shadow_config_drift

    assert scan_shadow_config_drift(REPO_ROOT) == []

    reg = yaml.safe_load((REPO_ROOT / "config" / "governance" / "centralization_registry.yaml").read_text(encoding="utf-8"))
    syms = reg["domain_threshold_owners"]["resume_executive_summary_shape"]["canonical_symbols"]
    assert syms["EXEC_SUMMARY_MAX_WORDS"] == EXEC_SUMMARY_MAX_WORDS
    assert syms["EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE"] == EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE
    assert syms["EXEC_SUMMARY_MIN_SENTENCES"] == EXEC_SUMMARY_MIN_SENTENCES
    assert syms["EXEC_SUMMARY_MAX_SENTENCES"] == EXEC_SUMMARY_MAX_SENTENCES

    bound_drifts = scan_cross_format_bound_drift(REPO_ROOT)
    drifted_files = {f["file"] for f in bound_drifts}
    assert "resume_graph_engine/src/apps_rg/rg_output_schema.json" not in drifted_files
    assert "resume_graph_engine/src/apps_rg/rg_style_profile.yaml" not in drifted_files
    assert "resume_graph_engine/src/apps_rg/prompt_assembly/section_contracts/executive_summary_contract.yaml" not in drifted_files

    ratchet = json.loads((REPO_ROOT / "config" / "governance" / "env_lookup_ratchet.json").read_text(encoding="utf-8"))
    file_counts = ratchet.get("file_counts", {})
    assert file_counts == {}
    assert not any(k.startswith("resume_graph_engine/src/apps_rg/cache/") for k in file_counts)

    hygiene = scan_ast_hygiene_and_env_sprawl(REPO_ROOT)
    flagged_files = {f["file"] for f in hygiene}
    assert "resume_graph_engine/src/apps_rg/__main__.py" not in flagged_files
    assert not any(p.startswith("resume_graph_engine/src/apps_rg/cache/") for p in flagged_files)


def test_canonical_symlinks_zero_ratchet_backlog_and_reject_broken_or_misdirected_links(tmp_path: Path) -> None:
    import os
    from tools.check_config_ssot_drift import analyze_drift
    from tools.ssot_sprawl_scanner import scan_shadow_config_drift

    sandbox = tmp_path / "symlink_repo"
    _create_clean_sandbox(sandbox)

    canon_cfg = sandbox / "config" / "token_budget.yaml"
    canon_cfg.write_text("max_tokens: 4096\n", encoding="utf-8")
    shadow_cfg = sandbox / "resume_graph_engine" / "config" / "token_budget.yaml"
    shadow_cfg.parent.mkdir(parents=True, exist_ok=True)
    shadow_cfg.symlink_to(os.path.relpath(canon_cfg, shadow_cfg.parent))

    rep_ok = run_ssot_boundary_audit(
        repo_root=sandbox,
        sidecars_root=DEFAULT_SIDECARS_ROOT,
        include_ratchet_backlog=True,
    )
    assert rep_ok["is_clean"] is True, rep_ok
    assert rep_ok["ratchet_backlog"]["total_backlog_items"] == 0
    drift_ok = analyze_drift(sandbox)
    assert "token_budget.yaml" in drift_ok["canonical_symlinks"]
    assert drift_ok["identical"] == []

    # Misdirected symlink must fail closed in both analyze_drift and scan_shadow_config_drift
    rogue_target = sandbox / "config" / "other.yaml"
    rogue_target.write_text("max_tokens: 999\n", encoding="utf-8")
    shadow_cfg.unlink()
    shadow_cfg.symlink_to(os.path.relpath(rogue_target, shadow_cfg.parent))
    assert "token_budget.yaml" in analyze_drift(sandbox)["unallowlisted_differing"]
    assert any(f["category"] == "SHADOW_CONFIG_DRIFT" for f in scan_shadow_config_drift(sandbox))

    # Broken symlink must also fail closed
    rogue_target.unlink()
    assert "token_budget.yaml" in analyze_drift(sandbox)["unallowlisted_differing"]
    assert any(f["category"] == "SHADOW_CONFIG_DRIFT" for f in scan_shadow_config_drift(sandbox))


def test_live_repository_passes_include_ratchet_backlog_zero_defect_gate() -> None:
    rep = run_ssot_boundary_audit(
        repo_root=REPO_ROOT,
        sidecars_root=DEFAULT_SIDECARS_ROOT,
        include_ratchet_backlog=True,
    )
    assert rep["is_clean"] is True, rep["ratchet_backlog"]
    assert rep["status"] == "PASS"
    assert rep["ratchet_backlog"]["total_backlog_items"] == 0
