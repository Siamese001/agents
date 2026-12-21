"""Dynamic bridge to centralized `core-governance` Judge v3 Engine, IDE Router, Blind Protocol, Jury & Studio."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import sys
import threading
from types import ModuleType

from infrastructure.config.core_governance_paths import core_governance_mcp_dir
from infrastructure.config.env_loader import get_env_optional_path

_DEFAULT_JUDGE_CALIBRATION_MCP_DIR = Path.home() / ".gemini" / "config" / "plugins" / "judge-calibration" / "mcp"
CORE_GOVERNANCE_MCP_DIR = core_governance_mcp_dir()
JUDGE_CALIBRATION_MCP_DIR = (
    get_env_optional_path("JUDGE_CALIBRATION_MCP_DIR") or _DEFAULT_JUDGE_CALIBRATION_MCP_DIR
).resolve()
CORE_GOVERNANCE_UI_HTML_PATH = CORE_GOVERNANCE_MCP_DIR / "ui" / "studio_app.html"


def get_core_governance_mcp_dir() -> Path:
    """``CORE_GOVERNANCE_MCP_DIR``, then ``CORE_GOVERNANCE_PLUGIN_ROOT``/mcp, then the installed plugin."""
    return core_governance_mcp_dir()


def get_judge_calibration_mcp_dir() -> Path:
    override = get_env_optional_path("JUDGE_CALIBRATION_MCP_DIR")
    return override.resolve() if override is not None else JUDGE_CALIBRATION_MCP_DIR


def get_judge_studio_ui_html_path() -> Path:
    """Resolve compiled `judge_studio_app.html` from `judge-calibration` (or `core-governance` fallback)."""
    explicit_core = (
        core_governance_mcp_dir()
        if get_env_optional_path("CORE_GOVERNANCE_MCP_DIR") or get_env_optional_path("CORE_GOVERNANCE_PLUGIN_ROOT")
        else None
    )
    explicit_judge = get_env_optional_path("JUDGE_CALIBRATION_MCP_DIR")
    if explicit_judge is not None:
        cand = explicit_judge.resolve() / "ui" / "judge_studio_app.html"
        if cand.is_file():
            return cand
    if explicit_core is not None:
        cand = explicit_core.resolve() / "ui" / "judge_studio_app.html"
        if cand.is_file():
            return cand
    primary = get_judge_calibration_mcp_dir() / "ui" / "judge_studio_app.html"
    if primary.is_file():
        return primary
    return get_core_governance_mcp_dir() / "ui" / "judge_studio_app.html"


# Every core-governance file this process imported, with the SHA-256 of the bytes it executed. The
# code lives outside the repo (``~/.gemini/...``) and is not pinned, so runs record what they ran.
_LOADED_CODE_SHA256: dict[str, dict[str, str]] = {}
_LOADED_CODE_LOCK = threading.Lock()


def _load_core_gov_module(module_name: str, filename: str) -> ModuleType:
    mcp_dir = get_core_governance_mcp_dir()
    target = mcp_dir / filename
    existing = sys.modules.get(module_name)
    if existing is not None:
        existing_file = getattr(existing, "__file__", None)
        if existing_file and Path(existing_file).resolve() == target.resolve():
            return existing
    if not target.is_file():
        raise FileNotFoundError(f"Centralized core-governance module missing at '{target}'.")
    code = target.read_bytes()
    spec = importlib.util.spec_from_file_location(module_name, target)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load spec for '{target}'.")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    with _LOADED_CODE_LOCK:
        _LOADED_CODE_SHA256[module_name] = {
            "path": str(target.resolve()),
            "sha256": hashlib.sha256(code).hexdigest(),
        }
    return mod


def _load_core_gov_siblings(module_names: tuple[str, ...]) -> None:
    """Load the sibling modules a central module imports by bare name, where this plugin has them.

    Older plugin releases lack some of them; the module that needs one then fails on its own import.
    """
    mcp_dir = get_core_governance_mcp_dir()
    for name in module_names:
        if (mcp_dir / f"{name}.py").is_file():
            _load_core_gov_module(name, f"{name}.py")


# The files the getters below load, so a run can record the judge code it will import even before
# the first judge call imports it.
_BRIDGE_FILES = (
    "atomic_concurrency.py",
    "judge_blind_protocol_v3.py",
    "judge_disjoint_jury_v3.py",
    "judge_ide_router_v3.py",
    "judge_v3_rigor_engine.py",
    "judge_v3_signing.py",
    "judge_visual_evidence_v3.py",
    "qrels_task_copy.py",
    "qrels_taxonomy_core.py",
    "qrels_taxonomy_registry.py",
    "session_contract.py",
)


def core_governance_code_version() -> dict[str, object]:
    """The core-governance code of this process: files imported so far and the bridge's own files.

    ``modules`` holds each imported module's file and byte hash; ``bridge_files`` the hash of each
    file the bridge loads (empty string when missing). ``version_sha256`` digests both, so a change
    to any of that code gives a different version.
    """
    mcp_dir = get_core_governance_mcp_dir()
    bridge_files = {
        name: (hashlib.sha256((mcp_dir / name).read_bytes()).hexdigest() if (mcp_dir / name).is_file() else "")
        for name in _BRIDGE_FILES
    }
    with _LOADED_CODE_LOCK:
        recorded = {name: dict(entry) for name, entry in _LOADED_CODE_SHA256.items()}
    # Modules another loader put in ``sys.modules`` from the plugin folders (``apps_eval``'s flywheel
    # bridge) are hashed from their file now.
    plugin_root = mcp_dir.parents[1]
    for name, module in list(sys.modules.items()):
        module_file = getattr(module, "__file__", None)
        if name in recorded or not module_file:
            continue
        path = Path(module_file).resolve()
        if path.is_file() and path.is_relative_to(plugin_root) and path.suffix == ".py":
            recorded[name] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    modules = dict(sorted(recorded.items()))
    material = "\n".join(
        [f"module:{name}:{entry['sha256']}" for name, entry in modules.items()]
        + [f"file:{name}:{digest}" for name, digest in bridge_files.items()]
    )
    return {
        "schema_version": "core_governance_code_version_v1",
        "mcp_dir": str(mcp_dir),
        "modules": modules,
        "bridge_files": bridge_files,
        "version_sha256": hashlib.sha256(material.encode("utf-8")).hexdigest(),
    }


def get_judge_v3_rigor_engine() -> ModuleType:
    return _load_core_gov_module("judge_v3_rigor_engine", "judge_v3_rigor_engine.py")


def get_judge_ide_router_v3() -> ModuleType:
    return _load_core_gov_module("judge_ide_router_v3", "judge_ide_router_v3.py")


def get_judge_blind_protocol_v3() -> ModuleType:
    # Central modules import their siblings by bare name, so each sibling is loaded first (this bridge
    # does not put the plugin folder on ``sys.path``).
    get_judge_v3_rigor_engine()
    get_judge_ide_router_v3()
    _load_core_gov_siblings(("judge_v3_signing", "judge_visual_evidence_v3"))
    return _load_core_gov_module("judge_blind_protocol_v3", "judge_blind_protocol_v3.py")


def get_judge_disjoint_jury_v3() -> ModuleType:
    get_judge_blind_protocol_v3()
    return _load_core_gov_module("judge_disjoint_jury_v3", "judge_disjoint_jury_v3.py")


def get_studio_session_contract() -> ModuleType:
    _load_core_gov_module("atomic_concurrency", "atomic_concurrency.py")
    _load_core_gov_module("qrels_taxonomy_registry", "qrels_taxonomy_registry.py")
    _load_core_gov_siblings(("qrels_taxonomy_core", "qrels_task_copy"))
    get_judge_v3_rigor_engine()
    return _load_core_gov_module("session_contract", "session_contract.py")


__all__ = [
    "CORE_GOVERNANCE_MCP_DIR",
    "CORE_GOVERNANCE_UI_HTML_PATH",
    "JUDGE_CALIBRATION_MCP_DIR",
    "core_governance_code_version",
    "get_core_governance_mcp_dir",
    "get_judge_blind_protocol_v3",
    "get_judge_calibration_mcp_dir",
    "get_judge_disjoint_jury_v3",
    "get_judge_ide_router_v3",
    "get_judge_studio_ui_html_path",
    "get_judge_v3_rigor_engine",
    "get_studio_session_contract",
]
