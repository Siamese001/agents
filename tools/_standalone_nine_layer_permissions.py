"""Auto-synced standalone Nine-Layer permission and lockfile auditor fallback."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "96fe5600e879f539e68e50a27ce2b85a6455b004db6d5033275a126b74d3ecbb"

VALID_LOCKFILE_STRATEGIES: frozenset[str] = frozenset({"external_venv", "uv_requires_dist", "pip_compile_in_to_lock"})
_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

def _extract_pyproject_deps(pyproject_text: str) -> list[str]:
    in_deps = False
    deps: list[str] = []
    for raw in pyproject_text.splitlines():
        s = raw.strip()
        if s.startswith("dependencies") and "[" in s:
            in_deps = True
            if "]" in s:
                inner = s[s.find("[") + 1 : s.rfind("]")]
                for tok in inner.split(","):
                    m = _DEP_NAME_RE.match(tok.strip().strip("\"'"))
                    if m:
                        deps.append(m.group(1).lower().replace("_", "-"))
                in_deps = False
            continue
        if in_deps:
            if "]" in s:
                in_deps = False
                continue
            m = _DEP_NAME_RE.match(s.strip(",\"' "))
            if m:
                deps.append(m.group(1).lower().replace("_", "-"))
    return sorted(set(deps))

def audit_lockfile_parity(
    repo_root: Path,
    manifest: Mapping[str, Any],
    *,
    blobs: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Enforce manifest-driven `lockfile_strategy` (`external_venv`, `uv_requires_dist`, `pip_compile_in_to_lock`)."""
    root = Path(repo_root).resolve()
    strategy = str(manifest.get("lockfile_strategy") or "external_venv").strip()
    if strategy not in VALID_LOCKFILE_STRATEGIES:
        return [{"layer": "layer_6_permissions_lockfile", "severity": "CRITICAL", "message": f"Invalid lockfile_strategy '{strategy}'."}]
    findings: list[dict[str, Any]] = []
    if strategy == "external_venv":
        return findings
    if strategy == "uv_requires_dist":
        py_p = root / "pyproject.toml"
        uv_p = root / "uv.lock"
        if not py_p.is_file() or not uv_p.is_file():
            findings.append({"layer": "layer_6_permissions_lockfile", "severity": "CRITICAL", "message": "uv_requires_dist strategy requires both pyproject.toml and uv.lock."})
            return findings
        req_deps = _extract_pyproject_deps(py_p.read_text(encoding="utf-8"))
        uv_txt = uv_p.read_text(encoding="utf-8", errors="ignore").lower()
        for dep in req_deps:
            if f'name = "{dep}"' not in uv_txt and f'name = "{dep.replace("-", "_")}"' not in uv_txt:
                findings.append({"layer": "layer_6_permissions_lockfile", "severity": "CRITICAL", "message": f"Dependency '{dep}' in pyproject.toml missing from uv.lock."})
    elif strategy == "pip_compile_in_to_lock":
        pairs: Sequence[Sequence[str]] = manifest.get("pip_compile_pairs") or ()
        for pair in pairs:
            if len(pair) != 2:
                continue
            in_p, lock_p = root / pair[0], root / pair[1]
            if not in_p.is_file() or not lock_p.is_file():
                findings.append({"layer": "layer_6_permissions_lockfile", "severity": "CRITICAL", "message": f"Missing pip-compile pair: {pair[0]} -> {pair[1]}."})
    return findings

def audit_permission_and_parameter_drift(
    repo_root: Path,
    manifest: Mapping[str, Any],
    *,
    policy_params: Mapping[str, Any] | None = None,
    host_grants: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Verify zero parameter/permission drift across policy, host grants, and lane manifests."""
    findings: list[dict[str, Any]] = []
    banned_grants = set(manifest.get("banned_access_grants") or ())
    for grant in host_grants or ():
        if grant in banned_grants:
            findings.append({"layer": "layer_6_permissions_lockfile", "severity": "CRITICAL", "message": f"Dead or banned access grant present: '{grant}'."})

    expected_params = manifest.get("expected_parameters")
    if isinstance(expected_params, Mapping) and isinstance(policy_params, Mapping):
        for k, expected_v in expected_params.items():
            if k in policy_params and policy_params[k] != expected_v:
                findings.append({"layer": "layer_6_permissions_lockfile", "severity": "CRITICAL", "message": f"Parameter drift on '{k}': actual={policy_params[k]} != expected={expected_v}."})

    findings.extend(audit_lockfile_parity(repo_root, manifest))
    return findings

def load_manifest_or_fail(manifest_path: Path) -> dict[str, Any]:
    p = Path(manifest_path)
    if not p.is_file():
        raise FileNotFoundError(f"Missing nine-layer governance manifest: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Nine-layer governance manifest must be a JSON object.")
    return data
