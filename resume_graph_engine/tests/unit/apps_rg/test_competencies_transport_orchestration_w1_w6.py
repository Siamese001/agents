"""Unit + contract tests for the competencies transport/orchestration finish fix (W1–W6).

Covers the plan acceptance criteria WITHOUT touching the network:

* W1 — centralized timeout policy (operator-set budgets are honored up to a bounded ceiling;
  invalid env falls back safely).
* W2 — streamed Anthropic transport records progress/timing metadata; a slow-then-stalled call
  surfaces last-progress on timeout; a successful call still returns ``REAL_LLM``.
* W3 — the Claude pool selector resolves its own timeout env and writes an honest
  lifecycle receipt.
* W4 — per-path progress receipt is written BEFORE the first path completes and updated per path.
* W5/W6 — closeout mode is explicit/auditable and NEVER weakens the competencies contract (adaptive 6-8
  final categories, graph-only proof authority, unchanged min selection score, X2/X3 unaffected).
"""
from __future__ import annotations

import json
import types

from tests.helpers import apps_rg_model_pins as pins

import pytest

from apps_rg.runtime.providers.external_provider import (
    DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS,
    ExternalProvider,
    external_provider_timeout_max_s,
    resolve_external_section_timeout_s,
)
from apps_rg.runtime.providers.provider_gateway import ProviderProfile


# --------------------------------------------------------------------------------------------------
# W1 — timeout resolver
# --------------------------------------------------------------------------------------------------
def test_w1_resolver_honors_budget_within_ceiling(monkeypatch):
    monkeypatch.delenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", raising=False)
    assert resolve_external_section_timeout_s(180) == 180.0


def test_w1_resolver_bounded_by_ceiling(monkeypatch):
    monkeypatch.delenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", raising=False)
    assert resolve_external_section_timeout_s(99999) == 300.0  # default ceiling


def test_w1_resolver_invalid_falls_back_to_default(monkeypatch):
    monkeypatch.delenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", raising=False)
    assert resolve_external_section_timeout_s("not-a-number") == DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
    assert resolve_external_section_timeout_s(0) == DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
    assert resolve_external_section_timeout_s(None) == DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS


def test_w1_ceiling_env_override(monkeypatch):
    monkeypatch.setenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", "180")
    assert external_provider_timeout_max_s() == 180.0
    assert resolve_external_section_timeout_s(170) == 170.0
    assert resolve_external_section_timeout_s(250) == 180.0

    # Hard upper bound protects against a hostile/typo value turning into an extended hang.
    monkeypatch.setenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", "999999")
    assert external_provider_timeout_max_s() == 300.0


def test_w1_ceiling_malformed_falls_back(monkeypatch):
    monkeypatch.setenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", "garbage")
    assert external_provider_timeout_max_s() == 300.0


def test_w1_competencies_chat_timeout_caps_extended_budget(monkeypatch):
    from apps_rg.runtime.providers.competencies_live_provider_gate import (
        competencies_provider_chat_timeout_s,
    )

    monkeypatch.delenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", raising=False)
    monkeypatch.setenv("APPS_RG_COMPETENCIES_CHAT_TIMEOUT_SECONDS", "1000")
    assert competencies_provider_chat_timeout_s() == 300

    monkeypatch.delenv("APPS_RG_COMPETENCIES_CHAT_TIMEOUT_SECONDS", raising=False)
    assert competencies_provider_chat_timeout_s() == 240  # default for normal runs stays bounded


def test_competencies_output_budget_covers_structured_candidate_json():
    from apps_rg.runtime.sections.competencies_lane_defaults import (
        COMPETENCIES_MAX_OUTPUT_TOKENS,
        competencies_self_consistency_output_tokens,
    )

    assert COMPETENCIES_MAX_OUTPUT_TOKENS >= 6000
    assert 1500 <= competencies_self_consistency_output_tokens() <= COMPETENCIES_MAX_OUTPUT_TOKENS


