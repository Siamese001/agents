"""apps_rg-specific metric canonicalization, visibility, and lexical primitives.

Composes cross-subsystem stdlib primitives from
``infrastructure.types.metric_lexical_primitives`` with domain-specific metric
normalization, visibility matching, and stopword catalogs for C0 allocation,
section lanes, and X2 validators.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Final, Mapping, Sequence

from infrastructure.types.metric_lexical_primitives import (
    COMMON_LEXICAL_STOPWORDS,
    METRIC_DOLLAR_PAT,
    METRIC_PERCENT_PAT,
    METRIC_SCALE_PAT,
    NUMERIC_TOKEN_RE,
    SURFACE_NORM_RE,
    TOKEN_RE,
    WORD_RE,
    WORD_TOKEN_RE,
    extract_normalized_dollars,
    extract_numeric_tokens,
    normalize_dollar_token,
    surface_norm,
    tokenize_words,
)

DIGIT_LETTER_RE: Final[re.Pattern[str]] = re.compile(r"(?<=\d)(?=[a-z])|(?<=[a-z])(?=\d)")

VISIBLE_METRIC_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\$|\busd\s*)\d+(?:\.\d+)?\s*(?:m|million|b|billion)?\b|"
    r"\b\d+(?:\.\d+)?\s*(?:%|percent\b|percentage\b|x\b|times\b)|"
    r"\b\d+(?:\.\d+)?\+?\s*(?:countries|clients|customers|partners|teams|"
    r"workflows|platforms|products|programs|markets|regions|applications|systems)\b",
    re.I,
)

# General figure shapes only. An employer figure phrase ("6 months to 3 weeks") and "99.9%" used to
# be listed as their own alternatives; each sat behind an alternative that already matches at the
# same position, so neither could ever match (ADV4-7, pinned by test_metric_pattern_has_no_employer_phrase).
METRIC_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(\d+(?:\.\d+)?%|\$[\d,.]+[MBK]?|\d+\s*(?:months?|weeks?|days?))",
    re.IGNORECASE,
)

MATERIAL_METRIC_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\b\d+(?:\.\d+)?%|\$[\d,]+(?:\.\d+)?[MBKmbk]?)\b",
    re.IGNORECASE,
)

# The one IBM hold list. The operator holds the $15M figure and the overloaded 25/30/35/40%
# percentages out of the IBM sections and the executive summary. Every IBM prompt that names the
# hold, every X2 gate that enforces it, every producer that offers an IBM row a metric, and the
# pre-drafting plan check read these tuples through scan_held_figures; there is no second list.
# The $30M cloud and AI transformation portfolio is not held: the operator released it on
# 12/16/2026 for the sections its skill row allows (executive_summary, ibm_narrative, ibm_bullets),
# so no $30M spelling is held (the gate's old "30m cloud pak" substring blocked one).
IBM_HELD_DOLLAR_FIGURES: Final[tuple[str, ...]] = ("$15M",)
IBM_HELD_PERCENT_FIGURES: Final[tuple[str, ...]] = ("25%", "30%", "35%", "40%")
# Held in the IBM sections only (the executive summary leaves it): the IBM evidence quarantines
# figures "mutated from verified 25%/50%", so 50% is held with 25%.
IBM_SECTION_HELD_PERCENT_FIGURES: Final[tuple[str, ...]] = ("50%",)
# Words that, after a held dollar figure written without its sign, still state that figure
# ("15M incremental revenue" is the $15M alliance revenue). A bare "15M" is too ambiguous to hold.
IBM_HELD_SIGNLESS_DOLLAR_CONTEXT: Final[dict[str, tuple[str, ...]]] = {"$15M": ("incremental",)}
# No slot may state a held figure, not even a slot whose own approved metric is one. The operator
# ruled on 12/18/2026 that $15M and 30% stay held everywhere, which retired the old exemptions for
# bul_ibm_005 ($15M) and bul_ibm_002 (30%). The mapping stays as the one place a future operator
# decision would list a slot; an empty mapping means the hold applies to every slot.
IBM_HELD_FIGURE_SLOT_EXEMPTIONS: Final[dict[str, tuple[str, ...]]] = {}
IBM_HELD_FIGURE_PLACEHOLDER = "[held figure]"
# The sections whose X2 hold gates reject a held figure (x2_ibm_hold_metric_forbidden_in_output,
# x2_ibm_narrative_hold_metric_forbidden) and whose planned rows the pre-drafting plan check scans.
IBM_HELD_FIGURE_SECTIONS: Final[tuple[str, ...]] = ("ibm_bullets", "ibm_narrative")
# The executive summary holds the IBM figures except the IBM-section-only 50%.
EXECUTIVE_SUMMARY_HELD_FIGURES: Final[tuple[str, ...]] = (*IBM_HELD_PERCENT_FIGURES, *IBM_HELD_DOLLAR_FIGURES)
# The value bar restates summary-level figures from the base resume ("$15M Cloud Co-Sell",
# "30%-40% Cost Takeout"), so it holds the executive-summary set: the operator ruled on 12/18/2026
# that $15M and 30% stay held everywhere.
VALUE_BAR_SECTION_ID: Final[str] = "value_bar"
SUMMARY_LEVEL_HELD_FIGURE_SECTIONS: Final[tuple[str, ...]] = ("executive_summary", VALUE_BAR_SECTION_ID)


def ibm_section_held_figures() -> tuple[str, ...]:
    """Every figure the IBM bullet and narrative hold gates reject, in label order."""
    return (*IBM_HELD_PERCENT_FIGURES, *IBM_SECTION_HELD_PERCENT_FIGURES, *IBM_HELD_DOLLAR_FIGURES)


def held_figures_for_section(section_id: str) -> tuple[str, ...]:
    """The held figures ``section_id`` may not state: the IBM set, the executive-summary set, or none."""
    section = str(section_id or "").strip().lower()
    if section in IBM_HELD_FIGURE_SECTIONS:
        return ibm_section_held_figures()
    if section in SUMMARY_LEVEL_HELD_FIGURE_SECTIONS:
        return EXECUTIVE_SUMMARY_HELD_FIGURES
    return ()


def ibm_held_metric_figures_label() -> str:
    """The held IBM figures as the prompt and the X2 gates both name them: ``25/30/35/40/50%, $15M``."""
    percents = "/".join(figure.rstrip("%") for figure in (*IBM_HELD_PERCENT_FIGURES, *IBM_SECTION_HELD_PERCENT_FIGURES)) + "%"
    return ", ".join((percents, *IBM_HELD_DOLLAR_FIGURES))


def ibm_held_figure_slot_exemption_rule() -> str:
    """The bullet-prompt line naming the slots whose own approved metric may state a held figure."""
    if not IBM_HELD_FIGURE_SLOT_EXEMPTIONS:
        return (
            "- Held figures have no slot exceptions: no bullet states a held figure, even when it is that slot's own "
            "approved_metric; write that slot's outcome without the figure. Evidence anchors show held figures as "
            f"{IBM_HELD_FIGURE_PLACEHOLDER}."
        )
    shown = "; ".join(f"{slot}: {', '.join(figs)}" for slot, figs in IBM_HELD_FIGURE_SLOT_EXEMPTIONS.items())
    return (
        f"- Held-figure slot exceptions: only these slots may state a held figure, and only when it is that slot's "
        f"own approved_metric ({shown}); every other slot and the narrative never state one. Evidence anchors show "
        f"other held figures as {IBM_HELD_FIGURE_PLACEHOLDER}."
    )


# Spellings a held figure can take. Each held figure is one canonical token ("30%", "$15M"); the
# scanner normalizes the ways a writer or a fact row can spell it, so the hold cannot be passed by
# rewording: "$15MM", "USD 15M", "US$15 million", "$15,000,000", "15 million", "fifteen million
# dollars", "thirty percent", "30-percent", "30 pct", "30 per cent". A different number never
# matches: "$150M", "150%", "$30M", "1.5M", "$15.5M", "13%" and "0.50%" are not held figures.
_HELD_NUMBER_WORDS: Final[dict[str, str]] = {
    "15": "fifteen",
    "25": r"twenty[\s-]?five",
    "30": "thirty",
    "35": r"thirty[\s-]?five",
    "40": "forty",
    "50": "fifty",
}
_HELD_PERCENT_UNIT = r"(?:%|percent\b|per\s+cent\b)"
# "30-40%", "$10-15M": the unit is written once, after the second end, and belongs to both.
_RANGE_END = rf"(?:\d+(?:\.\d+)?|{'|'.join(_HELD_NUMBER_WORDS.values())})"
_RANGE_JOIN = r"\s*(?:-|\u2013|\u2014|\bto\b)\s*"
_HELD_MILLION_UNIT = r"(?:mm|mn|mil|million|m)\b"
_HELD_CURRENCY_PREFIX = r"(?:US\s*\$|\$|\bUSD\s*)"
_HELD_CURRENCY_SUFFIX = r"(?:dollars|usd)\b"
# A number word is not the held figure when it ends a larger number ("one hundred thirty percent").
_NOT_AFTER_HUNDRED = r"(?<!hundred )(?<!hundred-)(?<!hundred and )"


def _held_figure_pattern(figure: str) -> re.Pattern[str]:
    number = figure.strip("$%M")
    digits = rf"{re.escape(number)}(?:\.0+)?"
    word = _HELD_NUMBER_WORDS.get(number)
    if figure.endswith("%"):
        # A range with this figure at either end is one figure: masking one end left "30-[held figure]".
        unit = rf"\s*-?\s*(?:{_HELD_PERCENT_UNIT}|pct\b)"
        end = rf"(?:{digits}|{word})" if word else digits
        # A whole number only: "150%" and "0.50%" are not "50%".
        alternatives = [
            rf"(?<![\w.$]){end}{_RANGE_JOIN}{_RANGE_END}{unit}",
            rf"(?<![\w.$]){_RANGE_END}{_RANGE_JOIN}{end}{unit}",
            rf"(?<![\d.]){digits}\s*-?\s*{_HELD_PERCENT_UNIT}",
            # "30 pct" / "30pct" as prose, never inside an identifier such as skill_nps_25pct
            rf"(?<![\w.]){digits}\s*-?\s*pct\b",
        ]
        if word:
            alternatives.append(rf"{_NOT_AFTER_HUNDRED}\b{word}[\s-]*(?:{_HELD_PERCENT_UNIT}|pct\b)")
        return re.compile("|".join(alternatives), re.IGNORECASE)
    # Held dollar figures are whole millions ("$15M").
    full = re.escape(f"{int(number) * 1_000_000:,}")
    end = rf"(?:{digits}|{word})" if word else digits
    signed, unit = rf"(?:{_HELD_CURRENCY_PREFIX}\s*)", rf"(?:\s*-?\s*{_HELD_MILLION_UNIT})"
    alternatives = [
        # A range with this figure at either end is one figure: $10-15M, $15M to $20M, $10 to 15 million
        *(
            rf"(?<![\w.,$]){signed}{first}{unit}?{_RANGE_JOIN}{signed}?{second}{unit}"
            for first, second in ((end, _RANGE_END), (_RANGE_END, end))
        ),
        # 10 to 15 million
        *(
            rf"(?<![\w.,$]){first}(?:\s*million)?{_RANGE_JOIN}{second}\s*-?\s*(?:mm|mn|million)\b"
            for first, second in ((end, _RANGE_END), (_RANGE_END, end))
        ),
        # $15M, $15MM, $15 mn, $15-million, USD 15M, US$15 million
        rf"{_HELD_CURRENCY_PREFIX}\s*{digits}\s*-?\s*{_HELD_MILLION_UNIT}",
        # $15,000,000 / 15,000,000 dollars (never $15,000,000,000)
        rf"{_HELD_CURRENCY_PREFIX}\s*{full}(?!,?\d)",
        rf"(?<![\d.,]){full}(?!,?\d)\s*{_HELD_CURRENCY_SUFFIX}",
        # 15 million, 15MM, 15mn (a bare "15M" is too ambiguous to hold without context)
        rf"(?<![\d.,]){digits}\s*-?\s*(?:mm|mn|million)\b",
        # 15M USD, 15M dollars
        rf"(?<![\d.,]){digits}\s*(?:m|mil)\s*{_HELD_CURRENCY_SUFFIX}",
    ]
    if word:
        alternatives.append(rf"{_NOT_AFTER_HUNDRED}\b{word}[\s-]+million\b")
    for context in IBM_HELD_SIGNLESS_DOLLAR_CONTEXT.get(figure, ()):
        alternatives.append(rf"(?<![\d.,$]){digits}\s*(?:m|million)\s+{re.escape(context)}\b")
    return re.compile("|".join(alternatives), re.IGNORECASE)


_IBM_HELD_FIGURE_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (figure, _held_figure_pattern(figure)) for figure in ibm_section_held_figures()
)
# The same patterns with the preposition that introduces the figure ("by 30%", "up to $15M"), for
# the two deterministic strips below; matching never differs from _IBM_HELD_FIGURE_PATTERNS.
_HELD_FIGURE_LEAD_IN = r"(?:\b(?:by|of|to|at|up\s+to|achieving|delivering|driving|with)\s+)?"
_IBM_HELD_FIGURE_STRIP_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (figure, re.compile(f"{_HELD_FIGURE_LEAD_IN}(?:{pattern.pattern})", pattern.flags))
    for figure, pattern in _IBM_HELD_FIGURE_PATTERNS
)


def ibm_held_figure_patterns() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """``(figure, pattern)`` for every IBM-section held figure, as the hold gates match them."""
    return _IBM_HELD_FIGURE_PATTERNS


def _barred(section_id: str, slot_id: str) -> set[str]:
    exempt = set(IBM_HELD_FIGURE_SLOT_EXEMPTIONS.get(str(slot_id or ""), ()))
    return {figure for figure in held_figures_for_section(section_id) if figure not in exempt}


def scan_held_figures(text: str, *, section_id: str, slot_id: str = "") -> list[str]:
    """The held figures ``text`` states that ``section_id`` may not (canonical spelling, label order).

    The one held-figure predicate: the IBM X2 hold gates, the pre-drafting plan check, the IBM
    prompt redaction and every producer that offers an IBM or executive-summary row a metric call it.
    """
    barred = _barred(section_id, slot_id)
    body = str(text or "")
    return [figure for figure, pattern in _IBM_HELD_FIGURE_PATTERNS if figure in barred and pattern.search(body)]


def scan_ibm_held_figures(text: str, *, slot_id: str = "") -> list[str]:
    """The held IBM figures ``text`` states (canonical spelling), minus ``slot_id``'s own exemptions."""
    return scan_held_figures(text, section_id="ibm_bullets", slot_id=slot_id)


