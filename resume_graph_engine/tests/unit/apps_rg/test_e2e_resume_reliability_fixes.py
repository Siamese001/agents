"""Regression tests for end-to-end resume reliability fixes (Waves 1-4)."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from apps_rg.fact_inventory.candidate_fact_ledger import (
    default_ledger_path,
    default_taxonomy_path,
    load_master_candidate_fact_ledger,
    load_master_role_family_taxonomy,
)
from apps_rg.fact_inventory.skills_graph.materializer import (
    materialize_augmented_skills_graph_sqlite,
)
from apps_rg.runtime.c03_graph_sqlite_context import assemble_c03_graph_sqlite_context
from apps_rg.runtime.env_bootstrap import temporary_env_override
from apps_rg.runtime.judges import x1d_ide_cli as ide_cli
from apps_rg.runtime.orchestration.patch_run import (
    resolve_patch_lane_timeout_s,
    resolve_patch_run_timeout_s,
)
from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers.wallclock_http_guard import (
    SECTION_RUN_BUDGET_ENV,
    WHOLE_RUN_DEADLINE_ENV,
    start_post_research_section_deadline_env,
    start_reserved_patch_deadline_env,
)
from apps_rg.runtime.section_graph_skills_proof_pool import (
    allocate_section_facts_from_graph_substrate,
)
from apps_rg.runtime.sections.ibm_bullets_graph_evidence import (
    IBM_BULLETS_MIN_PHASE2_FACTS,
    IBM_PHASE2_CAREER_TRACK,
)
from apps_rg.runtime.sections.unify_role_episode_evidence import (
    UNIFY_BULLET_SLOT_IDS,
    attach_role_episode_bundles_to_proof_pool_metadata,
    format_unify_role_episode_evidence_pack,
)
from apps_rg.runtime.validators.headline_x2 import run_headline_x2_gates
from apps_rg.runtime.validators.ibm_x2.metric_and_overlap_checks import (
    _ibm_metric_anchors_on_assigned_bullets,
)

REPO = Path(__file__).resolve().parents[3]


def test_wave1_preflight_and_generation_auto_discover_the_app_bundled_openai_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no OPENAI_CLI_BIN, preflight finds the ChatGPT app's bundled OpenAI CLI (a default candidate)."""
    from infrastructure.sdks_mcps import openai_cli_transport as shared_openai_cli

    fake_openai_cli = tmp_path / "codex"
    fake_openai_cli.write_text("#!/bin/sh\necho codex-cli 0.180.0\n", encoding="utf-8")
    fake_openai_cli.chmod(0o755)

    monkeypatch.setattr(shared_openai_cli, "default_openai_cli_bin_candidates", lambda: (str(fake_openai_cli),))
    monkeypatch.delenv("OPENAI_CLI_BIN", raising=False)

    env = {
        "APPS_RG_JUDGE_TRANSPORT": "ide_cli",
        "APPS_RG_GENERATION_TRANSPORT": "ide_cli",
    }
    receipt = ide_cli.verify_ide_cli_preflight(env)
    assert receipt["ide_cli_active"] is True
    assert receipt["cli_bin"] == str(fake_openai_cli)
    assert set(receipt["verified_models"]) == set(ide_cli.pinned_ide_models_for_preflight(env)["judges"])
    # No explicit binary: generation leaves the choice to the transport, which finds the same bundled CLI.
    assert icg._resolved_openai_cli_bin(env) is None
    assert ide_cli.ide_cli_unavailable_reason(env) == ""
    assert icg.ide_cli_generation_unavailable_reason(env) == ""

    # Negative witness: no env var and no installed CLI fails closed with a reason, never a silent pass.
    monkeypatch.setattr(shared_openai_cli, "default_openai_cli_bin_candidates", lambda: (str(tmp_path / "missing_openai_cli"),))
    assert ide_cli._resolve_cli_bin_path(env) == ""
    assert "OpenAI CLI not found" in ide_cli.ide_cli_unavailable_reason(env)
    with pytest.raises(ide_cli.IdeCliJudgeConfigError, match="IDE CLI preflight failed"):
        ide_cli.verify_ide_cli_preflight(env)


