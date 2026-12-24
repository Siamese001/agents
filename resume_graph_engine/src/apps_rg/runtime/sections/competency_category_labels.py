"""Reader-facing Skills category headers that claim only what the category's own skills back.

A governed header names several capability areas ("Cloud Architecture, Streaming & DevSecOps"). Each
area is a facet with the words that back it; a facet appears in the header only when the graph
wording of a skill the category holds (its capability, allowed phrases, source snippets and
description, plus an operator-approved display name) carries one of those words. Every skill in the
category must also fit one of the facets left: by the pillar or domain the career ledger files it under
(``FACET_LEDGER_CLASSES``), else by its wording. A header whose facets are all unbacked, or that a
skill of the category does not fit, is dropped, so the category shows its governed taxonomy label instead.

Two categories never carry headers that say the same thing: the broader header stays and the other
category shows its taxonomy label (``drop_repeated_category_headers``).

One function decides every header: the Skills writer prompt states it per allocated bundle, the
post-generation label alignment sets it (``align_competency_category_display_labels``) and the judge
packet shows it (``competencies_x1d``). The writer's own wording never backs a header: a term the
writer phrased "streaming" does not make a streaming claim true.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Iterable, Mapping

_FacetTable = tuple[tuple[str, tuple[str, ...]], ...]

# A backing word matches a whole word of the skill wording (or its plural); a word ending in "*"
# matches any word starting with it ("productiz*" backs "productization").
_GOVERNANCE_WORDS = ("governance", "governed", "oversight", "human in the loop", "hitl", "escalation", "approval", "policy", "policies")
_COMPLIANCE_WORDS = (
    "compliance", "compliant", "regulator", "regulatory", "audit", "auditab*", "soc 2", "soc2", "gdpr", "ccpa", "finra",
    "basel", "bcbs", "solvency",
)
_CLOUD_WORDS = ("cloud", "aws", "azure", "microservice*", "kubernetes", "container*")
_STREAMING_WORDS = ("streaming", "stream processing", "kafka", "kinesis", "real time", "event driven")

# Every header the Skills producer writes, split into facets with the words that back each facet.
CATEGORY_HEADER_FACETS: Mapping[str, _FacetTable] = {
    "Governed Agentic AI Platform Architecture": (
        ("Governed Agentic AI Platform Architecture", ("agent*", "multi agent", "orchestrat*")),
    ),
    "AI Governance, Model Risk & Compliance": (
        ("AI Governance", _GOVERNANCE_WORDS),
        ("Model Risk", ("model risk", "explainab*")),
        ("Compliance", _COMPLIANCE_WORDS),
    ),
    "AI Governance, Enterprise Risk & Compliance": (
        ("AI Governance", _GOVERNANCE_WORDS),
        ("Enterprise Risk", ("enterprise risk", "risk")),
        ("Compliance", _COMPLIANCE_WORDS),
    ),
    "AI Evaluation, Observability & Production Reliability": (
        ("AI Evaluation", ("evaluat*", "judge", "benchmark", "rubric")),
        ("Observability", ("observab*", "trace", "tracing", "telemetry", "monitor*")),
        ("Production Reliability", ("reliab*", "resilien*", "fail closed", "retry", "retries", "rollback", "failover")),
    ),
    "Enterprise AI, Analytics & Knowledge Systems": (
        ("Enterprise AI", ("ai", "llm", "genai", "generative", "graphrag", "machine learning", "ml")),
        ("Analytics", ("analytic*", "predictive", "scoring", "credit", "fraud", "insight*")),
        ("Knowledge Systems", ("knowledge", "retrieval", "graphrag", "grounding", "context", "rag", "semantic", "search")),
    ),
    "Cloud Architecture, Streaming & High-Performance Compute": (
        ("Cloud Architecture", _CLOUD_WORDS),
        ("Streaming", _STREAMING_WORDS),
        ("High-Performance Compute", ("hpc", "high performance", "stochastic", "grid computing")),
    ),
    "Cloud Architecture, Streaming & DevSecOps": (
        ("Cloud Architecture", _CLOUD_WORDS),
        ("Streaming", _STREAMING_WORDS),
        ("DevSecOps", ("devsecops", "security scanning", "code scanning", "secure release*")),
    ),
    "Reusable AI Platforms & Workflow Automation": (
        ("Reusable AI Platforms", ("reusable", "reuse", "platform*")),
        ("Workflow Automation", ("workflow*", "automat*")),
    ),
    "Platform Productization & Commercialization": (
        ("Platform Productization", ("productiz*", "product*")),
        ("Commercialization", ("commercializ*", "revenue", "monetiz*", "go to market")),
    ),
    "Commercial AI Delivery & Business Impact": (
        ("Commercial AI Delivery", ("commercial", "deliver*", "productiz*")),
        ("Business Impact", ("revenue", "margin*", "roi", "value", "growth", "cost*", "impact")),
    ),
    "Executive AI & Engineering Leadership": (
        ("Executive AI", ("executive", "strategy", "strategic", "c suite", "c level", "operating model", "board", "svp", "cito")),
        ("Engineering Leadership", ("engineering", "organization*", "team*", "leader*")),
    ),
    "Actuarial, Quantitative & Risk Analytics": (
        ("Actuarial", ("actuar*", "fsa", "reserv*", "solvency", "liabilit*", "insurance")),
        (
            "Quantitative",
            (
                "quant*", "stochastic", "derivativ*", "hedg*", "greek*", "pricing", "option*", "convexity", "delta",
                "gamma", "vega", "theta", "rho",
            ),
        ),
        ("Risk Analytics", ("risk", "stress test*", "value at risk")),
    ),
}

# The ledger pillars and domains whose skills belong under a facet, whatever words the skill uses: "deterministic
# route selection" is filed under the agentic platforms pillar and never says "agent". A pillar that mixes areas
# (interoperability, insurer IT strategy) settles nothing and is not listed.
FACET_LEDGER_CLASSES: Mapping[str, frozenset[str]] = {
    "Governed Agentic AI Platform Architecture": frozenset({"pillar_agentic_ai_platforms", "pillar_agentic_runtime_governance"}),
    "AI Governance": frozenset({
        "pillar_regulatory_governance", "domain_hitl_escalation", "domain_agentic_human_override_escalation",
        "domain_security_governance_compliance", "domain_regulated_ai_controls",
    }),
    "Model Risk": frozenset({"pillar_risk_management"}),
    "Enterprise Risk": frozenset({"pillar_enterprise_risk_controls", "pillar_risk_management", "pillar_capital_modeling"}),
    "Compliance": frozenset({"pillar_regulatory_governance", "domain_security_governance_compliance"}),
    "AI Evaluation": frozenset({"domain_runtime_gates_exit", "domain_agentic_runtime_gate_verdicts", "domain_learning_calibration"}),
    "Observability": frozenset({
        "domain_replay_observability_audit", "domain_agentic_replay_audit_manifests", "domain_agentic_runtime_proof_lineage",
    }),
    "Production Reliability": frozenset({"domain_healing_retry_resilience"}),
    "Enterprise AI": frozenset({"pillar_agentic_ai_platforms", "pillar_banking_platform_responsible_ai"}),
    "Knowledge Systems": frozenset({
        "domain_context_engineering_grounding", "domain_graph_retrieval_evidence", "domain_agentic_context_graph_grounding",
    }),
    "Cloud Architecture": frozenset({"pillar_cloud_data_aws"}),
    "High-Performance Compute": frozenset({"pillar_trading_hpc"}),
    "Reusable AI Platforms": frozenset({"domain_productization_enterprise_adoption"}),
    "Platform Productization": frozenset({"domain_productization_enterprise_adoption"}),
    "Commercialization": frozenset({"pillar_revenue_commercialization"}),
    "Business Impact": frozenset({"pillar_revenue_commercialization", "pillar_revenue_operations", "pillar_strategic_finance_saas"}),
    "Engineering Leadership": frozenset({"pillar_executive_leadership"}),
    "Actuarial": frozenset({"pillar_actuarial_foundation", "pillar_embedded_options_insurance"}),
    "Quantitative": frozenset({"pillar_derivatives_structured", "pillar_greeks_hedging", "pillar_trading_hpc"}),
    "Risk Analytics": frozenset({"pillar_capital_modeling", "pillar_enterprise_risk_controls", "pillar_risk_management"}),
}


def _normalize(text: str) -> str:
    return " " + " ".join(re.sub(r"[^a-z0-9*]+", " ", str(text or "").lower().replace("*", " ")).split()) + " "


def _word_backs(word: str, normalized_text: str) -> bool:
    """Whether ``word`` (a whole word or plural, or a ``*`` prefix) occurs in the normalized text."""
    prefix = word.endswith("*")
    w = " ".join(re.sub(r"[^a-z0-9]+", " ", word.lower()).split())
    if not w:
        return False
    if prefix:
        return f" {w}" in normalized_text
    return any(f" {w}{suffix} " in normalized_text for suffix in ("", "s", "es"))


def join_header_facets(facets: Iterable[str]) -> str:
    parts = [f for f in facets if f]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " & " + parts[-1]


def backed_category_header(header: str, backing_text: str) -> str:
    """The header with only the facets ``backing_text`` backs ("" when none is backed).

    A header outside ``CATEGORY_HEADER_FACETS`` is not one the producer writes and is returned as is.
    """
    facets = CATEGORY_HEADER_FACETS.get(str(header or "").strip())
    if facets is None:
        return str(header or "").strip()
    text = _normalize(backing_text)
    return join_header_facets(name for name, words in facets if any(_word_backs(w, text) for w in words))


@lru_cache(maxsize=1)
def _graph_wording_by_skill_id() -> dict[str, str]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
    from apps_rg.fact_inventory.skills_graph.graph_builder import confirmed_skills_display_name

    out: dict[str, str] = {}
    for row in load_augmented_skills_graph().get("skill_rows") or ():
        if not isinstance(row, dict) or not str(row.get("skill_id") or "").strip():
            continue
        parts = [confirmed_skills_display_name(row), str(row.get("capability") or "")]
        for key in ("allowed_phrases", "source_snippets"):
            parts.extend(str(v) for v in row.get(key) or () if str(v).strip())
        parts.append(str(row.get("description") or ""))
        out[str(row["skill_id"]).strip()] = " | ".join(p for p in parts if p.strip())
    return out


def skill_graph_wording(skill_id: Any) -> str:
    """The skill's own graph wording, the only text that backs a Skills header ("" when unknown)."""
    return _graph_wording_by_skill_id().get(str(skill_id or "").strip(), "")