def ibm_held_figure_slot_id(section_id: str, claim_unit_id: str) -> str:
    """The slot whose exemptions apply to a planned row: the bullet gate exempts by bullet id, the narrative gate none."""
    if str(section_id or "").strip().lower() != "ibm_bullets":
        return ""
    return str(claim_unit_id or "").split(":", 1)[-1]


def planned_ibm_held_figures(section_id: str, text: str, *, claim_unit_id: str = "") -> list[str]:
    """The held figures a planned IBM row would ask the writer to state; ``[]`` outside the IBM sections.

    The producers (allocator, IBM lane ingress, frozen-allocation composer) and the pre-drafting plan
    check (``model_free_preflight.plan_replay.check_planned_held_figures``) decide with this, so a
    metric the check rejects is never offered.
    """
    section = str(section_id or "").strip().lower()
    if section not in IBM_HELD_FIGURE_SECTIONS:
        return []
    return scan_held_figures(text, section_id=section, slot_id=ibm_held_figure_slot_id(section, claim_unit_id))


def strip_held_figures(text: str, *, section_id: str, slot_id: str = "") -> str:
    """``text`` without the held figures ``section_id`` may not state (and the preposition before each).

    For deterministic, model-free text only (the synthesized graph assembly and the mock-provider
    IBM backstop); a drafted section that states a held figure fails its X2 hold gate instead.
    """
    barred = _barred(section_id, slot_id)
    out = str(text or "")
    for figure, pattern in _IBM_HELD_FIGURE_STRIP_PATTERNS:
        if figure in barred:
            out = pattern.sub("", out)
    return out


