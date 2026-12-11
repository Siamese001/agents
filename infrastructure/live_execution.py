"""Unified live execution policy and credential enforcement engine.

Central authority for ensuring real API credentials (from env_agents / .env)
are loaded and enforced for live execution, strictly rejecting placeholders,
mock modes, and local dummy endpoints.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Iterable, Mapping, Sequence

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None


class LiveExecutionError(RuntimeError):
    """Raised when production execution violates live execution requirements."""


PLACEHOLDER_VALUES = frozenset({
    "",
    "dummy",
    "fake",
    "test",
    "test-key",
    "test_key",
    "local",
    "sk-local-dev-key",
    "changeme",
    "replace_me",
    "placeholder",
    "none",
    "null",
    "your-api-key",
    "<your_api_key>",
})


def _manual_parse_env_file(path: Path, override: bool = False) -> bool:
    """Fallback parser for .env / env_agents files when python-dotenv is absent."""
    if not path.is_file():
        return False
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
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


#: Shared workstation secrets file (one copy of GITHUB_TOKEN / HF_TOKEN for every repo).
#: Kept as module constants for parity with DIE ``config/credentials.py``; resolution is
#: re-derived from ``Path.home()`` at call time so a changed ``HOME`` is honored.
CENTRAL_SSOT_FILE = Path.home() / ".config" / "ai_env" / "common.env"
FALLBACK_SSOT_FILE = Path.home() / "env" / "common.env"


def resolve_shared_env_file() -> Path | None:
    """Return the shared workstation env file (``~/.config/ai_env/common.env``, else ``~/env/common.env``)."""
    home = Path.home()
    for candidate in (home / ".config" / "ai_env" / "common.env", home / "env" / "common.env"):
        if candidate.is_file():
            return candidate
    return None


def _load_env_file(path: Path, override: bool) -> None:
    if load_dotenv is not None:
        try:
            load_dotenv(path, override=override)
            return
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    _manual_parse_env_file(path, override=override)


def load_agent_environment(repo_root: Path | None = None, override: bool = False) -> None:
    """Load repo-specific ``env_agents`` / ``.env``, then the shared workstation file as fallback.

    Precedence (highest first): process env (unless ``override``), repo ``env_agents`` / ``.env``,
    then the shared ``common.env``. The shared file always loads with ``override=False`` so it only
    fills keys nobody else set.
    """
    # 1. Load repo-specific env_agents (including primary repo root when inside a linked worktree)
    from infrastructure.config.env_loader import get_main_repo_root

    root = (repo_root or Path.cwd()).resolve()
    candidate_dirs = [root]
    main_root = get_main_repo_root(root)
    if main_root not in candidate_dirs:
        candidate_dirs.append(main_root)
    cur = root
    while cur != cur.parent:
        cur = cur.parent
        if cur not in candidate_dirs:
            candidate_dirs.append(cur)
        if (cur / ".git").is_dir() or (cur / "env_agents").is_file():
            break

    candidate_files = []
    for d in candidate_dirs:
        candidate_files.append(d / "env_agents")
        candidate_files.append(d / ".env")

    for candidate in candidate_files:
        if candidate.is_file():
            _load_env_file(candidate, override=override)
            break

    # 2. Shared workstation SSOT last, never overriding repo or process values.
    shared_path = resolve_shared_env_file()
    if shared_path is not None:
        _load_env_file(shared_path, override=False)


def _clean_key(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned.lower() in PLACEHOLDER_VALUES or any(p in cleaned.lower() for p in ("placeholder", "sk-local-dev-key")):
        return None
    return cleaned


def api_key(provider: str, environ: Mapping[str, str] | None = None) -> str:
    p_norm = provider.lower().strip()
    if p_norm in {"litert", "local_litert", "local_openai", "local", "litertagentconfig", "localopenaiagentconfig"}:
        return "keyless-local"
    env = os.environ if environ is None else environ
    if p_norm not in {"anthropic", "google", "gemini", "openai"} and env is os.environ and not env.get("OPENAI_API_KEY") and not env.get("ANTHROPIC_API_KEY"):
        load_agent_environment()
        env = os.environ
    aliases = {
        "openai": ("OPENAI_API_KEY",),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "google": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    }
    try:
        names = aliases[p_norm]
    except KeyError:
        names = (f"{p_norm.upper()}_API_KEY",)

    for name in names:
        val = _clean_key(env.get(name))
        if val:
            return val

    raise LiveExecutionError(
        f"LIVE_CREDENTIAL_ERROR: Missing live API key for provider '{provider}'. Expected non-placeholder value in {names}."
    )


def key_fingerprint(key: str) -> str:
    """Compute a safe audit digest for receipts and telemetry without leaking the key."""
    if not key:
        return "none"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def reject_mock_environment(environ: Mapping[str, str] | None = None) -> None:
    """Verify that environment does not carry flags that force mock or stub behavior."""
    env = os.environ if environ is None else environ

    prohibited = {
        "APPS_RG_L2_FORCE_STUB": {"1", "true", "yes", "on"},
        "APPS_RG_ALLOW_SINGLE_PATH_SELECTOR_BYPASS": {"1", "true", "yes", "on"},
        "APPS_RG_MOCK_JUDGES": {"1", "true", "yes", "on"},
    }

    for var_name, forbidden_values in prohibited.items():
        val = (env.get(var_name) or "").strip().lower()
        if val in forbidden_values:
            raise LiveExecutionError(
                f"PROHIBITED_MOCK_ENV: {var_name}={val!r} is forbidden during live production execution."
            )

    provider_mode = (env.get("APPS_RG_L2_PROVIDER_MODE") or "").strip().lower()
    if provider_mode in {"stub_only", "stub", "off", "0", "false", "no"}:
        raise LiveExecutionError(
            f"PROHIBITED_MOCK_ENV: APPS_RG_L2_PROVIDER_MODE={provider_mode!r} requests non-live execution."
        )


def require_live_pipeline(
    providers: Iterable[str],
    environ: Mapping[str, str] | None = None,
    *,
    allow_keyless_local: bool = True,
) -> dict[str, str]:
    """Ensure mock environment is clean and all requested providers have live readiness (keyless IDE CLI or explicit keys).

    Returns:
        Mapping of provider_name -> key_or_cli_fingerprint
    """
    reject_mock_environment(environ=environ)
    fingerprints: dict[str, str] = {}
    keyless_providers = {"litert", "local_litert", "local_openai", "local", "litertagentconfig", "localopenaiagentconfig"}
    ide_cli_providers = {"ide_cli", "agy", "antigravity_ide"}
    env = os.environ if environ is None else environ
    for p in sorted(set(providers)):
        p_norm = p.lower().strip()
        if p_norm in ide_cli_providers:
            from infrastructure.sdks_mcps.agy_cli_transport import (
                AGY_CLI_ENV_VAR,
                ide_cli_ready,
                resolve_agy_bin,
            )

            explicit_bin = str(env.get(AGY_CLI_ENV_VAR) or "").strip() or None
            allow_bundle = environ is None
            ready, reason = ide_cli_ready(
                agy_bin=explicit_bin,
                allow_default_app_bundle=allow_bundle,
            )
            if not ready:
                raise LiveExecutionError(f"IDE_CLI_UNAVAILABLE: {reason}")
            resolved = resolve_agy_bin(
                explicit_bin,
                allow_default_app_bundle=allow_bundle,
            )
            fingerprints[p] = key_fingerprint(resolved)
            continue
        if allow_keyless_local and p_norm in keyless_providers:
            fingerprints[p] = "keyless-local"
            continue
        k = api_key(p, environ=environ)
        fingerprints[p] = key_fingerprint(k)
    return fingerprints
