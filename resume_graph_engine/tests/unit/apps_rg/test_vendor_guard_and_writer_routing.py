"""Vendor guard and writer routing under the 12/13/2026 policy: Claude drafts, agy judges.

Approved Claude models draft every section through the headless Claude CLI (Opus 5.5 for the executive
summary, Sonnet 5.5 elsewhere); judges, selectors and reasoning roles stay on agy and may never be an
Anthropic or OpenAI model. Also covers no -low call-site downgrades, degraded_writer telemetry, and
provenance auditing.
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
from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeCliError, ClaudeResult
from tools.audit_model_provenance import audit_run_provenance

EXEC_WRITER = "claude-opus-5-5"
LANE_WRITER = "claude-sonnet-5-5"
SLOT_ONE_JUDGE = "gemini-4-carbon-high"
SLOT_TWO_JUDGE = "gemini-4-hydrogen-medium"


def _fake_claude_result(model: str, effort: str | None) -> ClaudeResult:
    return ClaudeResult(
        model_requested=model,
        model_reported=f"{model}-20261201",
        drafting_model_label="Claude Opus 5.5" if "opus" in model else "Claude Sonnet 5.5",
        status="SUCCESS",
        response='{"executive_summary_sentences":[]}',
        structured_output=None,
        usage={"input_tokens": 100, "output_tokens": 20},
        duration_seconds=1.0,
        session_id="sess-cli-1",
    )


def test_ssot_pins_claude_drafting_and_agy_only_judging() -> None:
    profiles_path = get_provider_profiles_path()
    data = yaml.safe_load(profiles_path.read_text(encoding="utf-8"))

    gen_cfg = data["ide_cli_generation"]
    assert gen_cfg["transport"] == "claude_cli"
    assert gen_cfg["forbid_vendor_families"] == ["openai"]
    assert gen_cfg["forbid_external_api"] is True
    assert sorted(gen_cfg["drafting_models"]) == [EXEC_WRITER, LANE_WRITER]
    assert not [m for m in gen_cfg["ide_models"] if m.lower().startswith(("claude", "gpt"))]
    assert not [m for m in gen_cfg["quota_backup_models"] if m.lower().startswith(("claude", "gpt"))]
    assert not (gen_cfg.get("model_map") or {})
    assert "quota_backup_models_by_section" not in gen_cfg
    assert {"anthropic", "openai"} <= set(data["ide_cli_judging"]["forbid_vendor_families"])

    assert resolve_section_generation_model("executive_summary") == EXEC_WRITER
    assert resolve_section_generation_effort("executive_summary") == "high"
    for lane in (
        "headline",
        "competencies",
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "ey_bullets",
    ):
        assert resolve_section_generation_model(lane) == LANE_WRITER
        assert resolve_section_generation_effort(lane) == "medium"

    for narrative_lane in (
        "slalom_narrative",
        "unify_narrative",
        "ibm_narrative",
        "insurtech_narrative",
        "ey_narrative",
    ):
        assert resolve_section_generation_model(narrative_lane) == LANE_WRITER
        assert resolve_section_generation_model(narrative_lane, provider_profile="external_openai") == LANE_WRITER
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
                model=EXEC_WRITER if sid == "executive_summary" else LANE_WRITER,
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


def test_exec_summary_never_steps_down_from_high_effort_even_on_downgrade_or_low_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(icg, "cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: "")
    monkeypatch.setattr(icg, "run_agy", lambda *_a, **_k: pytest.fail("drafting must never reach agy"))

    def _fake_claude(prompt: str, *, model: str, effort=None, system_prompt=None, timeout_s=600, claude_bin=None, **_kw):
        calls.append({"model": model, "effort": effort})
        return _fake_claude_result(model, effort)

    monkeypatch.setattr(icg._cli_drafting, "run_claude", _fake_claude)
    res = icg.call_ide_cli_generation(
        request={
            "model": EXEC_WRITER,
            "reasoning_effort": "low",
            "section_id": "executive_summary",
        },
        body={"model": EXEC_WRITER, "messages": [{"role": "user", "content": "Draft summary"}]},
        environ={"APPS_RG_GENERATION_TRANSPORT": "claude_cli", "CLAUDE_CLI_BIN": "/fake/claude"},
        downgrade_high_effort=True,
    )
    assert calls == [{"model": EXEC_WRITER, "effort": "high"}]
    assert res["model"] == EXEC_WRITER
    assert res["transport"] == "claude_cli"
    assert res["degraded_writer"] is False


@pytest.mark.parametrize(
    "claude_slug",
    [
        "claude-sonnet-5-5-high",
        "claude-sonnet-5-5-medium",
        "claude-haiku-4-5-20251001",
    ],
)
def test_claude_slug_never_runs_on_agy_and_unlisted_claude_slug_never_drafts(
    monkeypatch: pytest.MonkeyPatch,
    claude_slug: str,
) -> None:
    monkeypatch.setattr(icg, "run_agy", lambda *_a, **_k: pytest.fail("run_agy must never execute for Claude slug"))
    monkeypatch.setattr(
        icg._cli_drafting, "run_claude", lambda *_a, **_k: pytest.fail("an unlisted Claude slug must never draft")
    )

    # agy (judges, selectors, reasoning roles) refuses every Claude slug.
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_agy_vendor_family_allowed(claude_slug, context="negative_witness")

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

    # Drafting accepts only the approved, listed drafting pins.
    with pytest.raises(ProviderGatewayError):
        icg.call_cli_drafting_generation(
            request={"model": claude_slug, "section_id": "executive_summary"},
            body={"model": claude_slug, "messages": [{"role": "user", "content": "Draft"}]},
            environ={"APPS_RG_GENERATION_TRANSPORT": "claude_cli", "CLAUDE_CLI_BIN": "/fake/claude"},
        )

    for transport in ("ide_cli", "claude_cli"):
        prov = ExternalProvider(
            provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
            model=claude_slug,
            environ={"APPS_RG_GENERATION_TRANSPORT": transport, "AGY_CLI_BIN": "/fake/agy"},
        )
        res = prov.generate(SimpleNamespace(user_instruction="Draft summary"), token_budget=600)
        assert res.runtime_generation_status == "BLOCKED"
        assert res.provider_attempted is False
        assert "FAIL_CLOSED" in (res.exact_provider_error or "")


def test_openai_slug_is_forbidden_for_drafting_and_judging() -> None:
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_vendor_family_allowed("gpt-5.6-luna", context="drafting")
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_agy_vendor_family_allowed("gpt-5.6-luna", context="judge")
    icg.assert_vendor_family_allowed(EXEC_WRITER, context="drafting")


def test_exec_summary_judges_are_carbon_high_and_hydrogen_medium_with_fail_closed_collision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(ide_judge, "ide_cli_unavailable_reason", lambda environ=None: "")

    slot1 = resolve_section_proof_judge_model("executive_summary", "gemini_pro")
    slot2 = resolve_section_proof_judge_model("executive_summary", "openai_chatgpt")
    assert not slot1.blocked and slot1.model_actual == SLOT_ONE_JUDGE and slot1.reasoning_effort == "high"
    assert not slot2.blocked and slot2.model_actual == SLOT_TWO_JUDGE and slot2.reasoning_effort == "medium"
    assert "writer_maker=anthropic" in slot2.model_source
    assert not ide_judge._collides_with_writer(slot1.model_actual, EXEC_WRITER)
    assert not ide_judge._collides_with_writer(slot2.model_actual, EXEC_WRITER)
    slot1_backups = ide_judge._governed_judge_quota_backups("executive_summary", "gemini_pro", slot1.model_actual)
    slot2_backups = ide_judge._governed_judge_quota_backups("executive_summary", "openai_chatgpt", slot2.model_actual)
    assert slot1_backups and slot2_backups
    for primary, backups in ((slot1.model_actual, slot1_backups), (slot2.model_actual, slot2_backups)):
        for backup in backups:
            assert backup.startswith("gemini-")
            assert icg.model_vendor_family(backup) not in {"anthropic", "openai"}
            assert not ide_judge._collides_with_writer(backup, primary)
    assert "gemini-3.8-flash-high" in slot1_backups and "gemini-3.8-flash-high" in slot2_backups

    # An agy writer in the same family as Slot 1 with no reroute configured fails closed.
    orig_cfg = ide_judge._judging_cfg()
    broken_cfg = dict(orig_cfg)
    broken_cfg["first_judge_by_writer_family"] = {}
    monkeypatch.setattr(ide_judge, "_judging_cfg", lambda: broken_cfg)
    monkeypatch.setattr(ide_judge, "actual_lane_writer_model", lambda *_a, **_k: "gemini-4-carbon-medium")
    blocked_slot1 = resolve_section_proof_judge_model("executive_summary", "gemini_pro")
    assert blocked_slot1.blocked is True
    assert "collides" in (blocked_slot1.block_reason or "").lower()


def test_claude_cli_failure_blocks_without_agy_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(icg, "cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: "")
    monkeypatch.setattr(icg, "run_agy", lambda *_a, **_k: pytest.fail("drafting has no agy fallback"))

    def _limited(*_a, **_k):
        raise ClaudeCliError("usage limit reached")

    monkeypatch.setattr(icg._cli_drafting, "run_claude", _limited)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=EXEC_WRITER,
        environ={"APPS_RG_GENERATION_TRANSPORT": "claude_cli", "CLAUDE_CLI_BIN": "/fake/claude"},
    )
    compiled = SimpleNamespace(
        reasoning_effort="high",
        user_instruction="Draft executive summary",
        anthropic_cache_receipt_seed={"section_id": "executive_summary"},
    )
    res = prov.generate(compiled, token_budget=1800)
    assert res.runtime_generation_status != "REAL_LLM"
    assert "usage limit reached" in (res.exact_provider_error or "")


def test_quota_fallback_stamps_degraded_writer_flag_and_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agy path (explicit ``ide_cli`` transport) still stamps quota fallbacks as degraded writers."""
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
    assert res.model != "gemini-4-carbon-high"
    assert res.model in icg.ide_cli_generation_quota_backups("executive_summary")
    assert cooled == ["gemini-4-carbon-high"]
    # The section pin is the Claude drafter, so any agy draft of it is stamped degraded.
    assert res.provider_response["expected_model"] == EXEC_WRITER
    assert res.provider_response["degraded_writer"] is True
    assert "quota_fallback" in str(res.provider_response["degraded_writer_reason"])
    assert res.provider_response["transport_response"]["degraded_writer"] is True