def redact_ibm_held_figures(text: str, *, slot_id: str = "") -> str:
    """``text`` with every held figure ``slot_id`` may not state replaced by the placeholder."""
    barred = _barred("ibm_bullets", slot_id)
    out = str(text or "")
    for figure, pattern in _IBM_HELD_FIGURE_PATTERNS:
        if figure in barred:
            out = pattern.sub(IBM_HELD_FIGURE_PLACEHOLDER, out)
    return out


def ibm_held_metric_spellings() -> tuple[str, ...]:
    """Lower-case spellings of each IBM-section held figure (``25%`` ... ``50%``, ``$15m``, ``$15 m``)."""
    spellings: list[str] = [*IBM_HELD_PERCENT_FIGURES, *IBM_SECTION_HELD_PERCENT_FIGURES]
    for figure in IBM_HELD_DOLLAR_FIGURES:
        low = figure.lower()
        spellings.extend((low, f"{low[:-1]} {low[-1]}"))
    return tuple(spellings)


METRIC_EQUIVALENTS: Final[dict[str, str]] = {
    "percent": "pct",
    "percentage": "pct",
    "million": "m",
    "millions": "m",
    "billion": "b",
    "billions": "b",
    "dollars": "usd",
    "dollar": "usd",
}

# A whole number, never the tail of one: "1,200ms" reads as 1200, not 200.
_EXACT_NUMBER = r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
EXACT_METRIC_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"(?:\$|\busd\s*)" + _EXACT_NUMBER + r"\s*(m|million|b|billion|k)?\b", re.I), "USD"),
    (re.compile(r"\b" + _EXACT_NUMBER + r"\s*(%|percent\b|percentage\b)", re.I), "PERCENT"),
    (re.compile(r"(?:<\s*)?" + _EXACT_NUMBER + r"\s*(ms|milliseconds?)\b", re.I), "LATENCY_MS"),
    (re.compile(r"\b" + _EXACT_NUMBER + r"\s*(tb|gb)\b", re.I), "DATA_VOLUME"),
    (re.compile(r"\b" + _EXACT_NUMBER + r"\s*(x|times)\b", re.I), "MULTIPLIER"),
    (
        re.compile(
            r"\b" + _EXACT_NUMBER + r"\+?\s*(countries|clients|customers|partners|teams|"
            r"workflows|platforms|products|programs|markets|regions|applications|systems|"
            r"controls|records|databases|workloads|carriers|engineers|leaders)\b",
            re.I,
        ),
        "COUNT",
    ),
)