def test_wave1_c03_sqlite_all_role_family_projections_have_pillars(tmp_path: Path) -> None:
    db = tmp_path / "augmented_skills_graph.sqlite"
    materialize_augmented_skills_graph_sqlite(repo_root=REPO, db_path=db)
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT role_family_id, targeting_keywords FROM role_family_projection ORDER BY role_family_id"
        ).fetchall()
    assert len(rows) >= 21
    empties = [rf for rf, kw in rows if not json.loads(kw or "[]")]
    assert empties == [], f"Empty targeting_keywords in role_family_projection: {empties}"

    for rf in (
        "HEALTHCARE_PAYER_DATA_AI",
        "DATA_ANALYTICS_LEADERSHIP",
        "PE_OPERATING_PARTNER_TRANSFORMATION",
    ):
        ctx = assemble_c03_graph_sqlite_context(
            role_family_key=rf,
            section_id="executive_summary",
            repo_root=REPO,
            db_path=db,
        )
        assert (ctx.get("context") or {}).get("pillars"), f"Expected pillars for {rf}"


def test_wave2_unify_reduced_slot_budget_preserves_frozen_bundle_binding() -> None:
    frozen_five_slot_map = {
        "bul_unify_001": "reb_unify_agentic_platform_architecture",
        "bul_unify_002": "reb_unify_enterprise_adoption_revenue",
        "bul_unify_003": "reb_unify_hyperscaler_joint_solution_architecture",
        "bul_unify_005": "reb_unify_partner_channel_cosell",
        "bul_unify_006": "reb_unify_platform_commercialization_leadership",
    }
    selected_plan = {
        "section_id": "unify_bullets",
        "role_family_key": "HEALTHCARE_PAYER_DATA_AI",
        "target_role_profile": "HEALTHCARE_PAYER_DATA_AI",
        "unify_bullet_slot_bundle_map_resolved": dict(frozen_five_slot_map),
        "facts": [
            {
                "fact_id": "bul_unify_002",
                "role_episode_bundle_id": "reb_unify_enterprise_adoption_revenue",
                "metric_outcome_ids": ["metric_unify_cfo_aligned_enterprise_adoption_5m_acv"],
            },
        ],
    }
    meta = attach_role_episode_bundles_to_proof_pool_metadata(
        {"selected_graph_evidence_plan": selected_plan},
        section_id="unify_bullets",
        repo_root=REPO,
    )
    resolved_map = meta["unify_bullet_slot_bundle_map_resolved"]
    assert set(resolved_map) == set(frozen_five_slot_map)
    for slot_id, bundle_id in frozen_five_slot_map.items():
        assert resolved_map[slot_id] == bundle_id

    pack = format_unify_role_episode_evidence_pack(
        {
            "selected_fact_plan": selected_plan,
            "proof_pool_metadata": meta,
            "target_role": "SVP - Chief AI Officer",
            "jd_text": "Healthcare system Chief AI Officer",
            "allowed_fact_ids": list(frozen_five_slot_map.keys()),
        },
        section_id="unify_bullets",
    )
    assert "reb_unify_enterprise_adoption_revenue" in pack
    assert "metric_unify_cfo_aligned_enterprise_adoption_5m_acv" in pack
    assert "bul_unify_004 | compose_one_bullet_from:" not in pack


def test_wave2_ibm_healthcare_allocation_and_reduced_slot_budget_x2() -> None:
    ledger_path = default_ledger_path(REPO)
    plan, _ordered, _allowed = allocate_section_facts_from_graph_substrate(
        ledger=load_master_candidate_fact_ledger(path=ledger_path),
        taxonomy=load_master_role_family_taxonomy(repo_root=REPO),
        section_id="ibm_bullets",
        target_company="Regional Health System",
        target_role="SVP - Chief AI Officer",
        jd_text="Healthcare payer and health system clinical AI governance and HIPAA analytics",
        briefing_text="",
        ledger_path=ledger_path,
        taxonomy_path=default_taxonomy_path(REPO),
    )
    facts = plan.get("facts") or []
    assert len(facts) >= IBM_BULLETS_MIN_PHASE2_FACTS
    assert all(str(f.get("career_track") or "") == IBM_PHASE2_CAREER_TRACK for f in facts)

    # Reduced 3-slot IBM allocation (bul_ibm_001..003) must not require unallocated bul_ibm_004.
    three_bullets = [
        {"bullet_id": "bul_ibm_001", "bullet_text": "Scaled analytics delivery driving 30% faster time to value."},
        {"bullet_id": "bul_ibm_002", "bullet_text": "Exceeded enterprise revenue target by 125% across regulated accounts."},
        {"bullet_id": "bul_ibm_003", "bullet_text": "Delivered BI modernization reducing reporting latency by 20%."},
    ]
    three_plan_facts = [
        {"fact_id": "bul_ibm_001", "metric_raw": "30%", "has_metric": True},
        {"fact_id": "bul_ibm_002", "metric_raw": "125%", "has_metric": True},
        {"fact_id": "bul_ibm_003", "metric_raw": "20%", "has_metric": True},
    ]
    ok, failures = _ibm_metric_anchors_on_assigned_bullets(three_bullets, plan_facts=three_plan_facts)
    assert ok is True, f"Unexpected failures for 3-slot IBM budget: {failures}"

    # Negative witness: when bul_ibm_004 IS allocated in plan_facts, missing it fails closed.
    four_plan_facts = [
        *three_plan_facts,
        {"fact_id": "bul_ibm_004", "metric_raw": "20%", "has_metric": True},
    ]
    ok_missing, fail_missing = _ibm_metric_anchors_on_assigned_bullets(
        three_bullets,
        plan_facts=four_plan_facts,
    )
    assert ok_missing is False
    assert "missing_bullet:bul_ibm_004" in fail_missing


