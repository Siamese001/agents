"""Unmocked behavioral and counterfactual tests for Agent 7/7 (Live Canary, MCP Server, Graph Portal & Release Gate) and MR012/MR013 mock scanners."""
from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any

import pytest

from infrastructure.sdks_mcps import openai_cli_transport as cx
from infrastructure.sdks_mcps.drafting_model_ssot import APPROVED_OPENAI_CLI_JUDGE_MODELS
from tools import live_canary_release_auditor as canary
from tools.audit_mock_reachability import audit_production_file, run_audit
from tools.live_canary_release_auditor import (
    OPENAI_CLI_CANARY_PILLAR,
    _openai_cli_canary_candidates,
    _probe_graph_explorer_and_portal,
    _probe_keyless_openai_cli_transport_and_canary,
    _probe_vector_db_mcp_stdio,
    main as live_canary_main,
    run_live_canary_release_audit,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_live_canary_release_auditor_explicit_offline_mode_passes() -> None:
    report = run_live_canary_release_audit(REPO_ROOT, live_canary=False, offline=True, run_release_gate=False)
    assert report["status"] == "PASS", report["gaps"]
    assert report["is_clean"] is True
    assert report["offline_mode"] is True
    assert report["passing_pillars"] == 4
    p1 = report["pillars"]["pillar_1_vector_db_mcp_stdio"]
    assert p1["responses_verified"] == 6
    assert p1["search_hits_verified"] >= 1
    assert p1["vector_stats"]["chroma_exists"] is True
    assert p1["vector_stats"]["expected_dimension"] == 1024

    p2 = report["pillars"]["pillar_2_graph_explorer_and_portal"]
    assert p2["ephemeral_portal_verified"] is True
    assert p2["routes_checked"] >= 11
    assert p2["explorer_gate_passed"] is True
    assert p2["plugin_gate_passed"] is True
    assert p2["standalone_gate_passed"] is True

    p3 = report["pillars"][OPENAI_CLI_CANARY_PILLAR]
    assert p3["live_canary"]["executed"] is False
    assert p3["live_canary"]["mode"] == "OFFLINE_EXPLICIT"
    assert p3["live_canary"]["transport"] == cx.TRANSPORT_ID

    assert live_canary_main(["--repo-root", str(REPO_ROOT), "--offline", "--json"]) == 0


def test_openai_cli_canary_candidates_are_the_approved_judge_list_in_a_stable_order() -> None:
    from tools.hitl_governance import load_approved_provider_models

    candidates = _openai_cli_canary_candidates()
    assert candidates == sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS)
    assert len(candidates) >= 1  # one approved judge model since 12/20/2026
    approved = load_approved_provider_models(REPO_ROOT)
    assert all(c in approved for c in candidates), f"Unregistered canary model(s): {set(candidates) - approved}"


def test_vector_mcp_probe_fails_closed_when_chroma_path_missing(tmp_path: Path) -> None:
    bad_env = {
        "PYTHONPATH": f"{REPO_ROOT}:{REPO_ROOT / 'resume_graph_engine' / 'src'}:{REPO_ROOT / 'outreach_engine' / 'src'}",
        "VECTOR_DB_CHROMA_PATH": str(tmp_path / "missing_chroma"),
        "PATH": "/usr/bin:/bin",
    }
    res = _probe_vector_db_mcp_stdio(REPO_ROOT, env_override=bad_env)
    assert res["passed"] is False
    assert any("vector_stats returned error" in g or "list_collections returned error" in g for g in res["gaps"])


def test_keyless_canary_fails_closed_when_cli_binary_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, "/nonexistent/openai_cli_bin")
    monkeypatch.setattr(canary, "run_openai_cli", lambda *a, **k: calls.append(a[1]))
    res = _probe_keyless_openai_cli_transport_and_canary(live_canary=True, offline=False)
    assert res["passed"] is False and res["openai_cli_ready"] is False
    assert any("Live keyless OpenAI CLI not ready" in g for g in res["gaps"])
    assert calls == [] and res["live_canary"]["executed"] is False


