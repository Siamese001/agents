#!/usr/bin/env python3
"""Agents Repository — 8-Pillar Behavioral Cost, Cache & Token Budget Auditor.

Executes live module probes across all 8 cost, cache, quarantine, trimming,
zero-LLM replay, and spend-governor pillars with zero source-substring checks.
Fails closed on configuration parse errors, behavioral drift, or ROI < 2.5x.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.cost_token_budget_governor_probes import (  # noqa: E402
    run_pillar_5_live_probes,
    run_pillar_6_live_probes,
    run_pillar_7_live_probes,
)
from tools.cost_token_budget_probes import (  # noqa: E402
    iter_module_and_package_files,
    load_repo_module,
    load_yaml_strict,
    run_pillar_2_live_probes,
    run_pillar_3_live_probes,
    run_pillar_4_live_probes,
    verify_ast_compact_json_surface,
)

MIN_REQUIRED_ROI_MULTIPLE: float = 2.5


def _load_registry_pricing(repo_root: Path) -> tuple[dict[str, dict[str, float]], str | None]:
    """Strictly load per-model USD pricing from resume_graph_engine/config/models/registry.yaml."""
    reg_path = repo_root / "resume_graph_engine" / "config" / "models" / "registry.yaml"
    data, err = load_yaml_strict(reg_path)
    if err:
        return {}, err
    models = data.get("models")
    out: dict[str, dict[str, float]] = {}
    if isinstance(models, dict):
        for model_id, spec in models.items():
            if not isinstance(spec, dict) or not isinstance(spec.get("pricing"), dict):
                continue
            p = spec["pricing"]
            entry = {
                "input_cost_per_mtok": float(p.get("input_cost_per_mtok") or 0.0),
                "output_cost_per_mtok": float(p.get("output_cost_per_mtok") or 0.0),
                "cached_input_cost_per_mtok": float(p.get("cached_input_cost_per_mtok") or 0.0),
                "cache_write_multiplier": float(p.get("cache_write_multiplier") or 1.0),
            }
            out[str(model_id)] = entry
            snap = str(spec.get("snapshot_id") or "").strip()
            if snap:
                out[snap] = entry
    return out, None


def _verify_local_llm_catalog_ast(script_path: Path, catalog_path: Path) -> list[str]:
    """Verify via AST and JSON parsing that serve_qwen_m5.py resolves valid model_catalog.json."""
    gaps: list[str] = []
    if not catalog_path.is_file():
        gaps.append("Missing config/model_catalog.json")
    else:
        try:
            cat_doc = json.loads(catalog_path.read_text(encoding="utf-8"))
            if not isinstance(cat_doc, dict) or not cat_doc:
                gaps.append("config/model_catalog.json must be a non-empty JSON object")
        except Exception as exc:  # guardian: allow-broad-exception -- report malformed model catalog
            gaps.append(f"Malformed config/model_catalog.json: {exc}")

    ast_files = iter_module_and_package_files(script_path)
    if not ast_files:
        gaps.append("Missing scripts/local_llm/serve_qwen_m5.py")
        return gaps

    references_catalog = False
    uses_json_loader = False
    for py_file in ast_files:
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except SyntaxError as exc:
            return gaps + [f"SyntaxError in {py_file.name}: {exc}"]
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.endswith("model_catalog.json"):
                references_catalog = True
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr in {"load", "loads"}
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "json"
            ):
                uses_json_loader = True
    if not (references_catalog and uses_json_loader):
        gaps.append("scripts/local_llm/serve_qwen_m5.py must parse config/model_catalog.json via json.load/loads")
    return gaps


def _is_cli_drafting_model(model_id: str) -> bool:
    """True for an approved Claude drafting model (keyless subscription CLI lane, policy 12/13/2026)."""
    from infrastructure.sdks_mcps.drafting_model_ssot import (
        UnapprovedDraftingModelError,
        approved_drafting_model_label,
    )

    try:
        approved_drafting_model_label(str(model_id or ""))
    except UnapprovedDraftingModelError:
        return False
    return True


def _cli_reasoning_routing_policy(prof_doc: Any) -> dict[str, Any]:
    """The provider profile's CLI reasoning-routing policy block, found by its shape rather than its key name.

    It is the top-level mapping that declares ``high_reasoning_roles`` (drafting and judging effort tiers for the
    keyless Claude and OpenAI CLIs); an empty mapping when the profile carries none.
    """
    if not isinstance(prof_doc, dict):
        return {}
    for block in prof_doc.values():
        if isinstance(block, dict) and "high_reasoning_roles" in block:
            return block
    return {}


def _first_metered_model(candidates: Sequence[str], pricing_map: dict[str, dict[str, float]], default: str) -> str:
    """First candidate with a non-zero metered input price.

    Keyless CLI lanes (Claude drafting and OpenAI CLI judging) are registered at $0 (subscription, no per-token
    spend), so the spend-governor pricing probes replay their token volumes against the first metered pin
    instead; with no metered pin configured, against the registry's first metered model.
    """
    for cand in candidates:
        spec = pricing_map.get(str(cand or "").strip())
        if spec and float(spec.get("input_cost_per_mtok") or 0.0) > 0.0:
            return str(cand).strip()
    return _metered_reference_model(pricing_map, default)


def _metered_reference_model(pricing_map: dict[str, dict[str, float]], default: str) -> str:
    """The registry's first model with a metered input and cached-input price (registry order), else ``default``."""
    for model_id, spec in pricing_map.items():
        if float(spec.get("input_cost_per_mtok") or 0.0) > 0.0 and float(spec.get("cached_input_cost_per_mtok") or 0.0) > 0.0:
            return model_id
    return default


