"""Unit tests for canonical shared `infrastructure.sdks_mcps.agy_cli_transport` and model registry extraction."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from infrastructure.sdks_mcps import agy_cli_transport as shared_t
from tools.hitl_governance import load_approved_provider_models


def _ok_stream(model: str = "gemini-4-argon-medium") -> str:
    evts = [
        {"event": "init", "init": {"model": model, "permission_mode": "request-review"}},
        {
            "event": "result",
            "result": {
                "conversation_id": "conv_shared_001",
                "status": "SUCCESS",
                "response": '{"ok": true}',
                "structured_output": {"ok": True},
                "duration_seconds": 0.4,
                "usage": {"total_tokens": 42},
            },
        },
    ]
    return "\n".join(json.dumps(e) for e in evts) + "\n"


def test_shared_transport_strips_keys_and_returns_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    for var in shared_t.KEY_ENV_VARS:
        monkeypatch.setenv(var, "secret-token")

    def fake_run(argv, **kw):
        captured["argv"] = argv
        captured["env"] = kw["env"]
        return subprocess.CompletedProcess(argv, 0, _ok_stream(), "")

    monkeypatch.setattr(shared_t.subprocess, "run", fake_run)
    monkeypatch.setattr(shared_t, "resolve_agy_bin", lambda b=None: "/fake/agy")

    res = shared_t.run_agy("grade candidate", model="gemini-4-argon-medium", json_schema={"type": "object"})
    assert res.status == "SUCCESS"
    assert res.conversation_id == "conv_shared_001"
    assert res.usage["total_tokens"] == 42
    assert not (set(shared_t.KEY_ENV_VARS) & set(captured["env"]))  # type: ignore[arg-type]


def test_shared_transport_quota_cooldown_lifecycle() -> None:
    shared_t.clear_agy_quota_cooldowns()
    assert not shared_t.is_agy_model_quota_cooled_down("gemini-3.8-flash-medium")
    wait_s = shared_t.mark_agy_model_quota_exhausted("gemini-3.8-flash-medium", "429 resets in 2m", ttl_s=60.0)
    assert wait_s == 60.0
    assert shared_t.is_agy_model_quota_cooled_down("gemini-3.8-flash-medium")
    shared_t.clear_agy_quota_cooldowns()
    assert not shared_t.is_agy_model_quota_cooled_down("gemini-3.8-flash-medium")


def test_load_approved_provider_models_includes_ide_cli_pins() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    approved = load_approved_provider_models(repo_root)
    for expected in (
        "gemini-4-argon-high",
        "gemini-4-argon-medium",
        "gemini-3.8-flash-medium",
        "gemini-4-neon-medium",
        "gpt-oss-120b-medium",
    ):
        assert expected in approved, f"Missing IDE CLI model pin {expected!r} in load_approved_provider_models"


# --- Signed-in account pool: every call checks all accounts and uses one with allowance left ---------
# Each installed agy build keeps its own sign-in, so an account is identified by its binary.


def _usage_json(gemini_remaining: float, reset: str = "2099-01-01T00:00:00Z") -> str:
    return json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "remaining_fraction": gemini_remaining, "reset_time": reset},
                                {"id": "gemini-5h", "disabled": gemini_remaining <= 0, "remaining_fraction": 0.9},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [{"id": "3p-weekly", "remaining_fraction": 0.97, "reset_time": reset}],
                        },
                    ]
                },
            },
        }
    )


def _fake_builds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, names: list[str]) -> list[str]:
    """Install executable fake agy builds; the first is the primary (AGY_CLI_BIN), the rest are extras."""
    shared_t.clear_agy_account_state()
    shared_t.clear_agy_quota_cooldowns()
    paths = []
    for name in names:
        p = tmp_path / name / "agy"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\n", encoding="utf-8")
        p.chmod(0o755)
        paths.append(str(p))
    monkeypatch.setenv(shared_t.AGY_ACCOUNT_BINS_ENV_VAR, ":".join(paths[1:]))
    monkeypatch.setattr(shared_t, "resolve_agy_bin", lambda b=None: paths[0])
    monkeypatch.setattr(shared_t, "_ready_cached", lambda path: "")
    return paths


def test_discover_agy_accounts_lists_each_installed_build_once_primary_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    primary, other = _fake_builds(monkeypatch, tmp_path, ["app", "updater"])
    monkeypatch.setenv(shared_t.AGY_ACCOUNT_BINS_ENV_VAR, ":".join([other, primary, str(tmp_path / "missing" / "agy")]))
    accounts = shared_t.discover_agy_accounts(primary)
    assert [a.binary for a in accounts] == [primary, other]
    monkeypatch.setenv(shared_t.AGY_ACCOUNT_BINS_ENV_VAR, "")
    assert [a.binary for a in shared_t.discover_agy_accounts(primary)] == [primary]


def test_parse_agy_usage_reports_the_binding_limit_per_group() -> None:
    usage = shared_t.parse_agy_usage(_usage_json(0.0, "2026-12-15T15:12:05Z"))
    assert usage["gemini"]["remaining"] == 0.0
    assert usage["gemini"]["reset_at"] == pytest.approx(1797347525.0)
    assert usage["3p"]["remaining"] == pytest.approx(0.97)
    assert shared_t.parse_agy_usage("not json") == {}
    assert shared_t.agy_quota_group("claude-sonnet-5-5-medium") == "3p"
    assert shared_t.agy_quota_group("gemini-4-carbon-high") == "gemini"


def test_run_agy_checks_all_accounts_and_skips_one_out_of_quota(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app, updater = _fake_builds(monkeypatch, tmp_path, ["app", "updater"])
    usage = {app: _usage_json(0.0, "2099-01-01T00:00:00Z"), updater: _usage_json(0.77, "2099-02-01T00:00:00Z")}
    prompts: list[str] = []

    def fake_run(argv, **kw):
        if "usage" in argv:
            return subprocess.CompletedProcess(argv, 0, usage[argv[0]], "")
        prompts.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, _ok_stream("gemini-4-carbon-high"), "")

    monkeypatch.setattr(shared_t.subprocess, "run", fake_run)
    res = shared_t.run_agy("grade", model="gemini-4-carbon-high")
    assert prompts == [updater]
    assert res.account_label == updater


def test_run_agy_moves_to_the_next_account_on_a_quota_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app, updater = _fake_builds(monkeypatch, tmp_path, ["app", "updater"])
    usage = {app: _usage_json(0.9, "2099-01-01T00:00:00Z"), updater: _usage_json(0.4, "2099-02-01T00:00:00Z")}
    prompts: list[str] = []

    def fake_run(argv, **kw):
        if "usage" in argv:
            return subprocess.CompletedProcess(argv, 0, usage[argv[0]], "")
        prompts.append(argv[0])
        if argv[0] == app:
            return subprocess.CompletedProcess(
                argv, 3, "", "ERROR: RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 24h1m6s."
            )
        return subprocess.CompletedProcess(argv, 0, _ok_stream("gemini-4-carbon-high"), "")

    monkeypatch.setattr(shared_t.subprocess, "run", fake_run)
    res = shared_t.run_agy("grade", model="gemini-4-carbon-high")
    assert prompts == [app, updater]
    assert res.account_label == updater
    # The exhausted account is skipped for the Gemini group only, and the model itself is not cooled down.
    assert not shared_t.is_agy_model_quota_cooled_down("gemini-4-carbon-high")
    assert [a.binary for a in shared_t.agy_accounts_for_model("gemini-4-neon-medium", binary=app)] == [updater]
    assert [a.binary for a in shared_t.agy_accounts_for_model("claude-sonnet-5-5", binary=app)] == [app, updater]


def test_run_agy_reports_quota_without_calling_when_every_account_is_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, updater = _fake_builds(monkeypatch, tmp_path, ["app", "updater"])
    usage = {app: _usage_json(0.0, "2099-01-01T00:00:00Z"), updater: _usage_json(0.0, "2099-02-01T00:00:00Z")}
    prompts: list[str] = []

    def fake_run(argv, **kw):
        if "usage" in argv:
            return subprocess.CompletedProcess(argv, 0, usage[argv[0]], "")
        prompts.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, _ok_stream("gemini-4-carbon-high"), "")

    monkeypatch.setattr(shared_t.subprocess, "run", fake_run)
    with pytest.raises(shared_t.AgyQuotaExhaustedError, match="every signed-in agy account"):
        shared_t.run_agy("grade", model="gemini-4-carbon-high")
    assert prompts == []


def test_two_builds_on_the_same_account_count_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app, updater = _fake_builds(monkeypatch, tmp_path, ["app", "updater"])
    same = _usage_json(0.5, "2099-01-01T00:00:00Z")

    def fake_run(argv, **kw):
        return subprocess.CompletedProcess(argv, 0, same, "")

    monkeypatch.setattr(shared_t.subprocess, "run", fake_run)
    assert [a.binary for a in shared_t.agy_accounts_for_model("gemini-4-carbon-high", binary=app)] == [app]


def test_run_agy_with_one_build_keeps_the_primary_sign_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (app,) = _fake_builds(monkeypatch, tmp_path, ["app"])
    calls: list[list[str]] = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, _ok_stream("gemini-4-carbon-high"), "")

    monkeypatch.setattr(shared_t.subprocess, "run", fake_run)
    res = shared_t.run_agy("grade", model="gemini-4-carbon-high")
    assert len(calls) == 1 and calls[0][0] == app and "usage" not in calls[0]
    assert res.account_label == app
