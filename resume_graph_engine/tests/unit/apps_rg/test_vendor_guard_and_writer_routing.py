"""Wave 1 tests: fail-closed Anthropic/Claude vendor guard, Carbon 4 High exec writer,
disjoint Carbon/Neon/Hydrogen judges, no -low call-site downgrades, degraded_writer telemetry,
and provenance auditing.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from apps_rg.config_root import get_provider_profiles_path
from apps_rg.runtime.judges import bullet_pool_claude_selector as selector_mod
from apps_rg.runtime.judges import x1d_ide_cli as ide_judge
from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model
from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers import section_provider_call as spc
from apps_rg.runtime.providers.agy_cli_transport import AgyResult, AgyTransportError
from apps_rg.runtime.providers.external_provider import ExternalProvider
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError, ProviderProfile
from apps_rg.runtime.section_model_limits import (
    resolve_section_generation_effort,
    resolve_section_generation_model,
)
from apps_model_telemetry.external_model_usage import current_external_model_usage_context
from apps_rg.runtime.sections.section_generation import build_section_request
from tools.audit_model_provenance import audit_run_provenance


def test_zero_claude_slugs_in_ssot_profiles_and_exec_writer_routes_carbon_high() -> None:
    profiles_path = get_provider_profiles_path()
    raw_text = profiles_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text)

    gen_cfg = data["ide_cli_generation"]
    assert gen_cfg["forbid_vendor_families"] == ["anthropic", "openai"]
    assert gen_cfg["forbid_external_api"] is True
    assert not [m for m in gen_cfg["ide_models"] if m.lower().startswith("claude")]
    assert not [m for m in gen_cfg["quota_backup_models"] if m.lower().startswith("claude")]
    assert not (gen_cfg.get("model_map") or {})

    assert resolve_section_generation_model("executive_summary") == "gemini-4-carbon-high"
    assert resolve_section_generation_effort("executive_summary") == "high"
    for neon_lane in (
        "headline",
        "competencies",
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "ey_bullets",
    ):
        assert resolve_section_generation_model(neon_lane) == "gemini-4-neon-medium"
        assert resolve_section_generation_effort(neon_lane) == "medium"
        assert "carbon" not in resolve_section_generation_model(neon_lane)

    for narrative_lane in (
        "slalom_narrative",
        "unify_narrative",
        "ibm_narrative",
        "insurtech_narrative",
        "ey_narrative",
    ):
        assert resolve_section_generation_model(narrative_lane) == "gemini-4-neon-high"
        assert resolve_section_generation_model(narrative_lane, provider_profile="external_openai") == "gemini-4-neon-high"
        assert resolve_section_generation_effort(narrative_lane, provider_profile="external_openai") == "high"


def test_section_call_sites_resolve_high_for_exec_summary_and_medium_for_neon_lanes_without_low_hardcode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_efforts: dict[str, str] = {}

    class _Gateway:
        def generate(self, profile, compiled, **kw):
            sid = current_external_model_usage_context().get("section_id") or ""
            captured_efforts[str(sid)] = str(getattr(compiled, "reasoning_effort", "") or "")
            return ProviderResult(
                provider_requested=str(profile.value),
                provider_attempted=True,
                provider_available=True,
                exact_provider_error=None,
                runtime_generation_status="REAL_LLM",
                model="gemini-4-carbon-high" if sid == "executive_summary" else "gemini-4-neon-medium",
                raw_model_output="{}",
                provider_response={},
            )

    monkeypatch.setattr(spc, "build_section_provider_gateway", lambda **_kw: _Gateway())

    for section_id, expected_effort in (
        ("executive_summary", "high"),
        ("headline", "medium"),
        ("competencies", "medium"),
        ("slalom_bullets", "medium"),
        ("unify_bullets", "medium"),
        ("ibm_bullets", "medium"),
        ("insurtech_bullets", "medium"),
        ("ey_bullets", "medium"),
    ):
        _req, payload = build_section_request(
            messages=[{"role": "user", "content": "Draft section"}],
            prompt_hash="p" * 16,
            input_payload_hash="i" * 16,
            model=resolve_section_generation_model(section_id),
            provider_requested="external_claude",
            reasoning_effort=None,
        )
        assert "reasoning_effort" not in payload
        spc.call_section_model_provider(
            "external_claude",
            payload,
            section_id=section_id,
        )
        assert captured_efforts[section_id] == expected_effort


def test_exec_summary_never_steps_down_from_carbon_high_even_on_downgrade_or_low_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, agy_bin=None: "")

    def _fake_agy(prompt: str, *, model: str, json_schema=None, effort=None, timeout_s=300, agy_bin=None):
        calls.append({"model": model, "effort": effort})
        return AgyResult(
            model_requested=model,
            model_reported=model,
            status="SUCCESS",
            response='{"executive_summary_sentences":[]}',
            structured_output=None,
            usage={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            duration_seconds=1.0,
            conversation_id="conv-carbon-high",
        )

    monkeypatch.setattr(icg, "run_agy", _fake_agy)
    res = icg.call_ide_cli_generation(
        request={
            "model": "gemini-4-carbon-high",
            "reasoning_effort": "low",
            "section_id": "executive_summary",
        },
        body={"model": "gemini-4-carbon-high", "messages": [{"role": "user", "content": "Draft summary"}]},
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "AGY_CLI_BIN": "/fake/agy"},
        downgrade_high_effort=True,
    )
    assert calls[0]["model"] == "gemini-4-carbon-high"
    assert calls[0]["effort"] == "high"
    assert res["model"] == "gemini-4-carbon-high"
    assert res["degraded_writer"] is False


@pytest.mark.parametrize(
    "claude_slug",
    [
        "claude-sonnet-5-5-high",
        "claude-sonnet-5-5-medium",
        "claude-haiku-4-5-20251001",
    ],
)
def test_claude_slug_injection_raises_provider_gateway_error_and_blocks_lane(
    monkeypatch: pytest.MonkeyPatch,
    claude_slug: str,
) -> None:
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_vendor_family_allowed(claude_slug, context="negative_witness")

    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.call_ide_cli_generation(
            request={"model": claude_slug, "section_id": "executive_summary"},
            body={"model": claude_slug, "messages": [{"role": "user", "content": "Draft"}]},
            environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "AGY_CLI_BIN": "/fake/agy"},
        )

    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        selector_mod._call_anthropic_pool_selector(
            api_key="ide-cli-session",
            prompt="Select pool",
            model=claude_slug,
            reasoning_effort="low",
            input_hash="h" * 64,
            model_source="negative_witness",
            artifact_dir=None,
        )

    monkeypatch.setattr(icg, "run_agy", lambda *_a, **_k: pytest.fail("run_agy must never execute for Claude slug"))
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=claude_slug,
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "AGY_CLI_BIN": "/fake/agy"},
    )
    res = prov.generate(SimpleNamespace(user_instruction="Draft summary"), token_budget=600)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.provider_attempted is False
    assert "ProviderGatewayError" in (res.exact_provider_error or "")


def test_exec_summary_judges_are_disjoint_neon_high_and_hydrogen_medium_with_fail_closed_collision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")
    monkeypatch.setattr(ide_judge, "ide_cli_unavailable_reason", lambda environ=None: "")

    slot1 = resolve_section_proof_judge_model("executive_summary", "gemini_pro")
    slot2 = resolve_section_proof_judge_model("executive_summary", "openai_chatgpt")
    assert not slot1.blocked and slot1.model_actual == "gemini-4-neon-high" and slot1.reasoning_effort == "high"
    assert not slot2.blocked and slot2.model_actual == "gemini-4-hydrogen-medium" and slot2.reasoning_effort == "medium"
    assert not ide_judge._collides_with_writer(slot1.model_actual, "gemini-4-carbon-high")
    assert not ide_judge._collides_with_writer(slot2.model_actual, "gemini-4-carbon-high")
    slot1_backups = ide_judge._governed_judge_quota_backups("executive_summary", "gemini_pro", slot1.model_actual)
    slot2_backups = ide_judge._governed_judge_quota_backups("executive_summary", "openai_chatgpt", slot2.model_actual)
    assert all("carbon" not in b and "neon" not in b and "hydrogen" not in b for b in slot1_backups + slot2_backups)
    assert "gemini-3.8-flash-high" in slot1_backups and "gemini-3.8-flash-high" in slot2_backups

    orig_cfg = ide_judge._judging_cfg()
    broken_cfg = dict(orig_cfg)
    broken_cfg["first_judge_by_writer_family"] = {}
    monkeypatch.setattr(ide_judge, "_judging_cfg", lambda: broken_cfg)
    blocked_slot1 = resolve_section_proof_judge_model("executive_summary", "gemini_pro")
    assert blocked_slot1.blocked is True
    assert "collides" in (blocked_slot1.block_reason or "").lower()


def test_quota_fallback_stamps_degraded_writer_flag_and_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, agy_bin=None: "")
    monkeypatch.setattr(icg, "is_agy_model_quota_cooled_down", lambda _m: False)
    cooled: list[str] = []
    monkeypatch.setattr(icg, "mark_agy_model_quota_exhausted", lambda m, _msg="": cooled.append(m))

    def _fake_agy(prompt: str, *, model: str, json_schema=None, effort=None, timeout_s=300, agy_bin=None):
        if model == "gemini-4-carbon-high":
            raise AgyTransportError("quota exhausted 429 capacity")
        return AgyResult(
            model_requested=model,
            model_reported=model,
            status="SUCCESS",
            response='{"executive_summary_sentences":[]}',
            structured_output=None,
            usage={"input_tokens": 120, "output_tokens": 40, "total_tokens": 160},
            duration_seconds=2.0,
            conversation_id="conv-fallback-1",
        )

    monkeypatch.setattr(icg, "run_agy", _fake_agy)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model="gemini-4-carbon-high",
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "AGY_CLI_BIN": "/fake/agy"},
    )
    compiled = SimpleNamespace(
        reasoning_effort="high",
        user_instruction="Draft executive summary",
        anthropic_cache_receipt_seed={"section_id": "executive_summary"},
    )
    res = prov.generate(compiled, token_budget=1800)
    assert res.runtime_generation_status == "REAL_LLM"
    assert res.model == "gemini-4-carbon-medium"
    assert cooled == ["gemini-4-carbon-high"]
    assert res.provider_response["expected_model"] == "gemini-4-carbon-high"
    assert res.provider_response["degraded_writer"] is True
    assert "gemini-4-carbon-high" in str(res.provider_response["degraded_writer_reason"])
    assert res.provider_response["transport_response"]["degraded_writer"] is True


def _write_clean_exec_lane(run_dir: Path, *, writer_model: str = "gemini-4-carbon-high", judge1_model: str = "gemini-4-neon-high", request_model: str = "gemini-4-carbon-high", eff: str = "high") -> Path:
    lane = run_dir / "lanes" / "executive_summary"
    lane.mkdir(parents=True, exist_ok=True)
    (lane / "provider_request.json").write_text(
        json.dumps({"model": request_model, "provider_requested": "external_claude", "reasoning_effort": eff}),
        encoding="utf-8",
    )
    (lane / "provider_response.json").write_text(
        json.dumps(
            {
                "model": writer_model,
                "provider_response": {
                    "model": writer_model,
                    "expected_model": "gemini-4-carbon-high",
                    "reasoning_effort": eff,
                    "degraded_writer": writer_model != "gemini-4-carbon-high",
                    "transport_response": {"model": writer_model, "raw_response": {"model": writer_model}},
                },
                "reasoning_execution_receipt": {"effective_effort": eff},
            }
        ),
        encoding="utf-8",
    )
    (lane / "external_model_usage_ledger.jsonl").write_text(
        json.dumps(
            {
                "section_id": "executive_summary",
                "provider": "external_claude",
                "model": writer_model,
                "requested_model": request_model,
                "observed_model": writer_model,
                "outcome": "SUCCESS",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (lane / "x1d_llm_judge_outputs.json").write_text(
        json.dumps(
            {
                "judges": [
                    {"provider_key": "gemini_pro", "model_name": judge1_model, "model_actual": judge1_model, "provider_blocked": False},
                    {"provider_key": "openai_chatgpt", "model_name": "gemini-4-hydrogen-medium", "model_actual": "gemini-4-hydrogen-medium", "provider_blocked": False},
                ]
            }
        ),
        encoding="utf-8",
    )
    return lane


def test_provenance_auditor_passes_clean_fixture_and_fails_claude_degraded_or_collision(tmp_path: Path) -> None:
    clean_dir = tmp_path / "clean_run"
    _write_clean_exec_lane(clean_dir)
    clean_rep = audit_run_provenance(clean_dir)
    assert clean_rep["status"] == "PASS"
    assert clean_rep["violation_count"] == 0

    claude_dir = tmp_path / "claude_run"
    _write_clean_exec_lane(claude_dir, request_model="claude-sonnet-5-5-high")
    claude_rep = audit_run_provenance(claude_dir)
    assert claude_rep["status"] == "FAIL"
    assert claude_rep["violations_by_code"]["FORBIDDEN_VENDOR_MODEL"] >= 1

    collision_dir = tmp_path / "collision_run"
    _write_clean_exec_lane(collision_dir, writer_model="gemini-4-carbon-high", judge1_model="gemini-4-carbon-medium")
    coll_rep = audit_run_provenance(collision_dir)
    assert coll_rep["status"] == "FAIL"
    assert coll_rep["violations_by_code"]["WRITER_JUDGE_FAMILY_COLLISION"] >= 1

    fallback_dir = tmp_path / "fallback_run"
    _write_clean_exec_lane(fallback_dir, writer_model="gemini-4-carbon-medium")
    fb_ok = audit_run_provenance(fallback_dir, fail_on_degraded_writer=False)
    assert fb_ok["status"] == "PASS" and fb_ok["degraded_writer_count"] == 1
    fb_fail = audit_run_provenance(fallback_dir, fail_on_degraded_writer=True)
    assert fb_fail["status"] == "FAIL" and fb_fail["violations_by_code"]["DEGRADED_WRITER"] >= 1
