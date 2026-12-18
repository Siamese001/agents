"""Executive-grade competencies rigor checks (deterministic, apps_rg)."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from apps_rg.runtime.sections.competencies_certification_contract import (
    check_competencies_no_reserved_certification_category,
    is_credential_competency_term,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCIES_CATEGORY_COUNT_MAX,
    COMPETENCIES_CATEGORY_COUNT_MIN,
    COMPETENCIES_TERMS_PER_CATEGORY_MAX,
    COMPETENCIES_TERMS_PER_CATEGORY_MIN,
    COMPETENCY_MAX_CONTENT_WORD_REPEAT,
    COMPETENCY_REPETITION_STOPWORDS,
)
from apps_rg.runtime.sections.competencies_term_phrase import term_phrase

# The Skills shape numbers live in prompt_validator_vocab_ssot (one rule for producer, prompt, checks).
MIN_CATEGORY_COUNT = COMPETENCIES_CATEGORY_COUNT_MIN
MAX_CATEGORY_COUNT = COMPETENCIES_CATEGORY_COUNT_MAX
CSUITE_CAPABILITY_CATEGORY_LABELS: tuple[str, ...] = (
    "Governed Agentic AI & Decision Intelligence",
    "Model Risk & Fail-Closed Governance",
    "Bi-Temporal Knowledge Graph & Hybrid Grounding",
    "Distributed Systems & Single-Door Write Custody",
    "Platform Commercialization & Unit Economics",
    "Regulated Enterprise & Hyperscaler Ecosystems",
)
# HBS/SVP alignment (2026-06): emit only the highest-signal executive categories.
# The graph pool may consider 8 candidates, but final display is an adaptive 6-8 band
# selected by JD/briefing emphasis and graph-backed selector score.
CANDIDATE_CATEGORY_COUNT = 8
# Floor raised 2->3 (plan apps-rg-aig-remaining-lanes-closeout-d4e1f7 W2): the generic-category
# graph-terms gate (GENERIC_CATEGORY_MIN_GRAPH_TERMS=3) requires >=3 graph-backed terms per generic
# category, but a floor of 2 let the prompt request "2-6 terms", so the model emitted exactly 2
# (both graph-backed) and failed x2_competencies_generic_category_blocked_without_graph. Aligning the
# floor to 3 makes the prompt request 3-6 terms; this TIGHTENS the gate, never weakens it.
MIN_ITEMS_PER_CATEGORY = COMPETENCIES_TERMS_PER_CATEGORY_MIN
MAX_ITEMS_PER_CATEGORY = COMPETENCIES_TERMS_PER_CATEGORY_MAX


def allocated_competency_term_counts(allocation_assignments: Iterable[Any] | None) -> dict[str, int]:
    """Terms the whole-resume allocation planned per competency bundle (empty when none is bound).

    The allocated-only Skills section shows exactly these units (x2_competencies_all_terms_allocated).
    """
    counts: dict[str, int] = {}
    for row in allocation_assignments or ():
        if not isinstance(row, Mapping) or str(row.get("section_id") or "competencies") != "competencies":
            continue
        bundle_id = str(row.get("competency_bundle_id") or "").strip()
        if bundle_id:
            counts[bundle_id] = counts.get(bundle_id, 0) + 1
    return counts


def competency_category_min_items(category: Any, allocated_term_counts: Mapping[str, int] | None = None) -> int:
    """The term floor of one Skills category.

    MIN_ITEMS_PER_CATEGORY, unless the allocation planned fewer terms for the category's bundle: the
    executive seniority layout shrinks a category to its executive skills plus one hands-on term
    (competency_term_slots.COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE), and the section must then show
    exactly those terms. A category the allocation did not plan keeps the fixed floor.
    """
    bundle_id = str(category.get("competency_bundle_id") or "").strip() if isinstance(category, Mapping) else ""
    planned = (allocated_term_counts or {}).get(bundle_id) if bundle_id else None
    if planned is None:
        return MIN_ITEMS_PER_CATEGORY
    return max(1, min(MIN_ITEMS_PER_CATEGORY, int(planned)))

# Executive / platform narrative alignment (targeting coherence — not JD-as-proof).
ROLE_ALIGNMENT_TERMS: frozenset[str] = frozenset(
    {
        "agentic",
        "platform",
        "orchestration",
        "governance",
        "runtime",
        "retrieval",
        "graphrag",
        "microservices",
        "lakehouse",
        "databricks",
        "evaluation",
        "telemetry",
        "roadmap",
        "commercialization",
        "enterprise",
        "regulatory",
        "basel",
        "ccar",
        "derivatives",
        "hedging",
        "ml",
        "engineering",
        "architecture",
        "infrastructure",
        "cloud",
        "aws",
        "api",
        "vector",
        "policy",
        "sandbox",
        "deterministic",
        "innovation",
        "strategy",
        "leadership",
        "scale",
    }
)

GENERIC_SKILL_WORDS: frozenset[str] = frozenset(
    {
        "team",
        "scaling",
        "data",
        "sales",
        "accounts",
        "revenue",
        "budget",
        "synergy",
        "pipeline",
        "analytics",
        "adoption",
        "optimization",
        "modeling",
        "reporting",
        "delivery",
        "execution",
        "decision",
        "making",
        "enterprise",
        "operations",
        "margin",
        "expansion",
        "gross",
        "margins",
    }
)

CAPABILITY_CONTEXT_WORDS: frozenset[str] = frozenset(
    {
        "engineering",
        "platform",
        "architecture",
        "orchestration",
        "governance",
        "runtime",
        "organization",
        "commercialization",
        "scale-out",
        "scaleout",
        "roadmap",
        "operating",
        "model",
        "system",
        "infrastructure",
        "framework",
        "controls",
        "lifecycle",
        "reliability",
        "evaluation",
        "leadership",
        "delivery",
        "governance",
        "method",
        "discipline",
        "practice",
        "strategy",
        "ip",
        "services",
        "alliance",
        "adoption",
    }
)

_METRIC_VALUE_TERM_RE = re.compile(
    r"(?:\bteam\s+scaling\b|"
    r"\bmargin\s+expansion\b|"
    r"\boperating\s+margin\b|"
    r"\brevenue\s+growth\b|"
    r"\bexpanding\s+gross\s+margins\b|"
    r"\bsynergy\s+modeling\b|"
    r"\bpipeline\s+analytics\b|"
    r"(?<!\w)\d+\s*%(?!\w)|"
    r"\$\s*\d+|"
    r"\b\d+(?:\.\d+)?\s*(?:m|mm|b|bn|k)\b|"
    # Counts are role details owned by a role section, not skills: a growth range
    # ("from 8 to 28") or a head count ("105 engineers") restates a bullet's figure.
    r"\bfrom\s+\d[\d,]*\+?\s+to\s+\d[\d,]*\+?(?!\w)|"
    r"(?<![\w.-])\d[\d,]*\+?\s+(?:software\s+|data\s+|ai\s+)?(?:engineers|people|employees|staff|"
    r"reports|direct\s+reports|leaders|members|consultants|practitioners|clients|customers|countries|markets)\b|"
    r"\bgross\s+margins\b)",
    re.IGNORECASE,
)
_METRICS_ONLY_RE = _METRIC_VALUE_TERM_RE

_MUNDANE_VISIBLE_COMPETENCY_PHRASES: frozenset[str] = frozenset(
    {
        "audit-grade observability",
        "cloud architecture",
        "cloud partner ecosystem gtm",
        "delivery governance",
        "enterprise adoption",
        "hyperscaler alliance co-sell",
        "hyperscaler co-sell",
        "joint revenue execution",
        "joint solution development",
        "partner enablement",
        "regulated reference architecture",
        "stakeholder alignment",
    }
)

_SVP_AGENTIC_MECHANISM_TOKENS: frozenset[str] = frozenset(
    {
        "accelerators", "actuarial", "agent", "agentic", "ai", "airgap", "api", "assessment",
        "assessments", "applied", "architecture", "assembly", "audit-grade", "bcbs",
        "bi-temporal", "bitemporal", "bounded", "cataloging", "ccar", "cloud-native",
        "co-sellable", "commercialization", "context", "control", "controls", "cutover",
        "databricks", "decision", "dense-sparse", "dependency", "deterministic", "enablement",
        "engineering", "evaluation", "evaluation-ready", "event-driven", "execution",
        "fail-closed", "failover", "fsa", "graphrag", "governance", "governed", "guardrails",
        "hybrid", "hyperscaler", "lakehouse", "lineage", "llm", "m&a", "metadata",
        "microservices", "migration", "ml", "mlops", "modernization", "modeling", "mapping", "multi-agent",
        "multimodal", "operating", "orchestration", "p&c", "planning", "policy", "policy-bound",
        "predictive", "productization", "prompt", "rbac", "relationship-aware", "reliability", "retrieval",
        "reusable", "routing", "runtime", "sandboxed", "scale-out", "schema", "search",
        "shared-responsibility", "soc", "technology", "telemetry", "three-lines-of-defense",
        "validation", "workflow", "workflows",
    }
)

_SVP_EXECUTION_CONTEXT_TOKENS: frozenset[str] = frozenset(
    {
        "adoption", "alliance", "agents", "application", "architecture", "architectures",
        "assurance", "aws", "banking", "behavior", "bi", "buyers", "cadence", "cadences",
        "cloud", "compliance", "context", "copilot", "data", "design", "ecosystems",
        "engineering", "enterprise", "execution", "executive", "executive-aligned",
        "factory", "gate", "global", "guardrails", "intelligence", "insurance", "insurers",
        "integration", "guidewire", "underwriting", "claims", "billing", "brokerage",
        "carrier", "credit", "solvency", "leadership", "lifecycle", "motions", "observability", "operations", "orchestration",
        "organization", "oversight", "partners", "paths", "planes", "pipelines", "platform", "platforms",
        "policy", "portfolio", "practice", "production", "prototype", "provider", "pursuits", "ranking",
        "reference", "regulated", "release", "reserving", "risk", "roi", "scale", "scale-out",
        "sdlc", "solution", "strategy", "systems", "telemetry", "trails", "validation",
        "workflows", "workflow",
    }
)


def _flatten_phrases(competencies: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(category_label, phrase) pairs."""
    out: list[tuple[str, str]] = []
    for cat in competencies:
        if not isinstance(cat, dict):
            continue
        label = str(cat.get("category_label") or "").strip()
        for raw in cat.get("terms") or []:
            ph = term_phrase(raw) if isinstance(raw, dict) else str(raw or "").strip()
            if ph:
                out.append((label, ph))
    return out