def test_competencies_sc_output_budget_env_is_bounded(monkeypatch):
    from apps_rg.runtime.sections.competencies_lane_defaults import (
        COMPETENCIES_MAX_OUTPUT_TOKENS,
        DEFAULT_COMPETENCIES_SC_OUTPUT_TOKENS,
        competencies_self_consistency_output_tokens,
    )

    monkeypatch.delenv("APPS_RG_COMPETENCIES_SC_OUTPUT_TOKENS", raising=False)
    assert competencies_self_consistency_output_tokens() == DEFAULT_COMPETENCIES_SC_OUTPUT_TOKENS

    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_OUTPUT_TOKENS", "999999")
    assert competencies_self_consistency_output_tokens() == COMPETENCIES_MAX_OUTPUT_TOKENS

    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_OUTPUT_TOKENS", "12")
    assert competencies_self_consistency_output_tokens() == 1500

    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_OUTPUT_TOKENS", "bad")
    assert competencies_self_consistency_output_tokens() == DEFAULT_COMPETENCIES_SC_OUTPUT_TOKENS


# --------------------------------------------------------------------------------------------------
# W2 — transport timing metadata + last-progress on timeout
# --------------------------------------------------------------------------------------------------
def test_w2_cli_drafting_transport_records_timing_and_progress(monkeypatch):
    from apps_rg.runtime.providers import ide_cli_generation as icg
    from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeResult

    def _fake_claude(prompt, *, model, effort=None, system_prompt=None, timeout_s=600, claude_bin=None, **_kw):
        return ClaudeResult(
            model_requested=model,
            model_reported=model,
            drafting_model_label="Claude Sonnet 5.5",
            status="SUCCESS",
            response='{"competencies":[]}',
            structured_output=None,
            usage={"input_tokens": 5, "output_tokens": 7},
            duration_seconds=0.5,
            session_id="sess-comp-1",
        )

    monkeypatch.setattr(icg, "cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: "")
    monkeypatch.setattr(icg._cli_drafting, "run_claude", _fake_claude)
    model = pins.CLAUDE_GENERATOR_MODEL
    sink: dict = {}
    out = icg.call_cli_drafting_generation(
        request={"model": model, "section_id": "competencies", "max_tokens": 50, "progress_sink": sink},
        body={"model": model, "messages": [{"role": "user", "content": "hi"}]},
        environ={"APPS_RG_GENERATION_TRANSPORT": "claude_cli", "CLAUDE_CLI_BIN": "/fake/claude"},
    )
    timing = out["transport_timing"]
    assert timing["chunk_count"] == 1
    assert timing["read_iterations"] == 1
    assert timing["raw_output_chars"] > 0
    assert timing["first_byte_after_s"] is not None
    assert timing["completed_after_s"] is not None
    assert timing["transport"] == "claude_cli"
    # The caller-owned sink is populated in place so a timeout could read it.
    assert sink["completed"] is True
    assert sink["raw_output_chars"] > 0
    assert sink["chunk_count"] == 1


def test_w2_generate_success_returns_real_llm_and_surfaces_timing():
    def fake_transport(req):
        return {
            "text": '{"competencies":[]}',
            "model": pins.CLAUDE_GENERATOR_MODEL,
            "transport_timing": {"chunk_count": 3},
        }

    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "k"},
        transport=fake_transport,
    )
    compiled = types.SimpleNamespace(prompt_blocks=(), system_preamble="sys", user_instruction="hi")
    res = prov.generate(compiled, token_budget=100, temperature=0.0, timeout_seconds=1000)
    assert res.runtime_generation_status == "REAL_LLM"
    assert res.provider_response["transport_timing"] == {"chunk_count": 3}
    assert res.provider_response["effective_timeout_seconds"] == 300.0


def test_w2_generate_timeout_surfaces_last_progress():
    def stalling_transport(req):
        sink = req.get("progress_sink")
        if isinstance(sink, dict):
            sink.update({"last_progress_after_s": 5.0, "raw_output_chars": 42, "chunk_count": 3})
        raise TimeoutError("simulated mid-stream stall")

    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "k"},
        transport=stalling_transport,
    )
    compiled = types.SimpleNamespace(prompt_blocks=(), system_preamble="sys", user_instruction="hi")
    res = prov.generate(compiled, token_budget=100, temperature=0.0, timeout_seconds=30)
    assert res.runtime_generation_status == "BLOCKED"
    assert "chars_received=42" in (res.exact_provider_error or "")
    assert res.provider_response["transport_progress"]["raw_output_chars"] == 42


