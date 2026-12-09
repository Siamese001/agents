"""Auto-synced standalone diff-scoped evaluation shield fallback (all 4 shield primitives)."""
from __future__ import annotations
CORE_GOVERNANCE_BUNDLE_SHA256 = "9e28ef175c3e0f41d9f9d173a2ef13980cb029df2b10411c4abe4dcebfa81e66"
from evals._standalone_flywheel_core import SHIELD_SLA_SECONDS

from collections.abc import Callable, Mapping, Sequence
import gc
import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
from typing import Any
import unittest.mock as _umock

_SHIELD_MCP_DIR: Path = Path(__file__).resolve().parent
_ALLOWED_MOCK_ENV_VALUES: frozenset[str] = frozenset({"", "0", "false", "no"})

def compute_eval_flywheel_bundle_sha256(mcp_dir: Path | None = None) -> str:
    """Compute deterministic SHA-256 across all sorted `eval-flywheel/mcp/*.py` modules."""
    base = Path(mcp_dir).resolve() if mcp_dir is not None else _SHIELD_MCP_DIR
    digest = hashlib.sha256()
    for py_path in sorted(base.glob("*.py"), key=lambda p: p.name):
        if py_path.is_file():
            digest.update(py_path.name.encode("utf-8") + b"\0" + py_path.read_bytes() + b"\0")
    return digest.hexdigest()

EVAL_FLYWHEEL_BUNDLE_SHA256: str = compute_eval_flywheel_bundle_sha256()

def _is_mock_object(obj: Any) -> bool:
    if isinstance(obj, _umock.Base):
        return True
    return type(obj).__module__.startswith("unittest.mock")

def verify_unmocked_runtime_environment(
    protected_prefixes: Sequence[str] = (),
    *,
    forbid_mock_env: bool = True,
) -> None:
    if forbid_mock_env and str(os.environ.get("MOCK_ENV") or "").strip().lower() not in _ALLOWED_MOCK_ENV_VALUES:
        raise RuntimeError("MOCK_ENV must be unset or in {'', '0', 'false', 'no'} during unmocked eval shield execution.")
    active_patches = list(getattr(_umock._patch, "_active_patches", []))
    started_patches = [
        p for p in gc.get_referrers(_umock._patch)
        if isinstance(p, _umock._patch) and getattr(p, "is_started", False)
    ]
    if active_patches or started_patches:
        raise RuntimeError(
            f"Unmocked shield invariant violated: {max(len(active_patches), len(started_patches))} active mock patch(es) detected."
        )
    if not protected_prefixes:
        return
    for mod_name, mod_obj in list(sys.modules.items()):
        if mod_obj is None or not any(mod_name.startswith(pref) for pref in protected_prefixes):
            continue
        if _is_mock_object(mod_obj) or not isinstance(mod_obj, types.ModuleType):
            raise RuntimeError(f"Fake or mocked module detected in sys.modules: {mod_name} ({type(mod_obj).__name__})")
        mod_file = getattr(mod_obj, "__file__", None)
        if not isinstance(mod_file, str) or not mod_file.strip() or not Path(mod_file).is_file():
            raise RuntimeError(f"Protected module '{mod_name}' lacks an existing on-disk __file__ ({mod_file!r}).")
        for attr_name, attr_val in list(vars(mod_obj).items()):
            if attr_name.startswith("__"):
                continue
            if _is_mock_object(attr_val):
                raise RuntimeError(f"Mocked attribute '{mod_name}.{attr_name}' detected in protected module __dict__.")
            if inspect.isfunction(attr_val):
                fn_mod = str(getattr(attr_val, "__module__", "") or "")
                co_file = Path(attr_val.__code__.co_filename).name
                if (
                    fn_mod.startswith(("test_", "tests.", "conftest"))
                    or co_file.startswith("test_")
                    or co_file == "conftest.py"
                    or "<lambda>" in attr_val.__name__
                ):
                    raise RuntimeError(
                        f"MonkeyPatch/test stub detected on '{mod_name}.{attr_name}' (from {fn_mod}:{co_file})."
                    )

def _normalize_shield_path(raw_path: str, repo_root: Path | None = None) -> str:
    s = str(raw_path or "").strip().replace("\\", "/")
    if not s:
        return ""
    if repo_root is not None and Path(s).is_absolute():
        try:
            s = Path(s).resolve().relative_to(Path(repo_root).resolve()).as_posix()
        except ValueError:
            s = Path(s).as_posix().lstrip("/")
    while s.startswith("./"):
        s = s[2:]
    return s