def check_competencies_category_count(competencies: list[dict[str, Any]]) -> tuple[bool, str | None]:
    n = len(competencies) if isinstance(competencies, list) else 0
    if MIN_CATEGORY_COUNT <= n <= MAX_CATEGORY_COUNT:
        return True, None
    return False, f"category_count={n} required={MIN_CATEGORY_COUNT}-{MAX_CATEGORY_COUNT}"


def check_competencies_min_items_per_category(
    competencies: list[dict[str, Any]],
    *,
    allocated_term_counts: Mapping[str, int] | None = None,
) -> tuple[bool, str | None]:
    """Each category holds its term floor (``competency_category_min_items``) to MAX_ITEMS_PER_CATEGORY."""
    if not isinstance(competencies, list):
        return False, "competencies_not_list"
    for i, cat in enumerate(competencies):
        if not isinstance(cat, dict):
            return False, f"category_{i}_not_object"
        terms = cat.get("terms")
        count = 0
        if isinstance(terms, list):
            for t in terms:
                ph = term_phrase(t) if isinstance(t, dict) else str(t or "").strip()
                if ph:
                    count += 1
        floor = competency_category_min_items(cat, allocated_term_counts)
        if count < floor or count > MAX_ITEMS_PER_CATEGORY:
            label = str(cat.get("category_label") or "?")
            return (
                False,
                f"idx={i} label={label!r} term_count={count} required={floor}-{MAX_ITEMS_PER_CATEGORY}",
            )
    return True, None