def _audit_pillar_1_provider_pinning_and_effort(
    repo_root: Path,
    profiles_data: dict[str, Any],
    profiles_err: str | None,
    pricing_map: dict[str, dict[str, float]],
) -> dict[str, Any]:
    """Pillar 1: Provider profile pinning, effort right-sizing, and live model_pins resolver execution."""
    gaps: list[str] = []
    pinned_sections_count = 0
    low_effort_sections_count = 0

    if profiles_err or not profiles_data:
        gaps.append(profiles_err or "Missing or unreadable config/provider_profiles.yaml")
    else:
        ownership = profiles_data.get("model_pin_ownership") or {}
        if ownership.get("environment_model_override_allowed") is not False:
            gaps.append("config/provider_profiles.yaml must enforce environment_model_override_allowed: false")

        profiles = profiles_data.get("profiles") or {}
        gen_cfg = profiles_data.get("ide_cli_generation") or {}
        keyless = isinstance(gen_cfg, dict) and gen_cfg.get("forbid_external_api") is True
        cli_drafting = keyless and str(gen_cfg.get("transport") or "").strip().lower() == "claude_cli"
        for prof_key in ("external_openai_generator", "external_claude_generator"):
            prof = profiles.get(prof_key) or {}
            models_by_sec = prof.get("model_by_section") or {}
            efforts_by_sec = prof.get("effort_by_section") or {}
            # Keyless config: the OpenAI-labelled profile intentionally owns no pins (its keyed HTTP
            # transport fails closed); every lane is pinned on the IDE generator profile.
            pins_optional = keyless and prof_key == "external_openai_generator"
            if not models_by_sec and not pins_optional:
                gaps.append(f"{prof_key} missing explicit model_by_section pins")
            if not efforts_by_sec and not pins_optional:
                gaps.append(f"{prof_key} missing explicit effort_by_section bounds")
            raw_review = str(prof.get("pin_review_after") or "").strip()
            if raw_review:
                try:
                    if datetime.strptime(raw_review, "%Y-%m-%d").date() < datetime.now(timezone.utc).date():
                        gaps.append(f"{prof_key} pin_review_after '{raw_review}' is expired")
                except ValueError:
                    gaps.append(f"{prof_key} pin_review_after '{raw_review}' is not ISO YYYY-MM-DD")
            for sec, model_id in models_by_sec.items():
                if pricing_map and str(model_id) not in pricing_map:
                    gaps.append(f"{prof_key}.{sec} pins unpriced/unknown model '{model_id}'")
            for sec, eff in efforts_by_sec.items():
                pinned_sections_count += 1
                eff_norm = str(eff).strip().lower()
                # High effort is right-sized only where the pinned model is itself a -high tier.
                high_tier_pin = str(models_by_sec.get(sec) or "").endswith("-high")
                # Keyless Claude CLI drafting passes effort separately (--effort) on an approved
                # Claude model id, so a non-suffixed approved pin may carry high effort.
                cli_effort_pin = cli_drafting and _is_cli_drafting_model(str(models_by_sec.get(sec) or ""))
                allowed_efforts = (
                    {"low", "medium", "high"}
                    if sec == "executive_summary" or high_tier_pin or cli_effort_pin
                    else {"low", "medium"}
                )
                if eff_norm in allowed_efforts:
                    low_effort_sections_count += 1
                else:
                    gaps.append(f"{prof_key}.{sec} effort '{eff}' exceeds 'low' compact schema generation tier")

        selectors = profiles_data.get("selector_models") or {}
        for sel_name in ("competencies_graph_pool_selector", "employment_bullet_pool_selector"):
            sel = selectors.get(sel_name) or {}
            sel_model = str(sel.get("model") or "").strip()
            if not sel_model:
                gaps.append(f"selector_models.{sel_name} missing explicit model pin")
            elif pricing_map and sel_model not in pricing_map:
                gaps.append(f"selector_models.{sel_name} pins unpriced model '{sel_model}'")
            if str(sel.get("reasoning_effort") or "").lower() != "low":
                gaps.append(f"selector_models.{sel_name} reasoning_effort must be 'low'")

    outreach_profiles, outreach_err = load_yaml_strict(repo_root / "outreach_engine" / "config" / "provider_profiles.yaml")
    if outreach_err or not outreach_profiles:
        gaps.append(outreach_err or "Missing outreach_engine/config/provider_profiles.yaml")
    else:
        from infrastructure.sdks_mcps.drafting_model_ssot import (
            UnapprovedDraftingModelError,
            approved_drafting_model_label,
        )

        # Operator policy (12/18/2026, replacing 12/13): Claude drafts through the keyless subscription CLI
        # (no per-token API spend, so no pricing pin), and every judge runs on the keyless OpenAI CLI, naming a
        # role of the shared OpenAI CLI judge pairing (never a model slug) whose model is priced in the registry.
        from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing  # noqa: PLC0415
        from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError  # noqa: PLC0415

        outreach_judge_roles = ("rubric_judge_panel", "x1d_proof_judge_primary", "x1d_proof_judge_secondary")
        pairing_pins: dict[str, Any] = {}
        try:
            judge_pairing = load_openai_cli_judge_pairing(repo_root / "config" / "provider_profiles.yaml")
            pairing_pins = {"slot1": judge_pairing.slot1, "slot2": lambda _tier: judge_pairing.slot2(), "selector": lambda _tier: judge_pairing.selector()}
        except UnapprovedJudgeModelError as exc:
            gaps.append(f"config/provider_profiles.yaml openai_cli_judge_pairing invalid: {exc}")
        for role_name, role_cfg in (outreach_profiles.get("profiles") or {}).items():
            if not isinstance(role_cfg, dict):
                continue
            rmodel = str(role_cfg.get("model") or "").strip()
            rtransport = str(role_cfg.get("transport") or "").strip().lower()
            if str(role_cfg.get("provider_class") or "").strip().lower() == "external_api" or rtransport == "external_api":
                gaps.append(f"outreach_engine.{role_name} uses a keyed commercial API lane (forbidden)")
            if role_cfg.get("backup_model") or role_cfg.get("backup_provider"):
                gaps.append(f"outreach_engine.{role_name} declares a backup lane (no keyed backups allowed)")
            if rtransport == "claude_cli":
                try:
                    approved_drafting_model_label(rmodel)
                except UnapprovedDraftingModelError:
                    gaps.append(f"outreach_engine.{role_name} drafts with unapproved model '{rmodel}'")
            elif role_name in outreach_judge_roles:
                slot = str(role_cfg.get("pairing_role") or "").strip().lower()
                if rmodel or rtransport != "openai_cli" or slot not in pairing_pins:
                    gaps.append(
                        f"outreach_engine.{role_name} must be an OpenAI CLI judge naming a pairing_role (slot1, slot2, "
                        f"selector) and no model, got model '{rmodel}', pairing_role '{slot}' on '{rtransport or 'unset'}'"
                    )
                else:
                    jmodel = pairing_pins[slot](str(role_cfg.get("judge_tier") or "standard")).model
                    if pricing_map and jmodel not in pricing_map:
                        gaps.append(f"outreach_engine.{role_name} resolves to unpriced judge model '{jmodel}'")
            elif not rmodel or (pricing_map and rmodel not in pricing_map):
                gaps.append(f"outreach_engine.{role_name} pins unpriced or legacy model '{rmodel}'")
            raw_or_rev = str(role_cfg.get("pin_review_after") or "").strip()
            if raw_or_rev:
                try:
                    if datetime.strptime(raw_or_rev, "%Y-%m-%d").date() < datetime.now(timezone.utc).date():
                        gaps.append(f"outreach_engine.{role_name} pin_review_after '{raw_or_rev}' is expired")
                except ValueError:
                    gaps.append(f"outreach_engine.{role_name} pin_review_after '{raw_or_rev}' is not ISO YYYY-MM-DD")

    reg_data, reg_err = load_yaml_strict(repo_root / "resume_graph_engine" / "config" / "models" / "registry.yaml")
    if not reg_err and isinstance(reg_data, dict):
        roles_map = reg_data.get("roles") or {}
        voice_repair = roles_map.get("repair.executive_voice") or {}
        voice_model = str(voice_repair.get("model") or "")
        # The voice-repair drafter is an approved Claude model on the keyless Claude CLI; nothing else drafts.
        if not _is_cli_drafting_model(voice_model):
            gaps.append(
                f"roles.repair.executive_voice must be an approved Claude CLI drafting model, got '{voice_model}'"
            )
        std_oa = ((roles_map.get("proof_judge.standard.openai_chatgpt") or {}).get("params") or {})
        if str(std_oa.get("reasoning_effort") or "") not in ("low", "medium", "high"):
            gaps.append("roles.proof_judge.standard.openai_chatgpt reasoning_effort must be right-sized to 'low' or 'medium'")

    pins_mod, pin_err = load_repo_module(repo_root, "apps_research/config/model_pins.py")
    if pin_err or pins_mod is None:
        gaps.append(pin_err or "Missing apps_research/config/model_pins.py")
    else:
        try:
            gen_pin = pins_mod.company_brief_generation_pin()
            judge_pin = pins_mod.apps_rg_handoff_judge_pin()
            # Keyless CLIs only ($0 marginal API cost): Claude drafts the brief, OpenAI CLI judges it.
            if gen_pin.provider != "claude_cli" or not gen_pin.model:
                gaps.append(f"company_brief_generation_pin invalid: {gen_pin}")
            if judge_pin.provider != "openai_cli" or judge_pin.reasoning_effort != "high":
                gaps.append(f"apps_rg_handoff_judge_pin invalid: {judge_pin}")
        except Exception as exc:  # guardian: allow-broad-exception -- report pin resolver failure
            gaps.append(f"apps_research/config/model_pins.py execution failed: {type(exc).__name__}: {exc}")

    gaps.extend(
        _verify_local_llm_catalog_ast(
            repo_root / "scripts" / "local_llm" / "serve_qwen_m5.py",
            repo_root / "config" / "model_catalog.json",
        )
    )

    return {
        "pillar": "1_provider_pinning_and_effort_right_sizing",
        "status": "PASS" if not gaps else "ACTION_REQUIRED",
        "pinned_sections_count": pinned_sections_count,
        "low_effort_sections_count": low_effort_sections_count,
        "gaps": gaps,
    }