# --------------------------------------------------------------------------------------------------
# W3 — selector timeout + honest receipt
# --------------------------------------------------------------------------------------------------
def test_w3_selector_timeout_env_resolved(monkeypatch):
    import apps_rg.runtime.judges.bullet_pool_claude_selector as sel

    monkeypatch.delenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", raising=False)
    monkeypatch.delenv("APPS_RG_POOL_SELECTOR_TIMEOUT_SECONDS", raising=False)
    assert sel.pool_selector_timeout_s() == 90.0
    assert (
        sel.pool_selector_timeout_s(
            default_seconds=sel.DEFAULT_COMPETENCIES_POOL_SELECTOR_TIMEOUT_SECONDS
        )
        == 240.0
    )

    monkeypatch.setenv("APPS_RG_POOL_SELECTOR_TIMEOUT_SECONDS", "180")
    assert sel.pool_selector_timeout_s() == 180.0

    monkeypatch.setenv("APPS_RG_POOL_SELECTOR_TIMEOUT_SECONDS", "5")  # below floor
    assert sel.pool_selector_timeout_s() == 30.0

    monkeypatch.delenv("APPS_RG_POOL_SELECTOR_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", "180")
    assert (
        sel.pool_selector_timeout_s(
            default_seconds=sel.DEFAULT_COMPETENCIES_POOL_SELECTOR_TIMEOUT_SECONDS
        )
        == 180.0
    )


def test_w3_selector_timing_receipt_written(tmp_path):
    import apps_rg.runtime.judges.bullet_pool_claude_selector as sel

    sel._write_selector_timing_receipt(tmp_path, {"phase": "error", "outcome": "selector_timeout"})
    path = tmp_path / sel.SELECTOR_TIMING_RECEIPT_FILENAME
    assert path.is_file()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["outcome"] == "selector_timeout"


def test_w3_competencies_selector_uses_extended_timeout_and_schema_safe_effort_default(monkeypatch):
    import apps_rg.runtime.judges.bullet_pool_claude_selector as sel
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
    from apps_rg.runtime.reasoning.competencies_graph_pool import COMPETENCIES_FINAL_CATEGORY_COUNT

    categories = [
        {
            "category_label": f"Category_{i}",
            "terms": [
                {
                    "text": f"term-{i}",
                    "source_fact_id": "bul_001",
                    "source_fact_ids": ["bul_001"],
                    "support_class": "FACT_ONLY",
                }
            ],
            "source_fact_ids": ["bul_001"],
        }
        for i in range(COMPETENCIES_FINAL_CATEGORY_COUNT)
    ]
    paths = [
        SelfConsistencyPath(
            path_index=0,
            temperature=0.35,
            runtime_generation_status="REAL_LLM",
            raw_output="",
            parsed={"competencies": categories, "claim_ledger": []},
            parse_error="",
            provider_result=None,
        )
    ]
    selections = [
        {
            "category_label": f"Category_{i}",
            "path_index": 0,
            "score": 0.9,
            "passes": True,
            "rationale": f"slot {i}",
        }
        for i in range(COMPETENCIES_FINAL_CATEGORY_COUNT)
    ]
    captured: dict[str, object] = {}

    class FakeJudge:
        provider_key = "anthropic_claude"
        provider_name = "Anthropic Claude"
        model_name = "claude-test"
        provider_status = "MODEL_BACKED_PASS"
        exact_provider_error = None
        pass_ = True
        rationale = "test-model-source"

        def to_dict(self):
            return {
                "provider_key": self.provider_key,
                "provider_name": self.provider_name,
                "model_name": self.model_name,
                "provider_status": self.provider_status,
                "exact_provider_error": self.exact_provider_error,
                "pass": True,
                "pass_": True,
                "rationale": self.rationale,
            }

    monkeypatch.delenv("APPS_RG_POOL_SELECTOR_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", raising=False)
    # Selectors run keyless on the OpenAI CLI: product transport plus a ready OpenAI CLI, no provider key.
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    monkeypatch.setattr(
        "apps_rg.runtime.providers.ide_cli_generation.ide_cli_generation_unavailable_reason",
        lambda environ=None, openai_cli_bin=None: "",
    )
    monkeypatch.setattr(sel, "bootstrap_apps_rg_env", lambda: None)
    monkeypatch.setattr(
        sel,
        "resolve_selector_provider_model",
        lambda _role: (
            "anthropic_claude",
            __import__("apps_rg.runtime.providers.ide_cli_generation", fromlist=["x"]).ide_cli_generation_models()[0],
            "test-model-source",
        ),
    )

    def fake_anthropic_selector(**kwargs):
        captured["timeout_s"] = kwargs["timeout_s"]
        captured["reasoning_effort"] = kwargs["reasoning_effort"]
        return FakeJudge(), {"selections": selections, "pool_summary": {}}

    monkeypatch.setattr(sel, "_call_anthropic_pool_selector", fake_anthropic_selector)

    sel.run_claude_bullet_pool_selection(
        section_id="competencies",
        slot_kind="competencies",
        paths=paths,
        targeting_context={
            "allowed_fact_ids": ["bul_001"],
            "allowed_skill_ids": [],
            "resume_support_blob_lower": "bul_001 alpha beta",
        },
        mode="blocked_if_unavailable",
    )

    assert captured["timeout_s"] == sel.DEFAULT_COMPETENCIES_POOL_SELECTOR_TIMEOUT_SECONDS
    # Live Sonnet 5 evidence showed medium/high adaptive thinking can consume
    # the governed 4096-token room before the required JSON is emitted.
    assert captured["reasoning_effort"] == "low"


