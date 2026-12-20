"""apps-test-model: APP CONTRACT.

Tests for apps_research.engines.company_brief_engine fail-closed retrieval.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

from tests.helpers import apps_rg_model_pins as pins

import pytest
import apps_research

from apps_research.engines.company_brief_engine import (
    APPS_RESEARCH_BRIEF_MODEL,
    APPS_RESEARCH_BRIEF_REASONING_EFFORT,
    CompanyBriefEngine,
    CompanyBriefUnavailableError,
    _company_brief_primary_openai_model,
    _enforce_company_brief_prompt_budget,
    _v2_enabled,
)

_PASS_X2_RECEIPT = {
    "schema_version": "apps_research.apps_rg_handoff_x2_judge_receipt.v1",
    "gate_id": "X2_RESEARCH_SEMANTIC_GATE",
    "judge_name": "ide_gemini_argon",
    "judge_provider": "ide_cli",
    "judge_model_requested": pins.RESEARCH_JUDGE_MODEL,
    "judge_model": pins.RESEARCH_JUDGE_MODEL,
    "thinking_level": pins.RESEARCH_JUDGE_REASONING_EFFORT,
    "model_observation_status": "OBSERVED_PROVIDER_RESPONSE",
    "threshold": 0.75,
    "model_backed": True,
    "status": "PASS",
    "score": 0.91,
    "verdict": "PASS",
    "provider_status": "MODEL_BACKED_PASS",
}


def test_v2_flag_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """V2 retrieval pipeline is opt-in via APPS_RESEARCH_RETRIEVAL_V2 (plan §P1.4)."""
    monkeypatch.delenv("APPS_RESEARCH_RETRIEVAL_V2", raising=False)
    assert _v2_enabled() is False


def test_v2_flag_on_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RESEARCH_RETRIEVAL_V2", "1")
    assert _v2_enabled() is True


def test_company_brief_prompt_budget_blocks_oversize_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RESEARCH_MAX_INPUT_TOKENS", "1024")
    with pytest.raises(CompanyBriefUnavailableError, match="input exceeds the preflight cap"):
        _enforce_company_brief_prompt_budget("x" * 4_000)


def test_v2_path_offline_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """V2 path with no web provider fails closed without network calls.

    Ensures the feature-flag ON case stays deterministic in offline test environments.
    """
    for k in ("SEARXNG_BASE_URL", "TAVILY_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "disabled")
    monkeypatch.setenv("APPS_RESEARCH_RETRIEVAL_V2", "1")
    engine = CompanyBriefEngine()
    with pytest.raises(CompanyBriefUnavailableError, match="v2 research returned no grounded findings"):
        engine.execute({"topic": "TestCo", "depth": "shallow"})


@pytest.fixture
def offline_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (
        "SEARXNG_BASE_URL",
        "TAVILY_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "APPS_RESEARCH_RETRIEVAL_V2",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "disabled")


def test_engine_fails_closed_without_live_research(offline_env: None) -> None:
    engine = CompanyBriefEngine()
    with pytest.raises(CompanyBriefUnavailableError, match="adaptive research returned no grounded findings"):
        engine.execute({"topic": "TestCo", "depth": "shallow"})


def test_engine_rejects_empty_topic(offline_env: None) -> None:
    engine = CompanyBriefEngine()
    with pytest.raises(ValueError):
        engine.execute({"topic": ""})


def test_engine_uses_jd_facets_into_mirror_seed(tmp_path, offline_env: None) -> None:
    jd_path = tmp_path / "jd.json"
    jd_path.write_text(
        json.dumps({"must_have": ["consulting", "agentic", "data"], "keywords": ["AI"]}),
        encoding="utf-8",
    )
    engine = CompanyBriefEngine()
    with pytest.raises(CompanyBriefUnavailableError, match="adaptive research returned no grounded findings"):
        engine.execute({"topic": "TestCo", "jd_anchor": jd_path, "depth": "shallow"})


def test_c0_bundle_records_retrieval_provenance_and_jd_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RESEARCH_RETRIEVAL_V2", "1")
    engine = CompanyBriefEngine()
    jd_context = {
        "job_title": "Security Architect",
        "responsibilities": ["Own platform security, compliance, privacy, and deployment governance"],
    }
    findings = {
        "company_basics": "https://example.com/company\nCompany DNA and operating model",
        "role_context": "https://example.com/role\nRole context",
        "leadership_and_org": "https://example.com/leadership\nLeadership",
        "recent_news_and_signals": "https://example.com/news\nRecent news",
        "competitive_landscape": "https://example.com/market\nMarket",
        "regulatory_and_legal": "https://example.com/trust\nSecurity compliance privacy risk governance",
        "tech_stack_and_tools": "https://example.com/platform\nPlatform architecture",
    }

    bundle = engine._build_c0_bundle(
        topic="Acme",
        depth_profile="COMPANY_BRIEF_STANDARD",
        profile_cfg={},
        findings=findings,
        synthesis={},
        jd_context=jd_context,
    )

    assert bundle["retrieval_config"]["retrieval_v2_enabled"] is True
    assert "regulatory_and_legal" in bundle["retrieval_config"]["query_families"]
    assert "security_trust" in bundle["jd_retrieval_contract"]["intent_ids"]
    assert "regulatory_and_legal" in bundle["jd_retrieval_contract"]["required_evidence_families"]
    assert "regulatory_and_legal" in bundle["synthesis_guidance"]["ordered_sections"]


def test_claude_synthesis_uses_pinned_model_and_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RESEARCH_MAX_OUTPUT_TOKENS", "777")

    captured: list[dict[str, object]] = []
    responses = iter(
        [
            types.SimpleNamespace(
                model_requested=pins.RESEARCH_GENERATOR_MODEL,
                model_reported=pins.RESEARCH_GENERATOR_MODEL,
                status="SUCCESS",
                response=json.dumps(
                    {
                        "company_archetype": "consulting",
                        "company_dna": {},
                        "tagline": "TestCo",
                    }
                ),
                structured_output=None,
                usage={"input_tokens": 50, "output_tokens": 20},
                session_id="conv-test-1",
            ),
            types.SimpleNamespace(
                model_requested=pins.RESEARCH_GENERATOR_MODEL,
                model_reported=pins.RESEARCH_GENERATOR_MODEL,
                status="SUCCESS",
                response="TestCo targeting brief",
                structured_output=None,
                usage={"input_tokens": 40, "output_tokens": 10},
                session_id="conv-test-2",
            ),
        ]
    )

    def _fake_run_claude(prompt, *, model, system_prompt=None, json_schema=None, effort=None, timeout_s=None, **_kwargs):
        captured.append(
            {
                "prompt": prompt,
                "system_prompt": system_prompt,
                "model": model,
                "effort": effort,
                "timeout_s": timeout_s,
            }
        )
        return next(responses)

    monkeypatch.setattr(
        "apps_research.integrations.ide_cli_research_gateway.claude_cli_ready",
        lambda *_a, **_kwargs: (True, "fake claude"),
    )
    monkeypatch.setattr(
        "apps_research.integrations.ide_cli_research_gateway.run_claude",
        _fake_run_claude,
    )

    engine = CompanyBriefEngine()
    json_out = engine._draft_synthesize(
        prompt="prompt", topic="TestCo", jd_facets=["partnerships"]
    )
    plain_out = engine._draft_synthesize_plain(prompt="prompt")

    assert json_out is not None
    assert json_out["tagline"] == "TestCo"
    assert plain_out == "TestCo targeting brief"
    assert [row["model"] for row in captured] == [
        APPS_RESEARCH_BRIEF_MODEL,
        APPS_RESEARCH_BRIEF_MODEL,
    ]
    assert all(
        row["effort"] == APPS_RESEARCH_BRIEF_REASONING_EFFORT == "medium"
        for row in captured
    )
    assert APPS_RESEARCH_BRIEF_MODEL == pins.RESEARCH_GENERATOR_MODEL


def test_company_brief_model_is_resolved_from_provider_profile() -> None:
    assert APPS_RESEARCH_BRIEF_MODEL == _company_brief_primary_openai_model()


def test_apps_research_active_contracts_do_not_restore_stale_model_pins() -> None:
    package_root = Path(apps_research.__file__).resolve().parent
    stale_claude = "claude-sonnet-" + "4-6"
    stale_gemini_provider = "gemini-pro-" + "3.1-preview"
    checked = (
        package_root / "config/domain_contract/provider_profile.company_brief.v1.yaml",
        package_root / "types/apps_rg_targeting_brief_contract.py",
    )
    for path in checked:
        text = path.read_text(encoding="utf-8")
        assert stale_claude not in text
        assert stale_gemini_provider not in text


def test_c0_bundle_dialectical_contradiction_matrix_and_w9_boundary() -> None:
    engine = CompanyBriefEngine()
    findings = {
        "financials_and_growth": (
            "In 2022 Acme generated $120M ARR with 400 employees.\n"
            "https://acme.example.com/2022\n"
            "In 2025 Acme generated $310M ARR with 950 employees.\n"
            "https://acme.example.com/2025"
        ),
        "company_basics": (
            "Acme Enterprise Platform (homonym note: unrelated subsidiary excluded).\n"
            "https://acme.example.com/about"
        ),
    }
    bundle = engine._build_c0_bundle(
        topic="Acme",
        depth_profile="COMPANY_BRIEF_STANDARD",
        profile_cfg={},
        findings=findings,
        synthesis={},
        jd_context={"company_name": "Acme", "job_title": "SVP Engineering"},
    )
    c_matrix = bundle["contradiction_matrix"]
    assert c_matrix["schema_version"] == "c0_contradiction_matrix.v1"
    assert c_matrix["contradictions_detected"] >= 1
    assert c_matrix["resolved_count"] >= 1
    assert len(c_matrix["resolutions"]) >= 1
    assert c_matrix["unresolved_critical"] == 0

    fresh = bundle["freshness_report"]
    assert fresh["schema_version"] == "c0_freshness_report.v1"
    assert fresh["stale_excluded_count"] >= 1
    assert "financials_and_growth" in fresh["stale_section_ids"]

    judges_dir = Path(apps_research.__file__).resolve().parent / "engines" / "judges"
    violations = [
        py.name
        for py in sorted(judges_dir.glob("*.py"))
        if py.name != "__init__.py"
        and ("def evaluate(" in py.read_text(encoding="utf-8") or "def grade(" in py.read_text(encoding="utf-8"))
    ]
    assert violations == []