def test_offline_canary_needs_no_openai_cli_and_calls_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, "/nonexistent/openai_cli_bin")
    monkeypatch.setattr(canary, "run_openai_cli", lambda *a, **k: calls.append(a[1]))
    res = _probe_keyless_openai_cli_transport_and_canary(live_canary=False, offline=True)
    assert res["passed"] is True and res["gaps"] == []
    assert res["live_canary"] == {"executed": False, "mode": "OFFLINE_EXPLICIT", "transport": cx.TRANSPORT_ID}
    assert calls == []


# ---------------------------------------------------------------- live OpenAI CLI canary decisions (run_openai_cli replaced)


def _openai_cli_result(model: str, *, input_tokens: Any = 1674, output: Any = None, thread_id: str = "thread-1") -> cx.OpenAICliResult:
    usage: dict[str, Any] = {"output_tokens": 9, "reasoning_output_tokens": 0, "cached_input_tokens": 0}
    if input_tokens is not None:
        usage["input_tokens"] = input_tokens
    structured = {"canary": "ok"} if output is None else output
    return cx.OpenAICliResult(
        model_requested=model,
        judge_model_label=model,
        effort="low",
        status="SUCCESS",
        response=json.dumps(structured),
        structured_output=structured,
        usage=usage,
        thread_id=thread_id,
        duration_seconds=4.2,
        queue_wait_seconds=0.0,
    )


class _Runner:
    """Stands in for run_openai_cli: plays one outcome per call and records what the canary asked for."""

    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, prompt: str, model: str, **kwargs: Any) -> cx.OpenAICliResult:
        self.calls.append({"prompt": prompt, "model": model, **kwargs})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome(model) if callable(outcome) else outcome


_IDENTITY = {
    "entry_path": "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    "executable_path": "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    "executable_sha256": "d" * 64,
    "version": "0.177.3",
}


def _live(monkeypatch: pytest.MonkeyPatch, runner: _Runner) -> dict[str, Any]:
    monkeypatch.setattr(canary, "openai_cli_ready", lambda: (True, ""))
    monkeypatch.setattr(canary, "openai_cli_identity", lambda: dict(_IDENTITY))
    monkeypatch.setattr(canary, "run_openai_cli", runner)
    return _probe_keyless_openai_cli_transport_and_canary(live_canary=True, offline=False)


def test_the_canary_records_the_real_cli_behind_the_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    res = _live(monkeypatch, _Runner(_openai_cli_result))
    assert res["openai_cli_identity"] == _IDENTITY
    assert res["openai_cli_identity"]["executable_path"].endswith("CodexCLI.app/Contents/MacOS/codex")


def test_an_unresolvable_cli_identity_is_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    def _broken() -> dict[str, str]:
        raise cx.OpenAICliUnavailable("wrapper execs a missing file")

    monkeypatch.setattr(canary, "openai_cli_ready", lambda: (True, ""))
    monkeypatch.setattr(canary, "openai_cli_identity", _broken)
    monkeypatch.setattr(canary, "run_openai_cli", _Runner(_openai_cli_result))
    res = _probe_keyless_openai_cli_transport_and_canary(live_canary=True, offline=False)
    assert res["passed"] is False and any("identity unavailable" in g for g in res["gaps"])


def test_live_openai_cli_canary_passes_on_the_first_model_and_records_the_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = _Runner(_openai_cli_result)
    res = _live(monkeypatch, runner)
    first = _openai_cli_canary_candidates()[0]
    assert res["passed"] is True, res["gaps"]
    assert len(runner.calls) == 1
    call = runner.calls[0]
    assert call["model"] == first and call["effort"] == "low"
    assert call["json_schema"] == {
        "type": "object",
        "required": ["canary"],
        "properties": {"canary": {"type": "string", "enum": ["ok"]}},
        "additionalProperties": False,
    }
    assert cx.strict_schema_problems(call["json_schema"]) == []
    assert 0 < call["timeout_s"] <= canary.LIVE_OPENAI_CLI_CANARY_BUDGET_S
    receipt = res["live_canary"]
    assert receipt["executed"] is True and receipt["model_requested"] == first
    assert receipt["tool_items"] == 0 and receipt["files_written"] == 0
    assert receipt["input_tokens"] == 1674 and receipt["input_token_ceiling"] == cx.OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING
    assert receipt["thread_id"] == "thread-1" and receipt["duration_seconds"] == 4.2
    assert receipt["usage"]["output_tokens"] == 9
    # The served model is not reported by the OpenAI CLI: the gap is stated, never faked as a match.
    assert receipt["model_reported"] is None and receipt["served_model_verified"] is False
    assert "cannot be confirmed" in receipt["served_model_gap"]
    assert receipt["candidates_tried"] == [first] and receipt["quota_exhausted_candidates"] == []