def expand_reverse_python_importers(
    repo_root: Path, changed_paths: Sequence[str], *, search_prefixes: Sequence[str] = (), max_callers: int = 40, hops: int = 2,
) -> list[str]:
    root = Path(repo_root).resolve()
    expanded = [_normalize_shield_path(p, root) for p in changed_paths if _normalize_shield_path(p, root)]
    if not expanded or not (root / ".git").exists():
        return expanded
    base_count = len(expanded)
    seen = set(expanded)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_OPTIONAL_LOCKS": "0"}
    frontier, hub_sentinel = list(expanded), "__HUB_EXCEEDED__"

    def _mark_hub() -> None:
        if hub_sentinel not in seen:
            seen.add(hub_sentinel)
            expanded.append(hub_sentinel)

    for _ in range(max(1, int(hops))):
        targets = [
            p for p in frontier
            if p.endswith(".py")
            and not Path(p).stem.startswith("test_")
            and (Path(p).name in ("__init__.py", "__main__.py") or not Path(p).stem.startswith("__"))
        ]
        if not targets:
            break
        next_frontier: list[str] = []
        for rel in targets:
            rel_mod = rel[4:] if rel.startswith("src/") else rel
            is_init = rel_mod.endswith("/__init__.py") or rel_mod == "__init__.py"
            is_main = rel_mod.endswith("/__main__.py") or rel_mod == "__main__.py"
            if is_init:
                mod = rel_mod[: -len("/__init__.py")].replace("/", ".") if rel_mod.endswith("/__init__.py") else ""
            elif is_main:
                mod = rel_mod[: -len("/__main__.py")].replace("/", ".") if rel_mod.endswith("/__main__.py") else "__main__"
            else:
                mod = rel_mod[:-3].replace("/", ".")
            if not mod or mod == "__init__":
                continue
            stem = Path(rel_mod).parent.name if (is_init or is_main) else Path(rel_mod).stem
            mod_esc, parent_parts = mod.replace(".", r"\."), mod.rsplit(".", 1)
            branches = [f"from[[:space:]]+{mod_esc}([[:space:]]|\\.)", f"import[[:space:]]+([A-Za-z0-9_.,[:space:]]*[^A-Za-z0-9_])?{mod_esc}([^A-Za-z0-9_]|$)"]
            if len(parent_parts) == 2 and stem:
                par_esc = parent_parts[0].replace(".", r"\.")
                branches.append(f"from[[:space:]]+{par_esc}[[:space:]]+import[[:space:]]+([^#]*[^A-Za-z0-9_])?{stem}([^A-Za-z0-9_]|$)")
            if not is_init and stem:
                branches.extend([f"from[[:space:]]+\\.+{stem}([[:space:]]|\\.)", f"from[[:space:]]+\\.+[[:space:]]+import[[:space:]]+([^#]*[^A-Za-z0-9_])?{stem}([^A-Za-z0-9_]|$)"])
            cmd = ["git", "-C", str(root), "grep", "-l", "-E", f"(^|[[:space:]])({'|'.join(branches)})", "--", *(list(search_prefixes) if search_prefixes else ["*.py"])]
            try:
                proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=5.0, check=False)
            except (OSError, subprocess.SubprocessError):
                _mark_hub()
                return expanded
            if proc.returncode not in (0, 1):
                _mark_hub()
                return expanded
            matched = [
                cand_norm
                for raw in proc.stdout.splitlines()
                if (cand_norm := _normalize_shield_path(raw, root)).endswith(".py") and not cand_norm.startswith("tests/")
            ]
            if len(matched) > int(max_callers):
                _mark_hub()
                continue
            for cand in matched:
                if cand not in seen:
                    seen.add(cand)
                    expanded.append(cand)
                    next_frontier.append(cand)
                    if sum(1 for x in expanded if x != hub_sentinel) - base_count >= int(max_callers) * 2:
                        _mark_hub()
                        return expanded
        frontier = next_frontier
        if not frontier:
            break
    return expanded