ENTAILMENT_NUMERIC_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"""
    (?P<currency>\$\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:mm|million|billion|thousand|bn|k|m|b)\b)?)
    | (?P<percent>\d[\d,]*(?:\.\d+)?\s*(?:%|percent\b))
    | (?P<multiplier>\d+(?:\.\d+)?\s*x\b)
    | (?P<worded>\d[\d,]*(?:\.\d+)?\s+(?:million|billion|thousand)\b)
    | (?P<bare>\d[\d,]*(?:\.\d+)?)
    """,
    re.IGNORECASE | re.VERBOSE,
)

ENTAILMENT_NORMALIZE_RE: Final[re.Pattern[str]] = re.compile(
    r"^\$?\s*(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<suffix>mm|million|billion|thousand|bn|k|m|b|%|percent|x)?$",
    re.IGNORECASE,
)

ENTAILMENT_SCALE_SUFFIXES: Final[dict[str, float]] = {
    "k": 1_000.0,
    "thousand": 1_000.0,
    "m": 1_000_000.0,
    "mm": 1_000_000.0,
    "million": 1_000_000.0,
    "b": 1_000_000_000.0,
    "bn": 1_000_000_000.0,
    "billion": 1_000_000_000.0,
}

COVERAGE_WS_RE: Final[re.Pattern[str]] = re.compile(r"\s+")

STOPWORDS: Final[frozenset[str]] = (
    COMMON_LEXICAL_STOPWORDS
    - frozenset({"a", "an", "as", "at", "be", "by", "in", "is", "it", "of", "on", "or", "to", "who"})
) | frozenset({"role", "episode", "bundle", "claim", "unit", "section", "slot", "root"})

NARRATIVE_LEDGER_STOPWORDS: Final[frozenset[str]] = frozenset(
    {"and", "for", "into", "that", "the", "with", "without"}
)
CITATION_REPAIR_STOPWORDS: Final[frozenset[str]] = frozenset(
    {"and", "for", "from", "into", "that", "the", "through", "with", "while"}
)
SOURCE_FACT_TOKEN_STOPWORDS: Final[frozenset[str]] = frozenset(
    {"ai", "and", "aws", "by", "cloud", "fact", "for", "gtm", "ibm", "led", "metric", "reb", "skill", "the", "to", "unify"}
)
SEMANTIC_OVERLAP_STOPWORDS: Final[frozenset[str]] = frozenset(
    {"a", "an", "and", "for", "in", "of", "on", "the", "to", "with"}
)
METRIC_STEM_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into",
        "is", "it", "of", "on", "or", "that", "the", "their", "this", "to", "was",
        "were", "with", "within", "across", "over", "under", "through", "via", "per",
        "using", "used", "while", "where", "which", "who",
    }
)
PROOF_FACT_COMPOSITION_CONNECTIVES: Final[frozenset[str]] = frozenset({"and", "for", "of", "the", "to"})
MODEL_SURFACE_NON_ANCHOR_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on",
        "that", "the", "their", "to", "with", "across", "built", "created", "delivered",
        "designed", "directed", "drove", "implemented", "led", "managed", "owned", "scaled",
    }
)


