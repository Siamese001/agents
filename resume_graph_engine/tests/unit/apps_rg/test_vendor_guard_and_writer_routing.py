"""Vendor guard and writer routing under the 12/18/2026 policy (models 12/20/2026): Claude drafts, OpenAI CLI judges.

Approved Claude models draft every section through the headless Claude CLI (Opus 5.6 for the executive
summary and competencies, Sonnet 5.6 elsewhere); judges, selectors and reasoning roles run on the keyless OpenAI CLI with an
approved OpenAI CLI model and may never be a Claude (writer-family) or Gemini model. An OpenAI CLI model never drafts.
Also covers no -low call-site downgrades, degraded_writer telemetry, and provenance auditing.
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
from apps_rg.runtime.providers.openai_cli_transport import (
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    clear_openai_cli_quota_cooldowns,
)
from apps_rg.runtime.providers.external_provider import ExternalProvider
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError, ProviderProfile
from apps_rg.runtime.section_model_limits import (
    resolve_section_generation_effort,
    resolve_section_generation_model,
)
from apps_model_telemetry.external_model_usage import current_external_model_usage_context
from apps_rg.runtime.sections.section_generation import build_section_request
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import APPROVED_OPENAI_CLI_JUDGE_MODELS
from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeCliError, ClaudeResult
from tools.audit_model_provenance import audit_run_provenance

EXEC_WRITER = "claude-opus-5-6"
LANE_WRITER = "claude-sonnet-5-6"
_PAIRING = load_openai_cli_judge_pairing()
SLOT_ONE_JUDGE = _PAIRING.slot1("enhanced").model
SLOT_TWO_JUDGE = _PAIRING.slot2().model


def _fake_claude_result(model: str, effort: str | None) -> ClaudeResult:
    return ClaudeResult(
        model_requested=model,
        model_reported=f"{model}-20261201",
        drafting_model_label="Claude Opus 5.6" if "opus" in model else "Claude Sonnet 5.6",
        status="SUCCESS",
        response='{"executive_summary_sentences":[]}',
        structured_output=None,
        usage={"input_tokens": 100, "output_tokens": 20},
        duration_seconds=1.0,
        session_id="sess-cli-1",
    )


def test_ssot_pins_claude_drafting_and_openai_cli_only_judging() -> None:
    profiles_path = get_provider_profiles_path()
    data = yaml.safe_load(profiles_path.read_text(encoding="utf-8"))

    gen_cfg = data["ide_cli_generation"]
    assert gen_cfg["transport"] == "claude_cli"
    assert gen_cfg["forbid_vendor_families"] == ["openai"]
    assert gen_cfg["forbid_external_api"] is True
    assert sorted(gen_cfg["drafting_models"]) == ["claude-haiku-5-5", "claude-opus-5-5", EXEC_WRITER, "claude-sonnet-5-5", LANE_WRITER]
    assert set(gen_cfg["ide_models"]) <= APPROVED_OPENAI_CLI_JUDGE_MODELS
    assert set(gen_cfg["quota_backup_models"]) <= APPROVED_OPENAI_CLI_JUDGE_MODELS
    assert not (gen_cfg.get("model_map") or {})
    assert "quota_backup_models_by_section" not in gen_cfg
    judging_forbidden = set(data["ide_cli_judging"]["forbid_vendor_families"])
    assert {"anthropic", "google_gemini"} <= judging_forbidden and "openai" not in judging_forbidden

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
        assert resolve_section_generation_model(lane) == (EXEC_WRITER if lane == "competencies" else LANE_WRITER)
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
                model=EXEC_WRITER if sid in ("executive_summary", "competencies") else LANE_WRITER,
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
    monkeypatch.setattr(icg, "run_openai_cli", lambda *_a, **_k: pytest.fail("drafting must never reach the OpenAI CLI"))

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
def test_claude_slug_never_runs_on_openai_cli_and_unlisted_claude_slug_never_drafts(
    monkeypatch: pytest.MonkeyPatch,
    claude_slug: str,
) -> None:
    monkeypatch.setattr(icg, "run_openai_cli", lambda *_a, **_k: pytest.fail("run_openai_cli must never execute for Claude slug"))
    monkeypatch.setattr(
        icg._cli_drafting, "run_claude", lambda *_a, **_k: pytest.fail("an unlisted Claude slug must never draft")
    )

    # OpenAI CLI (judges, selectors, reasoning roles) refuses every Claude slug: no self-grading by the writer's family.
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_openai_cli_vendor_family_allowed(claude_slug, context="negative_witness")

    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.call_ide_cli_generation(
            request={"model": claude_slug, "section_id": "executive_summary"},
            body={"model": claude_slug, "messages": [{"role": "user", "content": "Draft"}]},
            environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "OPENAI_CLI_BIN": "/fake/codex"},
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
            environ={"APPS_RG_GENERATION_TRANSPORT": transport, "OPENAI_CLI_BIN": "/fake/codex"},
        )
        res = prov.generate(SimpleNamespace(user_instruction="Draft summary"), token_budget=600)
        assert res.runtime_generation_status == "BLOCKED"
        assert res.provider_attempted is False
        assert "FAIL_CLOSED" in (res.exact_provider_error or "")


def test_openai_never_drafts_but_only_approved_openai_cli_models_judge() -> None:
    """Gap #1: the judge guard forbids the writer's family and Gemini, never OpenAI; drafting still forbids OpenAI."""
    for gpt in (SLOT_TWO_JUDGE, "gpt-5.6-luna"):
        with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
            icg.assert_vendor_family_allowed(gpt, context="drafting")
        icg.assert_openai_cli_vendor_family_allowed(gpt, context="judge")  # family is fine for a judge
    assert icg.assert_openai_cli_reasoning_model(SLOT_TWO_JUDGE, context="judge") == SLOT_TWO_JUDGE
    with pytest.raises(ProviderGatewayError, match="not approved"):
        icg.assert_openai_cli_reasoning_model("gpt-5.6-luna", context="judge")
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_openai_cli_vendor_family_allowed("gemini-4-carbon-high", context="judge")
    icg.assert_vendor_family_allowed(EXEC_WRITER, context="drafting")


