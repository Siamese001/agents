"""Topology ID normalization and polymorphic edge splitting (Wave 3)."""
from __future__ import annotations

from collections.abc import Collection, ItemsView, Iterator, Mapping, Sequence, ValuesView
from typing import Any

EMPLOYMENT_ALIAS_MAP: dict[str, str] = {
    # Ernst & Young is part of the base resume's one combined early-career entry (ruling 12/20/2026).
    "exp_ey_001": "employment_exp_early_career_001",
    "employment_exp_ey_001": "employment_exp_early_career_001",
    "exp_insurtech_001": "employment_exp_insurtech_001",
    "exp_unify_001": "employment_exp_unify_001",
    "exp_ibm_001": "employment_exp_ibm_001",
    "exp_early_career_001": "employment_exp_early_career_001",
    "exp_slalom_001": "employment_exp_slalom_001",
}

PILLAR_ALIAS_MAP: dict[str, str] = {
    "pillar_agentic_runtime_governance": "pillar_agentic_ai_platforms",
}

CANONICAL_EMPLOYMENT_EPOCHS: dict[str, str] = {
    "employment_exp_early_career_001": "epoch_actuarial_financial_engineering",
    "employment_exp_insurtech_001": "epoch_cloud_data_platform_engineering",
    "employment_exp_ibm_001": "epoch_partner_gtm_revenue_leadership",
    "employment_exp_unify_001": "epoch_agentic_ai_runtime_architecture",
    "employment_exp_slalom_001": "epoch_ai_platform_commercialization",
}

# Engine-authored one-line operating context per employment node (graph node descriptions). It is
# not employment identity: employer, title and dates are read from the base resume below.
EMPLOYMENT_OPERATING_CONTEXT: dict[str, str] = {
    "employment_exp_early_career_001": (
        "Financial and actuarial quantitative consulting roles; "
        "regulatory analytics modernization program for global banks"
    ),
    "employment_exp_insurtech_001": "Stealth 8-person cloud-native engineering firm modernizing legacy Guidewire and insurance technology stacks across 3 regional P&C carrier design partners",
    "employment_exp_ibm_001": "Cloud and AI transformation portfolio for Fortune 500 financial institutions",
    "employment_exp_unify_001": "Generative AI Solution Accelerator and multi-agent production platforms",
    "employment_exp_slalom_001": "Next-generation agentic AI client delivery and systems architecture practice",
}