def test_w3_no_hardcoded_60s_selector_timeout():
    """Regression guard: the literal urlopen(..., timeout=60) must be gone."""
    import inspect

    import apps_rg.runtime.judges.bullet_pool_claude_selector as sel

    src = inspect.getsource(sel._call_anthropic_pool_selector)
    assert "timeout=60)" not in src
    assert "timeout=timeout_s" in src


# --------------------------------------------------------------------------------------------------
# W4 — per-path progress receipts
# --------------------------------------------------------------------------------------------------
def test_live_path_cap_prevents_explicit_and_appended_path_fanout(tmp_path, monkeypatch):
    import apps_rg.runtime.reasoning.bullet_lane_self_consistency as scmod
    from apps_rg.runtime.providers.provider_contract import ProviderResult

    monkeypatch.setenv("APPS_RG_SELF_CONSISTENCY_PATH_CAP", "1")
    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_PARALLEL", "0")
    calls: list[float | None] = []

    def fake_call(
        _profile,
        _payload,
        *,
        artifact_dir=None,
        run_id=None,
        temperature_override=None,
        token_budget=None,
    ):
        calls.append(temperature_override)
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output='{"competencies":[],"claim_ledger":[]}',
            provider_response={},
        )

    monkeypatch.setattr(scmod, "call_section_model_provider", fake_call)
    common = {
        "section_lane": "competencies",
        "provider_payload": {"messages": [{"role": "user", "content": "x"}]},
        "parse_model_json": lambda raw: (json.loads(raw), ""),
        "artifact_dir": tmp_path,
        "run_id": "run-live-cap",
    }

    initial, _ = scmod.run_provider_self_consistency_paths(
        **common,
        path_count=4,
    )
    appended, last = scmod.run_provider_self_consistency_paths(
        **common,
        path_count=4,
        path_index_start=1,
        append_artifacts=True,
    )

    assert len(initial) == 1
    assert appended == []
    assert last is None
    assert len(calls) == 1


