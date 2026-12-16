"""Canonical JD requirement ids and JD-relevance gating for credential elevation.

Stdlib-only leaf module so both the mandate router (credential elevation
producer) and the graph role-episode selector (requirement coverage) share one
vocabulary without an import cycle.  Requirement ids describe *targeting
coverage* only; they never grant claim authority.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable, Mapping

_WORD_RE = re.compile(r"[a-z0-9]+")

# Stable requirement ids rather than the varied phrases emitted by job
# descriptions and graph bundles.  Insurance patterns are qualified because
# bare "underwriting" / "claims" also describe credit lending and generic prose
# (kept in parity with the router's _INSURANCE_SIGNALS disambiguation).
CANONICAL_REQUIREMENT_PATTERNS: dict[str, tuple[str, ...]] = {
    "partner_cosell": ("co-sell", "co sell", "co-selling", "joint gtm", "joint go to market"),
    "hyperscaler_alliance": ("hyperscaler", "aws alliance", "cloud alliance", "strategic alliance", "gcp", "google cloud", "vertex ai", "model armor", "anthropic", "claude", "openai", "codex"),
    "si_enablement": ("systems integrator", "system integrator", " si ", "sis", "isv", "partner enablement"),
    "solution_architecture": ("solution architecture", "reference architecture", "applied ai architecture"),
    "deployment_adoption": ("deployment", "adoption", "production rollout", "go live"),
    "partner_gtm": ("partner gtm", "partner motion", "channel", "ecosystem", "partner-led"),
    "forward_deployed_execution": ("forward deployed", "forward deployment", "rapid prototyping", "prototype to production", "client delivery"),
    "engineering_org_leadership": ("105 software engineers", "engineering practice leadership", "build the fde team", "operating model"),
    "regulated_ai_governance": ("model risk", "sr 11 7", "bcbs 239", "ccar", "regulated financial", "banking", "ai governance", "regulatory", "compliance", "basel"),
    "insurance_core_modernization": (
        "insurance", "insurer", "insurtech", "insurance underwriting", "insurance claims", "claims automation",
        "claims processing", "property and casualty", "guidewire", "policy administration", "brokerage", "carrier",
        "actuarial", "fsa", "reserving", "annuity",
    ),
    "actuarial_quant_hpc": ("actuarial", "fsa", "derivatives", "greeks", "stochastic", "hpc", "capital modeling", "ifrs 17", "solvency ii", "economic capital"),
    "healthcare_biostat_data": ("healthcare", "payer", "health plan", "mlr", "medical loss ratio", "hipaa", "biostatistics", "clinical", "medicare", "medicaid"),
    "commercial_pnl_value": ("p l", "ebitda", "margin expansion", "ip revenue", "private equity", "operating partner", "commercialization", "value creation"),
    # Executive CIO/CAIO mandate themes that competencies must cover when verified evidence exists.
    "model_explainability": ("explainability", "explainable", "interpretability", "model transparency", "audit standards"),
    "data_protection_security": ("data protection", "data privacy", "privacy", "security", "cybersecurity"),
    "team_development_leadership": ("coach", "develop and retain", "reskilling", "talent development", "distributed team", "growing people", "development plans"),
}

# Partner go-to-market requirement ids. They count as targeting coverage only for a partnerships
# mandate or a JD that itself asks for co-selling; elsewhere targeting drops them.
PARTNER_ONLY_REQUIREMENT_IDS: frozenset[str] = frozenset(
    {"partner_cosell", "hyperscaler_alliance", "si_enablement", "partner_gtm"}
)

# Domain-specific credentials are elevated only when the JD carries a matching
# requirement id.  Credentials absent from this map are not relevance-gated here.
_ACTUARIAL_BIOSTAT_REQUIREMENT_IDS: tuple[str, ...] = (
    "actuarial_quant_hpc",
    "insurance_core_modernization",
    "healthcare_biostat_data",
)
CREDENTIAL_ELEVATION_RELEVANCE_REQUIREMENT_IDS: dict[str, tuple[str, ...]] = {
    "cert_fsa_001": _ACTUARIAL_BIOSTAT_REQUIREMENT_IDS,
    "edu_columbia_ms_001": _ACTUARIAL_BIOSTAT_REQUIREMENT_IDS,
    "edu_columbia_ms_biostat_001": _ACTUARIAL_BIOSTAT_REQUIREMENT_IDS,
}


@lru_cache(maxsize=4096)
def normalized_requirement_text(value: str) -> str:
    return " ".join(_WORD_RE.findall(str(value or "").casefold().replace("_", " ")))


@lru_cache(maxsize=512)
def canonical_requirement_ids(value: str) -> tuple[str, ...]:
    """Return the stable target-requirement ids evidenced by ``value``."""

    normalized = f" {normalized_requirement_text(value)} "
    return tuple(
        requirement_id
        for requirement_id, patterns in CANONICAL_REQUIREMENT_PATTERNS.items()
        if any(f" {normalized_requirement_text(pattern)} " in normalized for pattern in patterns)
    )


def jd_relevant_credential_elevation_ids(
    credential_ids: Iterable[str],
    jd_requirement_ids: Iterable[str],
    relevance_map: Mapping[str, tuple[str, ...]] = CREDENTIAL_ELEVATION_RELEVANCE_REQUIREMENT_IDS,
) -> tuple[str, ...]:
    """Keep credentials whose relevance requirement ids intersect the JD's canonical requirement ids."""

    reqs = {str(r) for r in jd_requirement_ids}
    kept: list[str] = []
    for raw in credential_ids:
        cid = str(raw or "").strip()
        if not cid or cid in kept:
            continue
        gate = relevance_map.get(cid)
        if gate is None or reqs.intersection(gate):
            kept.append(cid)
    return tuple(kept)


__all__ = [
    "CANONICAL_REQUIREMENT_PATTERNS",
    "CREDENTIAL_ELEVATION_RELEVANCE_REQUIREMENT_IDS",
    "PARTNER_ONLY_REQUIREMENT_IDS",
    "canonical_requirement_ids",
    "jd_relevant_credential_elevation_ids",
    "normalized_requirement_text",
]
