"""Blind-judge payload hygiene for apps_research Judge v3.

The targeting sidecar carries generation/judge model identities, the X2 verdict, semantic
scores, and gate dispositions. None of that may reach the blind judge: it anchors the
verdict and reveals the author model family. These tests pin the allowlist projection,
the company-brief view, and the fail-closed leak guard. All entities are fictional.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from apps_research.engines.company_brief_engine import CompanyBriefEngine
from apps_research.engines.judges import v3_brief_judge
from apps_research.engines.judges.v3_brief_judge import (
    JUDGE_EFFORT_ABOVE_PIN_STATUS,
    JUDGE_QUOTA_COOLDOWN_STATUS,
    JUDGE_SELF_GRADING_STATUS,
    JUDGE_VISIBLE_LEAK_STATUS,
    TARGETING_BRIEF_DRAFT_KEYS,
    judge_safe_sidecar,
    judge_visible_payload_leaks,
    run_research_brief_ide_cli_judge,
)

SOURCE_REGISTER = [{"family": "company_basics", "has_content": True, "char_count": 420}]
PRIMING_SIDECAR: dict[str, Any] = {
    "schema_version": "apps_research.apps_rg_targeting_brief_sidecar/v1",
    "company_name": "Northwind",
    "generation_model": "gemini-4-neon-high",
    "judge_model": "gemini-4-carbon-medium",
    "briefing_semantic_score": 0.96,
    "handoff_eligible": True,
    "gate_verdict": "PASS",
    "x2_judge_receipt": {"provider_status": "MODEL_BACKED_PASS", "score": 0.96},
    "deterministic_semantic_assessment": {"score": 0.9, "handoff_eligible": True},
    "source_register": SOURCE_REGISTER,
}
BRIEF_TEXT = "# Northwind briefing\n- Northwind appointed Imogen Castellane as chief revenue officer.\n"


def test_judge_safe_sidecar_keeps_only_retrieval_provenance() -> None:
    projected = judge_safe_sidecar(PRIMING_SIDECAR)

    assert projected == {"company_name": "Northwind", "source_register": SOURCE_REGISTER}
    assert judge_safe_sidecar(None) == {}


def test_leak_scan_flags_raw_sidecar_and_passes_projection() -> None:
    raw = {"targeting_brief_text": BRIEF_TEXT, "sidecar": PRIMING_SIDECAR}
    clean = {"targeting_brief_text": BRIEF_TEXT, "sidecar": judge_safe_sidecar(PRIMING_SIDECAR)}

    assert judge_visible_payload_leaks(raw)
    assert judge_visible_payload_leaks(clean) == []


def test_leaking_payload_fails_closed_before_any_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_model_calls(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("judge model must not be invoked for a leaking payload")

    _forbid_openai_cli(monkeypatch, _no_model_calls)

    _, card = run_research_brief_ide_cli_judge(
        artifact_id="targeting_brief:Northwind",
        brief_payload={"company_name": "Northwind", "targeting_brief_text": BRIEF_TEXT, "sidecar": PRIMING_SIDECAR},
        profile_token="company_research_brief:targeting_brief_handoff",
        author_model_family="anthropic",
    )

    assert card.status == JUDGE_VISIBLE_LEAK_STATUS
    assert card.passed is False
    assert card.llm_judge_executed is False
    assert card.normalized_unit_score is None


def _forbid_openai_cli(monkeypatch: pytest.MonkeyPatch, guard: Any) -> None:
    """Route every OpenAI CLI readiness probe and call through ``guard`` (no test reaches the real CLI)."""
    for name in ("run_openai_cli_structured", "run_openai_cli", "openai_cli_ready"):
        monkeypatch.setattr(f"infrastructure.sdks_mcps.openai_cli_transport.{name}", guard)


def _clean_payload() -> dict[str, Any]:
    return {
        "company_name": "Northwind",
        "targeting_brief_text": BRIEF_TEXT,
        "sidecar": judge_safe_sidecar(PRIMING_SIDECAR),
    }


def _no_call(*_a: Any, **_kw: Any) -> Any:
    raise AssertionError("the OpenAI CLI judge must not be invoked")


@pytest.mark.parametrize("writer", ["openai", "gpt-5.6-sol", "unknown", ""])
def test_a_judge_sharing_the_writer_family_is_refused_before_any_call(
    monkeypatch: pytest.MonkeyPatch, writer: str
) -> None:
    _forbid_openai_cli(monkeypatch, _no_call)
    _, card = run_research_brief_ide_cli_judge(
        artifact_id="targeting_brief:Northwind",
        brief_payload=_clean_payload(),
        profile_token="company_research_brief:targeting_brief_handoff",
        author_model_family=writer,
    )
    assert card.status == JUDGE_SELF_GRADING_STATUS
    assert card.passed is False
    assert card.llm_judge_executed is False


def test_a_profile_effort_above_the_pin_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import dataclasses

    from apps_research.config import model_pins

    real = model_pins.research_brief_judge_pin()
    monkeypatch.setattr(model_pins, "research_brief_judge_pin", lambda: dataclasses.replace(real, reasoning_effort="low"))
    _forbid_openai_cli(monkeypatch, _no_call)
    _, card = run_research_brief_ide_cli_judge(
        artifact_id="targeting_brief:Northwind",
        brief_payload=_clean_payload(),
        profile_token="company_research_brief:targeting_brief_handoff",
        author_model_family="anthropic",
    )
    assert card.status == JUDGE_EFFORT_ABOVE_PIN_STATUS
    assert card.llm_judge_executed is False


def test_a_cooled_down_judge_model_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_research.config.model_pins import research_brief_judge_pin
    from infrastructure.sdks_mcps.openai_cli_transport import (
        clear_openai_cli_quota_cooldowns,
        mark_openai_cli_model_quota_exhausted,
    )

    _forbid_openai_cli(monkeypatch, _no_call)
    mark_openai_cli_model_quota_exhausted(research_brief_judge_pin().model, "test quota")
    try:
        _, card = run_research_brief_ide_cli_judge(
            artifact_id="targeting_brief:Northwind",
            brief_payload=_clean_payload(),
            profile_token="company_research_brief:targeting_brief_handoff",
            author_model_family="anthropic",
        )
    finally:
        clear_openai_cli_quota_cooldowns()
    assert card.status == JUDGE_QUOTA_COOLDOWN_STATUS


def test_unavailable_openai_cli_blocks_the_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_openai_cli(monkeypatch, _no_call)
    monkeypatch.setattr(
        "infrastructure.sdks_mcps.openai_cli_transport.openai_cli_ready", lambda *_a, **_k: (False, "no OpenAI CLI")
    )
    _, card = run_research_brief_ide_cli_judge(
        artifact_id="targeting_brief:Northwind",
        brief_payload=_clean_payload(),
        profile_token="company_research_brief:targeting_brief_handoff",
        author_model_family="anthropic",
    )
    assert card.status == "BLOCKED_IDE_CLI_UNAVAILABLE"


def test_the_brief_judge_calls_the_pinned_openai_cli_model_and_fails_closed_on_transport_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps_research.config.model_pins import effort_rank, research_brief_judge_pin
    from infrastructure.sdks_mcps.openai_cli_transport import OpenAICliTransportError, clear_openai_cli_quota_cooldowns

    calls: list[dict[str, Any]] = []

    def _fake_openai_cli(prompt: str, **kwargs: Any) -> Any:
        calls.append(kwargs)
        raise OpenAICliTransportError("OpenAI CLI exited 1")

    _forbid_openai_cli(monkeypatch, _no_call)
    monkeypatch.setattr(
        "infrastructure.sdks_mcps.openai_cli_transport.openai_cli_ready", lambda *_a, **_k: (True, "fake OpenAI CLI")
    )
    monkeypatch.setattr("infrastructure.sdks_mcps.openai_cli_transport.run_openai_cli_structured", _fake_openai_cli)
    clear_openai_cli_quota_cooldowns()
    _, card = run_research_brief_ide_cli_judge(
        artifact_id="targeting_brief:Northwind",
        brief_payload=_clean_payload(),
        profile_token="company_research_brief:targeting_brief_handoff",
        author_model_family="anthropic",
    )
    pin = research_brief_judge_pin()
    assert len(calls) == 1
    assert calls[0]["model"] == pin.model
    assert 0 <= effort_rank(calls[0]["effort"]) <= effort_rank(pin.reasoning_effort)
    assert calls[0]["json_schema"]["type"] == "object"
    assert card.status == "BLOCKED_IDE_CLI_CALL_FAILED"
    assert card.llm_judge_executed is False


def _passing_card() -> MagicMock:
    card = MagicMock(
        passed=True,
        status="PASSED",
        llm_judge_executed=True,
        normalized_unit_score=1.0,
        failed_check_ids=(),
        preflight_failed_gates=(),
        profile_id="company_research_brief:targeting_brief_handoff",
    )
    card.to_dict.return_value = {"passed": True}
    return card


def _stub_engine(
    monkeypatch: pytest.MonkeyPatch,
    *,
    synthesis_template: str,
    judge: Any,
) -> CompanyBriefEngine:
    engine = CompanyBriefEngine()
    monkeypatch.setenv("APPS_RESEARCH_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setattr(engine, "_resolve_jd_context", lambda _inp: {"company_name": "Northwind"})
    findings = {"company_basics": "- Northwind lending platform overview (https://northwind.example)"}
    monkeypatch.setattr(engine, "_run_research_v2", lambda **_kw: findings)
    monkeypatch.setattr(engine, "_run_research_adaptive", lambda **_kw: findings)
    monkeypatch.setattr(engine, "_load_jd_facets", lambda _anchor: [])
    monkeypatch.setattr(
        engine,
        "_synthesize",
        lambda **_kw: {
            "synthesis_template": synthesis_template,
            "targeting_brief_disposition": "SEALED",
            "apps_rg_targeting_brief_markdown": BRIEF_TEXT,
            "apps_rg_targeting_brief_sidecar": dict(PRIMING_SIDECAR),
        },
    )
    monkeypatch.setattr(engine, "_evaluate_c0_pa_gate", lambda **_kw: ("WEAK_WITH_CAVEATS", "coverage caveat", ""))
    monkeypatch.setattr(engine, "_targeting_c0_gate_allows_handoff", lambda **_kw: True)
    monkeypatch.setattr(
        "apps_research.engines.judges.v3_brief_judge.run_research_brief_ide_cli_judge", judge
    )
    monkeypatch.setattr(
        "apps_research.engines.company_brief_engine._emit_company_brief_marker", lambda **_kw: ""
    )
    return engine


def test_engine_judge_payloads_carry_no_sidecar_or_pipeline_status(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, dict[str, Any]] = {}
    draft_keys_seen: dict[str, tuple[str, ...]] = {}

    def _judge(**kwargs: Any) -> tuple[Any, Any]:
        captured[kwargs["profile_token"]] = dict(kwargs["brief_payload"])
        draft_keys_seen[kwargs["profile_token"]] = tuple(kwargs.get("draft_keys") or ())
        return MagicMock(passed=True), _passing_card()

    engine = _stub_engine(monkeypatch, synthesis_template="company_brief_synthesis_v1", judge=_judge)
    brief = engine.execute({"topic": "Northwind", "depth": "standard"})

    targeting = captured["company_research_brief:targeting_brief_handoff"]
    assert targeting["sidecar"] == {"company_name": "Northwind", "source_register": SOURCE_REGISTER}
    company_view = captured["company_research_brief:company_brief_synthesis"]
    assert "apps_rg_targeting_brief_sidecar" not in company_view
    assert not any(key.startswith("targeting_brief_") for key in company_view)
    assert company_view["company_brief_text"] == BRIEF_TEXT.strip()
    assert draft_keys_seen["company_research_brief:targeting_brief_handoff"] == TARGETING_BRIEF_DRAFT_KEYS
    for payload in captured.values():
        assert judge_visible_payload_leaks(payload) == []
    # The handoff itself still carries the full sidecar for apps_rg.
    assert brief["apps_rg_targeting_brief_sidecar"]["x2_judge_receipt"]["provider_status"] == "MODEL_BACKED_PASS"


def test_leak_block_is_not_retried_through_brief_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    leak_card = MagicMock(
        passed=False,
        status=JUDGE_VISIBLE_LEAK_STATUS,
        llm_judge_executed=False,
        normalized_unit_score=None,
        failed_check_ids=(),
        preflight_failed_gates=(),
        profile_id="company_research_brief:targeting_brief_handoff",
    )
    leak_card.to_dict.return_value = {"passed": False}
    calls: list[str] = []

    def _judge(**kwargs: Any) -> tuple[Any, Any]:
        calls.append(kwargs["profile_token"])
        return MagicMock(passed=True), leak_card

    engine = _stub_engine(
        monkeypatch, synthesis_template="apps_rg_targeting_brief_synthesis_v1", judge=_judge
    )
    brief = engine.execute({"topic": "Northwind", "depth": "standard"})

    assert len(calls) == 1
    assert brief["targeting_brief_disposition"] == "BLOCKED"
    assert JUDGE_VISIBLE_LEAK_STATUS in brief["targeting_brief_block_reason"]
    assert v3_brief_judge.JUDGE_VISIBLE_LEAK_STATUS == JUDGE_VISIBLE_LEAK_STATUS


def test_authored_prose_and_quoted_sources_are_not_wrapper_metadata() -> None:
    """Words such as "Company profile:" are brief prose, not a leaked profile header; a
    permanent leak block on them stopped the whole run before any resume section."""
    payload = {
        "company_name": "Northwind",
        "targeting_brief_text": "# Northwind briefing\nCompany profile: Northwind lends to small businesses.\n",
        "sidecar": judge_safe_sidecar(PRIMING_SIDECAR),
        "verified_external_sources": [{"family": "company_basics", "evidence": "Risk profile: low"}],
    }

    assert judge_visible_payload_leaks(payload) == []


def test_model_identity_in_prose_or_metadata_still_leaks() -> None:
    prose = {"targeting_brief_text": "Drafted by gemini-4-neon-high for Northwind.\n"}
    metadata = {"targeting_brief_text": BRIEF_TEXT, "notes": "PROFILE: targeting_brief_handoff"}
    company_view = {"company_brief_text": "Author family: neon; author_model_family=neon"}

    assert judge_visible_payload_leaks(prose)
    assert judge_visible_payload_leaks(metadata)
    assert judge_visible_payload_leaks(company_view, draft_keys=("candidate_draft",))