class _BaseResumeEmploymentTable(Mapping[str, dict[str, Any]]):
    """``employment_exp_*`` node id -> title, employer, dates and operating context.

    Employer, title and dates come from the base resume's ``facts.employment[]`` through
    ``apps_rg.runtime.base_resume_employment`` (the one loader), oldest role first. A current role
    has ``end_date`` ``""`` and ``is_current`` ``1``. Nothing here restates the candidate's history.

    Every access reads the resume again, so a changed resume is seen at once. Code that looks up jobs in a
    loop takes one ``dict(table.items())`` at the start and reads from that.
    """

    def _rows(self) -> dict[str, dict[str, Any]]:
        from apps_rg.runtime.base_resume_employment import (
            base_resume_employment,
            employment_is_current,
            employment_node_id,
        )

        rows: dict[str, dict[str, Any]] = {}
        for row in sorted(base_resume_employment(), key=lambda r: str(r.get("start_date") or "")):
            node_id = employment_node_id(str(row["fact_id"]))
            current = employment_is_current(row)
            rows[node_id] = {
                "title": str(row.get("title") or ""),
                "employer": str(row.get("employer") or ""),
                "start_date": str(row.get("start_date") or ""),
                "end_date": "" if current else str(row.get("end_date") or ""),
                "is_current": 1 if current else 0,
                "operating_context": EMPLOYMENT_OPERATING_CONTEXT.get(node_id, ""),
            }
        return rows

    def __getitem__(self, key: str) -> dict[str, Any]:
        return dict(self._rows()[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._rows())

    def __len__(self) -> int:
        return len(self._rows())

    def items(self) -> ItemsView[str, dict[str, Any]]:
        """One read of the resume; the inherited version reads it again for every job."""
        return self._rows().items()

    def values(self) -> ValuesView[dict[str, Any]]:
        """One read of the resume; the inherited version reads it again for every job."""
        return self._rows().values()


EMPLOYMENT_DATES_AND_TITLES: Mapping[str, dict[str, Any]] = _BaseResumeEmploymentTable()

# Where the graph files each fact. It must agree with the fact ledger's ``company`` field; a test compares them.
FACT_TO_EMPLOYMENT_MAP: dict[str, str] = {
    # Early Career
    "fact_certs_001": "employment_exp_early_career_001",
    "fact_insurance_liabilities_001": "employment_exp_early_career_001",
    "fact_quant_act_001": "employment_exp_early_career_001",
    "fact_quant_act_002": "employment_exp_early_career_001",
    "fact_quant_act_003": "employment_exp_early_career_001",
    "fact_quant_act_004": "employment_exp_early_career_001",
    "fact_quant_hpc_003": "employment_exp_early_career_001",
    # Ernst & Young (part of the combined early-career entry)
    "fact_bcbs239_001": "employment_exp_early_career_001",
    "fact_consulting_001": "employment_exp_early_career_001",
    "fact_consulting_002": "employment_exp_early_career_001",
    "fact_credit_001": "employment_exp_early_career_001",
    "fact_ey_guidewire_001": "employment_exp_early_career_001",
    "fact_governance_003": "employment_exp_early_career_001",
    "fact_governance_004": "employment_exp_early_career_001",
    "fact_insurance_software_001": "employment_exp_early_career_001",
    "fact_solvency_001": "employment_exp_early_career_001",
    "fact_three_lines_001": "employment_exp_early_career_001",
    # InsurTech Cloud Solutions
    "fact_insurtech_aws_001": "employment_exp_insurtech_001",
    # IBM
    "fact_data_analytics_001": "employment_exp_ibm_001",
    "fact_data_analytics_002": "employment_exp_ibm_001",
    "fact_data_analytics_003": "employment_exp_ibm_001",
    "fact_partnerships_gtm_002": "employment_exp_ibm_001",
    "fact_quant_hpc_001": "employment_exp_ibm_001",
    "fact_revenue_ops_001": "employment_exp_ibm_001",
    "fact_revenue_ops_002": "employment_exp_ibm_001",
    "fact_revenue_ops_004": "employment_exp_ibm_001",
    "fact_revenue_ops_005": "employment_exp_ibm_001",
    "fact_sales_accounts_002": "employment_exp_ibm_001",
    "fact_sales_accounts_003": "employment_exp_ibm_001",
    # Unify Consulting
    "fact_customer_success_001": "employment_exp_unify_001",
    "fact_engineering_platform_001": "employment_exp_unify_001",
    "fact_engineering_platform_002": "employment_exp_unify_001",
    "fact_engineering_platform_003": "employment_exp_unify_001",
    "fact_engineering_platform_004": "employment_exp_unify_001",
    "fact_engineering_platform_005": "employment_exp_unify_001",
    "fact_engineering_platform_006": "employment_exp_unify_001",
    "fact_data_analytics_004": "employment_exp_unify_001",
    "fact_exec_001": "employment_exp_unify_001",
    "fact_exec_002": "employment_exp_unify_001",
    "fact_governance_001": "employment_exp_unify_001",
    "fact_governance_002": "employment_exp_unify_001",
    "fact_governance_005": "employment_exp_unify_001",
    "fact_partnerships_gtm_001": "employment_exp_unify_001",
    "fact_partnerships_gtm_003": "employment_exp_unify_001",
    "fact_partnerships_gtm_004": "employment_exp_unify_001",
    # Shared by Ernst & Young and Unify; hosted where its one metric is filed.
    "fact_quant_hpc_004": "employment_exp_early_career_001",
    "fact_rag_insurance_001": "employment_exp_unify_001",
    "fact_revenue_ops_003": "employment_exp_unify_001",
    "fact_sales_accounts_001": "employment_exp_unify_001",
    "fact_sales_accounts_004": "employment_exp_unify_001",
    "fact_sales_accounts_005": "employment_exp_unify_001",
    "fact_solutions_001": "employment_exp_unify_001",
    "fact_solutions_002": "employment_exp_unify_001",
    # Slalom
    "fact_slalom_001": "employment_exp_slalom_001",
    "fact_slalom_002": "employment_exp_slalom_001",
    "fact_slalom_003": "employment_exp_slalom_001",
    "fact_slalom_004": "employment_exp_slalom_001",
    "fact_slalom_005": "employment_exp_slalom_001",
    "fact_slalom_006": "employment_exp_slalom_001",
    "fact_slalom_007": "employment_exp_slalom_001",
    "fact_slalom_008": "employment_exp_slalom_001",
    "fact_slalom_009": "employment_exp_slalom_001",
    "fact_slalom_010": "employment_exp_slalom_001",
    "fact_slalom_011": "employment_exp_slalom_001",
    "fact_slalom_012": "employment_exp_slalom_001",
}

MULTI_EMPLOYMENT_FACTS_MAP: dict[str, set[str]] = {
    "fact_consulting_001": {"employment_exp_early_career_001", "employment_exp_ibm_001"},
    "fact_solutions_002": {
        "employment_exp_ibm_001",
        "employment_exp_early_career_001",
        "employment_exp_unify_001",
    },
    "fact_partnerships_gtm_003": {"employment_exp_ibm_001", "employment_exp_unify_001"},
    "fact_quant_hpc_004": {"employment_exp_early_career_001", "employment_exp_unify_001"},
    "fact_governance_005": {"employment_exp_unify_001"},
}


# The ledger names no job for these ("Multiple", "Credentials" or blank). The map above only gives them a place to sit.
FACTS_NAMING_NO_JOB: frozenset[str] = frozenset(
    {
        "fact_certs_001",
        "fact_customer_success_001",
        "fact_exec_001",
        "fact_partnerships_gtm_004",
        "fact_solutions_001",
    }
)

# Marks the edge from a fact that a metric record itself names as its source. Passages show that proof first.
BACKING_FACT_RULE_ID = "rule_metric_names_backing_fact"


EMPLOYMENT_CAREER_TRACKS: dict[str, str] = {
    "employment_exp_early_career_001": "track_actuarial_risk_derivatives",
    "employment_exp_insurtech_001": "track_data_tech_cloud_ml",
    "employment_exp_ibm_001": "track_data_tech_cloud_ml",
    "employment_exp_unify_001": "track_genai_agentic",
    "employment_exp_slalom_001": "track_genai_agentic",
}

_LEDGER_TRACK_IDS: dict[str, str] = {
    "TRACK_ACTUARIAL_RISK_DERIVATIVES": "track_actuarial_risk_derivatives",
    "TRACK_GENAI_AGENTIC": "track_genai_agentic",
}


def canonical_career_track_id(raw_track: str) -> str:
    """Return the graph's track id for a skill row's ``career_track_id``; every other ledger track is data and cloud."""
    raw = str(raw_track or "").strip()
    return _LEDGER_TRACK_IDS.get(raw, raw.lower() if raw.startswith("track_") else "track_data_tech_cloud_ml")


def fact_employments(fid: str) -> tuple[str, ...]:
    """Return every job the fact's ledger record names, the job it is filed under first; empty when it names none."""
    primary = FACT_TO_EMPLOYMENT_MAP.get(fid, "")
    if not primary or fid in FACTS_NAMING_NO_JOB:
        return ()
    return (primary, *sorted(MULTI_EMPLOYMENT_FACTS_MAP.get(fid, set()) - {primary}))


def skill_filing_job(proof_jobs: Sequence[Sequence[str]], *, episode_jobs: Collection[str] = ()) -> str:
    """Return the job a skill is filed under, from the jobs each of its proofs names, in the ledger's order.

    The ledger lists the proof that states the claim first, so the first proof decides. When it names several jobs, a
    job whose role episode uses the skill wins. When it names none, a later proof decides only if that job's episode
    uses the skill; otherwise the answer is empty and the caller keeps the job the graph files the first proof under.
    """
    for position, jobs in enumerate(proof_jobs):
        used = next((job for job in jobs if job in episode_jobs), "")
        if used:
            return used
        if jobs and position == 0:
            return jobs[0]
    return ""


def fact_supports_employment(fid: str, emp_id: str) -> bool:
    """Check if a fact supports an employment tenure, accounting for multi-employer facts."""
    if not emp_id or not fid:
        return True
    multi = MULTI_EMPLOYMENT_FACTS_MAP.get(fid)
    if multi is not None:
        return emp_id in multi
    mapped = FACT_TO_EMPLOYMENT_MAP.get(fid)
    return not mapped or mapped == emp_id


def normalize_employment_id(raw_id: str) -> str:
    """Map legacy stub duplicate employment IDs to canonical employment_exp_* IDs."""
    clean = str(raw_id or "").strip()
    return EMPLOYMENT_ALIAS_MAP.get(clean, clean)


def normalize_section_id(raw_id: str) -> str:
    """Normalize section IDs to canonical section_* format."""
    clean = str(raw_id or "").strip()
    if clean == "*":
        return "*"
    clean = clean.removeprefix("section:").removeprefix("section_")
    return f"section_{clean}"


def split_polymorphic_edge(edge: dict[str, Any], src_type: str, tgt_type: str) -> str:
    """Return the exact, non-polymorphic edge_type based on endpoint types."""
    et = str(edge.get("edge_type") or "").strip()

    if et == "skill_supported_by_fact":
        if tgt_type == "fact":
            return "skill_supported_by_fact"
        if tgt_type == "locked_bullet":
            return "skill_supported_by_locked_bullet"
        if tgt_type == "employment":
            return "skill_supported_by_employment"
        if tgt_type == "certification":
            return "skill_supported_by_certification"
        return "skill_supported_by_fact"

    if et == "fact_has_metric_outcome":
        if src_type == "locked_bullet":
            return "locked_bullet_has_metric_outcome"
        return "fact_has_metric_outcome"

    if et == "capability_domain_contains_skill" and src_type == "pillar":
        return "pillar_contains_skill"

    if et == "srfs_requires_fact_id_only":
        if src_type == "policy_rule":
            return "srfs_rule_requires_fact_id_only"
        return "srfs_policy_requires_fact_id_only"

    return et


__all__ = [
    "BACKING_FACT_RULE_ID",
    "EMPLOYMENT_ALIAS_MAP",
    "PILLAR_ALIAS_MAP",
    "CANONICAL_EMPLOYMENT_EPOCHS",
    "EMPLOYMENT_DATES_AND_TITLES",
    "EMPLOYMENT_OPERATING_CONTEXT",
    "EMPLOYMENT_CAREER_TRACKS",
    "FACTS_NAMING_NO_JOB",
    "FACT_TO_EMPLOYMENT_MAP",
    "MULTI_EMPLOYMENT_FACTS_MAP",
    "canonical_career_track_id",
    "fact_employments",
    "fact_supports_employment",
    "normalize_employment_id",
    "normalize_section_id",
    "skill_filing_job",
    "split_polymorphic_edge",
]