def test_w4_progress_receipt_written_before_first_path_completes(tmp_path, monkeypatch):
    import apps_rg.runtime.reasoning.bullet_lane_self_consistency as scmod
    from apps_rg.runtime.providers.provider_contract import ProviderResult

    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_PARALLEL", "0")
    seen_started_row = {"ok": False}

    def fake_call(profile, payload, *, artifact_dir=None, run_id=None, temperature_override=None, token_budget=None):
        # At the moment the provider is invoked, a "started" row (completed_at=None) must already
        # be on disk — proving the board is flushed BEFORE the path completes.
        prog = json.loads((artifact_dir / scmod.PROGRESS_RECEIPT_FILENAME).read_text(encoding="utf-8"))
        if any(r["completed_at"] is None for r in prog["paths"]):
            seen_started_row["ok"] = True
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=False,
            exact_provider_error="simulated provider stall",
            runtime_generation_status="BLOCKED",
            model="m",
            raw_model_output="",
            provider_response=None,
        )

    monkeypatch.setattr(scmod, "call_section_model_provider", fake_call)

    paths, _last = scmod.run_provider_self_consistency_paths(
        section_lane="competencies",
        provider_payload={"messages": [{"role": "user", "content": "x"}]},
        parse_model_json=lambda raw: (None, "unused"),
        artifact_dir=tmp_path,
        run_id="run-1",
        temperature_bounds=(0.30, 0.50),
        base_temperature=0.4,
        path_count=2,
    )

    assert seen_started_row["ok"], "progress board was not flushed before the first path completed"
    doc = json.loads((tmp_path / scmod.PROGRESS_RECEIPT_FILENAME).read_text(encoding="utf-8"))
    assert doc["path_count"] == 2
    assert doc["paths_completed"] == 2
    for row in doc["paths"]:
        assert row["completed_at"] is not None
        assert row["runtime_generation_status"] == "BLOCKED"
        assert row["parse_ok"] is False
        assert row["provider_error"] == "simulated provider stall"


def test_competencies_self_consistency_payload_gets_path_diversity_framing(
    tmp_path,
    monkeypatch,
):
    import apps_rg.runtime.reasoning.bullet_lane_self_consistency as scmod
    from apps_rg.runtime.providers.provider_contract import ProviderResult

    seen_contents: list[str] = []
    seen_messages: list[list[dict[str, object]]] = []

    def fake_call(profile, payload, *, artifact_dir=None, run_id=None, temperature_override=None, token_budget=None):
        messages = list(payload.get("messages") or [])
        seen_messages.append(messages)
        seen_contents.append(str((messages or [{}])[-1].get("content") or ""))
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output='{"competencies":[],"claim_ledger":[]}',
            provider_response={},
        )

    monkeypatch.setattr(scmod, "call_section_model_provider", fake_call)

    paths, _last = scmod.run_provider_self_consistency_paths(
        section_lane="competencies",
        provider_payload={"messages": [{"role": "system", "content": "base"}]},
        parse_model_json=lambda raw: (json.loads(raw), ""),
        artifact_dir=tmp_path,
        run_id="run-1",
        temperature_bounds=(0.30, 0.50),
        base_temperature=0.4,
        path_count=2,
    )

    assert len(paths) == 2
    assert len(seen_contents) == 2
    assert all(msgs[-1]["role"] == "user" for msgs in seen_messages)
    assert all("SELF_CONSISTENCY_CANDIDATE_CONTRACT" in content for content in seen_contents)
    assert all("selected_fact_plan as a stub" in content for content in seen_contents)
    by_path = {
        0: next(c for c in seen_contents if "COMPETENCIES_PATH_DIVERSITY (path_index=0" in c),
        1: next(c for c in seen_contents if "COMPETENCIES_PATH_DIVERSITY (path_index=1" in c),
    }
    assert "agentic platform architecture" in by_path[0]
    assert "runtime governance and gates" in by_path[1]


