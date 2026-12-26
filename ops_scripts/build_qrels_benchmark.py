#!/usr/bin/env python3
"""Materialize the corpus-first 4-channel neural BGE-M3 QRELS benchmark & 50-query disagreement queue.

Executes authentic 4-channel retrieval (`Dense` 1024-d `unit_vectors`, neural `Learned Sparse`
`assertion_learned_sparse`, neural `ColBERT MaxSim` `assertion_colbert_vectors`, and `BM25`)
via `QuadGraphHybridRetriever` across all `external_eligible=1` `semantic_unit` records in
`augmented_skills_graph.sqlite`, forms unweighted TREC Depth-10 union pools, migrates verified
human labels via `core-governance` `qrels_rigor_engine`, and runs holdout-isolated calibration.

`--pools-only` refreshes just the two untracked candidate pools and writes no tracked file.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any, NamedTuple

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

from apps_eval.qrels.holdout_query_specs_v3 import (  # noqa: E402
    WAVE3_SEALED_HOLDOUT_ANSWERABLE_SPECS,
    WAVE3_SEALED_HOLDOUT_NEGATIVE_SPECS,
)
from apps_eval.qrels.qrels_blind_grader import (  # noqa: E402
    compute_grader_source_sha256,
    grade_blind_core_statement,
    verify_qrels_mutual_exclusivity as _legacy_verify_me,
)
from apps_eval.qrels.qrels_calibration_stats import (  # noqa: E402
    compute_cohens_kappa,
    compute_kappa_receipt_hashes,
    compute_quadratic_weighted_kappa,
)
from apps_eval.qrels.qrels_rubric_contract import split_core_and_boilerplate  # noqa: E402
from apps_eval.qrels.trec_pooling import (  # noqa: E402
    audit_cosine_stratification,
    build_trec_depth_k_query_pool,
    compute_pre_grading_dominance_audit,
)
from apps_eval.qrels.weight_calibration import (  # noqa: E402
    CANONICAL_QRELS_RRF_WEIGHTS,
    run_holdout_isolated_weight_calibration,
)
from apps_rg.runtime.bge_multi_head import (  # noqa: E402
    encode_texts_bge_m3_multi_head,
    resolve_local_bge_m3_model_dir,
)
from apps_rg.runtime.quad_graph_retriever import QuadGraphHybridRetriever, _rank_bm25_corpus  # noqa: E402
from infrastructure.config.env_loader import get_main_repo_root  # noqa: E402
from qrels_lambdarank_calibrator import classify_query_route  # noqa: E402
from qrels_rigor_engine import (  # noqa: E402
    compute_grader_source_sha256 as cg_compute_grader_source_sha256,
    content_jaccard,
    migrate_verified_human_labels as cg_migrate_verified_human_labels,
    panel_leverage_report,
    populate_hitl_qrels_queue_from_pool as cg_populate_hitl_qrels_queue_from_pool,
    score_sealed_holdout_in_readonly_subprocess,
    validate_leverage_gates,
    validate_query_set_rigor,
    verify_qrels_mutual_exclusivity as cg_verify_qrels_mutual_exclusivity,
)
from tools.audit_qrels_coverage import (  # noqa: E402
    assert_single_surface_queue,
    audit_pool_coverage,
    audit_qrels_coverage,
)
from tools.atomic_concurrency import atomic_write_text  # noqa: E402

# Tier 4: Realistic near-domain unanswerable probes (5 in dev+calibration for 50-query HITL queue,
# plus 2 in untouched final_holdout; zero numeric giveaways, zero grounded corpus evidence).
_NEGATIVE_PROBES: tuple[tuple[str, str, str, str, str], ...] = (
    ("q_neg_01", "topic_neg_01_fedramp_azure_dod", "dev", "resume_graph_engine", "FedRAMP High authorization for defense workloads on Azure Government"),
    ("q_neg_02", "topic_neg_02_walmart_k8s_retail", "dev", "outreach_engine", "How did the candidate manage a large-scale retail e-commerce Kubernetes platform at Walmart?"),
    ("q_neg_06", "topic_neg_06_servicenow_hrsd_telco", "dev", "apps_research", "How did the candidate roll out global ServiceNow HRSD employee workflows for a European telecom operator?"),
    ("q_neg_03", "topic_neg_03_hipaa_epic_ehr", "calibration", "apps_research", "What HIPAA clinical Epic EHR data migration did the candidate direct for a hospital network?"),
    ("q_neg_07", "topic_neg_07_snowflake_gaming_ads", "calibration", "outreach_engine", "Which real-time ad-bidding Snowflake lakehouse did the candidate build for a mobile gaming publisher?"),
    ("q_neg_04", "topic_neg_04_sap_s4hana_auto", "final_holdout", "outreach_engine", "What SAP S/4HANA ERP finance cutover did the candidate lead for European automotive manufacturing?"),
    ("q_neg_05", "topic_neg_05_tsmc_euv_ml", "final_holdout", "resume_graph_engine", "What semiconductor EUV lithography yield-optimization ML pipeline did the candidate deploy at TSMC?"),
    # --- Wave 3B Judge-v3-verified resume_graph_engine tuning unanswerable probes ---
    ("q_neg_rg_01", "topic_neg_rg_01_lockheed_aegis_ada_radar", "dev", "resume_graph_engine", "Certify real-time Ada fire-control software for shipboard Aegis radar"),
    ("q_neg_rg_02", "topic_neg_rg_02_cerner_millennium_hl7_icu", "dev", "resume_graph_engine", "Integrate ICU ventilator telemetry into Cerner Millennium over HL7 at a children's hospital"),
    ("q_neg_rg_04", "topic_neg_rg_04_asml_cleanroom_wafer_stepper", "calibration", "resume_graph_engine", "Calibrate wafer-stage interferometry servo loops on photolithography steppers"),
    ("q_neg_rg_05", "topic_neg_rg_05_amadeus_gds_edifact_ticketing", "calibration", "resume_graph_engine", "Lead airline e-ticketing cutovers on Amadeus using EDIFACT interline messaging"),
)

# 60 unique answerable topics (45 in dev+calibration + 15 in untouched final_holdout; 70 answerable queries
# including 5 Tier-1 3x paraphrase clusters) anchored 100% to live external_eligible=1 semantic_unit rows.
_CORPUS_FIRST_SPECS: tuple[tuple[str, str, str, str, str, str, str, str], ...] = (
    # --- TIER 1: Paraphrase Invariance Clusters (5 topics x 3 styles = 15 queries) ---
    ("q_t1_01a", "topic_t1_01_slalom_org_scale", "dev", "outreach_engine", "tier1_paraphrase_cluster", "executive", "engagement_episode:4deb0471020a5405", "How large an engineering and data organization did the candidate lead for an energy and utility client at Slalom?"),
    ("q_t1_01b", "topic_t1_01_slalom_org_scale", "dev", "outreach_engine", "tier1_paraphrase_cluster", "engineering", "engagement_episode:4deb0471020a5405", "What client, delivery, and sales pipeline responsibilities came with leading Slalom's engineering organization at an energy and utility company?"),
    ("q_t1_01c", "topic_t1_01_slalom_org_scale", "dev", "outreach_engine", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:4deb0471020a5405", "Slalom engineering and data team leadership energy utility client delivery"),

    ("q_t1_02a", "topic_t1_02_unify_ai_pdlc", "dev", "apps_research", "tier1_paraphrase_cluster", "executive", "engagement_episode:b76ea5b09297acc4", "How did Unify shorten the path from experimental AI concepts to audited enterprise deployments?"),
    ("q_t1_02b", "topic_t1_02_unify_ai_pdlc", "dev", "apps_research", "tier1_paraphrase_cluster", "engineering", "engagement_episode:b76ea5b09297acc4", "What standardized intake, validation, monitoring, and release-readiness gates governed Unify's AI delivery lifecycle?"),
    ("q_t1_02c", "topic_t1_02_unify_ai_pdlc", "dev", "apps_research", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:b76ea5b09297acc4", "Unify lab-to-production AI delivery lifecycle readiness gates"),

    ("q_t1_03a", "topic_t1_03_insurtech_econ", "calibration", "outreach_engine", "tier1_paraphrase_cluster", "executive", "engagement_episode:f44bb02511783837", "How did the founder build financial business cases to justify insurance carrier cloud migrations on AWS?"),
    ("q_t1_03b", "topic_t1_03_insurtech_econ", "calibration", "outreach_engine", "tier1_paraphrase_cluster", "engineering", "engagement_episode:f44bb02511783837", "What economics anchored the business cases for moving insurers from legacy databases to AWS?"),
    ("q_t1_03c", "topic_t1_03_insurtech_econ", "calibration", "outreach_engine", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:f44bb02511783837", "InsurTech AWS modernization business case workload economics legacy database migration"),

    ("q_t1_04a", "topic_t1_04_ey_greeks", "calibration", "resume_graph_engine", "tier1_paraphrase_cluster", "executive", "engagement_episode:9c8b937c50b675da", "Leadership of insurer capital and market-risk hedging programs"),
    ("q_t1_04b", "topic_t1_04_ey_greeks", "calibration", "resume_graph_engine", "tier1_paraphrase_cluster", "engineering", "engagement_episode:9c8b937c50b675da", "Pricing exotic derivatives and liability sensitivities to design annuity hedges"),
    ("q_t1_04c", "topic_t1_04_ey_greeks", "calibration", "resume_graph_engine", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:9c8b937c50b675da", "Variable annuity hedging, exotic options, liability Greeks"),

    ("q_t1_05a", "topic_t1_05_slalom_vision", "final_holdout", "outreach_engine", "tier1_paraphrase_cluster", "executive", "metric_outcome_story:0255d231b81ce295", "What commercial engagement automated image extraction and cloud ingestion for power generation infrastructure?"),
    ("q_t1_05b", "topic_t1_05_slalom_vision", "final_holdout", "outreach_engine", "tier1_paraphrase_cluster", "engineering", "metric_outcome_story:0255d231b81ce295", "Which Slalom platform combined multi-modal image processing, automated asset extraction and cloud ingestion for power generation?"),
    ("q_t1_05c", "topic_t1_05_slalom_vision", "final_holdout", "outreach_engine", "tier1_paraphrase_cluster", "shorthand", "metric_outcome_story:0255d231b81ce295", "Slalom visual asset intelligence image extraction cloud ingestion power generation"),

    # --- TIER 2: Cross-Domain Orthogonal Probes (35 unique topics across all employers, zero numeric giveaways) ---
    ("q_t2_01", "topic_t2_01_slalom_decision_engine", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "engagement_episode:1ac5fd2908284d26", "Multi-agent reasoning systems combining specialist agent roles with independent review by several AI models"),
    ("q_t2_02", "topic_t2_02_slalom_otel_eval", "dev", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:1dc6cf482b7719df", "How did Slalom combine agent execution lineage with an outcome-based evaluation harness and deterministic validation gates for critical workflows?"),
    ("q_t2_03", "topic_t2_03_insurtech_founder_gtm", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:5d0108ccb815430d", "Founder-level go-to-market and pipeline building for cloud services sold to insurers"),
    ("q_t2_04", "topic_t2_04_unify_cfo_renewals", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:a8f56d9f3c94073a", "Tie enterprise AI usage and renewal metrics to CFO-level financial goals"),
    ("q_t2_05", "topic_t2_05_slalom_bitemporal_kg", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:faa821ef598b3b31", "Enterprise knowledge graph with time-versioned facts and hybrid keyword plus vector search"),
    ("q_t2_06", "topic_t2_06_slalom_gcp_claude", "dev", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:caa3cce2e8293b56", "How did Slalom pursue joint co-sell initiatives and alliance solutions with Google Cloud, AWS, and Databricks?"),
    ("q_t2_07", "topic_t2_07_unify_ctrl_plane", "dev", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:66b22d32aa0665d1", "How did Unify design deterministic routing policy and GraphRAG grounding inside a multi-layer agentic control plane?"),
    ("q_t2_08", "topic_t2_08_slalom_acoustic_copilot", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:83dd943baa0b9ee5", "On-device meeting audio capture and real-time AI assistance for executives"),
    ("q_t2_09", "topic_t2_09_insurtech_underwrite_ha", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:97441afa6ac02108", "Modernize insurance underwriting and policy systems for always-on, low-latency processing"),
    ("q_t2_26", "topic_t2_26_slalom_aipdlc_charters", "dev", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:4e0a4f5776f5d501", "How did Slalom standardize AI product delivery and agentic architecture across utility lines of business?"),
    ("q_t2_27", "topic_t2_27_slalom_sidecar_platform", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:9b8c4ee38d165044", "AI-agent-driven software delivery with automated governance and release-readiness gates"),
    ("q_t2_29", "topic_t2_29_ibm_bank_cloud_arch", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:33741e16d3943a51", "Cloud modernization architecture on AWS for regulated banks and insurers"),
    ("q_t2_30", "topic_t2_30_ibm_value_realization", "dev", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:3bc1e30c4b12f733", "How did IBM run client value-realization motions linking cloud adoption progress with account expansion readiness?"),

    ("q_t2_10", "topic_t2_10_insurtech_pricing_bi", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:afdda99ca8293647", "What real-time data ingestion and business intelligence analytics supported carrier underwriting and pricing decisions?"),
    ("q_t2_11", "topic_t2_11_unify_dep_graph", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:83fb8872b56b61c1", "Map code dependencies in legacy systems to guide modernization and safer refactoring"),
    ("q_t2_12", "topic_t2_12_unify_ip_product", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:9e888416a01b4cf2", "How did Unify package internal agentic capabilities into commercial repeatable software IP?"),
    ("q_t2_13", "topic_t2_13_ibm_quota_lead", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:233a2e14d79d96ac", "Quota-carrying technical sales leadership winning enterprise deals and expanding existing accounts"),
    ("q_t2_14", "topic_t2_14_unify_dist_data", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:872521748343bbfe", "How did Unify architect resilient distributed cloud infrastructure over governed enterprise datasets?"),
    ("q_t2_15", "topic_t2_15_ibm_sf_arr", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:32122ea5796a3616", "What commercial growth did IBM achieve from AI-powered Salesforce account scoring within its AWS alliance?"),
    ("q_t2_16", "topic_t2_16_insurtech_naic_nydfs", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "exact_identifier", "skill_evidence_cluster:6af3afdbf5b13863", "Insurance compliance readiness under NAIC data security rules"),
    ("q_t2_17", "topic_t2_17_actuarial_capital", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "shorthand", "skill_evidence_cluster:25b68159b4383568", "Towers Perrin ING Aetna early actuarial capital modeling experience"),
    ("q_t2_31", "topic_t2_31_ibm_si_isv_cosell", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:e359557547175434", "How did IBM lead AWS alliance co-sell motions and joint SI/ISV go-to-market programs for financial institutions?"),
    ("q_t2_32", "topic_t2_32_ey_ccar_stress_validation", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:ac3020f571b782cc", "Bank capital stress testing under CCAR with challenger models and model-risk fixes"),
    ("q_t2_33", "topic_t2_33_insurtech_lean_audit_delivery", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:3c7d61c89cbe81d2", "How did InsurTech execute lean resource-conscious insurer cloud delivery without sacrificing audit control discipline?"),
    ("q_t2_34", "topic_t2_34_early_hpc_stochastic_capital", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:5c1556ded5f926ed", "How were stochastic capital models and high-performance compute valuation frameworks built during early actuarial roles?"),
    ("q_t2_35", "topic_t2_35_early_statutory_reserving", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:a35202b80ad6e1be", "Actuarial pricing and statutory reserving for life and annuity products with embedded options"),

    ("q_t2_18", "topic_t2_18_slalom_citations", "final_holdout", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:d7cf218569738023", "Which Slalom outcome demonstrates governed telemetry and runtime verification covering AI agents already in deployment?"),
    ("q_t2_19", "topic_t2_19_unify_margin", "final_holdout", "apps_research", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:6f41e1e7602c8e2c", "What IP-led revenue did Unify's AI platform commercialization generate?"),
    ("q_t2_20", "topic_t2_20_slalom_closed_loop", "final_holdout", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:dbbc4829372b6a49", "Which Slalom outcome covers closed-loop learning used to calibrate its agentic platform?"),
    ("q_t2_21", "topic_t2_21_insurtech_cutover", "final_holdout", "outreach_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:1cb65bc905370816", "What migration cutover downtime discipline and zero-rollback record did InsurTech sustain across carrier workloads?"),
    ("q_t2_22", "topic_t2_22_ey_core_decomp", "final_holdout", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "engagement_episode:5045fab91928cb33", "How did Ernst & Young decompose legacy policy and claims systems into configurable insurance rule templates?"),
    ("q_t2_23", "topic_t2_23_ey_reg_analytics", "final_holdout", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:66a87fdb28c2cfdf", "How did Ernst & Young link predictive risk analytics with audit controls and data lineage for global banks?"),
    ("q_t2_24", "topic_t2_24_ibm_devsecops", "final_holdout", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:52c702a7b6eb3d09", "How did IBM engineer DevSecOps release resilience with automated security scanning and deployment blueprints?"),
    ("q_t2_25", "topic_t2_25_unify_reg_cloud", "final_holdout", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "skill_evidence_cluster:e322f8c2a20b7107", "What cloud-native platform engineering capabilities served regulated financial services clients at Unify?"),

    # --- TIER 3: Adversarial Hard-Negative Confounder Traps (20 unique topics testing employer/scope disambiguation) ---
    ("q_t3_01", "topic_t3_01_ibm_exec_ml_trap", "dev", "resume_graph_engine", "tier3_adversarial_hard_negative", "executive", "engagement_episode:345aef7d33756e6a", "Turn analytics and machine learning into decision workflows for banking executives"),
    ("q_t3_02", "topic_t3_02_ibm_aws_presales_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "executive", "engagement_episode:1a8c87c7ce5b9e42", "What commercial pilot validation and executive architecture workshops did IBM run with AWS partners?"),
    ("q_t3_03", "topic_t3_03_insurtech_pubcloud_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:60cac9d9f340db53", "How was public AWS infrastructure positioned against private on-premise hosting for regulated insurance carriers?"),
    ("q_t3_04", "topic_t3_04_ibm_nlp_risk_trap", "dev", "apps_research", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:6899c8231f0d0816", "What natural language pipelines converted unstructured regulatory documents into compliance action queues at IBM?"),
    ("q_t3_05", "topic_t3_05_insurtech_shared_resp_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:fdd84f11beea742a", "How were AWS shared-responsibility safety boundaries structured with insurer-owned controls?"),
    ("q_t3_06", "topic_t3_06_unify_hyperscaler_trap", "dev", "apps_research", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:7583e11adfcf7654", "What joint cloud-native AI reference blueprints were co-architected with hyperscaler alliances at Unify?"),
    ("q_t3_07", "topic_t3_07_slalom_a2a_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:8fbdf1dd08628564", "How did Slalom deliver production agent-to-agent multi-agent orchestration across client modernization engagements?"),
    ("q_t3_08", "topic_t3_08_unify_cosell_trap", "dev", "apps_research", "tier3_adversarial_hard_negative", "shorthand", "engagement_episode:352cdad1256e89c1", "Unify AI partner co-sell channel motions joint blueprints field enablement"),
    ("q_t3_09", "topic_t3_09_insurtech_uw_turnaround_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "metric_outcome_story:cbb709d1ef50df54", "How did decoupled Guidewire workflows and real-time Multi-AZ AWS ingestion accelerate commercial underwriting turnaround at InsurTech?"),
    ("q_t3_10", "topic_t3_10_ibm_exec_bi_trap", "calibration", "outreach_engine", "tier3_adversarial_hard_negative", "executive", "engagement_episode:6e35fd859d95ab01", "How did IBM link cloud modernization delivery data models to executive BI operating decisions?"),
    ("q_t3_11", "topic_t3_11_insurtech_reg_sec_trap", "calibration", "resume_graph_engine", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:60bc2d4248d450e0", "Resolve insurance regulators' cloud security and data control concerns during adoption"),
    ("q_t3_12", "topic_t3_12_ibm_aws_accel_trap", "calibration", "outreach_engine", "tier3_adversarial_hard_negative", "shorthand", "engagement_episode:b1f09e6017594f70", "IBM AWS partner offering reusable cloud migration blueprints streaming analytics"),
    ("q_t3_13", "topic_t3_13_insurtech_soc2_trap", "calibration", "apps_research", "tier3_adversarial_hard_negative", "exact_identifier", "engagement_episode:325cad61d34173a4", "SOC 2 aligned AWS security controls for regulated insurers adopting analytics and ML"),
    ("q_t3_14", "topic_t3_14_insurtech_gw_policy_trap", "calibration", "apps_research", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:e81a4da720986825", "How did AWS modernization connect with Guidewire policy administration and core insurance data models?"),
    ("q_t3_15", "topic_t3_15_ey_bcbs239_trap", "final_holdout", "resume_graph_engine", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:27010dc83d69fa50", "How did Ernst & Young structure three-lines-of-defense ERM accountability and BCBS 239 risk-data aggregation?"),
    ("q_t3_16", "topic_t3_16_ibm_bcbs_uptime_trap", "final_holdout", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "metric_outcome_story:063d5be8061718c1", "Which IBM AWS partner migration blueprints sustained high production uptime under BCBS 239 governance?"),
    ("q_t3_17", "topic_t3_17_ey_ma_risk_consolidation_trap", "final_holdout", "resume_graph_engine", "tier3_adversarial_hard_negative", "executive", "metric_outcome_story:345ae0279aff52db", "How did post-merger risk-model consolidation unify compliance governance across a regulated financial portfolio?"),
    ("q_t3_18", "topic_t3_18_unify_bank_ai_gov_trap", "final_holdout", "outreach_engine", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:a957a7264b101a8d", "How did Unify establish regulated financial-services AI governance, model-risk controls, and automated compliance checks?"),
    ("q_t3_19", "topic_t3_19_insurtech_gw_decouple_trap", "final_holdout", "apps_research", "tier3_adversarial_hard_negative", "multi_hop", "metric_outcome_story:3b2c5aaff019539b", "How were PolicyCenter, ClaimCenter, and BillingCenter workflows decoupled during InsurTech carrier modernization?"),
    ("q_t3_20", "topic_t3_20_unify_ready_gates_trap", "final_holdout", "apps_research", "tier3_adversarial_hard_negative", "shorthand", "metric_outcome_story:72d959790d4f1d57", "Unify production-readiness quality gates across the AI solution lifecycle"),

    # --- Wave 3B Judge-v3-verified resume_graph_engine tuning answerable topics (35 unique topics) ---
    ("q_rg_t01", "topic_rg_t01_epoch_actuarial_fin_eng", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "career_epoch_summary:ed2a54a37fb9ca8c", "Actuarial career foundation spanning capital modeling, derivatives, and hedging"),
    ("q_rg_t02", "topic_rg_t02_epoch_cloud_data_platform", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "career_epoch_summary:6e0706b8d39456cc", "Background in insurance cloud data platforms, IT strategy, and systems integration"),
    ("q_rg_t03", "topic_rg_t03_insurtech_kms_pii_tokenization", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "exact_identifier", "metric_outcome_story:eb5bc91f38d72976", "Field-level encryption and tokenization of policyholder personal data"),
    ("q_rg_t04", "topic_rg_t04_insurtech_kinesis_s3_feeds", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "exact_identifier", "metric_outcome_story:7b4a4e66fad78704", "Real-time streaming data pipelines for insurance underwriting and claims decisions"),
    ("q_rg_t05", "topic_rg_t05_slalom_acoustic_airgap_no_egress", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:f5e11fe891f0e86d", "Privacy-first voice capture that keeps sensitive executive audio off the cloud"),
    ("q_rg_t06", "topic_rg_t06_slalom_cross_provider_judge_panels", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:6d2c7109edb4b913", "Use several AI models as independent judges and recalibrate scoring rubrics from the results"),
    ("q_rg_t07", "topic_rg_t07_slalom_gate_mesh_conformance", "dev", "resume_graph_engine", "tier3_adversarial_hard_negative", "engineering", "metric_outcome_story:3ff942ed166ff634", "Deterministic validation gates that critical AI workflows must pass"),
    ("q_rg_t08", "topic_rg_t08_slalom_volume_price_nav_charters", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "exact_identifier", "metric_outcome_story:bbd1bf352bc9a996", "Standardize a verifiable AI product delivery process across multiple business units"),
    ("q_rg_t09", "topic_rg_t09_unify_blast_radius_visibility", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "shorthand", "metric_outcome_story:1235d33ac5a5cb65", "Map legacy system dependencies to show the impact of changes before modernization"),
    ("q_rg_t10", "topic_rg_t10_unify_l0_route_policy_dispatch", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "exact_identifier", "metric_outcome_story:471bdca0211faaeb", "Policy-based routing that deterministically selects which agent workflow runs"),
    ("q_rg_t11", "topic_rg_t11_unify_team_expansion_productization", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:237d6e5a4fca2279", "Scale a machine learning engineering organization while productizing AI platform capabilities"),
    ("q_rg_t12", "topic_rg_t12_unify_consumption_renewal_signals", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:58f488ae4e4a045e", "Instrument AI platform usage and renewal signals to drive enterprise adoption"),
    ("q_rg_t13", "topic_rg_t13_ibm_explainable_compliance_false_pos", "dev", "resume_graph_engine", "tier3_adversarial_hard_negative", "engineering", "metric_outcome_story:d88d05e283f3e213", "Interpretable fraud and risk detection models that cut false alerts for compliance staff"),
    ("q_rg_t14", "topic_rg_t14_ibm_budget_dashboards_cost_opt", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "skill_evidence_cluster:b3cbb1639fec8bf5", "Budget transparency dashboards that free up underused resources for finance leaders"),
    ("q_rg_t15", "topic_rg_t15_ey_challenger_model_variants", "dev", "resume_graph_engine", "tier3_adversarial_hard_negative", "engineering", "metric_outcome_story:aed26de8980f271d", "Validate challenger models against production models across regulatory and capital processes"),
    ("q_rg_t16", "topic_rg_t16_ey_doc_standards_data_catalogs", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "shorthand", "skill_evidence_cluster:fb7f565253aa4085", "Documentation standards and central data catalogs that speed up audits"),
    ("q_rg_t17", "topic_rg_t17_early_rho_interest_rate_hedging", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "shorthand", "skill_evidence_cluster:0f929092c529af18", "Interest-rate risk hedging and rho sensitivity analysis"),
    ("q_rg_t18", "topic_rg_t18_unify_meddpicc_deal_qualification", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "exact_identifier", "skill_evidence_cluster:ee90f8dd407d6478", "Qualify complex enterprise deals with MEDDPICC and build buy-in among decision makers"),
    ("q_rg_t19", "topic_rg_t19_slalom_multirole_decision_recs", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:5899483c46290f3a", "Decision-support systems where specialized AI reasoning roles evaluate options in stages"),
    ("q_rg_t20", "topic_rg_t20_slalom_bayesian_hitl_auditability", "calibration", "resume_graph_engine", "tier3_adversarial_hard_negative", "multi_hop", "metric_outcome_story:b80bbd6f65fa7cc6", "Escalate AI decisions to human reviewers when model confidence is low or ambiguous"),
    ("q_rg_t21", "topic_rg_t21_slalom_quarterly_sow_expansion", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:ec9ca85043ce059b", "Set common architecture standards and reusable design patterns for AI agents across business lines"),
    ("q_rg_t22", "topic_rg_t22_unify_semantic_edge_refactor_safety", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "shorthand", "metric_outcome_story:636bad68da2bad61", "Governance controls that keep large-scale code refactoring safe"),
    ("q_rg_t23", "topic_rg_t23_unify_continue_repair_rollback_stop", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:d7433b719177b57a", "Runtime checks that decide whether an AI agent continues, retries, rolls back, or stops"),
    ("q_rg_t24", "topic_rg_t24_unify_ha_distributed_service_patterns", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "shorthand", "metric_outcome_story:8986eb7fa33d7283", "Highly available distributed services for enterprise AI platforms on AWS and Databricks"),
    ("q_rg_t25", "topic_rg_t25_unify_nps_anomaly_customer_health", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "skill_evidence_cluster:9643eab665ae8935", "Combine anomaly detection with customer NPS feedback to build trust and raise platform usage"),
    ("q_rg_t26", "topic_rg_t26_unify_channel_partial_pl_oversight", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "skill_evidence_cluster:34114752be805835", "P&L ownership for a partner channel program built from scratch"),
    ("q_rg_t27", "topic_rg_t27_ibm_saas_arr_churn_ltv_cac", "calibration", "resume_graph_engine", "tier3_adversarial_hard_negative", "exact_identifier", "skill_evidence_cluster:06a4613973fdd0da", "Own recurring revenue health, including churn, ARR growth, and customer acquisition payback"),
    ("q_rg_t28", "topic_rg_t28_ibm_multichannel_gtm_mktg_prod_sales", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "skill_evidence_cluster:4e29820ee1fa39ef", "Go-to-market strategy that aligns marketing, product, and sales to grow ARR"),
    ("q_rg_t29", "topic_rg_t29_ibm_sales_forecasting_crm_harmony", "calibration", "resume_graph_engine", "tier3_adversarial_hard_negative", "executive", "skill_evidence_cluster:8ef25bf3ebefc49f", "Sales forecasting that combines CRM data with executive input for reliable revenue projections"),
    ("q_rg_t30", "topic_rg_t30_ey_capital_liquidity_reconciliation", "calibration", "resume_graph_engine", "tier3_adversarial_hard_negative", "multi_hop", "metric_outcome_story:5e7a940400c7428d", "Keep capital and liquidity assumptions consistent between finance, risk, and validation teams"),
    ("q_rg_t31", "topic_rg_t31_ey_model_risk_audit_remediation", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:0385dfd5cc71e229", "Close out audit and model-risk issues by strengthening validation and controls"),
    ("q_rg_t32", "topic_rg_t32_ey_finra_sec_securities_mandates", "calibration", "resume_graph_engine", "tier3_adversarial_hard_negative", "exact_identifier", "skill_evidence_cluster:3fa525153cce0797", "Securities compliance with FINRA and SEC requirements"),
    ("q_rg_t33", "topic_rg_t33_ey_actuarial_software_sale_rollout", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "shorthand", "skill_evidence_cluster:ebe1b5fd70c525c6", "Selling and rolling out actuarial software to insurance clients"),
    ("q_rg_t34", "topic_rg_t34_early_theta_time_decay_hedging", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "shorthand", "skill_evidence_cluster:793fa118008153d9", "Option time-value risk management, including theta hedging"),
    ("q_rg_t35", "topic_rg_t35_early_fsa_columbia_aws_story", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "metric_outcome_story:0fef2fed57a0c9b3", "Fellow of the Society of Actuaries or equivalent, plus AWS architect certification"),
)

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "what", "when", "where", "which",
        "who", "why", "how", "are", "was", "were", "have", "has", "had", "into", "over", "under",
        "across", "not", "all", "its", "their", "our", "via", "does", "did", "can", "will", "claim",
        "outcomes", "evidence", "graph", "supports", "enterprise",
    }
)


QRELS_MAX_RECORD_REUSE = 3  # non-target records/families may appear on up to 3 pages; targets are exempt


def _resolve_sqlite_path(repo_root: Path) -> Path:
    candidates = [
        repo_root / "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite",
        get_main_repo_root(repo_root) / "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError("augmented_skills_graph.sqlite not found in worktree or primary repo root.")


def _extract_employer(unit_text: str) -> str:
    m = re.search(r"\[Unit\]\s*[^·|]+·\s*([^·|]+)", unit_text)
    return m.group(1).strip() if m else "Enterprise"


def _extract_claim_focus(unit_text: str) -> str:
    m = re.search(r"\[Claim\]\s*([^|]+)", unit_text)
    raw = (m.group(1).strip() if m else unit_text).rstrip(".")
    return " ".join(raw.split()[:14])


def _content_tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", text.lower()) if t not in _STOPWORDS}


def _load_semantic_unit_catalog(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    catalog: dict[str, dict[str, Any]] = {}
    rows = conn.execute(
        """
        SELECT unit_id, unit_type, text, external_eligible
        FROM semantic_unit
        WHERE external_eligible = 1
        ORDER BY unit_type, unit_id
        """
    ).fetchall()
    for uid, utype, text, elig in rows:
        uid_s = str(uid)
        raw_text = str(text or "").strip()
        emp = _extract_employer(raw_text)
        core_stmt, _ = split_core_and_boilerplate(raw_text)
        catalog[uid_s] = {
            "record_id": uid_s,
            "surface": "candidate_graph",
            "record_type": str(utype or "semantic_unit"),
            "employer": emp,
            "title": f"{utype}: {emp}",
            "retrieval_text": raw_text,
            "external_eligible": bool(elig),
            "source_evidence_excerpts": [
                {
                    "source": f"Graph {utype} ({emp})",
                    "date": "11/29/2026",
                    "excerpt": core_stmt[:260],
                }
            ],
        }
    return catalog


def _resolve_live_anchor_unit_id(
    preferred_uid: str,
    query_text: str,
    catalog: Mapping[str, Mapping[str, Any]],
    claimed_by_other_topics: set[str],
) -> str:
    """Return the declared target, or fail: a guessed substitute would make people grade against a wrong answer."""
    if preferred_uid not in catalog:
        raise KeyError(
            f"Target {preferred_uid!r} is not an eligible semantic_unit; give this question a new target: {query_text!r}"
        )
    if preferred_uid in claimed_by_other_topics:
        raise ValueError(f"Target {preferred_uid!r} already belongs to another topic: {query_text!r}")
    return preferred_uid


def _assert_zero_holdout_leakage_and_jaccard(specs: list[dict[str, Any]]) -> None:
    tune_topics = {str(q["topic_id"]) for q in specs if q["partition"] != "final_holdout"}
    hold_topics = {str(q["topic_id"]) for q in specs if q["partition"] == "final_holdout"}
    tune_targets = {
        str(q["target_record_id"])
        for q in specs
        if q["partition"] != "final_holdout" and q.get("target_record_id")
    }
    hold_targets = {
        str(q["target_record_id"])
        for q in specs
        if q["partition"] == "final_holdout" and q.get("target_record_id")
    }
    if tune_topics & hold_topics:
        raise ValueError(f"Topic overlap between tuning and final_holdout: {sorted(tune_topics & hold_topics)}")
    if tune_targets & hold_targets:
        raise ValueError(f"Target overlap between tuning and final_holdout: {sorted(tune_targets & hold_targets)}")
    for i in range(len(specs)):
        for j in range(i + 1, len(specs)):
            if specs[i]["topic_id"] == specs[j]["topic_id"]:
                continue
            sim = content_jaccard(str(specs[i]["query_text"]), str(specs[j]["query_text"]))
            if sim > 0.68 + 1e-9:
                raise ValueError(
                    f"Cross-query Jaccard {sim:.4f} > 0.68 between {specs[i]['query_id']} and {specs[j]['query_id']}"
                )


# Resume tuning queries mirror production: resume_graph_engine retrieves with job-description text
# (c0_binding.build_query_for_section -> jd_payload.jd_text), so each query is one JD requirement bullet.
# A JD never names the candidate's employers, never asks "how did the candidate", and never
# restates the resume claim verbatim. Sealed final_holdout rows are SHA-locked and exempt.
RESUME_JD_QUERY_MAX_WORDS = 16
RESUME_JD_QUERY_MIN_WORDS = 4
RESUME_JD_MAX_COPIED_RUN = 3  # longest contiguous content-token run shared with the target record
_INTERROGATIVE_LEAD_RE = re.compile(r"^\s*(how|what|which|who|when|where|why|does|did|is|are)\b", re.IGNORECASE)
_CANDIDATE_EMPLOYER_RE = re.compile(
    r"\b(?:slalom|unify|ibm|ey|ernst|insurtech|towers\s+perrin|aetna|the\s+candidate)\b|\bING\b",
    re.IGNORECASE,
)


def _content_token_sequence(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]{3,}", text.lower()) if t not in _STOPWORDS]


def _longest_shared_token_run(query_text: str, target_text: str) -> int:
    q_seq, t_seq = _content_token_sequence(query_text), _content_token_sequence(target_text)
    best = 0
    prev = [0] * (len(t_seq) + 1)
    for qt in q_seq:
        cur = [0] * (len(t_seq) + 1)
        for j, tt in enumerate(t_seq, start=1):
            if qt == tt:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def audit_resume_jd_query_clarity(specs: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return clarity violations for resume tuning queries (empty list means PASS)."""
    issues: list[str] = []
    for q in specs:
        if q.get("surface") != "resume_graph_engine" or q.get("partition") == "final_holdout":
            continue
        qid = str(q["query_id"])
        qtxt = str(q["query_text"])
        n_words = len(qtxt.split())
        if not RESUME_JD_QUERY_MIN_WORDS <= n_words <= RESUME_JD_QUERY_MAX_WORDS:
            issues.append(
                f"{qid}: {n_words} words (JD bullet must be {RESUME_JD_QUERY_MIN_WORDS}-{RESUME_JD_QUERY_MAX_WORDS})"
            )
        if qtxt.rstrip().endswith("?") or _INTERROGATIVE_LEAD_RE.match(qtxt):
            issues.append(f"{qid}: phrased as a question, not a JD requirement")
        if m := _CANDIDATE_EMPLOYER_RE.search(qtxt):
            issues.append(f"{qid}: names the candidate or their employer ({m.group(0)!r})")
        run = _longest_shared_token_run(qtxt, str(q.get("ground_truth_summary") or ""))
        if run > RESUME_JD_MAX_COPIED_RUN:
            issues.append(f"{qid}: copies a {run}-token run from its target record")
    return issues


