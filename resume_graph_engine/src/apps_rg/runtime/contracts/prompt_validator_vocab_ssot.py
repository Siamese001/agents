"""Canonical shared vocabulary SSOT between apps_rg prompt producers and X2 validators.

Enforces INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY: prompt assembly templates, voice-repair
prompts, and deterministic X2 gates MUST import executive abstraction nouns, seniority
prefixes, credential blocklists, word-count floors/caps, and action-verb / authority
lexicons from this single module so prompts never instruct the model to emit tokens
that downstream X2 validators reject.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, NamedTuple, Sequence

from infrastructure.types.metric_lexical_primitives import COMMON_LEXICAL_STOPWORDS as _COMMON_LEXICAL_STOPWORDS
from apps_rg.runtime.contracts.stopword_vocab_ssot import COPY_GUARD_STOPWORDS, ENGLISH_STOPWORDS, JUDGE_SPAN_FUNCTION_WORDS

# ---------------------------------------------------------------------------
# Headline shared vocabulary (headline_pa, ExecutiveVoiceRepairAgent, headline_x2)
# ---------------------------------------------------------------------------

APPROVED_HEADLINE_VALUE_PROP_ANCHORS: tuple[str, ...] = (
    "Enterprise AI Transformation Leader",
    "Regulated Agentic AI Architect",
    "Production AI Platform Leader",
    "Enterprise AI Risk Executive",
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
    words = headline_words(seg)
    if not HEADLINE_LEAD_MIN_WORDS <= len(words) <= HEADLINE_LEAD_MAX_WORDS:
        return (
            False,
            f"first segment must be {HEADLINE_LEAD_MIN_WORDS} to {HEADLINE_LEAD_MAX_WORDS} words expressing executive capability/value proposition (got {len(words)} words: {seg!r})",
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

# The words a headline prompt offers for its platform and governance floors. Each one, alone, must pass
# the gate that enforces the floor (validators/headline_positioning_x2.py
# x2_headline_platform_or_runtime_signal_required / x2_headline_governance_or_regulated_ai_signal_required);
# tools/lint_prompt_validator_vocab_symmetry.py checks every word through the gate's own predicate. A bare
# "Platform" or "Platforms" matches no positioning family, so the prompt offered words the gate rejected
# ("Data Platforms" fails); "AI Platform(s)" is the platform wording the gate accepts.
HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS: tuple[str, ...] = (
    "AI Platforms",
    "AI Platform",
    "Architecture",
    "Runtime",
)

HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS: tuple[str, ...] = (
    "Governance",
    "Governed",
    "Regulated",
)

# Headline pillars (segments X and Y, the headline's two proofs). The writer prompt, every bounded headline rewrite prompt, the
# pre-judge clarity check and the literal-grounding gate share this one definition, and it is worded to
# match what the headline judges ask of a pillar: that it aligns with the target role's mandate and
# leadership altitude, and that it reads as a crisp executive capability instead of opaque jargon.
#
# A cited fact describes how a system was built. Its capability theme (the fact row's ``domain``) says
# what that work proves the candidate can lead. The pillar names the latter, so the gate accepts a
# pillar grounded in either field and the writer is shown both.
# The headline's shape: a lead of 2 to 4 words, then the two strongest proofs. The word range and character
# cap sit beside them in section_product_shape_ssot. A hyphenated pair reads as filler in one short line, so
# the headline carries none, and one written anyway counts as the two words it is.
HEADLINE_SEGMENT_COUNT: int = 3
HEADLINE_PIPE_SEPARATORS: int = HEADLINE_SEGMENT_COUNT - 1
HEADLINE_LEAD_MIN_WORDS: int = 2
HEADLINE_LEAD_MAX_WORDS: int = 4
_HEADLINE_HYPHENATED_RE: re.Pattern[str] = re.compile(r"\w+(?:[-\u2010\u2011]\w+)+")
HEADLINE_NO_HYPHEN_RULE: str = (
    "write no hyphenated word anywhere in the headline; choose plain words that need no hyphen "
    "(a hyphenated pair also counts as two words)"
)


def headline_words(text: str) -> list[str]:
    """The words of a headline or one of its segments: separators and hyphens both divide words."""
    return [w for w in re.split(r"[\s|\-\u2010\u2011]+", str(text or "")) if w]


def headline_hyphenated_words(text: str) -> list[str]:
    return _HEADLINE_HYPHENATED_RE.findall(str(text or ""))


HEADLINE_PILLAR_MIN_WORDS: int = 2
HEADLINE_PILLAR_MAX_WORDS: int = 3
HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS: tuple[str, ...] = ("claim_text", "domain")
# The generic words the writer is shown. Each is in headline_x2's grounding stoplist (a unit test pins
# the subset), so the prompt never promises grounding credit the gate withholds.
HEADLINE_PILLAR_GENERIC_WORDS_SHOWN: tuple[str, ...] = (
    "ai", "ml", "platform", "platforms", "infrastructure", "systems", "architecture", "engineering",
    "leadership", "strategy", "governance", "governed", "agentic", "agent", "enterprise", "scale",
    "runtime", "data", "delivery", "production", "operations", "transformation", "innovation",
    "orchestration", "controls", "integration", "deployment", "adoption", "automation", "modernization",
)
HEADLINE_PILLAR_NAMING_RULE: str = (
    "each of X and Y names one capability area the candidate can lead, in words that a hiring executive "
    "who has never seen the candidate's systems understands on a cold read and that the target role's "
    "mandate would recognise as one of its own; it names the capability, never the mechanism that "
    "delivered it, and it keeps the kind of work the fact proves (built, operated, governed or "
    "commercialised), never recasting hands-on work as an advisory framing of it"
)
# A pillar made only of generic capability words ("Agent Orchestration") is grounded when at least this
# many of its words appear in the cited evidence. Without this the gate could only pass a pillar that
# carried a specific noun lifted from the fact, which is how mechanism names reached the headline.
HEADLINE_PILLAR_GENERIC_ONLY_MIN_SUPPORTED_WORDS: int = 2
# Frame words shape a pillar but name no capability, so their presence in the evidence proves nothing.
HEADLINE_PILLAR_FRAME_WORDS: tuple[str, ...] = (
    "ai", "ml", "platform", "platforms", "system", "systems", "architecture", "infrastructure",
    "enterprise", "engineering", "leadership", "strategy", "scale", "data", "production", "operations",
)
HEADLINE_PILLAR_GROUNDING_RULE: str = (
    "each of X and Y is worded from its cited fact's claim text, capability theme or bound skills: when "
    "it carries non-generic words, at least one and at least half of them appear there; when it is made "
    f"only of generic capability words, at least {HEADLINE_PILLAR_GENERIC_ONLY_MIN_SUPPORTED_WORDS} of its "
    f"words other than frame words ({', '.join(HEADLINE_PILLAR_FRAME_WORDS)}) appear there"
)


def headline_pillar_can_hold(part: str) -> bool:
    """Whether a pillar has room for ``part``'s content words. Beside them a pillar also needs a specific
    word when they are all generic, and it has a word limit. A part that does not fit can only be shown by the
    first segment, which that rule does not cover."""
    words = [w for w in re.findall(r"[a-z0-9]+", str(part or "").lower()) if w not in ENGLISH_STOPWORDS]
    generic = {w.removesuffix("s") for w in HEADLINE_PILLAR_GENERIC_WORDS_SHOWN}
    needs_specific = all(w.removesuffix("s") in generic for w in words)
    return len(words) + needs_specific <= HEADLINE_PILLAR_MAX_WORDS


def headline_pillar_word_range_rule() -> str:
    return (
        f"each of X and Y is {HEADLINE_PILLAR_MIN_WORDS} to {HEADLINE_PILLAR_MAX_WORDS} words; a longer "
        "pillar is sent back before judging"
    )


def headline_pillar_revision_rule() -> str:
    """One-line pillar rule appended to every bounded headline rewrite instruction."""
    return (
        f"PILLAR RULE: {HEADLINE_PILLAR_NAMING_RULE}; {headline_pillar_word_range_rule()}; "
        f"{HEADLINE_NO_HYPHEN_RULE}; "
        f"{HEADLINE_PILLAR_GROUNDING_RULE}. When a pillar must be shortened or regrounded, rename the "
        "capability at the same altitude and keep the word that ties it to the target role's mandate."
    )


HEADLINE_PILLAR_STATEMENT_KEY = "statement_id"
HEADLINE_PILLAR_STATEMENT_GATE_ID = "x2_headline_pillar_names_its_statement"
HEADLINE_PILLAR_STATEMENT_RULE = (
    "PILLAR STATEMENT: each X and Y claim_ledger row carries statement_id, the one statement id "
    "(fact_id#n) from the verified statements below that the pillar comes from. That statement must "
    "state delivered work (never one marked as a capability label), its fact must be among the row's "
    "source_fact_ids, and most of the pillar's content words must be words of that statement: the pillar "
    "names the thing that statement says was built, run or owned. A pillar made only of generic capability "
    f"words ({', '.join(HEADLINE_PILLAR_GENERIC_WORDS_SHOWN)}) names nothing the statement says was built and "
    "is refused, so each pillar carries at least one other word of its statement; family names and example "
    "pillars elsewhere show altitude and are not wording to copy"
)


def headline_pillar_contract_block() -> str:
    """Writer-prompt block that defines a headline pillar (rendered into I0 by headline_pa)."""
    return (
        "\n<pillar_contract>\n"
        f"WHAT A PILLAR IS: {HEADLINE_PILLAR_NAMING_RULE}.\n"
        "The headline judges read the line cold, with the job description beside it, and ask two things "
        "of X and Y: do the pillars align directly with the target role's mandate and leadership "
        "altitude, and do they read as crisp executive capabilities instead of opaque jargon. Write to "
        "those two questions.\n"
        "- A cited fact's claim text describes how a system was built: its components, counts, design "
        "patterns, algorithms and internal control names. Those words are evidence and stay in the fact. "
        "The fact's capability theme and bound skills say what the work proves the candidate can lead; "
        "the pillar states that. When the claim text shows the candidate built or operated something, "
        "the pillar names the thing built or operated at capability level; a theme phrase that only "
        "frames the work (how an organisation changes, a model for operating) is context, never the pillar.\n"
        "- Choose the facts by the mandate, not the mandate by the facts: the numbered FIXED ROLE NEEDS "
        "listed below are the target role's needs for this line. Give X and Y one listed need each, in the "
        "list's order, from the work named with it; when fewer needs are listed than pillars, give the rest "
        "to other asks of JD_TEXT an allowed fact answers. The role's first listed duty is its top ask, so "
        "Segment 1 or X answers it when an allowed fact does. A pillar for an ask no allowed fact answers "
        "is invented positioning.\n"
        "- A pillar names what the candidate built, ran or owned (a platform, an architecture, a team, a "
        "control) in words a cold reader can picture. Modifiers before an abstract noun (a qualifier, an "
        "adjective and 'governance', 'systems' or 'advisory') leave the reader guessing what was built; "
        "name the thing itself and who it served.\n"
        "- For each cited fact, decide which requirement of the target mandate it answers (TARGET_TITLE "
        "and JD_TEXT say what the role must own; they are targeting only, never proof), then name the "
        "capability area in the plain words a reader of that job description would use for it.\n"
        "- Cold-read check before emitting: a reader who knows only the job description must understand "
        "every pillar without the fact beside it and be able to say which mandate requirement it "
        "answers. A pillar that needs its fact to be understood, or that would be read as an internal "
        "tool, component or method, is renamed at capability level.\n"
        f"- {HEADLINE_PILLAR_STATEMENT_RULE}.\n"
        f"- Length: {headline_pillar_word_range_rule()}.\n"
        f"- Hyphens: {HEADLINE_NO_HYPHEN_RULE}.\n"
        f"- Grounding: {HEADLINE_PILLAR_GROUNDING_RULE}. Generic capability words: "
        f"{', '.join(HEADLINE_PILLAR_GENERIC_WORDS_SHOWN)}. If the cited evidence has no capability-level word for the theme "
        "you want, pick a theme the evidence does support; never invent positioning.\n"
        "</pillar_contract>"
    )


# ---------------------------------------------------------------------------
# Competencies shared vocabulary (competencies_pa, ExecutiveVoiceRepairAgent, competencies_x2)
# ---------------------------------------------------------------------------

COMPETENCIES_TERM_MIN_WORDS: int = 3
COMPETENCIES_TERM_MAX_WORDS: int = 7

# Skills section shape: the one category-count and terms-per-category rule. The allocation solver
# and the X2 bounds read these numbers (competencies_rigor re-exports them), and every Skills prompt
# states them through competencies_shape_rule, so no prompt line carries a count of its own. An
# allocated Skills section is exactly its allocation: one category per allocated bundle (inside the
# category band, which the solver enforces) holding exactly its allocated terms; the executive
# seniority layout may plan a category with fewer than COMPETENCIES_TERMS_PER_CATEGORY_MIN terms.
COMPETENCIES_CATEGORY_COUNT_MIN: int = 6
COMPETENCIES_CATEGORY_COUNT_MAX: int = 8
COMPETENCIES_TERMS_PER_CATEGORY_MIN: int = 3
COMPETENCIES_TERMS_PER_CATEGORY_MAX: int = 6


def competencies_term_word_rule() -> str:
    """The Skills term length every prompt states and the X2 compact-phrase gate enforces."""
    return f"{COMPETENCIES_TERM_MIN_WORDS}-{COMPETENCIES_TERM_MAX_WORDS} words"


def competencies_shape_rule(allocated_terms_by_bundle: Mapping[str, int] | None = None) -> str:
    """The one Skills shape sentence (category count, terms per category, term length).

    With the allocation's planned term counts per bundle, the section is exactly that allocation.
    """
    counts = {str(k): int(v) for k, v in (allocated_terms_by_bundle or {}).items() if str(k).strip() and int(v) > 0}
    term_rule = f"each term one {competencies_term_word_rule()} executive capability noun phrase"
    if counts:
        rule = (
            f"EXACTLY these {sum(counts.values())} terms in {len(counts)} categories, one category per "
            "competency_bundle_id holding exactly its rows"
        )
        if any(v < COMPETENCIES_TERMS_PER_CATEGORY_MIN for v in counts.values()):
            rule += (
                f"; a category with fewer than {COMPETENCIES_TERMS_PER_CATEGORY_MIN} rows is complete as planned: "
                f"never add a term to reach {COMPETENCIES_TERMS_PER_CATEGORY_MIN}"
            )
        return f"{rule}; {term_rule}"
    return (
        f"{COMPETENCIES_CATEGORY_COUNT_MIN}-{COMPETENCIES_CATEGORY_COUNT_MAX} categories, each holding "
        f"{COMPETENCIES_TERMS_PER_CATEGORY_MIN}-{COMPETENCIES_TERMS_PER_CATEGORY_MAX} terms; {term_rule}"
    )


# Skills keyword-repetition limit. The X2 gate and every repair prompt that cites it count the same
# words: a content word may appear at most COMPETENCY_MAX_CONTENT_WORD_REPEAT times across the grid, and
# function words never count, so "with" in six terms is ordinary English, not keyword stuffing.
COMPETENCY_REPETITION_STOPWORDS: frozenset[str] = frozenset(_COMMON_LEXICAL_STOPWORDS)
COMPETENCY_MAX_CONTENT_WORD_REPEAT: int = 3

# Skills term grounding (X2 gate x2_competency_term_grounded_in_cited_evidence). The gate, the writer's
# allocated term table and both bounded rewrite prompts share one rule: a term's content word counts as
# supported when its first COMPETENCY_GROUNDING_PREFIX_LEN letters match a word of the term's own cited
# skill and fact evidence, and a term fails when MORE than COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE of
# its content words are unsupported.
COMPETENCY_GROUNDING_PREFIX_LEN: int = 5
COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE: float = 0.5
COMPETENCY_TERM_EVIDENCE_RULE: str = (
    "each term names the capability its row's skill delivers, worded only from that row's skill wording "
    "or its verified evidence text"
)
# How a writer handles a row's internal names and shorthand. Translating them into plain words the row
# does not show breaks COMPETENCY_TERM_EVIDENCE_RULE and the grounding gate (competencies_x2): a skill
# worded "Graph-aware grounding via ADG structural queries for blast radius and deps" was written as
# "Graph-aware dependency and change impact analysis", and 'dependency', 'change', 'impact' and
# 'analysis' appear in neither the skill wording nor any evidence the row could cite. The rule says to
# reuse the row's other words or leave the name out, never to explain it. Run 44's live rehearsal: both
# judges failed "single authoritative exit disposition governance", a term built from an engine row's
# own design description ("... with single authoritative X3 outcome"); a qualifier that says how the
# engine is built is shorthand to a reader, so it is left out too.
#
# Phrases that name a component of the candidate's own engine although a skill row's engine note spells
# them in plain words, so the coined-name test (competency_skill_clarity) reads them as resume vocabulary.
# Both Skills judges failed "Runtime Gate Verdicts for Agent Release Control" as opaque shorthand; of the 35
# distinct saved Skills sections, none that prints one of these phrases passed both judges. The row that
# carries them also shows plain wording ("agent execution release control"). "app overlay" and
# "core engine" are here for another reason: the Skills judges passed "reusable IP with app-specific overlays", and
# run 51's whole-resume review then refused it as jargon. Guidance to the writer only: no check refuses these phrases.
COMPETENCY_ENGINE_COMPONENT_PHRASES: tuple[str, ...] = (
    "gate verdict",
    "verdict contract",
    "app overlay",
    "core engine",
)
# Engineering idioms a cold reader does not know. The Skills rule below and the bullet writers' metric-label rule
# (METRIC_LABEL_PLAIN_RULE) name the same examples.
ENGINEERING_IDIOM_EXAMPLES: tuple[str, ...] = ("blast radius",)
_ENGINEERING_IDIOMS_SHOWN = ", ".join(f"'{term}'" for term in ENGINEERING_IDIOM_EXAMPLES)
# Two ordinary words joined by a slash: both judges read "Propose/execute agent handoff contract design" as shorthand.
# A writer rule only: "dense/sparse retrieval" is ordinary vocabulary, so no check refuses a slash.
COMPETENCY_SLASH_RULE: str = (
    "two ordinary words are never joined by a slash ('propose/execute' is shorthand): write both out with 'and' or "
    "'or', or name the one thing they describe; only a pair of names or abbreviations such as 'AI/ML' or 'AWS/Azure' "
    "keeps its slash"
)
# Both whole-resume judges failed the Skills term "agent execution release and rollback control" as a noun stack that
# is hard to read. The row's own wording is one ("runtime gate verdict contracts for agent execution release control"),
# and the rule to word a term from its row invited the copy. Unpacking then turned "agentic platform productization"
# into "productization of agentic capabilities", which run 51's review refused: a noun made from a verb came first.
# A writer rule only: no check counts nouns.
COMPETENCY_PLAIN_TERM_RULE: str = (
    "a hiring executive understands each term on first reading: never a string of stacked nouns. When a row's own "
    "wording is such a string, unpack it into a plain phrase: name the main thing first, then join what it is for or "
    "what it covers with 'for', 'of', 'in' or 'with', in the row's words, claiming no more than the row states "
    "('supplier invoice exception approval workflow' reads 'approval workflow for supplier invoice exceptions'). The "
    "main thing is what was built, run or led, never an abstract noun for the act: 'productization of invoice tools' "
    "reads 'invoice tool products'"
)
COMPETENCY_INTERNAL_NAME_RULE: str = (
    "an internal state, rule or component name or shorthand in a row (ALL-CAPS states, CamelCase names, "
    "abbreviations such as 'deps', engine component names such as "
    + " or ".join(f"'{phrase}'" for phrase in COMPETENCY_ENGINE_COMPONENT_PHRASES)
    + f", engineering jargon such as {_ENGINEERING_IDIOMS_SHOWN}, 'X is never Y' rules, and "
    "qualifiers that describe how the candidate's own engine is built, such as 'single authoritative' or "
    "'exit disposition') is left out or named with other words that row already shows, never translated "
    "into plain words the row's skill wording and verified evidence do not contain, and never written as a "
    f"quoted rule or slogan; {COMPETENCY_SLASH_RULE}"
)

# Skills sibling terms (X2 gate x2_competencies_no_shared_qualifying_phrase). A qualifying phrase is
# two words in a row once function words (COMPETENCY_REPETITION_STOPWORDS) are dropped, with hyphens
# and slashes splitting words: "dense/sparse retrieval" holds "dense sparse" and "sparse retrieval".
# Two terms of one category may share at most COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES of them. Run
# 2186a600ca45's Skills rewrite gave the context-engineering row its sibling's qualifier ("GraphRAG
# evidence grounding with dense/sparse retrieval", "Context engineering with dense/sparse retrieval
# boundaries": two shared) and the whole-resume reviewer failed that line for AI filler voice; runs
# 89fb00004417 and 519a2dfdd69d worded the same row from its own evidence ("... with defined
# retrieval boundaries"). Calibration on 26 final Skills sections (632 same-category term pairs): 628
# share none; two share one ("reusable AI", passed by both Skills judges; "financial services");
# run 2186a600ca45's pair shares two; a near-duplicate pair both Skills judges failed for
# "near-identical commercialization phrases" shares three.
COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES: int = 1
_COMPETENCY_QUALIFIER_WORD_RE: re.Pattern[str] = re.compile(r"[a-z0-9]+")
COMPETENCY_SIBLING_PHRASE_RULE: str = (
    "word each term from its own row's skill wording and verified evidence, never from a sibling row's: "
    f"two terms of one category share at most {COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES} qualifying "
    "phrase (two words in a row once function words such as 'with', 'and', 'for' are dropped; "
    "'dense and sparse retrieval' holds 'dense sparse' and 'sparse retrieval', so it may not appear in two "
    "terms of one category)"
)


def competency_qualifying_phrases(term: str) -> list[str]:
    """The term's qualifying phrases: consecutive word pairs once function words are dropped, in order."""
    words = [
        w for w in _COMPETENCY_QUALIFIER_WORD_RE.findall(str(term or "").lower()) if w not in COMPETENCY_REPETITION_STOPWORDS
    ]
    return list(dict.fromkeys(f"{a} {b}" for a, b in zip(words, words[1:])))


def competency_shared_qualifying_phrases(term: str, sibling: str) -> list[str]:
    """Qualifying phrases ``term`` shares with ``sibling``, in ``term``'s order."""
    theirs = set(competency_qualifying_phrases(sibling))
    return [p for p in competency_qualifying_phrases(term) if p in theirs]


# Skills terms and headings that say the same thing. Guidance to the writer, which also marks its rows by it; the X2
# gate x2_competencies_no_heading_or_term_echo refuses only a term or heading that prints another's exact words.
# Runs 46 to 49 all printed "Governed Agentic AI Platform Architecture: Governed agentic systems
# architecture"; seven of the eight Skills verdicts on them failed clarity quoting that pair. The heading is
# fixed before drafting from the category's skills, so a skill can carry the heading's own name, and the
# writer copied the skill's name. One comparison serves headings and terms alike: words are compared
# without function words, without words that tell a reader of this section nothing new
# (COMPETENCY_ECHO_NEUTRAL_WORDS) and without word endings, and a phrase echoes another when fewer than one
# in COMPETENCY_ECHO_MIN_NEW_WORD_SHARE of its words is new. A term also repeats a heading of two or more
# such words when it holds all of them, whatever it adds: a judge failed "Engineering Leadership: Distributed
# engineering team leadership" for repeating its heading in the first term. Calibration on 35 distinct saved
# Skills sections: the share charges the heading's own restatement in nine of them and one near-identical
# pair of terms both judges failed; the whole-heading test charges three more terms in two sections, neither
# of which both judges passed. "Model risk explainability frameworks" under "AI Governance, Model Risk &
# Compliance" passes: it names one part of the heading.
COMPETENCY_ECHO_MIN_NEW_WORD_SHARE: int = 3
COMPETENCY_ECHO_NEUTRAL_WORDS: tuple[str, ...] = ("AI", "enterprise", "system", "solution", "capability")
_COMPETENCY_ECHO_SUFFIXES: tuple[str, ...] = (
    "ization", "ational", "ability", "ibility", "ation", "ating", "ized", "izing", "able", "ance", "ant", "ing",
    "ship", "ed", "ic", "al", "y", "e",
)
COMPETENCY_ECHO_RULE: str = (
    "no term repeats a heading or another term: a term says what its skill adds beyond the heading printed "
    "above it (the resume_display_label, or the category_label when no resume_display_label is shown), beyond "
    "every other category's heading and beyond every other term. Ignoring function words, word endings and the "
    f"words {', '.join(repr(w) for w in COMPETENCY_ECHO_NEUTRAL_WORDS)}, at least one in "
    f"{COMPETENCY_ECHO_MIN_NEW_WORD_SHARE} of its words is new, and a term never holds all of a heading's "
    "words when that heading has two or more of them, even with new words added. When a skill's own name repeats the heading, do "
    "not copy the name: name the mechanism, control or scope that row's skill wording or verified evidence "
    "states (under the heading 'Cloud Network Architecture', 'Cloud network systems architecture' and "
    "'Multi-region cloud network recovery architecture' both repeat it; "
    "'Traffic routing and failover design' adds to it)"
)


def _competency_echo_stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for suffix in _COMPETENCY_ECHO_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


_COMPETENCY_ECHO_NEUTRAL_STEMS: frozenset[str] = frozenset(
    _competency_echo_stem(w.lower()) for w in COMPETENCY_ECHO_NEUTRAL_WORDS
)


def competency_echo_words(phrase: str) -> list[str]:
    """The word stems of a Skills heading or term that carry its meaning, in order, each once."""
    stems = (
        _competency_echo_stem(w)
        for w in _COMPETENCY_QUALIFIER_WORD_RE.findall(str(phrase or "").lower())
        if w not in COMPETENCY_REPETITION_STOPWORDS
    )
    return [s for s in dict.fromkeys(stems) if s not in _COMPETENCY_ECHO_NEUTRAL_STEMS]


def competency_phrase_echoes(phrase: str, other: str, *, min_shared: int = 1) -> bool:
    """Whether ``phrase`` says what ``other`` already says (``COMPETENCY_ECHO_RULE``)."""
    words = competency_echo_words(phrase)
    theirs = set(competency_echo_words(other))
    new = [w for w in words if w not in theirs]
    return len(words) - len(new) >= min_shared and len(new) * COMPETENCY_ECHO_MIN_NEW_WORD_SHARE < len(words)


def competency_term_repeats_heading(term: str, heading: str) -> bool:
    """Whether a term says what a heading says, or holds every word of a heading of two or more words."""
    named = set(competency_echo_words(heading))
    return competency_phrase_echoes(term, heading) or (len(named) > 1 and named <= set(competency_echo_words(term)))


