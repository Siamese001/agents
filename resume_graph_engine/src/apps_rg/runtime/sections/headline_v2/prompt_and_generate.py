"""PA prompt compiler, shared-vocabulary contract, and non-mutating JSON normalization for headline_v2."""
from __future__ import annotations
import json, re
from typing import Any
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import APPROVED_HEADLINE_SENIORITY_PREFIXES, HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS, HEADLINE_EXECUTIVE_ABSTRACTION_RE, HEADLINE_FORBIDDEN_PLUMBING_LABELS, HEADLINE_PIPE_SEPARATORS, HEADLINE_SEGMENT_COUNT
from apps_rg.runtime.sections.headline_fact_id_resolution import apply_headline_claim_ledger_fact_id_resolution, proof_pool_requires_canonical_fact_namespace
from apps_rg.runtime.sections.headline_pa import compile_headline_prompt
from apps_rg.runtime.validators.headline_x2 import headline_runtime_self_check_truth, headline_word_count
from .evidence_firewall import HEADLINE_SELF_CHECK_PROOF_KEYS, bind_headline_graph_skill_lineage, coerce_segment_claim_ledger_rows, ensure_claim_ledger, sync_selected_fact_plan_required_ids

SHARED_HEADLINE_VOCAB_SUMMARY: dict[str, Any] = {"approved_seniority_prefixes": APPROVED_HEADLINE_SENIORITY_PREFIXES, "executive_abstraction_nouns": HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS, "executive_abstraction_pattern": HEADLINE_EXECUTIVE_ABSTRACTION_RE.pattern, "forbidden_plumbing_labels": HEADLINE_FORBIDDEN_PLUMBING_LABELS}

def build_prompt_messages(runtime_payload: dict[str, Any], companion_context: str, fact_lines: str, employer_names: str) -> list[dict[str, str]]:
    return compile_headline_prompt(runtime_payload, companion_context=companion_context, fact_lines=fact_lines, forbidden_employer_lines=employer_names, run_id=str(runtime_payload.get("run_id") or "headline_prompt_build")).artifact.messages

def parse_model_json(raw: str) -> tuple[dict[str, Any] | None, str]:
    text = re.sub(r"```$", "", re.sub(r"^```(?:json)?", "", raw.strip()).strip()).strip()
    try:
        parsed = json.loads(text)
        return (parsed, "") if isinstance(parsed, dict) else (None, "Model output was not a JSON object.")
    except json.JSONDecodeError as exc:
        return None, f"JSON parse failed: {exc}"

def normalize_parsed_output(
    parsed: dict[str, Any] | None, runtime_payload: dict[str, Any], allowed_fact_ids: set[str], headline_line: str,
    *, companion_nonempty: bool = False, employer_names_lower: list[str] | None = None,
    proof_pool_metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not parsed:
        return parsed
    out = dict(parsed)
    hl = str(out.get("headline_line") or headline_line or "").strip()
    out["headline_line"] = hl
    jd = dict(out.get("jd_alignment") or {})
    jd.setdefault("targeting_only", True)
    if companion_nonempty:
        jd.setdefault("companion_context_used", True)
    out["jd_alignment"] = jd
    out.setdefault("gap_notes", [])
    out.setdefault("change_log", [])
    pp_meta = proof_pool_metadata if proof_pool_metadata is not None else runtime_payload.get("proof_pool_metadata")
    retain_aliases = proof_pool_requires_canonical_fact_namespace(pp_meta if isinstance(pp_meta, dict) else None)
    ensure_claim_ledger(hl, out, allowed_fact_ids, retain_bullet_aliases=retain_aliases)
    if retain_aliases:
        rows_before = len(list(out.get("claim_ledger") or []))
        out, resolution_receipt = apply_headline_claim_ledger_fact_id_resolution(out, srfs_allowed_fact_ids=allowed_fact_ids, runtime_payload=runtime_payload, proof_pool_metadata=pp_meta if isinstance(pp_meta, dict) else {})
        if resolution_receipt is not None:
            out["fact_id_resolution_receipt"] = resolution_receipt
        if rows_before > (rows_after := len(list(out.get("claim_ledger") or []))):
            out["_headline_ledger_rows_dropped"] = int(out.get("_headline_ledger_rows_dropped") or 0) + (rows_before - rows_after)
        ensure_claim_ledger(hl, out, allowed_fact_ids, retain_bullet_aliases=False)
    sync_selected_fact_plan_required_ids(out, runtime_payload, allowed_fact_ids)
    bind_headline_graph_skill_lineage(out)
    sc_out: dict[str, Any] = dict(sc_in) if isinstance(sc_in := out.get("self_check"), dict) else {}
    rt_sc = headline_runtime_self_check_truth(hl, target_company=str(runtime_payload.get("target_company") or "").strip(), employer_names_lower=list(employer_names_lower or []))
    for key in HEADLINE_SELF_CHECK_PROOF_KEYS:
        sc_out[key] = rt_sc[key]
    out["self_check"] = sc_out
    return out

def build_mock_output(runtime_payload: dict[str, Any]) -> dict[str, Any]:
    hl = "Enterprise AI Platform Leader | Governed Agentic Platforms | Runtime Infrastructure"
    wc = headline_word_count(hl)
    facts = list((runtime_payload.get("selected_fact_plan") or {}).get("facts") or [])
    stub_ids = [str(f.get("fact_id") or "").strip() for f in facts if f.get("fact_id")] or list((runtime_payload.get("allowed_fact_ids") or [])[:6]) or ["bul_unify_001", "bul_ibm_001", "bul_unify_004"]
    claim_ledger = coerce_segment_claim_ledger_rows(hl, stub_ids) or [{"claim_text": hl, "source_fact_ids": stub_ids}]
    return {"headline_line": hl, "selected_fact_plan": runtime_payload["selected_fact_plan"], "claim_ledger": claim_ledger, "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False, "companion_used_as_proof": False, "selected_theme": "agentic_platforms", "anti_stuffing_check": "passed"}, "gap_notes": [], "change_log": [{"operation": "mocked_runtime_slice", "reason": "provider not requested"}], "self_check": {"fixed_prefix": True, "segment_count": HEADLINE_SEGMENT_COUNT, "separator_count": HEADLINE_PIPE_SEPARATORS, "word_count": wc, "word_count_in_range": True, "no_metrics": True, "no_company_names": True, "no_employer_names": True, "no_jd_phrase_lift": True, "base_identity_preserved": True, "jd_used_as_targeting_only": True}}
