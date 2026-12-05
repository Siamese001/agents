"""Canonical shared vocabulary SSOT between apps_rg prompt producers and X2 validators.

Enforces INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY: prompt assembly templates, voice-repair
prompts, and deterministic X2 gates MUST import executive abstraction nouns, seniority
prefixes, credential blocklists, word-count floors/caps, and action-verb / authority
lexicons from this single module so prompts never instruct the model to emit tokens
that downstream X2 validators reject.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Headline shared vocabulary (headline_pa, ExecutiveVoiceRepairAgent, headline_x2)
# ---------------------------------------------------------------------------

APPROVED_HEADLINE_VALUE_PROP_ANCHORS: tuple[str, ...] = (
    "Enterprise AI Transformation Leader",
    "Regulated Agentic AI Architect",
    "Production AI Platform Leader",
    "Enterprise AI & Risk Executive",
    "Agentic AI Systems Leader",
    "Enterprise AI Platform Leader",
    "AI Partner Ecosystem Leader",
    "Applied AI Platform Leader",
    "Cloud Data Platform Architect",
)

# Backward-compatible symbol alias pointing to capability-first value-proposition anchors.
APPROVED_HEADLINE_SENIORITY_PREFIXES: tuple[str, ...] = APPROVED_HEADLINE_VALUE_PROP_ANCHORS

# Reject unverified/inflated corporate job titles in Segment 1 (the headline expresses
# what the candidate brings to the table, never an unheld employer or target job title).
INFLATED_HEADLINE_JOB_TITLE_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:"
    r"svp\b|"
    r"senior\s+vice\s+president\b|"
    r"evp\b|"
    r"executive\s+vice\s+president\b|"
    r"vp\b|"
    r"vice\s+president\b|"
    r"chief\s+[a-z]+\s+officer\b|"
    r"(?:cto|cio|caio|cdo|ciso|ceo|coo|cfo)\b|"
    r"managing\s+director\b|"
    r"executive\s+director\b|"
    r"senior\s+partner\b|"
    r"partner\b|"
    r"principal\s+director\b|"
    r"head\s+of\b"
    r")",
    re.IGNORECASE,
)

_HEADLINE_SEGMENT1_NARROWING_LABELS: tuple[str, ...] = (
    "it strategy",
    "data modernization",
    "cloud transformation",
    "digital transformation",
    "innovation leadership",
    "technology strategy",
    "technology innovation",
    "it transformation",
    "it modernization",
    "ai lifecycle standardization",
    "lakehouse microservices",
    "annual contract value",
    "cloud and ai vendors",
    "data & analytics modernization",
    "technology strategy & innovation",
    "cloud & partner ecosystems",
)

_HEADLINE_SEGMENT1_BANNED_FILLERS_RE: re.Pattern[str] = re.compile(
    r"(?:\bvisionary\b|\bthought\s+leader\b|\binnovation\s+leadership\b|\bdigital\s+transformation\b|"
    r"\bstrategic\s+leader\b|\bai\s+evangelist\b|\btechnology\s+evangelist\b)",
    re.IGNORECASE,
)

_HEADLINE_SEGMENT1_DOMAIN_TOKENS: frozenset[str] = frozenset({
    "ai",
    "ml",
    "llm",
    "llmops",
    "agentic",
    "agent",
    "platform",
    "platforms",
    "architecture",
    "architect",
    "governance",
    "governed",
    "regulated",
    "regulatory",
    "enterprise",
    "cloud",
    "data",
    "risk",
    "systems",
    "infrastructure",
    "runtime",
    "analytics",
    "partner",
    "partners",
    "ecosystem",
    "ecosystems",
    "product",
    "productization",
    "commercialization",
    "transformation",
    "insurance",
    "financial",
    "applied",
    "production",
    "distributed",
    "delivery",
    "operating",
    "strategy",
    "advisory",
    "portfolio",
    "modernization",
})

_HEADLINE_SEGMENT1_POSTURE_TOKENS: frozenset[str] = frozenset({
    "leader",
    "leadership",
    "architect",
    "architecture",
    "executive",
    "builder",
    "strategist",
    "operator",
    "platforms",
    "platform",
    "systems",
    "governance",
    "transformation",
    "delivery",
    "commercialization",
    "ecosystems",
    "ecosystem",
    "infrastructure",
    "advisory",
    "advisor",
})


def validate_headline_value_prop_segment1(segment1: str) -> tuple[bool, str | None]:
    """Validate Segment 1 as a capability-first executive value proposition (zero inflated job titles)."""
    seg = (segment1 or "").strip()
    if not seg:
        return False, "first segment is empty"
    words = [w for w in seg.split() if w.strip()]
    if len(words) < 2 or len(words) > 5:
        return (
            False,
            f"first segment must be 2 to 5 words expressing executive capability/value proposition (got {len(words)} words: {seg!r})",
        )
    if re.search(r"[\d$%]", seg):
        return False, f"first segment must not contain digits or metrics (got {seg!r})"
    if INFLATED_HEADLINE_JOB_TITLE_RE.search(seg):
        return (
            False,
            f"first segment must lead with executive capabilities/value proposition, not an unverified/inflated corporate job title (got {seg!r})",
        )
    seg_low = seg.lower()
    scrubbed = seg_low.replace("cloud data modernization", "cloud data platforms")
    narrow_hits = [lbl for lbl in _HEADLINE_SEGMENT1_NARROWING_LABELS if lbl in scrubbed]
    if narrow_hits:
        return (
            False,
            f"first segment contains narrowing IT label(s) {narrow_hits} (got {seg!r})",
        )
    if _HEADLINE_SEGMENT1_BANNED_FILLERS_RE.search(seg):
        return False, f"first segment contains banned generic filler phrase (got {seg!r})"
    tokens = set(re.findall(r"[a-z]+", seg_low))
    if not (tokens & _HEADLINE_SEGMENT1_DOMAIN_TOKENS):
        return (
            False,
            f"first segment lacks a grounded capability/domain signal (got {seg!r})",
        )
    if not (tokens & _HEADLINE_SEGMENT1_POSTURE_TOKENS):
        return (
            False,
            f"first segment lacks an executive capability/leadership posture signal (got {seg!r})",
        )
    return True, None

HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS: tuple[str, ...] = (
    "Platforms",
    "Architecture",
    "Governance",
    "Systems",
    "Ecosystems",
    "Solutions",
    "Partnerships",
    "Alliances",
    "Delivery",
    "Orchestration",
    "Modernization",
    "Transformation",
    "Commercialization",
    "Regulated",
    "Enterprise",
)

HEADLINE_EXECUTIVE_ABSTRACTION_RE: re.Pattern[str] = re.compile(
    r"(?:\bplatforms?\b|\barchitecture\b|\barchitectures\b|\bgovernance\b|\bgoverned\b|"
    r"\bmodernization\b|\bmodernizations?\b|\btransformations?\b|\bvalue\s+creation\b|"
    r"\becosystems?\b|\bcommercialization\b|\bregulated\b|\bsystems?\b|"
    r"\badoption\b|\boperating\s+model\b|\bco-?sell\b|\bmotions?\b|"
    r"\bpartners?\b|\bpartnerships?\b|\balliances?\b|\benterprise\b|\bruntime\b|\binfrastructure\b|"
    r"\bproductization\b|\bcontrols?\b|\bcloud\s+data\b|\baccelerators?\b|\badvisory\b|"
    r"\bresilience\b|\breliability\b|\bdevsecops\b|\bdelivery\b|\bsolutions?\b|\benablement\b|"
    r"\broadmaps?\b|\bstrategy\b|\bstrategies\b|\borchestration\b|\bdeployments?\b)",
    re.IGNORECASE,
)

HEADLINE_FORBIDDEN_PLUMBING_LABELS: tuple[str, ...] = (
    "Three Lines Governance",
    "Client Adoption Systems",
    "SCADA Systems",
    "Telemetry AI Platform",
    "Portal Agentic Platform",
    "Compliance AI Governance",
)

HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS: tuple[str, ...] = (
    "Platforms",
    "Platform",
    "Architecture",
    "Runtime",
)

HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS: tuple[str, ...] = (
    "Governance",
    "Governed",
    "Regulated",
)

# ---------------------------------------------------------------------------
# Competencies shared vocabulary (competencies_pa, ExecutiveVoiceRepairAgent, competencies_x2)
# ---------------------------------------------------------------------------

COMPETENCIES_TERM_MIN_WORDS: int = 3
COMPETENCIES_TERM_MAX_WORDS: int = 7

COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS: tuple[str, ...] = (
    "fundamentals",
    "accreditation",
    "practitioner",
    "certified",
    "certificate",
    "certification",
)

_SKILL_ID_PREFIX_STRIPS: tuple[str, ...] = (
    "sr w12 ",
    "p2 gtm ",
    "p2 tech ",
)

_FORBIDDEN_CREDENTIAL_TOKEN_SET: frozenset[str] = frozenset(
    tok.lower() for tok in COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS
)

_NARRATIVE_EPISODE_SUFFIX_TOKENS: frozenset[str] = frozenset(
    {"engagement", "engagements"}
)


def sanitize_allocated_skill_concept_hint(skill_id: str) -> str:
    """Derive a clean capability concept hint from a graph skill_id with zero credential or episode-suffix leakage."""
    raw = str(skill_id or "").strip()
    if raw.lower().startswith("skill:"):
        raw = raw[6:]
    elif raw.lower().startswith("skill_"):
        raw = raw[6:]
    normalized = raw.replace(":", " ").replace("_", " ").strip()
    lowered = " ".join(normalized.split()).lower()
    for prefix in _SKILL_ID_PREFIX_STRIPS:
        if lowered.startswith(prefix):
            lowered = lowered[len(prefix) :].strip()
    kept_tokens = [
        tok
        for tok in lowered.split()
        if tok
        and tok not in _FORBIDDEN_CREDENTIAL_TOKEN_SET
        and tok not in _NARRATIVE_EPISODE_SUFFIX_TOKENS
    ]
    return " ".join(kept_tokens) if kept_tokens else "enterprise architecture"


# ---------------------------------------------------------------------------
# Experience bullet & narrative shared lexicons (bullet_quality_floor_x2, narrative_quality_x2)
# ---------------------------------------------------------------------------

EXPERIENCE_STRONG_ACTION_VERBS: frozenset[str] = frozenset({
    "architected", "architect", "engineered", "engineer", "operationalized", "operationalize",
    "directed", "direct", "structured", "converted", "convert", "deployed", "designed",
    "established", "establish", "founded", "found", "co-founded", "cofounded", "co-found",
    "led", "lead", "built", "build", "launched", "launch",
    "modernized", "modernize", "forged", "forge", "drove", "drive", "productized",
    "productize", "standardized", "standardize", "unified", "unify", "accelerated",
    "accelerate", "cut", "scaled", "scale", "transformed", "transform", "generated",
    "generate", "delivered", "deliver", "created", "create", "implemented", "implement",
    "developed", "develop", "oversaw", "oversee", "managed", "manage", "steered", "steer",
    "instituted", "institute", "commercialized", "commercialize", "pioneered", "pioneer",
    "defined", "define", "spearheaded", "spearhead", "owned", "own", "headed", "head",
    "championed", "champion", "governed", "govern",
    "embedded", "embed", "ran", "run", "set",
    "aligned", "align", "advised", "advise", "translated", "translate",
    "partnered", "partner", "served", "serve",
    "achieved", "achieve", "unlocked", "unlock", "secured", "secure",
    "captured", "capture", "realized", "realize", "expanded", "expand",
    "grew", "grow", "increased", "increase", "reduced", "reduce",
    "compressed", "compress", "sustained", "sustain", "orchestrated", "orchestrate",
    "anchored", "anchor", "strengthened", "strengthen",
    "eliminated", "eliminate", "enabled", "enable", "prevented", "prevent",
    "mitigated", "mitigate", "protected", "protect", "safeguarded", "safeguard",
    "enforced", "enforce", "remediated", "remediate", "hardened", "harden",
    "improved", "improve", "lowered", "lower", "de-risked", "derisked",
    "automated", "automate", "streamlined", "streamline", "consolidated", "consolidate",
    "resolved", "resolve", "closed", "close",
    "shortened", "shorten", "tightened", "tighten", "halved", "halve",
    "trimmed", "trim", "curtailed", "curtail", "shaped", "shape", "codified", "codify",
    "lifted", "lift", "raised", "raise", "boosted", "boost", "elevated", "elevate",
    "connected", "connect", "integrated", "integrate", "migrated", "migrate",
    "coordinated", "coordinate", "executed", "execute",
    "co-architected", "co-led", "co-developed",
    "re-architected", "rearchitected", "re-engineered", "reengineered",
    "re-platformed", "replatformed",
})

EXPERIENCE_WEAK_ACTION_VERBS: frozenset[str] = frozenset({
    "supported", "helped", "assisted", "worked on", "participated", "contributed",
    "involved in", "part of", "utilized",
})

NARRATIVE_WEAK_VERBS: frozenset[str] = frozenset({
    "supported", "helped", "assisted", "contributed", "participated",
    "worked", "involved", "utilized", "leveraged",
})

NARRATIVE_CONSULTING_PHRASES: frozenset[str] = frozenset({
    "drive strategic value", "ensure alignment", "leveraged best practices",
    "worked closely with", "partnered with stakeholders", "aligned with the business",
    "facilitating collaboration", "drove alignment", "drove strategic alignment",
    "enabling the business", "providing thought leadership", "thought leadership",
    "best practices",
})

NARRATIVE_STRONG_VERBS: frozenset[str] = frozenset({
    "owned", "drove", "scaled", "championed", "productized", "operationalized",
    "established", "founded", "co-founded", "cofounded", "anchored", "stewarded", "originated", "architected",
    "engineered", "directed", "structured", "converted", "deployed", "designed",
    "launched", "modernized", "forged", "built", "standardized", "unified",
    "accelerated", "transformed", "generated", "delivered", "implemented",
    "oversaw", "managed", "steered", "pioneered", "defined", "spearheaded",
    "led", "created", "advised", "guided",
})

NARRATIVE_AUTHORITY_SIGNALS: frozenset[str] = frozenset({
    "platform", "platforms", "enterprise", "enterprises", "mandate", "mandates",
    "roadmap", "roadmaps", "infrastructure", "organization", "organizations",
    "architecture", "architectures", "governance", "production", "regulated",
    "commercialization", "productization", "strategy", "operating", "model",
    "c-suite", "board", "executive", "portfolio", "portfolios", "diligence",
    "transformation", "transformations", "advisory", "systems", "programs", "leadership",
})

# ---------------------------------------------------------------------------
# Executive summary altitude & jargon SSOT (executive_summary_v2, altitude X2 gates)
# ---------------------------------------------------------------------------

EXECUTIVE_SUMMARY_IMPLEMENTATION_JARGON_TOKENS: tuple[str, ...] = (
    "kinesis",
    "s3",
    "opentelemetry",
    "validation mesh",
    "validation meshes",
    "gate conformance",
    "kafka",
    "kubernetes",
    "terraform",
    "docker",
    "airflow",
    "snowflake",
    "vector index",
    "chromadb",
    "sqlite",
    "json schema",
    "microservices",
    "api gateway",
)

EXECUTIVE_SUMMARY_TEMPLATE_COPY_BAIT_OPENERS: tuple[str, ...] = (
    "Enterprise AI and cloud platform executive who takes agentic systems and regulated workloads from prototype into production.",
    "Agentic AI engineering leader who unites platform architecture with embedded client delivery to scale production adoption.",
    "Enterprise AI executive aligning governed multi-agent platforms and business adoption across regulated financial organizations.",
    "Applied AI and cloud platform executive turning enterprise AI strategy into governed production capabilities across regulated lines.",
    "Technology and AI executive uniting platform architecture with regulated risk discipline to deliver measurable business impact.",
)

EXECUTIVE_SUMMARY_LEADERSHIP_SCALE_FACT_IDS: frozenset[str] = frozenset({
    "reb_slalom_engineering_practice_leadership",
    "reb_unify_platform_commercialization_leadership",
    "fact_slalom_001",
    "fact_slalom_006",
    "metric_slalom_consulting_engineering_footprint_scale",
    "metric_unify_team_scaled_8_to_28",
    "metric_unify_22m_ip_led_revenue",
})

EXECUTIVE_SUMMARY_CREDENTIAL_SURFACE_MARKERS: dict[str, tuple[str, ...]] = {
    "cert_fsa_001": (
        "fsa",
        "fellow of the society of actuaries",
        "society of actuaries",
    ),
    "edu_columbia_ms_001": (
        "columbia",
        "m.s. in biostatistics",
        "ms in biostatistics",
        "biostatistics",
    ),
    "cert_aws_sa_pro_001": (
        "aws solutions architect",
        "aws certified solutions architect",
        "solutions architect professional",
    ),
}

_EXEC_SUMMARY_LEADERSHIP_SCALE_RE: re.Pattern[str] = re.compile(
    r"(?:"
    r"\b\d+\+?\s+(?:software\s+engineers?|engineers?|data\s+leaders?|specialists?|person|people|architects?|technologists?|team\s+members?)\b|"
    r"\b(?:from\s+)?\d+\s+to\s+\d+\s+(?:specialists?|engineers?|leaders?|people|members?)?\b|"
    r"\b\d+\s+(?:enterprise\s+)?(?:ai\s+and\s+analytics\s+)?charters?\b|"
    r"\$\d+(?:\.\d+)?\s*m\+?\s+(?:in\s+)?(?:cumulative\s+|sow\s+|ip-led\s+|productized\s+|platform\s+|annual\s+)?(?:portfolio|sow|revenue|arr|p&l|value)\b|"
    r"\b(?:directing|directed|led|leading|scaled|scaling|built\s+and\s+led|stewarding|stewarded|oversaw|managed)\s+(?:a\s+|an\s+)?(?:\d+\+?[-\s]?(?:person|engineer|member|specialist)?\s+)?(?:engineering\s+organization|cloud\s+and\s+ai\s+practice|ai\s+practice|practice|organization|organizations|multi-charter|portfolio|global\s+teams?)\b|"
    r"\b(?:p&l\s+(?:ownership|stewardship|accountability|execution)|practice\s+leadership|engineering\s+organization\s+scale)\b"
    r")",
    re.IGNORECASE,
)

_COPY_GUARD_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "of", "in", "to", "for", "with", "from", "into",
    "who", "that", "on", "at", "by", "across", "as", "is", "are",
})


def find_executive_summary_implementation_jargon(text: str) -> list[str]:
    """Return deduplicated tool-level plumbing nouns found in executive summary prose."""
    low = str(text or "").lower()
    seen_canonical: list[str] = []
    for tok in EXECUTIVE_SUMMARY_IMPLEMENTATION_JARGON_TOKENS:
        if re.search(rf"\b{re.escape(tok)}\b", low):
            canon = "validation mesh" if tok == "validation meshes" else tok
            if canon not in seen_canonical:
                seen_canonical.append(canon)
    return seen_canonical


def evaluate_executive_summary_leadership_scope(
    text: str,
    claim_ledger: tuple[dict[str, object], ...] | list[dict[str, object]] | object = (),
) -> tuple[bool, str]:
    """Check whether executive summary surfaces verified executive leadership scale."""
    raw = str(text or "").strip()
    scale_match = _EXEC_SUMMARY_LEADERSHIP_SCALE_RE.search(raw)
    cited_ids: set[str] = set()
    if isinstance(claim_ledger, (list, tuple)):
        for row in claim_ledger:
            if isinstance(row, dict):
                for sid in row.get("source_fact_ids") or ():
                    if s := str(sid or "").strip():
                        cited_ids.add(s)
    bound_scale_ids = sorted(cited_ids & EXECUTIVE_SUMMARY_LEADERSHIP_SCALE_FACT_IDS)
    if scale_match:
        return True, f"scale_signal:{scale_match.group(0)}"
    if bound_scale_ids:
        return False, f"bound_scale_fact_not_surfaced:{bound_scale_ids}"
    return False, "missing_verified_leadership_scope_and_scale_proof"


def evaluate_executive_summary_credential_elevation(
    text: str,
    credential_elevation_ids: tuple[str, ...] | list[str] | None = None,
) -> tuple[bool, str]:
    """Verify at least one elevated credential surfaces when profile requests credential elevation."""
    ids = [str(c).strip() for c in (credential_elevation_ids or ()) if str(c).strip()]
    if not ids:
        return True, "no_elevated_credentials_required"
    low = str(text or "").lower()
    matched: list[str] = []
    for cid in ids:
        markers = EXECUTIVE_SUMMARY_CREDENTIAL_SURFACE_MARKERS.get(cid, ())
        for m in markers:
            if re.search(rf"\b{re.escape(m)}\b", low):
                matched.append(f"{cid}:{m}")
                break
    if matched:
        return True, f"elevated_credential_present:{matched[0]}"
    return False, f"missing_elevated_credential:expected_one_of_{ids}"


def evaluate_executive_summary_template_copy_guard(
    first_sentence: str,
    *,
    threshold: float = 0.60,
) -> tuple[bool, float, str]:
    """Reject S1 openers that copy a template or example opener (content-token Jaccard >= 0.60)."""
    s1_tokens = {
        w for w in re.findall(r"[a-z0-9]+", str(first_sentence or "").lower())
        if w and w not in _COPY_GUARD_STOPWORDS
    }
    if not s1_tokens:
        return True, 0.0, "empty_s1"
    worst_sim = 0.0
    worst_ref = ""
    for ref in EXECUTIVE_SUMMARY_TEMPLATE_COPY_BAIT_OPENERS:
        ref_tokens = {
            w for w in re.findall(r"[a-z0-9]+", ref.lower())
            if w and w not in _COPY_GUARD_STOPWORDS
        }
        union = s1_tokens | ref_tokens
        sim = (len(s1_tokens & ref_tokens) / len(union)) if union else 0.0
        if sim > worst_sim:
            worst_sim = sim
            worst_ref = ref[:64]
    if worst_sim >= threshold:
        return False, round(worst_sim, 4), f"template_copy_jaccard={worst_sim:.2f}>={threshold:.2f}:{worst_ref!r}"
    return True, round(worst_sim, 4), f"max_jaccard={worst_sim:.2f}"


def evaluate_executive_summary_altitude_x2_gates(
    *,
    resume_display_text: str,
    first_sentence: str,
    claim_ledger: object = (),
    credential_elevation_ids: tuple[str, ...] | list[str] | None = None,
) -> list[dict[str, object]]:
    """Return the 4 deterministic executive-altitude X2 gate dicts (leadership, jargon, credentials, copy-guard)."""
    def _g(gid: str, ok: bool, obs: object, thresh: str, reason: str | None = None) -> dict[str, object]:
        return {
            "gate_id": gid,
            "gate_type": "DETERMINISTIC_V2",
            "pass": bool(ok),
            "observed_value": obs,
            "threshold": thresh,
            "failure_reason": None if ok else (reason or f"{gid}_failed"),
            "evidence_ref": "l2_output.json",
        }

    scale_ok, scale_detail = evaluate_executive_summary_leadership_scope(resume_display_text, claim_ledger)
    jargon_hits = find_executive_summary_implementation_jargon(resume_display_text)
    jargon_ok = len(jargon_hits) <= 1
    cred_ok, cred_detail = evaluate_executive_summary_credential_elevation(resume_display_text, credential_elevation_ids)
    copy_ok, copy_sim, copy_detail = evaluate_executive_summary_template_copy_guard(first_sentence)
    return [
        _g(
            "x2_executive_summary_leadership_scope_present",
            scale_ok,
            scale_detail,
            "verified leadership-scale proof (headcount/charters/$M+ portfolio/practice scale)",
            None if scale_ok else f"{scale_detail}. Include verified executive leadership scope (e.g. 105 engineers / 33 charters / $25M+ portfolio or org scale).",
        ),
        _g(
            "x2_executive_summary_implementation_jargon_cap",
            jargon_ok,
            jargon_hits or "clean",
            "<= 1 tool-level implementation plumbing noun",
            None if jargon_ok else f"implementation_jargon_hits={jargon_hits} (count={len(jargon_hits)}>1). Elevate prose to executive strategy, governance, and business outcomes.",
        ),
        _g(
            "x2_executive_summary_credential_elevation",
            cred_ok,
            cred_detail,
            "surface >= 1 elevated credential when credential_elevation_ids is non-empty",
            None if cred_ok else f"{cred_detail}. Weave one verified elevated credential (e.g. Fellow of the Society of Actuaries (FSA)) naturally into S4.",
        ),
        _g(
            "x2_executive_summary_template_copy_guard",
            copy_ok,
            {"max_jaccard": copy_sim, "detail": copy_detail},
            "S1 template/example opener similarity < 0.60",
            None if copy_ok else f"{copy_detail}. Write an original role-family executive S1 opener rather than copying template prose.",
        ),
    ]


__all__ = [
    "APPROVED_HEADLINE_SENIORITY_PREFIXES",
    "APPROVED_HEADLINE_VALUE_PROP_ANCHORS",
    "COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS",
    "COMPETENCIES_TERM_MAX_WORDS",
    "COMPETENCIES_TERM_MIN_WORDS",
    "EXECUTIVE_SUMMARY_CREDENTIAL_SURFACE_MARKERS",
    "EXECUTIVE_SUMMARY_IMPLEMENTATION_JARGON_TOKENS",
    "EXECUTIVE_SUMMARY_LEADERSHIP_SCALE_FACT_IDS",
    "EXECUTIVE_SUMMARY_TEMPLATE_COPY_BAIT_OPENERS",
    "EXPERIENCE_STRONG_ACTION_VERBS",
    "EXPERIENCE_WEAK_ACTION_VERBS",
    "HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS",
    "HEADLINE_EXECUTIVE_ABSTRACTION_RE",
    "HEADLINE_FORBIDDEN_PLUMBING_LABELS",
    "HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS",
    "HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS",
    "INFLATED_HEADLINE_JOB_TITLE_RE",
    "NARRATIVE_AUTHORITY_SIGNALS",
    "NARRATIVE_CONSULTING_PHRASES",
    "NARRATIVE_STRONG_VERBS",
    "NARRATIVE_WEAK_VERBS",
    "evaluate_executive_summary_altitude_x2_gates",
    "evaluate_executive_summary_credential_elevation",
    "evaluate_executive_summary_leadership_scope",
    "evaluate_executive_summary_template_copy_guard",
    "find_executive_summary_implementation_jargon",
    "sanitize_allocated_skill_concept_hint",
    "validate_headline_value_prop_segment1",
]