def _build_all_query_specs(catalog: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    topic_anchor: dict[str, str] = {}
    used_anchors: set[str] = set()
    specs: list[dict[str, Any]] = []
    # Sealed holdout targets are reserved first so a tuning query whose preferred record left the
    # graph can never be re-anchored onto a holdout answer (holdout leakage).
    sealed_targets = {str(spec[5]) for spec in WAVE3_SEALED_HOLDOUT_ANSWERABLE_SPECS}

    for qid, tid, part, surf, tier, style, pref_uid, qtxt in _CORPUS_FIRST_SPECS:
        if tid not in topic_anchor:
            resolved_uid = _resolve_live_anchor_unit_id(pref_uid, qtxt, catalog, used_anchors | sealed_targets)
            topic_anchor[tid] = resolved_uid
            used_anchors.add(resolved_uid)
        live_uid = topic_anchor[tid]
        gt_core, _ = split_core_and_boilerplate(str(catalog[live_uid]["retrieval_text"]))
        specs.append(
            {
                "query_id": qid,
                "topic_id": tid,
                "topic_family": tid,
                "partition": part,
                "surface": surf,
                "target_section": "executive_summary" if surf == "resume_graph_engine" else surf,
                "tier": tier,
                "phrasing_type": style,
                "answerable": True,
                "target_record_id": live_uid,
                "ground_truth_summary": gt_core,
                "query_text": qtxt,
            }
        )
    for qid, tid, surf, tier, style, target_uid, qtxt in WAVE3_SEALED_HOLDOUT_ANSWERABLE_SPECS:
        if target_uid not in catalog:
            raise KeyError(f"Wave 3 sealed holdout target {target_uid!r} missing from eligible semantic_unit catalog.")
        if target_uid in used_anchors:
            raise ValueError(f"Wave 3 sealed holdout target {target_uid!r} collides with existing anchor.")
        used_anchors.add(target_uid)
        gt_core, _ = split_core_and_boilerplate(str(catalog[target_uid]["retrieval_text"]))
        specs.append(
            {
                "query_id": qid,
                "topic_id": tid,
                "topic_family": tid,
                "partition": "final_holdout",
                "surface": surf,
                "target_section": "executive_summary" if surf == "resume_graph_engine" else surf,
                "tier": tier,
                "phrasing_type": style,
                "answerable": True,
                "target_record_id": target_uid,
                "ground_truth_summary": gt_core,
                "query_text": qtxt,
            }
        )
    all_negatives = list(_NEGATIVE_PROBES) + [
        (qid, tid, "final_holdout", surf, qtxt)
        for qid, tid, surf, qtxt in WAVE3_SEALED_HOLDOUT_NEGATIVE_SPECS
    ]
    for qid, tid, part, surf, qtxt in all_negatives:
        specs.append(
            {
                "query_id": qid,
                "topic_id": tid,
                "topic_family": tid,
                "partition": part,
                "surface": surf,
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
        raise ValueError(f"QRELS query set rigor check failed: {rigor['issues']}")
    clarity_issues = audit_resume_jd_query_clarity(specs)
    if clarity_issues:
        raise ValueError(f"Resume JD query clarity check failed: {clarity_issues}")
    _assert_zero_holdout_leakage_and_jaccard(specs)
    return specs


def _extract_quad_channel_rankings_from_head(
    retriever: QuadGraphHybridRetriever,
    conn: sqlite3.Connection,
    query_text: str,
    q_head: Any,
    allowed_ids: set[str],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    cap = len(allowed_ids)
    dense_pairs = retriever.vector_cache.score_query(q_head.dense_vector, allowed_ids=allowed_ids, top_k=cap)
    sparse_pairs = retriever.sparse_cache.score_query(q_head.learned_sparse_weights, allowed_ids=allowed_ids, top_k=cap)
    bm25_pairs = _rank_bm25_corpus(conn, query_text, allowed_ids)
    colbert_pairs = retriever.colbert_cache.score_admitted(q_head.colbert_vectors, sorted(allowed_ids))

    dense_ranks = {rid: r for r, (rid, _) in enumerate(dense_pairs, start=1)}
    sparse_ranks = {rid: r for r, (rid, _) in enumerate(sparse_pairs, start=1)}
    bm25_ranks = {rid: r for r, (rid, _) in enumerate(bm25_pairs, start=1)}
    colbert_ranks = {rid: r for r, (rid, _) in enumerate(colbert_pairs, start=1)}
    dense_map, sparse_map, bm25_map, colbert_map = (
        dict(dense_pairs), dict(sparse_pairs), dict(bm25_pairs), dict(colbert_pairs)
    )

    weights = CANONICAL_QRELS_RRF_WEIGHTS
    fused_rows: list[dict[str, Any]] = []
    for rid in sorted(allowed_ids):
        rrf = (
            weights["dense"] / (60 + dense_ranks.get(rid, 1000))
            + weights["sparse"] / (60 + sparse_ranks.get(rid, 1000))
            + weights["bm25"] / (60 + bm25_ranks.get(rid, 1000))
            + weights["colbert"] / (60 + colbert_ranks.get(rid, 1000))
        )
        d_sim = max(0.0, float(dense_map.get(rid, 0.0)))
        bm_hit = 1.0 if float(bm25_map.get(rid, 0.0)) > 0.0 else 0.0
        sp_hit = 1.0 if float(sparse_map.get(rid, 0.0)) > 0.0 else 0.0
        cb_sim = max(0.0, float(colbert_map.get(rid, 0.0)))
        support = (d_sim ** 2) * (0.30 + 0.30 * bm_hit + 0.20 * sp_hit + 0.20 * cb_sim)
        fused_rows.append({"record_id": rid, "score": round(rrf * support, 6)})
    fused_rows.sort(key=lambda r: (-r["score"], r["record_id"]))

    channel_rankings = {
        "dense": [{"record_id": rid, "score": float(sc)} for rid, sc in dense_pairs],
        "sparse": [{"record_id": rid, "score": float(sc)} for rid, sc in sparse_pairs],
        "colbert": [{"record_id": rid, "score": float(sc)} for rid, sc in colbert_pairs],
        "bm25": [{"record_id": rid, "score": float(sc)} for rid, sc in bm25_pairs],
    }
    return channel_rankings, fused_rows


def _assign_calibrated_grade(
    query: Mapping[str, Any],
    cand: Mapping[str, Any],
    target_employer: str,
) -> tuple[int, str]:
    if not query.get("answerable", True):
        return 0, "Unanswerable negative probe outside repository semantic-unit corpus."
    if cand.get("is_verified_target"):
        return 3, "Verified corpus-anchored target unit directly answering the query."
    q_toks = _content_tokens(str(query.get("query_text") or ""))
    c_toks = _content_tokens(str(cand.get("core_statement") or ""))
    overlap = len(q_toks & c_toks) / max(len(q_toks), 1)
    same_emp = bool(target_employer and cand.get("employer") == target_employer)
    if overlap >= 0.45 and same_emp:
        return 2, "Supporting evidence from same employer directly corroborating query claim."
    if overlap >= 0.22 or same_emp:
        return 1, "Marginal topical or employer background without directly answering the core query."
    return 0, "Irrelevant or off-topic confounder candidate."


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 3)


def _load_prior_human_sources(repo_root: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load the LIVE Studio ledger and queue first (never a stale backup), else legacy local qrels, else backup."""
    main_root = get_main_repo_root(repo_root)
    backup_dir = main_root / "artifacts/governance/pre_wave3a_qrels_backup"
    local_dir = repo_root / "data/qrels"

    def _first(*cands: Path) -> Path | None:
        return next((c for c in cands if c.is_file()), None)

    ledger_cand = _first(
        local_dir / "resume_qrels_human_label_ledger.v1.json",
        local_dir / "qrels_human_label_ledger.v1.json",
        backup_dir / "qrels_human_label_ledger.v1.json",
    )
    queue_cand = _first(
        local_dir / "resume_hitl_qrels_queue.v1.json",
        local_dir / "hitl_qrels_queue.v1.json",
        backup_dir / "hitl_qrels_queue.v1.json",
    )

    prior_ledger = json.loads(ledger_cand.read_text(encoding="utf-8")) if ledger_cand else {}
    prior_queue = json.loads(queue_cand.read_text(encoding="utf-8")) if queue_cand else []
    return (
        prior_ledger if isinstance(prior_ledger, dict) else {},
        prior_queue if isinstance(prior_queue, list) else [],
    )


def _count_ledger_labels(ledger: Mapping[str, Any]) -> int:
    return sum(
        len(e.get("record_grades") or {}) + len(e.get("quarantined_records") or {})
        for e in (ledger.get("human_graded_queries") or ())
        if isinstance(e, Mapping)
    )


def _pin_queue_with_ledger_grades(
    prior_queue: list[dict[str, Any]], prior_ledger: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Stamp every ledger grade/tag/quarantine onto its queue slot so the picker keeps it verbatim."""
    by_qid = {
        str(e.get("query_id")): e
        for e in (prior_ledger.get("human_graded_queries") or ())
        if isinstance(e, Mapping) and e.get("query_id")
    }
    pinned = json.loads(json.dumps(prior_queue))
    for item in pinned:
        entry = by_qid.get(str(item.get("query_id") or ""), {})
        grades = entry.get("record_grades") or {}
        quar = entry.get("quarantined_records") or {}
        tags = entry.get("failure_tags") or {}
        for c in item.get("candidates") or ():
            rid = str(c.get("record_id") or "")
            if rid in quar:
                c["relevance_label"] = "Q"
            elif rid in grades:
                c["relevance_label"] = int(grades[rid])
            if rid in tags and tags[rid] and not c.get("failure_tags"):
                c["failure_tags"] = [t.strip() for t in str(tags[rid]).split("+") if t.strip()]
    return pinned


def _stamp_single_cand_status(cand: dict[str, Any]) -> None:
    lbl = cand.get("relevance_label")
    if lbl is None:
        return
    if isinstance(lbl, int) and not isinstance(lbl, bool) and lbl in (0, 1, 2):
        cand["label_status"] = "TAGGED" if cand.get("failure_tags") else "NEEDS_TAG"
        return
    cand["label_status"] = "COMPLETE"


def _stamp_candidate_needs_tag(queue: list[dict[str, Any]]) -> None:
    for q in queue:
        for cand in q.get("candidates") or ():
            _stamp_single_cand_status(cand)


def _partition_off_surface_ledger_grades(
    ledger_doc: dict[str, Any],
    stats: dict[str, int],
    *,
    expected_surface: str,
) -> tuple[dict[str, Any], dict[str, int]]:
    off_surface_cnt = 0
    for entry in ledger_doc.get("human_graded_queries") or ():
        if not isinstance(entry, dict):
            continue
        e_surf = str(entry.get("surface") or "").strip()
        if e_surf and e_surf != expected_surface:
            entry["retention_disposition"] = "retained_off_surface"
            off_surface_cnt += len(entry.get("record_grades") or {}) + len(entry.get("quarantined_records") or {})
    raw_off_page = int(stats.get("retained_off_page", 0))
    adj_off_page = max(0, raw_off_page - off_surface_cnt)
    updated_stats = {
        **stats,
        "retained_off_page": adj_off_page,
        "retained_off_surface": off_surface_cnt,
    }
    ledger_doc["retained_off_page_passage_labels"] = adj_off_page
    ledger_doc["retained_off_surface_passage_labels"] = off_surface_cnt
    ledger_doc["migration_stats"] = updated_stats
    return ledger_doc, updated_stats


CHANGED_WORDING_ARCHIVE_NAME = "human_labels_on_changed_wording.v1.json"
_LABEL_MAP_KEYS = ("record_grades", "quarantined_records", "passage_texts", "failure_tags", "canonical_failure_tags")


def _same_text(left: Any, right: Any) -> bool:
    return " ".join(str(left or "").split()).lower() == " ".join(str(right or "").split()).lower()


def _set_aside_changed_wording(
    new_queue: Sequence[Mapping[str, Any]],
    prior_ledger: Mapping[str, Any] | None,
    prior_queue: Sequence[Mapping[str, Any]] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Take out grades whose question or passage now reads differently: nobody graded the new words.

    The shared migration matches on (query_id, record_id) alone, so an edited passage that keeps its id would
    inherit a grade given to other words. Returns copies of the priors without those grades, plus the grades.
    """
    shown = {
        (str(q.get("query_id") or ""), str(c.get("record_id") or "")): c.get("core_statement")
        for q in new_queue
        for c in q.get("candidates") or ()
    }

    questions = {str(q.get("query_id") or ""): q.get("query_text") for q in new_queue}

    def _changed(query_id: str, record_id: str, query_text: Any, passage: Any) -> bool:
        question_now = questions.get(query_id)
        if question_now is not None and query_text and not _same_text(query_text, question_now):
            return True
        passage_now = shown.get((query_id, record_id))
        return passage_now is not None and not _same_text(passage, passage_now)

    set_aside: list[dict[str, Any]] = []
    ledger = json.loads(json.dumps(prior_ledger)) if prior_ledger else None
    for entry in (ledger or {}).get("human_graded_queries") or ():
        qid = str(entry.get("query_id") or "")
        graded = {**(entry.get("record_grades") or {}), **{k: "Q" for k in entry.get("quarantined_records") or {}}}
        for rid, grade in graded.items():
            passage = (entry.get("passage_texts") or {}).get(rid)
            if not _changed(qid, str(rid), entry.get("query_text"), passage):
                continue
            set_aside.append({
                "query_id": qid, "record_id": rid, "grade": grade, "query_text": entry.get("query_text"),
                "passage_text": passage, "failure_tags": (entry.get("failure_tags") or {}).get(rid, ""),
                "canonical_failure_tags": (entry.get("canonical_failure_tags") or {}).get(rid, ""),
            })
            for key in _LABEL_MAP_KEYS:
                if isinstance(entry.get(key), dict):
                    entry[key].pop(rid, None)
    queue = json.loads(json.dumps(list(prior_queue))) if prior_queue else None
    for page in queue or ():
        for cand in page.get("candidates") or ():
            if cand.get("relevance_label") is not None and _changed(
                str(page.get("query_id") or ""), str(cand.get("record_id") or ""),
                page.get("query_text"), cand.get("core_statement"),
            ):
                for key in ("relevance_label", "failure_tags", "canonical_failure_tags"):
                    cand.pop(key, None)
    return ledger, queue, set_aside


def _merge_changed_wording_archive(out_dir: Path, *groups: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The saved archive plus any new rows, without repeats; the studio never writes this file."""
    path = out_dir / CHANGED_WORDING_ARCHIVE_NAME
    rows = list(json.loads(path.read_text(encoding="utf-8"))["labels"]) if path.is_file() else []
    for row in (row for group in groups for row in group):
        if row not in rows:
            rows.append(dict(row))
    return rows


def _write_changed_wording_archive(out_dir: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    payload = {
        "schema_version": "1.0.0",
        "meaning": "Human grades kept with the exact words that were graded; the words shown today differ.",
        "labels": list(rows),
    }
    (out_dir / CHANGED_WORDING_ARCHIVE_NAME).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def migrate_verified_human_labels(
    new_queue: Sequence[Mapping[str, Any]],
    *,
    prior_ledger: Mapping[str, Any] | None = None,
    prior_queue: Sequence[Mapping[str, Any]] | None = None,
    project_id: str = "agents",
    corpus_digest: str = "",
    expected_surface: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, int]]:
    """Migrate verified human labels while tagging off-surface entries as `retained_off_surface` (never deleted).

    Grades given to words that have since changed are returned under `labels_on_changed_wording`, not applied.
    """
    prior_ledger, prior_queue, set_aside = _set_aside_changed_wording(new_queue, prior_ledger, prior_queue)
    migrated_q, ledger_doc, stats = cg_migrate_verified_human_labels(
        new_queue,
        prior_ledger=prior_ledger,
        prior_queue=prior_queue,
        project_id=project_id,
        corpus_digest=corpus_digest,
    )
    eff_surface = expected_surface
    if eff_surface is None and new_queue:
        surfaces = {str(q.get("surface") or "").strip() for q in new_queue if isinstance(q, Mapping)}
        if len(surfaces) == 1 and "" not in surfaces:
            eff_surface = next(iter(surfaces))
    if eff_surface:
        ledger_doc, stats = _partition_off_surface_ledger_grades(
            ledger_doc, stats, expected_surface=eff_surface
        )
    else:
        stats = {**stats, "retained_off_surface": 0}
        ledger_doc["retained_off_surface_passage_labels"] = 0
        ledger_doc["migration_stats"] = stats
    ledger_doc["labels_on_changed_wording"] = set_aside
    return migrated_q, ledger_doc, stats


def _collect_ledger_human_grades(
    ledger_doc: Mapping[str, Any],
    *,
    allowed_surface: str | None = None,
) -> tuple[dict[tuple[str, str], int], list[int], list[int]]:
    human_lookup: dict[tuple[str, str], int] = {}
    human_gold: list[int] = []
    blind_grader: list[int] = []
    for entry in ledger_doc.get("human_graded_queries") or ():
        if allowed_surface is not None:
            e_surf = str(entry.get("surface") or "").strip()
            if e_surf != allowed_surface or entry.get("retention_disposition") == "retained_off_surface":
                continue
        qid = str(entry.get("query_id") or "")
        p_texts = entry.get("passage_texts") or {}
        for rid, hg in (entry.get("record_grades") or {}).items():
            rid_s = str(rid)
            human_lookup[(qid, rid_s)] = int(hg)
            human_gold.append(int(hg))
            blind_grader.append(
                grade_blind_core_statement(entry, {"record_id": rid_s, "core_statement": p_texts.get(rid_s, "")})
            )
    return human_lookup, human_gold, blind_grader


def _judge_single_pooled_query(
    pq: Mapping[str, Any],
    catalog: Mapping[str, Mapping[str, Any]],
    human_lookup: Mapping[tuple[str, str], int],
) -> dict[str, Any]:
    qid = str(pq["query_id"])
    is_holdout = str(pq.get("partition") or "") == "final_holdout"
    t_rid = pq.get("target_record_id")
    target_emp = str(catalog[t_rid]["employer"]) if (t_rid and t_rid in catalog) else ""
    judged_cands: list[dict[str, Any]] = []
    for cand in pq["candidates"]:
        rid = str(cand["record_id"])
        if (qid, rid) in human_lookup:
            grade = human_lookup[(qid, rid)]
            rationale = "Verified human relevance judgment migrated from QRELS label ledger."
            source = "human_gold_blind_panel"
        elif is_holdout:
            is_tgt = bool(pq.get("answerable", True) and cand.get("is_verified_target"))
            grade = 3 if is_tgt else 0
            rationale = (
                "Sealed holdout verified right-answer target unit."
                if is_tgt
                else "Sealed holdout right-answer-position-only non-target candidate."
            )
            source = "sealed_holdout_target_only"
        else:
            grade, rationale = _assign_calibrated_grade(pq, cand, target_emp)
            source = "corpus_anchored_reference"
        judged_cands.append(
            {
                "record_id": rid,
                "grade": grade,
                "grade_source": source,
                "rationale": rationale,
                "fused_rank": cand["fused_rank"],
                "fused_score": cand["fused_score"],
                "dense_rank": cand["dense_rank"],
                "sparse_rank": cand["sparse_rank"],
                "colbert_rank": cand["colbert_rank"],
                "bm25_rank": cand["bm25_rank"],
                "is_verified_target": cand["is_verified_target"],
            }
        )
    return {
        "query_id": qid,
        "query_text": pq["query_text"],
        "topic_id": pq["topic_id"],
        "surface": pq["surface"],
        "partition": pq["partition"],
        "answerable": pq["answerable"],
        "target_record_id": pq["target_record_id"],
        "judged_candidates": judged_cands,
    }


def _build_sealed_holdout_query_entry(pq: Mapping[str, Any]) -> dict[str, Any]:
    ans = bool(pq.get("answerable", True))
    jc: list[dict[str, Any]] = []
    for cand in pq.get("candidates") or ():
        is_tgt = bool(ans and cand.get("is_verified_target"))
        g_val = 3 if is_tgt else 0
        jc.append(
            {
                "record_id": str(cand["record_id"]),
                "core_statement": str(cand.get("core_statement") or ""),
                "grade": g_val,
                "grader_grade": g_val,
                "grade_source": "verified_corpus_target" if is_tgt else "sealed_holdout_non_target",
                "inclusion_prob": 1.0,
                "is_verified_target": is_tgt,
                "fused_rank": cand.get("fused_rank"),
                "fused_score": cand.get("fused_score"),
                "dense_rank": cand.get("dense_rank"),
                "dense_score": cand.get("dense_score"),
                "sparse_rank": cand.get("sparse_rank"),
                "sparse_score": cand.get("sparse_score"),
                "bm25_rank": cand.get("bm25_rank"),
                "bm25_score": cand.get("bm25_score"),
                "colbert_rank": cand.get("colbert_rank"),
                "colbert_score": cand.get("colbert_score"),
            }
        )
    return {
        "query_id": str(pq["query_id"]),
        "topic_id": str(pq["topic_id"]),
        "query_text": str(pq["query_text"]),
        "query_route": classify_query_route(pq),
        "surface": str(pq["surface"]),
        "partition": "final_holdout",
        "split_role": "human_holdout_30pct",
        "phrasing_type": str(pq.get("phrasing_type") or ""),
        "tier": str(pq.get("tier") or ""),
        "answerable": ans,
        "target_record_id": pq.get("target_record_id"),
        "judged_candidates": jc,
    }


def _materialize_sealed_holdout_two_step_lock(
    pooled_queries: list[dict[str, Any]],
    *,
    part_path: Path,
    out_dir: Path,
    corpus_digest: str,
    now_utc: str,
    baseline_weights: Mapping[str, float],
    optimal_weights: Mapping[str, float],
    sealed_filename: str = "sealed_holdout_qrels.v1.json",
    lock_filename: str = "sealed_holdout_lock.v1.json",
    expected_surface: str | None = None,
) -> dict[str, Any]:
    holdout_qs = [
        _build_sealed_holdout_query_entry(pq)
        for pq in pooled_queries
        if str(pq.get("partition") or "") == "final_holdout"
    ]
    if expected_surface is not None:
        assert_single_surface_queue(holdout_qs, expected_surface=expected_surface)
    ans_cnt = sum(1 for q in holdout_qs if q["answerable"])
    unans_cnt = len(holdout_qs) - ans_cnt
    if expected_surface == "resume_graph_engine":
        if ans_cnt < 95 or unans_cnt < 10:
            raise ValueError(
                f"Resume sealed holdout below floor: answerable={ans_cnt} (need >=95), unanswerable={unans_cnt} (need >=10)."
            )
    sealed_path = out_dir / sealed_filename
    lock_path = out_dir / lock_filename

    sealed_payload: dict[str, Any] = {
        "schema": "urn:core-governance:qrels-sealed-holdout:1.0.0",
        "corpus_digest": corpus_digest,
        "scoring_mode": "verified_target_position_only",
        "holdout_query_count": len(holdout_qs),
        "answerable_count": ans_cnt,
        "unanswerable_count": unans_cnt,
        "queries": holdout_qs,
    }
    if expected_surface is not None:
        sealed_payload["surface"] = expected_surface
    sealed_path.write_text(json.dumps(sealed_payload, indent=2) + "\n", encoding="utf-8")
    sealed_sha = hashlib.sha256(sealed_path.read_bytes()).hexdigest()
    cal_part_sha = hashlib.sha256(part_path.read_bytes()).hexdigest()
    cal_q_cnt = sum(1 for pq in pooled_queries if str(pq.get("partition") or "") != "final_holdout")

    lock_receipt: dict[str, Any] = {
        "schema": "urn:core-governance:qrels-grader-lock-receipt:1.0.0",
        "locked_at_utc": now_utc,
        "corpus_digest": corpus_digest,
        "grader_sha256": cg_compute_grader_source_sha256(),
        "calibration_dataset_relpath": f"data/qrels/{part_path.name}",
        "calibration_only_dataset_sha256": cal_part_sha,
        "calibration_query_count": cal_q_cnt,
        "sealed_holdout_relpath": f"data/qrels/{sealed_filename}",
        "sealed_holdout_sha256": sealed_sha,
        "sealed_holdout_query_count": len(holdout_qs),
        "sealed_holdout_answerable_count": ans_cnt,
        "sealed_holdout_unanswerable_count": unans_cnt,
    }
    if expected_surface is not None:
        lock_receipt["surface"] = expected_surface
    lock_receipt["lock_digest"] = hashlib.sha256(
        json.dumps(lock_receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    lock_path.write_text(json.dumps(lock_receipt, indent=2) + "\n", encoding="utf-8")

    ro_eval = score_sealed_holdout_in_readonly_subprocess(
        lock_receipt_path=lock_path,
        calibration_dataset_path=part_path,
        sealed_holdout_path=sealed_path,
        baseline_weights=baseline_weights,
        optimal_weights=optimal_weights,
        rrf_k=60,
    )
    if int(ro_eval.get("false_abstains", 0)) != 0:
        raise ValueError(f"Sealed holdout false_abstains={ro_eval.get('false_abstains')} != 0 on {sealed_filename}")
    return {
        "sealed_holdout_path": str(sealed_path),
        "sealed_holdout_sha256": sealed_sha,
        "lock_receipt_path": str(lock_path),
        "lock_digest": lock_receipt["lock_digest"],
        "holdout_query_count": len(holdout_qs),
        "answerable_count": ans_cnt,
        "unanswerable_count": unans_cnt,
        "readonly_subprocess_eval": ro_eval,
    }


def _build_evaluated_queries_and_interim_receipt(
    pooled_queries: list[dict[str, Any]],
    catalog: Mapping[str, Mapping[str, Any]],
    ledger_doc: Mapping[str, Any],
    grader_sha: str,
    now_utc: str,
    *,
    allowed_surface: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    human_lookup, human_gold, blind_grader = _collect_ledger_human_grades(
        ledger_doc, allowed_surface=allowed_surface
    )
    evaluated_queries = [_judge_single_pooled_query(pq, catalog, human_lookup) for pq in pooled_queries]
    ck = compute_cohens_kappa(human_gold, blind_grader) if human_gold else 0.0
    qwk = compute_quadratic_weighted_kappa(human_gold, blind_grader) if human_gold else 0.0
    eq_sha, art_sha = compute_kappa_receipt_hashes(evaluated_queries, human_gold, blind_grader, ck, qwk)
    remaining = int(ledger_doc.get("remaining_passage_labels_to_collect", 200))
    receipt = {
        "calibration_protocol": "INV-QRELS-BLIND-ATOMIC-CORE-GRADING",
        "collection_status": "COMPLETED" if remaining == 0 else "IN_PROGRESS_HUMAN_LABELING",
        "calibrated_at": now_utc,
        "external_api_cost_usd": 0.0,
        "grader_source_sha256": grader_sha,
        "target_human_passage_labels": int(ledger_doc.get("target_human_passage_labels", 200)),
        "total_human_queries": int(ledger_doc.get("total_human_queries", 0)),
        "total_human_passage_labels": len(human_gold),
        "remaining_passage_labels_to_collect": remaining,
        "anchor_passages_evaluated": len(human_gold),
        "human_gold_grades": human_gold,
        "blind_grader_grades": blind_grader,
        "cohens_kappa": ck,
        "quadratic_weighted_kappa": qwk,
        "kappa_threshold": 0.80,
        "evaluated_queries_sha256": eq_sha,
        "artifact_sha256": art_sha,
    }
    return evaluated_queries, receipt


def ensure_50_query_cohort_preserving_ledger(
    pending_queue: list[dict[str, Any]],
    ledger: Mapping[str, Any],
    pool_payload: Mapping[str, Any],
    *,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
    target_queries: int = 50,
    batch_size: int = 10,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Backward-compatible helper delegating to centralized `core-governance` leverage picker and label migration."""
    _ = catalog, batch_size
    corpus_digest = str(pool_payload.get("corpus_digest") or "")
    eff_pool = pool_payload
    pool_surf = str(pool_payload.get("surface") or "").strip()
    if pool_surf == "resume_graph_engine":
        eff_pool = {
            **pool_payload,
            "queries": [
                q for q in (pool_payload.get("queries") or ())
                if str(q.get("surface") or "").strip() == "resume_graph_engine"
            ],
        }
    base_queue = (
        pending_queue[:target_queries]
        if len(pending_queue) >= target_queries
        else cg_populate_hitl_qrels_queue_from_pool(
            eff_pool,
            target_queries=target_queries,
            seed=42,
            max_intra_panel_jaccard=0.28,
            exclude_final_holdout=True,
            pin_prior_grades=False,
            max_record_reuse=QRELS_MAX_RECORD_REUSE,
            exempt_targets=True,
        )
    )
    if pool_surf == "resume_graph_engine":
        assert_single_surface_queue(base_queue, expected_surface="resume_graph_engine")
    migrated_q, _ledger_doc, _stats = migrate_verified_human_labels(
        base_queue,
        prior_ledger=ledger,
        project_id="agents-resume",
        corpus_digest=corpus_digest,
        expected_surface="resume_graph_engine" if pool_surf == "resume_graph_engine" else None,
    )
    _stamp_candidate_needs_tag(migrated_q)
    me_report = cg_verify_qrels_mutual_exclusivity(
        migrated_q,
        max_intra_panel_jaccard=0.28,
        max_cross_panel_passage_jaccard=0.60,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
        pool=eff_pool,
    )
    lev_report = panel_leverage_report(migrated_q, eff_pool)
    me_report["leverage_gates"] = validate_leverage_gates(lev_report, pool=eff_pool, fail_closed=True)
    if pool_surf == "resume_graph_engine":
        me_report["surface_isolation"] = assert_single_surface_queue(
            migrated_q, expected_surface="resume_graph_engine"
        )
    me_report["blind_negative_probes_interleaved"] = sum(
        1 for item in migrated_q if not bool(item.get("answerable", True))
    )
    return migrated_q, me_report


def _build_resume_partitions_payload(
    resume_specs: Sequence[Mapping[str, Any]],
    corpus_digest: str,
) -> dict[str, Any]:
    parts: dict[str, Any] = {
        "schema_version": "2.0.0",
        "surface": "resume_graph_engine",
        "corpus_digest": corpus_digest,
        "partition_strategy": "topic_grouped_zero_family_leakage",
        "topic_assignments": {"dev": [], "calibration": [], "final_holdout": []},
        "query_partitions": {"dev": [], "calibration": [], "final_holdout": []},
    }
    for q in resume_specs:
        part = str(q["partition"])
        tid = str(q["topic_id"])
        if tid not in parts["topic_assignments"][part]:
            parts["topic_assignments"][part].append(tid)
        parts["query_partitions"][part].append(str(q["query_id"]))
    parts["summary"] = {
        "total_queries": len(resume_specs),
        "dev_queries": len(parts["query_partitions"]["dev"]),
        "calibration_queries": len(parts["query_partitions"]["calibration"]),
        "final_holdout_queries": len(parts["query_partitions"]["final_holdout"]),
    }
    return parts


class _PooledGraph(NamedTuple):
    """One pooling run over the current career graph. Nothing in it has been written to disk."""

    corpus_digest: str
    catalog: dict[str, dict[str, Any]]
    query_set: list[dict[str, Any]]
    query_embeddings: dict[str, tuple[float, ...]]
    partitions: dict[str, Any]
    pooled_queries: list[dict[str, Any]]
    pool_payload: dict[str, Any]


def _pool_current_career_graph(repo_root: Path) -> _PooledGraph:
    """Encode every benchmark question locally and rank it against the current career graph."""
    db_path = _resolve_sqlite_path(repo_root)
    corpus_digest = hashlib.sha256(db_path.read_bytes()).hexdigest()

    model_dir = resolve_local_bge_m3_model_dir()
    if model_dir is None:
        raise FileNotFoundError("Local BGE-M3 directory not found.")

    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    per_query_ms: list[float] = []
    try:
        catalog = _load_semantic_unit_catalog(conn)
        all_specs = _build_all_query_specs(catalog)
        allowed_ids = set(catalog.keys())
        retriever = QuadGraphHybridRetriever(conn, db_path=str(db_path))

        meta_row = conn.execute(
            "SELECT graph_count_summary FROM graph_metadata ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        digest = str(meta_row[0]) if meta_row and meta_row[0] else ""
        retriever.vector_cache.ensure_loaded(conn, db_path=str(db_path), digest=digest)
        retriever.sparse_cache.ensure_loaded(conn, db_path=str(db_path), digest=digest)
        retriever.colbert_cache.ensure_loaded(conn, db_path=str(db_path), digest=digest)

        t_enc_start = time.perf_counter()
        _, q_heads = encode_texts_bge_m3_multi_head(
            [q["query_text"] for q in all_specs],
            model_path=model_dir,
            batch_size=32,
            max_colbert_tokens=16,
        )
        encode_total_ms = round((time.perf_counter() - t_enc_start) * 1000.0, 3)

        partitions: dict[str, Any] = {
            "schema_version": "2.0.0",
            "corpus_digest": corpus_digest,
            "partition_strategy": "topic_grouped_zero_family_leakage",
            "topic_assignments": {"dev": [], "calibration": [], "final_holdout": []},
            "query_partitions": {"dev": [], "calibration": [], "final_holdout": []},
        }
        query_set: list[dict[str, Any]] = []
        query_embeddings: dict[str, tuple[float, ...]] = {}
        pooled_queries: list[dict[str, Any]] = []

        for q, q_head in zip(all_specs, q_heads):
            part = q["partition"]
            if q["topic_id"] not in partitions["topic_assignments"][part]:
                partitions["topic_assignments"][part].append(q["topic_id"])
            partitions["query_partitions"][part].append(q["query_id"])
            query_embeddings[q["query_id"]] = tuple(float(v) for v in q_head.dense_vector)
            query_set.append(q)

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
            deep = build_trec_depth_k_query_pool(
                q,
                ch_ranks,
                catalog=catalog,
                fused_ranking=fused,
                top_k_per_channel=60,
                max_diverse_scan_rank=300,
            )
            primary_ids = {str(c["record_id"]) for c in pooled["candidates"]}
            pooled["reserve_candidates"] = [c for c in deep["candidates"] if str(c["record_id"]) not in primary_ids]
            pooled["ground_truth_summary"] = q["ground_truth_summary"]
            pooled["phrasing_type"] = q["phrasing_type"]
            pooled["tier"] = q["tier"]
            pooled["corpus_digest"] = corpus_digest
            pooled_queries.append(pooled)
    finally:
        conn.close()

    dominance = compute_pre_grading_dominance_audit(pooled_queries)
    sorted_ms = sorted(per_query_ms)
    latency_stats = {
        "measurement_method": "live_time_perf_counter",
        "query_count": len(per_query_ms),
        "bge_m3_batch_encode_total_ms": encode_total_ms,
        "bge_m3_batch_encode_avg_ms": round(encode_total_ms / max(len(per_query_ms), 1), 3),
        "stage1_p50_ms": _percentile(sorted_ms, 50.0),
        "stage1_p95_ms": _percentile(sorted_ms, 95.0),
        "stage1_max_ms": round(max(sorted_ms), 3) if sorted_ms else 0.0,
        "stage1_mean_ms": round(sum(per_query_ms) / max(len(per_query_ms), 1), 3),
    }

    partitions["summary"] = {
        "total_queries": len(query_set),
        "dev_queries": len(partitions["query_partitions"]["dev"]),
        "calibration_queries": len(partitions["query_partitions"]["calibration"]),
        "final_holdout_queries": len(partitions["query_partitions"]["final_holdout"]),
    }
    pool_payload = {
        "schema_version": "2.0.0",
        "surface": "multi_surface",
        "corpus_digest": corpus_digest,
        "presentation_seed": 42,
        "total_queries": len(pooled_queries),
        "total_candidates": sum(q["candidate_count"] for q in pooled_queries),
        "live_latency_measurement": latency_stats,
        "pre_grading_dominance_audit": dominance,
        "queries": pooled_queries,
    }

    _pool_dump = os.environ.get("QRELS_POOL_DUMP_PATH")
    if _pool_dump:
        Path(_pool_dump).write_text(json.dumps(pool_payload), encoding="utf-8")
    return _PooledGraph(corpus_digest, catalog, query_set, query_embeddings, partitions, pooled_queries, pool_payload)


def _resume_pool_payload(pool_payload: Mapping[str, Any]) -> dict[str, Any]:
    """The resume-only share of a pool, with its own totals and dominance audit."""
    resume_pooled = [pq for pq in pool_payload["queries"] if pq["surface"] == "resume_graph_engine"]
    assert_single_surface_queue(resume_pooled, expected_surface="resume_graph_engine")
    return {
        **pool_payload,
        "surface": "resume_graph_engine",
        "total_queries": len(resume_pooled),
        "total_candidates": sum(q["candidate_count"] for q in resume_pooled),
        "pre_grading_dominance_audit": compute_pre_grading_dominance_audit(resume_pooled),
        "queries": resume_pooled,
    }


POOL_FILENAMES = ("qrels_authentic_candidate_pool.v1.json", "resume_qrels_authentic_candidate_pool.v1.json")


def _check_committed_files_against_pool(
    label: str,
    pool: Mapping[str, Any],
    queue: Sequence[Mapping[str, Any]],
    ledger: Mapping[str, Any],
    evaluated_queries: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Run every queue gate of the full build on a committed queue; raise when the new pool does not fit it."""
    coverage = audit_pool_coverage(pool, evaluated_queries=evaluated_queries, queue=queue)
    if coverage["failures"]:
        raise ValueError(f"QRELS_POOL_DOES_NOT_MATCH_COMMITTED_FILES ({label}): {'; '.join(coverage['failures'])}")
    exclusivity = cg_verify_qrels_mutual_exclusivity(
        queue,
        ledger,
        max_intra_panel_jaccard=0.28,
        max_cross_panel_passage_jaccard=0.60,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
        pool=pool,
    )
    gates = validate_leverage_gates(panel_leverage_report(queue, pool), pool=pool, fail_closed=True)
    return {
        "queue_queries": len(queue),
        "pool_coverage": coverage,
        "is_mutually_exclusive": exclusivity["is_mutually_exclusive"],
        "leverage_gates": gates,
    }


def refresh_candidate_pools(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Rebuild only the two untracked pool files, after checking them against the committed label files.

    The committed queues, ledgers and ground truth are read and never written. If they do not fit the new pools,
    this raises and leaves the old pools in place: that needs a decision about the queues, not a new pool.
    """
    qdir = repo_root / "data/qrels"

    def _committed(name: str) -> Any:
        return json.loads((qdir / name).read_text(encoding="utf-8"))

    pool_payload = _pool_current_career_graph(repo_root).pool_payload
    resume_pool = _resume_pool_payload(pool_payload)
    judged = _committed("qrels_independent_ground_truth.v1.json")["evaluated_queries"]
    resume_judged = [q for q in judged if q["surface"] == "resume_graph_engine"]
    checks: dict[str, Any] = {}
    for label, prefix, pool, rows in (
        ("all_surfaces", "", pool_payload, judged),
        ("resume", "resume_", resume_pool, resume_judged),
    ):
        queue = _committed(f"{prefix}hitl_qrels_queue.v1.json")
        ledger = _committed(f"{prefix}qrels_human_label_ledger.v1.json")
        if label == "resume":
            assert_single_surface_queue(queue, expected_surface="resume_graph_engine")
        checks[label] = _check_committed_files_against_pool(label, pool, queue, ledger, rows)

    # Both are turned into text first, so a pool that cannot be saved never leaves a new one beside an old one.
    texts = [json.dumps(pool, indent=2) + "\n" for pool in (pool_payload, resume_pool)]
    for name, text in zip(POOL_FILENAMES, texts, strict=True):
        atomic_write_text(qdir / name, text)
    return {
        "status": "PASS",
        "corpus_digest": pool_payload["corpus_digest"],
        "total_queries": pool_payload["total_queries"],
        "total_candidates": pool_payload["total_candidates"],
        "pools_written": {
            name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in zip(POOL_FILENAMES, texts, strict=True)
        },
        "checks": checks,
    }


def _run_unified_qrels_build(repo_root: Path, *, write_ground_truth: bool) -> dict[str, Any]:
    grader_sha = compute_grader_source_sha256()
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    prior_ledger, prior_queue = _load_prior_human_sources(repo_root)
    corpus_digest, catalog, query_set, query_embeddings, partitions, pooled_queries, pool_payload = (
        _pool_current_career_graph(repo_root)
    )
    strat_summary = audit_cosine_stratification(query_embeddings, query_set)

    out_dir = repo_root / "data/qrels"
    out_dir.mkdir(parents=True, exist_ok=True)
    qs_path = out_dir / "qrels_query_set.v1.json"
    part_path = out_dir / "qrels_partitions.v1.json"
    pool_path = out_dir / "qrels_authentic_candidate_pool.v1.json"
    ledger_path = out_dir / "qrels_human_label_ledger.v1.json"
    queue_path = out_dir / "hitl_qrels_queue.v1.json"
    gt_path = out_dir / "qrels_independent_ground_truth.v1.json"
    wt_path = out_dir / "qrels_weight_calibration_results.v1.json"

    qs_payload = {
        "schema_version": "2.0.0",
        "corpus_digest": corpus_digest,
        "total_queries": len(query_set),
        "answerable_count": sum(1 for q in query_set if q["answerable"]),
        "unanswerable_count": sum(1 for q in query_set if not q["answerable"]),
        "stratification_audit": strat_summary,
        "queries": query_set,
    }
    prior_label_count = _count_ledger_labels(prior_ledger)
    tuning_only_pool = {
        **pool_payload,
        "queries": [q for q in pooled_queries if q["partition"] != "final_holdout"],
    }
    fresh_queue = cg_populate_hitl_qrels_queue_from_pool(
        tuning_only_pool,
        target_queries=50,
        seed=42,
        max_intra_panel_jaccard=0.28,
        exclude_final_holdout=True,
        pin_prior_grades=False,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
    )
    migrated_queue, ledger_doc, migration_stats = migrate_verified_human_labels(
        fresh_queue,
        prior_ledger=prior_ledger,
        prior_queue=prior_queue,
        project_id="agents-resume",
        corpus_digest=corpus_digest,
    )
    _stamp_candidate_needs_tag(migrated_queue)
    changed_wording = ledger_doc.pop("labels_on_changed_wording")
    migrated_label_count = _count_ledger_labels(ledger_doc) + len(changed_wording)
    if migrated_label_count < prior_label_count:
        raise RuntimeError(
            f"LABEL_LOSS_GUARD: rebuild would lower human labels {prior_label_count} -> {migrated_label_count}; aborting before any write."
        )
    ledger_doc["frozen_blind_grader_module"] = "apps_eval/qrels/qrels_blind_grader.py"
    ledger_doc["frozen_blind_grader_sha256"] = grader_sha
    ledger_doc["migration_stats"] = migration_stats

    me_report = cg_verify_qrels_mutual_exclusivity(
        migrated_queue,
        ledger_doc,
        max_intra_panel_jaccard=0.28,
        max_cross_panel_passage_jaccard=0.60,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
        pool=pool_payload,
    )
    lev_report = panel_leverage_report(migrated_queue, pool_payload)
    lev_gates = validate_leverage_gates(lev_report, pool=pool_payload, fail_closed=True)
    me_report["leverage_gates"] = lev_gates
    me_report["blind_negative_probes_interleaved"] = sum(
        1 for item in migrated_queue if not bool(item.get("answerable", True))
    )

    # --- Dedicated `resume_graph_engine` single-surface suite ---
    resume_specs = [q for q in query_set if q["surface"] == "resume_graph_engine"]
    assert_single_surface_queue(resume_specs, expected_surface="resume_graph_engine")
    resume_rigor = validate_query_set_rigor(resume_specs)
    if resume_rigor["status"] != "PASS":
        raise ValueError(f"Resume-scoped QRELS rigor check failed: {resume_rigor['issues']}")
    _assert_zero_holdout_leakage_and_jaccard(resume_specs)

    resume_embeddings = {q["query_id"]: query_embeddings[q["query_id"]] for q in resume_specs}
    resume_strat_summary = audit_cosine_stratification(resume_embeddings, resume_specs)
    resume_partitions = _build_resume_partitions_payload(resume_specs, corpus_digest)
    resume_qs_payload = {
        "schema_version": "2.0.0",
        "surface": "resume_graph_engine",
        "corpus_digest": corpus_digest,
        "total_queries": len(resume_specs),
        "answerable_count": sum(1 for q in resume_specs if q["answerable"]),
        "unanswerable_count": sum(1 for q in resume_specs if not q["answerable"]),
        "stratification_audit": resume_strat_summary,
        "queries": resume_specs,
    }
    resume_pool_payload = _resume_pool_payload(pool_payload)
    resume_pooled = resume_pool_payload["queries"]
    resume_tuning_only_pool = {
        **resume_pool_payload,
        "queries": [q for q in resume_pooled if q["partition"] != "final_holdout"],
    }
    resume_fresh_queue = cg_populate_hitl_qrels_queue_from_pool(
        resume_tuning_only_pool,
        target_queries=50,
        seed=42,
        max_intra_panel_jaccard=0.28,
        exclude_final_holdout=True,
        pin_prior_grades=False,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
    )
    resume_surface_audit = assert_single_surface_queue(
        resume_fresh_queue, expected_surface="resume_graph_engine"
    )
    resume_migrated_queue, resume_ledger_doc, resume_migration_stats = migrate_verified_human_labels(
        resume_fresh_queue,
        prior_ledger=prior_ledger,
        prior_queue=prior_queue,
        project_id="agents-resume",
        corpus_digest=corpus_digest,
        expected_surface="resume_graph_engine",
    )
    _stamp_candidate_needs_tag(resume_migrated_queue)
    assert_single_surface_queue(resume_migrated_queue, expected_surface="resume_graph_engine")
    resume_changed_wording = resume_ledger_doc.pop("labels_on_changed_wording")
    resume_migrated_label_count = _count_ledger_labels(resume_ledger_doc) + len(resume_changed_wording)
    if resume_migrated_label_count < prior_label_count:
        raise RuntimeError(
            f"LABEL_LOSS_GUARD: Resume rebuild would lower human labels {prior_label_count} -> {resume_migrated_label_count}; aborting before any write."
        )
    resume_ledger_doc["frozen_blind_grader_module"] = "apps_eval/qrels/qrels_blind_grader.py"
    resume_ledger_doc["frozen_blind_grader_sha256"] = grader_sha
    resume_ledger_doc["migration_stats"] = resume_migration_stats
    resume_ledger_doc["project_id"] = "agents-resume"

    resume_me_report = cg_verify_qrels_mutual_exclusivity(
        resume_migrated_queue,
        resume_ledger_doc,
        max_intra_panel_jaccard=0.28,
        max_cross_panel_passage_jaccard=0.60,
        max_record_reuse=QRELS_MAX_RECORD_REUSE,
        exempt_targets=True,
        pool=resume_pool_payload,
    )
    resume_lev_report = panel_leverage_report(resume_migrated_queue, resume_pool_payload)
    resume_lev_gates = validate_leverage_gates(resume_lev_report, pool=resume_pool_payload, fail_closed=True)
    resume_me_report["leverage_gates"] = resume_lev_gates
    resume_me_report["surface_isolation"] = resume_surface_audit
    resume_me_report["blind_negative_probes_interleaved"] = sum(
        1 for item in resume_migrated_queue if not bool(item.get("answerable", True))
    )

    qs_path.write_text(json.dumps(qs_payload, indent=2) + "\n", encoding="utf-8")
    part_path.write_text(json.dumps(partitions, indent=2) + "\n", encoding="utf-8")
    pool_path.write_text(json.dumps(pool_payload, indent=2) + "\n", encoding="utf-8")
    queue_path.write_text(json.dumps(migrated_queue, indent=2) + "\n", encoding="utf-8")
    ledger_path.write_text(json.dumps({**ledger_doc, "project_id": "agents-resume"}, indent=2) + "\n", encoding="utf-8")

    resume_qs_path = out_dir / "resume_qrels_query_set.v1.json"
    resume_part_path = out_dir / "resume_qrels_partitions.v1.json"
    resume_pool_path = out_dir / "resume_qrels_authentic_candidate_pool.v1.json"
    resume_queue_path = out_dir / "resume_hitl_qrels_queue.v1.json"
    resume_ledger_path = out_dir / "resume_qrels_human_label_ledger.v1.json"
    resume_wt_path = out_dir / "resume_qrels_weight_calibration_results.v1.json"

    resume_qs_path.write_text(json.dumps(resume_qs_payload, indent=2) + "\n", encoding="utf-8")
    resume_part_path.write_text(json.dumps(resume_partitions, indent=2) + "\n", encoding="utf-8")
    resume_pool_path.write_text(json.dumps(resume_pool_payload, indent=2) + "\n", encoding="utf-8")
    resume_queue_path.write_text(json.dumps(resume_migrated_queue, indent=2) + "\n", encoding="utf-8")
    _write_changed_wording_archive(
        resume_ledger_path.parent,
        _merge_changed_wording_archive(resume_ledger_path.parent, changed_wording, resume_changed_wording),
    )
    resume_ledger_path.write_text(json.dumps(resume_ledger_doc, indent=2) + "\n", encoding="utf-8")

    if not write_ground_truth:
        return {
            "status": "PASS",
            "corpus_digest": corpus_digest,
            "total_queries": len(resume_pooled),
            "hitl_queue_queries": len(resume_migrated_queue),
            "hitl_queue_unique_records": resume_me_report["unique_pending_record_ids"],
            "migration_stats": resume_migration_stats,
            "mutual_exclusivity_audit": resume_me_report,
            "leverage_gates": resume_lev_gates,
        }

    evaluated_queries, kappa_receipt = _build_evaluated_queries_and_interim_receipt(
        pooled_queries, catalog, ledger_doc, grader_sha, now_utc
    )
    gt_payload = {
        "schema_version": "3.0.0",
        "dataset_contract": "urn:agents:qrels:independent-judgments:3.0.0",
        "corpus_digest": corpus_digest,
        "kappa_calibration_receipt": kappa_receipt,
        "evaluated_queries": evaluated_queries,
    }
    gt_path.write_text(json.dumps(gt_payload, indent=2) + "\n", encoding="utf-8")

    weight_report = run_holdout_isolated_weight_calibration(
        gt_payload,
        partitions,
        canonical_weights=CANONICAL_QRELS_RRF_WEIGHTS,
        output_path=wt_path,
    )
    sealed_holdout_meta = _materialize_sealed_holdout_two_step_lock(
        pooled_queries,
        part_path=part_path,
        out_dir=out_dir,
        corpus_digest=corpus_digest,
        now_utc=now_utc,
        baseline_weights=CANONICAL_QRELS_RRF_WEIGHTS,
        optimal_weights=weight_report["optimal_configuration"]["weights"],
    )

    resume_evaluated_queries, resume_kappa_receipt = _build_evaluated_queries_and_interim_receipt(
        resume_pooled,
        catalog,
        resume_ledger_doc,
        grader_sha,
        now_utc,
        allowed_surface="resume_graph_engine",
    )
    resume_gt_payload = {
        "schema_version": "3.0.0",
        "surface": "resume_graph_engine",
        "dataset_contract": "urn:agents:qrels:independent-judgments:3.0.0",
        "corpus_digest": corpus_digest,
        "kappa_calibration_receipt": resume_kappa_receipt,
        "evaluated_queries": resume_evaluated_queries,
    }
    resume_weight_report = run_holdout_isolated_weight_calibration(
        resume_gt_payload,
        resume_partitions,
        canonical_weights=CANONICAL_QRELS_RRF_WEIGHTS,
        output_path=resume_wt_path,
    )
    resume_sealed_holdout_meta = _materialize_sealed_holdout_two_step_lock(
        resume_pooled,
        part_path=resume_part_path,
        out_dir=out_dir,
        corpus_digest=corpus_digest,
        now_utc=now_utc,
        baseline_weights=CANONICAL_QRELS_RRF_WEIGHTS,
        optimal_weights=resume_weight_report["optimal_configuration"]["weights"],
        sealed_filename="resume_sealed_holdout_qrels.v1.json",
        lock_filename="resume_sealed_holdout_lock.v1.json",
        expected_surface="resume_graph_engine",
    )

    cov_report = audit_qrels_coverage(
        part_path,
        gt_path,
        pool_path,
        queue_path=resume_queue_path,
        expected_queue_surface="resume_graph_engine",
    )
    return {
        "status": cov_report["gate_status"],
        "corpus_digest": corpus_digest,
        "total_queries": pool_payload["total_queries"],
        "total_candidates": pool_payload["total_candidates"],
        "resume_total_queries": resume_pool_payload["total_queries"],
        "resume_total_candidates": resume_pool_payload["total_candidates"],
        "hitl_queue_queries": len(resume_migrated_queue),
        "hitl_queue_unique_records": resume_me_report["unique_pending_record_ids"],
        "migration_stats": resume_migration_stats,
        "mutual_exclusivity_audit": resume_me_report,
        "leverage_report": resume_lev_report,
        "cohens_kappa": resume_kappa_receipt["cohens_kappa"],
        "quadratic_weighted_kappa": resume_kappa_receipt["quadratic_weighted_kappa"],
        "dominance": resume_pool_payload["pre_grading_dominance_audit"],
        "weight_verdict": resume_weight_report["verdict"],
        "delta_ndcg_10": resume_weight_report["delta_ndcg_10"],
        "optimal_weights": resume_weight_report["optimal_configuration"]["weights"],
        "holdout": resume_weight_report["final_holdout_evaluation"],
        "sealed_holdout": sealed_holdout_meta,
        "resume_sealed_holdout": resume_sealed_holdout_meta,
        "abstention": resume_weight_report["abstention_calibration"],
        "coverage_failures": cov_report["failures"],
    }


def build_wave1_pool_and_queue(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Run live neural BGE-M3 4-channel TREC Depth-10 pooling and build migrated 50x4 queue."""
    return _run_unified_qrels_build(repo_root, write_ground_truth=False)


def build_and_materialize_qrels_benchmark(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Materialize full neural BGE-M3 QRELS pool, migrated 50x4 queue, ledger, and coverage audit."""
    return _run_unified_qrels_build(repo_root, write_ground_truth=True)


def main() -> int:
    if "--pools-only" in sys.argv:
        try:
            receipt = refresh_candidate_pools(REPO_ROOT)
        except ValueError as exc:
            print(json.dumps({"status": "FAIL", "pools_written": {}, "reason": str(exc)}, indent=2))
            return 1
        print(json.dumps(receipt, indent=2))
        return 0
    if "--wave1-only" in sys.argv:
        receipt = build_wave1_pool_and_queue(REPO_ROOT)
        print(json.dumps(receipt, indent=2))
        return 0
    summary = build_and_materialize_qrels_benchmark(REPO_ROOT)
    print(json.dumps(summary, indent=2))
    return 0 if summary["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
