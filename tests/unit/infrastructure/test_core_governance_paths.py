"""The one resolver every loader uses to find the central core-governance plugin."""
from __future__ import annotations

from pathlib import Path

import pytest

from infrastructure.config import core_governance_paths as cgp


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORE_GOVERNANCE_MCP_DIR", raising=False)
    monkeypatch.delenv("CORE_GOVERNANCE_PLUGIN_ROOT", raising=False)


def test_default_is_the_installed_plugin() -> None:
    assert cgp.core_governance_plugin_root() == cgp.DEFAULT_CORE_GOVERNANCE_PLUGIN_ROOT
    assert cgp.core_governance_mcp_dir() == cgp.DEFAULT_CORE_GOVERNANCE_PLUGIN_ROOT / "mcp"


def test_plugin_root_moves_both(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CORE_GOVERNANCE_PLUGIN_ROOT", str(tmp_path))
    assert cgp.core_governance_plugin_root() == tmp_path.resolve()
    assert cgp.core_governance_mcp_dir() == tmp_path.resolve() / "mcp"


def test_explicit_mcp_dir_wins_over_plugin_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    other = tmp_path / "other" / "mcp"
    monkeypatch.setenv("CORE_GOVERNANCE_PLUGIN_ROOT", str(tmp_path))
    monkeypatch.setenv("CORE_GOVERNANCE_MCP_DIR", str(other))
    assert cgp.core_governance_mcp_dir() == other.resolve()
    assert cgp.core_governance_plugin_root() == tmp_path.resolve()


def test_mcp_dir_alone_sets_the_root_to_its_parent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CORE_GOVERNANCE_MCP_DIR", str(tmp_path / "mcp"))
    assert cgp.core_governance_plugin_root() == tmp_path.resolve()


def test_blank_values_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORE_GOVERNANCE_PLUGIN_ROOT", "  ")
    monkeypatch.setenv("CORE_GOVERNANCE_MCP_DIR", "")
    assert cgp.core_governance_mcp_dir() == cgp.DEFAULT_CORE_GOVERNANCE_PLUGIN_ROOT / "mcp"


def test_judge_bridge_follows_plugin_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from apps_eval.graders.judge import _core_governance_bridge as bridge

    monkeypatch.setenv("CORE_GOVERNANCE_PLUGIN_ROOT", str(tmp_path))
    assert bridge.get_core_governance_mcp_dir() == tmp_path.resolve() / "mcp"