def test_input_tokens_above_the_trim_ceiling_fail_the_canary(monkeypatch: pytest.MonkeyPatch) -> None:
    untrimmed = 15_600
    assert cx.OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING < untrimmed
    res = _live(monkeypatch, _Runner(lambda m: _openai_cli_result(m, input_tokens=untrimmed)))
    assert res["passed"] is False
    assert any("15600 input tokens" in g and "OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING" in g for g in res["gaps"])
    res = _live(monkeypatch, _Runner(lambda m: _openai_cli_result(m, input_tokens=None)))
    assert res["passed"] is False and any("no input token count" in g for g in res["gaps"])


def test_trim_ceiling_sits_between_the_trimmed_and_untrimmed_measurements() -> None:
    trimmed_measured, untrimmed_measured = 1_674, 15_600  # 12/18/2026, codex-cli 0.154.0
    assert trimmed_measured < cx.OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING < untrimmed_measured


def test_wrong_answer_or_missing_thread_id_fails_the_canary(monkeypatch: pytest.MonkeyPatch) -> None:
    res = _live(monkeypatch, _Runner(lambda m: _openai_cli_result(m, output={"canary": "no"})))
    assert res["passed"] is False and any("unexpected structured_output" in g for g in res["gaps"])
    res = _live(monkeypatch, _Runner(lambda m: _openai_cli_result(m, thread_id="")))
    assert res["passed"] is False and any("empty thread id" in g for g in res["gaps"])


def test_quota_error_moves_to_the_next_approved_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a second approved model listed, a quota error moves on (one model is approved today: see below)."""
    first = _openai_cli_canary_candidates()[0]
    second = "gpt-6.2-backup-for-test"  # ssot: exempt(HARDCODED_MODEL_LITERAL)
    monkeypatch.setattr(canary, "_openai_cli_canary_candidates", lambda: [first, second])
    runner = _Runner(cx.OpenAICliQuotaExhaustedError("OpenAI CLI exit=1: You've hit your usage limit"), _openai_cli_result)
    res = _live(monkeypatch, runner)
    assert res["passed"] is True, res["gaps"]
    assert [c["model"] for c in runner.calls] == [first, second]
    receipt = res["live_canary"]
    assert receipt["model_requested"] == second and receipt["candidates_tried"] == [first, second]
    assert len(receipt["quota_exhausted_candidates"]) == 1 and receipt["quota_exhausted_candidates"][0].startswith(first)


def test_quota_on_every_model_is_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    candidates = _openai_cli_canary_candidates()
    runner = _Runner(*[cx.OpenAICliQuotaExhaustedError("429 Too Many Requests") for _ in candidates])
    res = _live(monkeypatch, runner)
    assert res["passed"] is False and len(runner.calls) == len(candidates)
    assert any(f"quota-exhausted across all {len(candidates)} candidates" in g for g in res["gaps"])
    assert res["live_canary"]["executed"] is False


@pytest.mark.parametrize(
    ("error", "field"),
    [
        (cx.OpenAICliToolUseError("tool items in the OpenAI CLI stream despite every tool being off: ['command_execution:x']"), "tool_items"),
        (cx.OpenAICliStrayFileError("files appeared in the isolated working directory: ['.note']"), "files_written"),
        (cx.OpenAICliModelUnavailableError("model_not_in_accessible_catalog"), None),
        (cx.OpenAICliTimeoutError("codex exec timed out after 175s"), None),
    ],
)
def test_any_other_openai_cli_failure_fails_the_canary_without_trying_another_model(
    monkeypatch: pytest.MonkeyPatch, error: Exception, field: str | None
) -> None:
    runner = _Runner(error, _openai_cli_result)
    res = _live(monkeypatch, runner)
    assert res["passed"] is False and len(runner.calls) == 1
    assert any(type(error).__name__ in g for g in res["gaps"])
    if field is not None:
        assert res["live_canary"][field] == "1+"


def test_a_blocked_canary_call_is_never_reported_as_executed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a call the CLI never completed (backend unreachable) must not read as a live judge run."""
    error = cx.OpenAICliBackendUnreachableError(
        "OPENAI_CLI_BACKEND_UNREACHABLE: OpenAI CLI exit=1: workspace routing discovery failed"
    )
    runner = _Runner(error, _openai_cli_result)
    res = _live(monkeypatch, runner)
    assert res["passed"] is False and len(runner.calls) == 1
    assert res["live_canary"]["executed"] is False
    assert "OPENAI_CLI_BACKEND_UNREACHABLE" in res["live_canary"]["error"]
    assert any("OpenAICliBackendUnreachableError" in g for g in res["gaps"])


