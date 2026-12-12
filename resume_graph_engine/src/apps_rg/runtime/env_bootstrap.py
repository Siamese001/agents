"""Canonical apps_rg environment bootstrap.

Loads the ``.env`` SSOT into the current Python process before any provider
readiness or credential preflight reads ``os.environ``.

Worktree resilience (multi-worktree SSOT)
-----------------------------------------
``git worktree add`` only materializes *tracked* files, and ``.env`` is
gitignored — so a fresh worktree has no repo-root ``.env`` and every provider
call fails closed on missing credentials. To make one SSOT serve every
worktree, ``.env`` is resolved in this order (first existing file wins):

1. ``$APPS_RG_DOTENV`` — explicit operator override (a single absolute path).
2. ``<repo_root>/.env`` — back-compat / intentional per-worktree override.
3. ``~/env/.env`` — canonical relocated SSOT outside any repo (survives
   worktree reaps, re-clones, and the primary checkout moving). Deliberately
   app-neutral: one credentials file serves every worktree and branch.

``override=False`` preserves already-exported shell credentials in all cases.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Mapping, Sequence

from apps_rg.runtime.runtime_proof_layout import find_repo_root

#: Env var naming an explicit ``.env`` SSOT path (highest precedence).
APPS_RG_DOTENV_ENV_VAR = "APPS_RG_DOTENV"


def canonical_home_dotenv() -> Path:
    """Repo-independent SSOT default: ~/.config/ai_env/common.env or ~/env/common.env."""
    central = Path.home() / ".config" / "ai_env" / "common.env"
    if central.is_file():
        return central
    fallback = Path.home() / "env" / "common.env"
    if fallback.is_file():
        return fallback
    return Path.home() / "env" / ".env"


@dataclass(frozen=True)
class AppsRgEnvBootstrapResult:
    repo_root: str
    dotenv_path: str
    dotenv_path_existed: bool
    dotenv_loaded: bool
    #: Which candidate supplied the file: ``env_override`` | ``repo_root`` | ``home_ssot`` | ``none``.
    dotenv_source: str = "none"


def _candidate_dotenv_paths(root: Path) -> list[tuple[str, Path]]:
    from apps_rg.runtime.worktree_path_resolution import trusted_checkout_roots

    candidates: list[tuple[str, Path]] = []
    override = os.environ.get(APPS_RG_DOTENV_ENV_VAR, "").strip()
    if override:
        candidates.append(("env_override", Path(override).expanduser()))
    candidates.append(("repo_root", root / ".env"))
    candidates.append(("repo_root_agents", root / "env_agents"))
    root_resolved = root.resolve()
    for troot in trusted_checkout_roots(root):
        if troot != root_resolved:
            candidates.append(("shared_checkout_dotenv", troot / ".env"))
            candidates.append(("shared_checkout_agents", troot / "env_agents"))
    # Also check parent directory if in a worktree or subpackage
    candidates.append(("parent_agents", root.parent / "env_agents"))
    candidates.append(("home_ssot", canonical_home_dotenv()))
    return candidates


def _manual_load_env(path: Path, override: bool = False) -> bool:
    """Fallback parser for .env / env_agents files when python-dotenv is not present."""
    if not path.is_file():
        return False
    try:
        content = path.read_text(encoding="utf-8")
        loaded_any = False
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip("'\"")
            if k and (override or k not in os.environ):
                os.environ[k] = v
                loaded_any = True
        return loaded_any
    except (OSError, UnicodeDecodeError, ValueError):
        return False


_BOOTSTRAPPED_STATE: dict[str, AppsRgEnvBootstrapResult] = {}


def bootstrap_apps_rg_env(
    *,
    repo_root: Path | None = None,
    override: bool = False,
) -> AppsRgEnvBootstrapResult:
    """Load the ``.env`` / ``env_agents`` SSOT for process-env provider checks.

    Resolution order: ``$APPS_RG_DOTENV`` → ``<repo_root>/.env`` → ``<repo_root>/env_agents`` →
    shared ``~/.config/ai_env/common.env`` (else ``~/env/common.env``, else ``~/env/.env``).
    Every later file loads with ``override=False``, so the shared file only fills missing keys.
    ``override=False`` preserves already-exported shell credentials, matching the
    historical CLI behavior while making that behavior available outside
    ``python -m apps_rg``.
    """
    root = (repo_root or find_repo_root()).resolve()
    cache_key = f"{root}:{override}"
    if not override and cache_key in _BOOTSTRAPPED_STATE:
        return _BOOTSTRAPPED_STATE[cache_key]

    chosen_path = root / ".env"
    source = "none"
    loaded = False
    existed = False
    repo_candidates_done = False
    for src, candidate in _candidate_dotenv_paths(root):
        if not candidate.is_file():
            continue
        # After an explicit override (or override=True) only the shared home SSOT still
        # loads, as a no-override fallback for keys none of the earlier files set.
        if repo_candidates_done and src != "home_ssot":
            continue
        try:
            from dotenv import load_dotenv
        except ImportError:
            cand_loaded = _manual_load_env(candidate, override=(override if not existed else False))
            cand_source = f"{src}:manual_fallback" if cand_loaded else f"{src}:dotenv_import_unavailable"
        else:
            cand_loaded = bool(load_dotenv(dotenv_path=candidate, override=(override if not existed else False)))
            if not cand_loaded:
                cand_loaded = _manual_load_env(candidate, override=(override if not existed else False))
            cand_source = src
        if not existed:
            chosen_path = candidate
            source = cand_source
            existed = True
            loaded = cand_loaded
        elif cand_loaded:
            loaded = True
        if src == "env_override" or override:
            repo_candidates_done = True

    ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
    if not ca_bundle:
        corp_ca = Path.home() / ".config" / "ssl" / "corporate_ca_bundle.pem"
        if corp_ca.is_file():
            ca_bundle = str(corp_ca)
    if ca_bundle and os.path.isfile(ca_bundle):
        os.environ.setdefault("SSL_CERT_FILE", ca_bundle)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_bundle)
        os.environ.setdefault("CURL_CA_BUNDLE", ca_bundle)

    result = AppsRgEnvBootstrapResult(
        repo_root=str(root),
        dotenv_path=str(chosen_path),
        dotenv_path_existed=existed,
        dotenv_loaded=loaded,
        dotenv_source=source,
    )
    _BOOTSTRAPPED_STATE[cache_key] = result
    return result


_PLACEHOLDER_SUBSTRINGS = frozenset(
    {"placeholder", "dummy", "replace_me", "sk-local-dev-key", "none", "null", "test_key"}
)


def assert_live_credentials_present(
    providers: Sequence[str] = ("ide_cli",),
    environ: Mapping[str, str] | None = None,
) -> None:
    """Validate live readiness: keyless ``ide_cli`` (headless agy) or, legacy only, real API keys.

    ``ide_cli`` / ``agy`` / ``antigravity_ide`` never read a provider key; they require the headless
    Antigravity CLI. Legacy key providers are kept for callers outside apps_rg routing.
    """
    env = os.environ if environ is None else environ
    # Ensure bootstrap is executed first
    if env is os.environ:
        bootstrap_apps_rg_env()

    ide_cli_aliases = {"ide_cli", "agy", "antigravity_ide"}
    ide_requested = [p for p in providers if p.lower().strip() in ide_cli_aliases]
    if ide_requested:
        from apps_rg.runtime.providers.ide_cli_generation import (
            ide_cli_generation_unavailable_reason,
        )

        reason = ide_cli_generation_unavailable_reason(None if env is os.environ else env)
        if reason:
            raise ValueError(
                "LIVE_EXECUTION_IDE_CLI_UNAVAILABLE: the headless Antigravity CLI (agy) is required for "
                f"keyless live execution: {reason}. Run `python -m apps_rg doctor`."
            )
    providers = [p for p in providers if p.lower().strip() not in ide_cli_aliases]

    provider_keys = {
        "openai": ("OPENAI_API_KEY",),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
        "google": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    }

    missing_or_invalid: list[str] = []
    for p in providers:
        p_norm = p.lower().strip()
        candidate_keys = provider_keys.get(p_norm, (f"{p_norm.upper()}_API_KEY",))
        val = None
        used_key = ""
        for ck in candidate_keys:
            candidate_val = env.get(ck, "").strip()
            if candidate_val:
                val = candidate_val
                used_key = ck
                break
        if not val:
            missing_or_invalid.append(f"{p_norm} (checked {', '.join(candidate_keys)}: missing or empty)")
            continue
        val_lower = val.lower()
        if any(sub in val_lower for sub in _PLACEHOLDER_SUBSTRINGS):
            missing_or_invalid.append(f"{p_norm} ({used_key} contains an invalid placeholder value)")

    if missing_or_invalid:
        raise ValueError(
            "LIVE_EXECUTION_CREDENTIAL_ERROR: Real API credentials required for live execution; "
            + "; ".join(missing_or_invalid)
            + ". Ensure env_agents or .env is populated with authorized keys."
        )


def bootstrap_process_env_if_needed(environ: object) -> AppsRgEnvBootstrapResult | None:
    """Bootstrap only for the real process env, not injected test mappings."""
    if environ is os.environ:
        return bootstrap_apps_rg_env()
    return None


@contextmanager
def temporary_env_override(updates: Mapping[str, str | None]) -> Iterator[None]:
    """Context manager to temporarily override environment variables and cleanly restore original state."""
    saved: dict[str, str | None] = {k: os.environ.get(k) for k in updates}
    try:
        for k, v in updates.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def apply_route_signing_posture(repo_root: Path | str | None = None) -> str | None:
    """Evaluate route signing posture after environment bootstrap.

    If APPS_RG_ROUTE_HMAC_SECRET is missing but APPS_RG_ROUTE_SIGNING_POSTURE == "ephemeral_dev",
    load or generate a persistent local development HMAC secret/key_id so multi-process
    workflows (`run`, `patch-run`, `eval`, `agents e2e`) share consistent route-signing
    verification material across CLI invocations.
    Returns the applied posture name, or None.
    """
    if not os.environ.get("APPS_RG_ROUTE_HMAC_SECRET"):
        if os.environ.get("APPS_RG_ROUTE_SIGNING_POSTURE") == "ephemeral_dev":
            import contextlib
            import json
            import secrets
            import tempfile
            from apps_rg.runtime.worktree_path_resolution import _git_common_checkout_root_str

            resolved_repo = (Path(repo_root) if repo_root else find_repo_root()).resolve()
            search_base = resolved_repo.parent if resolved_repo.name == "resume_graph_engine" else resolved_repo
            common_root_str = _git_common_checkout_root_str(str(search_base))
            canonical_root = Path(common_root_str).resolve() if common_root_str else search_base
            wt_local = search_base / ".local"
            base_local = (
                Path(os.environ["AGY_LOCAL_STATE_DIR"]).resolve()
                if os.environ.get("AGY_LOCAL_STATE_DIR")
                else (wt_local if wt_local.is_dir() and not wt_local.is_symlink() else canonical_root / ".local")
            )
            key_file = base_local / "governance" / "ephemeral_dev_route_hmac.json"
            lock_file = base_local / "governance" / ".ephemeral_dev_route_hmac.lock"
            loaded_secret = ""
            loaded_key_id = ""
            try:
                key_file.parent.mkdir(parents=True, exist_ok=True)
                try:
                    from tools.atomic_concurrency import exclusive_sentinel_lock

                    key_lock = exclusive_sentinel_lock(lock_file, timeout_sec=86_400.0)
                except ImportError:  # installed without the repo tools: the os.replace below stays atomic
                    key_lock = contextlib.nullcontext()
                with key_lock:
                    if key_file.is_file():
                        try:
                            raw = json.loads(key_file.read_text(encoding="utf-8"))
                            if isinstance(raw, dict):
                                loaded_secret = str(raw.get("secret") or "").strip()
                                loaded_key_id = str(raw.get("key_id") or "").strip()
                        except (OSError, ValueError, TypeError):
                            loaded_secret = ""
                            loaded_key_id = ""
                    secret = loaded_secret or secrets.token_hex(32)
                    key_id = loaded_key_id or f"session-key-{secrets.token_hex(8)}"
                    if not key_file.is_file() or secret != loaded_secret or key_id != loaded_key_id:
                        payload = (
                            json.dumps(
                                {
                                    "schema_version": "apps_rg.ephemeral_dev_route_hmac.v1",
                                    "key_id": key_id,
                                    "secret": secret,
                                },
                                indent=2,
                            )
                            + "\n"
                        )
                        fd, tmp_p = tempfile.mkstemp(prefix=".hmac_", suffix=".tmp", dir=str(key_file.parent))
                        try:
                            with os.fdopen(fd, "w", encoding="utf-8") as tfh:
                                tfh.write(payload)
                            os.chmod(tmp_p, 0o600)
                            os.replace(tmp_p, key_file)
                        except Exception:
                            if os.path.exists(tmp_p):
                                os.unlink(tmp_p)
                            raise
            except OSError:
                secret = loaded_secret or secrets.token_hex(32)
                key_id = loaded_key_id or f"session-key-{secrets.token_hex(8)}"
            os.environ["APPS_RG_ROUTE_HMAC_SECRET"] = secret
            if not os.environ.get("APPS_RG_ROUTE_HMAC_KEY_ID"):
                os.environ["APPS_RG_ROUTE_HMAC_KEY_ID"] = key_id
            os.environ["APPS_RG_ROUTE_SIGNING_POSTURE_APPLIED"] = "ephemeral_dev"
            return "ephemeral_dev"
    return None


def ensure_career_thesis_plan_env(plan_path: str) -> None:
    """Set APPS_RG_CAREER_THESIS_PLAN_PATH if non-empty and not already set."""
    if plan_path and not os.environ.get("APPS_RG_CAREER_THESIS_PLAN_PATH"):
        os.environ["APPS_RG_CAREER_THESIS_PLAN_PATH"] = str(plan_path)


def get_route_hmac_env() -> tuple[str, str]:
    """Retrieve normalized route HMAC secret and key ID tuple."""
    return (
        str(os.environ.get("APPS_RG_ROUTE_HMAC_SECRET") or "").strip(),
        str(os.environ.get("APPS_RG_ROUTE_HMAC_KEY_ID") or "").strip(),
    )


def is_pytest_or_test_harness_env() -> bool:
    """Check if current execution is under pytest or test harness."""
    return bool(os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("APPS_RG_TEST_HARNESS") == "1")


def get_env_str(name: str, default: str = "") -> str:
    """Return environment variable value as string, or default when unset."""
    val = os.environ.get(name)
    return val if val is not None else default


def get_env_bool(name: str, default: bool = False) -> bool:
    """Return boolean environment variable value using canonical truthy tokens."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def set_env_default(name: str, default: str) -> str:
    """Set environment variable default when unset and return the active value."""
    return os.environ.setdefault(name, default)


def snapshot_process_env() -> dict[str, str]:
    """Return a snapshot copy of the current process environment dictionary."""
    return dict(os.environ)


__all__ = [
    "APPS_RG_DOTENV_ENV_VAR",
    "AppsRgEnvBootstrapResult",
    "apply_route_signing_posture",
    "assert_live_credentials_present",
    "bootstrap_apps_rg_env",
    "bootstrap_process_env_if_needed",
    "canonical_home_dotenv",
    "ensure_career_thesis_plan_env",
    "get_env_bool",
    "get_env_str",
    "get_route_hmac_env",
    "is_pytest_or_test_harness_env",
    "set_env_default",
    "snapshot_process_env",
    "temporary_env_override",
]