def test_exec_summary_judges_are_two_independent_openai_cli_slots_with_fail_closed_non_claude_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(ide_judge, "ide_cli_unavailable_reason", lambda environ=None: "")

    slot1 = resolve_section_proof_judge_model("executive_summary", "slot1_judge")
    slot2 = resolve_section_proof_judge_model("executive_summary", "openai_chatgpt")
    assert not slot1.blocked and slot1.model_actual == SLOT_ONE_JUDGE
    assert slot1.reasoning_effort == _PAIRING.slot1("enhanced").effort == "high"
    assert not slot2.blocked and slot2.model_actual == SLOT_TWO_JUDGE
    assert slot2.reasoning_effort == _PAIRING.slot2().effort == "medium"
    assert "writer_maker=anthropic" in slot2.model_source
    assert not ide_judge._collides_with_writer(slot1.model_actual, EXEC_WRITER)
    assert not ide_judge._collides_with_writer(slot2.model_actual, EXEC_WRITER)
    # A quota backup is never the slot's own model; with one approved model there is none (quota blocks).
    for provider_key, primary in (("slot1_judge", slot1.model_actual), ("openai_chatgpt", slot2.model_actual)):
        backups = ide_judge._governed_judge_quota_backups("executive_summary", provider_key, primary)
        assert primary not in backups
        assert set(backups) <= APPROVED_OPENAI_CLI_JUDGE_MODELS

    # Only Claude work is judged: an OpenAI CLI-written executive summary has no orthogonal judge and fails closed.
    monkeypatch.setattr(ide_judge, "lane_writer_model", lambda *_a, **_k: SLOT_ONE_JUDGE)
    monkeypatch.setattr(ide_judge, "actual_lane_writer_model", lambda *_a, **_k: SLOT_ONE_JUDGE)
    for provider_key in ("slot1_judge", "openai_chatgpt"):
        blocked = resolve_section_proof_judge_model("executive_summary", provider_key)
        assert blocked.blocked is True
        assert "only claude" in (blocked.block_reason or "").lower()


def test_claude_cli_failure_blocks_without_openai_cli_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(icg, "cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: "")
    monkeypatch.setattr(icg, "run_openai_cli", lambda *_a, **_k: pytest.fail("drafting has no OpenAI CLI fallback"))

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
    """An OpenAI CLI reasoning call that falls over to a different approved model on quota is stamped degraded."""
    from infrastructure.sdks_mcps import drafting_model_ssot as dms

    backup = "gpt-6.2-sol-backup-test"  # test-only second approved model; never a production pin
    primary = icg.ide_cli_generation_models()[0]
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")
    monkeypatch.setattr(dms, "APPROVED_OPENAI_CLI_JUDGE_MODELS", frozenset({*dms.APPROVED_OPENAI_CLI_JUDGE_MODELS, backup}))
    monkeypatch.setattr(icg, "ide_cli_generation_models", lambda: (primary, backup))
    monkeypatch.setattr(icg, "ide_cli_generation_quota_backups", lambda section_id=None: [backup])
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, openai_cli_bin=None: "")
    clear_openai_cli_quota_cooldowns()
    cooled: list[str] = []
    monkeypatch.setattr(icg, "mark_openai_cli_model_quota_exhausted", lambda m, _msg="": cooled.append(m))

    def _fake_openai_cli(prompt: str, model: str, json_schema=None, effort=None, timeout_s=300, openai_cli_bin=None):
        if model == primary:
            raise OpenAICliQuotaExhaustedError("usage limit reached (429)")
        return OpenAICliResult(
            model_requested=model,
            judge_model_label=model,
            effort=effort or "low",
            status="SUCCESS",
            response='{"plan": []}',
            structured_output=None,
            usage={"input_tokens": 120, "output_tokens": 40, "total_tokens": 160},
            thread_id="thread-fallback-1",
            duration_seconds=2.0,
        )

    monkeypatch.setattr(icg, "run_openai_cli", _fake_openai_cli)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=primary,
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "OPENAI_CLI_BIN": "/fake/codex"},
    )
    compiled = SimpleNamespace(
        reasoning_effort="high",
        user_instruction="Review the plan",
        section_id="reasoning.l1_post_l2_reviewer",
    )
    res = prov.generate(compiled, token_budget=1800)
    assert res.runtime_generation_status == "REAL_LLM", res.exact_provider_error
    assert res.model == backup
    assert cooled == [primary]
    assert res.provider_response["expected_model"] == primary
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
    call_ids: tuple[str, str] = ("thread-slot1", "thread-slot2"),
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
                    {"provider_key": "slot1_judge", "model_name": judge1_model, "model_actual": judge1_model, "provider_blocked": False, "conversation_id": call_ids[0]},
                    {"provider_key": "openai_chatgpt", "model_name": judge2_model, "model_actual": judge2_model, "provider_blocked": False, "conversation_id": call_ids[1]},
                ]
            }
        ),
        encoding="utf-8",
    )
    return lane


