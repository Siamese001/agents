"""Wave 27 regression tests for Unify prior-lane signature-term exclusivity (GraphRAG anti-collision)."""
from __future__ import annotations

import json
from pathlib import Path

from apps_rg.runtime.sections.unify_bullets.stage_ingress import (
    discover_prior_lane_reserved_signature_terms,
)
from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0 as unify_bullets_i0
from apps_rg.runtime.sections.unify_role_episode_evidence import (
    _mechanism_vocab_from_bundle,
    _scrub_reserved_terms_for_prompt,
)
from apps_rg.runtime.validators.unify_bullets_x2 import run_unify_bullets_x2_gates


def test_discover_prior_lane_reserved_signature_terms_reads_sibling_slalom_output(tmp_path: Path) -> None:
    run_root = tmp_path / "full_resume_abc"
    slalom_out = run_root / "lanes" / "slalom_bullets" / "slalom_bullets_output.txt"
    slalom_out.parent.mkdir(parents=True, exist_ok=True)
    slalom_out.write_text(
        "- Architected a bi-temporal enterprise knowledge graph with hybrid semantic-lexical GraphRAG retrieval.\n",
        encoding="utf-8",
    )
    unify_attempt = run_root / "modular_r4" / "sections" / "unify_bullets" / "real" / "p_123456"
    unify_attempt.mkdir(parents=True, exist_ok=True)

    terms = discover_prior_lane_reserved_signature_terms(unify_attempt)
    assert "graphrag" in terms


def test_discover_prior_lane_reserved_signature_terms_reads_latest_successful_pointer(tmp_path: Path) -> None:
    run_root = tmp_path / "full_resume_ptr"
    slalom_attempt = run_root / "modular_r4" / "sections" / "slalom_bullets" / "real" / "p_000111"
    slalom_attempt.mkdir(parents=True, exist_ok=True)
    (slalom_attempt / "slalom_bullets_output.txt").write_text(
        "- Delivered SCADA grid-restoration intelligence and hybrid GraphRAG retrieval.\n",
        encoding="utf-8",
    )
    ptr = run_root / "modular_r4" / "sections" / "slalom_bullets" / "latest_successful_real_run.json"
    ptr.write_text(json.dumps({"artifact_dir": str(slalom_attempt)}), encoding="utf-8")

    unify_attempt = run_root / "modular_r4" / "sections" / "unify_bullets" / "real" / "p_999999"
    unify_attempt.mkdir(parents=True, exist_ok=True)

    terms = discover_prior_lane_reserved_signature_terms(unify_attempt)
    assert "graphrag" in terms


def test_unify_prompt_and_evidence_helpers_exclude_reserved_graphrag() -> None:
    payload = {
        "unify_header": {
            "employer": "Unify Consulting",
            "title": "SVP Engineering, Agentic AI Platforms",
            "location": "Boca Raton, FL",
            "start_date": "2023-02",
            "end_date": "2026-06",
        },
        "selected_fact_plan": {"facts": [{"fact_id": "bul_unify_001", "claim_text": "x"}]},
        "prior_lane_reserved_signature_terms": ["graphrag", "scada"],
    }
    i0 = unify_bullets_i0(payload)
    assert "NEVER emit the term 'GraphRAG' in Unify bullets" in i0
    assert "PRIOR-LANE RESERVED SIGNATURE TERMS" in i0
    assert "graphrag, scada" in i0
    assert "x2_unify_" not in i0

    vocab = _mechanism_vocab_from_bundle(
        {"architecture_scope_signals": ["GraphRAG context-pack grounding", "sandboxed execution", "policy gates"]},
        reserved_terms={"graphrag"},
    )
    assert "GraphRAG" not in vocab
    assert "sandboxed execution" in vocab
    assert "GraphRAG" not in _scrub_reserved_terms_for_prompt("GraphRAG grounding for workflows", {"graphrag"})


def test_unify_x2_blocks_prior_lane_reserved_signature_term_collision() -> None:
    colliding_bullets = [
        {
            "bullet_id": "bul_unify_002",
            "bullet_text": "Built a policy-gated agent execution surface with GraphRAG grounding and replayable audit proof bundles.",
            "has_metric": True,
            "metric_raw": "metric_unify_policy_gated_agent_execution_surface",
            "source_fact_ids": ["fact_engineering_platform_001", "bul_unify_002"],
        }
    ]
    clean_bullets = [
        {
            "bullet_id": "bul_unify_002",
            "bullet_text": "Built a policy-gated agent execution surface with deterministic route policies, human override escalation paths, and replayable audit proof bundles.",
            "has_metric": True,
            "metric_raw": "metric_unify_policy_gated_agent_execution_surface",
            "source_fact_ids": ["fact_engineering_platform_001", "bul_unify_002"],
        }
    ]
    runtime_payload = {"prior_lane_reserved_signature_terms": ["graphrag"]}
    gates_fail = run_unify_bullets_x2_gates(
        bullets=colliding_bullets,
        parsed_output={"bullets": colliding_bullets},
        claim_ledger=[],
        allowed_fact_ids={"bul_unify_002", "fact_engineering_platform_001"},
        jd_text="VP AI leadership",
        runtime_generation_status="REAL_LLM",
        runtime_payload=runtime_payload,
    )
    gate_fail = next(g for g in gates_fail if g.gate_id == "x2_unify_no_prior_lane_signature_term_collision")
    assert gate_fail.pass_ is False
    assert "bul_unify_002:graphrag" in str(gate_fail.failure_reason)

    gates_pass = run_unify_bullets_x2_gates(
        bullets=clean_bullets,
        parsed_output={"bullets": clean_bullets},
        claim_ledger=[],
        allowed_fact_ids={"bul_unify_002", "fact_engineering_platform_001"},
        jd_text="VP AI leadership",
        runtime_generation_status="REAL_LLM",
        runtime_payload=runtime_payload,
    )
    gate_pass = next(g for g in gates_pass if g.gate_id == "x2_unify_no_prior_lane_signature_term_collision")
    assert gate_pass.pass_ is True