def select_affected_shield_domains(
    changed_paths: Sequence[str], domain_watch_prefixes: Mapping[str, Sequence[str]], *,
    trigger_all_prefixes: Sequence[str] = (), run_all: bool = False,
    repo_root: Path | None = None, search_prefixes: Sequence[str] = (), max_callers: int = 40,
) -> list[str]:
    all_domains = list(domain_watch_prefixes.keys())
    if not all_domains:
        raise ValueError("SHIELD_ZERO_DOMAINS_CONFIGURED: domain_watch_prefixes cannot be empty.")
    if run_all or not changed_paths:
        return all_domains
    norm = [_normalize_shield_path(p, repo_root) for p in changed_paths if _normalize_shield_path(p, repo_root)]
    cand_forms = list(dict.fromkeys([*norm, *(p[4:] for p in norm if p.startswith("src/"))]))
    norm_triggers = tuple(_normalize_shield_path(tp) for tp in trigger_all_prefixes if _normalize_shield_path(tp))
    if norm_triggers and any(p.startswith(norm_triggers) for p in cand_forms):
        return all_domains
    if repo_root is not None:
        norm = expand_reverse_python_importers(
            repo_root, norm, search_prefixes=search_prefixes, max_callers=max_callers
        )
        if "__HUB_EXCEEDED__" in norm:
            return all_domains
        cand_forms = list(dict.fromkeys([*norm, *(p[4:] for p in norm if p.startswith("src/"))]))
    selected: list[str] = []
    for dom, prefixes in domain_watch_prefixes.items():
        pref_tuple = tuple(_normalize_shield_path(pr) for pr in prefixes if _normalize_shield_path(pr))
        stripped_prefs = tuple(pr[4:] if pr.startswith("src/") else pr for pr in pref_tuple)
        eff_prefs = tuple(dict.fromkeys([*pref_tuple, *stripped_prefs]))
        if eff_prefs and any(p.startswith(eff_prefs) or p in eff_prefs for p in cand_forms):
            selected.append(dom)
    return selected if selected else all_domains

def _empty_shield_result(inject_fault_domain: str | None, sla_seconds: float, **extra: Any) -> dict[str, Any]:
    return {
        "status": "FAIL", "passed": False, "eval_flywheel_bundle_sha256": compute_eval_flywheel_bundle_sha256(),
        "elapsed_seconds": 0.0, "sla_seconds": float(sla_seconds), "domains_executed": [], "case_count": 0,
        "injected_fault_domain": inject_fault_domain, "failures": ["ZERO_DOMAINS_SELECTED"], "domain_results": {}, **extra,
    }

def _score_domain_result(dom: str, res: dict[str, Any], d_elapsed: float, fault: bool, sla_seconds: float, failures: list[str]) -> None:
    res["elapsed_seconds"] = d_elapsed
    if fault:
        fault_obs = bool(res.get("fault_observed", not bool(res.get("passed"))))
        res["fault_observed"] = fault_obs
        if bool(res.get("passed")) or not fault_obs:
            res["passed"] = False
            failures.append(f"{dom}:FAULT_INJECTION_NOT_OBSERVED")
        else:
            failures.append(f"{dom}:{res.get('failure_reason') or 'INJECTED_FAULT_OBSERVED'}")
    else:
        if d_elapsed > float(sla_seconds):
            res["sla_breached"] = True
            failures.append(f"{dom}:SLA_EXCEEDED({d_elapsed:.2f}s>{sla_seconds:.1f}s)")
        elif not bool(res.get("passed")):
            failures.append(f"{dom}:{res.get('failure_reason') or 'FAILED'}")

def execute_shield_domains(
    selected_domains: Sequence[str], domain_runners: Mapping[str, Callable[[Path, bool], Mapping[str, Any]]], *,
    inject_fault_domain: str | None = None, sla_seconds: float = SHIELD_SLA_SECONDS, protected_prefixes: Sequence[str] = (),
) -> dict[str, Any]:
    verify_unmocked_runtime_environment(protected_prefixes, forbid_mock_env=True)
    if inject_fault_domain and inject_fault_domain not in domain_runners:
        raise ValueError(f"Unknown --inject-fault domain: {inject_fault_domain}")
    domains_to_run = list(dict.fromkeys(selected_domains))
    if inject_fault_domain and inject_fault_domain not in domains_to_run:
        domains_to_run.append(inject_fault_domain)
    if not domains_to_run:
        return _empty_shield_result(inject_fault_domain, sla_seconds)

    t0 = time.monotonic()
    domain_results: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    total_cases = 0
    for dom in domains_to_run:
        runner = domain_runners[dom]
        fault = inject_fault_domain == dom
        env_before = dict(os.environ)
        d_start = time.monotonic()
        try:
            verify_unmocked_runtime_environment(protected_prefixes, forbid_mock_env=True)
            with tempfile.TemporaryDirectory(prefix=f"shield_{dom}_") as tmp_dir:
                res = dict(runner(Path(tmp_dir), fault))
            verify_unmocked_runtime_environment(protected_prefixes, forbid_mock_env=True)
            if dict(os.environ) != env_before:
                os.environ.clear()
                os.environ.update(env_before)
                raise RuntimeError(f"Domain '{dom}' mutated os.environ during shield execution.")
        except Exception:
            os.environ.clear()
            os.environ.update(env_before)
            raise
        _score_domain_result(dom, res, round(time.monotonic() - d_start, 4), fault, sla_seconds, failures)
        total_cases += int(res.get("case_count") or 1)
        domain_results[dom] = res

    total_elapsed = round(time.monotonic() - t0, 4)
    if total_elapsed > float(sla_seconds):
        failures.append(f"TOTAL_SLA_EXCEEDED({total_elapsed:.2f}s>{sla_seconds:.1f}s)")
    return {
        "status": "PASS" if not failures else "FAIL", "passed": len(failures) == 0,
        "eval_flywheel_bundle_sha256": compute_eval_flywheel_bundle_sha256(),
        "elapsed_seconds": total_elapsed, "sla_seconds": float(sla_seconds),
        "domains_executed": domains_to_run, "case_count": total_cases,
        "injected_fault_domain": inject_fault_domain, "failures": failures, "domain_results": domain_results,
    }

