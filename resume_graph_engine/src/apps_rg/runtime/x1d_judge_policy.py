"""apps_rg-local X1D judge preflight and proof policy (no apps_rg imports).

Aligns CI proof configuration with ``REQUIRED_JUDGE_PROVIDER_KEYS`` in section judge policy and with
the ``run_llm_judges`` transport check in ``executive_summary_x1d`` (keyless OpenAI CLI session marker; no
provider key is named or read, and no silent substitution of providers).

Generation drafts with approved Claude models on the headless Claude CLI; proof X1D judges run only on
the keyless headless OpenAI CLI (Slot 1 and Slot 2 from ``openai_cli_judge_pairing``, two independent calls) and are
never Claude (the writer's family) or Google models.
"""

from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_environ
import os
from typing import Any, Mapping

from apps_rg.runtime.judges.executive_summary_x1d import (
    PROVIDERS as X1D_RUN_LLM_PROVIDERS,
    resolve_x1d_provider_credentials,
)
from apps_rg.runtime.section_judge_policy import REQUIRED_JUDGE_PROVIDER_KEYS

# Explicit default for CI lane-dev boundary helpers — matches section_judge_policy.
APPS_RG_E2E_DEFAULT_X1D_JUDGES = ",".join(REQUIRED_JUDGE_PROVIDER_KEYS)
X1D_JUDGE_PREFLIGHT_AUTHORITY_SCOPE = "apps_rg_x1d_judge_preflight_not_core_x1_gate"

_PROVIDER_TYPES: dict[str, str] = {
    "slot1_judge": "external_cloud_llm_judge",
    "openai_chatgpt": "external_cloud_llm_judge",
}


def _split_judges(raw: str) -> list[str]:
    return [p.strip() for p in (raw or "").split(",") if p.strip()]


def _env_nonempty(keys: tuple[str, ...], environ: Mapping[str, str]) -> bool:
    for k in keys:
        v = (environ.get(k) or "").strip()
        if v:
            return True
    return False


def _primary_env_for_runtime(provider_key: str) -> str | None:
    """The judge slot's keyless transport label (``ide_cli``); judges never read a provider key."""
    meta = X1D_RUN_LLM_PROVIDERS.get(provider_key)
    if not meta:
        return None
    return str(meta.get("transport") or "")


def provider_has_credentials(provider_key: str, environ: Mapping[str, str] | None = None) -> bool:
    """True iff ``resolve_x1d_provider_credentials`` finds a non-empty credential (parity with judges)."""
    env = dict(get_runtime_environ() if environ is None else environ)
    key_val, _ = resolve_x1d_provider_credentials(provider_key, env)
    return bool(key_val)