# Skills rare signature terms (X2 gate x2_overlap_engine). The overlap engine counts each rare signature
# term (a corpus-rare proper name or code such as a named platform, product, standard or regulation) and
# fails when one appears in more terms than the overlap policy's
# max_signature_term_occurrences_per_resume (config/quality/overlap_policy.yaml). Sibling rows often show
# the same evidence, so the writer table and the bounded rewrite prompt state the same rule with the
# policy's cap.
COMPETENCY_SIGNATURE_TERM_RULE_TEMPLATE: str = (
    "a rare signature term (a named platform, product, vendor, standard or regulation, such as a "
    "capitalized name or code in the evidence) may appear in at most {cap} term(s) across the whole "
    "section, even when several rows show the same evidence"
)


def competency_signature_term_rule(cap: int) -> str:
    """The one-rare-signature-term rule, with the overlap policy's per-section cap."""
    return COMPETENCY_SIGNATURE_TERM_RULE_TEMPLATE.format(cap=int(cap))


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

# Opener verbs reviewers read as AI filler. A bullet never opens with one; the density gate
# (x2_experience_bullet_evidence_density_required) fails such a bullet and names the verb, and every
# bullet writer is told the list (bullet_cliche_opener_rule). Evidence, not taste: "unlocked" is the
# only bullet opener the saved runs' judge findings name as AI filler (run 2186a600ca45's reviewer
# failed "Unlocked $5M ACV ..."; the executive summary's GENERIC_AI_HYPE also bans "unlock value");
# "leveraged" is in NARRATIVE_WEAK_VERBS and the
# style profile's corporate buzzwords; the narrative writers already ban "Operationalized",
# "Industrialized", "Leveraged" and "Catalyzed" openers as robotic AI filler. "spearheaded",
# "championed" and "elevated" stay approved (the prompt profile's power verbs; no reviewer flagged
# them). The words stay valid after the opener: EXPERIENCE_BULLET_OUTCOME_SIGNAL_RE still reads
# "unlocking"/"operationalized" as a stated result.
EXPERIENCE_CLICHE_OPENER_VERBS: tuple[str, ...] = (
    "unlocked", "unlock", "leveraged", "leverage", "operationalized", "operationalize",
    "industrialized", "industrialize", "catalyzed", "catalyze",
)

