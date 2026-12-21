#!/usr/bin/env python3
"""Agents Graph Explorer quality, WCAG contrast, and cross-repo firewall gate adapter."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import ModuleType
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from infrastructure.config.core_governance_paths import core_governance_mcp_dir  # noqa: E402

from tools.bounded_execution import describe_host_load, host_load_snapshot
from tools.interactive_graph_export_core.dataset_builder import (
    build_agents_explorer_dataset,
    render_explorer_html,
    render_portal_shell_html,
    resolve_default_graph_db_path,
)

_PLUGIN_FILE = (
    core_governance_mcp_dir() / "graph_explorer_quality_gate.py"
)
# Both backends run the node VM behavioural probe with a fixed `subprocess.run(..., timeout=30)` that callers cannot
# set (core-governance mcp/graph_explorer_quality_gate.py:299; the standalone copy is synced from it). Measured on
# 12/18 with the 841-node explorer: ~30 s of CPU before the template bound `Math` in script scope, ~7 s after.
BACKEND_VM_PROBE_TIMEOUT_S = 30
INV_BEHAVIOR = "INV-GRAPH-HOP-FORCE-MONOTONICITY"


def load_graph_gate_backend(*, force_standalone: bool | None = None) -> ModuleType:
    """Resolve core-governance graph_explorer_quality_gate unless standalone fallback is active."""
    use_standalone = (
        force_standalone
        if force_standalone is not None
        else (os.environ.get("CORE_GOVERNANCE_FORCE_STANDALONE") == "1")
    )
    if not use_standalone and _PLUGIN_FILE.is_file():
        mod_name = "_core_governance_graph_explorer_quality_gate"
        spec = importlib.util.spec_from_file_location(mod_name, _PLUGIN_FILE)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            return mod
    from tools import _standalone_graph_quality_gate

    return _standalone_graph_quality_gate


def _vm_probe_timeout_result(
    backend: ModuleType,
    exc: subprocess.TimeoutExpired,
    *,
    html_text: str,
    portal_html_text: str,
    extra_payload_texts: Sequence[str],
    elapsed_s: float,
) -> dict[str, Any]:
    """A VM probe that outlived the backend's fixed cap is a failed gate, reported as a timeout with host load.

    The firewall and contrast checks ran before the probe, but the exception discarded their findings, so they are
    re-run without the VM (well under a second) and kept: a timeout never hides a real violation.
    """
    static = backend.run_graph_explorer_quality_gate(
        html_text,
        profile="port_8081",
        portal_html_text=portal_html_text,
        extra_payload_texts=extra_payload_texts,
        run_vm=False,
    )
    load = host_load_snapshot()
    cap_s = float(exc.timeout or BACKEND_VM_PROBE_TIMEOUT_S)
    message = (
        f"{INV_BEHAVIOR}: node VM behavioural probe timed out after {cap_s:.0f}s (the backend's fixed cap) while the "
        f"gate had run {elapsed_s:.1f}s; host {describe_host_load(load)}. The hop and force checks did not complete."
    )
    violations = [*static.get("violations", []), message]
    return {
        **static,
        "passed": False,
        "violation_count": len(violations),
        "violations": violations,
        "vm_metrics": {},
        "timed_out": True,
        "failure_kind": "timeout",
        "timeout": {"step": "node_vm_probe", "cap_s": cap_s, "gate_elapsed_s": round(elapsed_s, 3), "host_load": load},
    }


def run_agents_graph_quality_gate(
    html_text: str,
    *,
    portal_html_text: str = "",
    extra_payload_texts: Sequence[str] = (),
    run_vm: bool = True,
    force_standalone: bool | None = None,
) -> dict[str, Any]:
    """Run centralized port_8081 behavioral, contrast, and cross-repo firewall verification."""
    backend = load_graph_gate_backend(force_standalone=force_standalone)
    started = time.monotonic()
    try:
        res: dict[str, Any] = backend.run_graph_explorer_quality_gate(
            html_text,
            profile="port_8081",
            portal_html_text=portal_html_text,
            extra_payload_texts=extra_payload_texts,
            run_vm=run_vm,
        )
        res.setdefault("timed_out", False)
    except subprocess.TimeoutExpired as exc:
        res = _vm_probe_timeout_result(
            backend,
            exc,
            html_text=html_text,
            portal_html_text=portal_html_text,
            extra_payload_texts=extra_payload_texts,
            elapsed_s=time.monotonic() - started,
        )
    res["duration_s"] = round(time.monotonic() - started, 3)
    res["backend_source"] = getattr(backend, "__file__", "unknown")
    return res


def resolve_explorer_html_path(repo_root: Path = ROOT) -> Path:
    """This checkout's exported explorer bundle (`artifacts/` is git-ignored, so a fresh worktree has none)."""
    return repo_root / "artifacts" / "explorer" / "interactive_knowledge_graph.html"


def verify_agents_explorer_artifacts(
    html_path: Path | None = None,
    *,
    force_standalone: bool | None = None,
) -> dict[str, Any]:
    """Validate standalone HTML, live portal shell HTML, and bootstrap dataset JSON.

    Without `--html` the gate checks this checkout's export, or renders this checkout's template when there is none.
    It never falls back to the primary checkout's export: that file is whatever main produced when someone last
    exported, so a branch would be judged (and timed) on code it does not contain.
    """
    data = build_agents_explorer_dataset(resolve_default_graph_db_path(ROOT))
    target_html = Path(html_path).resolve() if html_path is not None else resolve_explorer_html_path(ROOT)
    html_text = (
        target_html.read_text(encoding="utf-8")
        if target_html.is_file()
        else render_explorer_html(data, default_mode="graph")
    )
    portal_html = render_portal_shell_html(data, default_mode="graph")
    bootstrap_json = json.dumps(data, ensure_ascii=False)
    return run_agents_graph_quality_gate(
        html_text,
        portal_html_text=portal_html,
        extra_payload_texts=(bootstrap_json,),
        run_vm=True,
        force_standalone=force_standalone,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Agents port 8081 Graph Explorer quality and firewall gate.")
    parser.add_argument("--html", type=Path, default=None, help="Optional explicit explorer HTML bundle path.")
    parser.add_argument("--standalone", action="store_true", help="Force standalone CI fallback module.")
    args = parser.parse_args(argv)
    result = verify_agents_explorer_artifacts(
        args.html,
        force_standalone=True if args.standalone else None,
    )
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