def test_wave3_headline_name_token_uses_word_boundaries() -> None:
    resume_json = json.dumps({"candidate_name": "Amit Ayer", "header": {"name": "Amit Ayer"}})

    # Positive witness: "Payer" contains substring "ayer" but is NOT a personal name leak.
    gates_ok = run_headline_x2_gates(
        headline_line="Chief AI Officer | Regulated Healthcare Payer AI | Enterprise Governance | Cloud",
        parsed_output={"headline": "Chief AI Officer | Regulated Healthcare Payer AI | Enterprise Governance | Cloud"},
        claim_ledger=[],
        jd_text="Chief AI Officer healthcare payer",
        target_company="Health System",
        resume_support_blob=resume_json,
        employer_names_lower=["slalom", "unify", "ibm"],
        allowed_fact_ids=set(),
        runtime_generation_status="REAL_LLM",
        candidate_name_tokens=["amit", "ayer"],
    )
    by_id_ok = {g.gate_id: g for g in gates_ok}
    assert by_id_ok["x2_headline_no_candidate_name_tokens"].pass_ is True

    # Negative witnesses: standalone personal name tokens still fail closed.
    for leaked_hl in (
        "Amit Ayer | Chief AI Officer | Enterprise Governance | Cloud",
        "Ayer Enterprise AI | Chief AI Officer | Regulated Governance | Cloud",
    ):
        gates_bad = run_headline_x2_gates(
            headline_line=leaked_hl,
            parsed_output={"headline": leaked_hl},
            claim_ledger=[],
            jd_text="Chief AI Officer",
            target_company="Health System",
            resume_support_blob=resume_json,
            employer_names_lower=["slalom", "unify", "ibm"],
            allowed_fact_ids=set(),
            runtime_generation_status="REAL_LLM",
            candidate_name_tokens=["amit", "ayer"],
        )
        by_id_bad = {g.gate_id: g for g in gates_bad}
        assert by_id_bad["x2_headline_no_candidate_name_tokens"].pass_ is False


def test_wave3_judge_packet_builders_preserve_full_raw_chunk() -> None:
    for rel in (
        "src/apps_rg/runtime/sections/role_episode/x2_gates.py",
        "src/apps_rg/runtime/sections/competencies_lane_execution.py",
        "src/apps_rg/runtime/sections/unify_bullets/stage_generation.py",
        "src/apps_rg/runtime/sections/role_narrative_v2/contract_emitter.py",
    ):
        src = (REPO / rel).read_text(encoding="utf-8")
        assert 'raw_chunk") or "")[:1500]' not in src, f"Truncated raw_chunk slice remains in {rel}"


def test_wave4_post_research_deadline_and_reserved_patch_budget() -> None:
    with temporary_env_override({WHOLE_RUN_DEADLINE_ENV: None, SECTION_RUN_BUDGET_ENV: "420.0"}):
        started = start_post_research_section_deadline_env()
        assert WHOLE_RUN_DEADLINE_ENV in started
        rem = float(started[WHOLE_RUN_DEADLINE_ENV]) - time.monotonic()
        assert 410.0 <= rem <= 425.0

    # Caller-pinned deadline must not be overwritten.
    pinned = f"{time.monotonic() + 99.0:.6f}"
    with temporary_env_override({WHOLE_RUN_DEADLINE_ENV: pinned, SECTION_RUN_BUDGET_ENV: "420.0"}):
        assert start_post_research_section_deadline_env() == {}

    # Even after an expired Phase-1 deadline, reserved patch deadline grants full repair budget.
    expired = f"{time.monotonic() - 10.0:.6f}"
    with temporary_env_override({WHOLE_RUN_DEADLINE_ENV: expired}):
        patch_env = start_reserved_patch_deadline_env(240.0)
        with temporary_env_override(patch_env):
            assert resolve_patch_run_timeout_s() >= 235.0
            assert resolve_patch_lane_timeout_s() >= 235.0