EXPERIENCE_STRONG_ACTION_VERBS: frozenset[str] = frozenset({
    "architected", "architect", "engineered", "engineer",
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
    "achieved", "achieve", "secured", "secure",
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

# ---------------------------------------------------------------------------
# Words an experience bullet may not use. The bullet checks read these lists and every bullet writer is
# given them (bullet_banned_words_rule): a draft was refused for "synergies", a word no prompt named.
# ---------------------------------------------------------------------------

BULLET_CONSULTING_PHRASES: frozenset[str] = frozenset({
    # Plan-spec blocklist
    "drive strategic value",
    "ensure alignment",
    "stakeholder management",
    "delivered solutions",
    "managed the relationship",
    "worked closely with",
    "collaborated to deliver",
    "ensured the platform",
    "leveraged best practices",
    # Additional consulting filler
    "best-in-class solutions",
    "value-added solutions",
    "end-to-end solutions",
    "key stakeholders",
    "thought leadership",
    "strategic alignment",
    "holistic approach",
    "synergies",
    "robust framework",
    "go-to-market strategy",
    "driving growth",
    "enabling innovation",
    "key deliverables",
    "seamless integration",
    "best practices",
    "actionable insights",
})

# Delivery talk that reads as staff work rather than ownership (Unify bullets; signal guards).
CONSULTING_DELIVERY_PHRASES: frozenset[str] = NARRATIVE_CONSULTING_PHRASES | frozenset({
    "delivered consulting engagements",
    "consulting delivery",
    "client delivery engagements",
    "professional services delivery",
    "managed client relationships",
    "delivery oversight",
    "stakeholder management",
    "cross-functional collaboration",
    "subject matter expertise",
    "drove business outcomes",
})

GENERIC_FILLER_PHRASES: tuple[str, ...] = (
    "proven track record",
    "seasoned executive",
    "dynamic leader",
    "visionary leader",
    "results-driven",
    "cutting-edge technologies",
    "market position",
    "strategic leader",
    "passionate",
    "transformative",
)

BULLET_INTERNAL_PLUMBING_PHRASES: frozenset[str] = frozenset({
    "119-package",
    "119 modular subpackages",
    "32 readiness gates",
    "thirty-two readiness gates",
    "32 fail-closed",
    "six mcp servers",
    "6 custom mcp servers",
    "6 mcp servers",
    "sqlite wal",
    "fts5",
    "1024-d",
    "bge-m3",
    "dirichlet-laplace",
    "merkle-cached",
    "merkle subgraph",
    "universal write gateway",
    "8-surface system learning",
    "8 closed-loop system learning",
    "dual-track live executive copilot",
    "pcm audio spooler",
    "mlx whisper",
    "regulated enterprise regulatory findings",
    "regulated enterprises regulatory findings",
})

# Terms of another employer's platform story that no IBM text may use: (as the writer reads it, the pattern checked).
IBM_BANNED_RUNTIME_TERMS: tuple[tuple[str, str], ...] = (
    ("agentic AI", r"\bagentic\s+ai\b"),
    ("agentic runtime", r"\bagentic\s+runtime\b"),
    ("GraphRAG", r"\bgraphrag\b"),
    ("multi-agent orchestration", r"\bmulti[- ]?agent\s+orchestration\b"),
    ("deterministic routing", r"\bdeterministic\s+routing\b"),
    ("sandboxed execution", r"\bsandboxed\s+execution\b"),
    ("replayable traces", r"\breplayable\s+traces\b"),
    ("governed AI runtime", r"\bgoverned\s+ai\s+runtime\b"),
    ("prompt assembly", r"\bprompt\s+assembly\b"),
    ("judge mesh", r"\bjudge\s+mesh\b"),
    ("governed spine", r"\bgoverned\s+spine\b"),
    ("C0", r"\bc0\b"),
    ("L2", r"\bl2\b"),
    ("exit", r"\bexit\b"),
    ("UWG", r"\buwg\b"),
)
# The bare word is banned in IBM bullets too (x2_no_agentic_inflation), not only the terms built on it.
IBM_BULLET_BANNED_WORD = "agentic"


def bullet_banned_words_rule(section_id: str) -> str:
    """Every word and phrase a bullet check refuses, for the writer of ``section_id``'s bullets."""
    phrases = sorted(BULLET_CONSULTING_PHRASES | CONSULTING_DELIVERY_PHRASES | set(GENERIC_FILLER_PHRASES))
    internal = sorted(BULLET_INTERNAL_PLUMBING_PHRASES)
    own = ""
    if str(section_id or "").strip().lower() == "ibm_bullets":
        terms = ", ".join(f"'{term}'" for term, _pattern in IBM_BANNED_RUNTIME_TERMS)
        own = f" The words of another employer's platform: '{IBM_BULLET_BANNED_WORD}' in any use, {terms}."
    return (
        "BANNED WORDS (the bullet check refuses a bullet that uses one, in any letter case): "
        + ", ".join(f"'{p}'" for p in phrases)
        + ". Internal build details: "
        + ", ".join(f"'{p}'" for p in internal)
        + ", and 'regulated enterprise' directly before 'regulatory'."
        + own
        + " When a verified statement uses one of these, state the same fact in other plain words. The only "
        "exception is an approved result this prompt tells you to copy word for word: copy it unchanged, and "
        "use the banned word nowhere else."
    )


def approved_result_wordings(metric: str, sentence: str = "") -> tuple[str, ...]:
    """The approved wordings of a result that has no figure, the sentence first; ``()`` for one with a figure.

    A figure carries its own proof, so its wording is free. A result without one is proved by its approved
    text: the metric's, or the claim sentence approved for the same metric, each word for word.
    """
    text = " ".join(str(metric or "").split()).rstrip(".")
    if not text or METRIC_ANCHOR_TOKEN_RE.search(text.lower()):
        return ()
    claim = " ".join(str(sentence or "").split()).rstrip(".")
    return tuple(dict.fromkeys(w for w in (claim, text) if w))


def states_approved_wording(text: str, wordings: Sequence[str]) -> bool:
    """True when ``text`` holds one of ``wordings`` word for word (letter case and spacing aside)."""
    body = " ".join(str(text or "").split()).casefold()
    return any(w.casefold() in body for w in wordings if w)


def without_approved_wordings(text: str, wordings: Sequence[str]) -> str:
    """``text`` with each approved wording it copies left out: what the banned-word checks read."""
    body = " ".join(str(text or "").split())
    for wording in wordings:
        if wording:
            body = re.sub(re.escape(wording), " ", body, flags=re.IGNORECASE)
    return body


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

EXECUTIVE_SUMMARY_INTERNAL_PLUMBING_ROOTS: frozenset[str] = frozenset({
    "reb_slalom_governed_runtime_scaling",
    "reb_slalom_dialectical_decision_bayesian_hitl",
    "reb_slalom_live_copilot_acoustic_airgap",
    "reb_slalom_bitemporal_graphrag_uwg",
    "reb_slalom_autonomous_agentic_sdlc_mcp",
})
EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS = EXECUTIVE_SUMMARY_INTERNAL_PLUMBING_ROOTS

EXEC_SUMMARY_DISALLOWED_CREDENTIAL_IDS: frozenset[str] = frozenset({
    "cert_aws_sa_pro_001",
    "cert_aws_cml_001",
})

EXECUTIVE_SUMMARY_AWS_CERT_LABELS: tuple[str, ...] = (
    "aws solutions architect",
    "aws certified",
    "certified solutions architect",
    "certified machine learning",
)

EXECUTIVE_SUMMARY_ZERO_TOLERANCE_TOKENS: tuple[str, ...] = (
    "abstention precision",
    "gate conformance",
    "proof lineage",
    "deterministic gate",
    "cumulative sow portfolio",
    "sow portfolio value",
    "charters",
    *EXECUTIVE_SUMMARY_AWS_CERT_LABELS,
)

EXECUTIVE_SUMMARY_IMPLEMENTATION_JARGON_TOKENS: tuple[str, ...] = (
    "kinesis",
    "s3",
    "opentelemetry",
    "validation mesh",
    "validation meshes",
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
    *EXECUTIVE_SUMMARY_ZERO_TOLERANCE_TOKENS,
)

EXECUTIVE_SUMMARY_TEMPLATE_COPY_BAIT_OPENERS: tuple[str, ...] = (
    "Enterprise AI and cloud platform executive who takes agentic systems and regulated workloads from prototype into production.",
    "Agentic AI engineering leader who unites platform architecture with embedded client delivery to scale production adoption.",
    "Enterprise AI executive aligning governed multi-agent platforms and business adoption across regulated financial organizations.",
    "Applied AI and cloud platform executive turning enterprise AI strategy into governed production capabilities across regulated lines.",
    "Technology and AI executive uniting platform architecture with regulated risk discipline to deliver measurable business impact.",
    "Enterprise AI and technology executive scaling governed platform architecture, commercial IP revenue, and regulated risk discipline across global enterprises.",
)

# ---------------------------------------------------------------------------
# Executive summary sentence openers (executive_summary_v2 writer prompt + x2_v2_no_inanimate_subject_openers)
# ---------------------------------------------------------------------------
# Every summary sentence has the candidate as its actor. The X2 agency gate and the writer prompt read
# this one definition: the gate applies ``executive_summary_sentence_human_agency`` to each sentence and
# the prompt renders ``executive_summary_s1_opener_rule`` / ``executive_summary_sentence_opener_rule``
# from the same vocabulary, so the writer is told exactly which openers pass.

# A sentence that begins with one of these noun phrases makes a thing its subject. Matched at the
# sentence start, case-insensitively; a trailing "(s)" or "(es)" marks an optional plural ending.
EXEC_SUMMARY_INANIMATE_SUBJECT_OPENERS: tuple[str, ...] = (
    "Platform ownership", "Field delivery", "Direct ownership", "Modernization playbook(s)",
    "Production telemetry", "Architecture governance", "Runtime control(s)", "Governance framework(s)",
    "Fail-closed validation mesh(es)", "Validation mesh(es)", "Solution accelerator(s)",
    "Reusable primitives", "Reusable platform(s)", "Reusable accelerator(s)",
    "Reusable AI primitives", "Reusable AI platform(s)", "Reusable AI accelerator(s)",
    "Enterprise platform(s)", "Commercial model(s)", "Commercial ownership", "Operational model(s)",
    "Operational resilience", "The operating model", "The platform", "The architecture",
    "The candidate", "The system", "The framework", "This leader", "This executive",
    "This individual", "This candidate", "Executive leadership architect(s)",
)


def _inanimate_opener_pattern(phrase: str) -> str:
    words = [re.escape(w) for w in phrase.split()]
    words[-1] = words[-1].replace(r"\(es\)", "(?:es)?").replace(r"\(s\)", "s?")
    return r"\s+".join(words)


EXEC_SUMMARY_INANIMATE_SUBJECT_OPENER_RE: re.Pattern[str] = re.compile(
    r"^(?:" + "|".join(_inanimate_opener_pattern(p) for p in EXEC_SUMMARY_INANIMATE_SUBJECT_OPENERS) + r")\b",
    re.IGNORECASE,
)

# Words that name the candidate as a person. A sentence carrying one of them among its first
# ``EXEC_SUMMARY_ROLE_NOUN_WINDOW_WORDS`` words has a human subject ("AI and technology executive who ...").
EXEC_SUMMARY_HUMAN_ROLE_NOUNS: tuple[str, ...] = (
    "executive", "leader", "architect", "partner", "director", "founder", "co-founder", "builder",
    "actuary", "veteran", "strategist", "head", "vp", "svp", "principal", "officer", "cto",
)
EXEC_SUMMARY_HUMAN_ROLE_NOUN_RE: re.Pattern[str] = re.compile(
    r"\b(?:" + "|".join(re.escape(n) for n in EXEC_SUMMARY_HUMAN_ROLE_NOUNS) + r")\b", re.IGNORECASE
)
EXEC_SUMMARY_ROLE_NOUN_WINDOW_WORDS: int = 10
EXEC_SUMMARY_LEAD_PHRASE_ROLE_NOUN_WINDOW_WORDS: int = 8

# Opening verbs, each as (past tense, present tense). A summary sentence leaves its subject (the
# candidate) implied, so "Built ..." and "Builds ..." both name a human act; the gate accepts both forms
# of every verb, and the prompt shows the past forms and says the present form is equally accepted.
EXEC_SUMMARY_LEAD_VERB_FORMS: tuple[tuple[str, str], ...] = (
    ("architected", "architects"), ("automated", "automates"), ("built", "builds"),
    ("championed", "champions"), ("combined", "combines"), ("commercialized", "commercializes"),
    ("compressed", "compresses"), ("consolidated", "consolidates"), ("converted", "converts"),
    ("created", "creates"), ("cut", "cuts"), ("decoupled", "decouples"), ("delivered", "delivers"),
    ("deployed", "deploys"), ("designed", "designs"), ("directed", "directs"), ("drove", "drives"),
    ("engineered", "engineers"), ("established", "establishes"), ("expanded", "expands"),
    ("forged", "forges"), ("founded", "founds"), ("co-founded", "co-founds"),
    ("generated", "generates"), ("grounded", "grounds"), ("guided", "guides"), ("headed", "heads"),
    ("implemented", "implements"), ("instituted", "institutes"), ("launched", "launches"),
    ("led", "leads"), ("managed", "manages"), ("mapped", "maps"), ("modernized", "modernizes"),
    ("operationalized", "operationalizes"), ("orchestrated", "orchestrates"), ("owned", "owns"),
    ("packaged", "packages"), ("paired", "pairs"), ("partnered", "partners"),
    ("pioneered", "pioneers"), ("positioned", "positions"), ("productized", "productizes"),
    ("re-architected", "re-architects"), ("reduced", "reduces"), ("replatformed", "replatforms"),
    ("scaled", "scales"), ("shaped", "shapes"), ("shipped", "ships"), ("spearheaded", "spearheads"),
    ("standardized", "standardizes"), ("steered", "steers"), ("strengthened", "strengthens"),
    ("structured", "structures"), ("transformed", "transforms"), ("translated", "translates"),
    ("unified", "unifies"),
)
EXEC_SUMMARY_LEAD_VERBS: frozenset[str] = frozenset(form for pair in EXEC_SUMMARY_LEAD_VERB_FORMS for form in pair)
# Accepted by the agency gate (it names a human act) but not shown to the writer: the prompt bans
# "Positioned to ..." as AI filler, so listing it as an opener would contradict that rule.
EXEC_SUMMARY_LEAD_VERBS_NOT_SHOWN: frozenset[str] = frozenset({"positioned"})

# A short lead phrase ("In regulated banking, instituted ...") passes when it starts with one of these
# words and the words after its first comma start with an accepted verb or carry a role noun.
EXEC_SUMMARY_LEAD_PHRASE_STARTERS: tuple[str, ...] = (
    "at", "across", "within", "through", "over", "for", "in", "spanning", "combining", "pairing",
)

_EXEC_SUMMARY_EDGE_PUNCT_RE: re.Pattern[str] = re.compile(r"^[^a-zA-Z0-9-]+|[^a-zA-Z0-9-]+$")


def _exec_summary_opener_words(text: str) -> list[str]:
    return [w for w in (_EXEC_SUMMARY_EDGE_PUNCT_RE.sub("", tok).lower() for tok in text.split()) if w]


def executive_summary_sentence_human_agency(sentence: str) -> tuple[bool, str]:
    """Whether one summary sentence has the candidate as its actor, with the reason code.

    The per-sentence predicate of ``x2_v2_no_inanimate_subject_openers``; the writer prompt states
    the same rule through ``executive_summary_sentence_opener_rule``.
    """
    s = sentence.strip().lstrip("\"'(")
    if not s:
        return False, "empty_sentence"
    if EXEC_SUMMARY_INANIMATE_SUBJECT_OPENER_RE.search(s):
        return False, f"inanimate_datasheet_opener:{s[:48]}"
    words = _exec_summary_opener_words(s)
    if not words:
        return False, "no_words"
    if words[0] in EXEC_SUMMARY_LEAD_VERBS:
        return True, "active_lead_verb"
    if EXEC_SUMMARY_HUMAN_ROLE_NOUN_RE.search(" ".join(words[:EXEC_SUMMARY_ROLE_NOUN_WINDOW_WORDS])):
        return True, "human_role_noun_lead"
    if words[0] in EXEC_SUMMARY_LEAD_PHRASE_STARTERS and "," in s:
        after = _exec_summary_opener_words(s.split(",", 1)[1])
        if after and (
            after[0] in EXEC_SUMMARY_LEAD_VERBS
            or EXEC_SUMMARY_HUMAN_ROLE_NOUN_RE.search(" ".join(after[:EXEC_SUMMARY_LEAD_PHRASE_ROLE_NOUN_WINDOW_WORDS]))
        ):
            return True, "prepositional_human_verb"
    return False, f"non_human_grammatical_opener:{' '.join(words[:5])}"


def _exec_summary_shown_verbs_past() -> str:
    return ", ".join(
        past.capitalize() for past, _ in EXEC_SUMMARY_LEAD_VERB_FORMS if past not in EXEC_SUMMARY_LEAD_VERBS_NOT_SHOWN
    )


def _exec_summary_role_nouns_shown() -> str:
    return ", ".join(n.upper() if n in {"vp", "svp", "cto"} else n for n in EXEC_SUMMARY_HUMAN_ROLE_NOUNS)


# The opener used to be asked for in the present tense, so a platform one past role built became work the
# candidate "owns" today on several platforms.
EXEC_SUMMARY_TENSE_AND_NUMBER_RULE: str = (
    "TENSE AND NUMBER: write work in the tense its statement gives it. Work a statement reports as done ('Owned', "
    "'Architected', 'Delivered') is written as done, also after the role noun ('an executive who owned ...'), never as "
    "work the candidate does today ('who owns ...'). What a statement gives once stays one: one platform, program or "
    "client is never written as several."
)


def executive_summary_s1_opener_rule() -> str:
    """S1 instruction: the opener shape the agency gate accepts for the identity sentence."""
    return (
        "S1 OPENER (deterministic X2 gate x2_v2_no_inanimate_subject_openers): S1 names the candidate as a person "
        f"before it names the work. Put a role noun ({_exec_summary_role_nouns_shown()}) among the first {EXEC_SUMMARY_ROLE_NOUN_WINDOW_WORDS} "
        "words, in the shape '<capability area> <role noun> who <verb> ...', or open S1 with an accepted "
        "opening verb from SENTENCE OPENERS below. The capability area before the role noun must not begin with one of "
        "the inanimate datasheet subjects listed there. An S1 that opens on the work itself (a noun phrase such as "
        "'Agentic AI systems that ...' or 'Production AI platforms ...') with no role noun in its first "
        f"{EXEC_SUMMARY_ROLE_NOUN_WINDOW_WORDS} words, or with a verb outside the accepted list, is sent back. "
        f"{EXEC_SUMMARY_TENSE_AND_NUMBER_RULE}"
    )


def executive_summary_sentence_opener_rule() -> str:
    """Every-sentence opener rule, worded from the same vocabulary the agency gate applies."""
    inanimate = ", ".join(f'"{p}"' for p in EXEC_SUMMARY_INANIMATE_SUBJECT_OPENERS)
    starters = ", ".join(w.capitalize() for w in EXEC_SUMMARY_LEAD_PHRASE_STARTERS[:-1])
    starters += f" or {EXEC_SUMMARY_LEAD_PHRASE_STARTERS[-1].capitalize()}"
    return (
        "SENTENCE OPENERS (deterministic X2 gate x2_v2_no_inanimate_subject_openers checks every sentence): each "
        "sentence opens in one of three ways. (a) Its first word is an accepted opening verb: "
        f"{_exec_summary_shown_verbs_past()}; the present-tense form of each listed verb is equally accepted "
        f"(Builds, Leads, Combines, Grounds, Scales) where the tense rule of S1 allows it. (b) A role noun ({_exec_summary_role_nouns_shown()}) appears "
        f"among its first {EXEC_SUMMARY_ROLE_NOUN_WINDOW_WORDS} words. (c) It opens with a short lead "
        f"phrase starting with {starters}, then a comma, and the words after the comma start with an accepted opening "
        f"verb or carry a role noun among their first {EXEC_SUMMARY_LEAD_PHRASE_ROLE_NOUN_WINDOW_WORDS} words. "
        "STRICTLY FORBIDDEN datasheet openers where an inanimate thing acts as the subject: "
        f"NEVER start a sentence with {inanimate}, even when a role noun follows."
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
}

_EXEC_SUMMARY_LEADERSHIP_SCALE_RE: re.Pattern[str] = re.compile(
    r"(?:"
    # Headcounts may be spaced ("105 engineers") or hyphenated ("105-person"), matching the prompt exemplars.
    r"\b\d+\+?(?:\s+|-)(?:software\s+engineers?|engineers?|data\s+leaders?|specialists?|person|people|architects?|technologists?|team\s+members?)\b|"
    r"\b(?:from\s+)?\d+\s+to\s+\d+\s+(?:specialists?|engineers?|leaders?|people|members?)?\b|"
    r"\b\d+\s+(?:enterprise\s+)?(?:ai\s+and\s+analytics\s+)?charters?\b|"
    r"\$\d+(?:\.\d+)?\s*m\+?\s+(?:in\s+)?(?:cumulative\s+|sow\s+|ip-led\s+|partner[-\s](?:derived|sourced)\s+|productized\s+|platform\s+|annual\s+|client\s+|program\s+)?(?:portfolio|sow|revenue|arr|p&l|value|budget)\b|"
    r"\b(?:directing|directed|led|leading|ran|running|scaled|scaling|built\s+and\s+led|stewarding|stewarded|oversaw|managed)\s+(?:a\s+|an\s+)?(?:\d+\+?[-\s]?(?:person|engineer|member|specialist)?\s+)?(?:(?:engineering|data)(?:\s+and\s+(?:engineering|data))?\s+organizations?|cloud\s+and\s+ai\s+practice|ai\s+practice|practice|organization|organizations|multi-charter|portfolio|global\s+teams?)\b|"
    r"\b(?:p&l\s+(?:ownership|stewardship|accountability|execution)|practice\s+leadership|engineering\s+organization\s+scale)\b"
    r")",
    re.IGNORECASE,
)

# "delivery" is an activity, not an outcome: run 49's "headed 105 software engineers ... through delivery" passed on it.
# A scale sentence must also say what the organization achieved or how it was run: a bare headcount
# plus filler ("... portfolios with sustained operational discipline") reads as template padding.
_EXEC_SUMMARY_SCALE_OUTCOME_RE: re.Pattern[str] = re.compile(
    r"(?:\d+(?:\.\d+)?\s*%|\$\d|\bzero\b|\b(?:by|into|through|while|so\s+that)\b\s+\w+ing\b|"
    r"\b(?:cut|cutting|reduc\w*|lower\w*|grew|grow\w*|generat\w*|deliver(?:ed|ing|s)?|accelerat\w*|standardiz\w*|"
    r"improv\w*|eliminat\w*|expand\w*|turn\w*\s+\w+\s+into|convert\w*|scal\w*\s+from)\b|"
    # an action gerund attached to the organization ("... organization modernizing core systems",
    # "... engineers, cutting ..."); free-standing -ing nouns (banking, lending, engineering) never count
    r"\b(?:organizations?|teams?|engineers|leaders|specialists|people|person|pods|practice|portfolios?),?\s+"
    r"(?!(?:including|spanning|during)\b)[a-z]{4,}ing\b|,\s+(?!(?:including|spanning|during)\b)[a-z]{4,}ing\b)",
    re.IGNORECASE,
)
EXEC_SUMMARY_SCALE_FILLER_RE: re.Pattern[str] = re.compile(
    r"\bwith\s+(?:sustained|consistent|disciplined|steady)\s+(?:\w+\s+)?(?:discipline|execution|rigor|excellence)\b",
    re.IGNORECASE,
)


def _sentence_containing(text: str, start: int) -> str:
    """Return the sentence of ``text`` that contains character offset ``start``."""
    left = max(text.rfind(". ", 0, start), text.rfind("! ", 0, start), text.rfind("? ", 0, start))
    right_candidates = [i for i in (text.find(". ", start), text.find("! ", start), text.find("? ", start)) if i != -1]
    right = min(right_candidates) if right_candidates else len(text)
    return text[(left + 2 if left != -1 else 0):right + 1]


_COPY_GUARD_STOPWORDS: frozenset[str] = COPY_GUARD_STOPWORDS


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
    cited_ids: set[str] = set()
    if isinstance(claim_ledger, (list, tuple)):
        for row in claim_ledger:
            if isinstance(row, dict):
                for sid in row.get("source_fact_ids") or ():
                    if s := str(sid or "").strip():
                        cited_ids.add(s)
    bound_scale_ids = sorted(cited_ids & EXECUTIVE_SUMMARY_LEADERSHIP_SCALE_FACT_IDS)
    # One complete scale sentence is enough; a bare figure in an earlier sentence does not hide it.
    # Each sentence is judged on its first figure, so a second bare figure never counts as its outcome.
    first_success = first_failure = ""
    judged_sentences: set[str] = set()
    for scale_match in _EXEC_SUMMARY_LEADERSHIP_SCALE_RE.finditer(raw):
        sentence = _sentence_containing(raw, scale_match.start())
        if sentence in judged_sentences:
            continue
        judged_sentences.add(sentence)
        if filler := EXEC_SUMMARY_SCALE_FILLER_RE.search(sentence):
            # Padding is refused wherever it appears, whatever the other sentences say.
            return False, f"scale_sentence_filler:{filler.group(0)}"
        if _EXEC_SUMMARY_SCALE_OUTCOME_RE.search(sentence.replace(scale_match.group(0), " ")):
            first_success = first_success or f"scale_signal:{scale_match.group(0)}"
        else:
            first_failure = first_failure or f"scale_without_outcome_or_mechanism:{scale_match.group(0)}"
    if first_success:
        return True, first_success
    if first_failure:
        return False, first_failure
    if bound_scale_ids:
        return False, f"bound_scale_fact_not_surfaced:{bound_scale_ids}"
    return False, "missing_verified_leadership_scope_and_scale_proof"


def filter_executive_summary_credential_elevation_ids(
    credential_elevation_ids: tuple[str, ...] | list[str] | object = (),
) -> tuple[str, ...]:
    """Filter elevated credential IDs to executive-summary-eligible quantitative pedigree only."""
    return tuple(
        str(c).strip()
        for c in (credential_elevation_ids or ())
        if str(c).strip() and str(c).strip() not in EXEC_SUMMARY_DISALLOWED_CREDENTIAL_IDS
    )


def strip_executive_summary_aws_cert_text(text: str) -> str:
    """Strip AWS certification fragments from executive_summary evidence text (AWS stays in Certifications)."""
    cleaned = re.sub(
        r"\s*(?:\+|and|with|anchored\s+with)?\s*AWS\s+(?:Solutions\s+Architect|Certified(?:\s+[A-Za-z0-9–-]+){1,5})\s*(?:Professional|Associate|Practitioner|Specialty)?(?:\s+credentials?)?",
        "",
        str(text or ""),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\balongside\s+(?:for\s+regulated\b|with\b)", "for ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ,+")


def find_executive_summary_zero_tolerance_tokens(text: str) -> list[str]:
    """Return any system-metric, delivery-charter, or AWS cert tokens prohibited in executive_summary."""
    low = str(text or "").lower()
    return [
        tok for tok in EXECUTIVE_SUMMARY_ZERO_TOLERANCE_TOKENS
        if re.search(rf"\b{re.escape(tok)}\b", low)
    ]


_QUANT_TRIVIAL_SMALL_INTS: frozenset[str] = frozenset({"1", "2", "3", "4", "5", "6", "7", "8", "9", "10"})
_QUANT_TENURE_NUM_RE = re.compile(r"\b(\d+)\s*\+?\s*(?:years?|yrs?)\b", re.IGNORECASE)
_QUANT_TENURE_DECADE_RE = re.compile(
    r"\b(?:(?:two|three|four|five|multiple|several|over\s+a)\s+decades?|decades?\s+of)\b",
    re.IGNORECASE,
)
_QUANT_MULTI_MILLION_RE = re.compile(r"\bmulti-?million(?:-?dollar)?\b", re.IGNORECASE)
_QUANT_DOLLAR_MILLION_RE = re.compile(
    r"\$\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*(m|million|b|billion|k)?\b",
    re.IGNORECASE,
)
_QUANT_DOZENS_ORG_RE = re.compile(
    r"\b(?:dozens|hundreds|scores)\s+of\s+(?:[a-z0-9-]+\s+){0,3}"
    r"(?:enterprises?|organizations?|institutions?|firms?|clients?|carriers?|insurers?|banks?|portfolios?|programs?)\b",
    re.IGNORECASE,
)
_QUANT_MULT_FORTUNE_RE = re.compile(r"\b(?:multiple|several|numerous)\s+fortune\s+(\d+)\b", re.IGNORECASE)
_QUANT_N_PLUS_ORG_RE = re.compile(
    r"\b(\d+(?:,\d{3})*)\+\s*(?:[a-z0-9-]+\s+){0,2}"
    r"(?:organizations?|institutions?|enterprises?|firms?|clients?|carriers?|insurers?|banks?)\b",
    re.IGNORECASE,
)
_QUANT_PLUS_TOKEN_RE = re.compile(
    # No leading space: the token must fall inside the "20+ years" span the tenure rule already checked.
    r"((?:\$\s*)?\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|m|b|k)?\+)",
    re.IGNORECASE,
)
_QUANT_NUMBER_TOKEN_RE = re.compile(
    r"\$?\d[\d,]*(?:\.\d+)?(?:\s*(?:%|(?:m|b|k|tb|ms|x)\b))?",
    re.IGNORECASE,
)


def floor_1sig(value: int | float) -> int:
    """Round positive integer/float down to 1 significant digit (105->100, 33->30, 25->20)."""
    iv = int(value)
    if iv <= 0:
        return 0
    s = str(iv)
    return int(s[0] + "0" * (len(s) - 1))


def _dollar_figures_gte_2m(blob: str) -> bool:
    for m_num, m_unit in _QUANT_DOLLAR_MILLION_RE.findall(blob or ""):
        val = float(m_num.replace(",", ""))
        unit = (m_unit or "").lower()
        if unit in ("b", "billion") and val >= 0.002:
            return True
        if unit in ("m", "million") and val >= 2.0:
            return True
        if not unit and val >= 2_000_000:
            return True
    return False


def _bound_fact_blobs(
    claim_ledger: object,
    compact_facts: object,
    selected_fact_plan: object,
) -> tuple[str, bool]:
    rows: list[dict[str, object]] = []
    for src in (compact_facts, (selected_fact_plan or {}).get("facts") if isinstance(selected_fact_plan, dict) else None):
        if isinstance(src, (list, tuple)):
            rows.extend(r for r in src if isinstance(r, dict))
    if not rows:
        return "", False
    cited: set[str] = set()
    if isinstance(claim_ledger, (list, tuple)):
        for item in claim_ledger:
            if isinstance(item, dict):
                cited.update(str(s).strip() for s in (item.get("source_fact_ids") or ()) if str(s).strip())
    selected_rows = []
    for row in rows:
        keys = {
            str(row.get("fact_id") or "").strip(),
            str(row.get("role_episode_bundle_id") or "").strip(),
            *(str(c).strip() for c in (row.get("citable_ids") or ()) if str(c).strip()),
            *(str(c).strip() for c in (row.get("source_fact_ids") or ()) if str(c).strip()),
        } - {""}
        if not cited or (keys & cited):
            selected_rows.append(row)
    parts: list[str] = []
    for row in selected_rows:
        parts.append(str(row.get("claim") or row.get("claim_text") or ""))
        for field in ("verified_metrics", "metric_values"):
            vals = row.get(field)
            if isinstance(vals, (list, tuple)):
                parts.extend(str(v) for v in vals)
    return " \n ".join(parts).lower(), True


def _typed_verified_sets(
    verified_numbers: object,
    verified_corpus_lower: str,
) -> tuple[set[str], set[int], set[int], set[float], set[int], set[float]]:
    norm_tokens: set[str] = set()
    for raw in verified_numbers or ():
        tok = re.sub(r"\s+", "", str(raw or "").strip().lower()).rstrip("+,.")
        if tok:
            norm_tokens.update({tok, tok.lstrip("$")})
    plain_ints: set[int] = set()
    pct_vals: set[float] = set()
    dollar_m_vals: set[float] = set()
    for tok in norm_tokens:
        clean = tok.replace(",", "")
        if m := re.fullmatch(r"\$?(\d+(?:\.\d+)?)(m|b)", clean):
            val = float(m.group(1)) * (1000.0 if m.group(2) == "b" else 1.0)
            dollar_m_vals.add(val)
        elif m := re.fullmatch(r"(\d+(?:\.\d+)?)%", clean):
            pct_vals.add(float(m.group(1)))
        elif re.fullmatch(r"\d+", clean):
            if f"{clean}%" in norm_tokens or f"{clean}m" in norm_tokens or f"${clean}m" in norm_tokens:
                continue
            plain_ints.add(int(clean))
    for m_num, m_unit in _QUANT_DOLLAR_MILLION_RE.findall(verified_corpus_lower or ""):
        unit = (m_unit or "").lower()
        if unit in ("m", "million", "b", "billion"):
            val = float(m_num.replace(",", "")) * (1000.0 if unit in ("b", "billion") else 1.0)
            dollar_m_vals.add(val)
    allowed_plus_counts = set(plain_ints) | {floor_1sig(v) for v in plain_ints}
    allowed_plus_dollar_m = {int(v) for v in dollar_m_vals if v >= 1.0} | {floor_1sig(v) for v in dollar_m_vals if v >= 1.0}
    return norm_tokens, plain_ints, allowed_plus_counts, pct_vals, allowed_plus_dollar_m, dollar_m_vals


def find_unsupported_exec_summary_quantifiers(
    text: str,
    *,
    verified_numbers: object = (),
    verified_corpus_lower: str = "",
    claim_ledger: object = (),
    compact_facts: object = None,
    selected_fact_plan: Mapping[str, object] | None = None,
) -> list[str]:
    """Enforce Quantifier-Support Rule: exact or floor_1sig(N)+ only; ban unsupported tenure/multipliers/org stretch."""
    raw_text = str(text or "")
    corpus_low = str(verified_corpus_lower or "").lower()
    bound_blob, has_rows = _bound_fact_blobs(claim_ledger, compact_facts, selected_fact_plan)
    tenure_corpus = bound_blob if has_rows else corpus_low
    norm_tokens, plain_ints, allowed_plus_counts, pct_vals, allowed_plus_dollar_m, dollar_m_vals = _typed_verified_sets(
        verified_numbers, corpus_low
    )
    # A team size the summary shares with a role section is written exactly: its rounded "N+" floor
    # is not sanctioned (unless that floor is itself a verified number).
    shared_team_floors = {
        floor_1sig(n) for n in shared_role_scale_head_counts(selected_fact_plan) if floor_1sig(n) != n
    } - plain_ints
    failures: list[str] = []
    consumed_spans: list[tuple[int, int]] = []

    def _add_span(s: int, e: int) -> None:
        consumed_spans.append((s, e))

    def _in_consumed(s: int, e: int) -> bool:
        return any(s >= cs and e <= ce for cs, ce in consumed_spans)

    for m in _QUANT_TENURE_NUM_RE.finditer(raw_text):
        _add_span(m.start(), m.end())
        num_s = m.group(1)
        if not re.search(rf"\b{re.escape(num_s)}\s*\+?\s*(?:years?|yrs?)\b", tenure_corpus):
            failures.append(f"unsupported_tenure:{m.group(0).strip()}")
    for m in _QUANT_TENURE_DECADE_RE.finditer(raw_text):
        if "decade" not in tenure_corpus:
            failures.append(f"unsupported_tenure:{m.group(0).strip()}")

    if _QUANT_MULTI_MILLION_RE.search(raw_text):
        has_2m = _dollar_figures_gte_2m(bound_blob) if has_rows else (
            any(v >= 2.0 for v in dollar_m_vals) or _dollar_figures_gte_2m(corpus_low)
        )
        if not has_2m:
            failures.append("unsupported_multiplier:multi-million")

    org_corpus = bound_blob if has_rows else corpus_low
    for m in _QUANT_DOZENS_ORG_RE.finditer(raw_text):
        head = m.group(0).split()[0].lower()
        if head not in org_corpus:
            failures.append(f"unsupported_org_quantifier:{m.group(0).strip()}")
    for m in _QUANT_MULT_FORTUNE_RE.finditer(raw_text):
        f_tok = f"fortune {m.group(1)}"
        if f_tok not in org_corpus:
            failures.append(f"unsupported_org_quantifier:{m.group(0).strip()}")
    for m in _QUANT_N_PLUS_ORG_RE.finditer(raw_text):
        _add_span(m.start(), m.end())
        n_int = int(m.group(1).replace(",", ""))
        org_num_matches = [
            int(om.group(1).replace(",", ""))
            for om in _QUANT_N_PLUS_ORG_RE.finditer(org_corpus)
        ]
        exact_org_counts = [
            int(om.group(1).replace(",", ""))
            for om in re.finditer(r"\b(\d+(?:,\d{3})*)\+?\s+(?:[a-z0-9-]+\s+){0,2}(?:tier-?1\s+)?(?:organizations?|institutions?|enterprises?|firms?|clients?|carriers?|insurers?|banks?)\b", org_corpus)
        ]
        allowed_org = set(org_num_matches) | set(exact_org_counts) | {floor_1sig(v) for v in exact_org_counts}
        if n_int not in allowed_org:
            failures.append(f"unsupported_org_quantifier:{m.group(0).strip()}")

    for m in _QUANT_PLUS_TOKEN_RE.finditer(raw_text):
        if _in_consumed(m.start(), m.end()):
            continue
        _add_span(m.start(), m.end())
        raw_tok = m.group(1).strip()
        tok = re.sub(r"\s+", "", raw_tok.lower()).rstrip("+")
        bare = tok.lstrip("$")
        if "$" in tok:
            dm = re.fullmatch(r"\$?(\d+(?:\.\d+)?)(m|b|k)?", tok)
            if not dm:
                failures.append(f"unsupported_quantifier:{raw_tok}")
                continue
            val = float(dm.group(1).replace(",", "")) * (1000.0 if (dm.group(2) or "") == "b" else 1.0)
            if tok not in norm_tokens and bare not in norm_tokens and int(val) not in allowed_plus_dollar_m:
                failures.append(f"unsupported_quantifier:{raw_tok}")
        elif "%" in tok:
            pm = re.fullmatch(r"(\d+(?:\.\d+)?)%", bare)
            allowed_pct_plus = {int(v) for v in pct_vals} | {floor_1sig(v) for v in pct_vals}
            if bare not in norm_tokens and (not pm or int(float(pm.group(1))) not in allowed_pct_plus):
                failures.append(f"unsupported_quantifier:{raw_tok}")
        else:
            num_clean = bare.replace(",", "")
            if not num_clean.isdigit():
                if bare not in norm_tokens:
                    failures.append(f"unsupported_quantifier:{raw_tok}")
                continue
            iv = int(num_clean)
            if iv in shared_team_floors:
                failures.append(f"rounded_shared_team_size:{raw_tok}")
            elif iv not in allowed_plus_counts and num_clean not in {str(x) for x in plain_ints}:
                failures.append(f"unsupported_quantifier:{raw_tok}")

    for m in _QUANT_NUMBER_TOKEN_RE.finditer(raw_text):
        if _in_consumed(m.start(), m.end()):
            continue
        raw_tok = m.group(0).strip()
        norm = re.sub(r"\s+", "", raw_tok.lower()).rstrip("+,.")
        bare = norm.lstrip("$")
        if not bare:
            continue
        # Skip regulatory rule identifiers like "SR 11-7" or "BCBS 239" (governed by JD alignment gate).
        prefix_ctx = raw_text[max(0, m.start() - 12) : m.start()].lower()
        if re.search(r"(?:\bsr\s*11-|\bsr\s+|\bbcbs\s+)$", prefix_ctx):
            continue
        if bare in _QUANT_TRIVIAL_SMALL_INTS and not norm.startswith("$") and "%" not in norm:
            continue
        bare_clean = bare.replace(",", "")
        if norm not in norm_tokens and bare not in norm_tokens and bare_clean not in norm_tokens:
            failures.append(raw_tok)
    return failures


def evaluate_executive_summary_credential_elevation(
    text: str,
    credential_elevation_ids: tuple[str, ...] | list[str] | None = None,
) -> tuple[bool, str]:
    """Verify FSA/Columbia credential elevation without allowing AWS certification labels."""
    low = str(text or "").lower()
    aws_hits = [tok for tok in EXECUTIVE_SUMMARY_AWS_CERT_LABELS if re.search(rf"\b{re.escape(tok)}\b", low)]
    if aws_hits:
        return False, f"disallowed_aws_cert_in_executive_summary:{aws_hits}"
    ids = list(filter_executive_summary_credential_elevation_ids(credential_elevation_ids))
    if not ids:
        return True, "no_elevated_credentials_required"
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


_JD_BUDGET_OWNERSHIP_RE: re.Pattern[str] = re.compile(
    r"\b(?:own(?:s|ing)?|manag(?:e|es|ing)|accountab\w*\s+for)\s+(?:the\s+|a\s+)?(?:[\w&/-]+\s+){0,3}budgets?\b|"
    r"\bbudget\s+(?:ownership|accountability|authority)\b|\bbusiness\s+planning\b|\bp&l\s+(?:ownership|accountability|responsibility)\b",
    re.IGNORECASE,
)
_VERIFIED_DOLLAR_STEWARDSHIP_RE: re.Pattern[str] = re.compile(
    r"\$\d+(?:\.\d+)?\s*m\+?\s+(?:in\s+)?(?:cumulative\s+)?(?:sow\s+|client\s+|program\s+)?(?:portfolio|budget|p&l)\b",
    re.IGNORECASE,
)
_SUMMARY_DOLLAR_STEWARDSHIP_RE: re.Pattern[str] = re.compile(
    r"\$\d+(?:\.\d+)?\s*[mb]\+?\s+(?:[\w-]+\s+){0,2}(?:portfolio|budget|p&l)\b",
    re.IGNORECASE,
)


def evaluate_executive_summary_budget_ownership(
    text: str, jd_text: str = "", verified_corpus_lower: str = ""
) -> tuple[bool, str]:
    """When the JD asks for budget ownership and a verified dollar-stewardship fact exists, require it."""
    if not _JD_BUDGET_OWNERSHIP_RE.search(str(jd_text or "")):
        return True, "not_applicable:jd_has_no_budget_ownership_mandate"
    verified = _VERIFIED_DOLLAR_STEWARDSHIP_RE.search(str(verified_corpus_lower or ""))
    if not verified:
        return True, "not_applicable:no_verified_dollar_stewardship_fact"
    if _SUMMARY_DOLLAR_STEWARDSHIP_RE.search(str(text or "")):
        return True, "budget_ownership_surfaced"
    return False, f"jd_budget_mandate_unanswered:verified={verified.group(0)}"


def evaluate_executive_summary_altitude_x2_gates(
    *,
    resume_display_text: str,
    first_sentence: str,
    claim_ledger: object = (),
    credential_elevation_ids: tuple[str, ...] | list[str] | None = None,
    jd_text: str = "",
    verified_corpus_lower: str = "",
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
    budget_ok, budget_detail = evaluate_executive_summary_budget_ownership(resume_display_text, jd_text, verified_corpus_lower)
    jargon_hits = find_executive_summary_implementation_jargon(resume_display_text)
    zero_tol_hits = find_executive_summary_zero_tolerance_tokens(resume_display_text)
    jargon_ok = not zero_tol_hits and len(jargon_hits) <= 1
    cred_ok, cred_detail = evaluate_executive_summary_credential_elevation(resume_display_text, credential_elevation_ids)
    copy_ok, copy_sim, copy_detail = evaluate_executive_summary_template_copy_guard(first_sentence)
    return [
        _g(
            "x2_executive_summary_budget_ownership_surfaced",
            budget_ok,
            budget_detail,
            "verified dollar stewardship surfaced when the JD asks for budget/P&L ownership",
            None if budget_ok else f"{budget_detail}. The JD asks for budget ownership: state the verified dollar figure once in plain words that keep what it measures (e.g. 'stewarded $[X]M+ in contracted client work' for statement-of-work value), never 'SOW' or charter counts.",
        ),
        _g(
            "x2_executive_summary_leadership_scope_present",
            scale_ok,
            scale_detail,
            "verified leadership-scale proof (headcount/$M+ IP-led or partner-derived revenue/practice scale)",
            None if scale_ok else f"{scale_detail}. State verified leadership scale AND, in the same sentence, how it was run or one verified outcome (e.g. '[N] engineers ... cutting X by [P]%' / '... a $[X]M+ portfolio with zero escalations'); no bare headcount or 'with sustained ... discipline' filler.",
        ),
        _g(
            "x2_executive_summary_implementation_jargon_cap",
            jargon_ok,
            zero_tol_hits or jargon_hits or "clean",
            "0 system-metric/SOW/charter/AWS-cert tokens and <= 1 plumbing noun",
            None if jargon_ok else f"implementation_jargon_hits={jargon_hits} zero_tol={zero_tol_hits}. Elevate prose to C-suite strategy, governance, and commercial outcomes.",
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
    "COMPETENCY_GROUNDING_FRAME_WORDS",
    "APPROVED_HEADLINE_SENIORITY_PREFIXES",
    "APPROVED_HEADLINE_VALUE_PROP_ANCHORS",
    "COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS",
    "COMPETENCIES_TERM_MAX_WORDS",
    "COMPETENCY_ECHO_MIN_NEW_WORD_SHARE",
    "COMPETENCY_ECHO_NEUTRAL_WORDS",
    "COMPETENCY_ECHO_RULE",
    "COMPETENCY_ENGINE_COMPONENT_PHRASES",
    "COMPETENCY_GROUNDING_PREFIX_LEN",
    "COMPETENCY_MAX_CONTENT_WORD_REPEAT",
    "COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE",
    "COMPETENCY_REPETITION_STOPWORDS",
    "COMPETENCY_SIGNATURE_TERM_RULE_TEMPLATE",
    "COMPETENCY_INTERNAL_NAME_RULE",
    "COMPETENCY_SLASH_RULE",
    "RESERVED_RESULTS_KEY",
    "reserved_results",
    "slot_business_outcome",
    "slot_own_intent",
    "slot_own_signals",
    "COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES",
    "COMPETENCY_PLAIN_TERM_RULE",
    "COMPETENCY_SIBLING_PHRASE_RULE",
    "COMPETENCY_TERM_EVIDENCE_RULE",
    "COMPETENCIES_TERM_MIN_WORDS",
    "COMPETENCIES_CATEGORY_COUNT_MAX",
    "COMPETENCIES_CATEGORY_COUNT_MIN",
    "COMPETENCIES_TERMS_PER_CATEGORY_MAX",
    "COMPETENCIES_TERMS_PER_CATEGORY_MIN",
    "competencies_shape_rule",
    "competencies_term_word_rule",
    "competency_qualifying_phrases",
    "competency_shared_qualifying_phrases",
    "competency_signature_term_rule",
    "EXEC_SUMMARY_DISALLOWED_CREDENTIAL_IDS",
    "EXEC_SUMMARY_HUMAN_ROLE_NOUNS",
    "EXEC_SUMMARY_HUMAN_ROLE_NOUN_RE",
    "EXEC_SUMMARY_INANIMATE_SUBJECT_OPENERS",
    "EXEC_SUMMARY_INANIMATE_SUBJECT_OPENER_RE",
    "EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS",
    "EXEC_SUMMARY_LEAD_PHRASE_ROLE_NOUN_WINDOW_WORDS",
    "EXEC_SUMMARY_LEAD_PHRASE_STARTERS",
    "EXEC_SUMMARY_LEAD_VERBS",
    "EXEC_SUMMARY_LEAD_VERBS_NOT_SHOWN",
    "EXEC_SUMMARY_LEAD_VERB_FORMS",
    "EXEC_SUMMARY_ROLE_NOUN_WINDOW_WORDS",
    "EXECUTIVE_SUMMARY_AWS_CERT_LABELS",
    "EXECUTIVE_SUMMARY_CREDENTIAL_SURFACE_MARKERS",
    "EXECUTIVE_SUMMARY_IMPLEMENTATION_JARGON_TOKENS",
    "EXECUTIVE_SUMMARY_LEADERSHIP_SCALE_FACT_IDS",
    "EXECUTIVE_SUMMARY_TEMPLATE_COPY_BAIT_OPENERS",
    "EXECUTIVE_SUMMARY_ZERO_TOLERANCE_TOKENS",
    "BULLET_SIBLING_FIGURES_KEY",
    "ING_NOUN_SENSE_WORDS",
    "PARTICIPIAL_CLAUSE_OPENERS",
    "EXPERIENCE_CLICHE_OPENER_VERBS",
    "EXPERIENCE_STRONG_ACTION_VERBS",
    "EXPERIENCE_WEAK_ACTION_VERBS",
    "HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS",
    "HEADLINE_EXECUTIVE_ABSTRACTION_RE",
    "HEADLINE_FORBIDDEN_PLUMBING_LABELS",
    "HEADLINE_PILLAR_FRAME_WORDS",
    "HEADLINE_PILLAR_GENERIC_ONLY_MIN_SUPPORTED_WORDS",
    "HEADLINE_PILLAR_GENERIC_WORDS_SHOWN",
    "HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS",
    "HEADLINE_PILLAR_GROUNDING_RULE",
    "HEADLINE_PILLAR_MAX_WORDS",
    "headline_pillar_can_hold",
    "HEADLINE_PILLAR_MIN_WORDS",
    "HEADLINE_PILLAR_NAMING_RULE",
    "HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS",
    "HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS",
    "INFLATED_HEADLINE_JOB_TITLE_RE",
    "NARRATIVE_AUTHORITY_SIGNALS",
    "NARRATIVE_CONSULTING_PHRASES",
    "NARRATIVE_STRONG_VERBS",
    "NARRATIVE_WEAK_VERBS",
    "HEADLINE_LEAD_MAX_WORDS",
    "HEADLINE_LEAD_MIN_WORDS",
    "HEADLINE_NO_HYPHEN_RULE",
    "HEADLINE_PIPE_SEPARATORS",
    "HEADLINE_SEGMENT_COUNT",
    "headline_hyphenated_words",
    "headline_words",
    "HEADLINE_PILLAR_STATEMENT_GATE_ID",
    "HEADLINE_PILLAR_STATEMENT_KEY",
    "HEADLINE_PILLAR_STATEMENT_RULE",
    "evaluate_executive_summary_altitude_x2_gates",
    "evaluate_executive_summary_credential_elevation",
    "evaluate_executive_summary_budget_ownership",
    "evaluate_executive_summary_leadership_scope",
    "evaluate_executive_summary_template_copy_guard",
    "executive_summary_s1_opener_rule",
    "executive_summary_sentence_human_agency",
    "executive_summary_sentence_opener_rule",
    "filter_executive_summary_credential_elevation_ids",
    "find_executive_summary_implementation_jargon",
    "find_executive_summary_zero_tolerance_tokens",
    "find_unsupported_exec_summary_quantifiers",
    "floor_1sig",
    "headline_pillar_contract_block",
    "headline_pillar_revision_rule",
    "headline_pillar_word_range_rule",
    "strip_executive_summary_aws_cert_text",
    "sanitize_allocated_skill_concept_hint",
    "validate_headline_value_prop_segment1",
]


# Structural nouns that frame a competency term rather than assert a capability. The competencies
# grounding gate (validators/competencies_x2.py) does not require lexical evidence for them.
COMPETENCY_GROUNDING_FRAME_WORDS: frozenset[str] = frozenset({
    "design", "designs", "architecture", "architectures", "management", "framework",
    "frameworks", "system", "systems", "strategy", "strategies", "solution", "solutions",
    "approach", "approaches", "capability", "capabilities", "program", "programs",
    "based", "driven", "led", "across", "using", "via", "within", "end",
})


# Cross-section detail ownership (C0 slice key ``detail_ownership``, decided once from the frozen
# allocation by ``c0/allocation/detail_ownership.py``). Each direction has one prompt block and one
# X2 gate, defined here so the writer and its validator share them
# (INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY): the executive summary must not state a detail another
# section owns nor restate locked resume text; a role section must not state a detail the summary
# owns. A detail is a signature term, a figure (percentages with their context), or a zero outcome.
DETAIL_OWNERSHIP_SLICE_KEY = "detail_ownership"
EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID = "x2_exec_summary_no_other_section_detail"
ROLE_SECTION_RESERVED_DETAIL_GATE_ID = "x2_role_section_no_summary_owned_detail"
# A summary sentence restates locked text when this share of its word 3-grams appears in the
# locked sentences it was given AND it shares at least this many distinct 3-grams with them.
# Archived runs: every sentence rewording the locked early-career bullet scored 0.235 to 0.35 and
# shared 4 to 7 distinct 3-grams; brief mentions inside longer sentences scored at most 0.08 (2
# shared); all other summary sentences 0.0. The count floor keeps a short sentence that shares
# one generic phrase ("enterprise AI platforms") from failing on share alone.
LOCKED_COPY_NGRAM_SIZE = 3
LOCKED_COPY_MAX_SENTENCE_NGRAM_SHARE = 0.15
LOCKED_COPY_MIN_SHARED_NGRAMS = 3
# What a writer does instead of stating a detail another section owns. Run 304bc3cfe5fd: told to
# "describe that work generically", the summary replaced "11 core workstreams" with a scope no
# fact states ("its enterprise AI and analytics portfolio") and failed claim entailment.
RESERVED_DETAIL_INSTEAD = (
    "Instead, keep the rest of that fact as the evidence states it and leave the detail out; do not "
    "replace it with another number, count, scope, or name that no verified fact states."
)
# Head nouns that make a counted phrase a duration ("15 years"), not a counted detail.
DETAIL_COUNT_DURATION_HEADS: frozenset[str] = frozenset({
    "seconds", "minutes", "hours", "days", "weeks", "months", "quarters", "years", "decades",
})

# Role scope: the people a role led. It is a different kind of statement from an achievement: the
# role-narrative judge asks whether "role title, remit, team scope, and dates" are entailed and
# whether the sentence "establishes clear scope". The role's narrative says who the role led:
#   * a narrative whose own facts state a people count or a team's growth is told to name who the
#     role led, and ``ROLE_SCOPE_GATE_ID`` checks that it does;
#   * when one of those facts is also allocated to the executive summary, the summary previews the
#     role's team size and the narrative backs it up: the team size (the led group's head count,
#     below) is shared between the summary and that one narrative, once each, and every other
#     detail the summary owns stays out of the narrative (the reserved-detail gate), its charter or
#     program counts and its budget, portfolio, or SOW money included. The narrative still words
#     the fact its own way: apart from the shared team-size phrase, no run of more than
#     ``ROLE_SCOPE_MAX_SHARED_WORD_RUN`` consecutive words of that fact is reused.
# Operator decision of 12/22/2026: the summary tells the Unify team ("grown from 8 to 28, with $22M revenue") and
# the 105-person team appears only in the Slalom section (``summary_leadership_claim``). It replaces the decision on
# run ea8f794a4f80 that kept the 105 in the summary. The sharing rule is unchanged: the team size the summary tells
# may appear in the summary and in that job's own section, nowhere else.
# The whole-resume reviewer allows exactly that pair (``role_scale_echo_rule``); the deterministic
# checks allow it in that narrative (``role_scope_gates``) and keep failing every other repeat (the
# reserved-detail gates in every other section, and the overlap engine for money figures).
# Archived judged resumes (11 final texts with coherence verdicts): every resume both judges passed
# shares at most a 4-word run between its summary and any role section ("regulated banking and
# insurance"); the two both judges failed repeat "with zero red escalations" and "11 core
# workstreams". Run 89fb00004417 shows the cost of sharing more than the team size: told to back up
# "105 software engineers", "33 enterprise AI charters", "$25M" and "26 embedded co-delivery
# charters" in one sentence, every Slalom narrative draft failed the role judge for packed,
# filler-voiced scope ("led 105 software engineers, data leaders included, ... across a cumulative
# $25M+ statement-of-work portfolio").
ROLE_SCOPE_SLICE_KEY = "role_scope"
ROLE_SCOPE_GATE_ID = "x2_role_narrative_states_role_scope"
ROLE_SCOPE_MAX_SHARED_WORD_RUN = 4
# How every role narrative that gets ROLE_SCOPE names the group it led. Review of run 2186a600ca45
# found the IBM narrative hanging a mechanism off its team phrase (a "team with <mechanism>" build),
# which reads as a stitched fact list; the Slalom narrative's "Directed 105 software engineers and data
# leaders serving an energy and utility company, with a mandate to ..." keeps the group in its own
# clause and passed. Whom the group served is said once: run 49's narrative copied that wording from this
# rule's own example while the summary named the same client beside the same team size, and the two
# sentences read as one (overlap 0.405 against a 0.35 limit; 0.314 without those words).
ROLE_SCOPE_TEAM_CLAUSE_RULE: str = (
    "Name the group as the object of a leading verb ('led', 'directed', 'managed', 'built') in a clause "
    "of its own, and end that clause at the group: never hang another fact, system, control or result "
    "off the team phrase ('a 20-member team with model lineage controls' and 'a team that enforced "
    "release gates' are wrong). State anything else after a comma or in another clause ('..., with a "
    "mandate to ...', '... and held that work to ...')."
)
# The same rule for a group whose growth the sentence tells: the clause ends at the growth, not at the group.
ROLE_SCOPE_TEAM_GROWTH_CLAUSE_RULE: str = (
    "Tell the group and its growth together in a clause of its own, and end that clause at the growth: never "
    "hang another fact, system, control or result off it. State anything else after a comma or in another "
    "clause ('..., with a mandate to ...', '... and held that work to ...')."
)
# Whether words saying whom or where the group served may follow the team phrase.
ROLE_SCOPE_TEAM_SETTING_OWN_RULE: str = (
    "Words that only say whom or where the group served may follow it ('... serving <the clients the facts "
    "name>', '... across <the regions the facts name>')."
)
ROLE_SCOPE_TEAM_SETTING_SHARED_RULE: str = (
    "The executive summary already pairs this team size with whom the team served and what it managed, so do "
    "not say that again: put nothing after the group about its client, its client's industry or what the team "
    "managed, and pair the team size with this role's other work, from the other facts allocated to this section."
)
# Plural head nouns that make a counted phrase a count of people ("105 software engineers"). The
# led group runs on over the people nouns coordinated with it ("105 software engineers and data
# leaders": ``resume_details.role_scope_statements``), so the writer is given the whole group the
# fact names; run 89fb00004417's writer, given only "105 software engineers", either overstated the
# group or garbled the rest of it ("data leaders included").
ROLE_SCOPE_PEOPLE_HEADS: frozenset[str] = frozenset({
    "engineers", "developers", "architects", "scientists", "analysts", "technologists", "specialists",
    "practitioners", "consultants", "professionals", "leaders", "managers", "directors", "employees",
    "associates", "members", "reports", "actuaries", "researchers", "designers",
})
# Nouns that name a led group; with a people head they are how a sentence says who a role led.
ROLE_SCOPE_GROUP_NOUNS: frozenset[str] = frozenset({
    "team", "teams", "organization", "organizations", "organisation", "organisations", "workforce",
    "headcount", "staff", "people",
})
# A hyphenated group size also says who a role led: "a 20-member distributed global team", "a
# 12-person engineering organization", "a 40-engineer practice team". The size unit is one of these;
# up to three modifiers and a group noun follow it (``resume_details.role_scope_statements``). Run
# 519a2dfdd69d: the IBM role's one team-size fact ("20-member distributed global team") was
# unreadable as scope, so the IBM narrative was never told who the role led and the role judge
# answered remit_and_mandate_framing NO.
ROLE_SCOPE_HYPHEN_SIZE_UNITS: frozenset[str] = frozenset(
    {"member", "person", "people", "strong"}
    | {head[:-3] + "y" if head.endswith("ies") else head[:-1] for head in ROLE_SCOPE_PEOPLE_HEADS}
)

# How the evidence relates the role to a group it names (``resume_details.role_scope_relations``).
# Run a7df330a02c9 (run 44), ibm_narrative: the scope metric reads "technical discovery-to-architecture
# handoffs directed across a 20-member distributed global team spanning EMEA, APAC, and North
# America"; the role directed handoffs across the team and is nowhere said to have led it. Told only
# "who it led: 20-member distributed global team" and to make the group "the object of a leading
# verb", the writer wrote "managed a 20-member distributed global team" and the claim judge answered
# narrative_episode_grounding NO (HALLUCINATED_FACT); run 41 drew "leading a 20-member distributed
# global team". The relation is read from the evidence's own words, in the clause that names the
# group:
#   * leads: the group is the object of a leading verb ("Led 105 software engineers", "scaled the
#     engineering organization from 8 to 28") or follows a leadership noun and a link word
#     ("Leadership of 105 ...");
#   * guides: the group is the object of a guiding verb (``ROLE_SCOPE_GUIDING_VERB_BASES``:
#     "guiding a 20-member distributed sales team"), which says the role guided it, not that it led it;
#   * linked: another link word reaches the group ("handoffs directed across a 20-member ... team");
#   * unstated: nothing in the clause governs the group ("105 engineers spanning 33 charters").
# A group's relation is the strongest any of its evidence states (leads > guides > linked >
# unstated). The evidence includes the verified source facts an approved scope metric cites when they
# name the same group (same figure and group noun): run 44's IBM scope metrics cite the source fact
# "... guiding a 20-member distributed sales team", so that team is guided (operator decision on run
# a7df330a02c9: the role "guided" the team, never "led" or "managed" it). The writer gets the relation
# in the evidence's words; a narrative names a guided, linked or unstated group with that relation and
# never as a group the role led, and ``ROLE_SCOPE_GATE_ID`` fails a sentence that makes such a group
# the object of a leading verb other than the evidence's own guiding verb, or of a leadership noun. A
# relation the evidence states as leadership is unchanged.
ROLE_SCOPE_RELATION_LEADS = "leads"
ROLE_SCOPE_RELATION_GUIDES = "guides"
ROLE_SCOPE_RELATION_LINKED = "linked"
ROLE_SCOPE_RELATION_UNSTATED = "unstated"
# Leading verbs, base form -> every form; the first form is the one prompts show.
ROLE_SCOPE_LEADING_VERB_FORMS: dict[str, tuple[str, ...]] = {
    "lead": ("led", "lead", "leads", "leading"),
    "manage": ("managed", "manage", "manages", "managing"),
    "direct": ("directed", "direct", "directs", "directing"),
    "head": ("headed", "head", "heads", "heading"),
    "run": ("ran", "run", "runs", "running"),
    "oversee": ("oversaw", "oversee", "oversees", "overseeing", "overseen"),
    "supervise": ("supervised", "supervise", "supervises", "supervising"),
    "build": ("built", "build", "builds", "building"),
    "scale": ("scaled", "scale", "scales", "scaling"),
    "grow": ("grew", "grow", "grows", "growing", "grown"),
    "steer": ("steered", "steer", "steers", "steering"),
    "guide": ("guided", "guide", "guides", "guiding"),
    "mentor": ("mentored", "mentor", "mentors", "mentoring"),
    "coach": ("coached", "coach", "coaches", "coaching"),
    "coordinate": ("coordinated", "coordinate", "coordinates", "coordinating"),
    "orchestrate": ("orchestrated", "orchestrate", "orchestrates", "orchestrating"),
    "mobilize": ("mobilized", "mobilize", "mobilizes", "mobilizing"),
    "assemble": ("assembled", "assemble", "assembles", "assembling"),
    "hire": ("hired", "hire", "hires", "hiring"),
    "recruit": ("recruited", "recruit", "recruits", "recruiting"),
    "command": ("commanded", "command", "commands", "commanding"),
}
ROLE_SCOPE_LEADING_VERBS: frozenset[str] = frozenset(
    form for forms in ROLE_SCOPE_LEADING_VERB_FORMS.values() for form in forms
)
# Each leading-verb form -> its base ("guiding" -> "guide").
ROLE_SCOPE_LEADING_VERB_BASE: dict[str, str] = {
    form: base for base, forms in ROLE_SCOPE_LEADING_VERB_FORMS.items() for form in forms
}
# Leading verbs that guide a group without leading it: evidence that makes a group their object
# relates the role to it as ``ROLE_SCOPE_RELATION_GUIDES``, and a narrative may use that verb, and no
# other leading verb, for the group.
ROLE_SCOPE_GUIDING_VERB_BASES: frozenset[str] = frozenset({"guide", "mentor", "coach", "coordinate"})
ROLE_SCOPE_GUIDING_VERBS: frozenset[str] = frozenset(
    form for base in ROLE_SCOPE_GUIDING_VERB_BASES for form in ROLE_SCOPE_LEADING_VERB_FORMS[base]
)
# Nouns that make the role the group's leader when a link word joins them to it ("leadership of",
# "head of", "manager for").
ROLE_SCOPE_LEADERSHIP_NOUNS: frozenset[str] = frozenset({
    "leadership", "leader", "lead", "head", "manager", "management", "director", "supervisor",
    "supervision", "oversight",
})
# Link words that reach a group without leading it: the role's work ran across, with, or for it.
ROLE_SCOPE_RELATION_LINKS: frozenset[str] = frozenset({
    "across", "with", "alongside", "among", "amongst", "through", "throughout", "within", "for", "to",
    "of", "between", "via", "inside", "beside", "spanning",
})
# Words between a governing word and the group that change nothing ("led a ...", "across the ...").
ROLE_SCOPE_GROUP_DETERMINERS: frozenset[str] = frozenset({
    "a", "an", "the", "its", "their", "his", "her", "our", "one", "each", "every", "this", "that",
})
# Past participles without "-ed" that name the work in a linked clause ("handoffs run across a team"):
# the evidence's verb for that clause (``resume_details.role_scope_relations``).
ROLE_SCOPE_IRREGULAR_PARTICIPLES: frozenset[str] = frozenset({
    "led", "ran", "run", "built", "grew", "grown", "drove", "driven", "held", "oversaw", "overseen", "set",
    "spun", "took", "taken", "won", "brought", "made", "kept",
})
# At most this many modifiers stand between the governing word and a group noun ("directed a
# distributed global team": two).
ROLE_SCOPE_RELATION_MAX_MODIFIERS = 3

# Operator rulings on how one role relates to every team or group of people its sections name,
# whatever the plan carries. Run a7df330a02c9 (run 44): the saved IBM plan carried no role-scope
# relation, so the role-scope gate had nothing to compare and passed "directed a 20-member
# distributed global team"; the evidence says the role guided that team and directed handoffs
# across it, and the operator ruled (12/20) that IBM team work is "guided", never "led",
# "managed" or "directed". Each ruling covers every section whose id starts with its prefix; the
# writer rule (``employer_team_relation_rule``) and the X2 gate (``employer_team_relation_gates``)
# both read it, so the writer is told exactly what the gate fails.
class EmployerTeamRelationRuling(NamedTuple):
    section_prefix: str
    allowed_verb_bases: tuple[str, ...]


EMPLOYER_TEAM_RELATION_RULINGS: tuple[EmployerTeamRelationRuling, ...] = (
    EmployerTeamRelationRuling(section_prefix="ibm_", allowed_verb_bases=("guide",)),
)
EMPLOYER_TEAM_RELATION_GATE_ID = "x2_employer_team_relation_ruling"

# The one figure a summary-allocated fact shares with its own role narrative is the role's team
# size: the led group's head count, as a role-scope statement words it (a count of people with the
# whole group, "105 software engineers and data leaders", or a led group's growth, "engineering
# organization from 8 to 28"). Charter, program, workstream, and pod counts, budget, portfolio,
# and SOW money, and every achievement keep one owner, the summary.
# Detail-ownership payload key, on the executive summary's slice and on the role narrative's: the
# team size of a summary-allocated fact that its own role narrative may restate. Each entry is a
# row (key: a ``count:`` detail key, or ``scope:<statement>`` for a growth; context; label, the
# statement) plus ``section_id``, the one role section allowed to restate it.
SHARED_ROLE_SCALE_KEY = "shared_role_scale"
ROLE_SCALE_SHARE_RULE = "role_scale_shared_with_own_role_narrative"


# Detail-ownership payload key, on a role's bullets slice: the results the executive summary tells of work these
# bullets also cover. Each entry names the bullets (``claim_unit_ids``), their role episode (``root_id``), the
# bullets' own result, and the ``statements`` that tell the summary's one.
RESERVED_RESULTS_KEY = "reserved_results"


def reserved_results(section_plan: Any) -> list[dict[str, Any]]:
    """The results the executive summary tells that this bullets slice must leave to it ([] when none)."""
    from collections.abc import Mapping

    ownership = section_plan.get(DETAIL_OWNERSHIP_SLICE_KEY) if isinstance(section_plan, Mapping) else None
    rows = ownership.get(RESERVED_RESULTS_KEY) if isinstance(ownership, Mapping) else None
    return [dict(row) for row in rows or () if isinstance(row, Mapping) and row.get("statements")]


def slot_business_outcome(section_plan: Any, root_id: str, outcome: str) -> str:
    """The result a bullet slot is shown for its role episode: its own one when the episode's is the summary's."""
    for row in reserved_results(section_plan):
        if row.get("root_id") == root_id and outcome.strip() in row["statements"]:
            return str(row.get("own_result") or "")
    return outcome


# A scope signal tells a reserved result when at least this share of its content words is in the reserved
# statements and more of them than in the bullet's own result ("Automated compliance reviews and regulatory
# submissions using governed LLM document intelligence": 8 of 9). The redraft took its clause from that signal.
RESERVED_RESULT_SIGNAL_SHARE = 0.75
_RESULT_FIGURE_RE = re.compile(r"\$?\d[\d,.]*\d?[%MBKx]?")


def slot_own_signals(section_plan: Any, root_id: str, signals: Any) -> list[str]:
    """The role episode's scope signals a bullet slot is shown: those that tell the summary's result are left out."""
    from apps_rg.runtime.quality.text_units import extract_content_stems

    shown = [str(signal) for signal in signals or ()]
    for row in reserved_results(section_plan):
        if row.get("root_id") != root_id:
            continue
        told = set(extract_content_stems(" ".join(row["statements"])))
        own = set(extract_content_stems(str(row.get("own_result") or "")))
        shown = [
            signal
            for signal in shown
            if len((words := set(extract_content_stems(signal))) & told) < RESERVED_RESULT_SIGNAL_SHARE * len(words)
            or len(words & own) >= len(words & told)
        ]
    return shown


def slot_own_intent(section_plan: Any, root_id: str, intent: Any) -> str:
    """The role episode's intent line a bullet slot is shown, without a clause that offers a reserved result's figure."""
    clauses = str(intent or "").split("; ")
    for row in reserved_results(section_plan):
        if row.get("root_id") != root_id:
            continue
        own = set(_RESULT_FIGURE_RE.findall(str(row.get("own_result") or "")))
        figures = set(_RESULT_FIGURE_RE.findall(" ".join(row["statements"]))) - own
        clauses = [clause for clause in clauses if not figures & set(_RESULT_FIGURE_RE.findall(clause))]
    return "; ".join(clauses)


def _reserved_results_prompt_block(section_plan: Any) -> str:
    rows = reserved_results(section_plan)
    if not rows:
        return ""
    lines = [
        "\n\n<RESULTS_TOLD_BY_EXECUTIVE_SUMMARY>",
        "The executive summary already tells one result of work these bullets also cover. That result belongs to "
        "the summary: do not retell it, neither with its figure nor in words alone, even where a verified fact "
        "states it, and leave out the work whose only stated result it is. Tell the bullet's own result and the work "
        "that produced it.",
    ]
    for row in rows:
        lines.append(
            f"- {', '.join(row.get('claim_unit_ids') or ())}: its own result is \"{row.get('own_result')}\"; leave to the "
            "summary: " + " / ".join(f'"{s}"' for s in row["statements"])
        )
    return "\n".join([*lines, "</RESULTS_TOLD_BY_EXECUTIVE_SUMMARY>"])


def _detail_ownership_payload(section_plan: Any) -> tuple[bool, list[Any], list[str]]:
    """(is executive summary, reserved details, locked sentences) from a C0 section slice.

    The competencies payload is not a role section's: its details are left out of the evidence the
    Skills writer is shown (``detail_ownership.competencies_writer_text``), so the summary and
    role-section prompt blocks and gates read nothing from it.
    """
    from collections.abc import Mapping

    payload = section_plan.get(DETAIL_OWNERSHIP_SLICE_KEY) if isinstance(section_plan, Mapping) else None
    if not isinstance(payload, Mapping) or str(payload.get("section_id") or "") == "competencies":
        return False, [], []
    from apps_rg.runtime.quality.resume_details import ResumeDetail

    details = [d for raw in payload.get("reserved_details") or () if (d := ResumeDetail.from_mapping(raw)) is not None]
    sentences = [s for raw in payload.get("locked_copy_sentences") or () if (s := " ".join(str(raw).split()))]
    return str(payload.get("section_id") or "") == "executive_summary", details, sentences


def shared_role_scale_entries(section_plan: Any) -> list[dict[str, Any]]:
    """Team sizes a C0 slice shares between the executive summary and one role narrative.

    On the summary's slice: every team size, each with the ``section_id`` allowed to restate it. On
    a role narrative's slice: the team size that narrative may state. Empty for every other slice.
    """
    from collections.abc import Mapping

    ownership = section_plan.get(DETAIL_OWNERSHIP_SLICE_KEY) if isinstance(section_plan, Mapping) else None
    rows = ownership.get(SHARED_ROLE_SCALE_KEY) if isinstance(ownership, Mapping) else None
    return [
        dict(row)
        for row in rows or ()
        if isinstance(row, Mapping) and str(row.get("label") or "").strip() and str(row.get("section_id") or "").strip()
    ]


# A team size the summary shares with a role section is written exactly as the evidence states it
# in both places: it has no one-significant-digit "N+" lower bound. Run 519a2dfdd69d (run 40): the
# summary wrote "Led 100+ software engineers and data leaders" while the Slalom narrative wrote
# "105 software engineers and data leaders", the same team two ways. Since the operator decision of
# 12/22/2026 the shared size is the Unify team's growth from 8 to 28. Every other figure keeps its rules.
def _shared_entry_head_counts(row: Any) -> tuple[int, ...]:
    from collections.abc import Mapping

    if not isinstance(row, Mapping):
        return ()
    found: list[int] = []
    for raw in re.findall(r"\d[\d,]*", f"{row.get('key') or ''} {row.get('label') or ''}"):
        value = int(raw.replace(",", ""))
        if value >= 2 and value not in found:
            found.append(value)
    return tuple(found)


def shared_role_scale_head_counts(section_plan: Any) -> frozenset[int]:
    """Head counts of the team sizes a C0 slice shares between the summary and one role section."""
    return frozenset(n for row in shared_role_scale_entries(section_plan) for n in _shared_entry_head_counts(row))


def shared_team_size_rounded_forms(count: int) -> tuple[str, ...]:
    """Rounded or lower-bound renderings of a shared head count that a writer must not use."""
    floor = floor_1sig(count)
    return (f"{floor}+", f"over {floor}", f"more than {floor}")


def shared_growth_examples(group: str, low: int, high: int) -> str:
    """Two natural sentences for a led group's growth; every check of the lane accepts either.

    "Directed an organization that grew from 8 to 28" is not one of them: ``NARRATIVE_WORK_BINDING_RULE`` refuses it.
    """
    return (
        f'"grew the {group} from {low} to {high} people" or '
        f'"directed the {group} as it grew from {low} to {high} people"'
    )


def narrative_figure_rule(section_plan: Any) -> str:
    """How many figures a role narrative's rewrite may state: none, except a team size its plan shares."""
    labels = [f'"{str(row["label"]).strip()}"' for row in shared_role_scale_entries(section_plan)]
    if not labels:
        return "zero digits/$/%"
    return f"no digits, $ or % except the head counts of the team size its plan gives it ({' or '.join(labels)})"


def shared_team_size_exact_rule(section_plan: Any) -> str:
    """The sentence telling a writer how to state each shared team size ("" when none is shared).

    A head count is written as the evidence words it. A growth is told in an ordinary sentence with both
    figures: "write 'engineering organization from 8 to 28' exactly" beside "end the clause at the group"
    produced "Directed Unify Consulting's engineering organization from 8 to 28", which both judges refused.
    """
    from apps_rg.runtime.quality.resume_details import shared_growth_parts

    rules: list[str] = []
    for row in shared_role_scale_entries(section_plan):
        counts = _shared_entry_head_counts(row)
        if not counts:
            continue
        forms = [f'"{form}"' for n in counts for form in shared_team_size_rounded_forms(n)]
        if growth := shared_growth_parts(row["label"]):
            group, low, high = growth
            rules.append(
                f"tell the growth of the {group} as an ordinary sentence with a growth verb and both head counts, "
                f'such as {shared_growth_examples(group, low, high)}; a range hung on a verb that does not say it '
                f'grew ("directed the {group} from {low} to {high}") is wrong, and so is a rounded or lower-bound '
                f"form ({', '.join(forms)})"
            )
            continue
        rules.append(
            f'write "{str(row["label"]).strip()}" exactly as the evidence states it, with the head count '
            f"{' and '.join(str(n) for n in counts)} and never a rounded or lower-bound form ({', '.join(forms)})"
        )
    if not rules:
        return ""
    return (
        "A team size the executive summary and one role section both state carries the same head counts in both: "
        + "; ".join(rules)
        + '. The one-significant-digit "N+" lower bound other figures may use never applies to a shared team size.'
    )


def executive_summary_lower_bound_rule() -> str:
    """The summary system prompt's lower-bound rule (the ``{lower_bound_rule}`` template slot)."""
    return (
        "Derived lower bounds are strictly limited to exact verified numbers rounded down to 1 significant digit "
        '($22M -> $20M+; "multi-million" only when a bound >= $2M dollar figure exists in claim_ledger / '
        "VERIFIED_FACTS_JSON). A team size this summary shares with a role section (SHARED_TEAM_SIZE) has no "
        "lower bound: write its head count exactly as the evidence states it."
    )


def executive_summary_number_rewrite_rule(selected_fact_plan: Any) -> str:
    """The summary rewrite turn's line on numbers, after a number or claim-binding check failed."""
    shared = shared_team_size_exact_rule(selected_fact_plan)
    return (
        "Every number in a claim must equal a verified figure or its sanctioned one-significant-digit 'N+' floor "
        "($25M+ -> $20M+); no other rounding, approximation or unit change."
        + (f" {shared}" if shared else "")
    )


def _shared_team_size_summary_block(section_plan: Any) -> str:
    rule = shared_team_size_exact_rule(section_plan)
    if not rule:
        return ""
    sections = ", ".join(dict.fromkeys(str(row["section_id"]) for row in shared_role_scale_entries(section_plan)))
    return (
        "\n\n<SHARED_TEAM_SIZE>\n"
        f"The executive summary previews a role's team size that its own section ({sections}) states too. {rule}\n"
        "</SHARED_TEAM_SIZE>"
    )


def _role_scope_payload(section_plan: Any) -> tuple[list[str], list[str], list[str], list[str]]:
    """(who the role led; sentences of those facts the summary is built on; their team sizes the
    narrative must not restate; the team size it shares with the summary)."""
    from collections.abc import Mapping

    ownership = section_plan.get(DETAIL_OWNERSHIP_SLICE_KEY) if isinstance(section_plan, Mapping) else None
    payload = ownership.get(ROLE_SCOPE_SLICE_KEY) if isinstance(ownership, Mapping) else None
    if not isinstance(payload, Mapping):
        return [], [], [], []
    led = [u for raw in payload.get("led") or () if (u := " ".join(str(raw).split()))]
    shared = [s for raw in payload.get("summary_fact_sentences") or () if (s := " ".join(str(raw).split()))]
    summary_statements = [
        str(row.get("statement") or "")
        for row in payload.get("statements") or ()
        if isinstance(row, Mapping)
        and row.get("allocated_to_summary") is True
        and row.get("shared_with_summary") is not True
        and row.get("statement")
    ]
    scale = [str(row["label"]).strip() for row in shared_role_scale_entries(section_plan)]
    return (led, shared, summary_statements, scale) if led else ([], [], [], [])


def role_scope_relation_rows(section_plan: Any) -> list[dict[str, Any]]:
    """Each group a role narrative's facts name, with the relation the facts state and the evidence
    words the writer is given for it (``ROLE_SCOPE_RELATION_*``). Empty for a payload that carries
    no relation, which keeps the plain who-it-led wording."""
    from collections.abc import Mapping

    ownership = section_plan.get(DETAIL_OWNERSHIP_SLICE_KEY) if isinstance(section_plan, Mapping) else None
    payload = ownership.get(ROLE_SCOPE_SLICE_KEY) if isinstance(ownership, Mapping) else None
    if not isinstance(payload, Mapping):
        return []
    kinds = (ROLE_SCOPE_RELATION_LEADS, ROLE_SCOPE_RELATION_GUIDES, ROLE_SCOPE_RELATION_LINKED, ROLE_SCOPE_RELATION_UNSTATED)
    out: list[dict[str, Any]] = []
    for row in payload.get("statements") or ():
        relation = str(row.get("relation") or "") if isinstance(row, Mapping) else ""
        if relation not in kinds:
            continue
        evidence = [ev for ev in row.get("relation_evidence") or () if isinstance(ev, Mapping) and str(ev.get("evidence") or "").strip()]

        def _kind(ev: Mapping[str, Any], default: str = relation) -> str:
            return str(ev.get("relation") or default)

        out.append({
            "group": " ".join(str(row.get("shown") or row.get("statement") or "").split()),
            "statement": " ".join(str(row.get("statement") or "").split()),
            "relation": relation,
            "evidence": [" ".join(str(ev["evidence"]).split()) for ev in evidence],
            "guiding": [" ".join(str(ev["evidence"]).split()) for ev in evidence if _kind(ev) == ROLE_SCOPE_RELATION_GUIDES],
            "linked": [" ".join(str(ev["evidence"]).split()) for ev in evidence if _kind(ev) == ROLE_SCOPE_RELATION_LINKED],
            # The evidence's own guiding verbs, by base ("guide" for "guiding a 20-member ... team").
            "guide_verbs": list(dict.fromkeys(
                ROLE_SCOPE_LEADING_VERB_BASE[verb]
                for ev in evidence
                if _kind(ev) == ROLE_SCOPE_RELATION_GUIDES
                and (verb := str(ev.get("verb") or ev.get("governor") or "").lower()) in ROLE_SCOPE_GUIDING_VERBS
            )),
            "links": list(dict.fromkeys(
                str(ev.get("governor") or "") for ev in evidence if _kind(ev) == ROLE_SCOPE_RELATION_LINKED and ev.get("governor")
            )),
            "qualifiers": list(dict.fromkeys(str(ev.get("qualifiers") or "") for ev in evidence if ev.get("qualifiers"))),
            "source_ids": list(dict.fromkeys(str(ev.get("source_id") or "") for ev in evidence if ev.get("source_id"))),
        })
    return out


def _with_article(group: str) -> str:
    head = group.rsplit(" ", 1)[-1].lower()
    return f"a {group}" if head in ROLE_SCOPE_GROUP_NOUNS and not head.endswith("s") and head != "people" else group


def role_scope_relation_rule(row: Any) -> str:
    """The writer's rule for a group the facts name but do not say the role led (one
    ``role_scope_relation_rows`` row): keep the facts' own relation, never upgrade it to leadership.
    A guided group may take the facts' own guiding verb and no other leading verb. The gate checks
    the same verbs and nouns (``resume_details.upgraded_role_scope_relations``)."""
    group = str(row["group"])
    own = [ROLE_SCOPE_LEADING_VERB_FORMS[base][0] for base in row.get("guide_verbs") or ()]
    if own:
        said = " or ".join(own)
        stated = (
            f"The verified facts say the role {said} the {group}, not that it led or managed it: "
            + "; ".join(f'"{ev}"' for ev in row["guiding"])
            + "."
            + (
                " They also name the work that ran across it: " + "; ".join(f'"{ev}"' for ev in row["linked"]) + "."
                if row["linked"]
                else ""
            )
        )
        keep = "Keep that relation: say the role " + said + " the group, with that verb (" + ", ".join(f"'{v}'" for v in own) + ")"
    else:
        quoted = "; ".join(f'"{ev}"' for ev in row["evidence"])
        stated = f"The verified facts name the {group} but do not say the role led it. " + (
            f"They state the role's relation to that group only in these words: {quoted}."
            if quoted
            else "They state no relation of the role to that group."
        )
        keep = "Keep that relation: name the work the facts name"
    if row["links"]:
        keep += ", or reach the group through their own link word (" if own else ", reach the group through their own link word ("
        keep += ", ".join(f"'{w}'" for w in row["links"]) + ")"
    if row["qualifiers"]:
        keep += ", and keep their qualifiers (" + "; ".join(f"'{q}'" for q in row["qualifiers"]) + ") when you name it"
    verbs = ", ".join(
        f"'{forms[0]}'" for base, forms in ROLE_SCOPE_LEADING_VERB_FORMS.items() if base not in (row.get("guide_verbs") or ())
    )
    nouns = ", ".join(f"'{noun}'" for noun in sorted(ROLE_SCOPE_LEADERSHIP_NOUNS))
    wrong = ", ".join(f"'{verb} {_with_article(group)}'" for verb in ("managed", "led", "directed"))
    right = (
        f"; '{own[0]} {_with_article(group)}" + (f" {row['qualifiers'][0]}" if row["qualifiers"] else "") + "' keeps it"
        if own
        else ""
    )
    return (
        f"{stated} {keep}. Do not upgrade it: never make the group the object of "
        + ("any other leading verb" if own else "a leading verb")
        + f" ({verbs}) and never make the role its leader with a leadership noun ({nouns}); {wrong} are wrong "
        f"here{right}. End the group phrase at its qualifiers, and state anything else after a comma or in "
        "another clause."
    )


# The whole-resume reviewer's rule for the relation ``role_scope_judge_evidence`` states. Once the packet backs a
# team's size, an inflated verb ("managed" for a group the facts say was guided) leaves no unbacked figure to flag.
ROLE_SCOPE_RELATION_JUDGE_RULE: str = (
    "role_scope_evidence states how a role related to each group its facts name. For "
    "end_to_end_factual_consistency, words in any section that say the candidate led, managed, directed or built "
    "such a group must match its relation_stated: a stronger verb than the facts state is a NO, even when the "
    "group's size is correct."
)


def role_scope_judge_evidence(section_plan: Any) -> dict[str, Any] | None:
    """The role-scope evidence a role narrative's writer was given, for the judges' fact packet
    (``allowed_fact_packet["role_scope_evidence"]``), so a sentence that keeps the facts' relation to
    a group can be checked against the same words (None when the narrative names no group)."""
    rows = role_scope_relation_rows(section_plan)
    if not rows:
        return None

    def _stated(row: dict[str, Any]) -> str:
        if row["relation"] == ROLE_SCOPE_RELATION_LEADS:
            return "the facts say the role led this group"
        if row["guide_verbs"]:
            said = " or ".join(ROLE_SCOPE_LEADING_VERB_FORMS[base][0] for base in row["guide_verbs"])
            return f"the facts say the role {said} this group; they do not say the role led or managed it"
        if row["links"]:
            return (
                "the facts relate the role's work to this group through "
                + ", ".join(f"'{w}'" for w in row["links"])
                + "; they do not say the role led it"
            )
        return "the facts name this group without saying how the role related to it"

    return {
        "note": "Verified wording of each group this role's facts name; the writer was given these words.",
        "groups": [
            {"group": row["group"], "relation_stated": _stated(row), "evidence": row["evidence"], "source_ids": row["source_ids"]}
            for row in rows
        ],
    }


def _summary_fact_wording_rule(shared: Sequence[str], led: Sequence[str], exception: str) -> str:
    """The word-run limit of ``role_scope_gates`` with the wording it is measured on.

    The limit used to speak of "that fact's wording" without quoting it, while the role-needs list prints the same
    sentence as the work to show: a first draft kept "platform capabilities into repeatable commercial" and was refused.
    Only a sentence that names the team and no other figure is quoted; every other figure of the fact is the summary's.
    """
    limit = "do not" if exception else "Do not"
    team_figures = set(re.findall(r"\d+", " ".join(led)))
    quoted = " / ".join(
        f'"{s}"' for s in shared if any(g.lower() in s.lower() for g in led) and set(re.findall(r"\d+", s)) <= team_figures
    )
    return (
        f"{exception}{limit} reuse more than {ROLE_SCOPE_MAX_SHARED_WORD_RUN} consecutive words of that fact's wording"
        + (f", which includes: {quoted}" if quoted else "")
        + ". That holds where the role-needs list or the evidence prints the same words: tell the work in words of your own."
    )


def role_scope_prompt_block(section_plan: Any) -> str:
    """Prompt block telling a role narrative to say who the role led ("" when its facts state no one).

    Each group the facts name comes with the relation the facts state (``role_scope_relation_rows``):
    a group the facts say the role led is named as led, in a clause of its own; a group the role's
    work only reached is named with the facts' own relation and never upgraded to leadership
    (``role_scope_relation_rule``). When the executive summary is built on the same fact, the summary
    previews the role's team size and this sentence backs it up with the same head count
    (``SHARED_ROLE_SCALE_KEY``), worded as the facts word the group; every other figure of that fact
    stays the summary's.
    """
    led, shared, _, scale = _role_scope_payload(section_plan)
    if not led:
        return ""
    from apps_rg.runtime.quality.resume_details import shared_growth_parts

    relations = role_scope_relation_rows(section_plan)
    not_led = [row for row in relations if row["relation"] != ROLE_SCOPE_RELATION_LEADS]
    leading = [group for group in led if group.lower() not in {row["group"].lower() for row in not_led}]
    lines = ["\n\n<ROLE_SCOPE>"]
    if leading:
        worded = [
            f'"{ev}"'
            for row in relations
            if row["relation"] == ROLE_SCOPE_RELATION_LEADS and row["group"].lower() in {g.lower() for g in leading}
            for ev in row["evidence"][:2]
        ]
        lines.append(
            f"The verified facts for this role state who it led: {', '.join(leading)}."
            + (f" They word it: {'; '.join(worded)}." if worded else "")
            + " Say in the sentence that the role led them, as the scope of the role and not as an achievement, "
            "so the role reads as leading people and not only as building systems. "
            + (
                ROLE_SCOPE_TEAM_GROWTH_CLAUSE_RULE
                if shared and any(shared_growth_parts(s) for s in scale)
                else ROLE_SCOPE_TEAM_CLAUSE_RULE
            )
            + " "
            + (ROLE_SCOPE_TEAM_SETTING_SHARED_RULE if shared and scale else ROLE_SCOPE_TEAM_SETTING_OWN_RULE)
        )
    lines.extend(role_scope_relation_rule(row) for row in not_led)
    if not_led and not leading:
        lines.append(
            "Naming that group is required: the sentence states the role's scope once, in one clause, and a "
            "sentence that leaves the group out is refused."
        )
    if shared and scale:
        growths = [parts for s in scale if (parts := shared_growth_parts(s))]
        team = " or ".join(
            [f'"{s}"' for s in scale if not shared_growth_parts(s)]
            + [f"the {group}'s growth from {low} to {high}" for group, low, high in growths]
        )
        as_written = (
            "naming that group and both head counts" if growths
            else "naming the whole group as written and not only part of it"
        )
        lines.append(
            "The executive summary previews this role's team size from the same fact, and this sentence "
            f"backs it up: state who the role led with its head count, once, as {team}, {as_written}. "
            "That team size may appear only in the executive "
            "summary and here, so it is the one exception to any instruction to keep numbers out of this "
            "sentence. Every other figure of that fact stays in the executive summary: leave out its "
            "charter and program counts, its budget, portfolio, and statement-of-work money, and every other "
            "detail the executive summary owns. "
            + _summary_fact_wording_rule(shared, led, "Apart from that team size, ")
        )
        if exact := shared_team_size_exact_rule(section_plan):
            lines.append(exact)
    elif shared:
        lines.append(
            "The executive summary is built on the same fact. Name the team in this role's own words: "
            "leave out every detail the executive summary owns. " + _summary_fact_wording_rule(shared, led, "")
        )
    return "\n".join([*lines, "</ROLE_SCOPE>"])


def reserved_details_prompt_block(section_plan: Any) -> str:
    """Prompt block naming the details this writer must leave to their owners ("" when none)."""
    is_summary, details, sentences = _detail_ownership_payload(section_plan)
    role_scope = _shared_team_size_summary_block(section_plan) if is_summary else role_scope_prompt_block(section_plan)
    role_scope += _reserved_results_prompt_block(section_plan)
    if not details and not (is_summary and sentences):
        return role_scope
    shown = ", ".join(f'"{d.display()}"' for d in details)
    if not is_summary:
        return (
            "\n\n<DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>\nThe executive summary already states these details "
            "(a percentage is reserved only in the context shown). Do not state them in this section, even "
            f"where a verified fact names them: {shown}\n{RESERVED_DETAIL_INSTEAD}\n"
            "</DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>"
        ) + role_scope
    lines = ["\n\n<DETAILS_OWNED_BY_OTHER_SECTIONS>"]
    if details:
        lines.append(
            "Other resume sections already state these details (a percentage is reserved only in the "
            f"context shown). Do not use them, even where a verified fact names them: {shown}\n"
            f"{RESERVED_DETAIL_INSTEAD}"
        )
    if sentences:
        lines.append(
            "Another resume section prints these sentences word for word. Do not reuse their wording "
            "or details; if the summary draws on that background, say it in a few new words:"
        )
        lines.extend(f"- {s}" for s in sentences)
    return "\n".join([*lines, "</DETAILS_OWNED_BY_OTHER_SECTIONS>"]) + role_scope


def _locked_copy_restatements(text: str | Sequence[str], sentences: Sequence[str]) -> list[str]:
    from apps_rg.runtime.quality.resume_details import prose_units
    from apps_rg.runtime.quality.text_units import extract_word_ngrams, tokenize_text
    from apps_rg.runtime.validators.bullet_ngram_overlap_x2 import compute_max_ngram_overlap_multi_reference

    n = LOCKED_COPY_NGRAM_SIZE
    locked_ngrams = extract_word_ngrams(" ".join(sentences), n=n)
    found: list[str] = []
    for unit in prose_units(text):
        if compute_max_ngram_overlap_multi_reference(unit, sentences, n=n) < LOCKED_COPY_MAX_SENTENCE_NGRAM_SHARE:
            continue
        if len(extract_word_ngrams(unit, n=n) & locked_ngrams) < LOCKED_COPY_MIN_SHARED_NGRAMS:
            continue
        tokens = tokenize_text(unit)
        covered = [False] * len(tokens)
        for i in range(len(tokens) - n + 1):
            if tuple(tokens[i : i + n]) in locked_ngrams:
                covered[i : i + n] = [True] * n
        runs = " ".join(tok if hit else "|" for tok, hit in zip(tokens, covered)).split("|")
        found.extend(f'"{phrase.strip()}"' for phrase in runs if phrase.strip() and f'"{phrase.strip()}"' not in found)
    return found


def employer_team_relation_ruling(section_id: str | None) -> EmployerTeamRelationRuling | None:
    """The operator ruling that covers ``section_id`` (``EMPLOYER_TEAM_RELATION_RULINGS``), if any."""
    sid = str(section_id or "").strip().lower()
    return next((r for r in EMPLOYER_TEAM_RELATION_RULINGS if sid.startswith(r.section_prefix)), None)


def _ruled_verbs(ruling: EmployerTeamRelationRuling) -> tuple[list[str], list[str]]:
    allowed = [ROLE_SCOPE_LEADING_VERB_FORMS[base][0] for base in ruling.allowed_verb_bases]
    others = [forms[0] for base, forms in ROLE_SCOPE_LEADING_VERB_FORMS.items() if base not in ruling.allowed_verb_bases]
    return allowed, others


def employer_team_relation_rule(section_id: str | None) -> str:
    """The writer's rule for how this role relates to its teams; empty when no ruling covers it."""
    ruling = employer_team_relation_ruling(section_id)
    if ruling is None:
        return ""
    allowed, others = _ruled_verbs(ruling)
    nouns = ", ".join(f"'{noun}'" for noun in sorted(ROLE_SCOPE_LEADERSHIP_NOUNS))
    return (
        "TEAM RELATION (operator ruling): this role " + " or ".join(allowed) + " every team or group of people "
        "its facts name. When a sentence makes a team or group the object of a verb, use "
        + " or ".join(f"'{verb}'" for verb in allowed)
        + "; never " + ", ".join(f"'{verb}'" for verb in others)
        + ", and never call the role its " + nouns + "."
    )


def employer_team_relation_gates(text: str | Sequence[str], section_id: str | None) -> list[dict[str, Any]]:
    """The X2 gate row for an operator team-relation ruling (empty when no ruling covers the section)."""
    ruling = employer_team_relation_ruling(section_id)
    if ruling is None:
        return []
    from apps_rg.runtime.quality.resume_details import ruled_team_relation_upgrades

    upgrades = ruled_team_relation_upgrades(text, allowed_verb_bases=ruling.allowed_verb_bases)
    allowed, _others = _ruled_verbs(ruling)
    return [{
        "gate_id": EMPLOYER_TEAM_RELATION_GATE_ID,
        "gate_type": "DETERMINISTIC_V2",
        "pass": not upgrades,
        "observed_value": {"upgraded_relations": upgrades, "allowed_verbs": allowed},
        "threshold": "every team or group of people is the object of " + " or ".join(f"'{v}'" for v in allowed)
        + " only, never of another leading verb or a leadership noun (operator ruling)",
        "failure_reason": (
            "names a team this role " + " or ".join(allowed) + " as one it led: "
            + ", ".join(f'"{hit}"' for hit in upgrades)
            + "; write " + " or ".join(f"'{v}'" for v in allowed) + " instead"
        ) if upgrades else None,
    }]


def role_scope_gates(text: str | Sequence[str], section_plan: Any) -> list[dict[str, Any]]:
    """The role narrative's role-scope X2 gate row (empty when its facts state no one it led).

    Passes when the sentence names who the role led and, where the executive summary is built on
    the same fact, reuses no run of more than ``ROLE_SCOPE_MAX_SHARED_WORD_RUN`` words of it (the
    shared team-size phrase itself excepted) and restates no team size the summary keeps for
    itself. The team size the narrative shares with the summary is allowed; whether the sentence
    states it is recorded, not gated, but a growth it does tell needs both figures, the right ones, and
    this group (``shared_growth_problems``). The summary's other figures are the reserved-detail gate's.
    """
    led, shared, summary_statements, scale = _role_scope_payload(section_plan)
    if not led:
        return []
    from apps_rg.runtime.quality.resume_details import (
        names_who_was_led,
        restated_role_scope_figures,
        shared_growth_parts,
        shared_growth_problems,
        shared_word_runs,
        stated_shared_role_scale,
        upgraded_role_scope_relations,
    )

    relations = role_scope_relation_rows(section_plan)
    not_led = [row for row in relations if row["relation"] != ROLE_SCOPE_RELATION_LEADS]
    only_not_led = bool(not_led) and all(row["relation"] != ROLE_SCOPE_RELATION_LEADS for row in relations)
    named = names_who_was_led(text)
    growth_ranges = [f"from {p[1]} to {p[2]}" for s in scale if (p := shared_growth_parts(s))]
    runs = [
        f'"{run}"'
        for run in shared_word_runs(
            text,
            shared,
            longer_than=ROLE_SCOPE_MAX_SHARED_WORD_RUN,
            allowed=[*scale, *growth_ranges],
        )
    ]
    growth_problems = [problem for label in scale for problem in shared_growth_problems(text, label)]
    sizes = [f'"{hit}"' for hit in restated_role_scope_figures(text, summary_statements)]
    stated_scale = stated_shared_role_scale(text, shared_role_scale_entries(section_plan))
    upgrades = (
        upgraded_role_scope_relations(
            text,
            [row["statement"] for row in not_led],
            led_groups=[row["statement"] for row in relations if row["relation"] == ROLE_SCOPE_RELATION_LEADS],
            allowed_verbs={row["statement"]: row["guide_verbs"] for row in not_led if row["guide_verbs"]},
        )
        if not_led
        else []
    )
    own_verbs = list(dict.fromkeys(
        ROLE_SCOPE_LEADING_VERB_FORMS[base][0] for row in not_led for base in row["guide_verbs"]
    ))
    relation_words = "; ".join(f'"{ev}"' for row in not_led for ev in row["evidence"])
    not_named = (
        f"does not name the group its verified facts relate the role to: {', '.join(led)}"
        if only_not_led
        else f"does not say who the role led; its verified facts state: {', '.join(led)}"
    )
    problems = (
        ([] if named else [not_named])
        + ([f"restates the team size the executive summary's fact states: {', '.join(sizes)}"] if sizes else [])
        + ([f"misstates the team growth it shares with the executive summary: {'; '.join(growth_problems)}"] if growth_problems else [])
        + ([f"reuses the wording of a fact the executive summary is built on: {', '.join(runs)}"] if runs else [])
        + (
            [
                "upgrades how the role relates to "
                + ", ".join(row["group"] for row in not_led)
                + ": "
                + ", ".join(f'"{hit}"' for hit in upgrades)
                + (f"; its verified facts say only: {relation_words}" if relation_words else "")
            ]
            if upgrades
            else []
        )
    )
    if upgrades or only_not_led:
        instead = (
            "Name that group with the facts' own relation: "
            + (
                "their own verb (" + ", ".join(f"'{verb}'" for verb in own_verbs) + ") or "
                if own_verbs
                else ""
            )
            + "the work they name, reached through their own link word and with their qualifiers, never as the "
            "object of " + ("another" if own_verbs else "a") + " leading verb or as a group the role led, managed "
            "or directed."
        )
    elif scale:
        instead = (
            "Say that the role led that team or organization, with the team size it shares with the executive "
            "summary, in the role's own words and without any other detail the executive summary owns."
            + "".join(
                f" A natural sentence gives both head counts, such as {shared_growth_examples(*parts)}."
                for s in scale
                if (parts := shared_growth_parts(s))
            )
        )
    else:
        instead = (
            "Say that the role led that team or organization, in the role's own words, without a detail the "
            "executive summary owns."
        )
    return [{
        "gate_id": ROLE_SCOPE_GATE_ID,
        "gate_type": "DETERMINISTIC_V2", "pass": not problems,
        "observed_value": {
            "names_who_was_led": named,
            "restated_team_sizes": sizes,
            "reused_word_runs": runs,
            "shared_scale_figures_stated": stated_scale,
            "shared_growth_problems": growth_problems,
            "upgraded_relations": upgrades,
        },
        "threshold": (
            (f"names the group its facts relate the role to ({', '.join(led)})" if only_not_led
             else f"names who the role led ({', '.join(led)})")
            + (f"; no run of more than {ROLE_SCOPE_MAX_SHARED_WORD_RUN} consecutive words shared with a fact "
               "the executive summary is built on" if shared else "")
            + (" (the shared team size excepted)" if shared and scale else "")
            + ("; no team size the executive summary keeps for itself" if summary_statements else "")
            + (f"; may state the team size it shares with the executive summary: {scale}" if scale else "")
            + (
                "; names " + ", ".join(row["group"] for row in not_led) + " only with the facts' own relation, "
                "never as the object of a leading verb other than the facts' own guiding verb, or of a "
                "leadership noun"
                if not_led
                else ""
            )
        ),
        "failure_reason": "; ".join(problems) + f". {instead}" if problems else None,
        "evidence_ref": "l2_output.json",
    }]


def reserved_detail_gates(text: str | Sequence[str], section_plan: Any) -> list[dict[str, Any]]:
    """The writer's detail-ownership X2 gate rows (empty when nothing is reserved or required).

    The ownership row comes first; a role narrative whose facts state who the role led also gets
    the role-scope row (``role_scope_gates``).
    """
    is_summary, details, sentences = _detail_ownership_payload(section_plan)
    scope_rows = [] if is_summary else role_scope_gates(text, section_plan)
    if not details and not (is_summary and sentences):
        return scope_rows
    from apps_rg.runtime.quality.resume_details import stated_reserved_details

    hits = [f'"{d.display()}"' for d in stated_reserved_details(text, details)]
    echoes = _locked_copy_restatements(text, sentences) if is_summary else []
    owner = "another resume section" if is_summary else "the executive summary"
    problems = ([f"states detail(s) {owner} owns: {', '.join(hits)}"] if hits else []) + (
        [f"restates locked resume wording: {', '.join(echoes)}"] if echoes else []
    )
    return [{
        "gate_id": EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID if is_summary else ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
        "gate_type": "DETERMINISTIC_V2", "pass": not problems, "observed_value": [*hits, *echoes] or "none",
        "threshold": (
            f"0 of the details {owner} owns: {[d.display() for d in details]}"
            + (f"; no sentence shares >= {LOCKED_COPY_MAX_SENTENCE_NGRAM_SHARE} of its "
               f"{LOCKED_COPY_NGRAM_SIZE}-word phrases (and >= {LOCKED_COPY_MIN_SHARED_NGRAMS} of them) "
               "with locked resume text" if is_summary and sentences else "")
        ),
        "failure_reason": "; ".join(problems) + f". {RESERVED_DETAIL_INSTEAD}" if problems else None,
        "evidence_ref": "l2_output.json",
    }, *scope_rows]


RESERVED_DETAIL_GATE_IDS = (
    EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    ROLE_SCOPE_GATE_ID,
)


def reserved_detail_rewrite_note(gates: Sequence[Any]) -> str:
    """The failed detail-ownership gate's reason for a rewrite prompt ("" when it passed or is absent).

    Rewrite prompts that list failed gate ids only would not tell the writer which detail to drop.
    """
    from collections.abc import Mapping

    return "".join(
        f" {g.get('gate_id')}: {g.get('failure_reason')}."
        for g in gates
        if isinstance(g, Mapping)
        and g.get("gate_id") in RESERVED_DETAIL_GATE_IDS
        and not g.get("pass")
        and g.get("failure_reason")
    )


# The whole-resume side of the team-size decision: the reviewer rubric reads the same
# ``SHARED_ROLE_SCALE_KEY`` rows from the executive summary's C0 slice, which the assembled resume
# keeps in the summary's l2 snapshot. The deterministic repeat check needs no exception: a people
# count is a counted noun phrase, not a number+unit figure, so the overlap engine's repeated-number
# check never sees it, and every money figure (a budget or SOW portfolio included) stays one
# section's.
ROLE_SCALE_ECHO_RULE_ID = "SCALE_PREVIEW_RULE"


def summary_shared_role_scale(final_resume: Any) -> list[dict[str, Any]]:
    """The team sizes the assembled resume's executive summary shares, each with its one role section."""
    from collections.abc import Mapping

    if not isinstance(final_resume, Mapping):
        return []
    for section in final_resume.get("sections") or ():
        if isinstance(section, Mapping) and str(section.get("section_id") or "") == "executive_summary":
            snapshot = section.get("l2_output_snapshot")
            plan = snapshot.get("selected_fact_plan") if isinstance(snapshot, Mapping) else None
            return shared_role_scale_entries(plan)
    return []


def role_scale_echo_rule(entries: Sequence[Any]) -> str:
    """The reviewer's rule for ``zero_cross_section_metric_echo``: the one repeat the resume intends."""
    from collections.abc import Mapping

    shown = "; ".join(
        f'"{row.get("label")}" (Executive Summary and {row.get("section_id")})'
        for row in entries
        if isinstance(row, Mapping) and row.get("label") and row.get("section_id")
    )
    return (
        f"{ROLE_SCALE_ECHO_RULE_ID}: For zero_cross_section_metric_echo, one repeat is intended and is not an "
        "echo: a role's own team size (the head count of the group it led) stated once in the Executive "
        "Summary and once in that same role's own section, where the summary previews the role and the role "
        f"section backs it up. Team sizes this resume shares that way: {shown or 'none'}. Every other repeat "
        "of a figure is still an echo, a charter or program count and a budget, portfolio, or statement-of-work "
        "figure included: in Skills and a bullet, in two roles, twice within one role, twice in the summary, "
        "in the summary and a different role, or in the summary and the same role when the figure is not "
        "that role's team size."
    )


SAME_NUMBER_RULE_ID = "SAME_NUMBER_DIFFERENT_RESULT_RULE"


def same_number_rule(rows: Sequence[Any]) -> str:
    """The reviewer's rule for one number that measures two different things ("" when the resume has none).

    ``rows`` are the packet's ``same_number_different_results`` rows
    (``coherence_plan_evidence.same_number_different_results``): the resume's own detail comparison and
    the claims' own evidence both say the two uses are different results.
    """
    from collections.abc import Mapping

    shown = "; ".join(
        f"{row.get('figure')}: " + " versus ".join(f'"{use.get("states")}" ({use.get("section_id")})' for use in row.get("uses") or ())
        for row in rows
        if isinstance(row, Mapping) and row.get("uses")
    )
    if not shown:
        return ""
    return (
        f"{SAME_NUMBER_RULE_ID}: For zero_cross_section_metric_echo, a repeated figure is one result stated "
        "again: the same number for the same thing measured, in the same or other words. Results from "
        "different verified facts that happen to share a number are different results, not a repeat. Such "
        f"numbers in this resume, each use with the words that state it: {shown}. The shared number alone does "
        "not make a listed use an echo; words that state the same result for the same work still do. Any other "
        f"figure in more than one section is graded under {ROLE_SCALE_ECHO_RULE_ID}, and a further statement of "
        "a listed result is an echo of it."
    )


# ---------------------------------------------------------------------------
# Participial "-ing" words (validators/bullet_quality_floor_x2.count_participial_gerunds and the
# gerund cap every bullet prompt states, contracts/writer_limits_ssot.bullet_gerund_cap_text)
# ---------------------------------------------------------------------------
# "-ing" words with an established noun sense ("machine learning", "code scanning", "a partner
# offering", "18 specialized reasoning roles"). They are participial only where they open a verb phrase.
# Recorded gerund failures counted these nouns: "closed-loop learning", "specialized reasoning roles",
# "AWS Partner offering", "release-gate scanning" pushed bullets with two true participles over the cap.
ING_NOUN_SENSE_WORDS: frozenset[str] = frozenset({
    "learning", "reasoning", "streaming", "offering", "scanning", "bundling", "processing", "computing",
    "networking", "messaging", "logging", "caching", "tracing", "tracking", "indexing", "clustering",
    "ranking", "matching", "scoring", "hosting", "provisioning", "labeling", "labelling", "mapping",
    "embedding", "versioning", "benchmarking", "profiling", "alerting", "auditing", "lending", "tuning",
    "chunking", "retraining", "prompting",
})
# Words after which an "-ing" word opens a participial or gerund clause ("by packaging ...",
# "while sustaining ..."), whatever noun sense it also has.
PARTICIPIAL_CLAUSE_OPENERS: frozenset[str] = frozenset({
    "by", "while", "whilst", "when", "after", "before", "thereby", "without", "then", "thus", "also",
    "and", "or",
})
# ---------------------------------------------------------------------------
# Experience-bullet figure stacking (role-episode, Unify and IBM bullet prompts,
# the bullet rewrite turn, and validators/bullet_quality_floor_x2.py)
# ---------------------------------------------------------------------------
# Limits derived from the archived bullet corpus (501 bullets with judge verdicts): no bullet the
# judges passed cleanly repeats one figure more than twice or stacks more than three absolute
# outcomes, and every bullet beyond either limit was failed for voice or outcome diversity.
BULLET_MAX_SAME_FIGURE_REPEATS: int = 2
BULLET_MAX_ABSOLUTE_OUTCOMES: int = 3
BULLET_MAX_BULLETS_PER_QUANTIFIED_OUTCOME: int = 1

# Words that state an absolute outcome without a digit ("zero drift", "full precision").
BULLET_ZERO_OUTCOME_WORDS: tuple[str, ...] = ("zero",)
BULLET_FULL_OUTCOME_WORDS: tuple[str, ...] = ("full",)

BULLET_FIGURE_STACKING_GATE_SUFFIX = "bullet_figure_stacking_ceiling"
BULLET_REPEATED_OUTCOME_GATE_SUFFIX = "block_repeated_quantified_outcome"


def bullet_figure_stacking_prompt_rule() -> str:
    """The figure-stacking rule a bullet writer is told; the X2 gates enforce the same numbers."""
    zero = "' or '".join(BULLET_ZERO_OUTCOME_WORDS)
    full = "' or '".join(BULLET_FULL_OUTCOME_WORDS)
    return (
        "FIGURE STACKING CAP: one bullet states at most "
        f"{BULLET_MAX_ABSOLUTE_OUTCOMES} absolute outcomes in total, counting every percentage and every "
        f"'{zero} <outcome>' phrase, and never writes the same figure more than "
        f"{BULLET_MAX_SAME_FIGURE_REPEATS} times (never a run such as 'N% a, N% b, N% c, and N% d'). "
        "When a fact, graph_business_outcome, or metric_text lists more than that, keep the allocated "
        "metric_text and the outcomes that matter most to the target role, state a shared figure once for "
        "the group it covers, and leave the rest out. "
        "Across the bullets of this section each quantified outcome is claimed by "
        f"{BULLET_MAX_BULLETS_PER_QUANTIFIED_OUTCOME} bullet only: do not restate in a second bullet an outcome "
        f"another bullet already quantifies, whether as a percentage, a '{zero} ...' phrase, or a '{full} ...' phrase."
    )


# ---------------------------------------------------------------------------
# Experience-bullet evidence density and each bullet slot's mandatory proof (the C0.3
# allocation in c0/allocation/candidate_normalization.py, the role-episode, Unify, and IBM bullet
# prompts, the bullet fact-entailment corpus, and validators/bullet_quality_floor_x2.py)
# ---------------------------------------------------------------------------
# The density gate passes a bullet that opens with a specific action, names a concrete delivery
# detail, and states a business or delivery outcome. A number, a quantified outcome, or one of the
# result words below counts as an outcome. Bare activity/feature words (delivered, standardized,
# governed, orchestration, production, coverage, blueprints) are excluded so capability-only
# bullets cannot pass without stating why the work mattered. Adoption, efficiency, reliability,
# risk-reduction, auditability, and business results are legitimate outcomes without a number.
EXPERIENCE_BULLET_NUMERIC_SIGNAL_RE: re.Pattern[str] = re.compile(
    r"\$\d+(?:\.\d+)?[mkb]?\b|\b\d+[\.,]\d+%|\b\d+%|\b\d+(?:\.\d+)?x\b|\b\d+\s+to\s+\d+\b|"
    r"(?:<\s*)?\b\d+(?:\.\d+)?\s*(?:ms|tb|gb)\b|"
    r"\b\d+(?:\.\d+)?\s*(?:percent|million|billion)\b",
    re.IGNORECASE,
)
EXPERIENCE_BULLET_OUTCOME_SIGNAL_RE: re.Pattern[str] = re.compile(
    r"\b(?:generated|increased|grew|improved|reduced|cut|compress(?:ed|ing|ion)|accelerat(?:e|ed|ing|ion)|"
    r"expanded|scal(?:ed|ing)|converted|strengthen(?:ed|ing)|operationalized|"
    r"enabl(?:ed|ing)|adopt(?:ed|ion|ing)|remediat(?:ed|ing|ion)|"
    r"eliminat(?:ed|ing)|prevent(?:ed|ing)|mitigat(?:ed|ing)|protect(?:ed|ing)|"
    r"sustain(?:ed|ing)|unlock(?:ed|ing)|achiev(?:ed|ing)|secur(?:ed|ing)|"
    r"lower(?:ed|ing)|de-risk(?:ed|ing)|safeguard(?:ed|ing)|"
    r"lifted|lift(?:ed|ing)|boost(?:ed|ing)|raised|elevat(?:ed|ing)|streamlin(?:e|ed|ing)|"
    r"high[-\s]+availability|uptime|reliab(?:ility|le)|resilien(?:ce|t)|"
    r"audit(?:able|ability|-ready|-grade|\s+(?:proof|trail|evidence|readiness))|replayable\s+audit|"
    r"validat(?:e|ed|ing|ion|ions)?|explainability|traceab(?:le|ility)|"
    r"risk\s+(?:reduction|remediation|control|visibility)|"
    r"compliance\s+(?:readiness|evidence|coverage|workflows?)|renewal|revenue|margin|"
    r"roi|value\s+propositions?|value[- ]realization|acv|arr|contract\s+value|portfolio\s+transparency|"
    r"pipeline\s+conversion|retention|expansion(?:\s+readiness)?|adoption\s+progress|downtime|false[- ]positives?|"
    r"security\s+sign[- ]off|modernization\s+roadmaps?|"
    r"align(?:ed|ing)?\s+[^.,;]{3,120}\s+on\s+[^.,;]{3,140}\s+(?:roadmaps?|modernization|adoption|execution|strategy)|"
    r"cost\s+(?:reduction|savings|optimization)|time[- ]to[- ](?:market|production|value)|"
    r"(?:that|which)\s+standardiz(?:ed|ing)|"
    r"cycle\s+time|latency|throughput|opportunity\s+progression)\b",
    re.IGNORECASE,
)
_EXPERIENCE_BULLET_FIRST_WORD_RE: re.Pattern[str] = re.compile(r"^\s*([a-zA-Z]+(?:-[a-zA-Z]+)?)")


def is_experience_cliche_opener(word: str) -> bool:
    """True when ``word`` is an AI-filler opener verb (``EXPERIENCE_CLICHE_OPENER_VERBS``)."""
    w = str(word or "").lower().strip()
    return w in EXPERIENCE_CLICHE_OPENER_VERBS


# Irregular past-tense forms in EXPERIENCE_STRONG_ACTION_VERBS (regular ones end in "-ed").
_IRREGULAR_PAST_ACTION_VERBS: frozenset[str] = frozenset({"led", "built", "drove", "grew", "ran", "set", "cut", "oversaw"})


def bullet_opening_verbs() -> list[str]:
    """The past-tense opening verbs the density gate accepts (it also accepts "embed", a present form)."""
    return sorted(
        verb
        for verb in EXPERIENCE_STRONG_ACTION_VERBS
        if verb in _IRREGULAR_PAST_ACTION_VERBS or (verb.endswith("ed") and f"{verb}ded" not in EXPERIENCE_STRONG_ACTION_VERBS)
    )


def bullet_cliche_opener_rule() -> str:
    """The opener rule every experience-bullet writer gets; the density gate enforces it.

    It lists the verbs the gate accepts: a bullet that opened with "Turned", which no prompt excluded, was
    dropped from the draft for want of a specific action.
    """
    past = [v for v in EXPERIENCE_CLICHE_OPENER_VERBS if v.endswith("ed")]
    return (
        "NO CLICHE OPENERS: never open a bullet with "
        f"{', '.join(repr(v.capitalize()) for v in past)} (or their present forms): reviewers read them as AI "
        "filler and the bullet check fails them. Open with the specific action the verified evidence states "
        "(for example 'Drove', 'Built', 'Secured'); the result may still say what the work unlocked later in "
        "the sentence. The first word of every bullet is one of these verbs, chosen so that it claims no more "
        f"than the evidence states: {', '.join(bullet_opening_verbs())}. The bullet check refuses any other first word."
    )


# A draft of run 49's plan read "Architected a fully local audio path ..., and architected multimodal AI
# advisory workflows ...": two pieces of work in one bullet and one verb twice, quoted by a whole-resume judge.
BULLET_REPEATED_VERB_GATE_SUFFIX = "bullet_repeated_opening_verb"


def bullet_one_work_rule() -> str:
    """What one bullet holds, told to every bullet writer and every bullet rewrite turn.

    The repeated-verb half is checked (``bullet_repeated_opening_verbs``); the whole-resume judges read the rest
    (``BULLET_ONE_POINT_CHECK``): on 12/23 both refused bullets that passed their own judges, for long part lists.
    """
    return (
        "ONE PIECE OF WORK, ONE POINT PER BULLET: a bullet tells one piece of work and makes one main point about it, "
        "clear in a single quick read. Name only the parts that point needs: the evidence often lists more, and leaving "
        "a listed part out is fine. The work's approved result, with its figure or in words, is never a part to leave "
        "out; only a bullet whose slot has no approved result may state how the work was achieved instead. A second "
        "clause is never a second project or a second thing built. When two statements tell different work, tell the "
        "one this bullet's mandatory proof belongs to and leave the other out. Only when one statement ties them are they one piece of work, and then the "
        "smaller is named inside the larger ('Built X with Y'), not given a clause of its own. "
        "NO REPEATED VERB: the verb or verbs a bullet opens with appear once in it; the bullet check fails a "
        "bullet that writes the same word again ('Built X, and built Y')."
    )


_CLAUSE_LINK_RE = re.compile(r"(?:[,;:]|\b(?:and|or|but|then|while|that|which|who))\s*\Z")
_CLAUSE_BREAK_RE = re.compile(r"[,;:]\s*(?:and|but|then)\s+\Z")
_LIST_BEFORE_RE = re.compile(r",[^,;:]{1,40},\s*(?:and|but|then)\s+\Z")
_OBJECT_OPENER_RE = re.compile(r"\s+(?:an?|the|its|their|his|her|our|each|every|all|both|one|two|three|new|\d)\b")


def _opens_a_clause(text: str, start: int, end: int) -> bool:
    """True when the verb at ``text[start:end]`` opens a clause: "..., and built Y", "that led the move".

    An "-ed" word is as often an adjective ("controls with automated tests", "and automated tests"). It opens a
    clause when an object follows it ("and automated the tests"), or after a comma and "and" that end no list.
    """
    before, after = text[:start], text[end:]
    if not _CLAUSE_LINK_RE.search(before) or re.match(r"\s+by\b", after):
        return False
    if text[start:end] in _IRREGULAR_PAST_ACTION_VERBS or _OBJECT_OPENER_RE.match(after):
        return True
    return bool(_CLAUSE_BREAK_RE.search(before)) and not _LIST_BEFORE_RE.search(before)


def bullet_repeated_opening_verbs(text: str) -> list[str]:
    """The opening verbs ("Built ...", "Designed and implemented ...") that open another clause of ``text`` too.

    Whole words only: "purpose-built" does not repeat "built", and "delivering" does not repeat "delivered".
    """
    body = str(text or "").lower()
    found = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"(?<![\w-])[a-z]+(?![\w-])", body)]
    opening = 3 if len(found) > 2 and found[1][0] == "and" and is_experience_strong_action_verb(found[2][0]) else 1
    openers = [w for w, _, _ in found[:opening] if is_experience_strong_action_verb(w)]
    again = {w for w, start, end in found[opening:] if w in openers and _opens_a_clause(body, start, end)}
    return [w for w in dict.fromkeys(openers) if w in again]


def is_experience_strong_action_verb(word: str) -> bool:
    """True when ``word`` is a specific action for the density gate (re-/hyphen forms included).

    A cliche opener (``EXPERIENCE_CLICHE_OPENER_VERBS``) is never one.
    """
    w = str(word or "").lower().strip()
    if is_experience_cliche_opener(w):
        return False
    if w in EXPERIENCE_STRONG_ACTION_VERBS:
        return True
    if w.startswith("re-") and w[3:] in EXPERIENCE_STRONG_ACTION_VERBS:
        return True
    if w.startswith("re") and len(w) > 4 and w[2:] in EXPERIENCE_STRONG_ACTION_VERBS:
        return True
    return w.replace("-", "") in EXPERIENCE_STRONG_ACTION_VERBS


def experience_bullet_states_outcome(text: str) -> bool:
    """True when ``text`` states a business or delivery outcome by the density gate's test."""
    from apps_rg.runtime.contracts.metric_lexical_primitives import is_quantified_metric_outcome_text, without_company_ranks

    value = without_company_ranks(text)
    return bool(
        EXPERIENCE_BULLET_NUMERIC_SIGNAL_RE.search(value)
        or is_quantified_metric_outcome_text(value)
        or EXPERIENCE_BULLET_OUTCOME_SIGNAL_RE.search(value)
    )


# Every experience-bullet slot the allocation fills carries exactly one mandatory proof the writer
# must state: the slot's allocated metric when it is a quantified outcome, otherwise the role
# episode's verified business or delivery result. An allocated metric that is not quantified (a
# mechanism label such as "semantic-edge governance controls for refactor safety") stays bound to
# the slot for identity and uniqueness, and the writer names it only as a delivery detail.
BULLET_PROOF_KIND_KEY = "bullet_proof_kind"
BULLET_PROOF_TEXT_KEY = "bullet_proof_text"
BULLET_PROOF_QUANTIFIED_METRIC = "quantified_metric"
BULLET_PROOF_BUSINESS_OUTCOME = "business_outcome"
# Opening verbs the prompt names for an outcome-proof slot: each is a specific action for the gate.
BULLET_PROOF_ACTION_VERB_EXAMPLES: tuple[str, ...] = ("Architected", "Built", "Directed", "Engineered", "Led")
# Result verbs a bullet writer may use, as (base, past tense, present participle). A bullet states
# its result as achieved (", which compressed ...", "that eliminated ...", or a participle tail),
# never as a purpose clause ("to compress ..."): a purpose clause says what the work was for, not
# what it did. The prompt names only the forms ``bullet_result_verbs_as_achieved`` and
# ``bullet_result_participles_as_achieved`` derive from the density gate's own outcome test.
BULLET_RESULT_VERB_FORMS: tuple[tuple[str, str, str], ...] = (
    ("improve", "improved", "improving"),
    ("reduce", "reduced", "reducing"),
    ("eliminate", "eliminated", "eliminating"),
    ("compress", "compressed", "compressing"),
    ("enable", "enabled", "enabling"),
    ("secure", "secured", "securing"),
    ("accelerate", "accelerated", "accelerating"),
    ("cut", "cut", "cutting"),
    ("lower", "lowered", "lowering"),
    ("prevent", "prevented", "preventing"),
    ("strengthen", "strengthened", "strengthening"),
)
# What a bullet uses instead of stacking '-ing' words (the gerund cap): an achieved form, never intent.
BULLET_GERUND_CAP_ALTERNATIVE = (
    "finite past-tense verbs or 'that/which <past-tense verb>' clauses (never a 'to <verb>' purpose clause)"
)


def _purpose_clause_reads_as_result(base: str) -> bool:
    return experience_bullet_states_outcome(f"to {base}")


def bullet_result_verbs_as_achieved() -> tuple[str, ...]:
    """Past-tense result verbs the prompt names: each opens a bullet as a specific action, the gate
    reads it as a stated result, and its "to <verb>" purpose form is not read as one."""
    return tuple(
        past
        for base, past, _ in BULLET_RESULT_VERB_FORMS
        if is_experience_strong_action_verb(past)
        and experience_bullet_states_outcome(past)
        and not _purpose_clause_reads_as_result(base)
    )


def bullet_result_participles_as_achieved() -> tuple[str, ...]:
    """Participle result tails (", eliminating ...") the gate reads as a stated result, for verbs
    whose "to <verb>" purpose form it does not."""
    return tuple(
        participle
        for base, _, participle in BULLET_RESULT_VERB_FORMS
        if experience_bullet_states_outcome(participle) and not _purpose_clause_reads_as_result(base)
    )


def _named_or_first(forms: tuple[str, ...], preferred: str) -> str:
    return preferred if preferred in forms else forms[0]


def bullet_result_as_achieved_rule() -> str:
    """The rule every experience-bullet writer gets: state the result as achieved, never as intent."""
    past = bullet_result_verbs_as_achieved()
    participles = bullet_result_participles_as_achieved()
    return (
        "RESULT AS ACHIEVED: state each bullet's result as something the work did, in the past tense "
        f"(', which {_named_or_first(past, 'compressed')} <what changed>' or "
        f"'that {_named_or_first(past, 'eliminated')} <what changed>') or as one participle tail "
        f"(', {_named_or_first(participles, 'eliminating')} <what changed>'). Result verbs that read as "
        f"achieved: {', '.join(past)}; participles: {', '.join(participles)}. Never state the result as a "
        "purpose clause ('to <verb> ...', 'in order to ...'): that says what the work was for, not what it achieved."
    )


def bullet_clause_cadence_rule() -> str:
    """Clause shapes a bullet set varies between; every one states its result as achieved."""
    return (
        "mix result-first openers ('<Past-tense result verb> ... by <gerund> ...'), 'that/which <past-tense "
        "result verb> ...' clauses, and at most one ', <result participle> ...' tail; never a 'to <verb>' purpose clause"
    )


# ---------------------------------------------------------------------------
# Judge checks the writers are taught (the role-episode, Unify and IBM bullet prompts, the
# role-episode narrative prompt, and judges/writer_taught_judge_checks.py)
# ---------------------------------------------------------------------------
# Every bullet lane is judged with the Judge v3 employment-bullets profile and every role-episode
# narrative with the role-narrative profile. Each check below is one constant: the writer states its
# rule next to the question the judges ask (read from that profile by the judge contract), and the
# judge contract refuses a profile that stops asking it, so a writer is never taught a check no judge
# runs and a judge never grades a check its writer was not told.
class WriterTaughtJudgeCheck(NamedTuple):
    """A judge check a writer is told about: the check id the judges answer and the writer's rule."""

    check_id: str
    rule: str


# Run 44's live rehearsal: a Unify bullet credited a $5M ACV to licensing when its fact credits it to
# CFO-aligned workflow adoption, and an IBM bullet credited 99.9% uptime to "migration sequences", a
# mechanism no IBM fact names. A deterministic check of either was measured and is not reliable (the
# figure-to-antecedent test flagged 16 of 24 figure bullets of runs 42 and 44; novel mechanism bigrams
# appear in 33 of 34), so the writer is told the rule it was graded on.
# Run 46: both judges failed voice checks on phrases copied from our own source statements (a coined
# label, a chain of modifiers before one noun, an unexplained acronym). The source wording is the
# candidate's verified record and stays as it is; every writer whose judges grade a cold-reader voice
# check (pillar ``cold_reader_clarity``) is taught to restate it plainly (writer_taught_judge_checks
# refuses a voice check taught without this rule). Run 49's summary turned the label "IP-led revenue" into
# "revenue led by that intellectual property", which a judge refused as stilted.
SOURCE_WORDING_RESTATEMENT_RULE: str = (
    "RESTATE SOURCE WORDING PLAINLY: the source statements often use insider wording: a coined label, a "
    "chain of three or more modifiers before one noun, or an unexplained acronym. Say what such wording "
    "means in plain words a first-time reader can picture (what was built, run or sold, for whom, and with "
    "what result), keeping its meaning, scope and figures exactly; never copy the phrase as it stands, "
    "never unpack a label word by word (revenue a product brought in is 'revenue from' that product, not "
    "'revenue led by' it), "
    "never stack three or more modifiers before a noun, and spell out an acronym or leave it out."
)
# How a bullet surfaces a metric node that carries no figure. Its tokens are often coined labels, and "name one of
# its surface_tokens" had run 49 print one whole. The visibility gate (validators/unify_role_episode_x2.py) also
# accepts a sentence that keeps most of a token's content words, so the writer is told that form.
METRIC_LABEL_PLAIN_RULE: str = (
    "say in plain words what one of its surface_tokens names, keeping most of that token's main words but "
    "spread through the sentence, not stacked together as a label (a hyphenated modifier stays whole, in front of the "
    "one thing it describes: 'bank-grade encryption for client files', never 'encryption of client files at bank "
    "grade'), choosing its ordinary words and replacing an "
    f"engineering idiom in it (such as {_ENGINEERING_IDIOMS_SHOWN}, hyphenated or not) by what it means"
)
# How much of a metric phrase a restatement keeps: the share of its main words that
# reasoning/bullet_fact_entailment.metric_phrase_entailed_in_text needs. The IBM lane replaces a bullet below it
# with composed source text (sections/ibm_bullets/frozen_allocation.py), so the writer is told the same share.
METRIC_PHRASE_MIN_STEM_RATIO: float = 0.60


def metric_restatement_form_rule() -> str:
    """The wording a restated metric keeps, as ``metric_phrase_entailed_in_text`` reads it."""
    return (
        f"keep at least {round(METRIC_PHRASE_MIN_STEM_RATIO * 10)} in 10 of its main words, choosing its ordinary "
        "words and spreading them through the sentence, and replace the coined or insider words among the rest by "
        "what they mean"
    )


# The outcome line of a slot with no approved result (``row_states_result``): the check asks it for none.
BULLET_FINISHED_WORK_RULE = (
    "The approved evidence states no measured result for this work: say what the finished work provides, as "
    "the evidence states it, and tell it as what that work lets its users or systems do, not as one more part hung on "
    "with 'with'; never add a result no statement states"
)


# Judge-packet fields that name a capability rather than state work (judges/judge_evidence_statements.py
# marks their statements as capability labels; "skill_*" keys are labels too).
CAPABILITY_LABEL_FIELDS: tuple[str, ...] = (
    "architecture_scope_signals", "executive_scope_signals", "domain", "bundle_theme", "surface_tokens",
)

# Result binding (runtime/quality/result_binding.py): the words that make the clause before them the
# cause of the figure clause after them, and the irregular past-tense verbs that open an action clause.
RESULT_BINDING_CAUSAL_LINKS: tuple[str, ...] = (
    "establishing", "enabling", "driving", "resulting in", "leading to", "which", "thereby",
    "that drove", "that enabled", "that produced", "that converted", "producing", "yielding",
    "that",
)
RESULT_BINDING_IRREGULAR_PAST_VERBS: tuple[str, ...] = (
    "led", "built", "drove", "grew", "ran", "set", "cut", "oversaw", "won", "made", "took",
)

BULLET_FIGURE_ATTRIBUTION_RULE: str = (
    "Keep every figure attached to the work its fact credits it to: a metric is the result only of the "
    "action its own fact sentence names, never of another claim placed beside it; and name each mechanism "
    "in its fact's own words, never a new noun for what was built, run, or migrated. "
    + "Keep the ownership its statement gives the candidate: a statement that says the candidate enabled, "
    "supported, guided or contributed to work is never written as built, led, owned or directed it."
)
BULLET_EPISODE_GROUNDING_CHECK = WriterTaughtJudgeCheck(
    check_id="episode_fact_grounding",
    rule=(
        "THIS EPISODE'S FACTS ONLY: ground every claim and metric strictly in the allowed facts of this one "
        "role episode, and never invent, round up, or borrow a claim or metric that no allowed fact states. "
        + BULLET_FIGURE_ATTRIBUTION_RULE
    ),
)
BULLET_EPISODE_SCOPE_CHECK = WriterTaughtJudgeCheck(
    check_id="cross_employer_scope_purity",
    rule=(
        "NO OTHER EMPLOYER: never carry an achievement, platform, or metric from another employer or "
        "another career episode into this section, even when it would fit the target role better."
    ),
)
BULLET_NATURAL_VOICE_CHECK = WriterTaughtJudgeCheck(
    check_id="crisp_active_bullet_voice",
    rule=(
        "NATURAL VOICE: write every bullet in plain, natural executive English a reader understands on "
        "the first pass. Open with a past-tense action verb for what the candidate did or achieved (direct "
        "ownership, as in 'Built' or 'Cut'), and never use robotic boilerplate, buzzword filler, or a "
        "noun-soup string of keywords. "
        + SOURCE_WORDING_RESTATEMENT_RULE
    ),
)
BULLET_DISTINCT_MECHANISM_CHECK = WriterTaughtJudgeCheck(
    check_id="cross_bullet_outcome_diversity",
    rule=(
        "ONE MECHANISM AND ONE OUTCOME PER BULLET: pair each bullet's own concrete mechanism (what was "
        "built, changed, or run, and how) with the business outcome that mechanism produced; no two "
        "bullets of the section repeat a mechanism or an outcome."
    ),
)
# Asked by the whole-resume review, not by a section's own judges: judges/writer_taught_judge_checks.py adds it, with
# that review's question, to what every bullet writer is taught.
BULLET_ONE_POINT_CHECK = WriterTaughtJudgeCheck(check_id="consistent_executive_voice", rule=bullet_one_work_rule())
EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS: tuple[WriterTaughtJudgeCheck, ...] = (
    BULLET_EPISODE_GROUNDING_CHECK,
    BULLET_EPISODE_SCOPE_CHECK,
    BULLET_NATURAL_VOICE_CHECK,
    BULLET_DISTINCT_MECHANISM_CHECK,
)

# Run 47: "meeting core carrier recovery targets with standardized incident runbooks" (the source says the
# role met targets and standardized runbooks), "commercialized a delivery lifecycle alongside the evaluation
# harnesses" (the harnesses were engineered, not sold), "built the engineering function" (no fact says so).
# quality/result_binding.py checks the first by structure; the rest is taught here and judged.
NARRATIVE_WORK_BINDING_GATE_ID: str = "x2_narrative_work_bound_to_its_statement"
NARRATIVE_WORK_BINDING_RULE: str = (
    "KEEP SEPARATE WORK SEPARATE: say one piece of work was done with, through or by another, or that it produced "
    "a result, only when one allowed statement says so; work two statements state, or one statement joins with "
    "'and', is joined with 'and'. Tell a group's growth as a clause about the group you led ('directed the group as it grew "
    "from X to Y people'), never as something other work produced and never as 'a group that grew ...'"
)
NARRATIVE_EPISODE_GROUNDING_CHECK = WriterTaughtJudgeCheck(
    check_id="narrative_episode_grounding",
    rule=(
        "THIS EPISODE'S FACTS ONLY: every role title, remit, team scope, and date the narrative states or "
        "implies must be entailed by ROLE_HEADER and the allowed facts of this one role episode; never "
        "invent or stretch any of them. " + NARRATIVE_WORK_BINDING_RULE + ". Each piece of work keeps the verb "
        "its own statement uses for it, or a plainer word for the same act: give each its own verb rather than let "
        "one verb cover both, and never name a larger thing than the statement does (a system, never the whole function). End a piece of "
        "work where its statement ends: add no clause saying what it proved, justified, enabled or was for unless "
        "that statement says so."
    ),
)
NARRATIVE_EPISODE_BOUNDARY_CHECK = WriterTaughtJudgeCheck(
    check_id="episode_boundary_isolation",
    rule=(
        "NO OTHER EPISODE: never import a product, client, or metric from another employer or another "
        "career episode, even one the target role values."
    ),
)
# Run 44: the Slalom narrative gave the whole 105-person team "a mandate to turn enterprise AI and
# analytics work into production systems that executives could trust for high-stakes decisions"; only
# one knowledge-graph system's facts speak of high-stakes executive briefings (gate
# x2_narrative_team_mandate_scope). The Unify narrative wrote its mandate as stacked metaphors ("set the
# course of", "steward the commercial charter", "anchor runtime governance"), which both judges failed.
NARRATIVE_MANDATE_RULE: str = (
    "PLAIN, TRUE MANDATE: write the narrative as one sentence, concise and in plain English. A mandate or remit "
    "it gives the whole role or team states only what the fact naming that team or role scope says of it; a "
    "single project's purpose or result never becomes the team's mandate. Name each responsibility as a "
    "concrete thing the role owned, built, ran, or sold (the platform, the P&L, the engineering teams), never "
    "as a metaphor over an abstract noun ('set the course of the roadmap', 'steward the commercial charter', "
    "'anchor runtime governance'), internal jargon, or filler. Give each responsibility its own short clause and "
    "its own everyday verb, two or three in all. A hyphenated modifier the source coined is insider wording: "
    "say what it means in ordinary words."
)
NARRATIVE_NATURAL_FLOW_CHECK = WriterTaughtJudgeCheck(
    check_id="natural_narrative_flow",
    rule=NARRATIVE_MANDATE_RULE + " " + SOURCE_WORDING_RESTATEMENT_RULE,
)
ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS: tuple[WriterTaughtJudgeCheck, ...] = (
    NARRATIVE_EPISODE_GROUNDING_CHECK,
    NARRATIVE_EPISODE_BOUNDARY_CHECK,
    NARRATIVE_NATURAL_FLOW_CHECK,
)
# Connectors that open a mandate clause, and the share of its content words the team-scope fact must
# state (x2_narrative_team_mandate_scope).
NARRATIVE_MANDATE_CONNECTORS: tuple[str, ...] = (
    "with a mandate to", "with a remit to", "with a charter to", "mandate to", "remit to",
    "charged with", "tasked with", "responsible for", "accountable for",
)
NARRATIVE_MANDATE_MIN_SCOPE_SUPPORT: float = 0.5
NARRATIVE_MANDATE_MIN_WORDS: int = 3

# The executive summary's and headline's judges ask these too (the lockstep audit pinned both as
# untaught until run 44's live rehearsal): each sentence a distinct mechanism and outcome, each
# headline segment plain and unstuffed.
EXEC_SUMMARY_DISTINCT_MECHANISM_CHECK = WriterTaughtJudgeCheck(
    check_id="distinct_mechanism_to_outcome",
    rule=(
        "ONE MECHANISM AND ONE OUTCOME PER SENTENCE: each sentence names its own executive mechanism (how "
        "the candidate ran, built, or changed something) and the measured business outcome a cited fact "
        "ties to that mechanism; no two sentences repeat a mechanism, an outcome, or a metric."
    ),
)
EXEC_SUMMARY_NATURAL_VOICE_CHECK = WriterTaughtJudgeCheck(
    check_id="authentic_human_voice",
    rule=(
        "SPOKEN EXECUTIVE VOICE: write each sentence as a person would say it about concrete work, never as "
        "a template formula over abstract nouns (an opener that 'turns' one abstraction 'into' another). "
        + SOURCE_WORDING_RESTATEMENT_RULE
    ),
)
EXECUTIVE_SUMMARY_TAUGHT_JUDGE_CHECKS: tuple[WriterTaughtJudgeCheck, ...] = (
    EXEC_SUMMARY_DISTINCT_MECHANISM_CHECK,
    EXEC_SUMMARY_NATURAL_VOICE_CHECK,
)
HEADLINE_NATURAL_CLARITY_CHECK = WriterTaughtJudgeCheck(
    check_id="natural_executive_clarity",
    rule=(
        "PLAIN, CRISP SEGMENTS: name each segment as a capability an executive reader understands on the "
        "first pass, in plain English; never opaque jargon, an internal system name, or keyword stuffing "
        "(no segment is a keyword list, and no word repeats across segments to pad them). "
        + SOURCE_WORDING_RESTATEMENT_RULE
    ),
)
HEADLINE_TAUGHT_JUDGE_CHECKS: tuple[WriterTaughtJudgeCheck, ...] = (HEADLINE_NATURAL_CLARITY_CHECK,)
COMPETENCIES_CLARITY_CHECK = WriterTaughtJudgeCheck(
    check_id="non_redundant_category_clarity",
    rule=(
        "CLEAR, DISTINCT TERMS: each competency term names one capability a reader understands on the first "
        "pass, and no two terms of the grid say the same thing. "
        + SOURCE_WORDING_RESTATEMENT_RULE
    ),
)
COMPETENCIES_TAUGHT_JUDGE_CHECKS: tuple[WriterTaughtJudgeCheck, ...] = (COMPETENCIES_CLARITY_CHECK,)

# Run 44's summary ended a sentence with "so autonomous agents act only within defined boundaries":
# a purpose clause no cited fact states (the judge scored verified_claim_entailment NO). The writer is
# told this rule and ``executive_summary_unstated_purpose_clauses`` fails such a clause before any judge.
EXEC_SUMMARY_PURPOSE_CONNECTORS: tuple[str, ...] = (
    "so that", "so", "ensuring", "to ensure", "guaranteeing", "which ensures", "which ensured",
)
# A purpose clause passes when at least this share of its content words appears in its cited facts.
EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_SUPPORT = 0.5
# Shorter purpose clauses (in content words) are not judged: too little to measure.
EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_WORDS = 3


def executive_summary_purpose_clause_rule() -> str:
    """The summary writer's rule for purpose and result clauses (the gate's connectors, quoted)."""
    connectors = ", ".join(f"'{c}'" for c in EXEC_SUMMARY_PURPOSE_CONNECTORS if not c.startswith("which"))
    return (
        f"No unstated purpose: never add a purpose or result clause ({connectors}) that the sentence's cited "
        "facts do not state, and never add an absolute such as 'only', 'always', or 'every' they do not "
        "state; end the sentence at what the facts say."
    )


# Round 2 of run 48's fixes: "a production agentic AI platform running regulated workflows for financial
# institutions", where the cited fact says the platform was designed and operationalized "for regulated
# enterprise workflows". Built for a setting is not running in it. The writer is told the rule and
# ``unstated_live_use_claims`` fails such a claim before any judge.
_LIVE_USE_SYSTEM_NOUNS = (
    r"(?:platforms?|systems?|agents?|assistants?|engines?|accelerators?|copilots?|solutions?|workflows?|"
    r"pipelines?|tools?|products?|models?)"
)
EXEC_SUMMARY_LIVE_USE_CLAIM_RE: re.Pattern[str] = re.compile(
    rf"\b{_LIVE_USE_SYSTEM_NOUNS}\s+(?:(?:now|already)\s+)?"
    r"(?:running|powering|serving|handling|processing|in\s+(?:live|daily|active)\s+use|in\s+production|"
    r"used\s+(?:by|in|at|across)|(?:that|which)\s+(?:now\s+)?(?:runs?|powers?|serves?|handles?|process(?:es)?))\b"
    r"[^,.;]*",
    re.IGNORECASE,
)
# Words with which a statement says a system is or was in live use. "Production-grade" is a quality, not a use.
EXEC_SUMMARY_LIVE_USE_SUPPORT_RE: re.Pattern[str] = re.compile(
    r"\b(?:in(?:to)?\s+production|live|(?:that|which|now)\s+runs?|running|power(?:s|ed|ing)|serv(?:es|ed|ing)|handl(?:es|ed|ing)|"
    r"in\s+use|used\s+(?:by|in|at|across)|adopted|deployed)\b(?!-grade)",
    re.IGNORECASE,
)


def executive_summary_live_use_rule() -> str:
    """The summary writer's rule for saying a system is in use."""
    return (
        "Built is not running: a statement that a system was designed, built, owned or operationalized for a "
        "kind of client or workflow does not say it runs there. Say it was built for them; never say a system "
        "is running, serving, powering, handling, processing or in production somewhere unless a statement of "
        "that same work says so."
    )


# Round 4 of run 48's fixes: a repaired sentence said "grew the sales pipeline", where the cited facts say the
# candidate was managing the sales pipeline (one of them, "managing ... sales pipeline growth"). Being
# responsible for a thing is not a result. The writer is told the rule and ``unstated_growth_claims`` fails
# such a claim before any judge.
EXEC_SUMMARY_GROWTH_VERBS: tuple[str, ...] = (
    "grew", "growing", "increased", "increasing", "expanded", "expanding", "doubled", "tripled", "boosted", "multiplied",
)


def executive_summary_growth_rule() -> str:
    """The summary writer's rule for saying a thing grew."""
    verbs = ", ".join(f"'{v}'" for v in EXEC_SUMMARY_GROWTH_VERBS if not v.endswith("ing"))
    return (
        "Managed is not grown: a statement that the candidate managed, led, or owned a thing, or managed its "
        f"growth, does not say it grew. Keep the statement's own verb; use {verbs} only when a cited statement "
        "says that same thing grew or gives the figure."
    )


# Run 49: "headed 105 software engineers and data leaders ..., and owned the work end to end, from new
# business and executive relationships through delivery". Both judges answered distinct_mechanism_to_outcome
# NO: the sentence states scope and no result. Its claim has none (the approved text gives the head count and
# what was managed), and nothing told the writer so. ``executive_summary_claim_results_block`` tells the writer
# which claims state a result, ``executive_summary_stated_result_rule`` says how a sentence uses it,
# and ``summary_result_checks`` sends a draft that breaks the rule back to its writer before any judge.
_SUMMARY_PEOPLE_HEADS = "|".join(sorted(ROLE_SCOPE_PEOPLE_HEADS))
EXEC_SUMMARY_HEAD_COUNT_RE: re.Pattern[str] = re.compile(
    rf"\b\d[\d,]*\+?\s+(?:[a-z/&-]+\s+){{0,3}}?(?:{_SUMMARY_PEOPLE_HEADS}|people)\b"
    rf"(?:\s+(?:and|or)\s+(?:[a-z-]+\s+){{0,2}}?(?:{_SUMMARY_PEOPLE_HEADS})\b)?|"
    rf"\b\d[\d,]*\+?-(?:{'|'.join(sorted(ROLE_SCOPE_HYPHEN_SIZE_UNITS))})\b",
    re.IGNORECASE,
)
# A figure that moved from one value to another ("scaled the organization from 8 to 28"). Its first group is
# the start and its second the end; a plain head count is a size, and growth between two is a result.
EXEC_SUMMARY_GROWTH_RE: re.Pattern[str] = re.compile(
    r"\bfrom\s+\$?(\d[\d,.]*\d|\d)\s?%?\s+(?:(?!(?:months?|weeks?|days?|hours?|minutes?)\b)[a-z-]+\s+)?to\s+\$?(\d[\d,.]*\d|\d)", re.IGNORECASE
)
# What a summary sentence can state as a result. A head count is a size, and "delivery", "ownership" and
# "management" are activities, so none of them is listed.
EXEC_SUMMARY_RESULT_SIGNAL_RE: re.Pattern[str] = re.compile(
    r"\d(?:\.\d+)?\s*(?:%|percent\b|x\b)|\$\s?\d|\b(?:zero|faster|sooner|fewer)\b|\bfrom\s+[\w-]+\s+(?:months?|weeks?|days?|hours?)\s+to\b|"
    r"\b(?:cut|cuts|cutting|sped|speed|speeds|speeding|grew|grow|grows|growing|won|kept|keeps?|keeping|held|holds|holding|"
    r"reduc(?:e|es|ed|ing|tion|tions)|accelerat(?:e|es|ed|ing|ion)|shorten(?:s|ed|ing)?|compress(?:es|ed|ing|ion)?|"
    r"improv(?:e|es|ed|ing|ement|ements)|increas(?:e|es|ed|ing)|generat(?:e|es|ed|ing)|expand(?:s|ed|ing)?|sav(?:es|ed|ing|ings)|"
    r"eliminat(?:e|es|ed|ing)|prevent(?:s|ed|ing)?|strengthen(?:s|ed|ing)?|rais(?:es|ed|ing)|lower(?:s|ed|ing)|lift(?:s|ed|ing)?|"
    r"halv(?:e|es|ed|ing)|doubl(?:e|es|ed|ing)|tripl(?:e|es|ed|ing)|quadrupl(?:e|es|ed|ing)|convert(?:s|ed|ing)?|secur(?:ed|ing)|sustain(?:s|ed|ing)?|enabl(?:e|es|ed|ing)|automat(?:e|es|ing)|"
    r"deliver(?:s|ed|ing)?|mov(?:es|ed|ing)|shift(?:s|ed|ing)?|turn(?:s|ed|ing)?|migrat(?:es|ed|ing)|unif(?:ies|ied|ying)|"
    r"standardiz(?:e|es|ed|ing)|tighten(?:s|ed|ing)?|ready\s+for\s+audit\w*|replay(?:ed|able)|trace(?:d|able)|traceability|reliabl[ey]|reliability|predictabl[ey]|dependabl[ey]|"
    r"audit(?:ed|able|ability|-ready|-grade|\s+readiness))\b|"
    # What the work now makes happen: "so agent actions follow explicit rules" (both judges accepted these).
    r"\bso\s+(?:that\s+)?(?:(?:every|each|the|their|its|an?|autonomous|multi-agent)\s+)?[a-z-]+\s+(?:[a-z-]+\s+){0,2}?"
    r"(?:follow|follows|act|acts|run|runs|stay|stays|propose|proposes|can|could|execute|executes|verify)\b",
    re.IGNORECASE,
)
EXEC_SUMMARY_CLAIM_RESULTS_LABEL = "CLAIM_RESULTS"
EXEC_SUMMARY_EXTRA_SENTENCE_LABEL = "EXTRA_SENTENCE"
EXEC_SUMMARY_NO_STATED_RESULT = "no result stated"
EXEC_SUMMARY_SEVERAL_RESULTS = "several results"
# Turning custom work into a product. Two sentences on one claim that both tell it repeat a mechanism.
EXEC_SUMMARY_PRODUCTIZED_RE: re.Pattern[str] = re.compile(
    r"\b(?:convert|productiz|packag|commercializ)(?:e|es|ed|ing|ation)?\b|\bconversion\b|\b(?:reusab|repeatab)(?:le|ly|ility)\b", re.IGNORECASE
)
_MEASURED_RESULT_RE: re.Pattern[str] = re.compile(r"\$\s?\d[\d,.]*\s?[MBK]?\b|\b\d[\d,.]*\s?%", re.IGNORECASE)


def executive_summary_text_states_result(text: str) -> bool:
    """True when ``text`` states growth between two figures, or a result once its head counts are set aside."""
    return bool(EXEC_SUMMARY_GROWTH_RE.search(str(text or "")) or EXEC_SUMMARY_RESULT_SIGNAL_RE.search(EXEC_SUMMARY_HEAD_COUNT_RE.sub(" ", str(text or ""))))


def executive_summary_claim_result(row: Any) -> str:
    """The approved result a summary claim's allocation row states, or "": its allocated metric, else its role
    episode's outcome. An outcome that only repeats a head count, or holds writing guidance, is no result."""
    from collections.abc import Mapping

    if not isinstance(row, Mapping):
        return ""
    metric, outcome = (" ".join(str(row.get(key) or "").split()) for key in ("metric_text", "root_claim_outcome"))
    if executive_summary_text_states_result(metric) or (metric and metric_type_is_outcome(row.get("metric_type"))):
        return metric
    return outcome if states_delivered_result(outcome) and executive_summary_text_states_result(outcome) else ""


def executive_summary_measured_results(text: str) -> set[str]:
    """Each measured result of ``text``: money, a share, or growth between two figures. A lone count is a size."""
    return {re.sub(r"[\s,]", "", m.group(0)).lower() for m in _MEASURED_RESULT_RE.finditer(text)} | {
        f"{m[1]}->{m[2]}" for m in EXEC_SUMMARY_GROWTH_RE.finditer(text)
    }


def executive_summary_stated_result_rule() -> str:
    """The summary writer's rule for tying each sentence to an approved result (the gate quotes it too)."""
    return (
        "RESULT IN EVERY SENTENCE: after the opening sentence, each sentence ties what the candidate did to a "
        "result its own cited fact states. Scope, ownership or reach is not a result ('owned the work end to end', "
        "'answered for new business and delivery'), and neither is a head count alone, nor the growth of one. A sentence "
        "about a team states a result of the team's own claim, never one borrowed from other work, and with the team's "
        "growth it also states what that claim says the business gained. WHO GETS THE CREDIT: credit "
        "a result only to the work its statement credits. When a statement lists several measures and the last one "
        "is followed by 'that' and a result, the result belongs to that last measure alone: never say or imply "
        "that the list, 'together' or 'among the measures', brought it, and tell the other measures without it or "
        "leave them out. The opening sentence tells a different piece of work from every later sentence, with its "
        "own stated result told as something the candidate did; it is never a bare introduction followed by a second "
        "sentence on the same work. SHOW HOW: name the one thing about the work, in its own claim's statements, that "
        "a reader can connect to the payoff (what was built in, checked, recorded or reused), then the payoff in "
        "ordinary spoken words; a payoff with nothing beside it that shows how reads as an assertion. ONE PAYOFF "
        "ONCE: before writing, give every sentence its own payoff from its own claim's statements; no two sentences "
        "end on the same kind of payoff, even in other words (being ready for audit, traceable, replayable or provable "
        "is one kind). THE EXTRA SENTENCE: when there are fewer claims than sentences and "
        f"{EXEC_SUMMARY_CLAIM_RESULTS_LABEL} marks a claim '{EXEC_SUMMARY_SEVERAL_RESULTS}', the extra sentence is that "
        "claim's: one sentence tells what was built or sold and the money it brought, the other how the team was "
        "grown and run and a different result of the same claim. Both cite that claim, each result is stated once, "
        "and only the first says that work was converted, packaged or made reusable: the team sentence never "
        "explains the growth by it, in any words. With no claim marked so, one sentence tells a team's whole claim, "
        "what was built or sold, how far the team grew and the money it brought, and the extra sentence tells other "
        f"work, for another client or industry: the {EXEC_SUMMARY_EXTRA_SENTENCE_LABEL} statement when one is given, "
        "else a statement that gives its own result. It says that result in it: what the people who use the work can now do, check or rely on, as the statement gives it. Choose that "
        "sentence's payoff before the others: when its statement gives only one, no other sentence ends on that kind "
        "of payoff, the opening sentence included, which then takes a different one its own claim's statements give "
        "(what the candidate built in or kept under control, rather than how it can be reviewed). "
        f"Never make up a result for a claim {EXEC_SUMMARY_CLAIM_RESULTS_LABEL} marks "
        f"'{EXEC_SUMMARY_NO_STATED_RESULT}'."
    )


def executive_summary_claim_results_block(rows: Sequence[Any], redact: Any = None) -> str:
    """The writer's list of the approved result each allocated summary claim states, or "" with no claims."""
    by_fact: dict[str, list[Any]] = {}
    for row in rows:
        by_fact.setdefault(str(row.get("root_id") or row.get("fact_id") or ""), []).append(row)
    lines = []
    for fact_id, own in by_fact.items():
        # Two claim units may tell two approved figures of one episode, and a claim's own text may state its growth. A
        # team's growth is told in the sentence that states the claim's result, so it is listed but is no second one.
        results = [result for row in own if (result := executive_summary_claim_result(row))]
        told = set().union(*(executive_summary_measured_results(result) for result in results))
        text = " ".join(str(own[0].get("root_claim_text") or "").split())
        several = len({redact(fact_id, result) if redact is not None else result for result in results}) > 1
        if results and (more := executive_summary_measured_results(text) - told):
            results.append(text)
            several = several or any("->" not in result for result in more)
        results = list(dict.fromkeys(redact(fact_id, result) if redact is not None else result for result in results))
        mark = f" ({EXEC_SUMMARY_SEVERAL_RESULTS})" if several else ""
        lines.append(f"- {fact_id}{mark}: {' / '.join(results) or EXEC_SUMMARY_NO_STATED_RESULT}")
    if not lines:
        return ""
    return (
        f"\n\n{EXEC_SUMMARY_CLAIM_RESULTS_LABEL} (the approved result each allocated claim states; restate it "
        "plainly, and never add one where none is stated):\n" + "\n".join(lines) + "\n"
    )


def taught_judge_checks_rule(
    checks: Sequence[WriterTaughtJudgeCheck],
    judge_questions: Mapping[str, str],
) -> str:
    """The rules a writer is told for ``checks``, each followed by the question its judges ask.

    ``judge_questions`` maps a check id to the question the judge profile asks. A taught check the
    judges do not ask is refused: the writer would be graded on something else.
    """
    missing = [check.check_id for check in checks if not str(judge_questions.get(check.check_id) or "").strip()]
    if missing:
        raise ValueError(f"the judges ask no question for the taught check(s) {missing}")
    return " ".join(
        f'{check.rule} The judges ask: "{str(judge_questions[check.check_id]).strip()}"' for check in checks
    )


# A graph identifier (``metric_outcome_id``, ``role_episode_bundle_id``) marks writing guidance
# stored where a role episode's outcome belongs.
_PROOF_GRAPH_IDENTIFIER_RE: re.Pattern[str] = re.compile(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b")


def states_delivered_result(outcome: str) -> bool:
    """True when a role episode's outcome opens with a past-tense verb and names no graph identifier, so it
    is a stated result and not writing guidance stored where the outcome belongs."""
    first = _EXPERIENCE_BULLET_FIRST_WORD_RE.match(" ".join(str(outcome or "").split()))
    opener = first.group(1).lower() if first else ""
    past_tense_opener = opener.endswith("ed") or opener in _IRREGULAR_PAST_ACTION_VERBS
    return past_tense_opener and not _PROOF_GRAPH_IDENTIFIER_RE.search(str(outcome))


def business_outcome_proof_text(outcome: str) -> str:
    """A role episode's outcome as a bullet's mandatory proof, or "" when it states no result.

    A stated result opens with a past-tense verb, names no graph identifier, and passes the density
    gate's outcome test; a bundle whose ``claim_outcome`` holds writing guidance instead of a result
    ("Surface the slot's allocated ... metric_outcome_id", "Frame as ...") gets no outcome proof.
    """
    text = " ".join(str(outcome or "").split())
    if not states_delivered_result(text):
        return ""
    return text if experience_bullet_states_outcome(text) else ""


def row_states_result(row: Any) -> bool:
    """The slot has an approved result: the one proof its prompt presents as a result (``experience_bullet_mandatory_proof``).

    That is a metric with a figure of its own, or an outcome its role episode states as achieved. A metric the prompt
    calls "delivery detail, not a quantified result" is no result, whatever words it holds: "workflow boundary
    validation" counted by the word "validation" alone, so the check asked for a result the prompt had told the
    writer not to state, and passed only drafts that kept that word.
    """
    return bool(experience_bullet_mandatory_proof(row)[0])


# The bullet selector's context key for ``resultless_bullet_slot_ids`` (read by code, never shown to the model).
RESULTLESS_BULLET_SLOTS_KEY = "slots_without_an_approved_result"


def resultless_bullet_slot_ids(section_plan: Any) -> frozenset[str]:
    """The bullet slots ("bul_slalom_004") whose allocated work states no approved result.

    One test for the plan's receipt (``slots_without_a_stated_result``), the writer's prompt and the evidence-density
    check: a writer told that its slot has no result to state is not also failed for stating none. A row that
    carries no approved claim proves nothing about its slot, so that slot is held to the whole rule.
    """
    plan = section_plan if isinstance(section_plan, Mapping) else {}
    return frozenset(
        str(row.get("claim_unit_id") or "").rsplit(":", 1)[-1]
        for row in plan.get("allocation_assignments") or plan.get("assignments") or ()
        if isinstance(row, Mapping)
        and str(row.get("section_id") or "").endswith("_bullets")
        and str(row.get("root_claim_text") or "").strip()
        and not row_states_result(row)
    ) - {""}


def bullet_resultless_slots_rule(slot_ids: Iterable[str]) -> str:
    """The writer's one exception to "every bullet states its result", or "" when every slot has a result."""
    slots = sorted(slot_ids)
    if not slots:
        return ""
    names = ", ".join(slots)
    return (
        f"NO APPROVED RESULT, only for {names}: the approved text of this work states no result, so only here a result "
        "is not asked for. State the specific action, its scope and the named technology or delivery detail. The reviewers "
        "still ask what each piece of work came to, so end on what its own statements say it was for or put in place: who "
        "uses it and what they do with it. A result that another bullet of the section states is that bullet's: "
        "never tell it again here in words, where it reads as a second gain. Use a result "
        "verb or state an effect only where one of this work's own statements says it happened. Wherever these instructions ask for a result or an outcome, they mean every "
        f"bullet but {names}, and each of those is invalid without its result."
    )


def metric_type_is_outcome(metric_type: Any) -> bool:
    """Whether the career data types an approved metric as an outcome ("margin_outcome", "governance_outcome").

    The type decides, never the metric's words. Every other type names what was measured ("finding_remediation_count",
    "adoption_acceleration_metric") and does not say whether that is a result.
    """
    return str(metric_type or "").strip().lower().rsplit("_", 1)[-1] == "outcome"


def experience_bullet_mandatory_proof(row: Any) -> tuple[str, str]:
    """``(kind, text)`` of the one proof a bullet slot's writer must state (``("", "")`` for none).

    A row the allocation stamped carries ``bullet_proof_kind`` / ``bullet_proof_text``; any other
    row (an older plan, a plan-fact projection, a metric detail row) is derived the same way: the
    allocated metric when it has a figure of its own (``metric_has_own_figure``) or the career data types it as
    an outcome (``metric_type_is_outcome``), otherwise the role episode's ``root_claim_outcome`` (or
    ``claim_outcome``) when it states a result.
    """
    from collections.abc import Mapping

    from apps_rg.runtime.contracts.metric_lexical_primitives import metric_has_own_figure

    if not isinstance(row, Mapping):
        return "", ""
    if BULLET_PROOF_KIND_KEY in row:
        kind = str(row.get(BULLET_PROOF_KIND_KEY) or "").strip()
        text = " ".join(str(row.get(BULLET_PROOF_TEXT_KEY) or "").split())
        return (kind, text) if kind and text else ("", "")
    metric_text = " ".join(str(row.get("metric_text") or row.get("metric_raw") or row.get("metric") or "").split())
    if metric_has_own_figure(metric_text):
        return BULLET_PROOF_QUANTIFIED_METRIC, metric_text
    if metric_text and metric_type_is_outcome(row.get("metric_type")):
        return BULLET_PROOF_BUSINESS_OUTCOME, metric_text
    outcome = business_outcome_proof_text(str(row.get("root_claim_outcome") or row.get("claim_outcome") or ""))
    return (BULLET_PROOF_BUSINESS_OUTCOME, outcome) if outcome else ("", "")


# Sibling bullet slots of one section carry distinct display figures. The section's overlap check
# allows each normalized figure once per section (overlap_policy max_number_unit_occurrences_per_section),
# so the proofs the allocation hands sibling slots use the overlap engine's own figure normalization
# (text_units.extract_normalized_number_units). Run 2186a600ca45 handed bul_slalom_001 and
# bul_slalom_002 stated results that both carried "100%", and the first draft failed that check.
BULLET_SIBLING_FIGURES_KEY = "bullet_sibling_owned_figures"


def bullet_result_figures(text: str) -> tuple[str, ...]:
    """The result figures ``text`` states: its normalized proof figures, calendar years left out."""
    return tuple(f for f in bullet_proof_figures(text) if not re.fullmatch(r"(?:19|20)\d\d", f.strip("$+")))


def bullet_proof_figures(text: str) -> list[str]:
    """The figures a proof states, normalized as the overlap engine counts them, in order."""
    from apps_rg.runtime.quality.text_units import extract_normalized_number_units

    return list(dict.fromkeys(extract_normalized_number_units(str(text or ""))))


def distinct_sibling_bullet_proofs(rows: Sequence[Any]) -> list[dict[str, Any]]:
    """One bullet section's slot rows with sibling-distinct proofs and the figures siblings own.

    Each slot's proof is derived from the row itself (``experience_bullet_mandatory_proof`` without
    the stamped keys), so the pass is idempotent. Quantified-metric proofs claim their figures first,
    in slot order; a metric whose figure a sibling metric already claimed falls back to the slot's
    stated result when that result repeats no claimed figure. Stated results then claim their figures
    in slot order. Every row gets ``BULLET_PROOF_KIND_KEY`` / ``BULLET_PROOF_TEXT_KEY`` and
    ``BULLET_SIBLING_FIGURES_KEY``: the figures other slots of the section own, each with its slot.
    """
    from collections.abc import Mapping

    stamped = (BULLET_PROOF_KIND_KEY, BULLET_PROOF_TEXT_KEY, BULLET_SIBLING_FIGURES_KEY)
    out = [dict(row) for row in rows if isinstance(row, Mapping)]
    order = sorted(range(len(out)), key=lambda i: str(out[i].get("claim_unit_id") or ""))
    proofs: dict[int, tuple[str, str]] = {}
    owner: dict[str, int] = {}
    for i in order:
        base = {k: v for k, v in out[i].items() if k not in stamped}
        kind, text = experience_bullet_mandatory_proof(base)
        if kind != BULLET_PROOF_QUANTIFIED_METRIC:
            continue
        figures = bullet_proof_figures(text)
        if any(f in owner for f in figures):
            outcome = business_outcome_proof_text(str(base.get("root_claim_outcome") or base.get("claim_outcome") or ""))
            if outcome and not any(f in owner for f in bullet_proof_figures(outcome)):
                proofs[i] = (BULLET_PROOF_BUSINESS_OUTCOME, outcome)
                continue
        proofs[i] = (kind, text)
        for f in figures:
            owner.setdefault(f, i)
    for i in order:
        if i not in proofs:
            base = {k: v for k, v in out[i].items() if k not in stamped}
            proofs[i] = experience_bullet_mandatory_proof(base)
        if proofs[i][0] == BULLET_PROOF_BUSINESS_OUTCOME:
            for f in bullet_proof_figures(proofs[i][1]):
                owner.setdefault(f, i)
    for i in order:
        out[i][BULLET_PROOF_KIND_KEY], out[i][BULLET_PROOF_TEXT_KEY] = proofs[i]
        out[i][BULLET_SIBLING_FIGURES_KEY] = [
            {"figure": f, "claim_unit_id": str(out[j].get("claim_unit_id") or "")}
            for f, j in owner.items()
            if j != i
        ]
    return out


def bullet_sibling_figures_rule(owned: Any) -> str:
    """The writer line naming the figures sibling slots own ("" when none)."""
    rows = [r for r in (owned or ()) if isinstance(r, dict) and str(r.get("figure") or "").strip()]
    if not rows:
        return ""
    shown = ", ".join(
        f"{r['figure']} ({str(r.get('claim_unit_id') or '').rsplit(':', 1)[-1]})" for r in rows
    )
    return (
        f"SIBLING FIGURES: other bullets of this section own these figures: {shown}. The section allows each "
        "figure once, so never write one of them in this bullet, even where this slot's evidence or mandatory "
        "result repeats it. State this slot's own mandatory result without the figure; leave out any other result "
        "the figure measures, because told again in words it reads as a second gain."
    )


# The figure tokens the IBM metric-anchor check (validators/ibm_x2/metric_and_overlap_checks.py) finds in a slot's
# metric. A metric with none ("... compressed from weeks to hours ...") passes only word for word: reading a
# reworded change means deciding from grammar what changed, and every such reading tried also credited the change
# to other work.
METRIC_ANCHOR_TOKEN_RE = re.compile(r"[\$\d][\$\d\.\,\%a-z\-]*")


def bullet_quantified_proof_note(metric: str, sentence: str = "") -> str:
    """How a bullet writer uses the slot's quantified metric: the figure and its meaning are fixed, the wording is
    not. A metric with no figure token is read word for word, in its own text or in the claim ``sentence``
    approved for the same metric ("... modernization compressed ... cycles from weeks to hours"), which reads
    as a sentence where the metric's label does not ("delivering ... cycles compressed from weeks to hours").
    The check accepts either, but only the sentence is shown: offered both, a writer took the label and joined
    it on with "and", and the section and whole-resume judges marked the bullet as hard to read.

    Run 49: told to include the metric "exactly", the writer copied "traceable M&A technology-integration
    synergy" into a bullet that both section judges and the whole-resume review marked as jargon.
    """
    if not METRIC_ANCHOR_TOKEN_RE.search(str(metric or "").lower()):
        wordings = approved_result_wordings(metric, sentence)
        if len(wordings) < 2:
            return "MANDATORY: include this exact quantified metric proof, word for word, in bullet_text within the single sentence"
        if is_experience_strong_action_verb(text_opening_word(wordings[0])):
            from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
                check_bullet_technical_specificity_floor,
                check_experience_bullet_evidence_density,
            )

            whole = all(
                check("", wordings[0]).passed
                for check in (check_experience_bullet_evidence_density, check_bullet_technical_specificity_floor)
            )
            ending = (
                "so it is a whole bullet by itself: end there, or add only a detail its own statements give about that "
                "same work"
                if whole
                else "but the bullet check also needs a named technology or method: add one that its own statements give "
                "for that same work"
            )
            return (
                f'MANDATORY: bullet_text opens with this approved sentence word for word: "{wordings[0]}". It tells the '
                f"work and its result, {ending}, and never join other work to it"
            )
        return (
            f'MANDATORY: bullet_text states this approved sentence word for word: "{wordings[0]}". It reads as a '
            "sentence by itself: tell the work first, then join it on with ', and' so the whole bullet stays one "
            "ordinary sentence; only the letter case of its first word may change"
        )
    return (
        "MANDATORY: state this quantified metric proof in bullet_text within the single sentence, with its "
        "exact figure and what that figure measures. The figure and the meaning are fixed; the wording is not: "
        "RESTATE SOURCE WORDING PLAINLY applies to this line. "
        f"Say in plain words what a coined label in it means, but {metric_restatement_form_rule()}"
    )


def bullet_unquantified_metric_note(metric: str, proof: str) -> str:
    """The writer's note beside an allocated metric with no figure of its own: the slot's result, or a detail."""
    if metric and metric == proof:
        return "an approved result with no figure: it is this slot's mandatory_result below, so state no figure for it"
    return bullet_metric_detail_note(slot_has_result=bool(proof))


def bullet_metric_detail_note(*, slot_has_result: bool = True) -> str:
    """How a bullet writer uses an allocated metric that has no figure of its own.

    ``slot_has_result`` is ``row_states_result``, the test the evidence check waives the result by. A slot without
    one has only this detail to end on. Told to state a result, its writer turned "migrating legacy wrappers to
    LangGraph" into "eliminated legacy wrappers", which both judges refused.
    """
    if slot_has_result:
        return (
            "delivery detail, not a quantified result: name it as what was built or delivered, never as "
            "the bullet's result or its only claim"
        )
    return (
        "this slot's approved text states work and no business result, so this delivered detail completes the "
        "bullet, as something the candidate did or built, never as an add-on ('delivered with ...'). Where the detail is "
        "a step of the slot's own work, tell both as one action. Where it is other work, tell the slot's work first, then "
        "the detail as a second thing done, joined by 'and' with its own verb: neither is ever 'part of' the other. Say "
        "each in one short clause and leave out the rest of the slot's scope wording. State an effect only where one of "
        "this work's own statements says it happened: work moved off old code was moved, not said to be eliminated, reduced or enabled"
    )


_PROOF_LIST_SPLIT_RE = re.compile(r",\s+(?:and\s+)?|\s+and\s+")


def figure_capped_proof(outcome: str) -> str:
    """A stated result cut to the figure-stacking limits the bullet gate applies.

    Each slot's mandatory result is handed to the writer as the bullet's proof. A result that lists
    more same-figure or absolute outcomes than one bullet may state (run 44's bul_slalom_004:
    "100% deterministic gate conformance, 100% citation accuracy, 100% abstention precision, and 100%
    provenance coverage with zero leakage", four 100% figures and five absolute outcomes against caps
    of 2 and 3) keeps its leading outcomes, in the evidence's own words, up to the caps; the rest of the
    list is dropped, never reworded. A result within the caps is returned unchanged.
    """
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_bullet_figure_stacking

    text = " ".join(str(outcome or "").split())
    if not text or check_bullet_figure_stacking("", text).passed:
        return text
    items = [part for part in _PROOF_LIST_SPLIT_RE.split(text.rstrip(".")) if part.strip()]

    def joined(parts: list[str]) -> str:
        body = parts[0] if len(parts) == 1 else (
            f"{parts[0]} and {parts[1]}" if len(parts) == 2 else ", ".join(parts[:-1]) + f", and {parts[-1]}"
        )
        return body + "."

    kept: list[str] = []
    for item in items:
        if not check_bullet_figure_stacking("", joined([*kept, item])).passed:
            break
        kept.append(item)
    return joined(kept) if kept else text


def bullet_business_outcome_proof_rule(outcome: str) -> str:
    """The mandatory-result line for a bullet slot whose proof is its role episode's outcome.

    It asks for exactly what ``check_experience_bullet_evidence_density`` passes: a specific action
    first, a concrete delivery detail, and a stated business or delivery result.
    """
    actions = ", ".join(BULLET_PROOF_ACTION_VERB_EXAMPLES)
    result_verbs = bullet_result_verbs_as_achieved()
    openers = ", ".join(v.capitalize() for v in result_verbs[:4])
    results = ", ".join(result_verbs[:-1]) + f", or {result_verbs[-1]}"
    return (
        f"mandatory_result: {figure_capped_proof(outcome)} (MANDATORY: this slot has no quantified "
        "metric, so this verified business or delivery result is its proof. Open the bullet with a specific "
        f"past-tense action verb such as {actions}, or a result verb such as {openers}; name what was built "
        f"or delivered; and state this result as achieved in the same sentence with a past-tense result verb "
        f"such as {results} (', which {_named_or_first(result_verbs, 'compressed')} ...'), never as a "
        "'to <verb>' purpose clause. "
        "A result verb says only what this line or the evidence says happened: work moved off old code was moved, "
        "and never becomes old code 'eliminated'. "
        "When this line tells the work and then what it achieved ('Strengthened A, B and C, improving D'), A, B "
        "and C are the work and only D is the result: open with the work (the whole in one plain phrase, or the parts "
        "this bullet's point needs), state D as achieved, and never write "
        "one piece of that work as the cause of another ('built B, which strengthened A'). "
        "When this line itself names what was built ('Built X'), X is this bullet's work: open with it and state "
        "what its own statement says it did or delivered, never X as a second clause of a bullet about other work. "
        "When this line lists several results, state the ones this bullet's point needs, at least one, in a few plain words. "
        "Drop figures beyond the figure stacking cap and any detail the executive summary owns, never the "
        "result itself; a bullet that only describes what was built is invalid. State the result in plain "
        "words with its meaning unchanged: a coined label in it is restated, never copied (RESTATE SOURCE "
        "WORDING PLAINLY).)"
    )


# ---------------------------------------------------------------------------
# Role-narrative opening word vs its companion bullets (every role-narrative prompt and the
# overlap engine's NARRATIVE_TO_BULLET_SHARED_OPENER check)
# ---------------------------------------------------------------------------
# A companion bullet line as the narrative prompt and the overlap check both receive it: an
# optional list marker and an optional "bul_<id>:" label precede the bullet text.
COMPANION_BULLET_PREFIX_RE: re.Pattern[str] = re.compile(r"^(?:[-•*]\s*)?(?:bul_[a-z0-9_]+\s*:\s*)?", re.IGNORECASE)


def text_opening_word(text: str) -> str:
    """The opening word the overlap check compares between a narrative and a companion bullet."""
    return (str(text or "").strip().split() or [""])[0].lower().strip(",.:;-")


def companion_bullet_lines(bullets: Any) -> list[str]:
    """Companion bullet texts without list markers or ``bul_<id>:`` labels (text block or rows)."""
    from collections.abc import Mapping

    if isinstance(bullets, str):
        raw_lines = [ln.strip() for ln in bullets.splitlines() if ln.strip()]
    else:
        raw_lines = []
        for item in bullets or ():
            if isinstance(item, Mapping):
                txt = str(item.get("bullet_text") or item.get("text") or "").strip()
            else:
                txt = str(item or "").strip()
            if txt:
                raw_lines.append(txt)
    return [cleaned for ln in raw_lines if (cleaned := COMPANION_BULLET_PREFIX_RE.sub("", ln).strip())]


def companion_bullet_opening_verbs(bullets: Any) -> tuple[str, ...]:
    """Opening words the companion bullets use, in bullet order: a narrative must open with none."""
    used: list[str] = []
    for line in companion_bullet_lines(bullets):
        word = text_opening_word(line)
        if word and word not in used:
            used.append(word)
    return tuple(used)


def narrative_opener_examples(candidates: Sequence[str], companion_bullets: Any) -> tuple[str, ...]:
    """The example narrative openers a prompt may suggest: those no companion bullet opens with."""
    used = set(companion_bullet_opening_verbs(companion_bullets))
    return tuple(verb for verb in candidates if text_opening_word(verb) not in used)


def narrative_companion_opener_rule(companion_bullets: Any) -> str:
    """The narrative prompt line naming the companion bullets' opening verbs it must not open with."""
    used = companion_bullet_opening_verbs(companion_bullets)
    if not used:
        return ""
    return (
        "FORBIDDEN COMPANION OPENERS: the narrative must not open with a word any companion bullet opens with "
        f"({', '.join(word.capitalize() for word in used)}); a narrative that shares its opening word with a "
        "companion bullet fails the overlap check."
    )


# ---------------------------------------------------------------------------
# Role-narrative employer and client descriptors (role-episode narrative prompt, its rewrite
# turn, and the narrative X2 gate)
# ---------------------------------------------------------------------------
# Generic size and tier qualifiers for a client or employer segment. A narrative may use one only
# when the role header or an allowed fact states it. No employer- or candidate-specific entry.
NARRATIVE_SEGMENT_QUALIFIERS: tuple[str, ...] = (
    "middle-market", "middle market", "mid-market", "midmarket", "mid-size", "mid-sized", "midsize",
    "midsized", "small-business", "small business", "small and medium", "smb", "sme",
    "large-cap", "mid-cap", "small-cap", "fortune 50", "fortune 100", "fortune 200", "fortune 500",
    "fortune 1000", "global 2000", "tier-1", "tier 1", "tier-2", "tier 2", "top-tier", "blue-chip",
)
# The qualifiers the prompt names as examples (each one is in the gate's list above).
NARRATIVE_SEGMENT_QUALIFIER_PROMPT_EXAMPLES: tuple[str, ...] = ("mid-size", "small-business", "fortune 500", "tier-1")
NARRATIVE_SEGMENT_QUALIFIER_GATE_SUFFIX = "segment_qualifier_grounded"


def narrative_descriptor_grounding_prompt_rule() -> str:
    """How a role narrative may describe the employer and its clients."""
    examples = "', '".join(NARRATIVE_SEGMENT_QUALIFIER_PROMPT_EXAMPLES)
    return (
        "EMPLOYER AND CLIENT DESCRIPTORS: say what kind of organization the employer was, who its clients "
        "were, and which segment they belonged to only in words that ROLE_HEADER, ROLE_EPISODE_CONTEXT, or an "
        "allowed fact states. The skill phrases in GRAPH_SKILL_EVIDENCE are ranking vocabulary, never a source "
        "for those descriptors. Do not add a business-model noun for the employer, a client type, or a size or "
        f"tier qualifier (such as '{examples}') that none of those three sources states; when they give no "
        "descriptor, name the work itself and leave the employer and its clients undescribed."
    )


def narrative_unsupported_segment_qualifiers(narrative: str, evidence_text: str) -> list[str]:
    """Segment qualifiers the narrative uses that its evidence text never states."""
    def _norm(text: str) -> str:
        return re.sub(r"\s+", " ", str(text or "").lower())

    narr, evidence = _norm(narrative), _norm(evidence_text)
    hits: list[str] = []
    for term in NARRATIVE_SEGMENT_QUALIFIERS:
        pattern = rf"(?<![\w-]){re.escape(term)}(?![\w-])"
        if re.search(pattern, narr) and not re.search(pattern, evidence):
            hits.append(term)
    return hits


_JUDGE_FINDING_SPAN_RE = re.compile(r"^(?P<check>[a-z0-9_]+) \[(?P<tag>[A-Z0-9_]+)\]: (?P<span>.+)$", re.DOTALL)
_SPAN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z']+")
_SPAN_FUNCTION_WORDS: frozenset[str] = JUDGE_SPAN_FUNCTION_WORDS


def judge_quoted_failure_spans(x1d_rows: Sequence[Any]) -> list[dict[str, Any]]:
    """Every span a failing judge quoted from the draft, with its check id, tag, and judge.

    Reads the ``<check_id> [<TAG>]: <span>`` findings the v3 judge parser emits. ``unsupported``
    marks spans the judge tied to a hallucinated-fact check.
    """
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in x1d_rows or ():
        if not isinstance(row, dict) or row.get("advisory_only") or row.get("pass"):
            continue
        unsupported = {str(s).strip() for s in (row.get("unsupported_claims") or []) if str(s).strip()}
        for finding in row.get("findings") or []:
            match = _JUDGE_FINDING_SPAN_RE.match(str(finding).strip())
            if not match:
                continue
            check, span = match.group("check"), match.group("span").strip()
            if (check, span) in seen:
                continue
            seen.add((check, span))
            out.append({
                "check_id": check, "failure_tag": match.group("tag"), "span": span,
                "judge": str(row.get("provider_key") or row.get("provider_name") or "judge"),
                "unsupported": span in unsupported or match.group("tag") == "HALLUCINATED_FACT",
            })
    return out


def span_words_absent_from_evidence(span: str, evidence_text: str) -> list[str]:
    """Content words of a quoted span that the evidence text does not contain (6-letter stem match)."""
    stems = {w.lower()[:6] for w in _SPAN_WORD_RE.findall(str(evidence_text or ""))}
    absent: list[str] = []
    for word in _SPAN_WORD_RE.findall(str(span or "")):
        low = word.lower()
        if len(low) < 4 or low in _SPAN_FUNCTION_WORDS or low[:6] in stems or low in absent:
            continue
        absent.append(low)
    return absent


def judge_quoted_span_rewrite_block(x1d_rows: Sequence[Any], *, evidence_text: str = "") -> str:
    """Rewrite-turn block quoting each failing judge span verbatim ("" when no judge quoted one).

    For a span tied to a grounding check it also names the span's words that the writer's
    evidence does not contain, and forbids swapping in another unsupported descriptor.
    """
    spans = judge_quoted_failure_spans(x1d_rows)
    if not spans:
        return ""
    lines = ["JUDGE_QUOTED_SPANS (verbatim from your prior draft; each one failed the named check):"]
    for row in spans:
        line = f'- {row["check_id"]} [{row["failure_tag"]}] ({row["judge"]}): "{row["span"]}"'
        if row["unsupported"] and evidence_text:
            absent = span_words_absent_from_evidence(row["span"], evidence_text)
            if absent:
                line += f" | words in this span that your evidence does not contain: {', '.join(absent)}"
        lines.append(line)
    if any(row["unsupported"] for row in spans):
        lines.append(
            "GROUNDING REPAIR: the allowed evidence does not support the quoted wording. Remove the unsupported "
            "words and do not replace them with a different descriptor of the employer, its clients, their "
            "segment, or the engagement that the evidence also lacks. " + narrative_descriptor_grounding_prompt_rule()
        )
    return "\n".join(lines)
