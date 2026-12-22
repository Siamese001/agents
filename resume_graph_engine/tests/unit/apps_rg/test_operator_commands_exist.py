"""Commands the runtime tells the operator to run must exist."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "apps_rg"
_CLI_ACTIONS = set(re.findall(r'add_parser\(\s*"([\w-]+)"', (SRC / "__main__.py").read_text(encoding="utf-8")))


def test_commands_named_in_runtime_messages_exist() -> None:
    assert "run" in _CLI_ACTIONS
    missing = []
    for path in sorted((SRC / "runtime").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for action in re.findall(r"\(python -m apps_rg ([\w-]+)", text):
            if action not in _CLI_ACTIONS:
                missing.append(f"{path.name}: apps_rg {action}")
        for module in re.findall(r"\(python -m (apps_rg(?:\.\w+)+)", text):
            if importlib.util.find_spec(module) is None:
                missing.append(f"{path.name}: {module}")
    assert not missing
