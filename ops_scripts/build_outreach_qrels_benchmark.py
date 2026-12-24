#!/usr/bin/env python3
"""Materialize the dedicated Agents · Outreach prospect-bottleneck QRELS benchmark & 50-query queue.

Unlike Resume QRELS (which verifies past employer/role accuracy), Outreach QRELS evaluates
whether retrieved Career Knowledge Graph proof transfers across companies to solve an
external prospect's executive, commercial, risk, or platform bottleneck.

Executes real local neural BGE-M3 multi-head encoding + 4-channel TREC Depth-10 union
pooling over `external_eligible=1` `semantic_unit` records in `augmented_skills_graph.sqlite`,
materializes `data/qrels/outreach_*` files without modifying `data/qrels/resume_*` grades.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
RG_SRC = REPO_ROOT / "resume_graph_engine" / "src"
# Same order as infrastructure/config/core_governance_paths.py (not importable yet: sys.path is set below).
CORE_GOV_MCP = Path(
    os.environ.get("CORE_GOVERNANCE_MCP_DIR")
    or (
        Path(os.environ["CORE_GOVERNANCE_PLUGIN_ROOT"]) / "mcp"
        if os.environ.get("CORE_GOVERNANCE_PLUGIN_ROOT", "").strip()
        else Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "mcp"
    )
)
for _p in (str(RG_SRC), str(REPO_ROOT), str(CORE_GOV_MCP)):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

from apps_eval.qrels.qrels_blind_grader import compute_grader_source_sha256  # noqa: E402
from apps_eval.qrels.trec_pooling import (  # noqa: E402
    audit_cosine_stratification,
    build_trec_depth_k_query_pool,
    compute_pre_grading_dominance_audit,
)
from apps_rg.runtime.bge_multi_head import (  # noqa: E402
    encode_texts_bge_m3_multi_head,
    resolve_local_bge_m3_model_dir,
)
from apps_rg.runtime.quad_graph_retriever import QuadGraphHybridRetriever  # noqa: E402
from ops_scripts.build_qrels_benchmark import (  # noqa: E402
    QRELS_MAX_RECORD_REUSE,
    _count_ledger_labels,
    _extract_quad_channel_rankings_from_head,
    _load_semantic_unit_catalog,
    _merge_changed_wording_archive,
    _percentile,
    _resolve_live_anchor_unit_id,
    _resolve_sqlite_path,
    _write_changed_wording_archive,
    migrate_verified_human_labels,
)
from qrels_rigor_engine import (  # noqa: E402
    populate_hitl_qrels_queue_from_pool,
    validate_query_set_rigor,
    verify_qrels_mutual_exclusivity,
)

# 7 near-domain unanswerable prospect probes (5 in dev+calibration for 50-query queue + 2 in final_holdout).
# Plausible enterprise executive asks with zero grounded match in candidate career corpus.
_OUTREACH_NEGATIVE_PROBES: tuple[tuple[str, str, str, str], ...] = (
    ("oq_neg_01", "otopic_neg_01_defense_fedramp", "dev", "How can our aerospace defense unit clear FedRAMP High authorization on Azure Government air-gapped enclaves?"),
    ("oq_neg_02", "otopic_neg_02_retail_pos_edges", "dev", "How do we stabilize brick-and-mortar grocery store point-of-sale checkout kiosks during peak holiday traffic?"),
    ("oq_neg_03", "otopic_neg_03_hospital_epic_hl7", "dev", "Which Epic EHR clinical HL7 FHIR interoperability pipeline fixes surgical scheduling delays across regional hospitals?"),
    ("oq_neg_04", "otopic_neg_04_adtech_bid_rtb", "calibration", "How can a mobile gaming publisher cut sub-ten-millisecond real-time programmatic ad bidding timeout rates?"),
    ("oq_neg_05", "otopic_neg_05_workday_payroll", "calibration", "How do we automate European Union statutory payroll tax filings inside a legacy Workday HCM deployment?"),
    ("oq_neg_06", "otopic_neg_06_fab_litho_yield", "final_holdout", "How can semiconductor wafer fabs use EUV lithography defect metrology to improve cleanroom die yield?"),
    ("oq_neg_07", "otopic_neg_07_auto_erp_cutover", "final_holdout", "Which SAP S/4HANA plant-floor MES cutover governance prevents Tier-1 automotive assembly halts?"),
)

# 58 answerable external-prospect bottleneck queries (45 unique dev+calibration topics + 13 holdout queries):
# zero candidate employer names in prospect framing, zero numeric giveaways.
_OUTREACH_PROSPECT_SPECS: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    # --- TIER 1: Prospect Paraphrase Invariance Clusters (5 topics x 3 persona voices = 15 queries) ---
    ("oq_t1_01a", "otopic_t1_01_pod_scale", "dev", "tier1_paraphrase_cluster", "cfo_exec", "engagement_episode:4deb0471020a5405", "A VP of Engineering struggles to keep a large engineering and data organization aligned with client commitments and new sales at an energy utility — what unified leadership model transfers here?"),
    ("oq_t1_01b", "otopic_t1_01_pod_scale", "dev", "tier1_paraphrase_cluster", "engineering", "engagement_episode:4deb0471020a5405", "How should an enterprise delivery leader run a large group of software engineers and data leaders while also owning client relationships and pipeline?"),
    ("oq_t1_01c", "otopic_t1_01_pod_scale", "dev", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:4deb0471020a5405", "large-scale engineering and data team leadership utility client accountability delivery plus sales pipeline"),

    ("oq_t1_02a", "otopic_t1_02_lab_to_prod", "dev", "tier1_paraphrase_cluster", "cto_exec", "engagement_episode:b76ea5b09297acc4", "A Fortune 500 CTO sees generative AI pilots stall in proof-of-concept purgatory — what standardized delivery lifecycle cuts lab-to-production friction?"),
    ("oq_t1_02b", "otopic_t1_02_lab_to_prod", "dev", "tier1_paraphrase_cluster", "engineering", "engagement_episode:b76ea5b09297acc4", "What intake, validation, monitoring, and release-readiness gates move experimental AI workflows reliably into regulated production?"),
    ("oq_t1_02c", "otopic_t1_02_lab_to_prod", "dev", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:b76ea5b09297acc4", "standardizing AI solution delivery lifecycle cutting lab-to-production deployment cycle"),

    ("oq_t1_03a", "otopic_t1_03_cfo_roi", "calibration", "tier1_paraphrase_cluster", "cfo_exec", "engagement_episode:f44bb02511783837", "How can an enterprise platform leader win CFO approval for cloud modernization when legacy technical-debt budgets face freeze risk?"),
    ("oq_t1_03b", "otopic_t1_03_cfo_roi", "calibration", "tier1_paraphrase_cluster", "engineering", "engagement_episode:f44bb02511783837", "What business case built on workload economics justifies migrating mission-critical legacy systems to AWS?"),
    ("oq_t1_03c", "otopic_t1_03_cfo_roi", "calibration", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:f44bb02511783837", "cloud migration business case workload economics legacy database replatforming"),

    ("oq_t1_04a", "otopic_t1_04_hyperscaler_cosell", "calibration", "tier1_paraphrase_cluster", "alliance_exec", "engagement_episode:caa3cce2e8293b56", "A Head of Cloud Alliances wants partner field teams to co-sell enterprise AI solutions instead of sitting at executive demos — what field acceleration motion proves impact?"),
    ("oq_t1_04b", "otopic_t1_04_hyperscaler_cosell", "calibration", "tier1_paraphrase_cluster", "engineering", "engagement_episode:caa3cce2e8293b56", "How do joint co-sell motions with cloud hyperscalers and reusable solution accelerators shorten client adoption timelines?"),
    ("oq_t1_04c", "otopic_t1_04_hyperscaler_cosell", "calibration", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:caa3cce2e8293b56", "hyperscaler partnership co-sell alliance solutions reusable AI accelerators faster client adoption"),

    ("oq_t1_05a", "otopic_t1_05_eval_mesh", "final_holdout", "tier1_paraphrase_cluster", "cto_exec", "engagement_episode:1dc6cf482b7719df", "A Chief Risk Officer blocks LLM deployment over unverified hallucinations — what deterministic validation mesh and audit lineage unlock sign-off?"),
    ("oq_t1_05b", "otopic_t1_05_eval_mesh", "final_holdout", "tier1_paraphrase_cluster", "engineering", "engagement_episode:1dc6cf482b7719df", "How do outcome-based evaluation harnesses and fine-grained execution lineage verify that enterprise AI agents reach the right result?"),
    ("oq_t1_05c", "otopic_t1_05_eval_mesh", "final_holdout", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:1dc6cf482b7719df", "deterministic AI evaluation harnesses fail-closed validation audit traceability"),

    # --- DEV ANSWERABLE PROSPECT BOTTLENECK QUERIES (unique topics -> needed for 50-query queue) ---
    ("oq_d01", "otopic_d01_devsecops_rel", "dev", "tier2_cross_domain_orthogonal", "cto_exec", "engagement_episode:52c702a7b6eb3d09", "A bank VP of Platform Engineering suffers release outages after security audit failures — what automated DevSecOps resilience model reduces deployment defects?"),
    ("oq_d02", "otopic_d02_decision_engine", "dev", "tier2_cross_domain_orthogonal", "strategy_exec", "engagement_episode:1ac5fd2908284d26", "A C-suite transformation lead struggles with slow ad-hoc strategic vendor evaluations — what multi-perspective decision engine sharpens executive rigor?"),
    ("oq_d03", "otopic_d03_ip_productize", "dev", "tier2_cross_domain_orthogonal", "ceo_exec", "engagement_episode:9e888416a01b4cf2", "A consulting practice head wants to turn bespoke client AI projects into repeatable high-margin software assets — what IP productization proof transfers?"),
    ("oq_d04", "otopic_d04_soc2_cloud_ai", "dev", "tier2_cross_domain_orthogonal", "ciso_exec", "engagement_episode:325cad61d34173a4", "A regulated carrier CISO hesitates to move underwriting data into cloud analytics — what SOC 2 security boundary accelerates auditor approval?"),
    ("oq_d05", "otopic_d05_reg_aws_mod", "dev", "tier2_cross_domain_orthogonal", "cio_exec", "engagement_episode:33741e16d3943a51", "An enterprise bank CIO needs to move regulated workloads off constrained on-premise platforms onto AWS without losing uptime or compliance alignment — what cloud-native reference architecture fits?"),
    ("oq_d06", "otopic_d06_ml_exec_bi", "dev", "tier2_cross_domain_orthogonal", "cdo_exec", "engagement_episode:345aef7d33756e6a", "A financial services executive complains that data science models sit unused by business operators — how do decision-support workflows close that gap?"),
    ("oq_d07", "otopic_d07_partner_gtm", "dev", "tier2_cross_domain_orthogonal", "cro_exec", "engagement_episode:352cdad1256e89c1", "A commercial channel VP sees low attach rates from generalist consulting reps — how do joint solution blueprints and partner co-sell motions grow pipeline?"),
    ("oq_d08", "otopic_d08_lean_mod_ctr", "dev", "tier2_cross_domain_orthogonal", "vp_eng", "engagement_episode:3c7d61c89cbe81d2", "A mid-market CTO has fixed transformation capital and cannot afford runaway multi-year consulting spend — what lean high-discipline delivery model proves control?"),
    ("oq_d09", "otopic_d09_multimodal_sow", "dev", "tier2_cross_domain_orthogonal", "vp_ops", "engagement_episode:4c60ce8fa2a22610", "An energy utility operations director has staff manually cataloging power generation assets from images — what visual intelligence platform automates asset extraction and ingestion?"),
    ("oq_d10", "otopic_d10_charter_pdlc", "dev", "tier2_cross_domain_orthogonal", "coo_exec", "engagement_episode:4e0a4f5776f5d501", "An enterprise AI steering committee sees each business line building agents its own way — what AI delivery lifecycle framework and shared architecture standards bring consistency?"),
    ("oq_d11", "otopic_d11_uw_high_avail", "dev", "tier2_cross_domain_orthogonal", "vp_eng", "engagement_episode:97441afa6ac02108", "A specialty insurer loses broker quotes when legacy policy platforms time out at peak volume — how can high-availability architecture fix turnaround?"),
    ("oq_d12", "otopic_d12_reg_lineage", "dev", "tier2_cross_domain_orthogonal", "cro_exec", "engagement_episode:66a87fdb28c2cfdf", "A banking chief data officer faces regulatory citations over inconsistent capital metrics across subsidiaries — what centralized lineage model restores audit trust?"),
    ("oq_d13", "otopic_d13_founder_gtm", "dev", "tier2_cross_domain_orthogonal", "ceo_exec", "engagement_episode:5d0108ccb815430d", "A growth-stage B2B founder needs technical credibility to close initial regulated enterprise logos — what founder-led discovery motion wins first deals?"),
    ("oq_d14", "otopic_d14_dist_cloud", "dev", "tier2_cross_domain_orthogonal", "vp_infra", "engagement_episode:872521748343bbfe", "A data platform architect needs dependable enterprise pipelines feeding a Lakehouse alongside AI services — what distributed microservices architecture keeps the execution layer highly available?"),
    ("oq_d15", "otopic_d15_runtime_gov", "dev", "tier2_cross_domain_orthogonal", "vp_eng", "engagement_episode:6136445d1f6cc4bb", "An AI engineering director worries autonomous workflows will corrupt production state — what deterministic rollback and policy control plane keeps agents safe?"),
    ("oq_d16", "otopic_d16_ctrl_plane", "dev", "tier2_cross_domain_orthogonal", "cto_exec", "engagement_episode:66b22d32aa0665d1", "A VP of AI Platform struggles with ungrounded LLM answers across regulated knowledge bases — how does GraphRAG routing prevent fabricated claims?"),
    ("oq_d17", "otopic_d17_value_real", "dev", "tier2_cross_domain_orthogonal", "csm_exec", "engagement_episode:3bc1e30c4b12f733", "An enterprise software vendor sees flat expansion on shelfware cloud seats — how can client value-realization scorecards unlock renewals?"),
    ("oq_d18", "otopic_d18_nlp_compliance", "dev", "tier2_cross_domain_orthogonal", "cco_exec", "engagement_episode:6899c8231f0d0816", "A compliance team is buried under manual review of multi-hundred-page regulatory filings — what NLP document intelligence pipeline compresses review cycles?"),
    ("oq_d19", "otopic_d19_legacy_core", "dev", "tier2_cross_domain_orthogonal", "cio_exec", "engagement_episode:5045fab91928cb33", "A carrier CIO wants to modernize monolithic policy and claims rules without a risky big-bang rewrite — how do configurable domain templates de-risk exit?"),
    ("oq_d20", "otopic_d20_acoustic_priv", "dev", "tier2_cross_domain_orthogonal", "ciso_exec", "engagement_episode:83dd943baa0b9ee5", "A healthcare or financial executive bans cloud meeting bots over client confidentiality — how can private local audio intelligence provide live guidance?"),

    # --- CALIBRATION ANSWERABLE PROSPECT BOTTLENECK QUERIES (unique topics -> needed for 50-query queue) ---
    ("oq_c01", "otopic_c01_dep_graph", "calibration", "tier2_cross_domain_orthogonal", "vp_eng", "engagement_episode:83fb8872b56b61c1", "An engineering VP cannot gauge blast radius across tangled microservice repositories before major upgrades — what dependency-graph intelligence cuts risk?"),
    ("oq_c02", "otopic_c02_a2a_orchest", "calibration", "tier2_cross_domain_orthogonal", "cto_exec", "engagement_episode:8fbdf1dd08628564", "A technology leader needs specialized AI agents across data, policy, and drafting teams to collaborate reliably — what typed multi-agent protocol applies?"),
    ("oq_c03", "otopic_c03_bi_exec_link", "calibration", "tier2_cross_domain_orthogonal", "cfo_exec", "engagement_episode:6e35fd859d95ab01", "A CFO sees engineering modernization spend disconnected from P&L visibility — what shared financial-operational data model gives near-real-time decision tracking?"),
    ("oq_c04", "otopic_c04_governed_pdlc", "calibration", "tier2_cross_domain_orthogonal", "vp_platform", "engagement_episode:9b8c4ee38d165044", "A VP of Developer Experience wants autonomous coding governance without slowing release velocity — what layered agent platform with automated readiness gates works?"),
    ("oq_c05", "otopic_c05_finserv_gov", "calibration", "tier2_cross_domain_orthogonal", "cro_exec", "engagement_episode:a957a7264b101a8d", "A bank model-risk committee demands explainability and automated audit checkpoints before clearing generative AI workflows — how can governance councils certify readiness?"),
    ("oq_c06", "otopic_c06_rt_pricing_bi", "calibration", "tier2_cross_domain_orthogonal", "vp_actuary", "engagement_episode:afdda99ca8293647", "An underwriting executive awaits weeks for pricing loss-ratio analytics from batch tables — how does real-time streaming BI sharpen underwriting speed?"),
    ("oq_c07", "otopic_c07_aws_workshops", "calibration", "tier2_cross_domain_orthogonal", "gtm_lead", "engagement_episode:1a8c87c7ce5b9e42", "A technical sales director faces stalled mid-funnel enterprise pilots — what executive architecture workshop and validation blueprint shortens sales cycles?"),
    ("oq_c08", "otopic_c08_bcbs239_erm", "calibration", "tier2_cross_domain_orthogonal", "cro_exec", "engagement_episode:27010dc83d69fa50", "A global bank fails external Basel risk-data aggregation audits across silos — what three-lines-of-defense ERM operating model closes supervisory gaps?"),
    ("oq_c09", "otopic_c09_policy_aws_core", "calibration", "tier2_cross_domain_orthogonal", "cio_exec", "engagement_episode:c77ea8430f8d5281", "An insurer CTO wants zero-rollback cloud cutovers while retiring legacy relational databases — what staged cloud migration blueprint protects uptime?"),
    ("oq_c10", "otopic_c10_si_isv_cosell", "calibration", "tier2_cross_domain_orthogonal", "alliance_vp", "engagement_episode:e359557547175434", "A cloud ISV partner chief struggles to win joint financial-services deals through system integrators — what co-sell offering architecture closes multi-party pursuits?"),
    ("oq_c11", "otopic_c11_guidewire_saas", "calibration", "tier2_cross_domain_orthogonal", "vp_tech", "engagement_episode:e81a4da720986825", "An insurance carrier modernizing policy administration needs real-time cloud integrations without breaking claims SLAs — what decoupled Guidewire pattern helps?"),
    ("oq_c12", "otopic_c12_bitemporal_kg", "calibration", "tier2_cross_domain_orthogonal", "cdo_exec", "engagement_episode:faa821ef598b3b31", "An enterprise knowledge team struggles with stale, conflicting facts across evolving strategy documents — how does a bi-temporal knowledge graph preserve truth over time?"),
    ("oq_c13", "otopic_c13_ccar_stress", "calibration", "tier2_cross_domain_orthogonal", "treasurer", "metric_outcome_story:e3d8144a8843af4b", "A treasury team takes days to recompute stress-testing scenarios during market volatility — how do HPC microservices accelerate capital validation?"),
    ("oq_c14", "otopic_c14_credit_default", "calibration", "tier2_cross_domain_orthogonal", "risk_vp", "metric_outcome_story:1cb65bc905370816", "A commercial lender faces rising credit default losses from static underwriting scorecards — how can dynamic risk profiling improve portfolio safety?"),
    ("oq_c15", "otopic_c15_sf_arr_scoring", "calibration", "tier2_cross_domain_orthogonal", "cro_exec", "metric_outcome_story:32122ea5796a3616", "A B2B revenue leader struggles with noisy CRM forecasts and scattered rep prioritization — how can AI account-scoring models concentrate seller focus on winnable pipeline?"),
    ("oq_c16", "otopic_c16_usage_renewal", "calibration", "tier2_cross_domain_orthogonal", "cfo_exec", "metric_outcome_story:f2e10d1886249d8d", "A SaaS executive sees enterprise customers churn when seat pricing fails to match AI consumption — what usage-based licensing model strengthens annual renewals?"),
    ("oq_c17", "otopic_c17_confluent_rt", "calibration", "tier2_cross_domain_orthogonal", "vp_data", "metric_outcome_story:063d5be8061718c1", "A bank engineering head battles nightly batch risk jobs missing morning trading windows — how do streaming event pipelines deliver real-time risk visibility?"),
    ("oq_c18", "otopic_c18_fraud_fp", "calibration", "tier2_cross_domain_orthogonal", "risk_vp", "metric_outcome_story:d88d05e283f3e213", "A financial compliance ops lead gets overwhelmed by false-positive transaction alerts — what ML anomaly-detection refinement reduces noise?"),
    ("oq_c19", "otopic_c19_post_ma_risk", "calibration", "tier2_cross_domain_orthogonal", "cio_exec", "metric_outcome_story:345ae0279aff52db", "An acquiring financial firm inherits overlapping risk models and fragmented governance after an acquisition — how do post-merger consolidation frameworks unify control?"),
    ("oq_c20", "otopic_c20_rag_ins_triage", "calibration", "tier2_cross_domain_orthogonal", "vp_claims", "engagement_episode:7583e11adfcf7654", "An insurance claims VP sees adjusters bogged down hunting policy endorsements across PDFs — how can grounded GraphRAG copilots speed triage safely?"),
    ("oq_c21", "otopic_c21_provenance_ai", "calibration", "tier2_cross_domain_orthogonal", "gc_exec", "metric_outcome_story:59bcaaf9bc101bf5", "General counsel refuses external AI summaries unless every output can be traced back to its supporting evidence — what runtime proof-lineage design resolves that?"),

    # --- FINAL HOLDOUT ANSWERABLE PROSPECT BOTTLENECK QUERIES (zero topic overlap with queue) ---
    ("oq_h01", "otopic_h01_gross_margin", "final_holdout", "tier2_cross_domain_orthogonal", "ceo_exec", "metric_outcome_story:491fe487e4a4d311", "How can a commercial software leader expand AI platform gross margins by turning agentic AI work into reusable platform services?"),
    ("oq_h02", "otopic_h02_closed_loop_tele", "final_holdout", "tier2_cross_domain_orthogonal", "vp_eng", "metric_outcome_story:dbbc4829372b6a49", "How can closed-loop system learning keep an agentic AI platform calibrated over time?"),
    ("oq_h03", "otopic_h03_exec_team_scale", "final_holdout", "tier2_cross_domain_orthogonal", "cto_exec", "metric_outcome_story:237d6e5a4fca2279", "How can a technology leader grow an enterprise ML engineering team from a small initial team while commercializing a reusable AI platform?"),
    ("oq_h04", "otopic_h04_write_custody", "final_holdout", "tier2_cross_domain_orthogonal", "vp_data", "engagement_episode:60bc2d4248d450e0", "How can governed graph platforms prevent corrupted writes from reaching production indexes during multi-worker updates?"),
    ("oq_h05", "otopic_h05_cfo_ai_acv", "final_holdout", "tier2_cross_domain_orthogonal", "cro_exec", "metric_outcome_story:1ee9662ebf0c5664", "How do enterprise AI sellers translate technical workflows into CFO payback metrics that win multi-year budget sign-off?"),
    ("oq_h06", "otopic_h06_solvency_actuary", "final_holdout", "tier2_cross_domain_orthogonal", "cro_exec", "engagement_episode:9c8b937c50b675da", "How can European and US life insurers align derivative hedging sensitivities with statutory capital and Solvency reporting rules?"),
    ("oq_h07", "otopic_h07_stochastic_hpc", "final_holdout", "tier2_cross_domain_orthogonal", "chief_actuary", "engagement_episode:5c1556ded5f926ed", "What distributed compute patterns shorten stochastic variable-annuity reserve valuation runs under strict actuarial auditability?"),
    ("oq_h08", "otopic_h08_aws_shared_resp", "final_holdout", "tier2_cross_domain_orthogonal", "ciso_exec", "engagement_episode:fdd84f11beea742a", "How do cloud architects map AWS shared-responsibility security boundaries clearly against carrier-owned compliance controls?"),
    ("oq_h09", "otopic_h09_cloud_vs_onprem", "final_holdout", "tier2_cross_domain_orthogonal", "cio_exec", "engagement_episode:60cac9d9f340db53", "What architecture tradeoffs persuade cautious financial executives to choose governed public cloud infrastructure over private on-premise hosting?"),
    ("oq_h10", "otopic_h10_aws_accel_reus", "final_holdout", "tier2_cross_domain_orthogonal", "alliance_vp", "engagement_episode:b1f09e6017594f70", "How do reusable cloud-migration and streaming-analytics accelerators compress partner delivery timelines for regulated buyers?"),
)


def _build_outreach_query_specs(catalog: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    topic_anchor: dict[str, str] = {}
    used_anchors: set[str] = set()
    specs: list[dict[str, Any]] = []

    for qid, tid, part, tier, style, pref_uid, qtxt in _OUTREACH_PROSPECT_SPECS:
        if tid not in topic_anchor:
            resolved_uid = _resolve_live_anchor_unit_id(pref_uid, qtxt, catalog, used_anchors)
            topic_anchor[tid] = resolved_uid
            used_anchors.add(resolved_uid)
        live_uid = topic_anchor[tid]
        gt_core = str(catalog[live_uid]["source_evidence_excerpts"][0]["excerpt"])
        specs.append(
            {
                "query_id": qid,
                "topic_id": tid,
                "topic_family": tid,
                "partition": part,
                "surface": "outreach_engine",
                "target_section": "outreach_engine",
                "tier": tier,
                "phrasing_type": style,
                "answerable": True,
                "target_record_id": live_uid,
                "ground_truth_summary": gt_core,
                "query_text": qtxt,
            }
        )
    for qid, tid, part, qtxt in _OUTREACH_NEGATIVE_PROBES:
        specs.append(
            {
                "query_id": qid,
                "topic_id": tid,
                "topic_family": tid,
                "partition": part,
                "surface": "outreach_engine",
                "target_section": "abstention_probe",
                "tier": "tier4_near_domain_unanswerable",
                "phrasing_type": "negative_probe",
                "answerable": False,
                "target_record_id": None,
                "ground_truth_summary": "",
                "query_text": qtxt,
            }
        )
    rigor = validate_query_set_rigor(specs)
    if rigor["status"] != "PASS":
        raise ValueError(f"Outreach QRELS rigor check failed: {rigor['issues']}")
    return specs


def _load_prior_outreach_labels(out_dir: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
    """The saved outreach label ledger and queue, so a rebuild keeps every human label (None when absent)."""
    ledger_path = out_dir / "outreach_qrels_human_label_ledger.v1.json"
    queue_path = out_dir / "outreach_hitl_qrels_queue.v1.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.is_file() else None
    queue = json.loads(queue_path.read_text(encoding="utf-8")) if queue_path.is_file() else None
    return ledger, queue


def build_outreach_qrels_benchmark(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Run BGE-M3 4-channel TREC Depth-10 pooling and materialize `data/qrels/outreach_*` files."""
    db_path = _resolve_sqlite_path(repo_root)
    corpus_digest = hashlib.sha256(db_path.read_bytes()).hexdigest()
    grader_sha = compute_grader_source_sha256()
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    model_dir = resolve_local_bge_m3_model_dir()
    if model_dir is None:
        raise FileNotFoundError("Local BGE-M3 directory not found.")

    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    per_query_ms: list[float] = []
    try:
        catalog = _load_semantic_unit_catalog(conn)
        all_specs = _build_outreach_query_specs(catalog)
        allowed_ids = set(catalog.keys())
        retriever = QuadGraphHybridRetriever(conn, db_path=str(db_path))

        meta_row = conn.execute(
            "SELECT graph_count_summary FROM graph_metadata ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        digest = str(meta_row[0]) if meta_row and meta_row[0] else ""
        retriever.vector_cache.ensure_loaded(conn, db_path=str(db_path), digest=digest)
        retriever.sparse_cache.ensure_loaded(conn, db_path=str(db_path), digest=digest)
        retriever.colbert_cache.ensure_loaded(conn, db_path=str(db_path), digest=digest)

        t_enc = time.perf_counter()
        _, q_heads = encode_texts_bge_m3_multi_head(
            [q["query_text"] for q in all_specs],
            model_path=model_dir,
            batch_size=32,
            max_colbert_tokens=16,
        )
        encode_ms = round((time.perf_counter() - t_enc) * 1000.0, 3)

        partitions: dict[str, Any] = {
            "schema_version": "2.0.0",
            "surface": "outreach_engine",
            "corpus_digest": corpus_digest,
            "partition_strategy": "topic_grouped_zero_family_leakage",
            "topic_assignments": {"dev": [], "calibration": [], "final_holdout": []},
            "query_partitions": {"dev": [], "calibration": [], "final_holdout": []},
        }
        query_embeddings: dict[str, tuple[float, ...]] = {}
        pooled_queries: list[dict[str, Any]] = []

        for q, q_head in zip(all_specs, q_heads):
            part = q["partition"]
            if q["topic_id"] not in partitions["topic_assignments"][part]:
                partitions["topic_assignments"][part].append(q["topic_id"])
            partitions["query_partitions"][part].append(q["query_id"])
            query_embeddings[q["query_id"]] = tuple(float(v) for v in q_head.dense_vector)

            t0 = time.perf_counter()
            ch_ranks, fused = _extract_quad_channel_rankings_from_head(
                retriever, conn, q["query_text"], q_head, allowed_ids
            )
            per_query_ms.append(round((time.perf_counter() - t0) * 1000.0, 3))

            pooled = build_trec_depth_k_query_pool(
                q,
                ch_ranks,
                catalog=catalog,
                fused_ranking=fused,
                top_k_per_channel=10,
                max_diverse_scan_rank=120,
            )
            pooled["ground_truth_summary"] = q["ground_truth_summary"]
            pooled["phrasing_type"] = q["phrasing_type"]
            pooled["tier"] = q["tier"]
            pooled["corpus_digest"] = corpus_digest
            pooled_queries.append(pooled)
    finally:
        conn.close()

    strat_summary = audit_cosine_stratification(query_embeddings, all_specs)
    dominance = compute_pre_grading_dominance_audit(pooled_queries)
    sorted_ms = sorted(per_query_ms)
    pool_payload = {
        "schema_version": "2.0.0",
        "surface": "outreach_engine",
        "generated_at_utc": now_utc,
        "corpus_digest": corpus_digest,
        "presentation_seed": 42,
        "total_queries": len(pooled_queries),
        "total_candidates": sum(q["candidate_count"] for q in pooled_queries),
        "live_latency_measurement": {
            "bge_m3_batch_encode_total_ms": encode_ms,
            "stage1_p50_ms": _percentile(sorted_ms, 50.0),
            "stage1_p95_ms": _percentile(sorted_ms, 95.0),
        },
        "pre_grading_dominance_audit": dominance,
        "queries": pooled_queries,
    }
    out_dir = repo_root / "data" / "qrels"
    prior_ledger, prior_queue = _load_prior_outreach_labels(out_dir)
    prior_label_count = _count_ledger_labels(prior_ledger) if prior_ledger else 0
    fresh_queue = populate_hitl_qrels_queue_from_pool(
        pool_payload,
        target_queries=50,
        seed=42,
        max_intra_panel_jaccard=0.28,
        exclude_final_holdout=True,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
    )
    migrated_queue, ledger_doc, _stats = migrate_verified_human_labels(
        fresh_queue,
        prior_ledger=prior_ledger,
        prior_queue=prior_queue,
        project_id="agents-outreach",
        corpus_digest=corpus_digest,
        expected_surface="outreach_engine",
    )
    changed_wording = ledger_doc.pop("labels_on_changed_wording")
    kept_label_count = _count_ledger_labels(ledger_doc) + len(changed_wording)
    if kept_label_count < prior_label_count:
        raise RuntimeError(
            f"LABEL_LOSS_GUARD: Outreach rebuild would lower human labels {prior_label_count} -> {kept_label_count}; "
            "aborting before any write."
        )
    ledger_doc["frozen_blind_grader_module"] = "apps_eval/qrels/qrels_blind_grader.py"
    ledger_doc["frozen_blind_grader_sha256"] = grader_sha

    me_report = verify_qrels_mutual_exclusivity(
        migrated_queue,
        ledger_doc,
        max_intra_panel_jaccard=0.28,
        max_cross_panel_passage_jaccard=0.60,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    qs_payload = {
        "schema_version": "2.0.0",
        "surface": "outreach_engine",
        "corpus_digest": corpus_digest,
        "total_queries": len(all_specs),
        "answerable_count": sum(1 for q in all_specs if q["answerable"]),
        "unanswerable_count": sum(1 for q in all_specs if not q["answerable"]),
        "stratification_audit": strat_summary,
        "queries": all_specs,
    }
    (out_dir / "outreach_qrels_query_set.v1.json").write_text(json.dumps(qs_payload, indent=2) + "\n", encoding="utf-8")
    (out_dir / "outreach_qrels_partitions.v1.json").write_text(json.dumps(partitions, indent=2) + "\n", encoding="utf-8")
    (out_dir / "outreach_qrels_authentic_candidate_pool.v1.json").write_text(json.dumps(pool_payload, indent=2) + "\n", encoding="utf-8")
    (out_dir / "outreach_hitl_qrels_queue.v1.json").write_text(json.dumps(migrated_queue, indent=2) + "\n", encoding="utf-8")
    if changed_wording:
        _write_changed_wording_archive(out_dir, _merge_changed_wording_archive(out_dir, changed_wording))
    (out_dir / "outreach_qrels_human_label_ledger.v1.json").write_text(json.dumps(ledger_doc, indent=2) + "\n", encoding="utf-8")

    return {
        "status": "PASS",
        "corpus_digest": corpus_digest,
        "total_queries": len(all_specs),
        "queue_queries": len(migrated_queue),
        "queue_passages": sum(len(q["candidates"]) for q in migrated_queue),
        "ledger_graded_queries": ledger_doc["total_human_queries"],
        "mutual_exclusivity_audit": me_report,
    }


def main() -> int:
    summary = build_outreach_qrels_benchmark(REPO_ROOT)
    print(json.dumps(summary, indent=2))
    return 0 if summary["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