def test_provenance_auditor_fails_forbidden_judge_unlisted_writer_or_swapped_writer(
    tmp_path: Path,
) -> None:
    unlisted_dir = tmp_path / "unlisted_writer_run"
    _write_clean_exec_lane(unlisted_dir, request_model="claude-haiku-4-5-20251001")
    unlisted_rep = audit_run_provenance(unlisted_dir)
    assert unlisted_rep["status"] == "FAIL"
    assert unlisted_rep["violations_by_code"]["FORBIDDEN_VENDOR_MODEL"] >= 1

    for bad_judge in (LANE_WRITER, "gemini-4-carbon-high"):
        judge_dir = tmp_path / f"judge_run_{bad_judge}"
        _write_clean_exec_lane(judge_dir, judge2_model=bad_judge)
        judge_rep = audit_run_provenance(judge_dir)
        assert judge_rep["status"] == "FAIL"
        assert judge_rep["violations_by_code"]["FORBIDDEN_VENDOR_MODEL"] >= 1

    swapped_dir = tmp_path / "swapped_writer_run"
    _write_clean_exec_lane(swapped_dir, writer_model=LANE_WRITER)
    swapped_rep = audit_run_provenance(swapped_dir)
    assert swapped_rep["status"] == "FAIL"
    assert swapped_rep["violations_by_code"]["UNEXPECTED_OBSERVED_MODEL"] >= 1


@pytest.fixture
def _plugin_same_family_rule(monkeypatch: pytest.MonkeyPatch):
    """Set the loaded core-governance router's same-family second-opinion families (1.4.2 lists ``openai``)."""
    from apps_eval.graders.judge import blind_protocol as bp

    def _set(families: tuple[str, ...]) -> None:
        monkeypatch.setattr(bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", families, raising=False)

    return _set


def test_provenance_auditor_passes_two_separate_calls_to_the_same_approved_judge(
    tmp_path: Path, _plugin_same_family_rule
) -> None:
    """Operator decision 12/20/2026: Slot 1 and Slot 2 are two separate OpenAI CLI calls that may share the model."""
    _plugin_same_family_rule(("openai",))
    clean_dir = tmp_path / "clean_run"
    _write_clean_exec_lane(clean_dir)
    clean_rep = audit_run_provenance(clean_dir)
    assert clean_rep["status"] == "PASS", clean_rep["violations"]
    assert clean_rep["violation_count"] == 0


@pytest.mark.parametrize(
    ("families", "call_ids", "why"),
    [
        pytest.param(("openai",), ("thread-a", "thread-a"), "not two separate calls", id="one_shared_call"),
        pytest.param(("openai",), ("thread-a", ""), "not two separate calls", id="a_call_without_an_id"),
        pytest.param((), ("thread-a", "thread-b"), "does not allow twice", id="router_without_the_rule"),
    ],
)
def test_provenance_auditor_refuses_a_same_model_pair_that_is_not_two_opinions(
    tmp_path: Path, _plugin_same_family_rule, families: tuple[str, ...], call_ids: tuple[str, str], why: str
) -> None:
    _plugin_same_family_rule(families)
    run = tmp_path / "pair_run"
    _write_clean_exec_lane(run, call_ids=call_ids)
    rep = audit_run_provenance(run)
    assert rep["status"] == "FAIL"
    assert rep["violations_by_code"] == {"DUPLICATE_JUDGE_FAMILY_COLLISION": 1}
    assert why in rep["violations"][0]["detail"]


def test_provenance_auditor_refuses_an_unapproved_openai_judge(tmp_path: Path, _plugin_same_family_rule) -> None:
    _plugin_same_family_rule(("openai",))
    run = tmp_path / "unapproved_judge_run"
    _write_clean_exec_lane(run, judge2_model="gpt-5.6-terra")  # ssot: exempt(HARDCODED_MODEL_LITERAL)
    rep = audit_run_provenance(run)
    assert rep["status"] == "FAIL"
    assert rep["violations_by_code"].get("UNAPPROVED_JUDGE_MODEL", 0) >= 1
