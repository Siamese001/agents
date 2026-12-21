"""Unified live execution policy and keyless readiness engine.

Central authority for live-execution posture: loads the shared ``common.env`` (never commercial
provider keys), rejects mock and stub modes, and verifies keyless readiness (the headless Codex CLI that
judges, selects and reviews, or explicit local servers). Commercial LLM providers are never resolved: any keyed provider fails
closed through ``infrastructure.sdks_mcps.drafting_model_ssot.block_commercial_llm``.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Iterable, Mapping, Sequence

try:
    from dotenv import dotenv_values
except ImportError:
    dotenv_values = None


class LiveExecutionError(RuntimeError):
    """Raised when production execution violates live execution requirements."""


# Imported after LiveExecutionError: importing the sdks_mcps package loads client_wrappers, which
# imports LiveExecutionError back from this module.
from infrastructure.sdks_mcps.drafting_model_ssot import (  # noqa: E402
    block_commercial_llm,
    is_commercial_llm_key,
)


KEYLESS_LOCAL_PROVIDERS = frozenset(
    {"litert", "local_litert", "local_openai", "local", "litertagentconfig", "localopenaiagentconfig"}
)


def _manual_parse_env_file(path: Path, override: bool = False) -> bool:
    """Fallback parser for the shared ``common.env`` when python-dotenv is absent."""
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
            if not k or is_commercial_llm_key(k):
                continue  # commercial provider keys are never loaded into the process
            v = v.strip().strip("'\"")
            if override or k not in os.environ:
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
    """Load one env file into ``os.environ``, skipping every commercial provider key name."""
    if dotenv_values is not None:
        try:
            values = dotenv_values(path)
        except (OSError, UnicodeDecodeError, ValueError):
            values = None
        if values is not None:
            for k, v in values.items():
                if not k or v is None or is_commercial_llm_key(k):
                    continue
                if override or k not in os.environ:
                    os.environ[k] = v
            return
    _manual_parse_env_file(path, override=override)


def load_agent_environment(repo_root: Path | None = None, override: bool = False) -> None:
    """Load the shared workstation env file (``common.env``), the only env file this repo reads.

    Repo-local ``.env`` / ``env_agents`` files are retired: every setting lives in
    ``~/.config/ai_env/common.env`` (else ``~/env/common.env``). The process env wins unless
    ``override``. ``repo_root`` is accepted for call-site compatibility and is not consulted.
    """
    del repo_root
    shared_path = resolve_shared_env_file()
    if shared_path is not None:
        _load_env_file(shared_path, override=override)


def api_key(provider: str, environ: Mapping[str, str] | None = None) -> str:
    """Return the keyless marker for local providers; fail closed for every commercial provider.

    No provider key is ever read: keyed providers (openai, anthropic, gemini, google, ...) raise
    ``CommercialLLMEgressBlocked`` (``FAIL_CLOSED_NO_COMMERCIAL_LLM``). ``environ`` is accepted for
    signature compatibility and is never consulted.
    """
    del environ
    p_norm = provider.lower().strip()
    if p_norm in KEYLESS_LOCAL_PROVIDERS:
        return "keyless-local"
    block_commercial_llm(f"api_key({provider!r})")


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
    """Ensure mock environment is clean and all requested providers have keyless live readiness.

    Supported: the keyless headless Codex CLI (``ide_cli``; the historical aliases ``agy`` and
    ``antigravity_ide`` name the same keyless judge readiness check) and explicit local servers. Any commercial
    provider fails closed with ``CommercialLLMEgressBlocked``. The Codex CLI comes from ``CODEX_CLI_BIN`` (the
    given environment, then the process environment); only a real process environment (``environ=None``) may
    fall back to the ChatGPT app's bundled CLI. ``PATH`` is never searched.

    Returns:
        Mapping of provider_name -> key_or_cli_fingerprint
    """
    reject_mock_environment(environ=environ)
    fingerprints: dict[str, str] = {}
    keyless_providers = KEYLESS_LOCAL_PROVIDERS
    ide_cli_providers = {"ide_cli", "agy", "antigravity_ide"}
    env = os.environ if environ is None else environ
    for p in sorted(set(providers)):
        p_norm = p.lower().strip()
        if p_norm in ide_cli_providers:
            from infrastructure.sdks_mcps.codex_cli_transport import (
                CODEX_CLI_ENV_VAR,
                CodexCliUnavailable,
                codex_cli_ready,
                resolve_codex_bin,
            )

            explicit_bin = str(env.get(CODEX_CLI_ENV_VAR) or "").strip() or None
            if explicit_bin is None and environ is not None and not str(os.environ.get(CODEX_CLI_ENV_VAR) or "").strip():
                raise LiveExecutionError(
                    f"IDE_CLI_UNAVAILABLE: {CODEX_CLI_ENV_VAR} is not set; the keyless judge transport needs the "
                    "headless Codex CLI path (the ChatGPT app's bundled CLI)"
                )
            ready, reason = codex_cli_ready(explicit_bin)
            if not ready:
                raise LiveExecutionError(f"IDE_CLI_UNAVAILABLE: {reason}")
            try:
                resolved = resolve_codex_bin(explicit_bin)
            except CodexCliUnavailable as exc:
                raise LiveExecutionError(f"IDE_CLI_UNAVAILABLE: {exc}") from exc
            fingerprints[p] = key_fingerprint(resolved)
            continue
        if allow_keyless_local and p_norm in keyless_providers:
            fingerprints[p] = "keyless-local"
            continue
        k = api_key(p, environ=environ)
        fingerprints[p] = key_fingerprint(k)
    return fingerprints