def normalize_metric_signature(value: str) -> str:
    """Normalize semantically equivalent metric surfaces for zero-reuse checks."""
    text = str(value or "").casefold().strip()
    text = text.replace("$", " usd ").replace("%", " pct ").replace("×", " x ")
    text = DIGIT_LETTER_RE.sub(" ", text)
    tokens = [METRIC_EQUIVALENTS.get(token, token) for token in WORD_RE.findall(text)]
    return " ".join(tokens)


def _exact_metric_pair(match: re.Match[str], base_unit: str) -> tuple[str, str]:
    number = str(match.group(1)).replace(",", "")
    suffix = str(match.group(2) or "").casefold() if match.lastindex and match.lastindex >= 2 else ""
    if base_unit == "USD" and suffix:
        scale = {"m": "M", "million": "M", "k": "K"}.get(suffix, "B")
        return number, f"USD_{scale}"
    if base_unit in {"COUNT", "DATA_VOLUME"} and suffix:
        return number, f"{base_unit}_{suffix.upper()}"
    return number, base_unit


def extract_exact_metric_value_unit(value: str) -> tuple[str, str]:
    """Extract an explicit outcome value/unit; standards such as SOC 2 are not metrics."""
    text = str(value or "").strip()
    for pattern, base_unit in EXACT_METRIC_PATTERNS:
        match = pattern.search(text)
        if match:
            return _exact_metric_pair(match, base_unit)
    return "", ""


def extract_exact_metric_value_units(value: str) -> frozenset[tuple[str, str]]:
    """Every explicit outcome value/unit pair in ``value``, by the same patterns as
    :func:`extract_exact_metric_value_unit`.

    Validators that compare rendered metrics against verified source text must
    read both sides with this one recognizer, so a metric the verified text
    carries ("sub-250ms") is never missed on one side and seen on the other.
    """
    text = str(value or "").strip()
    return frozenset(
        _exact_metric_pair(match, base_unit)
        for pattern, base_unit in EXACT_METRIC_PATTERNS
        for match in pattern.finditer(text)
    )


# "from 8 to 28 engineers" / "from 8 engineers to 28 engineers": a counted growth range.
_COUNTED_RANGE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b" + _EXACT_NUMBER + r"\s+(?:[a-z]+\s+)?to\s+" + _EXACT_NUMBER + r"\s+([a-z]+)\b", re.I
)
_COUNT_NOUN_STEM_CHARS: Final[int] = 5


def verified_range_count_pairs(text: str, verified_texts: Sequence[str]) -> frozenset[tuple[str, str]]:
    """The ``COUNT`` pairs ``text`` states as one range that a verified sentence states with the same two numbers.

    A source may name what was counted before the range ("scaled the engineering organization from 8 to 28"),
    where the exact recognizer sees no counted noun, while the resume says "from 8 to 28 engineers" (run 47).
    Both ends must match, in order, inside one verified sentence that also names the counted noun by its
    stem: "8 to 28 clients", "8 to 38 engineers" and a lone "28 engineers" do not match that source.
    """
    found: set[tuple[str, str]] = set()
    sentences = [s for body in verified_texts for s in re.split(r"(?<=[.;!?])\s+", str(body or ""))]
    for match in _COUNTED_RANGE_RE.finditer(str(text or "")):
        low, high, noun = match.group(1), match.group(2), match.group(3).casefold()
        stem = re.escape(noun[:_COUNT_NOUN_STEM_CHARS])
        same_range = re.compile(
            rf"(?<![\d.,$]){re.escape(low)}\s+(?:[a-z]+\s+)?to\s+{re.escape(high)}(?![\d%]|[.,]\d)", re.I
        )
        if any(same_range.search(s) and re.search(rf"\b{stem}", s, re.I) for s in sentences):
            found.update((value.replace(",", ""), f"COUNT_{noun.upper()}") for value in (low, high))
    return frozenset(found)