def compute_caching_roi_benchmark(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Compute Pareto cost and token savings from live executed cache receipts, briefing hits, and pricing."""
    root = Path(repo_root).resolve()
    profiles_data, _ = load_yaml_strict(root / "config" / "provider_profiles.yaml")
    pricing_map, _ = _load_registry_pricing(root)

    profiles = (profiles_data.get("profiles") or {}) if isinstance(profiles_data, dict) else {}
    openai_sections = ((profiles.get("external_openai_generator") or {}).get("model_by_section")) or {}
    claude_sections = ((profiles.get("external_claude_generator") or {}).get("model_by_section")) or {}
    openai_lanes = len(openai_sections)
    claude_lanes = len(claude_sections)
    total_lanes = openai_lanes + claude_lanes
    if total_lanes == 0 or not pricing_map:
        return {
            "pricing_source": "missing_configuration",
            "section_lanes_evaluated": 0,
            "total_uncached_equivalent_tokens": 0,
            "total_cached_equivalent_tokens": 0,
            "token_savings_equivalent": 0,
            "token_savings_pct": 0.0,
            "uncached_input_cost_usd": 0.0,
            "cached_input_cost_usd": 0.0,
            "input_cost_savings_usd": 0.0,
            "cost_reduction_multiple": 0.0,
            "quality_preservation_factor": 0.0,
            "roi_multiple": 0.0,
            "min_required_roi_multiple": MIN_REQUIRED_ROI_MULTIPLE,
            "roi_gate_passed": False,
        }

    claude_model = str(next(iter(claude_sections.values())))
    # Keyless profiles may own zero OpenAI-labelled lanes; price the research/briefing replay
    # against the IDE generator pin in that case instead of failing on an empty mapping.
    openai_model = str(next(iter(openai_sections.values()), "") or claude_model)
    judge_cfg = ((profiles_data.get("judge_models") or {}).get("standard")) or {}
    # Both judge slots run on the keyless OpenAI CLI ($0 per token); each slot's token volume replays against a
    # metered pin. Slots are read in order (Slot 1, Slot 2), never by their historical key names.
    judge_slot_pins = [str(v or "") for v in judge_cfg.values()] if isinstance(judge_cfg, dict) else []
    slot1_judge_model = _first_metered_model(judge_slot_pins[:1], pricing_map, openai_model)
    slot2_judge_model = _first_metered_model(judge_slot_pins[1:2], pricing_map, openai_model)

    tc_mod, tc_err = load_repo_module(root, "apps_model_telemetry/token_counter.py")
    apc_mod, apc_err = load_repo_module(
        root,
        "resume_graph_engine/src/apps_rg/runtime/providers/anthropic_prompt_cache.py",
    )
    prc_mod, prc_err = load_repo_module(root, "apps_model_telemetry/pricing.py")
    bcache_mod, bc_err = load_repo_module(root, "resume_graph_engine/src/apps_rg/cache/briefing_cache.py")
    p5_gaps, p5_metrics = run_pillar_5_live_probes(root)

    if any((tc_err, apc_err, prc_err, bc_err)) or not all((tc_mod, apc_mod, prc_mod, bcache_mod)):
        return {
            "pricing_source": "module_load_failed",
            "section_lanes_evaluated": total_lanes,
            "total_uncached_equivalent_tokens": 0,
            "total_cached_equivalent_tokens": 0,
            "token_savings_equivalent": 0,
            "token_savings_pct": 0.0,
            "uncached_input_cost_usd": 0.0,
            "cached_input_cost_usd": 0.0,
            "input_cost_savings_usd": 0.0,
            "cost_reduction_multiple": 0.0,
            "quality_preservation_factor": 0.0,
            "roi_multiple": 0.0,
            "min_required_roi_multiple": MIN_REQUIRED_ROI_MULTIPLE,
            "roi_gate_passed": False,
        }

    # Measure real token lengths from repository targeting and claim-eligibility files
    targeting_dir = root / "resume_graph_engine" / "src" / "apps_rg" / "config" / "targeting"
    brief_files = sorted(targeting_dir.glob("*_briefing.md"))[:6] if targeting_dir.is_dir() else []
    jd_files = sorted(targeting_dir.glob("*_jd.txt"))[:6] if targeting_dir.is_dir() else []
    claims_file = root / "resume_graph_engine" / "src" / "apps_rg" / "config" / "fact_inventory" / "commercial_claim_eligibility.yaml"

    brief_corpus = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in brief_files) or ("Briefing context. " * 250)
    jd_corpus = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in jd_files[:2]) or ("JD context. " * 250)
    claims_corpus = claims_file.read_text(encoding="utf-8", errors="replace") if claims_file.is_file() else ("Fact atom. " * 800)

    stable_prefix_tokens = int(tc_mod.estimate_tokens(claims_corpus + "\n" + brief_corpus))
    volatile_tail_tokens = int(tc_mod.estimate_tokens(jd_corpus))
    per_lane_tokens = stable_prefix_tokens + volatile_tail_tokens

    # 1. Execute Anthropic cache receipts across configured Claude lanes (1 write + N-1 reads)
    claude_price_usd = pricing_map[claude_model]["input_cost_per_mtok"]
    claude_uncached_tokens = 0
    claude_cached_equiv_tokens = 0
    claude_uncached_usd = 0.0
    claude_cached_usd = 0.0
    for idx in range(claude_lanes):
        usage = (
            {"input_tokens": volatile_tail_tokens, "cache_creation_input_tokens": stable_prefix_tokens, "cache_read_input_tokens": 0}
            if idx == 0
            else {"input_tokens": volatile_tail_tokens, "cache_creation_input_tokens": 0, "cache_read_input_tokens": stable_prefix_tokens}
        )
        rec = apc_mod.build_cache_receipt_from_usage(
            seed={"cache_enabled": True, "active_cache_ttls": ["1h"], "input_usd_per_million": claude_price_usd},
            provider="external_claude",
            model=claude_model,
            section_id=f"lane_{idx}",
            usage=usage,
        )
        claude_uncached_tokens += int(rec.get("estimated_uncached_input_tokens") or 0)
        claude_cached_equiv_tokens += int(rec.get("estimated_cached_input_tokens") or 0)
        claude_uncached_usd += float(rec.get("estimated_input_cost_without_cache_usd") or 0.0)
        claude_cached_usd += float(rec.get("estimated_input_cost_with_cache_usd") or 0.0)

    # 2. Execute OpenAI pricing across configured OpenAI lanes (1 cold + N-1 prefix-cached)
    openai_uncached_tokens = openai_lanes * per_lane_tokens
    openai_cached_equiv_tokens = per_lane_tokens if openai_lanes else 0
    openai_uncached_usd = 0.0
    openai_cached_usd = 0.0
    oa_in_rate = pricing_map[openai_model]["input_cost_per_mtok"]
    oa_cache_rate = pricing_map[openai_model]["cached_input_cost_per_mtok"]
    oa_ratio = oa_cache_rate / max(oa_in_rate, 1e-6)
    for idx in range(openai_lanes):
        u_cost, _, _ = prc_mod.price_usage(openai_model, {"prompt_tokens": per_lane_tokens, "cached_tokens": 0}, provider="external_openai")
        c_tokens = 0 if idx == 0 else stable_prefix_tokens
        c_cost, _, _ = prc_mod.price_usage(openai_model, {"prompt_tokens": per_lane_tokens, "cached_tokens": c_tokens}, provider="external_openai")
        openai_uncached_usd += float(u_cost or 0.0)
        openai_cached_usd += float(c_cost or 0.0)
        if idx > 0:
            openai_cached_equiv_tokens += int(volatile_tail_tokens + stable_prefix_tokens * oa_ratio)

    # 3. Execute live BriefingCache replay across multi-recipient / multi-section lookups
    per_research_tokens = int(tc_mod.estimate_tokens(brief_corpus)) * 3
    research_lookups = max(6, len(brief_files) or 6)
    research_misses = 0
    with tempfile.TemporaryDirectory() as tmp:
        bcache = bcache_mod.BriefingCache(cache_dir=Path(tmp))
        bkey = bcache_mod.compute_briefing_cache_key(
            company_name="TargetEnterprise",
            jd_hash="jd_bench_01",
            target_role="SVP AI",
            model_pin=openai_model,
        )
        for _ in range(research_lookups):
            if bcache.get(bkey) is None:
                research_misses += 1
                bcache.put(
                    bkey,
                    bcache_mod.CachedBriefing(
                        company_name="TargetEnterprise",
                        target_role="SVP AI",
                        briefing_text=brief_corpus,
                        digest="bench",
                        source="BENCH",
                        created_at=time.time(),
                    ),
                )
    uncached_research_tokens = research_lookups * per_research_tokens
    cached_research_tokens = research_misses * per_research_tokens
    u_res_usd, _, _ = prc_mod.price_usage(openai_model, {"prompt_tokens": uncached_research_tokens}, provider="external_openai")
    c_res_usd, _, _ = prc_mod.price_usage(openai_model, {"prompt_tokens": cached_research_tokens}, provider="external_openai")

    # 4. Judge retry calibration + prefix reuse via configured runtime_profiles
    judge_profiles = (((profiles_data.get("runtime_limits") or {}).get("judge") or {}).get("runtime_profiles")) or {}
    attempt_vals = [int((v or {}).get("max_attempts") or 2) for v in judge_profiles.values() if isinstance(v, dict)]
    mean_attempts = (sum(attempt_vals) / float(len(attempt_vals))) if attempt_vals else 2.0
    uncached_judge_tokens = total_lanes * per_lane_tokens * 3  # uncalibrated 3-attempt full re-judge baseline
    cached_judge_lanes = int(total_lanes * mean_attempts)
    u_j_s2, _, _ = prc_mod.price_usage(slot2_judge_model, {"prompt_tokens": uncached_judge_tokens // 2}, provider="external_openai")
    u_j_s1, _, _ = prc_mod.price_usage(slot1_judge_model, {"prompt_tokens": uncached_judge_tokens // 2}, provider="external_openai")
    c_j_s2, _, _ = prc_mod.price_usage(
        slot2_judge_model,
        {"prompt_tokens": (cached_judge_lanes * per_lane_tokens) // 2, "cached_tokens": (cached_judge_lanes * stable_prefix_tokens) // 2},
        provider="external_openai",
    )
    c_j_s1, _, _ = prc_mod.price_usage(
        slot1_judge_model,
        {"prompt_tokens": (cached_judge_lanes * per_lane_tokens) // 2, "cached_tokens": (cached_judge_lanes * stable_prefix_tokens) // 2},
        provider="external_openai",
    )
    s1_ratio = pricing_map[slot1_judge_model]["cached_input_cost_per_mtok"] / max(pricing_map[slot1_judge_model]["input_cost_per_mtok"], 1e-6)
    avg_j_cache_ratio = 0.5 * (oa_ratio + s1_ratio)
    cached_judge_tokens = int(cached_judge_lanes * (volatile_tail_tokens + stable_prefix_tokens * avg_j_cache_ratio))

    total_uncached_tokens = claude_uncached_tokens + openai_uncached_tokens + uncached_research_tokens + uncached_judge_tokens
    total_cached_tokens = claude_cached_equiv_tokens + openai_cached_equiv_tokens + cached_research_tokens + cached_judge_tokens
    token_savings = total_uncached_tokens - total_cached_tokens
    token_savings_ratio = round(token_savings / float(max(total_uncached_tokens, 1)), 4)

    uncached_cost_usd = claude_uncached_usd + openai_uncached_usd + float(u_res_usd or 0.0) + float(u_j_s2 or 0.0) + float(u_j_s1 or 0.0)
    cached_cost_usd = claude_cached_usd + openai_cached_usd + float(c_res_usd or 0.0) + float(c_j_s2 or 0.0) + float(c_j_s1 or 0.0)

    cost_reduction_multiple = uncached_cost_usd / max(cached_cost_usd, 1e-6)
    token_reduction_multiple = total_uncached_tokens / float(max(total_cached_tokens, 1))
    quality_preservation_factor = 1.0 if (not p5_gaps and bool(p5_metrics.get("quality_preserved"))) else 0.0
    roi_multiple = round(
        ((0.55 * cost_reduction_multiple) + (0.45 * token_reduction_multiple)) * quality_preservation_factor,
        2,
    )

    return {
        "pricing_source": "model_registry_v2_measured_live",
        "section_lanes_evaluated": total_lanes,
        "briefing_cache_hits_verified": research_lookups - research_misses,
        "total_uncached_equivalent_tokens": total_uncached_tokens,
        "total_cached_equivalent_tokens": total_cached_tokens,
        "token_savings_equivalent": token_savings,
        "token_savings_pct": round(token_savings_ratio * 100.0, 2),
        "uncached_input_cost_usd": round(uncached_cost_usd, 6),
        "cached_input_cost_usd": round(cached_cost_usd, 6),
        "input_cost_savings_usd": round(uncached_cost_usd - cached_cost_usd, 6),
        "cost_reduction_multiple": round(cost_reduction_multiple, 2),
        "quality_preservation_factor": quality_preservation_factor,
        "roi_multiple": roi_multiple,
        "min_required_roi_multiple": MIN_REQUIRED_ROI_MULTIPLE,
        "roi_gate_passed": roi_multiple >= MIN_REQUIRED_ROI_MULTIPLE,
    }


def _audit_pillar_8_thought_leadership_and_roi(repo_root: Path) -> dict[str, Any]:
    """Pillar 8: AST-verified compact JSON serialization + live canonical checks + ROI >= 2.5x."""
    gaps: list[str] = []
    roi = compute_caching_roi_benchmark(repo_root=repo_root)
    if not roi["roi_gate_passed"]:
        gaps.append(
            f"Measured caching ROI multiple {roi['roi_multiple']}x is below mandatory {MIN_REQUIRED_ROI_MULTIPLE}x floor"
        )

    compact_surfaces = (
        repo_root / "resume_graph_engine" / "src" / "apps_rg" / "cache" / "cache_identity.py",
        repo_root / "resume_graph_engine" / "src" / "apps_rg" / "cache" / "briefing_cache.py",
        repo_root / "resume_graph_engine" / "src" / "apps_rg" / "cache" / "r1b_ingest.py",
        repo_root / "resume_graph_engine" / "src" / "apps_rg" / "cache" / "r1b_semantic_chunk_builder.py",
        repo_root / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "targeting_context_authority.py",
        repo_root / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "providers" / "external_provider.py",
        repo_root / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "providers" / "anthropic_cache_live_probe.py",
        repo_root / "outreach_engine" / "src" / "apps_lic" / "integrations" / "apps_research_bridge.py",
        repo_root / "outreach_engine" / "src" / "apps_lic" / "pipeline" / "briefing_resolver.py",
        repo_root / "apps_research" / "integrations" / "provider_gateway.py",
        repo_root / "apps_model_telemetry" / "token_budget_governor.py",
        repo_root / "agents" / "observability" / "prompt_cache.py",
    )
    for path in compact_surfaces:
        gaps.extend(verify_ast_compact_json_surface(path))

    spc, err = load_repo_module(repo_root, "agents/observability/prompt_cache.py")
    if err or spc is None:
        gaps.append(err or "Missing agents/observability/prompt_cache.py")
    else:
        rendered = spc.json_text({"z": [1, 2], "a": "ok"})
        if rendered != '{"a":"ok","z":[1,2]}':
            gaps.append(f"prompt_cache.json_text produced non-compact output: {rendered}")

    prof_doc, _ = load_yaml_strict(repo_root / "config" / "provider_profiles.yaml")
    routing_policy = _cli_reasoning_routing_policy(prof_doc)
    if not routing_policy.get("interactive_ide_enabled") or not routing_policy.get("thinking_separation_guaranteed"):
        gaps.append(
            "config/provider_profiles.yaml missing an active CLI reasoning-routing policy with thinking_separation_guaranteed"
        )
    if not routing_policy.get("high_reasoning_roles") or not routing_policy.get("medium_reasoning_roles"):
        gaps.append("CLI reasoning-routing policy must declare high_reasoning_roles and medium_reasoning_roles")
    if not str(routing_policy.get("frontier_external_retention_defense") or "").strip():
        gaps.append("CLI reasoning-routing policy missing frontier_external_retention_defense rationalization")

    return {
        "pillar": "8_thought_leadership_and_roi_benchmark",
        "status": "PASS" if not gaps else "ACTION_REQUIRED",
        "ide_reasoning_routing_verified": bool(routing_policy.get("interactive_ide_enabled")),
        "roi_benchmark": roi,
        "gaps": gaps,
    }


def run_eight_pillar_cost_token_audit(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Execute all 8 behavioral tokenomics and multi-tier caching pillar probes."""
    root = Path(repo_root).resolve()
    profiles_data, profiles_err = load_yaml_strict(root / "config" / "provider_profiles.yaml")
    pricing_map, _ = _load_registry_pricing(root)

    profiles = (profiles_data.get("profiles") or {}) if isinstance(profiles_data, dict) else {}
    claude_sections = ((profiles.get("external_claude_generator") or {}).get("model_by_section")) or {}
    openai_sections = ((profiles.get("external_openai_generator") or {}).get("model_by_section")) or {}
    claude_model = str(next(iter(claude_sections.values()), "claude-sonnet-4-6"))
    # Keyless config: no OpenAI-labelled lanes exist, so price probes use the IDE generator pin.
    openai_model = str(next(iter(openai_sections.values()), "") or claude_model)

    p1 = _audit_pillar_1_provider_pinning_and_effort(root, profiles_data, profiles_err, pricing_map)
    p2_gaps, p2_metrics = run_pillar_2_live_probes(root, claude_model=claude_model, openai_model=openai_model)
    p2 = {
        "pillar": "2_multi_provider_prompt_prefix_caching",
        "status": "PASS" if not p2_gaps else "ACTION_REQUIRED",
        "max_anthropic_breakpoints": 3,
        "tier1_ttl": "1h",
        "tier2_ttl": "5m",
        "live_metrics": p2_metrics,
        "gaps": p2_gaps,
    }
    p3_gaps = run_pillar_3_live_probes(root)
    p3 = {
        "pillar": "3_c0_retrieval_and_generation_semantic_caching",
        "status": "PASS" if not p3_gaps else "ACTION_REQUIRED",
        "gaps": p3_gaps,
    }
    p4_gaps, brief_chars = run_pillar_4_live_probes(root, model_pin=openai_model)
    p4 = {
        "pillar": "4_multi_tier_deterministic_and_briefing_caches",
        "status": "PASS" if not p4_gaps else "ACTION_REQUIRED",
        "verified_briefing_chars": brief_chars,
        "gaps": p4_gaps,
    }
    p5_gaps, p5_metrics = run_pillar_5_live_probes(root)
    p5 = {
        "pillar": "5_surgical_repair_and_optional_trims",
        "status": "PASS" if not p5_gaps else "ACTION_REQUIRED",
        "live_metrics": p5_metrics,
        "gaps": p5_gaps,
    }
    p6_gaps = run_pillar_6_live_probes(root, profiles_data)
    p6 = {
        "pillar": "6_judge_retries_and_zero_llm_qualification",
        "status": "PASS" if not p6_gaps else "ACTION_REQUIRED",
        "gaps": p6_gaps,
    }
    gen_ide_models = list(((profiles_data or {}).get("ide_cli_generation") or {}).get("ide_models") or []) if isinstance(profiles_data, dict) else []
    metered_model = _first_metered_model(
        [*openai_sections.values(), *claude_sections.values(), *gen_ide_models], pricing_map, openai_model
    )
    p7_gaps = run_pillar_7_live_probes(root, profiles_data, priced_model=metered_model)
    gov_cfg = ((profiles_data.get("runtime_limits") or {}).get("model_token_governor")) or {}
    p7 = {
        "pillar": "7_spend_governor_and_system_learning",
        "status": "PASS" if not p7_gaps else "ACTION_REQUIRED",
        "max_input_tokens_per_attempt": gov_cfg.get("max_input_tokens_per_attempt"),
        "max_reserved_tokens_per_run": gov_cfg.get("max_reserved_tokens_per_run"),
        "gaps": p7_gaps,
    }
    p8 = _audit_pillar_8_thought_leadership_and_roi(root)

    pillars = [p1, p2, p3, p4, p5, p6, p7, p8]
    total_gaps = sum(len(p["gaps"]) for p in pillars)
    roi_summary = p8.get("roi_benchmark", {})
    is_clean = total_gaps == 0 and bool(roi_summary.get("roi_gate_passed", False))
    return {
        "contract_id": "urn:agents:cost-token-8-pillar-audit:2.0.0",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "repo_root": str(root),
        "status": "PASS" if is_clean else "ACTION_REQUIRED",
        "is_clean": is_clean,
        "total_pillars": len(pillars),
        "pillars_passing": sum(1 for p in pillars if p["status"] == "PASS"),
        "total_gaps": total_gaps,
        "roi_benchmark": roi_summary,
        "pillars": pillars,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="8-Pillar Behavioral Cost, Cache & Token Budget Auditor.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Repository root path")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    parser.add_argument("--strict", action="store_true", help="Compatibility flag (auditor fails closed by default)")
    parser.add_argument("--allow-gaps", action="store_true", help="Exit 0 even when gaps are present (reporting mode)")
    args = parser.parse_args(argv)

    report = run_eight_pillar_cost_token_audit(args.repo_root)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[{report['status']}] 8-Pillar Behavioral Cost & Cache Audit: "
            f"{report['pillars_passing']}/{report['total_pillars']} pillars passing "
            f"(ROI={report['roi_benchmark'].get('roi_multiple')}x, gaps={report['total_gaps']})"
        )

    if not report["is_clean"] and not args.allow_gaps:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
