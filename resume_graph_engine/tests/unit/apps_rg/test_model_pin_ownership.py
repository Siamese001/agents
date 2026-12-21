"""P0 model-pin ownership and forbidden-runtime regression gates."""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import yaml

from apps_rg.runtime.judges import executive_summary_x1d
from apps_rg.runtime.model_pin_ownership import (
    MODEL_CATALOG_PATH,
    PROVIDER_PROFILES_PATH,
    assert_model_pin_ownership,
    build_active_model_manifest,
)
from apps_rg.runtime.section_judge_policy import REQUIRED_JUDGE_PROVIDER_KEYS
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

_REPO_ROOT = Path(__file__).resolve().parents[3]

_PAIRING = load_openai_cli_judge_pairing(PROVIDER_PROFILES_PATH)

_MODEL_LITERAL_CONTRACT_TESTS = {
    "tests/end_to_end/test_judge_v3_resume_sections_and_coherence_e2e.py",
    "tests/unit/apps_research/test_apps_rg_targeting_brief_prompt.py",
    "tests/unit/apps_research/test_model_pin_governance.py",
    "tests/unit/apps_rg/runtime/judges/test_blind_cross_family_ide_judges.py",
    "tests/unit/apps_rg/runtime/judges/test_cli_writer_agy_judge_routing.py",
    "tests/unit/apps_rg/runtime/providers/test_cli_drafting_generation.py",
    "tests/unit/apps_rg/runtime/providers/test_keyless_ide_cli_only.py",
    "tests/unit/apps_rg/test_bare_pipeline_modes.py",
    "tests/unit/apps_rg/test_executive_summary_altitude_regression.py",
    "tests/unit/apps_rg/test_executive_summary_v2_engine.py",
    "tests/unit/apps_rg/test_full_resume_llm_coherence.py",
    "tests/unit/apps_rg/test_full_run_section_status.py",
    "tests/unit/apps_rg/test_ide_cli_generation_provider.py",
    "tests/unit/apps_rg/test_judge_healing_and_cold_sla.py",
    "tests/unit/apps_rg/test_judge_models_ssot.py",
    "tests/unit/apps_rg/test_model_capabilities.py",
    "tests/unit/apps_rg/test_model_pin_ownership.py",
    "tests/unit/apps_rg/test_model_registry.py",
    "tests/unit/apps_rg/test_provider_gateway_wave10.py",
    "tests/unit/apps_rg/test_registry_parity.py",
    "tests/unit/apps_rg/test_section_judge_policy.py",
    "tests/unit/apps_rg/test_section_model_limits_ssot.py",
    "tests/unit/apps_rg/test_section_model_ssot_resolver.py",
    "tests/unit/apps_rg/test_vendor_guard_and_writer_routing.py",
    "tests/unit/apps_rg/test_wave5_fast_cache_and_section_cache.py",
    "tests/unit/apps_rg/test_x1d_ide_cli_adapter.py",
}


def test_model_pin_ownership_contract_passes() -> None:
    assert_model_pin_ownership()


def test_proof_registry_is_gemini_and_openai_only() -> None:
    assert set(executive_summary_x1d.PROVIDERS) == set(REQUIRED_JUDGE_PROVIDER_KEYS)
    assert set(REQUIRED_JUDGE_PROVIDER_KEYS) == {"slot1_judge", "openai_chatgpt"}


def test_claude_transport_cannot_execute_as_proof_judge() -> None:
    source_path = Path(executive_summary_x1d.__file__)
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_call_anthropic"
    ]
    assert calls == []
    assert "anthropic_claude" not in executive_summary_x1d.PROVIDERS


def test_claude_selectors_remain_separate_from_proof_judges() -> None:
    data = yaml.safe_load(PROVIDER_PROFILES_PATH.read_text(encoding="utf-8"))
    selectors = data["selector_models"]
    for selector_role in (
        "competencies_graph_pool_selector",
        "employment_bullet_pool_selector",
    ):
        selector = selectors[selector_role]
        assert selector["provider_key"] == "anthropic_claude"
        assert selector["model"] == _PAIRING.selector().model
        assert selector["role"] == "advisory_selector"
        assert selector["review_after"] == "2026-11-07"
        assert selector["proof_eligible"] is False
    assert selectors["competencies_graph_pool_selector"]["reasoning_effort"] == "low"
    assert selectors["competencies_graph_pool_selector"]["owner"] == (
        "apps_rg.competencies_graph_pool"
    )
    assert selectors["employment_bullet_pool_selector"]["owner"] == (
        "apps_rg.employment_bullet_pool"
    )
    assert all("anthropic_claude" not in models for models in data["judge_models"].values())