def test_competencies_self_consistency_compacts_system_prompt_for_provider():
    from apps_rg.runtime.sections.competency_capability_evidence import (
        COMPETENCIES_SC_COMPACT_SYSTEM_MARKER,
        append_competencies_path_diversity_to_messages,
    )

    compiled_system = "\n".join(
        [
            "<!-- SLOT: S0 --> full system law",
            "<candidate_facts confidence=\"1.0\">",
            "CANONICAL_EMPLOYMENT_BULLETS:",
            "- reb_unify_partner_channel_cosell: partner AI architecture",
            (
                "COMPETENCY_BUNDLE ccb_partner_applied_ai_architecture | "
                "family: partner_applied_ai_architecture\\n"
                "  display_label_candidate: Partner Applied AI Architecture\\n"
                "  target_taxonomy_category_ids: ['cloud_partner_ecosystems']\\n"
                "  graph_skill_node_ids: ['skill_partner_joint_solution_development']\\n"
                "  linked_source_fact_ids: ['reb_ibm_aws_alliance_partner_cosell_gtm']\\n"
                "  target_relevance_rationale: " + ("too verbose " * 160)
            ),
            "</candidate_facts>",
            "<jd_requirements>",
            "TARGET_TITLE (NOT PROOF): Manager of Applied AI Architecture, Partnerships",
            "JD_TEXT (ranking only): " + ("partnerships applied AI architecture " * 120),
            "</jd_requirements>",
            "<!-- SLOT: E0 -->",
            "<example id=\"too_large\">do not keep examples in SC payload</example>",
            "<!-- SLOT: R0 -->",
            "{\"large_schema\":\"do not keep schema repetition in SC payload\"}",
        ]
    )

    messages = append_competencies_path_diversity_to_messages(
        [{"role": "system", "content": compiled_system}],
        path_index=0,
        temperature=0.31,
    )

    assert len(messages) == 2
    compact_system = str(messages[0]["content"])
    user_request = str(messages[1]["content"])
    assert messages[1]["role"] == "user"
    assert COMPETENCIES_SC_COMPACT_SYSTEM_MARKER in compact_system
    assert "CANONICAL_EMPLOYMENT_BULLETS" in compact_system
    assert "COMPETENCY_BUNDLE ccb_partner_applied_ai_architecture" in compact_system
    assert "target_taxonomy_category_ids" in compact_system
    assert "skill_partner_joint_solution_development" in compact_system
    assert "target_relevance_rationale" not in compact_system
    assert "Manager of Applied AI Architecture, Partnerships" in compact_system
    # The saving comes from the evidence, examples and schema; the job text goes in whole.
    jd_block = compiled_system[compiled_system.index("<jd_requirements>") : compiled_system.index("</jd_requirements>")]
    assert jd_block in compact_system
    assert len(compact_system) - len(jd_block) < 3000
    assert "too_large" not in compact_system
    assert "large_schema" not in compact_system
    assert "SELF_CONSISTENCY_CANDIDATE_CONTRACT" in user_request
    assert "markdown fences" in user_request


def test_competencies_self_consistency_runs_paths_with_bounded_parallelism(
    tmp_path,
    monkeypatch,
):
    import re
    import threading
    import time

    import apps_rg.runtime.reasoning.bullet_lane_self_consistency as scmod
    from apps_rg.runtime.providers.provider_contract import ProviderResult

    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_PARALLEL", "1")
    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_MAX_PARALLEL", "2")
    lock = threading.Lock()
    active = {"count": 0, "max": 0}

    def fake_call(profile, payload, *, artifact_dir=None, run_id=None, temperature_override=None, token_budget=None):
        content = str((payload.get("messages") or [{}])[-1].get("content") or "")
        match = re.search(r"path_index=(\d+)", content)
        idx = int(match.group(1)) if match else -1
        with lock:
            active["count"] += 1
            active["max"] = max(active["max"], active["count"])
        time.sleep(0.05)
        with lock:
            active["count"] -= 1
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output=json.dumps({"competencies": [{"category_label": f"C{idx}", "terms": []}]}),
            provider_response={},
        )

    monkeypatch.setattr(scmod, "call_section_model_provider", fake_call)

    paths, _last = scmod.run_provider_self_consistency_paths(
        section_lane="competencies",
        provider_payload={"messages": [{"role": "user", "content": "base"}]},
        parse_model_json=lambda raw: (json.loads(raw), ""),
        artifact_dir=tmp_path,
        run_id="run-1",
        temperature_bounds=(0.30, 0.50),
        base_temperature=0.4,
        path_count=4,
    )

    assert active["max"] == 2
    assert [p.path_index for p in paths] == [0, 1, 2, 3]
    assert [
        (p.parsed or {}).get("competencies", [{}])[0].get("category_label") for p in paths
    ] == ["C0", "C1", "C2", "C3"]
    doc = json.loads((tmp_path / "self_consistency_paths.json").read_text(encoding="utf-8"))
    assert doc["execution_mode"] == "parallel"
    assert doc["max_parallel"] == 2
    progress = json.loads((tmp_path / scmod.PROGRESS_RECEIPT_FILENAME).read_text(encoding="utf-8"))
    assert progress["execution_mode"] == "parallel"
    assert progress["paths_completed"] == 4