def check_competencies_no_credential_relisting(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    return check_competencies_no_reserved_certification_category(competencies)


def _is_low_rigor_two_word_phrase(phrase: str) -> bool:
    words = [w.lower() for w in re.findall(r"[a-z][a-z0-9+/-]*", phrase.strip())]
    if len(words) != 2:
        return False
    if all(w in GENERIC_SKILL_WORDS for w in words):
        return True
    return False


def check_competencies_no_low_rigor_two_word_items(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    for label, ph in _flatten_phrases(competencies):
        if _is_low_rigor_two_word_phrase(ph):
            return False, f"low_rigor_two_word label={label!r} phrase={ph!r}"
    return True, None


def check_competencies_role_alignment_terms(
    competencies: list[dict[str, Any]],
    *,
    min_distinct_hits: int = 6,
) -> tuple[bool, str | None]:
    blob = " ".join(ph.lower() for _, ph in _flatten_phrases(competencies))
    hits = {t for t in ROLE_ALIGNMENT_TERMS if t in blob}
    if len(hits) >= min_distinct_hits:
        return True, None
    return False, f"role_alignment_hits={len(hits)} required>={min_distinct_hits} sample={sorted(hits)[:8]}"


def check_competencies_no_metrics_as_skills_without_capability_context(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    for label, ph in _flatten_phrases(competencies):
        if not _METRIC_VALUE_TERM_RE.search(ph):
            continue
        if is_credential_competency_term(ph):
            continue
        return False, f"metric_value_as_competency label={label!r} phrase={ph!r}"
    return True, None


def _tokenize_phrase(phrase: str) -> list[str]:
    return re.findall(r"[a-z][a-z0-9+/-]*", phrase.strip().lower())


def check_competencies_no_all_generic_skill_phrase(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    """Reject terms where every token is a banned generic skill scrap word."""
    for label, ph in _flatten_phrases(competencies):
        tokens = _tokenize_phrase(ph)
        if len(tokens) < 2:
            continue
        if tokens and all(t in GENERIC_SKILL_WORDS for t in tokens):
            return False, f"all_generic_tokens label={label!r} phrase={ph!r}"
    return True, None


def check_competencies_approved_category_labels(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    from apps_rg.runtime.sections.competencies_v3_contract import (
        approved_category_labels,
        resolve_approved_category_label,
    )

    approved = approved_category_labels()
    for cat in competencies:
        if not isinstance(cat, dict):
            continue
        raw = str(cat.get("category_label") or "").strip()
        resolved = resolve_approved_category_label(raw)
        if not resolved or resolved not in approved:
            return False, f"unapproved_category_label={raw!r}"
    return True, None


def check_competencies_term_support_ids_present(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    for cat in competencies:
        if not isinstance(cat, dict):
            continue
        for raw in cat.get("terms") or []:
            if not isinstance(raw, dict):
                continue
            phrase = term_phrase(raw)
            if not phrase:
                continue
            sids = [str(x) for x in (raw.get("source_fact_ids") or []) if str(x).strip()]
            skills = [str(x) for x in (raw.get("source_skill_ids") or []) if str(x).strip()]
            if not sids and not skills:
                return False, f"missing_support_ids phrase={phrase!r}"
    return True, None


def check_competencies_no_metric_ids_in_source_fact_ids(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    for cat in competencies:
        if not isinstance(cat, dict):
            continue
        label = str(cat.get("category_label") or "").strip()
        for raw in cat.get("source_fact_ids") or []:
            fid = str(raw).strip()
            if fid.startswith("metric_"):
                return False, f"metric_id_in_category_source_fact_ids label={label!r} id={fid!r}"
        for term in cat.get("terms") or []:
            if not isinstance(term, dict):
                continue
            phrase = term_phrase(term)
            raw_ids = list(term.get("source_fact_ids") or [])
            if term.get("source_fact_id") is not None:
                raw_ids.append(term.get("source_fact_id"))
            for raw in raw_ids:
                fid = str(raw).strip()
                if fid.startswith("metric_"):
                    return False, f"metric_id_in_term_source_fact_ids label={label!r} phrase={phrase!r} id={fid!r}"
    return True, None


def check_competencies_visible_terms_svp_agentic_richness(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    """Visible graph-surface terms must be specific, believable SVP/agentic capability phrases."""
    if not isinstance(competencies, list):
        return True, None
    visible = [cat for cat in competencies if isinstance(cat, dict) and cat.get("visible_graph_surface") is True]
    if not visible:
        return True, None
    for cat in visible:
        label = str(cat.get("resume_display_label") or cat.get("category_label") or "").strip()
        for raw in cat.get("terms") or []:
            phrase = term_phrase(raw) if isinstance(raw, dict) else str(raw or "").strip()
            if not phrase:
                continue
            normalized = re.sub(r"\s+", " ", phrase.strip().lower())
            if normalized in _MUNDANE_VISIBLE_COMPETENCY_PHRASES:
                return False, f"mundane_visible_competency label={label!r} phrase={phrase!r}"
            min_wc = 3 if (cat.get("executive_cluster_surface") is True or len(visible) == 6) else 5
            if len(phrase.split()) < min_wc:
                return False, f"visible_competency_too_short_for_svp_signal label={label!r} phrase={phrase!r}"
            tokens = set(_tokenize_phrase(phrase))
            mechanism_hits = sorted(tokens & _SVP_AGENTIC_MECHANISM_TOKENS)
            context_hits = sorted(tokens & _SVP_EXECUTION_CONTEXT_TOKENS)
            if not mechanism_hits:
                return False, f"visible_competency_missing_agentic_mechanism label={label!r} phrase={phrase!r}"
            if not context_hits:
                return False, f"visible_competency_missing_svp_execution_context label={label!r} phrase={phrase!r}"
    return True, None


def check_competencies_no_fragment_or_one_word_terms(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    from apps_rg.runtime.sections.competencies_capability_projection import is_raw_fragment_term

    for label, ph in _flatten_phrases(competencies):
        wc = len(ph.split())
        if wc < 2 and not re.match(r"^[A-Z0-9]{2,}$", ph.strip()):
            return False, f"one_word_or_bare label={label!r} phrase={ph!r}"
        if is_raw_fragment_term(ph):
            return False, f"raw_fragment label={label!r} phrase={ph!r}"
    return True, None


def competency_content_words(phrase: str) -> list[str]:
    """The words of one Skills term that the repetition limit governs.

    Function words (COMPETENCY_REPETITION_STOPWORDS), generic skill scraps and tokens under four
    letters never count. The X2 gate, the repair prompts that cite it, and the deterministic
    term reducer all read words through this one function.
    """
    return [
        w
        for w in _tokenize_phrase(phrase)
        if w not in GENERIC_SKILL_WORDS and w not in COMPETENCY_REPETITION_STOPWORDS and len(w) >= 4
    ]


def competency_content_word_counts(competencies: list[dict[str, Any]]) -> dict[str, int]:
    """Counts of the governed words across the whole grid, in first-seen order."""
    freq: dict[str, int] = {}
    for _, ph in _flatten_phrases(competencies):
        for w in competency_content_words(ph):
            freq[w] = freq.get(w, 0) + 1
    return freq


def competency_overloaded_words(
    competencies: list[dict[str, Any]],
    *,
    max_token_repeat: int = COMPETENCY_MAX_CONTENT_WORD_REPEAT,
) -> list[tuple[str, int]]:
    """Content words over the repetition limit, most repeated first (what a repair must cut)."""
    freq = competency_content_word_counts(competencies)
    return sorted(
        ((w, n) for w, n in freq.items() if n > max_token_repeat),
        key=lambda kv: (-kv[1], kv[0]),
    )


def check_competencies_keyword_repetition_limit(
    competencies: list[dict[str, Any]],
    *,
    max_token_repeat: int = COMPETENCY_MAX_CONTENT_WORD_REPEAT,
) -> tuple[bool, str | None]:
    """Stricter than legacy x2_no_keyword_stuffing (was <=5); counts content words only."""
    freq = competency_content_word_counts(competencies)
    if not freq:
        return True, None
    worst = max(freq.items(), key=lambda kv: kv[1])
    if worst[1] > max_token_repeat:
        return False, f"token={worst[0]!r} repeat={worst[1]} max={max_token_repeat}"
    return True, None


__all__ = [
    "CANDIDATE_CATEGORY_COUNT",
    "CSUITE_CAPABILITY_CATEGORY_LABELS",
    "MAX_CATEGORY_COUNT",
    "MAX_ITEMS_PER_CATEGORY",
    "MIN_CATEGORY_COUNT",
    "MIN_ITEMS_PER_CATEGORY",
    "ROLE_ALIGNMENT_TERMS",
    "allocated_competency_term_counts",
    "check_competencies_approved_category_labels",
    "check_competencies_category_count",
    "check_competencies_min_items_per_category",
    "check_competencies_no_credential_relisting",
    "check_competencies_no_fragment_or_one_word_terms",
    "check_competencies_no_low_rigor_two_word_items",
    "check_competencies_no_metrics_as_skills_without_capability_context",
    "check_competencies_no_metric_ids_in_source_fact_ids",
    "check_competencies_no_all_generic_skill_phrase",
    "check_competencies_visible_terms_svp_agentic_richness",
    "check_competencies_keyword_repetition_limit",
    "competency_category_min_items",
    "competency_content_word_counts",
    "competency_content_words",
    "competency_overloaded_words",
    "check_competencies_role_alignment_terms",
    "check_competencies_term_support_ids_present",
]