def preflight_x1d_judge_policy(
    environ: Mapping[str, str] | None = None,
    *,
    configured_judge_csv: str | None = None,
    repo_dotenv_path_existed: bool = False,
    repo_dotenv_loaded: bool = False,
) -> dict[str, Any]:
    """Return judge policy summary for proof harness and whole-run Exit.

    ``quorum_satisfied`` means: configured list includes every required provider key **and**
    each required slot resolves the keyless OpenAI CLI session that ``run_llm_judges`` checks
    (``resolve_x1d_provider_credentials``). This does not guarantee runtime MODEL_BACKED_PASS (rate
    limits, soft fails, etc.).
    """
    env = dict(get_runtime_environ() if environ is None else environ)
    raw = (configured_judge_csv if configured_judge_csv is not None else env.get("APPS_RG_E2E_X1D_JUDGES", "")).strip()
    if not raw:
        raw = APPS_RG_E2E_DEFAULT_X1D_JUDGES

    configured = _split_judges(raw)
    required = list(REQUIRED_JUDGE_PROVIDER_KEYS)
    valid_keys = set(X1D_RUN_LLM_PROVIDERS.keys())

    unknown = [p for p in configured if p not in valid_keys]
    malformed = not configured or bool(unknown)

    missing_vs_contract = [p for p in required if p not in configured]
    extra = [p for p in configured if p not in required]

    per_provider: dict[str, dict[str, Any]] = {}
    provider_types: dict[str, str] = {}
    env_vars_checked: dict[str, list[str]] = {}

    available: list[str] = []
    unavailable: list[str] = []
    for pk in required:
        if pk not in configured:
            continue
        pt = _PROVIDER_TYPES.get(pk, "unknown")
        from apps_rg.runtime.judges.x1d_ide_cli import uses_ide_cli_judges

        if uses_ide_cli_judges(env):
            pt = "ide_cli_llm_judge"
        provider_types[pk] = pt
        primary = _primary_env_for_runtime(pk)
        _val, consulted = resolve_x1d_provider_credentials(pk, env)
        env_list = list(consulted) if consulted else ([primary] if primary else [])
        env_vars_checked[pk] = env_list
        ok = bool(_val)
        per_provider[pk] = {
            "provider_type": pt,
            "primary_env": primary,
            "credential_env_candidates": env_list,
            "credential_env_non_empty": ok,
        }
        if ok:
            available.append(pk)
        else:
            unavailable.append(pk)

    quorum_satisfied = (
        not malformed
        and not missing_vs_contract
        and len(available) == len(required)
    )

    model_backed_judges = list(available)
    deterministic_evaluators: list[str] = []

    decisive_reason = ""
    if malformed:
        decisive_reason = f"MALFORMED_X1D_JUDGE_CONFIG: unknown_keys={unknown!r} empty={not configured}"
    elif missing_vs_contract:
        decisive_reason = (
            "CONFIGURED_JUDGES_MISSING_REQUIRED_PROVIDERS: "
            f"missing={missing_vs_contract!r}; "
            f"proof must invoke {required!r} to satisfy lane X2 gates"
        )
    elif unavailable:
        decisive_reason = (
            "REQUIRED_JUDGE_CREDENTIALS_UNAVAILABLE: "
            f"missing_env_for={unavailable!r}"
        )
    elif quorum_satisfied:
        decisive_reason = (
            "X1D_PREFLIGHT_QUORUM_SATISFIED: all required judge slots resolved the keyless ide_cli session "
            "per resolve_x1d_provider_credentials / run_llm_judges (headless OpenAI CLI; no API key)."
        )

    remediation_parts: list[str] = [
        "Judge transport resolver: apps_rg.runtime.judges.executive_summary_x1d.resolve_x1d_provider_credentials — "
        "same chain as lane judges; it returns the keyless ide_cli session marker when the headless "
        "OpenAI CLI is ready. No provider API key is read.",
        f"Resolver detail (non-secret): {env_vars_checked!r}",
    ]
    if unavailable:
        hints: list[str] = []
        for p in unavailable:
            cands = env_vars_checked.get(p) or [str(_primary_env_for_runtime(p) or p)]
            hints.append(f"{p}=({', '.join(str(x) for x in cands if x)})")
        remediation_parts.append(
            "Make the headless OpenAI CLI (the ChatGPT app's bundled OpenAI CLI, signed in) available for — "
            + "; ".join(hints)
            + " (run `python -m apps_rg doctor`)"
        )
    if repo_dotenv_path_existed and not repo_dotenv_loaded:
        remediation_parts.append(
            "The shared common.env exists but loaded nothing — install python-dotenv or export OPENAI_CLI_BIN in the shell."
        )
    elif repo_dotenv_path_existed and repo_dotenv_loaded:
        remediation_parts.append(
            "The shared common.env was loaded into the harness env (override=False) before preflight so it matches dispatch bootstrap."
        )
    elif not repo_dotenv_path_existed:
        remediation_parts.append(
            "No shared common.env found — judges run keyless through the headless OpenAI CLI; "
            "install the ChatGPT app (its bundled OpenAI CLI, signed in) or set OPENAI_CLI_BIN "
            "(optionally in ~/.config/ai_env/common.env)."
        )

    remediation_hint = " ".join(remediation_parts)

    return {
        "authority_scope": X1D_JUDGE_PREFLIGHT_AUTHORITY_SCOPE,
        "core_x1_gate_authority": False,
        "credential_vs_runtime_capability_disclaimer": (
            "Quorum preflight validates the same transport resolver as lane judges: "
            "resolve_x1d_provider_credentials (keyless ide_cli session; no API key). "
            "It does not prove live quota tiers, RPM/RPD limits, billing state, OAuth/network egress, "
            "SDK availability, allowed model catalogs, or that judge HTTP calls succeed."
        ),
        "env_var_primary": "APPS_RG_E2E_X1D_JUDGES",
        "default_if_unset_csv": APPS_RG_E2E_DEFAULT_X1D_JUDGES,
        "validator_contract_required": list(required),
        "credential_resolver": (
            "apps_rg.runtime.judges.executive_summary_x1d.resolve_x1d_provider_credentials "
            "(run_llm_judges parity)"
        ),
        "repo_dotenv_path_existed": bool(repo_dotenv_path_existed),
        "repo_dotenv_loaded": bool(repo_dotenv_loaded),
        "resolver_sources_checked": [
            "executive_summary_x1d.resolve_x1d_provider_credentials",
            "apps_rg.runtime.dispatch.* parity via canonical apps_rg common.env bootstrap",
        ],
        "configured_judges": configured,
        "required_judges": required,
        "optional_judges": extra,
        "unknown_provider_keys": unknown,
        "missing_required_vs_contract": missing_vs_contract,
        "provider_types": provider_types,
        "model_backed_judges": model_backed_judges,
        "deterministic_evaluators": deterministic_evaluators,
        "env_vars_checked": env_vars_checked,
        "per_provider": per_provider,
        "available_judges": available,
        "unavailable_judges": unavailable,
        "quorum_satisfied": quorum_satisfied,
        "policy_valid": not malformed,
        "decisive_reason": decisive_reason,
        "remediation_hint": remediation_hint,
    }