def test_competencies_self_consistency_defaults_to_serial_with_bounded_budget(
    tmp_path,
    monkeypatch,
):
    import apps_rg.runtime.reasoning.bullet_lane_self_consistency as scmod
    from apps_rg.runtime.providers.provider_contract import ProviderResult
    from apps_rg.runtime.sections.competencies_lane_defaults import (
        DEFAULT_COMPETENCIES_SC_OUTPUT_TOKENS,
    )

    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_PARALLEL", "0")
    monkeypatch.delenv("APPS_RG_COMPETENCIES_SC_MAX_PARALLEL", raising=False)
    seen_budgets: list[int | None] = []

    def fake_call(profile, payload, *, artifact_dir=None, run_id=None, temperature_override=None, token_budget=None):
        seen_budgets.append(token_budget)
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output=json.dumps({"competencies": [{"category_label": "C", "terms": []}]}),
            provider_response={},
        )

    monkeypatch.setattr(scmod, "call_section_model_provider", fake_call)

    paths, _last = scmod.run_provider_self_consistency_paths(
        section_lane="competencies",
        provider_payload={
            "messages": [{"role": "user", "content": "base"}],
            "max_tokens": DEFAULT_COMPETENCIES_SC_OUTPUT_TOKENS,
        },
        parse_model_json=lambda raw: (json.loads(raw), ""),
        artifact_dir=tmp_path,
        run_id="run-1",
        temperature_bounds=(0.30, 0.50),
        base_temperature=0.4,
        path_count=2,
    )

    assert len(paths) == 2
    assert seen_budgets == [DEFAULT_COMPETENCIES_SC_OUTPUT_TOKENS] * 2
    doc = json.loads((tmp_path / "self_consistency_paths.json").read_text(encoding="utf-8"))
    assert doc["execution_mode"] == "serial"
    assert doc["max_parallel"] == 1
    progress = json.loads((tmp_path / scmod.PROGRESS_RECEIPT_FILENAME).read_text(encoding="utf-8"))
    assert progress["paths"][0]["token_budget"] == DEFAULT_COMPETENCIES_SC_OUTPUT_TOKENS


def test_competencies_self_consistency_stops_after_zero_output_provider_timeout(
    tmp_path,
    monkeypatch,
):
    import apps_rg.runtime.reasoning.bullet_lane_self_consistency as scmod
    from apps_rg.runtime.providers.provider_contract import ProviderResult

    monkeypatch.setenv("APPS_RG_COMPETENCIES_SC_PARALLEL", "0")
    calls = {"count": 0}

    def fake_call(profile, payload, *, artifact_dir=None, run_id=None, temperature_override=None, token_budget=None):
        calls["count"] += 1
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=False,
            exact_provider_error=(
                "External provider call failed: TimeoutError: External provider wall-clock timeout "
                "after 240s [last_progress_after_s=236.718, chars_received=0, chunk_count=2]"
            ),
            runtime_generation_status="BLOCKED",
            model="m",
            raw_model_output="",
            provider_response={},
        )

    monkeypatch.setattr(scmod, "call_section_model_provider", fake_call)

    paths, last = scmod.run_provider_self_consistency_paths(
        section_lane="competencies",
        provider_payload={"messages": [{"role": "user", "content": "base"}]},
        parse_model_json=lambda raw: (json.loads(raw), ""),
        artifact_dir=tmp_path,
        run_id="run-1",
        temperature_bounds=(0.30, 0.50),
        base_temperature=0.4,
        path_count=3,
    )

    assert calls["count"] == 1
    assert len(paths) == 1
    assert last is paths[0].provider_result
    progress = json.loads((tmp_path / scmod.PROGRESS_RECEIPT_FILENAME).read_text(encoding="utf-8"))
    assert progress["path_count"] == 1
    assert progress["paths_completed"] == 1
    assert progress["paths"][0]["provider_error"].startswith("External provider call failed")