@lru_cache(maxsize=1)
def _ledger_classes_by_skill_id() -> dict[str, frozenset[str]]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    return {
        str(row.get("skill_id") or "").strip(): frozenset(str(row.get(key) or "") for key in ("pillar", "domain_id")) - {""}
        for row in load_augmented_skills_graph().get("skill_rows") or ()
        if isinstance(row, dict)
    }


def _term_cited_ids(term: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for key in ("source_skill_ids", "graph_skill_node_ids", "source_fact_ids"):
        ids.extend(str(v) for v in term.get(key) or () if str(v).strip())
    if str(term.get("source_fact_id") or "").strip():
        ids.append(str(term["source_fact_id"]))
    return list(dict.fromkeys(ids))


def category_backing_text(category: Mapping[str, Any]) -> str:
    """Graph wording of every skill a category's terms cite (by skill id or cited id).

    A term citing no skill the graph knows (an unallocated legacy term) is backed by its own text, the
    only source it carries.
    """
    parts: list[str] = []
    for term in category.get("terms") or ():
        if not isinstance(term, Mapping):
            continue
        wordings = [w for w in (skill_graph_wording(sid) for sid in _term_cited_ids(term)) if w]
        if wordings:
            parts.extend(wordings)
        else:
            parts.append(str(term.get("text") or term.get("term") or ""))
    return " | ".join(parts)


def header_covers_every_row(header: str, rows: Iterable[Iterable[Any]]) -> bool:
    """Whether each row fits at least one area the header names (always, for a header the producer never writes).

    A row is the skill ids it cites. It fits an area when the ledger files a skill of it under that area, or when
    its graph wording backs the area. "Cloud Architecture" stood over data catalogs and governance standards:
    another row of the category backed it, and both judges failed the category for mixing scopes. A row whose
    skills the graph does not know settles nothing.
    """
    areas = [
        (FACET_LEDGER_CLASSES.get(name, frozenset()), words)
        for facets in CATEGORY_HEADER_FACETS.values()
        if join_header_facets(kept := [name for name, _words in facets if name in header]) == header and kept
        for name, words in facets
        if name in kept
    ]
    if not areas:
        return True

    def fits(skill_ids: list[str]) -> bool:
        wording = _normalize(" | ".join(filter(None, map(skill_graph_wording, skill_ids))))
        filed = frozenset().union(*(_ledger_classes_by_skill_id().get(sid, frozenset()) for sid in skill_ids))
        return not (wording.strip() or filed) or any(
            filed & classes or any(_word_backs(word, wording) for word in words) for classes, words in areas
        )

    return all(fits([str(sid).strip() for sid in row]) for row in rows)


def units_backing_text(units: Iterable[Mapping[str, Any]]) -> str:
    """Graph wording of the skills a category's allocated units carry."""
    return " | ".join(skill_graph_wording(u.get("skill_id")) for u in units if isinstance(u, Mapping))


def apply_backed_category_header(category: dict[str, Any]) -> None:
    """Keep only the backed facets of the category's ``resume_display_label``.

    It is dropped, so the category shows its broader taxonomy label, when no facet is backed or when a skill
    the plan allocated to the category fits none of the facets left.
    """
    header = str(category.get("resume_display_label") or "").strip()
    if not header:
        return
    backed = backed_category_header(header, category_backing_text(category))
    terms = [t for t in category.get("terms") or () if isinstance(t, Mapping)]
    rows = (
        [list(t.get("source_skill_ids") or ()) for t in terms]
        if terms and all(str(t.get("allocation_claim_unit_id") or "").strip() for t in terms)
        else []
    )
    if backed and header_covers_every_row(backed, rows):
        category["resume_display_label"] = backed
    else:
        category.pop("resume_display_label", None)


def printed_category_heading(category: Mapping[str, Any]) -> str:
    """The heading a reader sees above the category's terms."""
    return str(category.get("resume_display_label") or category.get("category_label") or "").strip()


def drop_repeated_category_headers(categories: Iterable[Any]) -> None:
    """Drop a ``resume_display_label`` that says what another category's header already says.

    The header with the most words is kept (ties by bundle id), so the outcome does not depend on the order
    of the categories and the prompt states the header the section gets.
    """
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import competency_echo_words, competency_phrase_echoes

    headed = [c for c in categories if isinstance(c, dict) and str(c.get("resume_display_label") or "").strip()]
    headed.sort(
        key=lambda c: (
            -len(competency_echo_words(str(c["resume_display_label"]))),
            str(c.get("competency_bundle_id") or ""),
        )
    )
    kept: list[str] = []
    for category in headed:
        header = str(category["resume_display_label"])
        if any(
            competency_phrase_echoes(header, other, min_shared=2) or competency_phrase_echoes(other, header, min_shared=2)
            for other in kept
        ):
            category.pop("resume_display_label", None)
        else:
            kept.append(header)


__all__ = [
    "CATEGORY_HEADER_FACETS",
    "FACET_LEDGER_CLASSES",
    "apply_backed_category_header",
    "backed_category_header",
    "category_backing_text",
    "header_covers_every_row",
    "drop_repeated_category_headers",
    "join_header_facets",
    "printed_category_heading",
    "skill_graph_wording",
    "units_backing_text",
]