def execute_shield_domains_subprocess(
    selected_domains: Sequence[str], shield_script: Path | str, *,
    python_exe: str | None = None, cwd: Path | str | None = None, extra_args: Sequence[str] = (),
    inject_fault_domain: str | None = None, sla_seconds: float = SHIELD_SLA_SECONDS, protected_prefixes: Sequence[str] = (),
) -> dict[str, Any]:
    """Run each selected shield domain in its own clean child process so C-extension/env state never leaks."""
    verify_unmocked_runtime_environment(protected_prefixes, forbid_mock_env=True)
    domains_to_run = list(dict.fromkeys(selected_domains))
    if inject_fault_domain and inject_fault_domain not in domains_to_run:
        domains_to_run.append(inject_fault_domain)
    if not domains_to_run:
        return _empty_shield_result(inject_fault_domain, sla_seconds, subprocess_isolated=True)

    script_p = Path(shield_script).resolve()
    py = str(python_exe or sys.executable)
    child_env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "PYTHONDONTWRITEBYTECODE": "1"}
    t0, domain_results, failures, total_cases = time.monotonic(), {}, [], 0
    child_timeout = max(5.0, float(sla_seconds) + 15.0)
    for dom in domains_to_run:
        fault = inject_fault_domain == dom
        cmd = [py, str(script_p), "--single-domain", dom, *extra_args, *(["--inject-fault", dom] if fault else [])]
        d_start = time.monotonic()
        try:
            proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=child_env, capture_output=True, text=True, timeout=child_timeout, check=False)
        except subprocess.TimeoutExpired:
            d_el = round(time.monotonic() - d_start, 4)
            domain_results[dom] = {"passed": False, "case_count": 1, "elapsed_seconds": d_el, "failure_reason": f"SUBPROCESS_TIMEOUT(>{child_timeout:.1f}s)"}
            failures.append(f"{dom}:SUBPROCESS_TIMEOUT(>{child_timeout:.1f}s)")
            total_cases += 1
            continue
        d_el = round(time.monotonic() - d_start, 4)
        parsed: dict[str, Any] = {}
        if proc.stdout.strip():
            try:
                parsed = json.loads(proc.stdout)
            except json.JSONDecodeError:
                parsed = {}
        d_map = parsed.get("domain_results") if isinstance(parsed, dict) else None
        if not isinstance(d_map, Mapping) or dom not in d_map or not isinstance(d_map[dom], Mapping):
            err_tail = " | ".join((proc.stderr.strip() or proc.stdout.strip() or f"rc={proc.returncode}").splitlines()[-2:])[:240]
            domain_results[dom] = {"passed": False, "case_count": 1, "elapsed_seconds": d_el, "failure_reason": f"SUBPROCESS_ERROR(rc={proc.returncode}):{err_tail}"}
            failures.append(f"{dom}:SUBPROCESS_ERROR(rc={proc.returncode}):{err_tail}")
            total_cases += 1
            continue
        res = dict(d_map[dom])
        _score_domain_result(dom, res, d_el, fault, sla_seconds, failures)
        total_cases += int(res.get("case_count") or 1)
        domain_results[dom] = res

    total_elapsed = round(time.monotonic() - t0, 4)
    if total_elapsed > float(sla_seconds):
        failures.append(f"TOTAL_SLA_EXCEEDED({total_elapsed:.2f}s>{sla_seconds:.1f}s)")
    return {
        "status": "PASS" if not failures else "FAIL", "passed": len(failures) == 0,
        "subprocess_isolated": True, "eval_flywheel_bundle_sha256": compute_eval_flywheel_bundle_sha256(),
        "elapsed_seconds": total_elapsed, "sla_seconds": float(sla_seconds),
        "domains_executed": domains_to_run, "case_count": total_cases,
        "injected_fault_domain": inject_fault_domain, "failures": failures, "domain_results": domain_results,
    }