def test_sidecar_parks_on_an_offline_openai_cli_canary_but_not_on_a_trim_regression() -> None:
    from tools.run_sidecar import AGENT_SPECS, _classify_preflight_result

    spec = next(c for c in AGENT_SPECS["agents-live-canary-release-certification"].checks
                if c.classifier == "live_canary_release")
    ok = {"passed": True, "gaps": []}

    def classify(p3: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        pillars = {"pillar_1_vector_db_mcp_stdio": ok, "pillar_2_graph_explorer_and_portal": ok,
                   OPENAI_CLI_CANARY_PILLAR: p3, "pillar_4_sequential_release_gate": ok}
        row, parked, _ = _classify_preflight_result(
            spec, {"exit_code": 1, "status": "FAIL", "payload": {"pillars": pillars}}, exec_root=REPO_ROOT
        )
        return row, parked

    row, parked = classify({"passed": False, "openai_cli_ready": False, "openai_cli_reason": "OpenAI CLI not found",
                            "gaps": ["Live keyless OpenAI CLI not ready: OpenAI CLI not found"]})
    assert row["status"] == "PARKED" and parked[0]["reason"] == "OPENAI_CLI_OFFLINE_OR_UNAVAILABLE"
    row, parked = classify({"passed": False, "openai_cli_ready": True, "gaps": [
        "Live keyless OpenAI CLI canary used 15600 input tokens on m, above the 4000 ceiling"]})
    assert row["status"] == "FAIL" and parked == []


def test_mock_reachability_scanner_enforces_mr012_and_mr013_and_passes_live_repo(tmp_path: Path) -> None:
    # 1. Live repository passes with 0 violations
    code, violations = run_audit(REPO_ROOT, quiet=True)
    assert code == 0, violations
    assert violations == []

    # 2. Counterfactual MR012: Mock* class, mock brief constant, and canned fallback function in production
    planted_bridge = tmp_path / "outreach_engine" / "src" / "apps_lic" / "bad_bridge.py"
    planted_bridge.parent.mkdir(parents=True)
    planted_bridge.write_text(
        '_CANONICAL_MOCK_BRIEF = "fake"\n'
        "class MockAppsResearchBridge:\n"
        "    pass\n"
        "def _default_grounded_touches():\n"
        "    return []\n",
        encoding="utf-8",
    )
    mr12_hits = audit_production_file(planted_bridge, tmp_path)
    assert sum(1 for h in mr12_hits if "MR012" in h) == 3

    # 3. Counterfactual MR013: Echo MCP server stub under tools/mcp/
    planted_mcp = tmp_path / "tools" / "mcp" / "echo_stub_server.py"
    planted_mcp.parent.mkdir(parents=True)
    planted_mcp.write_text(
        "def handle_mcp_request(request):\n"
        "    if request.get('method') == 'tools/call':\n"
        "        return {'jsonrpc': '2.0', 'result': {'content': [{'type': 'text', 'text': 'ok'}]}}\n"
        "    return {}\n",
        encoding="utf-8",
    )
    mr13_hits = audit_production_file(planted_mcp, tmp_path)
    assert any("MR013" in h for h in mr13_hits), mr13_hits