def one_significant_digit_lower_bound(value: str) -> str:
    """Round a verified number down to 1 significant digit (105 -> 100, $25M -> 20).

    This is the only derived "N+" lower bound generation prompts may render from
    a verified figure; validators accept exactly this value and nothing looser.
    """
    raw = str(value or "").replace(",", "").strip()
    try:
        number = float(raw)
    except ValueError:
        return ""
    if number < 1:
        return ""
    whole = int(number)
    magnitude = 10 ** (len(str(whole)) - 1)
    return str(whole // magnitude * magnitude)


def renders_sanctioned_lower_bound(text: str, rendered_value: str, verified_value: str) -> bool:
    """True when ``text`` renders ``rendered_value`` as an "N+" lower bound derived from ``verified_value``."""
    rendered = str(rendered_value or "").replace(",", "").strip()
    if not rendered or rendered != one_significant_digit_lower_bound(verified_value):
        return False
    shown = re.escape(rendered)
    return bool(
        re.search(
            rf"(?<![\d.]){shown}\s*(?:k|m|mm|million|b|bn|billion)?\s*\+",
            str(text or "").replace(",", ""),
            re.IGNORECASE,
        )
    )


QUANTIFIED_METRIC_OUTCOME_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\$|\busd\s*)\d[\d,]*(?:\.\d+)?\s*(?:k|m|mm|million|b|bn|billion)?\b|"
    r"\b\d[\d,]*(?:\.\d+)?\s*(?:%|percent\b|percentage\b|x\b|times\b)|"
    r"\b(?:six|6)\s+months?\s+to\s+(?:just\s+)?(?:three|3)\s+weeks?\b|"
    r"\bweeks?\s+to\s+hours?\b|"
    r"\b\d+(?:\.\d+)?\s*(?:days?|weeks?|months?|hours?|minutes?)\s+to\s+\d+(?:\.\d+)?\s*(?:days?|weeks?|months?|hours?|minutes?)\b|"
    r"(?:<\s*)?\b\d+(?:\.\d+)?[-\s]+(?:hour|day|week|month|year|yr)s?\b|"
    r"\b\d+\s+to\s+\d+\b|"
    r"\b(?:zero|0)\s+(?:rollbacks?|red\s+escalations?|manual\s+gates?|defects?|outages?|breaches?|incidents?|downtime)\b|"
    r"(?<!bcbs\s)(?<!soc\s)(?<!iso\s)\b\d[\d,]*(?:\.\d+)?[kmb]?\+?\s+(?:[a-z0-9/&()-]+\s+){0,6}"
    r"(?:records?|signals?|workloads?|databases?|waves?|controls?|patterns?|blueprints?|"
    r"packages?|reviews?|pursuits?|architectures?|environments?|engineers?|entities?|"
    r"dependencies|violations?|accounts?|institutions?|rollbacks?|escalations?|defects?|"
    r"incidents?|findings?|views?|dashboards?|models?|pipelines?|services?|deployments?|"
    r"migrations?|members?|programs?|platforms?|products?|teams?|clients?|customers?|"
    r"partners?|countries|markets|regions|applications?|systems?|workflows?|standards?|"
    r"feeds?|sessions?|briefings?|objections?|runbooks?|tb|gb)\b",
    re.IGNORECASE,
)


# "Fortune 500 clients", "a Fortune-500 client", "Global 2000 clients", "S&P 500 clients": the number names a
# published list that ranks companies. It counts nothing the work did, so it states no result.
_COMPANY_RANK_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:(?:fortune|forbes|ftse|inc\.?|am\s?law|russell|s\s?&\s?p)(?:\s+global)?[\s-]+\d[\d,]*|global[\s-]+(?:500|1,?000|2,?000|5,?000))\b"
    r"(?:\s*(?:/|-|\u2013|\bto\b)\s*\d[\d,]*\b)?",
    re.IGNORECASE,
)


def without_company_ranks(value: str) -> str:
    """``value`` less the rank of each company list it names ("Fortune 500 clients" -> "clients")."""
    return _COMPANY_RANK_RE.sub(" ", str(value or ""))


def is_quantified_metric_outcome_text(value: str) -> bool:
    """True when ``value`` expresses a concrete quantified outcome rather than a qualitative surface."""
    text = without_company_ranks(value).strip()
    if not text:
        return False
    if extract_exact_metric_value_unit(text)[0]:
        return True
    return bool(QUANTIFIED_METRIC_OUTCOME_RE.search(text))


_OPENING_COUNT_RE: Final[re.Pattern[str]] = re.compile(r"^\d[\d,]*\+?\s+[a-z]", re.IGNORECASE)


def metric_has_own_figure(value: str) -> bool:
    """True when a metric states a quantified outcome, or opens with the count of what was done ("28 carrier CISO,
    internal audit, and regulator cloud-adoption objections resolved"). A size named further in ("handoffs across a
    20-member team") or a published rank ("Fortune 500 clients") is no figure of the metric's own."""
    text = " ".join(without_company_ranks(value).split())
    return bool(text) and (is_quantified_metric_outcome_text(text) or bool(_OPENING_COUNT_RE.match(text)))


_PERCENT_RE: re.Pattern[str] = re.compile(r"\b\d[\d,.]*\s?%")
_PERCENT_SETTING_RE: re.Pattern[str] = re.compile(
    r"\b\d[\d,.]*\s?%\s+(?:confidence\s+)?(?:margin|floor|threshold|cutoff|tolerance|limit)\b", re.IGNORECASE
)


def states_only_configured_shares(value: str) -> bool:
    """True when every share ``value`` gives is a setting of the thing built ("a 20% confidence margin and
    65% floor"), not something the work achieved. "Gross margin expansion" is an achievement: the share is
    followed by "gross"."""
    text = str(value or "")
    shares = _PERCENT_RE.findall(text)
    return bool(shares) and len(shares) == len(_PERCENT_SETTING_RE.findall(text))