def test_active_manifest_includes_governed_selectors_and_apps_research() -> None:
    manifest = build_active_model_manifest()
    by_role = {(row["app_id"], row["role_type"], row["role_id"]): row for row in manifest}
    competency_selector = by_role[
        ("apps_rg", "advisory_selector", "competencies_graph_pool_selector")
    ]
    assert competency_selector["provider_key"] == "anthropic_claude"
    assert competency_selector["model"] == _PAIRING.selector().model
    assert competency_selector["effort"] == _PAIRING.selector().effort == "low"
    assert competency_selector["owner"] == "apps_rg.competencies_graph_pool"
    assert competency_selector["proof_eligible"] is False
    assert competency_selector["endpoint"] == "openai_cli"
    # Keyless: the keyed Anthropic-limit backup pins (OpenAI HTTP) are retired.
    assert not [
        key
        for key in by_role
        if key[1] in {"advisory_selector_backup", "generator_backup"}
    ]
    assert (
        "apps_research",
        "generator",
        "company_brief_generation",
    ) in by_role
    research_generator = by_role[
        ("apps_research", "generator", "company_brief_generation")
    ]
    # The research brief is drafting: an approved Claude model on the Claude CLI.
    assert research_generator["model"] == "claude-sonnet-5-5"
    assert research_generator["effort"] == "medium"
    assert research_generator["endpoint"] == "claude_cli"
    # Both research judges and both apps_rg judge slots come from the one OpenAI CLI pairing (operator 12/20/2026:
    # gpt-6.2-sol everywhere; Slot 1 high on both tiers, Slot 2 medium), on the OpenAI CLI.
    judges = {
        (row["app_id"], row["role_id"]): (row["model"], row["effort"], row["endpoint"])
        for row in manifest
        if row["role_type"] == "proof_judge"
    }
    slot1, slot2 = _PAIRING.slot1("enhanced"), _PAIRING.slot2()
    assert judges == {
        ("apps_rg", "enhanced.slot1_judge"): (slot1.model, "high", "openai_cli"),
        ("apps_rg", "standard.slot1_judge"): (_PAIRING.slot1("standard").model, "high", "openai_cli"),
        ("apps_rg", "enhanced.openai_chatgpt"): (slot2.model, "medium", "openai_cli"),
        ("apps_rg", "standard.openai_chatgpt"): (slot2.model, "medium", "openai_cli"),
        ("apps_research", "apps_rg_handoff_judge"): (slot1.model, "high", "openai_cli"),
        ("apps_research", "research_brief_judge"): (slot2.model, "high", "openai_cli"),
    }


def test_every_active_apps_rg_pin_is_keyless_cli() -> None:
    """Generators draft on the headless Claude CLI with an approved Claude pin; every other role is an
    approved OpenAI CLI model on the OpenAI CLI, never the writer's family (INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING)."""
    from infrastructure.sdks_mcps.drafting_model_ssot import (
        UnapprovedJudgeModelError,
        approved_drafting_model_label,
        assert_openai_cli_judge_model,
    )

    rows = [row for row in build_active_model_manifest() if row["app_id"] == "apps_rg"]
    assert rows
    generators = [row for row in rows if row["role_type"] == "generator"]
    assert len(generators) == 13
    for row in generators:
        assert row["endpoint"] == "claude_cli", row
        assert approved_drafting_model_label(row["model"]).startswith("Claude "), row
    offenders = []
    for row in rows:
        if row["role_type"] == "generator":
            continue
        try:
            assert_openai_cli_judge_model(row["model"], writer_family="anthropic")
        except UnapprovedJudgeModelError:
            offenders.append((row["role_type"], row["role_id"], row["model"], row["endpoint"]))
            continue
        if row["endpoint"] != "openai_cli":
            offenders.append((row["role_type"], row["role_id"], row["model"], row["endpoint"]))
    assert offenders == []
    # The legacy openai_chatgpt judge slot label carries the pairing's Slot 2 model.
    openai_slot_models = {
        row["model"] for row in rows if row["provider_key"] == "openai_chatgpt"
    }
    assert openai_slot_models == {_PAIRING.slot2().model}


def test_shared_catalog_has_capabilities_not_role_aliases() -> None:
    catalog = json.loads(MODEL_CATALOG_PATH.read_text(encoding="utf-8"))
    assert catalog["catalog_role"] == "capability_metadata_only"
    assert catalog["routing_allowed"] is False
    assert not {"openai", "anthropic", "gemini"}.intersection(catalog)
    assert catalog["compatibility_policy"]["generic_role_aliases_allowed"] is False
    assert catalog["models"]["gpt-5.6-sol"]["provider"] == "openai"


def test_removed_local_generator_has_zero_executable_code_matches() -> None:
    """Do not let opaque, immutable runtime evidence masquerade as code.

    Historical provider payloads are intentionally retained beneath
    ``artifacts/`` and can contain arbitrary model-generated text.  The
    regression gate is about executable Python paths, so scanning the whole
    repository turns an unrelated saved response into a false code failure.
    """
    forbidden_terms = ("q" + "wen", "local_" + "generator_stub")
    for term in forbidden_terms:
        result = subprocess.run(
            [
                "rg",
                "-n",
                "-i",
                term,
                str(_REPO_ROOT / "src"),
                str(_REPO_ROOT / "tools"),
                str(_REPO_ROOT / "tests"),
                "--glob",
                "*.py",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 1, result.stdout


def test_dead_hops_direct_sdk_client_is_absent() -> None:
    assert not (_REPO_ROOT / "src/apps_rg/integrations/hops/_llm_client.py").exists()


def test_active_model_literals_are_confined_to_ssot_contract_tests() -> None:
    catalog = json.loads(MODEL_CATALOG_PATH.read_text(encoding="utf-8"))
    active_literals = {
        str(row["model"])
        for row in build_active_model_manifest()
        if str(row.get("model") or "") in catalog["models"]
    }
    violations: list[str] = []
    for path in (_REPO_ROOT / "tests").rglob("*.py"):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        if rel in _MODEL_LITERAL_CONTRACT_TESTS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            matches = sorted(model for model in active_literals if model in node.value)
            if matches:
                violations.append(f"{rel}:{node.lineno}:{','.join(matches)}")
    assert violations == []
