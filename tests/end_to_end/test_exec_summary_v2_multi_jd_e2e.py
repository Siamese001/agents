"""Unmocked 6-JD Multi-Industry End-to-End Benchmark for executive_summary_v2.

Executes real production C0 whole-resume allocation, candidate truth firewall,
executive_summary_v2 deterministic X2 invariants (positive human voice + pinned v4
inanimate-subject negative control), and blind X1D judge prompt rendering across
all 6 canonical JDs without any mocks or synthetic stubs.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RG_ROOT = REPO_ROOT / "resume_graph_engine"
RG_SRC = RG_ROOT / "src"
if str(RG_SRC) not in sys.path:
    sys.path.insert(0, str(RG_SRC))

from apps_rg.runtime.c0.resume_graph_allocation import (  # noqa: E402
    build_whole_resume_graph_allocation,
    validate_resume_graph_allocation_plan,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import row_states_result  # noqa: E402
from apps_rg.runtime.judges.executive_summary_judge_packet import (  # noqa: E402
    build_executive_summary_judge_packet,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.judges.v3_section_judge import render_section_v3_rubric  # noqa: E402
from apps_rg.runtime.sections.executive_summary_v2.evidence_firewall import (  # noqa: E402
    verify_and_compact_fact_slice,
)
from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import (  # noqa: E402
    evaluate_executive_summary_v2_x2,
)
from tools.audit_resume_fact_provenance import audit_fact_provenance  # noqa: E402

TARGETING_DIR = RG_SRC / "apps_rg" / "config" / "targeting"

SIX_CANONICAL_JDS: tuple[dict[str, Any], ...] = (
    {
        "case_id": "truist_fde",
        "company": "Truist Financial Corporation",
        "role": "Head of Forward Deployed Engineering",
        "jd_file": "truist_head_forward_deployed_engineering_jd.txt",
        "brief_file": "truist_head_forward_deployed_engineering_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "citi_ai_strategy",
        "company": "Citigroup",
        "role": "Head of AI Strategy",
        "jd_file": "citi_head_of_ai_strategy_jd.txt",
        "brief_file": "citi_head_of_ai_strategy_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "anthropic_partnerships",
        "company": "Anthropic",
        "role": "Manager, Applied AI Architecture & Partnerships",
        "jd_file": "anthropic_manager_applied_ai_architecture_partnerships_jd.txt",
        "brief_file": "anthropic_manager_applied_ai_architecture_partnerships_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "brown_brown_insurance",
        "company": "Brown & Brown",
        "role": "SVP IT Strategy & Innovation",
        "jd_file": "brown_brown_svp_it_strategy_innovation_jd.txt",
        "brief_file": "brown_brown_svp_it_strategy_innovation_briefing.md",
        "is_insurance": True,
    },
    {
        "case_id": "neo4j_vp_product",
        "company": "Neo4j",
        "role": "VP Product Management, Agentic AI",
        "jd_file": "neo4j_vp_product_management_agentic_ai_jd.txt",
        "brief_file": "neo4j_vp_product_management_agentic_ai_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "invesco_advanced_eng",
        "company": "Invesco",
        "role": "Global Head of Advanced Engineering",
        "jd_file": "invesco_global_head_advanced_engineering_jd.txt",
        "brief_file": "invesco_global_head_advanced_engineering_briefing.md",
        "is_insurance": False,
    },
)

PINNED_V4_ROBOTIC_DRAFT = (
    "Agentic AI and enterprise platform engineering leader who builds governed multi-agent architectures "
    "and converts prototype workflows into audited, production-grade software. "
    "Platform ownership covered a multi-layer agentic control plane with deterministic route policy and "
    "sandboxed tool execution, generating $22M in IP-led platform revenue across 14 enterprise accounts. "
    "Fail-closed validation meshes enforced 100% deterministic gate conformance across multi-agent RAG "
    "workflows, and reusable cloud, Confluent Kafka, and AI accelerators cut solution design cycle time "
    "35% and lifted renewals 24%. "
    "Field delivery scaled a 45-engineer architecture organization across regulated financial portfolios, "
    "cutting release rollback rates 38% and lifting architectural reuse 48%."
)


def test_fact_graph_truth_firewall_zero_agent_synthesis_e2e() -> None:
    report = audit_fact_provenance(REPO_ROOT)
    assert report["status"] == "PASS"
    assert report["graph_presence_count"] == 0
    assert report["counts"]["quarantined_unverified_synthetic_metrics"] >= 20
    assert report["violations"] == []


@pytest.mark.parametrize("semantic", [False, True], ids=["semantic_match_off", "semantic_match_on"])
@pytest.mark.parametrize("case", SIX_CANONICAL_JDS, ids=[c["case_id"] for c in SIX_CANONICAL_JDS])
def test_six_jd_multi_industry_allocation_truth_firewall_and_v2_gates_e2e(
    monkeypatch: pytest.MonkeyPatch, case: dict[str, Any], semantic: bool
) -> None:
    # The semantic match decides the summary's fourth claim, so the test sets it and never inherits it.
    if semantic and not (RG_ROOT / "artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite").is_file():
        pytest.skip(reason="the generated skills graph the semantic match reads is not in this checkout")
    for name in ("APPS_RG_EMBEDDING_ENABLED", "EMBEDDING_ENABLED"):
        monkeypatch.setenv(name, "1" if semantic else "0")
    monkeypatch.delenv("CHROMA_PERSIST_DIR", raising=False)  # set by another test, it refuses a run without the match
    jd_text = (TARGETING_DIR / case["jd_file"]).read_text(encoding="utf-8")
    brief_text = (TARGETING_DIR / case["brief_file"]).read_text(encoding="utf-8")

    bundle = build_whole_resume_graph_allocation(
        repo_root=RG_ROOT,
        target_role=case["role"],
        jd_text=jd_text,
        briefing_text=brief_text,
    )
    plan = bundle["allocation_plan"]
    assert validate_resume_graph_allocation_plan(plan) == []
    assert plan["uniqueness_receipt"]["pass"] is True

    exec_rows = [r for r in plan["assignments"] if r["section_id"] == "executive_summary"]
    assert len(exec_rows) >= 3

    if semantic:
        assert plan["jd_requirement_coverage"]["status"] == "active"
        # A line the summary leaves unmet is named with every section that covers it, the job intros included.
        for line in plan["jd_requirement_coverage"]["executive_summary"]["unmet_requirements"]:
            picking = {
                r["section_id"] for r in plan["assignments"] if line["requirement_id"] in (r.get("jd_requirement_ids") or ())
            }
            assert picking <= set(line["covered_by_sections"])
    fourth = next((r for r in exec_rows if r["claim_unit_id"] == "executive_summary:claim:04"), None)
    assert fourth is None or row_states_result(fourth), f"a fourth claim without a result on {case['case_id']}"
    lanes = {str(r.get("employer_lane") or "") for r in exec_rows}
    assert "ey" not in lanes, f"EY leaked into executive_summary on {case['case_id']}"
    if case["is_insurance"]:
        # Routing reads the job description only, and this one states no insurance duty, so the
        # insurance work is told in its own role's bullets rather than required in the summary.
        insurtech = [r for r in plan["assignments"] if r["section_id"] == "insurtech_bullets"]
        assert insurtech and all(str(r["root_id"]).startswith("reb_insurtech_") for r in insurtech)
    else:
        assert "insurtech" not in lanes, f"InsurTech leaked into non-insurance JD {case['case_id']}"

    from apps_rg.runtime.sections.graph_role_episode_selector import (
        build_selected_graph_evidence_plan_for_section,
    )

    comp_plan, _comp_trace, _comp_audit = build_selected_graph_evidence_plan_for_section(
        repo_root=RG_SRC,
        section_id="competencies",
        target_role=case["role"],
        jd_text=jd_text,
        briefing_text=brief_text,
    )
    comp_items = list(comp_plan.get("facts") or [])
    assert len(comp_items) == 8, f"competencies graph evidence plan expected 8 facts on {case['case_id']}, got {len(comp_items)}"
    assert comp_plan.get("graph_evidence_depth_status") == "judge_grade", f"competencies depth insufficient on {case['case_id']}: {comp_plan.get('graph_evidence_depth_report')}"
    assert all(bool(it.get("selected_metric_ids")) for it in comp_items), (
        f"0-metric thin root leaked into competencies on {case['case_id']}: "
        f"{[it.get('role_episode_bundle_id') for it in comp_items if not it.get('selected_metric_ids')]}"
    )

    raw_facts = [
        {
            "fact_id": str(r.get("root_id") or r.get("fact_id") or ""),
            "employer_lane": str(r.get("employer_lane") or ""),
            "claim_text": str(r.get("root_claim_text") or r.get("root_bundle_theme") or ""),
            "metric_raw": str(r.get("metric_text") or f"{r.get('metric_value')} {r.get('metric_unit')}").strip(),
            "approved": True,
            "support_level": "verified_base_resume",
            "section_eligibility": ["executive_summary"],
        }
        for r in exec_rows
    ]
    allowed_ids = {f["fact_id"] for f in raw_facts if f["fact_id"]}
    compact, verified_nums, verified_corpus = verify_and_compact_fact_slice(
        {"facts": raw_facts},
        allowed_ids,
        {"facts": {"summary": "20+ years scaling enterprise cloud and AI platforms."}},
    )
    assert len(compact) >= 3
    blob = json.dumps(compact).lower()
    for banned in ("confluent", "kafka", "24% renewal", "48%", "38%"):
        assert banned not in blob, f"Quarantined token {banned!r} leaked on {case['case_id']}"

    fids = sorted(allowed_ids)[:3]
    # Every plan gives the summary one verified scale statement: the Unify team and its revenue (operator decision of
    # 12/22/2026; the 105-person team stays in the Slalom section), or the partner channel and its revenue.
    assert "reb_slalom_engineering_practice_leadership" not in allowed_ids
    scale_sentences = {
        "reb_unify_platform_commercialization_leadership": "Scaled the engineering organization from 8 to 28 around reusable agentic IP, generating $22M in revenue.",
        "reb_unify_partner_channel_cosell": "Generated $3M in partner-derived revenue from a global AI channel program, pairing cloud alliances with joint solution blueprints.",
    }
    scale_id = next((rid for rid in scale_sentences if rid in allowed_ids), "")
    assert scale_id, f"no verified leadership-scale work in the summary on {case['case_id']}"
    s1 = "Enterprise AI and platform engineering executive with 20+ years scaling governed cloud and multi-agent architectures into enterprise production."
    s2 = "Productized reusable agentic orchestration and deterministic validation blueprints across regulated enterprise accounts, accelerating solution delivery and executive adoption."
    s3 = "Partnered with C-suite technology leaders to modernize data platforms with strict auditability."
    s4 = scale_sentences[scale_id]
    positive_human_draft = f"{s1} {s2} {s3} {s4}"
    pos_ledger = [
        {"claim_text": s1, "source_fact_ids": [fids[0]]},
        {"claim_text": s2, "source_fact_ids": [fids[1 % len(fids)]]},
        {"claim_text": s3, "source_fact_ids": [fids[2 % len(fids)]]},
        {"claim_text": s4, "source_fact_ids": [scale_id]},
    ]
    pos_gates = evaluate_executive_summary_v2_x2(
        resume_display_text=positive_human_draft,
        claim_ledger=pos_ledger,
        parsed_output={"resume_display_text": positive_human_draft, "claim_ledger": pos_ledger, "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False}},
        allowed_fact_ids=allowed_ids,
        verified_numbers=verified_nums | frozenset({"20"}),
        verified_corpus_lower=verified_corpus + " 20+ years",
        target_company=case["company"],
        jd_text=jd_text,
    )
    failed_pos = [g["gate_id"] for g in pos_gates if not g["pass"]]
    assert failed_pos == [], f"Positive human draft failed X2 on {case['case_id']}: {failed_pos}"

    neg_gates = evaluate_executive_summary_v2_x2(
        resume_display_text=PINNED_V4_ROBOTIC_DRAFT,
        claim_ledger=pos_ledger + [{"claim_text": "s4", "source_fact_ids": [fids[0]]}],
        parsed_output={"resume_display_text": PINNED_V4_ROBOTIC_DRAFT},
        allowed_fact_ids=allowed_ids,
        verified_numbers=verified_nums,
        verified_corpus_lower=verified_corpus,
        target_company=case["company"],
        jd_text=jd_text,
    )
    neg_by_id = {g["gate_id"]: g for g in neg_gates}
    assert neg_by_id["x2_v2_no_inanimate_subject_openers"]["pass"] is False
    assert neg_by_id["x2_v2_zero_unverified_numbers"]["pass"] is False
    assert neg_by_id["x2_v2_zero_unverified_vendors_or_employers"]["pass"] is False

    packet = build_executive_summary_judge_packet(
        resume_display_text=positive_human_draft,
        claim_ledger=pos_ledger,
        allowed_fact_packet=raw_facts,
        allowed_fact_ids=allowed_ids,
        target_title=case["role"],
        target_company=case["company"],
        jd_text=jd_text,
        briefing_text=brief_text,
        parsed_output={"resume_display_text": positive_human_draft},
        repo_root=RG_SRC,
    )
    rendered = render_judge_prompt_from_packet(packet)
    assert "DETERMINISTIC_GATE_SUMMARY" not in rendered
    assert render_section_v3_rubric("executive_summary").strip() in rendered


def test_ibm_narrative_banking_companion_never_injects_unsupported_aws_and_trace_preserves_artifact_dir_e2e(
    tmp_path: Path,
) -> None:
    """Pinned unmocked regression for find-7221c40b8d99 (zero post-LLM unsupported AWS splice + CLI run_dir trace)."""
    from agents.observability.trace_collector import RunTraceCollector, build_run_trace
    from apps_eval.online_grader import grade_run_trace
    from apps_rg.runtime.sections.ibm_narrative_lane import (
        _cosine_echo_diagnostic_summary,
        normalize_parsed_output,
    )
    from apps_rg.runtime.validators.ibm_narrative_x2 import (
        ibm_narrative_mechanism_support_observation,
    )

    banking_companion = (
        "- bul_ibm_001: Architected enterprise NLP and ML decision-support pipelines translating unstructured regulatory and risk signals with data lineage across banking and insurance institutions to deliver explainable AI/ML anomaly and risk models for compliance officers that reduced false positives by 20%.\n"
        "- bul_ibm_002: Directed enterprise decision-support data models and executive BI views connecting cloud modernization programs to operating decisions by establishing traceable M&A technology-integration synergy and risk-model consolidation across a $1B regulated financial portfolio.\n"
        "- bul_ibm_003: Led technical discovery and pre-sales solution mapping for enterprise financial-services pursuits across cloud, data, and AI modernization accounts through C-suite architecture and ROI alignments that drove $10M in net-new revenue.\n"
        "- bul_ibm_004: Delivered ML-enabled cognitive scenario intelligence and risk stress-testing analytics for financial institutions, translating complex scenario outputs into governed executive portfolio decisions, delivering 100% audit-traceable CCAR and Basel III risk-scenario lineage unified across 3 banking business units.\n"
        "- bul_ibm_005: Engineered DevSecOps release resilience and automated security guardrails for regulated financial institutions, delivering 100% automated CI/CD security release-gate scanning across regulated banking pipelines (sustaining 99.9% production uptime).\n"
    )
    raw_llm_output = {
        "narrative_sentence": (
            "Anchored governed decision-support modernization at IBM through traceable data lineage, "
            "executive operating visibility, and secure release discipline, establishing a repeatable path "
            "from complex financial risk signals to accountable business action across regulated institutions."
        ),
        "claim_ledger": [
            {
                "claim_text": "Anchored governed decision-support modernization at IBM through traceable data lineage",
                "source_fact_ids": ["bul_ibm_001", "bul_ibm_002"],
            },
            {
                "claim_text": "establishing a repeatable path from complex financial risk signals to accountable business action across regulated institutions",
                "source_fact_ids": ["bul_ibm_002", "bul_ibm_004"],
            },
        ],
    }

    normalized_live = normalize_parsed_output(
        raw_llm_output,
        {"selected_fact_plan": {"facts": []}},
        banking_companion,
        allow_echo_repair=False,
    )
    assert normalized_live is not None
    assert "aws" not in normalized_live["narrative_sentence"].lower()
    live_mech = ibm_narrative_mechanism_support_observation(
        normalized_live["narrative_sentence"],
        normalized_live["claim_ledger"],
        banking_companion,
    )
    assert live_mech["unsupported_mechanisms"] == []

    diag = _cosine_echo_diagnostic_summary(
        normalized_live["narrative_sentence"],
        [ln.strip() for ln in banking_companion.splitlines() if ln.strip()],
    )
    assert diag.startswith("max_cosine=")
    assert "OVERLAP_ENGINE_PASS" in diag
    echoed = _cosine_echo_diagnostic_summary(
        banking_companion.splitlines()[1].split(": ", 1)[1],
        [ln.strip() for ln in banking_companion.splitlines() if ln.strip()],
    )
    assert "OVERLAP_ENGINE_PASS" not in echoed, "a narrative that copies a bullet is reported"

    normalized_offline = normalize_parsed_output(
        {
            "narrative_sentence": "Anchored governed cloud transformation at IBM, establishing governance foundations across banking accounts.",
            "claim_ledger": [{"claim_text": "Anchored governed cloud transformation at IBM", "source_fact_ids": ["bul_ibm_002"]}],
        },
        {"selected_fact_plan": {"facts": []}},
        banking_companion,
        allow_echo_repair=True,
    )
    assert normalized_offline is not None
    offline_mech = ibm_narrative_mechanism_support_observation(
        normalized_offline["narrative_sentence"],
        [{"source_fact_ids": ["bul_ibm_001", "bul_ibm_002", "bul_ibm_004"]}],
        banking_companion,
    )
    assert offline_mech["unsupported_mechanisms"] == []

    collector = RunTraceCollector(
        traces_path=tmp_path / "run_traces.jsonl",
        cursor_path=tmp_path / "cursor.json",
    )
    simulated_cli_result = {
        "run_id": "apps-rg-e2e-pin-001",
        "status": "SUCCESS",
        "artifact_dir": str(tmp_path / "full_resume_pin_001"),
        "outcome_label": "GOVERNED_PRODUCT_AUTHORIZED",
        "x3_disposition": "X3D_ALLOW_FINISH",
    }
    run_dir_str = str(simulated_cli_result.get("artifact_dir") or simulated_cli_result.get("run_dir") or "")
    trace = build_run_trace(
        app_id="apps_rg",
        run_id=simulated_cli_result["run_id"],
        session_id="e2e-pin",
        terminal_status="PASS",
        raw_input={"target_company": "Truist Financial Corporation"},
        output_summary={
            "run_dir": run_dir_str,
            "outcome_label": simulated_cli_result["outcome_label"],
        },
        gate_outcomes={
            "status": simulated_cli_result["status"],
            "outcome_label": simulated_cli_result["outcome_label"],
            "x3_disposition": simulated_cli_result["x3_disposition"],
        },
    )
    collector.emit(trace)
    drained = collector.drain_new_traces()
    assert len(drained) == 1
    assert drained[0].output_summary["run_dir"].endswith("full_resume_pin_001")
    grade = grade_run_trace(drained[0])
    assert grade.passed is True

