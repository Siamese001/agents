"""The two outreach checks labelled deterministic never call a live model, whatever transport the machine is set to.

Drafting is usually offline inside pytest, which hid the defect: outside pytest both checks built the outreach
engine without offline mode and drafted with the signed-in CLI. These tests turn the pytest detection off, set the
judge to its live transport, and replace every model call with a function that records the attempt and raises.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from apps_lic.judges import ide_cli_judge
from apps_lic.pipeline import orchestrator as orchestrator_module
from apps_lic.runtime.providers import host_cli_drafting
from infrastructure.sdks_mcps import host_cli_drafting_transport, openai_cli_transport
from ops_scripts.run_e2e_authoritative_smoke import _verify_outreach_rigor_parity
from tools.verify_release_gate import run_outreach_rigor_parity_gate

REPO_ROOT = Path(__file__).resolve().parents[2]


class LiveCallAttempted(AssertionError):
    """A check that must be offline tried to reach a live model."""


def _run_smoke_check(tmp_path: Path) -> list[str]:
    try:
        report = _verify_outreach_rigor_parity(REPO_ROOT, tmp_path)
    except LiveCallAttempted as exc:
        return [str(exc)]
    assert report["mode"] == "DETERMINISTIC_HERMETIC_SMOKE"
    assert report["live_judge_scores_executed"] is False
    assert len(report["verified_exports"]) == 12
    return [] if report["status"] == "PASSED" else [str(report)]


def _run_release_gate_check(_tmp_path: Path) -> list[str]:
    result = run_outreach_rigor_parity_gate(REPO_ROOT)
    assert (result.status == "PASSED") is (result.violations == [])
    return result.violations


CHECKS = [
    pytest.param(_run_smoke_check, id="authoritative_smoke"),
    pytest.param(_run_release_gate_check, id="release_gate"),
]


@pytest.fixture
def live_attempts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make this process look like a normal run on a machine with live drafting and judging; record every attempt."""
    attempts: list[str] = []

    def _trap(name: str) -> Callable[..., Any]:
        def _raise(*_args: Any, **_kwargs: Any) -> Any:
            attempts.append(name)
            raise LiveCallAttempted(f"live {name} call attempted")

        return _raise

    monkeypatch.delenv(host_cli_drafting.DRAFTING_TRANSPORT_ENV, raising=False)
    monkeypatch.setattr(host_cli_drafting, "_in_pytest", lambda _env: False)
    monkeypatch.setenv(ide_cli_judge.LIC_JUDGE_TRANSPORT_ENV, "ide_cli")
    monkeypatch.setattr(host_cli_drafting.HostCliOutreachDrafter, "draft_touch", _trap("drafting"))
    monkeypatch.setattr(ide_cli_judge, "_run_with_failover", _trap("judging"))
    # Any other caller (research included) has to build a command line right before it starts a model CLI.
    monkeypatch.setattr(host_cli_drafting_transport, "build_claude_argv", _trap("drafting CLI"))
    monkeypatch.setattr(openai_cli_transport, "build_openai_cli_argv", _trap("judge CLI"))
    assert host_cli_drafting.resolve_lic_drafting_transport() == host_cli_drafting.CLI_DRAFTING_TRANSPORT
    assert ide_cli_judge.resolve_lic_judge_transport() == "ide_cli"
    return attempts


@pytest.mark.parametrize("run_check", CHECKS)
def test_the_check_passes_without_a_live_call(
    run_check: Callable[[Path], list[str]], live_attempts: list[str], tmp_path: Path
) -> None:
    assert run_check(tmp_path) == []
    assert live_attempts == []


@pytest.mark.parametrize("run_check", CHECKS)
def test_the_trap_catches_a_check_that_drops_offline_mode(
    run_check: Callable[[Path], list[str]], live_attempts: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: with offline mode ignored, the same check reaches the drafter and is reported as failed."""
    real = orchestrator_module.OutreachOrchestrator
    monkeypatch.setattr(orchestrator_module, "OutreachOrchestrator", lambda **_ignored: real())

    problems = run_check(tmp_path)

    assert live_attempts and live_attempts[0] == "drafting"
    assert any("live drafting call attempted" in problem for problem in problems)
