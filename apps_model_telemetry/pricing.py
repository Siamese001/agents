"""Canonical pricing and cost accounting for external model requests.

Prices usage from the Model Registry v2 SSOT pricing table.
- Distinct pricing for non-cached input, cached input, cache creation, and output.
- Provider-specific cached-token subtraction rules (Anthropic vs OpenAI).
- Supports direct model IDs, snapshot IDs, apps_rg roles, and outreach_engine roles.
- Unpriced models return None (never 0.0) so missing pricing is detectable.
- A retired vendor's model (any id ``drafting_model_ssot.model_family`` puts in the ``google`` family) is
  refused: it is never priced, even if a registry row for it survives.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
import yaml

from infrastructure.sdks_mcps.drafting_model_ssot import model_family

#: Vendor families this repo no longer calls; their model ids are refused, never priced.
REFUSED_PRICING_FAMILIES: frozenset[str] = frozenset({"google"})
REFUSED_PRICING_VERSION = "refused_retired_vendor"


def is_refused_pricing_model(model: object) -> bool:
    """True when ``model`` belongs to a retired vendor family, so it must be refused rather than priced."""
    return model_family(model) in REFUSED_PRICING_FAMILIES

_CACHED_REGISTRY_MTIME: float = -1.0
_CACHED_REGISTRY_DATA: dict[str, Any] | None = None
_CACHED_OUTREACH_MTIME: tuple[float, float] = (-1.0, -1.0)
_CACHED_OUTREACH_ROLES: dict[str, str] | None = None


def _load_yaml_pricing_registry() -> dict[str, Any]:
    global _CACHED_REGISTRY_MTIME, _CACHED_REGISTRY_DATA
    repo_root = Path(__file__).resolve().parents[1]
    reg_path = repo_root / "resume_graph_engine" / "config" / "models" / "registry.yaml"
    if not reg_path.is_file():
        return {}
    mtime = reg_path.stat().st_mtime
    if _CACHED_REGISTRY_DATA is not None and _CACHED_REGISTRY_MTIME == mtime:
        return _CACHED_REGISTRY_DATA
    data = yaml.safe_load(reg_path.read_text(encoding="utf-8")) or {}
    if isinstance(data, dict):
        _CACHED_REGISTRY_DATA = data
        _CACHED_REGISTRY_MTIME = mtime
        return data
    return {}


def _load_outreach_role_models() -> dict[str, str]:
    """Outreach role -> model. A judge role names an OpenAI CLI judge pairing role, resolved through the shared pairing."""
    global _CACHED_OUTREACH_MTIME, _CACHED_OUTREACH_ROLES
    from infrastructure.sdks_mcps.openai_cli_judge_pairing import (  # noqa: PLC0415
        default_provider_profiles_path,
        load_openai_cli_judge_pairing,
    )

    repo_root = Path(__file__).resolve().parents[1]
    prof_path = repo_root / "outreach_engine" / "config" / "provider_profiles.yaml"
    if not prof_path.is_file():
        return {}
    pairing_path = default_provider_profiles_path()
    mtime = (prof_path.stat().st_mtime, pairing_path.stat().st_mtime if pairing_path.is_file() else -1.0)
    if _CACHED_OUTREACH_ROLES is not None and _CACHED_OUTREACH_MTIME == mtime:
        return _CACHED_OUTREACH_ROLES
    doc = yaml.safe_load(prof_path.read_text(encoding="utf-8")) or {}
    roles_map: dict[str, str] = {}
    if isinstance(doc, dict):
        profiles = doc.get("profiles") or {}
        if isinstance(profiles, dict):
            for rname, rcfg in profiles.items():
                if not isinstance(rcfg, dict):
                    continue
                role = str(rcfg.get("pairing_role") or "").strip().lower()
                if role:
                    pairing = load_openai_cli_judge_pairing(pairing_path)
                    pins = {"slot1": pairing.slot1_model, "slot2": pairing.slot2_model, "selector": pairing.selector_model}
                    if role in pins:
                        roles_map[str(rname)] = pins[role]
                elif rcfg.get("model"):
                    roles_map[str(rname)] = str(rcfg["model"]).strip()
    _CACHED_OUTREACH_ROLES = roles_map
    _CACHED_OUTREACH_MTIME = mtime
    return roles_map


def get_model_pricing(model: str) -> tuple[dict[str, float] | None, str | None]:
    """Look up pricing configuration and registry version for a given model, snapshot ID, or role.

    A retired vendor's model id (:func:`is_refused_pricing_model`), or a role that resolves to one, has no
    pricing: ``(None, None)``.
    """
    if is_refused_pricing_model(model):
        return None, None
    try:
        data = _load_yaml_pricing_registry()
        version = str(data.get("version", "2.0.0"))
        models = data.get("models", {})
        if not isinstance(models, dict):
            return None, None

        # 1. Direct model key match
        if model in models and isinstance(models[model], dict) and models[model].get("pricing"):
            return dict(models[model]["pricing"]), version

        # 2. Match by snapshot_id
        for _, m_def in models.items():
            if isinstance(m_def, dict) and m_def.get("snapshot_id") == model and m_def.get("pricing"):
                return dict(m_def["pricing"]), version

        # 3. Match by apps_rg role
        roles = data.get("roles", {})
        if isinstance(roles, dict) and model in roles and isinstance(roles[model], dict):
            m_id = str(roles[model].get("model") or "").strip()
            if is_refused_pricing_model(m_id):
                return None, None
            if m_id and m_id in models and isinstance(models[m_id], dict) and models[m_id].get("pricing"):
                return dict(models[m_id]["pricing"]), version

        # 4. Match by outreach_engine role
        outreach_roles = _load_outreach_role_models()
        if model in outreach_roles:
            m_id = outreach_roles[model]
            if is_refused_pricing_model(m_id):
                return None, None
            if m_id in models and isinstance(models[m_id], dict) and models[m_id].get("pricing"):
                return dict(models[m_id]["pricing"]), version
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass

    return None, None


def price_usage(
    model: str,
    normalized_usage: Mapping[str, Any] | None,
    *,
    provider: str | None = None,
) -> tuple[float | None, str | None, dict[str, Any]]:
    """Compute USD cost for normalized token usage.

    Returns:
        (total_cost_usd, pricing_version, breakdown_dict)
        If model has no pricing, total_cost_usd is None. A retired vendor's model is refused:
        ``(None, REFUSED_PRICING_VERSION, {"refused_model": model})``.
    """
    if is_refused_pricing_model(model):
        return None, REFUSED_PRICING_VERSION, {"refused_model": model}
    pricing, version = get_model_pricing(model)
    if pricing is None:
        return None, "unpriced", {"unpriced_model": model}

    raw = normalized_usage if isinstance(normalized_usage, Mapping) else {}
    prompt_tokens = int(raw.get("prompt_tokens") or 0)
    output_tokens = int(raw.get("output_tokens") or 0)
    thought_tokens = int(raw.get("thought_tokens") or 0)
    cached_tokens = int(raw.get("cached_tokens") or 0)
    cache_write_tokens = int(raw.get("cache_write_tokens") or 0)

    # Provider cached-token subtraction:
    # - Anthropic: input_tokens does NOT include cache_read_input_tokens.
    # - OpenAI: prompt tokens includes cached tokens.
    prov_key = str(provider or "").lower()
    if "anthropic" in prov_key or "claude" in prov_key:
        uncached_input = max(0, prompt_tokens)
    else:
        uncached_input = max(0, prompt_tokens - cached_tokens)

    effective_output = output_tokens + thought_tokens

    input_cost_per_mtok = float(pricing.get("input_cost_per_mtok", 0.0))
    output_cost_per_mtok = float(pricing.get("output_cost_per_mtok", 0.0))
    cached_cost_per_mtok = float(pricing.get("cached_input_cost_per_mtok", 0.0))
    cache_write_mult = float(pricing.get("cache_write_multiplier", 1.0))

    input_cost = (uncached_input / 1_000_000.0) * input_cost_per_mtok
    cached_cost = (cached_tokens / 1_000_000.0) * cached_cost_per_mtok
    cache_write_cost = (cache_write_tokens / 1_000_000.0) * input_cost_per_mtok * cache_write_mult
    output_cost = (effective_output / 1_000_000.0) * output_cost_per_mtok

    total_cost = round(input_cost + cached_cost + cache_write_cost + output_cost, 6)
    breakdown = {
        "uncached_input_tokens": uncached_input,
        "cached_tokens": cached_tokens,
        "cache_write_tokens": cache_write_tokens,
        "output_tokens": effective_output,
        "input_cost_usd": round(input_cost, 6),
        "cached_input_cost_usd": round(cached_cost, 6),
        "cache_write_tokens_cost_usd": round(cache_write_cost, 6),
        "cache_write_cost_usd": round(cache_write_cost, 6),
        "output_cost_usd": round(output_cost, 6),
        "total_cost_usd": total_cost,
    }
    return total_cost, version or "2.0.0", breakdown


def compute_run_cost_rollup(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute run-level cost and token rollup from usage ledger records."""
    total_input = 0
    total_output = 0
    total_cached = 0
    total_cache_write = 0
    total_tokens = 0
    total_cost: float = 0.0
    has_unpriced = False
    model_breakdowns: dict[str, dict[str, Any]] = {}

    for row in records:
        model = str(row.get("model") or "unknown")
        prompt = int(row.get("prompt_tokens") or 0)
        output = int(row.get("output_tokens") or 0)
        thought = int(row.get("thought_tokens") or 0)
        cached = int(row.get("cached_tokens") or 0)
        cwrite = int(row.get("cache_write_tokens") or 0)
        tot = int(row.get("total_tokens") or (prompt + output + thought))

        total_input += prompt
        total_output += output + thought
        total_cached += cached
        total_cache_write += cwrite
        total_tokens += tot

        row_cost = row.get("cost_usd")
        if row_cost is None:
            priced, _, _ = price_usage(model, row, provider=row.get("provider"))
            if priced is None:
                has_unpriced = True
            else:
                total_cost += priced
        else:
            total_cost += float(row_cost)

        m_entry = model_breakdowns.setdefault(
            model,
            {"calls": 0, "tokens": 0, "cost_usd": 0.0, "has_unpriced": False},
        )
        m_entry["calls"] += 1
        m_entry["tokens"] += tot
        if row_cost is not None:
            m_entry["cost_usd"] = round(m_entry["cost_usd"] + float(row_cost), 6)
        else:
            m_entry["has_unpriced"] = True

    cache_read_denom = total_cached + total_cache_write
    cache_hit_ratio = round(total_cached / cache_read_denom, 4) if cache_read_denom > 0 else 0.0

    return {
        "total_cost_usd": None if has_unpriced and total_cost == 0.0 else round(total_cost, 6),
        "total_input_tokens": total_input,
        "total_output_tokens": total_output,
        "total_cached_tokens": total_cached,
        "total_cache_write_tokens": total_cache_write,
        "total_tokens": total_tokens,
        "cache_hit_ratio": cache_hit_ratio,
        "has_unpriced_models": has_unpriced,
        "per_model_summary": model_breakdowns,
    }
