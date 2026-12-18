"""Unified Mandate Routing Engine (SSOT) for senior leadership resume graph traversal.

Eliminates the quadruple split-brain routing across track_weighted_graph_expansion,
graph_role_episode_selector, jd_fit_bundle_selection, and c0_perf_sync_helpers.

Purely domain-signal and role-level driven (zero company-name overfitting).
All JD/briefing texts act strictly as targeting inputs, never as proof authority.

How a route is decided (``ROUTE_SCORING_VERSION``). A selector profile answers two separate
questions, and each is scored on its own axis from the role title and the job description:

* Industry (insurance, banking, healthcare, or none): the employer's regulated industry. An industry
  is eligible with two distinct signal terms, or a title that names it. The eligible industry with
  the most distinct terms wins; a tie goes to the industry the title names, then to
  ``INDUSTRY_TIE_PRECEDENCE``.
* Function (partnerships and commercial, platform engineering, enterprise AI leadership, and the
  title-led data, finance, private-equity and quantitative functions): what the person is hired to
  do. A title that names a function decides it. Otherwise two functions that both qualify are
  compared on distinct signal terms: one wins when it leads by ``FUNCTION_SIGNAL_MARGIN``; inside
  the margin an engineering title keeps engineering, and when the title names neither function the
  generalist profile is used. Enterprise AI leadership displaces a qualified platform-engineering
  function only with that lead and no engineering title.

Signal terms are counted on affirmed text only: a clause the job description denies ("is not
running a co-sell motion", "de-emphasize partner engineering") is cut before counting. An industry
outranks a function (a bank's AI strategy lead routes as banking), except for an explicit
forward-deployed engineering mandate. Every decision carries ``route_evidence``: the matched terms
per family, both axis winners, the scores, and the rule that decided each axis.

Signal vocabularies and profile tables live in this module (the routing SSOT), never at call sites.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from apps_rg.repository_layout import repository_root, resolve_apps_rg_path
from apps_rg.runtime.c0.jd_requirement_ids import (
    PARTNER_ONLY_REQUIREMENT_IDS,
    canonical_requirement_ids,
    jd_relevant_credential_elevation_ids,
)

ROOT = repository_root(Path(__file__))

TRACK_IDS: tuple[str, ...] = (
    "track_actuarial_risk_derivatives",
    "track_data_tech_cloud_ml",
    "track_genai_agentic",
)

ALL_EMPLOYER_LANES: tuple[str, ...] = (
    "slalom",
    "unify",
    "ibm",
    "insurtech",
    "ey",
    "early_career",
)

# Complete 20-family taxonomy -> canonical projection role SSOT (zero unmapped IDs).
CANONICAL_TAXONOMY_TO_PROJECTION: dict[str, str] = {
    "ENGINEERING_PLATFORM": "SVP_ENGINEERING_AI_PLATFORM",
    "AI_SOLUTIONS_ARCHITECTURE": "FIELD_CTO",
    "FIELD_SOLUTIONS_ARCHITECTURE": "FIELD_CTO",
    "PARTNERSHIPS_GTM": "ANTHROPIC_PARTNERSHIPS_APPLIED_AI",
    "SALES_STRATEGIC_ACCOUNTS": "CHIEF_REVENUE_OFFICER_COMPOSITE",
    "REVENUE_OPERATIONS": "CHIEF_REVENUE_OFFICER_COMPOSITE",
    "CUSTOMER_SUCCESS": "CHIEF_REVENUE_OFFICER_COMPOSITE",
    "PRODUCT_TECHNICAL_STRATEGY": "SVP_ENGINEERING_AI_PLATFORM",
    "AI_GOVERNANCE_RISK": "GOVERNANCE_RISK",
    "DATA_ANALYTICS_LEADERSHIP": "DATA_ANALYTICS_LEADERSHIP",
    "STRATEGIC_FINANCE": "STRATEGIC_FINANCE",
    "QUANT_TRADING_HPC": "QUANT_TRADING",
    "CONSULTING_DELIVERY_LEADERSHIP": "CONSULTING_DELIVERY_LEADERSHIP",
    "EXECUTIVE_LEADERSHIP": "CHIEF_AI_OFFICER",
    "INSURANCE_CARRIER_TRANSFORMATION": "INSURANCE_CARRIER_TRANSFORMATION",
    "INSURER_IT_AI_ENABLEMENT": "INSURER_IT_AI_ENABLEMENT",
    "INSURANCE_BROKERAGE_IT_INNOVATION": "INSURANCE_BROKERAGE_IT_INNOVATION",
    "BANKING_PLATFORM_AI": "BANKING_PLATFORM_AI",
    "REGULATED_AI_GOVERNANCE": "REGULATED_AI_GOVERNANCE",
    "PARTNER_APPLIED_AI_ARCHITECTURE": "PARTNER_APPLIED_AI_ARCHITECTURE",
    "HYPERSCALER_MARKETPLACE_GTM": "HYPERSCALER_MARKETPLACE_GTM",
}

PROJECTION_TRACK_WEIGHTS: dict[str, dict[str, float]] = {
    "SVP_ENGINEERING_AI_PLATFORM": {
        "track_actuarial_risk_derivatives": 0.10,
        "track_data_tech_cloud_ml": 0.30,
        "track_genai_agentic": 0.60,
    },
    "CHIEF_AI_OFFICER": {
        "track_actuarial_risk_derivatives": 0.16,
        "track_data_tech_cloud_ml": 0.29,
        "track_genai_agentic": 0.55,
    },
    "FIELD_CTO": {
        "track_actuarial_risk_derivatives": 0.09,
        "track_data_tech_cloud_ml": 0.43,
        "track_genai_agentic": 0.48,
    },
    "GOVERNANCE_RISK": {
        "track_actuarial_risk_derivatives": 0.40,
        "track_data_tech_cloud_ml": 0.25,
        "track_genai_agentic": 0.35,
    },
    "QUANT_TRADING": {
        "track_actuarial_risk_derivatives": 0.55,
        "track_data_tech_cloud_ml": 0.35,
        "track_genai_agentic": 0.10,
    },
    "ANTHROPIC_PARTNERSHIPS_APPLIED_AI": {
        "track_actuarial_risk_derivatives": 0.09,
        "track_data_tech_cloud_ml": 0.56,
        "track_genai_agentic": 0.35,
    },
    "INSURANCE_CARRIER_TRANSFORMATION": {
        "track_actuarial_risk_derivatives": 0.35,
        "track_data_tech_cloud_ml": 0.25,
        "track_genai_agentic": 0.40,
    },
    "INSURER_IT_AI_ENABLEMENT": {
        "track_actuarial_risk_derivatives": 0.25,
        "track_data_tech_cloud_ml": 0.40,
        "track_genai_agentic": 0.35,
    },
    "INSURANCE_BROKERAGE_IT_INNOVATION": {
        "track_actuarial_risk_derivatives": 0.22,
        "track_data_tech_cloud_ml": 0.43,
        "track_genai_agentic": 0.35,
    },
    "BANKING_PLATFORM_AI": {
        "track_actuarial_risk_derivatives": 0.35,
        "track_data_tech_cloud_ml": 0.25,
        "track_genai_agentic": 0.40,
    },
    "REGULATED_AI_GOVERNANCE": {
        "track_actuarial_risk_derivatives": 0.40,
        "track_data_tech_cloud_ml": 0.25,
        "track_genai_agentic": 0.35,
    },
    "PARTNER_APPLIED_AI_ARCHITECTURE": {
        "track_actuarial_risk_derivatives": 0.10,
        "track_data_tech_cloud_ml": 0.55,
        "track_genai_agentic": 0.35,
    },
    "HYPERSCALER_MARKETPLACE_GTM": {
        "track_actuarial_risk_derivatives": 0.10,
        "track_data_tech_cloud_ml": 0.60,
        "track_genai_agentic": 0.30,
    },
    "CONSULTING_DELIVERY_LEADERSHIP": {
        "track_actuarial_risk_derivatives": 0.18,
        "track_data_tech_cloud_ml": 0.47,
        "track_genai_agentic": 0.35,
    },
    "DATA_ANALYTICS_LEADERSHIP": {
        "track_actuarial_risk_derivatives": 0.28,
        "track_data_tech_cloud_ml": 0.37,
        "track_genai_agentic": 0.35,
    },
    "STRATEGIC_FINANCE": {
        "track_actuarial_risk_derivatives": 0.35,
        "track_data_tech_cloud_ml": 0.40,
        "track_genai_agentic": 0.25,
    },
    "HEALTHCARE_PAYER_DATA_AI": {
        "track_actuarial_risk_derivatives": 0.35,
        "track_data_tech_cloud_ml": 0.30,
        "track_genai_agentic": 0.35,
    },
    "PE_OPERATING_PARTNER_TRANSFORMATION": {
        "track_actuarial_risk_derivatives": 0.20,
        "track_data_tech_cloud_ml": 0.45,
        "track_genai_agentic": 0.35,
    },
    "AI_FINANCIAL_SERVICES": {
        "track_actuarial_risk_derivatives": 0.35,
        "track_data_tech_cloud_ml": 0.28,
        "track_genai_agentic": 0.37,
    },
    "CHIEF_REVENUE_OFFICER_COMPOSITE": {
        "track_actuarial_risk_derivatives": 0.10,
        "track_data_tech_cloud_ml": 0.60,
        "track_genai_agentic": 0.30,
    },
    "THREE_PHASE_GENERALIST": {
        "track_actuarial_risk_derivatives": 0.27,
        "track_data_tech_cloud_ml": 0.38,
        "track_genai_agentic": 0.35,
    },
}

# Employer weights across ALL 6 career lanes (slalom, unify, ibm, insurtech, ey, early_career).
SELECTOR_EMPLOYER_WEIGHTS: dict[str, dict[str, float]] = {
    "insurance_agentic_ai": {
        "slalom": 1.00,
        "unify": 0.95,
        "insurtech": 0.95,
        "ey": 0.80,
        "early_career": 0.85,
        "ibm": 0.65,
    },
    "insurance_it_strategy": {
        "insurtech": 1.00,
        "unify": 0.85,
        "ey": 0.80,
        "early_career": 0.80,
        "slalom": 0.75,
        "ibm": 0.65,
    },
    "banking_model_risk_ai": {
        "slalom": 1.00,
        "unify": 0.95,
        "ey": 0.90,
        "early_career": 0.85,
        "ibm": 0.75,
        "insurtech": 0.55,
    },
    "healthcare_payer_data_ai": {
        "slalom": 0.95,
        "unify": 0.95,
        "early_career": 0.90,
        "ey": 0.75,
        "insurtech": 0.70,
        "ibm": 0.70,
    },
    "executive_agentic_transformation": {
        "slalom": 1.00,
        "unify": 1.00,
        "ibm": 0.95,
        "ey": 0.90,
        "insurtech": 0.65,
        "early_career": 0.55,
    },
    "ai_partnerships_gtm": {
        "slalom": 1.00,
        "unify": 1.00,
        "ibm": 0.95,
        "insurtech": 0.45,
        "ey": 0.35,
        "early_career": 0.30,
    },
    "svp_agentic_engineering": {
        "slalom": 1.00,
        "unify": 0.95,
        "ibm": 0.75,
        "insurtech": 0.50,
        "ey": 0.35,
        "early_career": 0.35,
    },
    "quant_risk_hpc": {
        "early_career": 1.00,
        "ey": 0.90,
        "unify": 0.85,
        "slalom": 0.80,
        "ibm": 0.70,
        "insurtech": 0.65,
    },
    "balanced_enterprise_ai": {
        "slalom": 0.95,
        "unify": 0.90,
        "ibm": 0.80,
        "insurtech": 0.65,
        "ey": 0.60,
        "early_career": 0.55,
    },
}

# Dynamic two-page per-employer bullet budgets (total 18-20 bullets fitting 2 pages cleanly).
SLOT_BUDGET_BY_PROFILE: dict[str, dict[str, int]] = {
    "insurance_agentic_ai": {
        "slalom_bullets": 4,
        "unify_bullets": 5,
        "ibm_bullets": 3,
        "insurtech_bullets": 3,
        "ey_bullets": 2,
        "early_career_bullets": 2,
    },
    "insurance_it_strategy": {
        "slalom_bullets": 3,
        "unify_bullets": 5,
        "ibm_bullets": 3,
        "insurtech_bullets": 3,
        "ey_bullets": 2,
        "early_career_bullets": 2,
    },
    "banking_model_risk_ai": {
        "slalom_bullets": 4,
        "unify_bullets": 5,
        "ibm_bullets": 3,
        "insurtech_bullets": 2,
        "ey_bullets": 3,
        "early_career_bullets": 2,
    },
    "healthcare_payer_data_ai": {
        "slalom_bullets": 4,
        "unify_bullets": 5,
        "ibm_bullets": 3,
        "insurtech_bullets": 2,
        "ey_bullets": 2,
        "early_career_bullets": 3,
    },
    "executive_agentic_transformation": {
        "slalom_bullets": 4,
        "unify_bullets": 5,
        "ibm_bullets": 4,
        "insurtech_bullets": 2,
        "ey_bullets": 3,
        "early_career_bullets": 1,
    },
    "ai_partnerships_gtm": {
        "slalom_bullets": 4,
        "unify_bullets": 6,
        "ibm_bullets": 5,
        "insurtech_bullets": 2,
        "ey_bullets": 1,
        "early_career_bullets": 1,
    },
    "svp_agentic_engineering": {
        "slalom_bullets": 4,
        "unify_bullets": 6,
        "ibm_bullets": 5,
        "insurtech_bullets": 2,
        "ey_bullets": 1,
        "early_career_bullets": 1,
    },
    "quant_risk_hpc": {
        "slalom_bullets": 3,
        "unify_bullets": 4,
        "ibm_bullets": 3,
        "insurtech_bullets": 2,
        "ey_bullets": 3,
        "early_career_bullets": 3,
    },
    "balanced_enterprise_ai": {
        "slalom_bullets": 4,
        "unify_bullets": 5,
        "ibm_bullets": 4,
        "insurtech_bullets": 2,
        "ey_bullets": 2,
        "early_career_bullets": 1,
    },
}

# Role episodes whose substance is partner co-sell, alliance, or partner-offering go-to-market work.
COSELL_HEAVY_ROOT_IDS: frozenset[str] = frozenset({
    "reb_unify_partner_channel_cosell",
    "reb_unify_hyperscaler_joint_solution_architecture",
    "reb_slalom_ecosystem_accelerators",
    "reb_ibm_aws_alliance_partner_cosell_gtm",
    "reb_ibm_offering_accelerator_management",
})
# Selector profiles whose mandate is an industry domain or an engineering function. Partner co-sell
# evidence is off their mandate even when the route pairs commercial outcomes with the role; only a
# JD that asks for co-selling (a partner-only requirement id that survives targeting) brings it back.
# The C0.3 selector demotes those episodes for these profiles, the bullet allocation skips them, and
# a role narrative's spare-episode pool leaves them out (``cosell_evidence_off_mandate``).
COSELL_OFF_MANDATE_PROFILES: frozenset[str] = frozenset({
    "svp_agentic_engineering",
    "insurance_agentic_ai",
    "insurance_it_strategy",
    "banking_model_risk_ai",
    "healthcare_payer_data_ai",
    "quant_risk_hpc",
})


def cosell_evidence_off_mandate(
    *,
    target_role_profile: str,
    requirement_ids: Iterable[str],
    fde_context: bool,
    requires_commercial_pairing: bool,
) -> bool:
    """True when partner co-sell role episodes (``COSELL_HEAVY_ROOT_IDS``) are off this mandate.

    They stay on a partnerships mandate and wherever the JD asks for co-selling. Elsewhere they are
    off in a forward-deployed context, without commercial pairing, and for a domain or engineering
    profile (``COSELL_OFF_MANDATE_PROFILES``) whatever the commercial pairing.
    """

    if target_role_profile == "ai_partnerships_gtm":
        return False
    if PARTNER_ONLY_REQUIREMENT_IDS.intersection(str(rid) for rid in requirement_ids):
        return False
    return (
        bool(fde_context)
        or not requires_commercial_pairing
        or target_role_profile in COSELL_OFF_MANDATE_PROFILES
    )


_PATTERN_CACHE: dict[str, tuple[tuple[str, ...], re.Pattern[str]]] = {}


def _compile_word_pattern(term: str) -> tuple[tuple[str, ...], re.Pattern[str]]:
    cached = _PATTERN_CACHE.get(term)
    if cached is not None:
        return cached
    clean = term.strip().lower()
    parts = tuple(clean.split())
    escaped = re.escape(clean).replace(r"\ ", r"[\s\-/]+")
    pat = re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", re.IGNORECASE)
    entry = (parts, pat)
    _PATTERN_CACHE[term] = entry
    return entry


def has_word_signal(text: str, term: str) -> bool:
    """Match a term using strict alphanumeric word boundaries (blocks 'ai' inside 'claims')."""
    if not text or not term:
        return False
    parts, pat = _compile_word_pattern(term)
    if not parts:
        return False
    text_lower = text.lower()
    for part in parts:
        if part not in text_lower:
            return False
    return bool(pat.search(text_lower))


def count_word_signals(text: str, terms: tuple[str, ...]) -> int:
    return sum(1 for term in terms if has_word_signal(text, term))


def matched_word_signals(text: str, terms: tuple[str, ...]) -> tuple[str, ...]:
    """The distinct terms of a vocabulary found in the text, in vocabulary order."""
    return tuple(term for term in terms if has_word_signal(text, term))



def _normalize_track_weights(
    weights: Mapping[str, float],
    *,
    enforce_three_era_floor: bool = True,
) -> dict[str, float]:
    floor = 0.08 if enforce_three_era_floor else 0.0
    clipped = {k: max(floor, float(weights.get(k, 0.0))) for k in TRACK_IDS}
    total = sum(clipped.values())
    if total <= 0:
        return dict(PROJECTION_TRACK_WEIGHTS["SVP_ENGINEERING_AI_PLATFORM"])
    return {k: round(v / total, 4) for k, v in clipped.items()}


def _plain_copy(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain_copy(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_copy(item) for item in value]
    return value


@dataclass(frozen=True)
class MandateRouteDecision:
    """Single SSOT routing output consumed by expansion, selector, allocator, and synthesis."""

    canonical_projection_role: str
    taxonomy_role_family: str
    selector_profile: str
    track_weights: dict[str, float]
    employer_weights: dict[str, float]
    slot_budget_profile: dict[str, int]
    credential_elevation_ids: tuple[str, ...]
    fde_context: bool
    requires_commercial_pairing: bool
    detected_domain_signals: tuple[str, ...] = field(default_factory=tuple)
    mandate_rationale: str = ""
    # Why this route: matched terms per family, both axis decisions and the rule that decided each.
    route_evidence: dict[str, Any] = field(default_factory=dict)
    # ROLE_LEVEL_EXECUTIVE when the role title names an executive rank (``resolve_role_level``), else "".
    role_level: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "canonical_projection_role": self.canonical_projection_role,
            "taxonomy_role_family": self.taxonomy_role_family,
            "selector_profile": self.selector_profile,
            "track_weights": dict(self.track_weights),
            "employer_weights": dict(self.employer_weights),
            "slot_budget_profile": dict(self.slot_budget_profile),
            "credential_elevation_ids": list(self.credential_elevation_ids),
            "fde_context": self.fde_context,
            "requires_commercial_pairing": self.requires_commercial_pairing,
            "detected_domain_signals": list(self.detected_domain_signals),
            "mandate_rationale": self.mandate_rationale,
            "route_evidence": _plain_copy(self.route_evidence),
            "role_level": self.role_level,
        }


_INSURANCE_SIGNALS: tuple[str, ...] = (
    "insurance",
    "insurer",
    "insurtech",
    "carrier",
    "insurance underwriting",
    "insurance claims",
    "claims automation",
    "claims processing",
    "property and casualty",
    "p&c",
    "policy administration",
    "guidewire",
    "actuarial",
    "actuary",
    "fsa",
    "annuity",
    "life insurance",
    "reserving",
    "solvency ii",
    "ifrs 17",
    "brokerage",
    "policyholder",
)

_BANKING_MODEL_RISK_SIGNALS: tuple[str, ...] = (
    "banking",
    "global bank",
    "institutional bank",
    "capital markets",
    "lending",
    "lender",
    "fintech",
    "fair-lending",
    "fair lending",
    "ecoa",
    "regulation b",
    "credit risk",
    "loan origination",
    "sr 11-7",
    "sr 11 7",
    "bcbs 239",
    "ccar",
    "basel",
    "model risk",
    "mrm",
    "stress testing",
    "finra",
    "occ",
    "federal reserve",
    "regulatory reporting",
    # How a job description names a bank or lender as the employer without naming a regulation.
    "financial services",
    "financial institution",
)

_HEALTHCARE_PAYER_SIGNALS: tuple[str, ...] = (
    "healthcare",
    "health plan",
    "payer",
    "health insurer",
    "medical loss ratio",
    "mlr",
    "hipaa",
    "clinical",
    "biostatistics",
    "provider network",
    "medicare",
    "medicaid",
    "population health",
    "value-based care",
    "heor",
)

_PE_TRANSFORMATION_SIGNALS: tuple[str, ...] = (
    "private equity",
    "operating partner",
    "portfolio company",
    "portfolio companies",
    "ebitda",
    "value creation",
    "due diligence",
    "m&a",
    "management consulting",
    "operating model redesign",
    "c-suite advisory",
    "board-level",
    "steering committee",
    "agentic transformation",
)

_PARTNER_GTM_SIGNALS: tuple[str, ...] = (
    "partnerships",
    "partner ecosystem",
    "channel partner",
    "partner-led",
    "partner engineering",
    "applied ai partnerships",
    "hyperscaler",
    "co-sell",
    "cosell",
    "joint gtm",
    "go-to-market",
    "gtm",
    "systems integrator",
    "gsi",
    "isv",
    "marketplace",
    "alliances",
    # Direct and partner-led selling: the commercial side of the same go-to-market function.
    "account executive",
    "sales cycle",
    "quota",
    "renewals",
    "upsell",
    "indirect revenue",
    "pre-sales",
    "presales",
    "partner solutions",
)

_QUANT_HPC_SIGNALS: tuple[str, ...] = (
    "quantitative",
    "quant",
    "derivatives",
    "greeks",
    "exotic options",
    "stochastic",
    "monte carlo",
    "hpc",
    "high-performance computing",
    "trading",
    "hedging",
    "economic capital",
)

_AGENTIC_PLATFORM_SIGNALS: tuple[str, ...] = (
    "agentic",
    "multi-agent",
    "graphrag",
    "llm",
    "ai platform",
    "control plane",
    "orchestration",
    "cto",
    "chief technology officer",
    "svp engineering",
    "vp engineering",
    "lead engineer",
    "distributed systems",
    "microservices",
    "platform engineering",
    "cloud platform",
)

_FDE_EXPLICIT_SIGNALS: tuple[str, ...] = (
    "forward deployed",
    "forward-deployed",
    "forward deployment",
    "deployed engineering",
)

_EXECUTIVE_COMMERCIAL_SIGNALS: tuple[str, ...] = (
    "cto",
    "chief",
    "svp",
    "evp",
    "vp",
    "head of",
    "partner",
    "managing director",
    "director",
    "lead engineer",
    "p&l",
    "revenue",
    "margin",
    "commercial",
    "board",
)

# Enterprise AI leadership: setting AI direction, governance and adoption across a company. These
# phrases appear in most executive job descriptions, engineering ones included, so this function
# only displaces a qualified platform-engineering function when it leads by the signal margin.
_ENTERPRISE_AI_LEADERSHIP_SIGNALS: tuple[str, ...] = (
    "ai strategy",
    "ai vision",
    "ai roadmap",
    "multi-year roadmap",
    "ai governance",
    "responsible ai",
    "governance committee",
    "governance framework",
    "ai adoption",
    "ai literacy",
    "change management",
    "operating model",
    "use cases",
    "enterprise ai",
    "ai investment",
    "ai investments",
    "business cases",
    "value realization",
    "center of excellence",
    "board of directors",
    "executive leadership",
    "regulatory alignment",
)

# Healthcare payers are insurers, so their job descriptions carry insurance vocabulary. One of these
# terms (or a chief-data title) keeps a qualified healthcare mandate from being read as insurance.
_HEALTHCARE_DECISIVE_SIGNALS: tuple[str, ...] = ("mlr", "medical loss ratio", "hipaa")

# Title tokens: what the role title itself names. A title outranks body counts on its own axis.
_ROLE_PARTNER_TOKENS: tuple[str, ...] = (
    "partner",
    "partnerships",
    "alliance",
    "alliances",
    "gtm",
    "co-sell",
    "cosell",
    "cro",
    "revenue",
    "account executive",
    "sales",
)
_ROLE_HEALTH_TOKENS: tuple[str, ...] = ("healthcare", "health", "payer", "clinical", "biostatistics")
_ROLE_CDAO_TOKENS: tuple[str, ...] = ("cdao", "chief data", "data & ai", "data and ai", "analytics")
_ROLE_INSURANCE_TOKENS: tuple[str, ...] = ("insurance", "insurer", "insurtech", "carrier", "actuarial", "brokerage")
_ROLE_BANK_RISK_TOKENS: tuple[str, ...] = (
    "model risk",
    "mrm",
    "chief ai",
    "risk officer",
    "banking",
    "lending",
    "fintech",
    "governance",
)
_ROLE_BANKING_TOKENS: tuple[str, ...] = ("banking", "bank", "lending", "fintech")
_ROLE_TECH_EXEC_TOKENS: tuple[str, ...] = (
    "cto",
    "chief technology",
    "chief information",
    "cio",
    "cito",
    "lead engineer",
    "svp engineering",
    "vp engineering",
    "ai",
    "agentic",
)
_ROLE_ENGINEERING_TOKENS: tuple[str, ...] = (
    "engineering",
    "engineer",
    "architect",
    "tech lead",
    "technical lead",
    "developer",
    "cto",
    "chief technology",
    "agentic",
)
_ROLE_IT_STRATEGY_TOKENS: tuple[str, ...] = ("it strategy", "technology strategy", "enterprise architecture")

# Role level. A role is at executive level when its title names an executive rank: a chief officer
# (spelled out, "chief" with "officer", or as a C-suite acronym), a president, or a vice-president
# tier. Only the title decides it: a job description that mentions the board or the C-suite says
# whom the role works with, not its rank. "Director", "head of" and "lead" titles span ranks too
# widely to decide it, and "chief" without "officer" names a senior individual role ("Chief
# Architect") or a staff role ("Chief of Staff"). Consumers that shape a section for executive
# altitude (the Skills category plan, competency_term_slots.competencies_seniority_layout) read
# ``MandateRouteDecision.role_level``.
ROLE_LEVEL_EXECUTIVE = "executive"
_ROLE_CHIEF_OFFICER_TERMS: tuple[str, str] = ("chief", "officer")
_ROLE_EXECUTIVE_RANK_TOKENS: tuple[str, ...] = (
    "ceo",
    "cto",
    "cio",
    "cfo",
    "coo",
    "cdo",
    "cdao",
    "caio",
    "ciso",
    "cito",
    "cpo",
    "cro",
    "cmo",
    "president",
    "vice president",
    "evp",
    "svp",
    "vp",
)
ROLE_LEVEL_RULE = "role_title_names_executive_rank_v1"


def resolve_role_level(target_role: str) -> dict[str, Any]:
    """The role level the title names: ``{"level", "decided_by", "matched_title_terms", "rule"}``."""
    title = str(target_role or "").strip()
    matched = list(matched_word_signals(title, _ROLE_EXECUTIVE_RANK_TOKENS))
    if all(has_word_signal(title, term) for term in _ROLE_CHIEF_OFFICER_TERMS):
        matched.insert(0, " ".join(_ROLE_CHIEF_OFFICER_TERMS))
    return {
        "level": ROLE_LEVEL_EXECUTIVE if matched else "",
        "decided_by": "role_title_names_executive_rank" if matched else "role_title_names_no_executive_rank",
        "matched_title_terms": list(matched),
        "rule": ROLE_LEVEL_RULE,
    }


_CAPITAL_MRM_SIGNALS: tuple[str, ...] = (
    "sr 11-7",
    "sr 11 7",
    "bcbs 239",
    "ccar",
    "basel",
    "stress testing",
    "capital markets",
)

ROUTE_SCORING_VERSION = "distinct_affirmed_terms_per_axis_v2"
# Lead in distinct signal terms one qualified function needs over another to win outright.
FUNCTION_SIGNAL_MARGIN = 2
# Distinct terms an industry or function needs before it can be chosen without a title naming it.
INDUSTRY_MIN_SIGNALS = 2
PARTNER_MIN_SIGNALS = 3
ENGINEERING_MIN_SIGNALS = 2
LEADERSHIP_MIN_SIGNALS = 2
# Which industry a tie goes to when the title names none of the tied industries.
INDUSTRY_TIE_PRECEDENCE: tuple[str, ...] = ("healthcare_payer", "insurance", "banking_mrm")


_NEGATED_NON_CENTRAL_CLAUSE_RE = re.compile(
    r"(?i)\b(?:"
    r"(?:is|are|was|were)\s+not\s+(?:the\s+|a\s+|an\s+)?(?:central|core|primary|applicable|relevant|part\s+of|b2b)"
    r"|non[\s\-]?central"
    r"|not\s+a\s+b2b\s+software\s+vendor"
    r"|rather\s+than\s+(?:a\s+|an\s+|external\s+)?(?:b2b|external|partner|co[\s\-]?sell|channel|vendor)"
    r"|ahead\s+of\s+(?:external|partner|co[\s\-]?sell|channel|commercial\s+alliances?)"
    r"|outside\s+(?:the\s+)?(?:core|primary)\s+(?:business\s+)?model"
    r"|out\s+of\s+scope"
    r")\b"
)


# A denial cue negates everything after it up to the end of its clause: "community-led rather than built on
# formal GSI or hyperscaler co-sell channels", "does not rely on traditional GSI co-sell", "no formal partner
# program". Research writers phrase these disclaimers differently every run, so the motion named after the
# cue is dropped (the text before it, and any later clause after ';' or 'but', still counts as a mandate signal).
_DENIAL_TAIL_CUE_RE = re.compile(
    r"(?i)\b(?:"
    r"rather\s+than|instead\s+of|as\s+opposed\s+to"
    r"|(?:does|do|did)\s+not|(?:doesn|don|didn)['’]t"
    r"|(?:has|have)\s+no|no\s+(?:formal|disclosed|announced|public|established)"
    r"|not\s+(?:yet\s+)?(?:built|based|reliant|dependent|focused)\s+on"
    r"|without\s+(?:a\s+|any\s+)?(?:formal|traditional|external)"
    r"|(?:is|are|was|were)\s+not\s+(?:currently\s+|yet\s+)?[a-z]+ing"
    r"|not\s+(?:responsible|accountable)\s+for"
    # Modal and contracted negations, "never" and exclusions: "you will not run channel partners",
    # "this isn't a co-sell role", "excluding hyperscaler alliances".
    r"|(?:will|would|shall|should|must|can|may)\s+not|cannot"
    r"|(?:won|can|shouldn|wouldn|isn|aren|wasn|weren)['’]t"
    r"|never|exclud(?:e|es|ed|ing)"
    r")\b"
)
_CLAUSE_END_RE = re.compile(r";|\bbut\b", re.IGNORECASE)
# A scope-exclusion cue negates the rest of its sentence, list separators included: "De-emphasize:
# marketplace listing; partner engineering" excludes both items.
_SENTENCE_EXCLUSION_CUE_RE = re.compile(r"(?i)\bde[\s\-]?emphasi[sz]e[sd]?\b")


def _drop_denied_tail(sentence: str) -> str:
    """Cut each clause at its first denial cue; clauses are separated by ';' or 'but'."""
    exclusion = _SENTENCE_EXCLUSION_CUE_RE.search(sentence)
    if exclusion:
        sentence = sentence[: exclusion.start()]
    parts = _CLAUSE_END_RE.split(sentence)
    kept = []
    for part in parts:
        cue = _DENIAL_TAIL_CUE_RE.search(part)
        kept.append(part[: cue.start()].rstrip(" ,") if cue else part)
    return "; ".join(p for p in kept if p.strip())


_MARKDOWN_HEADING_LINE_RE = re.compile(r"^\s*#{1,6}\s+")
_LIST_ITEM_LINE_RE = re.compile(r"^\s*(?:[-*+•–—]|\(?\d{1,2}[.)])\s+\S")


def strip_negated_non_central_clauses(text: str) -> str:
    """Remove fixed briefing template headings, proof-disclaimer footers, and negated non-central clauses."""
    raw = str(text or "")
    if not raw.strip():
        return ""
    kept: list[str] = []
    skip_section = False
    for line in raw.splitlines():
        if _MARKDOWN_HEADING_LINE_RE.match(line):
            heading_low = _MARKDOWN_HEADING_LINE_RE.sub("", line).strip().lower()
            skip_section = heading_low.startswith("do not use as proof")
            continue
        if skip_section:
            continue
        sentences = re.split(r"(?<=[.!?])\s+", line)
        line_kept = [
            _drop_denied_tail(s) for s in sentences if s and not _NEGATED_NON_CENTRAL_CLAUSE_RE.search(s)
        ]
        line_kept = [s for s in line_kept if s.strip()]
        if line_kept:
            kept.append(" ".join(line_kept))
    return "\n".join(kept)


def affirmed_job_text(text: str) -> tuple[str, int]:
    """Role and job-description text with denied clauses cut, plus how many sentences were cut.

    A job description that says what the role is not ("is not running a co-sell motion", "rather
    than external channel partners") must not count as a signal for the function it denies. Unlike a
    briefing, every line is kept: a job description's headings carry the title and section names.
    """
    kept: list[str] = []
    cut = 0
    in_excluded_list = False
    for line in str(text or "").splitlines():
        if in_excluded_list:
            # List items under an exclusion heading ("De-emphasize:") are excluded with it.
            if _LIST_ITEM_LINE_RE.match(line):
                cut += 1
                kept.append("")
                continue
            in_excluded_list = False
        exclusion = _SENTENCE_EXCLUSION_CUE_RE.search(line)
        if exclusion and not line[exclusion.end() :].strip(" :\t"):
            in_excluded_list = True
        out: list[str] = []
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            if not sentence:
                continue
            if _NEGATED_NON_CENTRAL_CLAUSE_RE.search(sentence):
                cut += 1
                continue
            if _SENTENCE_EXCLUSION_CUE_RE.search(sentence) or _DENIAL_TAIL_CUE_RE.search(sentence):
                cut += 1
            affirmed = _drop_denied_tail(sentence)
            if affirmed.strip():
                out.append(affirmed)
        kept.append(" ".join(out))
    return "\n".join(kept), cut


def _read_if_file_path(value: str) -> str:
    text = str(value or "")
    if text and ("\n" not in text) and len(text) < 500:
        try:
            cand = Path(text)
            if cand.is_file():
                return cand.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
    return text


def plan_targeting_text(*, target_role: str = "", jd_text: str = "") -> str:
    """The text a resume plan is targeted on: the role title and the job description, denied clauses cut.

    This is the single targeting input of the plan (route, requirement ids, root and row ranking). A
    research briefing is not part of it: the briefing describes the employer, is reworded on every
    research run and so would give one job a different plan per run; it reaches the writers only.
    """
    affirmed, _denied = affirmed_job_text(f"{str(target_role or '').strip()}\n{_read_if_file_path(jd_text)}")
    return affirmed


def resolve_mandate_route(
    *,
    target_role: str = "",
    jd_text: str = "",
    briefing_text: str = "",
    taxonomy: Mapping[str, Any] | None = None,
) -> MandateRouteDecision:
    """Deterministically resolve unified mandate routing across all layers.

    The target role and the job description state what the employer is hiring for, so they alone
    decide the route. A briefing describes the employer and is reworded on every research run, so it
    is never a routing input, not even when the role and job description carry no routing signal:
    such a job takes the default route. Every caller therefore resolves the same route for one role
    and job description whatever briefing text it holds (``briefing_text`` is accepted for caller
    compatibility and ignored). Denied clauses of the job description never count as a signal.
    """
    jd_clean = _read_if_file_path(jd_text)
    role_clean = str(target_role or "").strip()
    job_text = f"{role_clean}\n{jd_clean}"
    affirmed, denied_sentences = affirmed_job_text(job_text)
    _ = briefing_text
    decision, _has_routing_signal = _route_from_signal_text(
        role_clean=role_clean,
        jd_clean=jd_clean,
        blob=affirmed,
        raw_blob=job_text,
        signal_source="role_and_job_description",
        denied_sentences=denied_sentences,
    )
    return decision


def _has_any(text: str, tokens: tuple[str, ...]) -> bool:
    return any(has_word_signal(text, tok) for tok in tokens)


def _resolve_industry(
    *,
    hits: Mapping[str, int],
    role_named: Mapping[str, bool],
    role_has_bank_risk: bool,
    payer_overlap: bool,
) -> dict[str, Any]:
    """Pick the employer industry: most distinct terms among eligible industries, ties by rule."""
    eligible = [
        family
        for family in INDUSTRY_TIE_PRECEDENCE
        if hits[family] >= INDUSTRY_MIN_SIGNALS
        or (role_named[family] and family != "banking_mrm")
        or (family == "banking_mrm" and role_has_bank_risk and hits[family] >= 1)
    ]
    notes: list[str] = []
    if payer_overlap and "healthcare_payer" in eligible and "insurance" in eligible:
        eligible.remove("insurance")
        notes.append("healthcare_payer_terms_outrank_shared_insurance_vocabulary")
    winner = ""
    decided_by = "no_eligible_industry"
    if eligible:
        top = max(hits[family] for family in eligible)
        leaders = [family for family in eligible if hits[family] == top]
        named = [family for family in leaders if role_named[family]]
        if len(leaders) == 1:
            winner, decided_by = leaders[0], "most_distinct_signal_terms"
        elif len(named) == 1:
            winner, decided_by = named[0], "tie_broken_by_role_title"
        else:
            winner, decided_by = leaders[0], "tie_broken_by_configured_precedence"
    return {
        "winner": winner,
        "decided_by": decided_by,
        "eligible": eligible,
        "scores": {family: int(hits[family]) for family in INDUSTRY_TIE_PRECEDENCE},
        "min_signals": INDUSTRY_MIN_SIGNALS,
        "tie_precedence": list(INDUSTRY_TIE_PRECEDENCE),
        "notes": notes,
    }


def _resolve_function_contest(
    *,
    matched: Mapping[str, tuple[str, ...]],
    role_has_partner: bool,
    role_has_engineering: bool,
) -> dict[str, Any]:
    """Compare the body-scored functions: partnerships, platform engineering, enterprise AI leadership.

    Returns the winner among those three ("" when none qualifies) and the rule that decided. The
    title-led functions (private equity, data, finance, quantitative) are resolved by the caller.
    """
    scores = {
        family: len(matched[family])
        for family in ("partnerships_gtm", "agentic_platform", "enterprise_ai_leadership")
    }
    partner_ok = scores["partnerships_gtm"] >= PARTNER_MIN_SIGNALS
    engineering_ok = scores["agentic_platform"] >= ENGINEERING_MIN_SIGNALS
    leadership_ok = scores["enterprise_ai_leadership"] >= LEADERSHIP_MIN_SIGNALS
    winner = ""
    decided_by = "no_function_qualified"
    if role_has_partner:
        winner, decided_by = "partnerships_gtm", "role_title_names_function"
    elif partner_ok and engineering_ok:
        lead = scores["partnerships_gtm"] - scores["agentic_platform"]
        if lead >= FUNCTION_SIGNAL_MARGIN:
            winner, decided_by = "partnerships_gtm", "signal_lead_at_least_margin"
        elif lead <= -FUNCTION_SIGNAL_MARGIN or role_has_engineering:
            winner = "agentic_platform"
            decided_by = (
                "signal_lead_at_least_margin"
                if lead <= -FUNCTION_SIGNAL_MARGIN
                else "inside_margin_role_title_names_function"
            )
        else:
            winner, decided_by = "generalist", "inside_margin_title_names_neither_generalist_fallback"
    elif partner_ok:
        winner, decided_by = "partnerships_gtm", "only_qualified_function"
    elif engineering_ok:
        winner, decided_by = "agentic_platform", "only_qualified_function"
    if winner == "agentic_platform" and leadership_ok and not role_has_engineering:
        if scores["enterprise_ai_leadership"] - scores["agentic_platform"] >= FUNCTION_SIGNAL_MARGIN:
            winner, decided_by = "enterprise_ai_leadership", "signal_lead_at_least_margin"
    elif not winner and leadership_ok:
        winner, decided_by = "enterprise_ai_leadership", "only_qualified_function"
    return {
        "winner": winner,
        "decided_by": decided_by,
        "scores": scores,
        "qualified": [
            family
            for family, ok in (
                ("partnerships_gtm", partner_ok),
                ("agentic_platform", engineering_ok),
                ("enterprise_ai_leadership", leadership_ok),
            )
            if ok
        ],
        "margin": FUNCTION_SIGNAL_MARGIN,
    }


def _route_from_signal_text(
    *,
    role_clean: str,
    jd_clean: str,
    blob: str,
    raw_blob: str = "",
    signal_source: str = "role_and_job_description",
    denied_sentences: int = 0,
) -> tuple[MandateRouteDecision, bool]:
    """Route from one signal text; the flag says whether that text carried any routing signal.

    ``blob`` is the affirmed signal text (denied clauses cut); ``raw_blob`` is the same text before
    cutting, read only for an explicit "no agentic" / "no partner" statement.
    """
    raw_low = (raw_blob or blob).lower()
    matched: dict[str, tuple[str, ...]] = {
        "insurance": matched_word_signals(blob, _INSURANCE_SIGNALS),
        "banking_mrm": matched_word_signals(blob, _BANKING_MODEL_RISK_SIGNALS),
        "healthcare_payer": matched_word_signals(blob, _HEALTHCARE_PAYER_SIGNALS),
        "pe_transformation": matched_word_signals(blob, _PE_TRANSFORMATION_SIGNALS),
        "partnerships_gtm": matched_word_signals(blob, _PARTNER_GTM_SIGNALS),
        "quant_hpc": matched_word_signals(blob, _QUANT_HPC_SIGNALS),
        "agentic_platform": matched_word_signals(blob, _AGENTIC_PLATFORM_SIGNALS),
        "enterprise_ai_leadership": matched_word_signals(blob, _ENTERPRISE_AI_LEADERSHIP_SIGNALS),
    }
    ins_hits = len(matched["insurance"])
    bank_hits = len(matched["banking_mrm"])
    health_hits = len(matched["healthcare_payer"])
    pe_hits = len(matched["pe_transformation"])
    partner_hits = len(matched["partnerships_gtm"])
    quant_hits = len(matched["quant_hpc"])
    agentic_hits = len(matched["agentic_platform"])

    role_has_partner = _has_any(role_clean, _ROLE_PARTNER_TOKENS)
    role_has_pe_partner = has_word_signal(role_clean, "operating partner") or (
        has_word_signal(role_clean, "partner") and pe_hits >= 2
    )
    role_has_health = _has_any(role_clean, _ROLE_HEALTH_TOKENS)
    role_has_cdao = _has_any(role_clean, _ROLE_CDAO_TOKENS)
    role_has_ins = _has_any(role_clean, _ROLE_INSURANCE_TOKENS)
    role_has_bank_risk = _has_any(role_clean, _ROLE_BANK_RISK_TOKENS)
    role_has_tech_exec = _has_any(role_clean, _ROLE_TECH_EXEC_TOKENS)
    role_has_engineering = _has_any(role_clean, _ROLE_ENGINEERING_TOKENS)
    role_names_it_strategy = _has_any(role_clean, _ROLE_IT_STRATEGY_TOKENS)

    # FDE context strictly requires explicit forward-deployed signals (NEVER SR 11-7 / model risk!).
    fde_context = count_word_signals(blob, _FDE_EXPLICIT_SIGNALS) > 0 and not role_has_partner and not role_has_pe_partner

    # Commercial outcomes pairing is ON for all executive / engineering leadership roles.
    requires_commercial_pairing = (
        count_word_signals(role_clean, _EXECUTIVE_COMMERCIAL_SIGNALS) > 0
        or count_word_signals(blob, _EXECUTIVE_COMMERCIAL_SIGNALS) >= 2
    )

    detected = [f"{family}:{len(terms)}" for family, terms in matched.items() if terms]

    # Determine primary domain archetype cleanly without brittle single-word traps.
    single_track_quant_only = (
        quant_hits >= 3
        and agentic_hits == 0
        and partner_hits == 0
        and ("no agentic" in raw_low or "no partner" in raw_low)
    )

    industry = _resolve_industry(
        hits={"healthcare_payer": health_hits, "insurance": ins_hits, "banking_mrm": bank_hits},
        role_named={
            "healthcare_payer": role_has_health,
            "insurance": role_has_ins,
            "banking_mrm": _has_any(role_clean, _ROLE_BANKING_TOKENS),
        },
        role_has_bank_risk=role_has_bank_risk,
        payer_overlap=role_has_cdao or _has_any(blob, _HEALTHCARE_DECISIVE_SIGNALS),
    )
    function = _resolve_function_contest(
        matched=matched,
        role_has_partner=role_has_partner and not role_has_pe_partner,
        role_has_engineering=role_has_engineering,
    )
    industry_winner = str(industry["winner"])
    function_winner = str(function["winner"])
    # An explicit single-track quantitative or forward-deployed mandate is decided before the axes.
    decided_axis = "function"

    profile_branch_matched = True
    if single_track_quant_only:
        proj = "QUANT_TRADING"
        tax_id = "QUANT_TRADING_HPC"
        sel_prof = "quant_risk_hpc"
        rationale = "Pure quantitative risk/derivatives/HPC mandate."
        function_winner, function["decided_by"] = "quant_hpc", "explicit_single_track_quantitative_mandate"
    elif fde_context:
        proj = "SVP_ENGINEERING_AI_PLATFORM"
        tax_id = "ENGINEERING_PLATFORM"
        sel_prof = "svp_agentic_engineering"
        rationale = "Forward-deployed AI platform engineering leadership mandate."
        function_winner, function["decided_by"] = "agentic_platform", "explicit_forward_deployed_mandate"
    elif industry_winner == "healthcare_payer":
        decided_axis = "industry"
        proj = "HEALTHCARE_PAYER_DATA_AI"
        tax_id = "DATA_ANALYTICS_LEADERSHIP"
        sel_prof = "healthcare_payer_data_ai"
        rationale = "Healthcare payer/provider data, biostatistics, and AI executive mandate."
    elif industry_winner == "insurance":
        decided_axis = "industry"
        has_brokerage = has_word_signal(blob, "brokerage") or has_word_signal(blob, "distribution technology")
        has_it_strategy = has_word_signal(blob, "it strategy") or has_word_signal(blob, "enterprise architecture")
        if has_brokerage:
            proj = "INSURANCE_BROKERAGE_IT_INNOVATION"
            tax_id = "INSURANCE_BROKERAGE_IT_INNOVATION"
            sel_prof = "insurance_it_strategy"
            rationale = "Insurance brokerage IT innovation and distribution architecture mandate."
        elif role_names_it_strategy and has_it_strategy and agentic_hits < ENGINEERING_MIN_SIGNALS:
            # The title names IT strategy: the "ai" in "IT Strategy & AI Enablement" is not a CTO title.
            proj = "INSURER_IT_AI_ENABLEMENT"
            tax_id = "INSURER_IT_AI_ENABLEMENT"
            sel_prof = "insurance_it_strategy"
            rationale = "Insurer IT strategy and enterprise architecture enablement mandate."
        elif role_has_tech_exec or agentic_hits >= 2 or not has_it_strategy:
            proj = "INSURANCE_CARRIER_TRANSFORMATION"
            tax_id = "INSURANCE_CARRIER_TRANSFORMATION"
            sel_prof = "insurance_agentic_ai"
            rationale = "Insurance carrier / digital insurer engineering, CTO, and AI transformation mandate."
        else:
            proj = "INSURER_IT_AI_ENABLEMENT"
            tax_id = "INSURER_IT_AI_ENABLEMENT"
            sel_prof = "insurance_it_strategy"
            rationale = "Insurer IT strategy and enterprise architecture enablement mandate."
    elif industry_winner == "banking_mrm":
        decided_axis = "industry"
        if has_word_signal(blob, "model risk") or has_word_signal(blob, "sr 11-7") or has_word_signal(blob, "sr 11 7") or has_word_signal(blob, "ccar") or has_word_signal(blob, "basel"):
            proj = "REGULATED_AI_GOVERNANCE" if bank_hits <= 2 and not has_word_signal(blob, "banking") else "BANKING_PLATFORM_AI"
            tax_id = proj
            sel_prof = "banking_model_risk_ai"
            rationale = "Regulated banking AI platform and model risk governance mandate."
        else:
            proj = "BANKING_PLATFORM_AI"
            tax_id = "BANKING_PLATFORM_AI"
            sel_prof = "banking_model_risk_ai"
            rationale = "Banking AI platform leadership mandate."
    elif role_has_pe_partner or (pe_hits >= 3 and not role_has_partner):
        proj = "PE_OPERATING_PARTNER_TRANSFORMATION"
        tax_id = "CONSULTING_DELIVERY_LEADERSHIP"
        sel_prof = "executive_agentic_transformation"
        rationale = "Private equity operating partner / enterprise AI transformation mandate."
        function_winner, function["decided_by"] = "pe_transformation", "role_title_or_three_private_equity_terms"
    elif function_winner == "partnerships_gtm":
        if has_word_signal(blob, "applied ai") or has_word_signal(blob, "reference architecture") or has_word_signal(blob, "partner engineering") or has_word_signal(blob, "deployment engineering"):
            proj = "PARTNER_APPLIED_AI_ARCHITECTURE"
            tax_id = "PARTNER_APPLIED_AI_ARCHITECTURE"
        elif has_word_signal(blob, "marketplace") or has_word_signal(blob, "hyperscaler"):
            proj = "HYPERSCALER_MARKETPLACE_GTM"
            tax_id = "HYPERSCALER_MARKETPLACE_GTM"
        else:
            proj = "ANTHROPIC_PARTNERSHIPS_APPLIED_AI"
            tax_id = "PARTNERSHIPS_GTM"
        sel_prof = "ai_partnerships_gtm"
        rationale = "Frontier AI / hyperscaler partner architecture and commercial GTM mandate."
    elif role_has_cdao and not agentic_hits >= 4:
        proj = "DATA_ANALYTICS_LEADERSHIP"
        tax_id = "DATA_ANALYTICS_LEADERSHIP"
        sel_prof = "balanced_enterprise_ai"
        rationale = "Enterprise data, analytics, and governed AI leadership mandate."
        function_winner, function["decided_by"] = "data_analytics", "role_title_names_function"
    elif has_word_signal(blob, "cfo") or has_word_signal(blob, "strategic finance") or has_word_signal(blob, "synergy"):
        proj = "STRATEGIC_FINANCE"
        tax_id = "STRATEGIC_FINANCE"
        sel_prof = "executive_agentic_transformation"
        rationale = "Strategic finance, M&A analytics, and commercial value mandate."
        function_winner, function["decided_by"] = "strategic_finance", "finance_term_present"
    elif quant_hits >= 3:
        proj = "QUANT_TRADING"
        tax_id = "QUANT_TRADING_HPC"
        sel_prof = "quant_risk_hpc"
        rationale = "Quantitative modeling, derivatives, and HPC leadership mandate."
        function_winner, function["decided_by"] = "quant_hpc", "three_quantitative_terms"
    elif function_winner == "agentic_platform":
        proj = "SVP_ENGINEERING_AI_PLATFORM"
        tax_id = "ENGINEERING_PLATFORM"
        sel_prof = "svp_agentic_engineering"
        rationale = "SVP Engineering / CTO agentic AI platform and cloud engineering mandate."
    else:
        # Generalist: enterprise AI leadership won its contest, two functions tied inside the margin,
        # or nothing qualified. Only the last case leaves the decision open to a briefing.
        profile_branch_matched = function_winner in ("enterprise_ai_leadership", "generalist")
        proj = "THREE_PHASE_GENERALIST" if (ins_hits + bank_hits + quant_hits > 0 and partner_hits > 0 and agentic_hits > 0) else "CHIEF_AI_OFFICER"
        tax_id = "EXECUTIVE_LEADERSHIP"
        sel_prof = "balanced_enterprise_ai"
        if function_winner == "enterprise_ai_leadership":
            rationale = "Enterprise AI strategy, governance, and adoption leadership mandate."
        elif function_winner == "generalist":
            rationale = "Blended partner and platform mandate with no leading function; generalist executive AI leadership."
        else:
            function_winner = "generalist"
            rationale = "Generalist executive AI and enterprise technology leadership mandate."
    function["winner"] = function_winner

    has_capital_mrm = _has_any(blob, _CAPITAL_MRM_SIGNALS)
    # Refine track weights with domain-aware bumps while keeping 3-era representation intact.
    base_tracks = dict(PROJECTION_TRACK_WEIGHTS.get(proj) or PROJECTION_TRACK_WEIGHTS["SVP_ENGINEERING_AI_PLATFORM"])
    if ins_hits >= 2 or has_capital_mrm or health_hits >= 2 or quant_hits >= 2:
        base_tracks["track_actuarial_risk_derivatives"] += 0.05
    elif sel_prof == "banking_model_risk_ai" and ins_hits == 0 and quant_hits == 0 and role_has_tech_exec:
        base_tracks["track_actuarial_risk_derivatives"] = max(0.18, base_tracks["track_actuarial_risk_derivatives"] - 0.12)
        base_tracks["track_data_tech_cloud_ml"] += 0.08
        base_tracks["track_genai_agentic"] += 0.04
    if partner_hits >= 2 or pe_hits >= 2 or has_word_signal(blob, "aws") or has_word_signal(blob, "cloud"):
        base_tracks["track_data_tech_cloud_ml"] += 0.04
    if agentic_hits >= 2:
        base_tracks["track_genai_agentic"] += 0.04
    track_weights = _normalize_track_weights(
        base_tracks,
        enforce_three_era_floor=not single_track_quant_only,
    )

    employer_weights = dict(
        SELECTOR_EMPLOYER_WEIGHTS.get(sel_prof) or SELECTOR_EMPLOYER_WEIGHTS["balanced_enterprise_ai"]
    )
    if sel_prof == "banking_model_risk_ai" and ins_hits == 0 and quant_hits == 0 and not has_capital_mrm and role_has_tech_exec:
        employer_weights["ibm"] = max(employer_weights.get("ibm", 0.75), 0.85)
        employer_weights["early_career"] = min(employer_weights.get("early_career", 0.85), 0.50)
    slot_budgets = dict(
        SLOT_BUDGET_BY_PROFILE.get(sel_prof) or SLOT_BUDGET_BY_PROFILE["balanced_enterprise_ai"]
    )

    # Credential elevation policy (canonical graph node IDs): elevate FSA / Columbia MS / AWS SA Pro
    # strictly when differentiating for the target mandate (role-routed actuarial elevation).
    creds: list[str] = []
    if ins_hits >= 1 or has_capital_mrm or health_hits >= 1 or quant_hits >= 1 or pe_hits >= 2:
        creds.append("cert_fsa_001")
    if health_hits >= 1 or role_has_cdao or quant_hits >= 1 or has_capital_mrm or ins_hits >= 2:
        creds.append("edu_columbia_ms_001")
    if agentic_hits >= 1 or partner_hits >= 1 or has_word_signal(blob, "aws") or has_word_signal(blob, "cloud"):
        creds.append("cert_aws_sa_pro_001")
    if not creds:
        creds.extend(["cert_fsa_001", "cert_aws_sa_pro_001"])
    # JD-relevance gate: domain credentials (actuarial / biostatistics) elevate only when the
    # role + JD (not briefing market context) carry a matching canonical requirement id; ``blob`` is the
    # affirmed role + JD text, so a denied clause never elevates a credential.
    creds = list(jd_relevant_credential_elevation_ids(creds, canonical_requirement_ids(blob)))

    role_level = resolve_role_level(role_clean)
    decision = MandateRouteDecision(
        canonical_projection_role=proj,
        taxonomy_role_family=tax_id,
        selector_profile=sel_prof,
        track_weights=track_weights,
        employer_weights=employer_weights,
        slot_budget_profile=slot_budgets,
        credential_elevation_ids=tuple(dict.fromkeys(creds)),
        fde_context=fde_context,
        requires_commercial_pairing=requires_commercial_pairing,
        detected_domain_signals=tuple(detected),
        mandate_rationale=rationale,
        route_evidence={
            "scoring": ROUTE_SCORING_VERSION,
            "signal_source": signal_source,
            "denied_sentences_cut": int(denied_sentences),
            "decided_axis": decided_axis,
            "industry": industry,
            "function": function,
            "matched_terms": {family: list(terms) for family, terms in matched.items() if terms},
            "role_level": role_level,
        },
        role_level=str(role_level["level"]),
    )
    return decision, profile_branch_matched or bool(detected)


class MandateRoutingEngine:
    """Stateful facade caching taxonomy lookups for repeatable mandate routing."""

    def __init__(self, repo_root: Path | None = None) -> None:
        self.repo_root = repo_root or ROOT
        self._taxonomy_cache: dict[str, Any] | None = None

    def load_taxonomy(self) -> dict[str, Any]:
        if self._taxonomy_cache is not None:
            return self._taxonomy_cache
        tax_path = resolve_apps_rg_path(
            self.repo_root,
            "config",
            "domain_contract",
            "master_role_family_taxonomy.yaml",
        )
        import yaml  # type: ignore[import-untyped]

        loaded = yaml.safe_load(tax_path.read_text(encoding="utf-8")) or {}
        self._taxonomy_cache = dict(loaded) if isinstance(loaded, dict) else {}
        return self._taxonomy_cache

    def route(
        self,
        *,
        target_role: str = "",
        jd_text: str = "",
        briefing_text: str = "",
    ) -> MandateRouteDecision:
        return resolve_mandate_route(
            target_role=target_role,
            jd_text=jd_text,
            briefing_text=briefing_text,
            taxonomy=self.load_taxonomy(),
        )


__all__ = [
    "ALL_EMPLOYER_LANES",
    "CANONICAL_TAXONOMY_TO_PROJECTION",
    "MandateRouteDecision",
    "MandateRoutingEngine",
    "PROJECTION_TRACK_WEIGHTS",
    "SELECTOR_EMPLOYER_WEIGHTS",
    "SLOT_BUDGET_BY_PROFILE",
    "TRACK_IDS",
    "FUNCTION_SIGNAL_MARGIN",
    "INDUSTRY_TIE_PRECEDENCE",
    "ROLE_LEVEL_EXECUTIVE",
    "ROLE_LEVEL_RULE",
    "ROUTE_SCORING_VERSION",
    "affirmed_job_text",
    "count_word_signals",
    "has_word_signal",
    "matched_word_signals",
    "plan_targeting_text",
    "resolve_mandate_route",
    "resolve_role_level",
]