def canonicalize_unify_gate_metric_text(text: str) -> str:
    """Canonicalize Unify cycle-time compression phrasings to the gate-canonical string."""
    if not text:
        return text
    s = re.sub(
        r"\bsix\s+months\s+to\s+(?:just\s+)?three\s+weeks\b",
        "six months to three weeks",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(
        r"\b6\s+months\s+to\s+(?:just\s+)?3\s+weeks\b",
        "six months to three weeks",
        s,
        flags=re.IGNORECASE,
    )


def _load_default_unify_metric_nodes() -> dict[str, dict[str, Any]]:
    from apps_rg.runtime.sections.role_episode_metric_registry import metric_outcome_nodes_from_path
    from apps_rg.runtime.sections.unify_graph_role_episode_registry import BUNDLES_PATH as UNIFY_BUNDLES_PATH

    return metric_outcome_nodes_from_path(UNIFY_BUNDLES_PATH)


def metric_surface_tokens(
    metric_id: str,
    metric_nodes: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    metric_first: bool = False,
    limit: int | None = None,
) -> list[str]:
    """Collect deduplicated display/surface tokens for a metric outcome node."""
    nodes = metric_nodes if metric_nodes is not None else _load_default_unify_metric_nodes()
    node = nodes.get(str(metric_id)) or {}
    if metric_first:
        raw_values = [node.get("metric"), *(node.get("surface_tokens") or []), node.get("claim_text")]
    else:
        raw_values = [*(node.get("surface_tokens") or []), node.get("metric"), node.get("claim_text")]
    tokens: list[str] = []
    for raw in raw_values:
        token = str(raw or "").strip()
        if token and token not in tokens:
            tokens.append(token)
    return tokens[:limit] if limit is not None else tokens


def metric_token_visible_in_text(
    metric_id: str,
    text: str,
    *,
    metric_nodes: Mapping[str, Mapping[str, Any]] | None = None,
    surface_tokens: Sequence[str] | None = None,
    metric_first: bool = False,
    phrase_entailed_fn: Callable[[str, str], bool] | None = None,
) -> str | None:
    """Return the first matching surface token if ``metric_id`` is visible in ``text``."""
    low = str(text or "").lower()
    norm = surface_norm(text)
    tokens = (
        list(surface_tokens)
        if surface_tokens is not None
        else metric_surface_tokens(metric_id, metric_nodes, metric_first=metric_first)
    )
    for token in tokens:
        t_low = token.lower()
        if t_low and t_low in low:
            return token
        t_norm = surface_norm(token)
        if t_norm and t_norm in norm:
            return token
    if str(metric_id) == "metric_unify_team_scaled_8_to_28" and re.search(
        r"\b(?:engineering\s+)?team\b.{0,48}\b8\s*(?:to|-)\s*28\b", low
    ):
        return "engineering team from 8 to 28"
    if phrase_entailed_fn is None:
        from apps_rg.runtime.reasoning.bullet_fact_entailment import metric_phrase_entailed_in_text

        phrase_entailed_fn = metric_phrase_entailed_in_text
    for token in tokens:
        if len(token.split()) >= 2 and phrase_entailed_fn(token, text):
            return token
    return None


def unify_metric_raw_values(raw: Any) -> list[str]:
    """Normalize ``metric_raw`` strings or sequences into comparable lowercase metric tokens."""
    if isinstance(raw, (list, tuple, set)):
        return [str(x).strip().lower() for x in raw if str(x).strip()]
    if raw is None:
        return []
    text = str(raw).strip().lower()
    if not text:
        return []
    return [
        token.strip().strip("[]'\" ")
        for token in re.split(r"[,;]", text)
        if token.strip().strip("[]'\" ")
    ]


@lru_cache(maxsize=8192)
def stem_token(word: str) -> str:
    """Apply lightweight suffix stripping and 6-char truncation for FactAnchor stems."""
    token = word.lower().strip()
    for suffix in (
        "ization", "ational", "fulness", "ousness", "iveness",
        "ments", "ment", "ings", "ing", "edly", "ed", "ies", "es", "s",
    ):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    return token[:6] if len(token) > 6 else token


@lru_cache(maxsize=2048)
def _cached_content_word_stems(text: str, max_stems: int) -> tuple[str, ...]:
    stems: list[str] = []
    for match in WORD_TOKEN_RE.finditer(text.lower()):
        word = match.group(0)
        if word in STOPWORDS or word.isdigit():
            continue
        stem = stem_token(word)
        if len(stem) >= 3 and stem not in stems:
            stems.append(stem)
            if len(stems) >= max_stems:
                break
    return tuple(stems)


def extract_content_word_stems(text: str, *, max_stems: int = 32) -> list[str]:
    """Extract bounded unique content word stems from ``text`` using C0 stopwords."""
    return list(_cached_content_word_stems(str(text or ""), int(max_stems)))


def build_fact_anchor_lexical_tokens(text: str, *, max_stems: int = 32) -> dict[str, list[str]]:
    """Return FactAnchor ``numeric_tokens`` and ``content_word_stems`` for ``text``."""
    return {
        "numeric_tokens": extract_numeric_tokens(text),
        "content_word_stems": extract_content_word_stems(text, max_stems=max_stems),
    }


def citation_repair_tokens(text: str) -> set[str]:
    """Extract lowercase tokens > 2 chars excluding citation repair stopwords."""
    return {
        tok.lower()
        for tok in TOKEN_RE.findall(str(text or ""))
        if len(tok) > 2 and tok.lower() not in CITATION_REPAIR_STOPWORDS
    }


def narrative_ledger_tokens(text: str) -> set[str]:
    """Extract lowercase tokens > 2 chars excluding narrative ledger stopwords."""
    return set(tokenize_words(text, min_len=3, stopwords=NARRATIVE_LEDGER_STOPWORDS, lowercase=True))


def proof_fact_surface_tokens(fact: Mapping[str, Any]) -> set[str]:
    """Extract all alphanumeric surface tokens across a proof fact and its FactAnchor."""
    anchor = fact.get("fact_anchor") if isinstance(fact.get("fact_anchor"), Mapping) else {}
    values: list[Any] = [
        fact.get("claim_text"), fact.get("text"), fact.get("raw_chunk"),
        anchor.get("resolved_raw_chunk"), anchor.get("content_word_stems"),
        anchor.get("numeric_tokens"), anchor.get("partner_theme_tags"),
        fact.get("domain"), fact.get("role_episode_bundle_id"),
        fact.get("graph_skill_node_ids"), fact.get("allowed_graph_evidence_ids"),
    ]
    return set(WORD_RE.findall(" ".join(str(value or "") for value in values).casefold()))


def semantic_overlap_tokens(text: str) -> set[str]:
    """Extract casefolded content tokens for cross-bullet semantic overlap comparison."""
    return {
        token
        for token in WORD_RE.findall(str(text or "").casefold())
        if token not in SEMANTIC_OVERLAP_STOPWORDS
    }


def extract_entailment_numeric_tokens(text: str, *, min_bare_number: float = 10.0) -> list[str]:
    """Extract metric-bearing numeric tokens (currency, percent, multiplier, worded, bare >= 10)."""
    tokens: list[str] = []
    for match in ENTAILMENT_NUMERIC_TOKEN_RE.finditer(str(text or "")):
        raw = match.group(0).strip()
        if match.lastgroup == "bare":
            try:
                value = float(raw.replace(",", ""))
            except ValueError:
                continue
            if value < min_bare_number:
                continue
        tokens.append(raw)
    return tokens


def normalize_numeric_token(token: str) -> tuple[str, str] | None:
    """Normalize a numeric token to ``(magnitude, unit)`` (``usd``, ``pct``, ``x``, ``count``)."""
    s = str(token or "").strip().lower()
    if not s:
        return None
    is_usd = s.startswith("$")
    m = ENTAILMENT_NORMALIZE_RE.match(s)
    if m is None:
        return None
    try:
        value = float(m.group("num").replace(",", ""))
    except ValueError:
        return None
    suffix = (m.group("suffix") or "").lower()
    unit = "usd" if is_usd else "count"
    if suffix in ("%", "percent"):
        unit = "pct" if not is_usd else unit
    elif suffix == "x" and not is_usd:
        unit = "x"
    if suffix in ENTAILMENT_SCALE_SUFFIXES:
        value *= ENTAILMENT_SCALE_SUFFIXES[suffix]
    magnitude = str(int(value)) if value == int(value) else str(round(value, 6))
    return magnitude, unit


__all__ = [
    "CITATION_REPAIR_STOPWORDS", "COMMON_LEXICAL_STOPWORDS", "COVERAGE_WS_RE",
    "DIGIT_LETTER_RE", "ENTAILMENT_NORMALIZE_RE", "ENTAILMENT_NUMERIC_TOKEN_RE",
    "ENTAILMENT_SCALE_SUFFIXES", "EXACT_METRIC_PATTERNS", "EXECUTIVE_SUMMARY_HELD_FIGURES",
    "IBM_HELD_DOLLAR_FIGURES", "IBM_HELD_FIGURE_PLACEHOLDER", "IBM_HELD_FIGURE_SECTIONS",
    "IBM_HELD_FIGURE_SLOT_EXEMPTIONS", "IBM_HELD_PERCENT_FIGURES", "IBM_HELD_SIGNLESS_DOLLAR_CONTEXT",
    "IBM_SECTION_HELD_PERCENT_FIGURES",
    "MATERIAL_METRIC_RE", "METRIC_DOLLAR_PAT",
    "METRIC_EQUIVALENTS", "METRIC_PATTERN", "METRIC_PERCENT_PAT", "METRIC_SCALE_PAT",
    "METRIC_STEM_STOPWORDS", "MODEL_SURFACE_NON_ANCHOR_TOKENS", "NARRATIVE_LEDGER_STOPWORDS",
    "NUMERIC_TOKEN_RE", "PROOF_FACT_COMPOSITION_CONNECTIVES", "QUANTIFIED_METRIC_OUTCOME_RE",
    "SEMANTIC_OVERLAP_STOPWORDS",
    "SOURCE_FACT_TOKEN_STOPWORDS", "STOPWORDS", "SURFACE_NORM_RE", "TOKEN_RE",
    "VISIBLE_METRIC_RE", "WORD_RE", "WORD_TOKEN_RE",
    "build_fact_anchor_lexical_tokens", "canonicalize_unify_gate_metric_text",
    "citation_repair_tokens", "extract_content_word_stems", "extract_entailment_numeric_tokens",
    "extract_exact_metric_value_unit", "extract_exact_metric_value_units", "extract_normalized_dollars",
    "extract_numeric_tokens", "ibm_held_figure_patterns", "ibm_held_figure_slot_exemption_rule",
    "ibm_held_metric_figures_label", "ibm_held_metric_spellings", "ibm_section_held_figures",
    "held_figures_for_section", "SUMMARY_LEVEL_HELD_FIGURE_SECTIONS", "VALUE_BAR_SECTION_ID", "ibm_held_figure_slot_id", "planned_ibm_held_figures",
    "redact_ibm_held_figures", "scan_held_figures", "scan_ibm_held_figures", "strip_held_figures",
    "is_quantified_metric_outcome_text", "metric_has_own_figure", "without_company_ranks", "one_significant_digit_lower_bound", "renders_sanctioned_lower_bound",
    "metric_surface_tokens", "metric_token_visible_in_text", "narrative_ledger_tokens",
    "normalize_dollar_token", "normalize_metric_signature", "normalize_numeric_token",
    "proof_fact_surface_tokens", "semantic_overlap_tokens", "stem_token", "surface_norm",
    "tokenize_words", "unify_metric_raw_values", "verified_range_count_pairs",
]