# --------------------------------------------------------------------------------------------------
# W5/W6 — closeout mode is auditable and does NOT weaken the competencies contract
# --------------------------------------------------------------------------------------------------
def test_w6_closeout_mode_flag(monkeypatch):
    from apps_rg.runtime.reasoning import competencies_graph_pool as cgp

    monkeypatch.delenv("APPS_RG_E2E_CLOSEOUT_MODE", raising=False)
    assert cgp.e2e_closeout_mode_active() is False
    monkeypatch.setenv("APPS_RG_E2E_CLOSEOUT_MODE", "1")
    assert cgp.e2e_closeout_mode_active() is True


def test_w6_closeout_caps_regen_but_explicit_env_wins(monkeypatch):
    from apps_rg.runtime.reasoning import competencies_graph_pool as cgp

    monkeypatch.delenv("APPS_RG_COMPETENCIES_MAX_REGEN_ROUNDS", raising=False)
    monkeypatch.delenv("APPS_RG_EMPLOYMENT_BULLET_MAX_REGEN_ROUNDS", raising=False)
    monkeypatch.setenv("APPS_RG_E2E_CLOSEOUT_MODE", "1")
    assert cgp.max_competencies_regen_rounds() == 1  # closeout default cap

    monkeypatch.setenv("APPS_RG_COMPETENCIES_MAX_REGEN_ROUNDS", "0")
    assert cgp.max_competencies_regen_rounds() == 0  # explicit env overrides closeout default


def test_w6_strict_default_regen_unchanged(monkeypatch):
    from apps_rg.runtime.reasoning import competencies_graph_pool as cgp

    monkeypatch.delenv("APPS_RG_E2E_CLOSEOUT_MODE", raising=False)
    monkeypatch.delenv("APPS_RG_COMPETENCIES_MAX_REGEN_ROUNDS", raising=False)
    monkeypatch.delenv("APPS_RG_EMPLOYMENT_BULLET_MAX_REGEN_ROUNDS", raising=False)
    assert cgp.max_competencies_regen_rounds() == 2  # product default unchanged when no closeout


def test_w6_closeout_does_not_weaken_contract(monkeypatch):
    """Closeout keeps adaptive 6-8 categories + graph authority + unchanged score floor."""
    from apps_rg.runtime.reasoning import competencies_graph_pool as cgp

    monkeypatch.delenv("APPS_RG_COMPETENCIES_MIN_SELECTION_SCORE", raising=False)
    monkeypatch.delenv("APPS_RG_EMPLOYMENT_BULLET_MIN_SELECTION_SCORE", raising=False)
    monkeypatch.setenv("APPS_RG_E2E_CLOSEOUT_MODE", "1")
    assert cgp.COMPETENCIES_MIN_CATEGORY_COUNT == 6
    assert cgp.COMPETENCIES_FINAL_CATEGORY_COUNT == 8
    assert cgp.COMPETENCIES_CANDIDATE_CATEGORY_COUNT == 8
    # The selection score floor is NOT lowered by closeout mode.
    assert cgp.min_competencies_selection_score() == cgp.DEFAULT_COMPETENCIES_MIN_SELECTION_SCORE


def test_graph_authority_preserved_in_selection_prompt():
    """The competencies selector prompt must keep graph/fact-only proof authority — never base resume."""
    from apps_rg.runtime.judges.bullet_pool_claude_selector import (
        _competencies_graph_selection_prompt,
    )

    prompt = _competencies_graph_selection_prompt(
        pool_text="POOL",
        targeting_context={"jd_text": "j", "briefing": "b", "skills_graph_ref": "ref"},
        min_score_threshold=0.72,
        selector_name="openai_chatgpt",
    )
    assert "augmented_skills_graph" in prompt
    assert "selected_fact_plan" in prompt
    # JD/briefing are targeting-only and base-resume skills are explicitly not proof.
    assert "base-resume" in prompt
    assert "targeting" in prompt.lower()
    assert "openai_chatgpt" in prompt


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
