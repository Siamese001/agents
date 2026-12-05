#!/usr/bin/env python3
"""Materialize the corpus-first 4-channel neural BGE-M3 QRELS benchmark & 50-query disagreement queue.

Executes authentic 4-channel retrieval (`Dense` 1024-d `unit_vectors`, neural `Learned Sparse`
`assertion_learned_sparse`, neural `ColBERT MaxSim` `assertion_colbert_vectors`, and `BM25`)
via `QuadGraphHybridRetriever` across all `external_eligible=1` `semantic_unit` records in
`augmented_skills_graph.sqlite`, forms unweighted TREC Depth-10 union pools, migrates verified
human labels via `core-governance` `qrels_rigor_engine`, and runs holdout-isolated calibration.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
RG_SRC = REPO_ROOT / "resume_graph_engine" / "src"
CORE_GOV_MCP = Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "mcp"
for _p in (str(REPO_ROOT), str(RG_SRC), str(CORE_GOV_MCP)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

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
from qrels_rigor_engine import (  # noqa: E402
    content_jaccard as cg_content_jaccard,
    migrate_verified_human_labels,
    normalize_text_key as cg_normalize_text_key,
    populate_hitl_qrels_queue_from_pool as cg_populate_hitl_qrels_queue_from_pool,
    validate_query_set_rigor,
    verify_qrels_mutual_exclusivity as cg_verify_qrels_mutual_exclusivity,
)
from tools.audit_qrels_coverage import audit_qrels_coverage  # noqa: E402

# Tier 4: Realistic near-domain unanswerable probes (5 in dev+calibration for 50-query HITL queue,
# plus 2 in untouched final_holdout; zero numeric giveaways, zero grounded corpus evidence).
_NEGATIVE_PROBES: tuple[tuple[str, str, str, str, str], ...] = (
    ("q_neg_01", "topic_neg_01_fedramp_azure_dod", "dev", "resume_graph_engine", "What FedRAMP High authorization did the candidate lead for DoD defense contractors on Azure Government?"),
    ("q_neg_02", "topic_neg_02_walmart_k8s_retail", "dev", "outreach_engine", "How did the candidate manage a large-scale retail e-commerce Kubernetes platform at Walmart?"),
    ("q_neg_06", "topic_neg_06_servicenow_hrsd_telco", "dev", "apps_research", "How did the candidate roll out global ServiceNow HRSD employee workflows for a European telecom operator?"),
    ("q_neg_03", "topic_neg_03_hipaa_epic_ehr", "calibration", "apps_research", "What HIPAA clinical Epic EHR data migration did the candidate direct for a hospital network?"),
    ("q_neg_07", "topic_neg_07_snowflake_gaming_ads", "calibration", "outreach_engine", "Which real-time ad-bidding Snowflake lakehouse did the candidate build for a mobile gaming publisher?"),
    ("q_neg_04", "topic_neg_04_sap_s4hana_auto", "final_holdout", "outreach_engine", "What SAP S/4HANA ERP finance cutover did the candidate lead for European automotive manufacturing?"),
    ("q_neg_05", "topic_neg_05_tsmc_euv_ml", "final_holdout", "resume_graph_engine", "What semiconductor EUV lithography yield-optimization ML pipeline did the candidate deploy at TSMC?"),
)

# 60 unique answerable topics (45 in dev+calibration + 15 in untouched final_holdout; 70 answerable queries
# including 5 Tier-1 3x paraphrase clusters) anchored 100% to live external_eligible=1 semantic_unit rows.
_CORPUS_FIRST_SPECS: tuple[tuple[str, str, str, str, str, str, str, str], ...] = (
    # --- TIER 1: Paraphrase Invariance Clusters (5 topics x 3 styles = 15 queries) ---
    ("q_t1_01a", "topic_t1_01_slalom_org_scale", "dev", "outreach_engine", "tier1_paraphrase_cluster", "executive", "engagement_episode:3e9f1221f677d62a", "How large an engineering and data organization did the candidate lead across client AI programs at Slalom?"),
    ("q_t1_01b", "topic_t1_01_slalom_org_scale", "dev", "outreach_engine", "tier1_paraphrase_cluster", "engineering", "engagement_episode:3e9f1221f677d62a", "What multi-pod delivery structure and charter portfolio did Slalom use to run enterprise utility AI workstreams?"),
    ("q_t1_01c", "topic_t1_01_slalom_org_scale", "dev", "outreach_engine", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:3e9f1221f677d62a", "Slalom multi-charter engineering team leadership Fortune 200 utility AI"),

    ("q_t1_02a", "topic_t1_02_unify_ai_pdlc", "dev", "apps_research", "tier1_paraphrase_cluster", "executive", "engagement_episode:b76ea5b09297acc4", "How did Unify shorten the path from experimental AI concepts to audited enterprise deployments?"),
    ("q_t1_02b", "topic_t1_02_unify_ai_pdlc", "dev", "apps_research", "tier1_paraphrase_cluster", "engineering", "engagement_episode:b76ea5b09297acc4", "What standardized intake, validation, monitoring, and release-readiness gates governed Unify's AI delivery lifecycle?"),
    ("q_t1_02c", "topic_t1_02_unify_ai_pdlc", "dev", "apps_research", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:b76ea5b09297acc4", "Unify lab-to-production AI delivery lifecycle readiness gates"),

    ("q_t1_03a", "topic_t1_03_insurtech_econ", "calibration", "outreach_engine", "tier1_paraphrase_cluster", "executive", "engagement_episode:c877788fa88ec6ce", "How did the founder build financial business cases to justify insurance carrier cloud migrations on AWS?"),
    ("q_t1_03b", "topic_t1_03_insurtech_econ", "calibration", "outreach_engine", "tier1_paraphrase_cluster", "engineering", "engagement_episode:c877788fa88ec6ce", "How were legacy technical-debt retirement and workload economics modeled for carrier cloud transitions?"),
    ("q_t1_03c", "topic_t1_03_insurtech_econ", "calibration", "outreach_engine", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:c877788fa88ec6ce", "InsurTech AWS migration business case workload economics cost control"),

    ("q_t1_04a", "topic_t1_04_ey_greeks", "calibration", "resume_graph_engine", "tier1_paraphrase_cluster", "executive", "engagement_episode:176d51dc77e00fda", "What quantitative capital and market-risk hedging work did the candidate lead for insurers at Ernst & Young?"),
    ("q_t1_04b", "topic_t1_04_ey_greeks", "calibration", "resume_graph_engine", "tier1_paraphrase_cluster", "engineering", "engagement_episode:176d51dc77e00fda", "How were exotic derivative pricing models and liability risk sensitivities applied to variable-annuity portfolios at EY?"),
    ("q_t1_04c", "topic_t1_04_ey_greeks", "calibration", "resume_graph_engine", "tier1_paraphrase_cluster", "shorthand", "engagement_episode:176d51dc77e00fda", "EY variable annuity hedging exotic derivatives liability Greeks"),

    ("q_t1_05a", "topic_t1_05_slalom_vision", "final_holdout", "outreach_engine", "tier1_paraphrase_cluster", "executive", "metric_outcome_story:0255d231b81ce295", "What commercial computer-vision engagement automated power-plant equipment inspection into enterprise asset management?"),
    ("q_t1_05b", "topic_t1_05_slalom_vision", "final_holdout", "outreach_engine", "tier1_paraphrase_cluster", "engineering", "metric_outcome_story:0255d231b81ce295", "How did Slalom combine vision-model extraction with deterministic adjudication for high-confidence IBM Maximo ingestion?"),
    ("q_t1_05c", "topic_t1_05_slalom_vision", "final_holdout", "outreach_engine", "tier1_paraphrase_cluster", "shorthand", "metric_outcome_story:0255d231b81ce295", "Slalom visual asset intelligence nameplate OCR IBM Maximo"),

    # --- TIER 2: Cross-Domain Orthogonal Probes (35 unique topics across all employers, zero numeric giveaways) ---
    ("q_t2_01", "topic_t2_01_slalom_decision_engine", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "engagement_episode:1ac5fd2908284d26", "Which Slalom multi-agent reasoning architecture coordinated specialized personas and cross-provider judge panels for executive strategy?"),
    ("q_t2_02", "topic_t2_02_slalom_otel_eval", "dev", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:1dc6cf482b7719df", "How did Slalom combine OpenTelemetry traceability with fail-closed automated evaluation harnesses across regulated workflows?"),
    ("q_t2_03", "topic_t2_03_insurtech_founder_gtm", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:5d0108ccb815430d", "Who drove founder-led go-to-market discovery and commercial pipeline development for carrier cloud transitions on AWS?"),
    ("q_t2_04", "topic_t2_04_unify_cfo_renewals", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:7b58263912cc82b5", "How did Unify link enterprise AI consumption telemetry and subscription renewals to CFO financial objectives?"),
    ("q_t2_05", "topic_t2_05_slalom_bitemporal_kg", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:faa821ef598b3b31", "How did Slalom architect a bi-temporal enterprise knowledge graph with hybrid semantic and lexical search?"),
    ("q_t2_06", "topic_t2_06_slalom_gcp_claude", "dev", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:caa3cce2e8293b56", "How did Slalom structure strategic co-innovation and licensing expansion across Google Cloud, Anthropic, and OpenAI?"),
    ("q_t2_07", "topic_t2_07_unify_ctrl_plane", "dev", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:66b22d32aa0665d1", "How did Unify design deterministic routing policy and GraphRAG grounding inside a multi-layer agentic control plane?"),
    ("q_t2_08", "topic_t2_08_slalom_acoustic_copilot", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:83dd943baa0b9ee5", "How did Slalom engineer a privacy-isolated local voice capture and live executive advisory assistant?"),
    ("q_t2_09", "topic_t2_09_insurtech_underwrite_ha", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:54b88de8308b09c0", "How were core carrier underwriting and operational platforms re-architected for high-availability real-time processing?"),
    ("q_t2_26", "topic_t2_26_slalom_aipdlc_charters", "dev", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:4e0a4f5776f5d501", "How did Slalom commercialize a value-modeled AI Product Delivery Lifecycle charter framework across utility lines of business?"),
    ("q_t2_27", "topic_t2_27_slalom_sidecar_platform", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:9b8c4ee38d165044", "How did Slalom build a modular multi-layer agentic software delivery platform with autonomous governance sidecars and release gates?"),
    ("q_t2_28", "topic_t2_28_unify_runtime_rollback", "dev", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "", "How did Unify engineer runtime reliability governance and deterministic rollback controls for enterprise AI services?"),
    ("q_t2_29", "topic_t2_29_ibm_bank_cloud_arch", "dev", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:33741e16d3943a51", "How did IBM lead cloud-native AWS modernization architecture for regulated banking and insurance workloads?"),
    ("q_t2_30", "topic_t2_30_ibm_value_realization", "dev", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:6b13f7fbeec64a4b", "How did IBM run client value-realization motions linking cloud adoption progress with account expansion readiness?"),

    ("q_t2_10", "topic_t2_10_insurtech_pricing_bi", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:afdda99ca8293647", "What real-time data ingestion and business intelligence analytics supported carrier underwriting and pricing decisions?"),
    ("q_t2_11", "topic_t2_11_unify_dep_graph", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:83fb8872b56b61c1", "How did Unify build a software dependency-graph accelerator with pre-merge semantic boundary checks?"),
    ("q_t2_12", "topic_t2_12_unify_ip_product", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:2770c81f871f1a09", "How did Unify package internal agentic capabilities into commercial repeatable software IP?"),
    ("q_t2_13", "topic_t2_13_ibm_quota_lead", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:233a2e14d79d96ac", "How did quota-bearing technical sales leadership expand enterprise financial-services accounts at IBM?"),
    ("q_t2_14", "topic_t2_14_unify_dist_data", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:5d76ff6625d2c495", "How did Unify architect resilient distributed cloud infrastructure over governed enterprise datasets?"),
    ("q_t2_15", "topic_t2_15_ibm_sf_arr", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:10beac6f04721010", "What commercial growth did IBM achieve from AI-powered Salesforce account scoring within its AWS alliance?"),
    ("q_t2_16", "topic_t2_16_insurtech_naic_nydfs", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "exact_identifier", "skill_evidence_cluster:6af3afdbf5b13863", "What NAIC and NYDFS insurer cloud compliance and regulator-readiness artifacts did InsurTech deliver?"),
    ("q_t2_17", "topic_t2_17_actuarial_capital", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "shorthand", "skill_evidence_cluster:25b68159b4383568", "Towers Perrin ING Aetna early actuarial capital modeling experience"),
    ("q_t2_31", "topic_t2_31_ibm_si_isv_cosell", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:c84a973aab400c60", "How did IBM lead AWS alliance co-sell motions and joint SI/ISV go-to-market programs for financial institutions?"),
    ("q_t2_32", "topic_t2_32_ey_ccar_stress_validation", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "", "How did Ernst & Young structure CCAR capital stress scenarios, challenger variants, and model-risk remediation?"),
    ("q_t2_33", "topic_t2_33_insurtech_lean_audit_delivery", "calibration", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "engagement_episode:3c7d61c89cbe81d2", "How did InsurTech execute lean resource-conscious insurer cloud delivery without sacrificing audit control discipline?"),
    ("q_t2_34", "topic_t2_34_early_hpc_stochastic_capital", "calibration", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:5c1556ded5f926ed", "How were stochastic capital models and high-performance compute valuation frameworks built during early actuarial roles?"),
    ("q_t2_35", "topic_t2_35_early_statutory_reserving", "calibration", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:a35202b80ad6e1be", "What statutory reserving and embedded-option insurance liability modeling did the candidate execute across life and annuity blocks?"),

    ("q_t2_18", "topic_t2_18_slalom_citations", "final_holdout", "resume_graph_engine", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:00bc222059e91f7a", "Which Slalom outcome demonstrates verified source attribution and clean refusal precision in governed enterprise AI?"),
    ("q_t2_19", "topic_t2_19_unify_margin", "final_holdout", "apps_research", "tier2_cross_domain_orthogonal", "executive", "metric_outcome_story:02fce348f96071c9", "How did Unify's commercial platform operating model impact gross margin performance?"),
    ("q_t2_20", "topic_t2_20_slalom_closed_loop", "final_holdout", "resume_graph_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:03042d306f49c268", "How does Slalom production telemetry feed continuous retrieval accuracy and routing improvements automatically?"),
    ("q_t2_21", "topic_t2_21_insurtech_cutover", "final_holdout", "outreach_engine", "tier2_cross_domain_orthogonal", "engineering", "metric_outcome_story:1cb65bc905370816", "What migration cutover downtime discipline and zero-rollback record did InsurTech sustain across carrier workloads?"),
    ("q_t2_22", "topic_t2_22_ey_core_decomp", "final_holdout", "resume_graph_engine", "tier2_cross_domain_orthogonal", "multi_hop", "engagement_episode:800e4450459e6aff", "How did Ernst & Young decompose legacy policy and claims systems into configurable insurance rule templates?"),
    ("q_t2_23", "topic_t2_23_ey_reg_analytics", "final_holdout", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:58d5bf4ccd46d96e", "How did Ernst & Young link predictive risk analytics with audit controls and data lineage for global banks?"),
    ("q_t2_24", "topic_t2_24_ibm_devsecops", "final_holdout", "apps_research", "tier2_cross_domain_orthogonal", "engineering", "engagement_episode:0b89bbaf0cbb42fe", "How did IBM engineer DevSecOps release resilience with automated security scanning and deployment blueprints?"),
    ("q_t2_25", "topic_t2_25_unify_reg_cloud", "final_holdout", "outreach_engine", "tier2_cross_domain_orthogonal", "executive", "skill_evidence_cluster:e322f8c2a20b7107", "What cloud-native platform engineering capabilities served regulated financial services clients at Unify?"),

    # --- TIER 3: Adversarial Hard-Negative Confounder Traps (20 unique topics testing employer/scope disambiguation) ---
    ("q_t3_01", "topic_t3_01_ibm_exec_ml_trap", "dev", "resume_graph_engine", "tier3_adversarial_hard_negative", "executive", "engagement_episode:345aef7d33756e6a", "How were analytics and ML decision workflows turned into executive banking processes specifically at IBM rather than Slalom or Unify?"),
    ("q_t3_02", "topic_t3_02_ibm_aws_presales_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "executive", "engagement_episode:b6819d2c1db77459", "What commercial pilot validation and executive architecture workshops did IBM run with AWS partners?"),
    ("q_t3_03", "topic_t3_03_insurtech_pubcloud_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:60cac9d9f340db53", "How was public AWS infrastructure positioned against private on-premise hosting for regulated insurance carriers?"),
    ("q_t3_04", "topic_t3_04_ibm_nlp_risk_trap", "dev", "apps_research", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:7cbdbd4f3ada5636", "What natural language pipelines converted unstructured regulatory documents into compliance action queues at IBM?"),
    ("q_t3_05", "topic_t3_05_insurtech_shared_resp_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:fdd84f11beea742a", "How were AWS shared-responsibility safety boundaries structured with insurer-owned controls?"),
    ("q_t3_06", "topic_t3_06_unify_hyperscaler_trap", "dev", "apps_research", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:7583e11adfcf7654", "What joint cloud-native AI reference blueprints were co-architected with hyperscaler alliances at Unify?"),
    ("q_t3_07", "topic_t3_07_slalom_a2a_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:8fbdf1dd08628564", "How did Slalom deliver production agent-to-agent multi-agent orchestration across client modernization engagements?"),
    ("q_t3_08", "topic_t3_08_unify_cosell_trap", "dev", "apps_research", "tier3_adversarial_hard_negative", "shorthand", "engagement_episode:3b6a2cee65127563", "Unify AI partner co-sell channel motions joint blueprints field enablement"),
    ("q_t3_09", "topic_t3_09_insurtech_uw_turnaround_trap", "dev", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "metric_outcome_story:cbb709d1ef50df54", "How did decoupled Guidewire workflows and real-time Multi-AZ AWS ingestion accelerate commercial underwriting turnaround at InsurTech?"),
    ("q_t3_10", "topic_t3_10_ibm_exec_bi_trap", "calibration", "outreach_engine", "tier3_adversarial_hard_negative", "executive", "engagement_episode:91d3923348221396", "How did IBM link cloud modernization delivery data models to executive BI operating decisions?"),
    ("q_t3_11", "topic_t3_11_insurtech_reg_sec_trap", "calibration", "resume_graph_engine", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:60bc2d4248d450e0", "How were insurance regulator concerns around cloud controls and data security resolved during carrier adoption?"),
    ("q_t3_12", "topic_t3_12_ibm_aws_accel_trap", "calibration", "outreach_engine", "tier3_adversarial_hard_negative", "shorthand", "engagement_episode:fa66e296be4d22bc", "IBM AWS partner offering reusable cloud migration blueprints streaming analytics"),
    ("q_t3_13", "topic_t3_13_insurtech_soc2_trap", "calibration", "apps_research", "tier3_adversarial_hard_negative", "exact_identifier", "engagement_episode:325cad61d34173a4", "SOC 2 aligned AWS security controls for regulated insurers adopting analytics and ML"),
    ("q_t3_14", "topic_t3_14_insurtech_gw_policy_trap", "calibration", "apps_research", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:e81a4da720986825", "How did AWS modernization connect with Guidewire policy administration and core insurance data models?"),
    ("q_t3_15", "topic_t3_15_ey_bcbs239_trap", "final_holdout", "resume_graph_engine", "tier3_adversarial_hard_negative", "engineering", "engagement_episode:ba63c12a08a64d64", "How did Ernst & Young structure three-lines-of-defense ERM accountability and BCBS 239 risk-data aggregation?"),
    ("q_t3_16", "topic_t3_16_ibm_bcbs_uptime_trap", "final_holdout", "outreach_engine", "tier3_adversarial_hard_negative", "engineering", "metric_outcome_story:063d5be8061718c1", "Which IBM AWS partner migration blueprints sustained high production uptime under BCBS 239 governance?"),
    ("q_t3_17", "topic_t3_17_ey_ma_risk_consolidation_trap", "final_holdout", "resume_graph_engine", "tier3_adversarial_hard_negative", "executive", "metric_outcome_story:78c43a65839529c6", "How did post-merger technology integration and risk-model consolidation unify compliance governance across a regulated financial portfolio?"),
    ("q_t3_18", "topic_t3_18_unify_bank_ai_gov_trap", "final_holdout", "outreach_engine", "tier3_adversarial_hard_negative", "multi_hop", "engagement_episode:a957a7264b101a8d", "How did Unify establish regulated financial-services AI governance, model-risk controls, and automated compliance checks?"),
    ("q_t3_19", "topic_t3_19_insurtech_gw_decouple_trap", "final_holdout", "apps_research", "tier3_adversarial_hard_negative", "multi_hop", "metric_outcome_story:3b2c5aaff019539b", "How were PolicyCenter, ClaimCenter, and BillingCenter workflows decoupled during InsurTech carrier modernization?"),
    ("q_t3_20", "topic_t3_20_unify_ready_gates_trap", "final_holdout", "apps_research", "tier3_adversarial_hard_negative", "shorthand", "metric_outcome_story:84e68004516c980f", "Unify production-readiness quality gates across the AI solution lifecycle"),
)

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "what", "when", "where", "which",
        "who", "why", "how", "are", "was", "were", "have", "has", "had", "into", "over", "under",
        "across", "not", "all", "its", "their", "our", "via", "does", "did", "can", "will", "claim",
        "outcomes", "evidence", "graph", "supports", "enterprise",
    }
)


QRELS_MAX_PER_FAMILY = 1  # each outcome-and-evidence family appears at most once queue-wide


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
    """Resolve `preferred_uid` directly when live, else deterministically bind best live eligible unit."""
    if preferred_uid in catalog and preferred_uid not in claimed_by_other_topics:
        return preferred_uid
    q_toks = _content_tokens(query_text)
    preferred_prefix = preferred_uid.split(":", 1)[0] if ":" in preferred_uid else ""
    best_score = -1.0
    best_uid = ""
    for uid, rec in catalog.items():
        if uid in claimed_by_other_topics:
            continue
        c_toks = _content_tokens(str(rec.get("retrieval_text") or ""))
        if not c_toks:
            continue
        recall = len(q_toks & c_toks) / max(1, len(q_toks))
        jacc = len(q_toks & c_toks) / max(1, len(q_toks | c_toks))
        type_bonus = 0.05 if str(rec.get("record_type") or "") == preferred_prefix else 0.0
        sc = 0.65 * recall + 0.35 * jacc + type_bonus
        if sc > best_score:
            best_score = sc
            best_uid = uid
    if not best_uid:
        raise KeyError(f"Unable to resolve live semantic_unit anchor for query: {query_text!r}")
    return best_uid


def _build_all_query_specs(catalog: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    topic_anchor: dict[str, str] = {}
    used_anchors: set[str] = set()
    specs: list[dict[str, Any]] = []

    for qid, tid, part, surf, tier, style, pref_uid, qtxt in _CORPUS_FIRST_SPECS:
        if tid not in topic_anchor:
            resolved_uid = _resolve_live_anchor_unit_id(pref_uid, qtxt, catalog, used_anchors)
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
    for qid, tid, part, surf, qtxt in _NEGATIVE_PROBES:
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


def _fingerprints_from_queue(prior_queue: list[dict[str, Any]]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for pq in prior_queue:
        qn = cg_normalize_text_key(str(pq.get("query_text") or ""))
        for c in pq.get("candidates") or ():
            if c.get("relevance_label") is not None:
                pairs.add((qn, cg_normalize_text_key(str(c.get("core_statement") or ""))))
    return pairs


def _fingerprints_from_ledger(prior_ledger: Mapping[str, Any]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for entry in prior_ledger.get("human_graded_queries") or ():
        qn = cg_normalize_text_key(str(entry.get("query_text") or ""))
        graded_ids = set(entry.get("record_grades") or {}) | set(entry.get("quarantined_records") or {})
        for rid, ptxt in (entry.get("passage_texts") or {}).items():
            if rid in graded_ids:
                pairs.add((qn, cg_normalize_text_key(str(ptxt or ""))))
    return pairs


def _extract_prior_text_fingerprints(
    prior_ledger: Mapping[str, Any],
    prior_queue: list[dict[str, Any]],
) -> set[tuple[str, str]]:
    combined = _fingerprints_from_queue(prior_queue) | _fingerprints_from_ledger(prior_ledger)
    return {(q, c) for q, c in combined if q and c}


def _format_queue_slot_cand(slot_label: str, pool_cand: Mapping[str, Any], inc_prob: float) -> dict[str, Any]:
    meta_keys = (
        "dense_rank", "dense_score", "sparse_rank", "sparse_score",
        "bm25_rank", "bm25_score", "colbert_rank", "colbert_score",
        "fused_rank", "fused_score",
    )
    return {
        "slot": slot_label,
        "record_id": str(pool_cand.get("record_id") or ""),
        "core_statement": str(pool_cand.get("core_statement") or ""),
        "boilerplate_footer": str(pool_cand.get("boilerplate_footer") or ""),
        "relevance_label": None,
        "inclusion_prob": inc_prob,
        **{k: pool_cand[k] for k in meta_keys if pool_cand.get(k) is not None},
    }


def _find_replacement_pool_cand(
    other_pool_cands: list[dict[str, Any]],
    other_cores: list[str],
    used_rids: set[str],
) -> Mapping[str, Any] | None:
    for alt in other_pool_cands:
        alt_rid = str(alt.get("record_id") or "")
        alt_core = str(alt.get("core_statement") or "")
        if not alt_rid or alt_rid in used_rids:
            continue
        if all(cg_content_jaccard(alt_core, prev) <= 0.28 for prev in other_cores):
            return alt
    return None


def _try_evict_slot_on_other_query(
    other_q: dict[str, Any],
    rid: str,
    pool_by_qid: Mapping[str, Mapping[str, Any]],
    prior_pairs: set[tuple[str, str]],
    used_rids: set[str],
) -> bool | None:
    cands = other_q["candidates"]
    idx = next((i for i, c in enumerate(cands) if str(c.get("record_id") or "") == rid), None)
    if idx is None:
        return None
    slot_c = cands[idx]
    other_qn = cg_normalize_text_key(str(other_q.get("query_text") or ""))
    is_protected = (
        rid == str(other_q.get("target_record_id") or "")
        or (other_qn, cg_normalize_text_key(str(slot_c["core_statement"]))) in prior_pairs
    )
    if is_protected:
        return False
    other_pq = pool_by_qid.get(str(other_q.get("query_id") or ""))
    other_cores = [str(c["core_statement"]) for j, c in enumerate(cands) if j != idx]
    alt = _find_replacement_pool_cand(list((other_pq or {}).get("candidates") or []), other_cores, used_rids)
    if alt is None:
        return False
    used_rids.discard(rid)
    used_rids.add(str(alt["record_id"]))
    cands[idx] = _format_queue_slot_cand(str(slot_c["slot"]), alt, float(slot_c.get("inclusion_prob", 0.25)))
    return True


def _evict_ungraded_rid_holder(
    rid: str,
    owner_qid: str,
    queue: list[dict[str, Any]],
    pool_by_qid: Mapping[str, Mapping[str, Any]],
    prior_pairs: set[tuple[str, str]],
    used_rids: set[str],
) -> bool:
    for other_q in queue:
        if str(other_q.get("query_id") or "") == owner_qid:
            continue
        res = _try_evict_slot_on_other_query(other_q, rid, pool_by_qid, prior_pairs, used_rids)
        if res is not None:
            return res
    return False


def _select_replaceable_slot_idx(
    cands: list[dict[str, Any]],
    c_core: str,
    target_rid: str,
    q_norm: str,
    prior_pairs: set[tuple[str, str]],
) -> int | None:
    for i, slot_c in enumerate(cands):
        slot_rid = str(slot_c.get("record_id") or "")
        slot_core = cg_normalize_text_key(str(slot_c.get("core_statement") or ""))
        if slot_rid == target_rid or (q_norm, slot_core) in prior_pairs:
            continue
        other_cores = [str(c["core_statement"]) for j, c in enumerate(cands) if j != i]
        if all(cg_content_jaccard(c_core, prev) <= 0.28 for prev in other_cores):
            return i
    return None


def _try_swap_in_prior_pool_cand(
    q_item: dict[str, Any],
    pool_cand: Mapping[str, Any],
    prior_pairs: set[tuple[str, str]],
    used_rids: set[str],
    q_norm: str,
    queue: list[dict[str, Any]],
    pool_by_qid: Mapping[str, Mapping[str, Any]],
) -> None:
    rid = str(pool_cand.get("record_id") or "")
    c_core = str(pool_cand.get("core_statement") or "")
    if not rid or (q_norm, cg_normalize_text_key(c_core)) not in prior_pairs:
        return
    cands = q_item["candidates"]
    if any(str(c.get("record_id") or "") == rid for c in cands):
        return
    owner_qid = str(q_item.get("query_id") or "")
    if rid in used_rids and not _evict_ungraded_rid_holder(rid, owner_qid, queue, pool_by_qid, prior_pairs, used_rids):
        return
    idx = _select_replaceable_slot_idx(cands, c_core, str(q_item.get("target_record_id") or ""), q_norm, prior_pairs)
    if idx is None:
        return
    slot_c = cands[idx]
    used_rids.discard(str(slot_c["record_id"]))
    used_rids.add(rid)
    cands[idx] = _format_queue_slot_cand(str(slot_c["slot"]), pool_cand, float(slot_c.get("inclusion_prob", 0.25)))


def _retain_prior_graded_pool_candidates(
    queue: list[dict[str, Any]],
    pool_payload: Mapping[str, Any],
    prior_ledger: Mapping[str, Any],
    prior_queue: list[dict[str, Any]],
) -> None:
    """Retain retrieved pool candidates that already have verified human grades when Jaccard/ME-valid."""
    prior_pairs = _extract_prior_text_fingerprints(prior_ledger, prior_queue)
    if not prior_pairs:
        return
    pool_by_qid = {str(q["query_id"]): q for q in (pool_payload.get("queries") or ())}
    used_rids = {str(c["record_id"]) for q in queue for c in q["candidates"]}
    for q_item in queue:
        pq = pool_by_qid.get(str(q_item.get("query_id") or ""))
        if not pq:
            continue
        q_norm = cg_normalize_text_key(str(q_item.get("query_text") or ""))
        for pool_cand in pq.get("candidates") or ():
            _try_swap_in_prior_pool_cand(q_item, pool_cand, prior_pairs, used_rids, q_norm, queue, pool_by_qid)


def _collect_ledger_human_grades(
    ledger_doc: Mapping[str, Any],
) -> tuple[dict[tuple[str, str], int], list[int], list[int]]:
    human_lookup: dict[tuple[str, str], int] = {}
    human_gold: list[int] = []
    blind_grader: list[int] = []
    for entry in ledger_doc.get("human_graded_queries") or ():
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
    t_rid = pq.get("target_record_id")
    target_emp = str(catalog[t_rid]["employer"]) if (t_rid and t_rid in catalog) else ""
    judged_cands: list[dict[str, Any]] = []
    for cand in pq["candidates"]:
        rid = str(cand["record_id"])
        if (qid, rid) in human_lookup:
            grade = human_lookup[(qid, rid)]
            rationale = "Verified human relevance judgment migrated from QRELS label ledger."
            source = "human_gold_blind_panel"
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


def _build_evaluated_queries_and_interim_receipt(
    pooled_queries: list[dict[str, Any]],
    catalog: Mapping[str, Mapping[str, Any]],
    ledger_doc: Mapping[str, Any],
    grader_sha: str,
    now_utc: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    human_lookup, human_gold, blind_grader = _collect_ledger_human_grades(ledger_doc)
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
    """Backward-compatible helper delegating to centralized `core-governance` label migration."""
    _ = catalog, batch_size
    corpus_digest = str(pool_payload.get("corpus_digest") or "")
    base_queue = (
        pending_queue[:target_queries]
        if len(pending_queue) >= target_queries
        else cg_populate_hitl_qrels_queue_from_pool(
            pool_payload,
            target_queries=target_queries,
            seed=42,
            max_intra_panel_jaccard=0.28,
            exclude_final_holdout=True,
            max_per_family=QRELS_MAX_PER_FAMILY,
        )
    )
    migrated_q, _ledger_doc, _stats = migrate_verified_human_labels(
        base_queue,
        prior_ledger=ledger,
        project_id="agents",
        corpus_digest=corpus_digest,
    )
    _stamp_candidate_needs_tag(migrated_q)
    me_report = cg_verify_qrels_mutual_exclusivity(
        migrated_q,
        max_intra_panel_jaccard=0.28,
        enforce_global_record_uniqueness=True,
    )
    me_report["blind_negative_probes_interleaved"] = sum(
        1 for item in migrated_q if not bool(item.get("answerable", True))
    )
    return migrated_q, me_report


def _run_unified_qrels_build(repo_root: Path, *, write_ground_truth: bool) -> dict[str, Any]:
    db_path = _resolve_sqlite_path(repo_root)
    corpus_digest = hashlib.sha256(db_path.read_bytes()).hexdigest()
    grader_sha = compute_grader_source_sha256()
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    prior_ledger, prior_queue = _load_prior_human_sources(repo_root)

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

    strat_summary = audit_cosine_stratification(query_embeddings, query_set)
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

    out_dir = repo_root / "data/qrels"
    out_dir.mkdir(parents=True, exist_ok=True)
    qs_path = out_dir / "qrels_query_set.v1.json"
    part_path = out_dir / "qrels_partitions.v1.json"
    pool_path = out_dir / "qrels_authentic_candidate_pool.v1.json"
    ledger_path = out_dir / "qrels_human_label_ledger.v1.json"
    queue_path = out_dir / "hitl_qrels_queue.v1.json"
    gt_path = out_dir / "qrels_independent_ground_truth.v1.json"
    wt_path = out_dir / "qrels_weight_calibration_results.v1.json"

    partitions["summary"] = {
        "total_queries": len(query_set),
        "dev_queries": len(partitions["query_partitions"]["dev"]),
        "calibration_queries": len(partitions["query_partitions"]["calibration"]),
        "final_holdout_queries": len(partitions["query_partitions"]["final_holdout"]),
    }
    qs_payload = {
        "schema_version": "2.0.0",
        "corpus_digest": corpus_digest,
        "total_queries": len(query_set),
        "answerable_count": sum(1 for q in query_set if q["answerable"]),
        "unanswerable_count": sum(1 for q in query_set if not q["answerable"]),
        "stratification_audit": strat_summary,
        "queries": query_set,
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
    prior_label_count = _count_ledger_labels(prior_ledger)
    pinned_queue = _pin_queue_with_ledger_grades(prior_queue, prior_ledger) if prior_queue else None
    fresh_queue = cg_populate_hitl_qrels_queue_from_pool(
        pool_payload,
        target_queries=50,
        seed=42,
        max_intra_panel_jaccard=0.28,
        exclude_final_holdout=True,
        pinned_queue=pinned_queue,
        max_per_family=QRELS_MAX_PER_FAMILY,
    )
    if not pinned_queue:
        _retain_prior_graded_pool_candidates(fresh_queue, pool_payload, prior_ledger, prior_queue)
    migrated_queue, ledger_doc, migration_stats = migrate_verified_human_labels(
        fresh_queue,
        prior_ledger=prior_ledger,
        prior_queue=prior_queue,
        project_id="agents",
        corpus_digest=corpus_digest,
    )
    _stamp_candidate_needs_tag(migrated_queue)
    migrated_label_count = _count_ledger_labels(ledger_doc)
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
        max_intra_panel_jaccard=1.0,
        enforce_global_record_uniqueness=True,
        max_cross_panel_passage_jaccard=0.60,
    )
    me_report["blind_negative_probes_interleaved"] = sum(
        1 for item in migrated_queue if not bool(item.get("answerable", True))
    )

    qs_path.write_text(json.dumps(qs_payload, indent=2) + "\n", encoding="utf-8")
    part_path.write_text(json.dumps(partitions, indent=2) + "\n", encoding="utf-8")
    pool_path.write_text(json.dumps(pool_payload, indent=2) + "\n", encoding="utf-8")
    for qp, lp, ldoc in ((queue_path, ledger_path, ledger_doc), (out_dir / "resume_hitl_qrels_queue.v1.json", out_dir / "resume_qrels_human_label_ledger.v1.json", {**ledger_doc, "project_id": "agents-resume"})):
        qp.write_text(json.dumps(migrated_queue, indent=2) + "\n", encoding="utf-8")
        lp.write_text(json.dumps(ldoc, indent=2) + "\n", encoding="utf-8")

    if not write_ground_truth:
        return {
            "status": "PASS",
            "corpus_digest": corpus_digest,
            "total_queries": len(pooled_queries),
            "hitl_queue_queries": len(migrated_queue),
            "hitl_queue_unique_records": me_report["unique_pending_record_ids"],
            "migration_stats": migration_stats,
            "mutual_exclusivity_audit": me_report,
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
    cov_report = audit_qrels_coverage(part_path, gt_path, pool_path)
    return {
        "status": cov_report["gate_status"],
        "corpus_digest": corpus_digest,
        "total_queries": pool_payload["total_queries"],
        "total_candidates": pool_payload["total_candidates"],
        "hitl_queue_queries": len(migrated_queue),
        "hitl_queue_unique_records": me_report["unique_pending_record_ids"],
        "migration_stats": migration_stats,
        "mutual_exclusivity_audit": me_report,
        "cohens_kappa": kappa_receipt["cohens_kappa"],
        "quadratic_weighted_kappa": kappa_receipt["quadratic_weighted_kappa"],
        "dominance": dominance,
        "weight_verdict": weight_report["verdict"],
        "delta_ndcg_10": weight_report["delta_ndcg_10"],
        "optimal_weights": weight_report["optimal_configuration"]["weights"],
        "holdout": weight_report["final_holdout_evaluation"],
        "abstention": weight_report["abstention_calibration"],
        "coverage_failures": cov_report["failures"],
    }


def build_wave1_pool_and_queue(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Run live neural BGE-M3 4-channel TREC Depth-10 pooling and build migrated 50x4 queue."""
    return _run_unified_qrels_build(repo_root, write_ground_truth=False)


def build_and_materialize_qrels_benchmark(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Materialize full neural BGE-M3 QRELS pool, migrated 50x4 queue, ledger, and coverage audit."""
    return _run_unified_qrels_build(repo_root, write_ground_truth=True)


def main() -> int:
    if "--wave1-only" in sys.argv:
        receipt = build_wave1_pool_and_queue(REPO_ROOT)
        print(json.dumps(receipt, indent=2))
        return 0
    summary = build_and_materialize_qrels_benchmark(REPO_ROOT)
    print(json.dumps(summary, indent=2))
    return 0 if summary["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