def _write_clean_exec_lane(
    run_dir: Path,
    *,
    writer_model: str = EXEC_WRITER,
    judge1_model: str = SLOT_ONE_JUDGE,
    judge2_model: str = SLOT_TWO_JUDGE,
    request_model: str = EXEC_WRITER,
    eff: str = "high",
) -> Path:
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
                    "expected_model": EXEC_WRITER,
                    "reasoning_effort": eff,
                    "degraded_writer": writer_model != EXEC_WRITER,
                    "transport_response": {
                        "model": writer_model,
                        "transport": "claude_cli",
                        "raw_response": {"model": writer_model, "model_reported": f"{writer_model}-20261201"},
                    },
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
                "observed_model": f"{writer_model}-20261201",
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
                    {"provider_key": "openai_chatgpt", "model_name": judge2_model, "model_actual": judge2_model, "provider_blocked": False},
                ]
            }
        ),
        encoding="utf-8",
    )
    return lane


def test_provenance_auditor_passes_clean_fixture_and_fails_forbidden_judge_unlisted_writer_or_collision(
    tmp_path: Path,
) -> None:
    clean_dir = tmp_path / "clean_run"
    _write_clean_exec_lane(clean_dir)
    clean_rep = audit_run_provenance(clean_dir)
    assert clean_rep["status"] == "PASS", clean_rep["violations"]
    assert clean_rep["violation_count"] == 0

    unlisted_dir = tmp_path / "unlisted_writer_run"
    _write_clean_exec_lane(unlisted_dir, request_model="claude-haiku-4-5-20251001")
    unlisted_rep = audit_run_provenance(unlisted_dir)
    assert unlisted_rep["status"] == "FAIL"
    assert unlisted_rep["violations_by_code"]["FORBIDDEN_VENDOR_MODEL"] >= 1

    for bad_judge in (LANE_WRITER, "gpt-5.6-luna"):
        judge_dir = tmp_path / f"judge_run_{bad_judge}"
        _write_clean_exec_lane(judge_dir, judge2_model=bad_judge)
        judge_rep = audit_run_provenance(judge_dir)
        assert judge_rep["status"] == "FAIL"
        assert judge_rep["violations_by_code"]["FORBIDDEN_VENDOR_MODEL"] >= 1

    collision_dir = tmp_path / "collision_run"
    _write_clean_exec_lane(collision_dir, judge2_model="gemini-4-carbon-medium")
    coll_rep = audit_run_provenance(collision_dir)
    assert coll_rep["status"] == "FAIL"
    assert coll_rep["violations_by_code"]["DUPLICATE_JUDGE_FAMILY_COLLISION"] >= 1

    swapped_dir = tmp_path / "swapped_writer_run"
    _write_clean_exec_lane(swapped_dir, writer_model=LANE_WRITER)
    swapped_rep = audit_run_provenance(swapped_dir)
    assert swapped_rep["status"] == "FAIL"
    assert swapped_rep["violations_by_code"]["UNEXPECTED_OBSERVED_MODEL"] >= 1
