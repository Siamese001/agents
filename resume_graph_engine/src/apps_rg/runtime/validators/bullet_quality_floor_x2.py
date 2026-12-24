"""Quality floor X2 gate helpers for bullet generation (W4: Bullet Proof Bundle Redesign).

Implements deterministic proxy gates (no LLM required):
- x2_bullet_seniority_floor: strong action verb + scale signal required
- x2_bullet_technical_specificity_floor: named mechanism, technology, or domain term required
- x2_no_generic_consulting_substitution: extended GENERIC_FILLER blocklist for consulting-speak
- x2_experience_bullet_evidence_density_required: concrete delivery detail plus a
  business, adoption, efficiency, risk, or delivery result required

These gates catch low-quality bullets that passed structural gates but lack the depth
of an SVP Engineering-level candidate narrative.
"""
from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_CONSULTING_PHRASES,
    BULLET_FULL_OUTCOME_WORDS,
    BULLET_INTERNAL_PLUMBING_PHRASES,
    BULLET_MAX_ABSOLUTE_OUTCOMES,
    BULLET_MAX_BULLETS_PER_QUANTIFIED_OUTCOME,
    BULLET_MAX_SAME_FIGURE_REPEATS,
    BULLET_REPEATED_VERB_GATE_SUFFIX,
    BULLET_ZERO_OUTCOME_WORDS,
    EXPERIENCE_BULLET_NUMERIC_SIGNAL_RE,
    EXPERIENCE_STRONG_ACTION_VERBS,
    EXPERIENCE_WEAK_ACTION_VERBS,
    ING_NOUN_SENSE_WORDS,
    PARTICIPIAL_CLAUSE_OPENERS,
    bullet_repeated_opening_verbs,
    experience_bullet_states_outcome,
    is_experience_cliche_opener,
    is_experience_strong_action_verb,
    without_approved_wordings,
)
from apps_rg.runtime.contracts.stopword_vocab_ssot import OUTCOME_PHRASE_BOUNDARY_WORDS
from apps_rg.runtime.quality.text_units import without_negated_terms
from apps_rg.runtime.validators.bullet_line_discipline_x2 import DEFAULT_BULLET_MAX_CHARS

# ---------------------------------------------------------------------------
# Seniority floor: strong action verbs and organizational scale signals
# ---------------------------------------------------------------------------

STRONG_ACTION_VERBS: frozenset[str] = EXPERIENCE_STRONG_ACTION_VERBS

# The prompt producers name opening verbs from the same lexicon, so the check lives in the SSOT.
_is_strong_action_verb = is_experience_strong_action_verb

WEAK_ACTION_VERBS: frozenset[str] = EXPERIENCE_WEAK_ACTION_VERBS

SCALE_SIGNALS: frozenset[str] = frozenset({
    "fortune 500", "enterprise", "financial institutions", "regulated", "global",
    "large-scale", "enterprise-scale", "multi-year", "hyperscaler", "cross-functional",
    "regulated financial", "fortune", "billion", "multi-million",
})

_NUMERIC_SIGNAL_PATTERN = EXPERIENCE_BULLET_NUMERIC_SIGNAL_RE
_FIRST_WORD_RE = re.compile(r"^\s*([a-zA-Z]+(?:-[a-zA-Z]+)?)")

_CONCRETE_DELIVERY_PATTERN = re.compile(
    r"\b(?:aws|azure|gcp|databricks|kafka|kubernetes|api|microservices|"
    r"route[- ]policy|control plane|runtime|observability|lineage|retrieval|"
    r"solution architecture|reference architecture|account planning|"
    r"subscription forecasting|proof bundle|policy[- ]gated|soc ?2|nydfs|"
    r"guidewire|policycenter|claimcenter|solvency ?ii|ag43|fsa|erm|actuarial|"
    r"underwriting|stochastic|derivatives|capital\s+reserves?|"
    r"shared responsibility|financial-services|financial services|"
    r"insur(?:ance|tech|er|ers)?|"
    r"value[- ]realization|expansion\s+readiness|adoption\s+progress|"
    r"regulated|enterprise|production|deployment|integration)\b",
    re.IGNORECASE,
)
_CAPABILITY_ONLY_PATTERN = re.compile(
    r"^\s*(?:built|developed|forged|created|delivered)\s+(?:a\s+|an\s+)?"
    r"(?:(?:[\w/-]+)\s+){0,3}"
    r"(?:framework|frameworks|asset|assets|capability|capabilities|service|services|solution|solutions)\b",
    re.IGNORECASE,
)

SENIORITY_FLOOR_SCORE = 1  # Minimum score to pass the seniority gate


def _score_bullet_seniority(bullet_text: str) -> tuple[int, list[str]]:
    """Compute a deterministic seniority proxy score for a bullet.

    Returns (score, reasons) where:
    - +1 for strong action verb at start
    - +1 for organizational scale signal present
    - +1 for numeric metric present ($XM, XX%, etc.)
    - -1 for weak action verb at start
    """
    text_lower = bullet_text.lower().strip()
    score = 0
    signals: list[str] = []

    first_match = _FIRST_WORD_RE.match(text_lower)
    first_word = first_match.group(1) if first_match else ""

    if _is_strong_action_verb(first_word):
        score += 1
        signals.append(f"strong_verb:{first_word}")
    elif first_word in WEAK_ACTION_VERBS:
        score -= 1
        signals.append(f"weak_verb:{first_word}")
    elif any(text_lower.startswith(wv) for wv in WEAK_ACTION_VERBS):
        score -= 1
        signals.append("weak_verb_phrase")

    for sig in SCALE_SIGNALS:
        if sig in text_lower:
            score += 1
            signals.append(f"scale_signal:{sig}")
            break

    if _NUMERIC_SIGNAL_PATTERN.search(bullet_text):
        score += 1
        signals.append("numeric_metric")

    return score, signals


# ---------------------------------------------------------------------------
# Technical specificity floor: named mechanism, technology, or domain term
# ---------------------------------------------------------------------------

# Consulting-speak substitution patterns that replace specific technical mechanisms
GENERIC_CONSULTING_SUBSTITUTIONS: frozenset[str] = BULLET_CONSULTING_PHRASES

_TECH_TOKEN_PATTERN = re.compile(
    r"\b(?:"
    r"aws|azure|gcp|databricks|kafka|kubernetes|docker|terraform|"
    # "hpc" and its spelled-out form are one term: writers are told to avoid unexplained acronyms.
    r"python|scala|spark|sql|api|rest|graphql|hpc|high[- ]performance[- ]computing|microservices|"
    r"llm|gpt|claude|ai|ml|nlp|rag|graphrag|vector|embedding|"
    r"lineage|observability|telemetry|latency|throughput|sla|uptime|"
    r"runtime|control.plane|route.policy|deterministic|policy.gate|"
    r"policy.gating|execution.trace|traceability|sandbox|"
    r"cloud.native|cloud|platform|architecture|infrastructure|pipelines?|devsecops|ci/cd|cicd|"
    r"bi|dashboard|dashboards|data.model|data.models|semantic.view|semantic.views|dependency.graph|semantic.edge|"
    r"regulatory|compliance|basel|bcbs|ccar|sox|iso|soc ?2|nydfs|"
    r"actuarial|solvency|ag43|fsa|erm|guidewire|policycenter|claimcenter|underwriting|stochastic|derivatives|multi-greek|"
    r"saas|paas|iaas|serverless|lambda|"
    r"consumption.based\s+licensing|renewal.signal\s+instrumentation|"
    r"usage.based\s+subscription\s+forecasting|subscription\s+forecasting|"
    r"value[- ]realization|expansion\s+readiness|adoption\s+progress|"
    r"kubernetes|etl|data.lake|lakehouse|warehouse"
    r")\b",
    re.IGNORECASE,
)


def _has_technical_specificity(bullet_text: str, mechanism_vocab: list[str] | None = None) -> bool:
    """True if bullet contains at least one named mechanism, technology, or domain term.

    Accepts:
    - Known technology tokens (AWS, Databricks, Kafka, etc.)
    - Mechanism vocabulary tokens from the proof bundle for this bullet slot
    """
    bullet_text = without_negated_terms(bullet_text)
    if _TECH_TOKEN_PATTERN.search(bullet_text):
        return True
    if mechanism_vocab:
        text_lower = bullet_text.lower()
        return any(str(v).lower() in text_lower for v in mechanism_vocab if v)
    return False


def _has_consulting_substitution(bullet_text: str) -> list[str]:
    """Return list of consulting-speak substitution phrases found in bullet_text."""
    text_lower = bullet_text.lower()
    return [phrase for phrase in GENERIC_CONSULTING_SUBSTITUTIONS if phrase in text_lower]


INTERNAL_PLUMBING_AND_STUTTER_BANNED_SUBSTRINGS: frozenset[str] = BULLET_INTERNAL_PLUMBING_PHRASES

REAL_L2_MOCK_LANGUAGE_BANNED_SUBSTRINGS: tuple[str, ...] = tuple(
    sorted(INTERNAL_PLUMBING_AND_STUTTER_BANNED_SUBSTRINGS)
)


def _has_internal_plumbing_or_stutter(bullet_text: str) -> list[str]:
    """Return internal repo micro-plumbing or stuttered stem matches in bullet_text."""
    text_lower = str(bullet_text or "").lower()
    hits = [tok for tok in INTERNAL_PLUMBING_AND_STUTTER_BANNED_SUBSTRINGS if tok in text_lower]
    if re.search(r"\bregulated[\s-]+enterprises?\s+regulatory\b", text_lower):
        if not any("regulated enterprise" in h for h in hits):
            hits.append("regulated_enterprise_regulatory_stutter")
    return sorted(hits)


# ---------------------------------------------------------------------------
# Gate runner
# ---------------------------------------------------------------------------

@dataclass
class QualityFloorResult:
    gate_id: str
    passed: bool
    bullet_id: str
    score: int
    signals: list[str]
    failure_reason: str | None


def check_bullet_seniority_floor(
    bullet_id: str,
    bullet_text: str,
    *,
    floor: int = SENIORITY_FLOOR_SCORE,
) -> QualityFloorResult:
    score, signals = _score_bullet_seniority(bullet_text)
    passed = score >= floor
    return QualityFloorResult(
        gate_id="x2_bullet_seniority_floor",
        passed=passed,
        bullet_id=bullet_id,
        score=score,
        signals=signals,
        failure_reason=(
            f"{bullet_id}: seniority score {score} < floor {floor} (signals={signals})"
            if not passed
            else None
        ),
    )


def check_bullet_technical_specificity_floor(
    bullet_id: str,
    bullet_text: str,
    *,
    mechanism_vocab: list[str] | None = None,
) -> QualityFloorResult:
    has_tech = _has_technical_specificity(bullet_text, mechanism_vocab=mechanism_vocab)
    return QualityFloorResult(
        gate_id="x2_bullet_technical_specificity_floor",
        passed=has_tech,
        bullet_id=bullet_id,
        score=1 if has_tech else 0,
        signals=["tech_token_found"] if has_tech else [],
        failure_reason=(
            f"{bullet_id}: no named mechanism/technology in bullet text"
            if not has_tech
            else None
        ),
    )


def check_bullet_no_internal_plumbing_or_stutter(
    bullet_id: str,
    bullet_text: str,
) -> QualityFloorResult:
    hits = _has_internal_plumbing_or_stutter(bullet_text)
    return QualityFloorResult(
        gate_id="x2_bullet_no_internal_plumbing_or_stutter",
        passed=not hits,
        bullet_id=bullet_id,
        score=0 if hits else 1,
        signals=hits,
        failure_reason=(
            f"{bullet_id}: internal repo plumbing or stuttered phrase: {hits}"
            if hits
            else None
        ),
    )


def check_bullet_no_generic_consulting_substitution(
    bullet_id: str,
    bullet_text: str,
) -> QualityFloorResult:
    hits = _has_consulting_substitution(bullet_text) + _has_internal_plumbing_or_stutter(bullet_text)
    return QualityFloorResult(
        gate_id="x2_no_generic_consulting_substitution",
        passed=not hits,
        bullet_id=bullet_id,
        score=0 if hits else 1,
        signals=hits,
        failure_reason=(
            f"{bullet_id}: consulting-speak substitution or internal plumbing phrases: {hits}"
            if hits
            else None
        ),
    )


def check_experience_bullet_evidence_density(
    bullet_id: str,
    bullet_text: str,
    *,
    mechanism_vocab: list[str] | None = None,
    resultless_slot_ids: Collection[str] = frozenset(),
) -> QualityFloorResult:
    """Reject capability-only experience bullets that lack detail or a result.

    This is intentionally content-only.  The lane's existing proof-pool and
    metric-lineage gates remain responsible for proving that any asserted
    outcome belongs to the cited graph path.

    ``resultless_slot_ids`` (``resultless_bullet_slot_ids`` of the section's plan) waives the result, and only the
    result, for a slot whose approved work states none: its writer is told to state none.
    """

    text = str(bullet_text or "").strip()
    first_match = _FIRST_WORD_RE.match(text.lower())
    action = first_match.group(1) if first_match else ""
    has_action = _is_strong_action_verb(action)
    has_delivery_detail = bool(_CONCRETE_DELIVERY_PATTERN.search(text)) or _has_technical_specificity(
        text,
        mechanism_vocab=mechanism_vocab,
    )
    has_outcome = experience_bullet_states_outcome(text)
    outcome_met = has_outcome or bullet_id in resultless_slot_ids
    capability_only = bool(_CAPABILITY_ONLY_PATTERN.search(text)) and not has_outcome
    plumbing_hits = _has_internal_plumbing_or_stutter(text)
    signals = [
        signal
        for signal, present in (
            (f"strong_verb:{action}", has_action),
            ("concrete_delivery_detail", has_delivery_detail),
            ("outcome_signal", has_outcome),
            ("no_approved_result_to_state", outcome_met and not has_outcome),
            ("capability_only", capability_only),
            (f"internal_plumbing_or_stutter:{plumbing_hits}", bool(plumbing_hits)),
        )
        if present
    ]
    passed = has_action and has_delivery_detail and outcome_met and not capability_only and not plumbing_hits
    missing = [
        label
        for label, present in (
            ("specific_action", has_action),
            ("concrete_delivery_detail", has_delivery_detail),
            ("business_or_delivery_outcome", outcome_met),
        )
        if not present
    ]
    if is_experience_cliche_opener(action):
        # The writer is told never to open with these (bullet_cliche_opener_rule); name the verb so the
        # rewrite knows what to replace.
        missing[missing.index("specific_action")] = f"specific_action:cliche_opener:{action}"
    if capability_only:
        missing.append("capability_only_statement")
    if plumbing_hits:
        missing.append(f"internal_plumbing_or_stutter:{plumbing_hits}")
    return QualityFloorResult(
        gate_id="x2_experience_bullet_evidence_density_required",
        passed=passed,
        bullet_id=bullet_id,
        score=int(has_action) + int(has_delivery_detail) + int(has_outcome) - int(capability_only) - int(bool(plumbing_hits)),
        signals=signals,
        failure_reason=(
            f"{bullet_id}: insufficient experience-bullet evidence density; missing={missing}"
            if not passed
            else None
        ),
    )


BULLET_MIN_WORDS = 18
# One bullet length cap: the line-discipline check's (every bullet prompt states it via writer_limits_ssot).
BULLET_MAX_CHARS = DEFAULT_BULLET_MAX_CHARS
BULLET_MAX_GERUNDS = 2
_GERUND_WORD_RE = re.compile(r"\b[a-z]{5,}ing\b", re.IGNORECASE)
_NON_GERUND_ING_WORDS: frozenset[str] = frozenset({
    "during", "using", "including", "following", "according", "regarding",
    "concerning", "within", "nothing", "something", "everything", "anything",
    "engineering", "underwriting", "billing", "reporting", "accounting",
    "banking", "consulting", "marketing", "pricing", "rating", "routing",
    "licensing", "forecasting", "monitoring", "onboarding", "tooling",
    "training", "testing", "planning", "modeling", "staffing", "sourcing",
})


_PRECEDING_WORD_RE = re.compile(r"([A-Za-z0-9][\w'-]*)\s*$")
_CLAUSE_BOUNDARY_RE = re.compile(r"(?:^|[,;:(\u2014\u2013]|\s-\s)\s*$")


def _ing_word_is_noun_use(text: str, start: int, end: int, word: str, *, clause_has_participle: bool = False) -> bool:
    """True when ``word`` (an "-ing" word at ``text[start:end]``) is a noun or noun modifier, not a participle.

    Only words with an established noun sense qualify, and only when a modifier or a preposition
    precedes them ("closed-loop learning", "with streaming data", "cloud and streaming vendors"). The
    word is participial at the start of a sentence or clause (after a comma, semicolon, colon, dash or
    parenthesis), after a clause opener ("by", "while", ", and"), after "and"/"or" that joins it to a
    participle earlier in the same clause ("learning from outcomes and scanning code"), or after a
    plural noun it follows as a reduced relative clause ("feeds streaming policy ... signals").
    """
    if word not in ING_NOUN_SENSE_WORDS:
        return False
    while start > 0 and text[start - 1] == "-":
        compound = _PRECEDING_WORD_RE.search(text[: start - 1])
        if not compound:
            break
        start = compound.start(1)
    before = text[:start]
    if _CLAUSE_BOUNDARY_RE.search(before):
        return False
    previous = _PRECEDING_WORD_RE.search(before)
    if not previous:
        return False
    prev_word = previous.group(1)
    prev_low = prev_word.lower()
    if prev_low in PARTICIPIAL_CLAUSE_OPENERS:
        if (
            prev_low in {"and", "or"}
            and not clause_has_participle
            and not _CLAUSE_BOUNDARY_RE.search(before[: previous.start(1)])
        ):
            return True  # "cloud and streaming vendors": a coordinated modifier
        return False
    plural_noun = prev_low.endswith("s") and not prev_low.endswith("ss") and len(prev_low) > 3 and not prev_word.isupper()
    following = re.match(r"\s+([A-Za-z][\w-]*)", text[end:])
    if plural_noun and following and following.group(1).lower() not in _OUTCOME_PHRASE_STOPWORDS:
        return False  # "feeds streaming policy": a reduced relative clause
    return True


def count_participial_gerunds(bullet_text: str) -> list[str]:
    """Return participial -ing tokens: domain nouns (engineering, underwriting) never count, and an
    -ing word with a noun sense counts only where it opens a verb phrase (``_ing_word_is_noun_use``)."""
    text = str(bullet_text or "")
    lower = text.lower()
    hits: list[str] = []
    last_hit_end = -1
    for match in _GERUND_WORD_RE.finditer(lower):
        word = match.group(0)
        if word in _NON_GERUND_ING_WORDS:
            continue
        clause_has_participle = last_hit_end >= 0 and not re.search(r"[,;:()]", text[last_hit_end : match.start()])
        if _ing_word_is_noun_use(text, match.start(), match.end(), word, clause_has_participle=clause_has_participle):
            continue
        hits.append(word)
        last_hit_end = match.end()
    return hits


def check_bullet_word_floor_and_gerund_rhythm(
    bullet_id: str,
    bullet_text: str,
    *,
    min_words: int = BULLET_MIN_WORDS,
    max_chars: int = BULLET_MAX_CHARS,
    max_gerunds: int = BULLET_MAX_GERUNDS,
) -> QualityFloorResult:
    """Enforce the word floor, the single-sentence character cap, and the participial -ing cap."""
    from apps_rg.runtime.validators.executive_summary_sentence_utils import split_sentences

    text = str(bullet_text or "").strip()
    words = text.split()
    word_count = len(words)
    char_count = len(text)
    sentence_count = len(split_sentences(text)) if text else 0
    gerunds = count_participial_gerunds(text)
    failures: list[str] = []
    if word_count < min_words:
        failures.append(f"word_count={word_count}<{min_words}")
    if char_count > max_chars:
        failures.append(f"char_count={char_count}>{max_chars}")
    if sentence_count != 1:
        failures.append(f"sentence_count={sentence_count}!=1")
    if len(gerunds) > max_gerunds:
        failures.append(f"gerund_count={len(gerunds)}>{max_gerunds}({gerunds})")
    passed = not failures
    return QualityFloorResult(
        gate_id="x2_bullet_word_floor_and_gerund_rhythm",
        passed=passed,
        bullet_id=bullet_id,
        score=1 if passed else 0,
        signals=[f"words:{word_count}", f"chars:{char_count}", f"gerunds:{len(gerunds)}"],
        failure_reason=f"{bullet_id}: {'; '.join(failures)}" if failures else None,
    )


# ---------------------------------------------------------------------------
# Figure stacking: how many absolute outcomes one bullet may stack, and how often
# one quantified outcome may recur across the bullets of a block
# ---------------------------------------------------------------------------

_FIGURE_TOKEN_RE = re.compile(r"(?<![\w.])(\$?\d+(?:[.,]\d+)*\s?(?:%|[KMB]\b)?\+?)")
_PERCENT_FIGURE_RE = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s?%")
_ZERO_OUTCOME_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in BULLET_ZERO_OUTCOME_WORDS) + r")\s+[a-z][\w-]*",
    re.IGNORECASE,
)
_QUANTIFIED_OUTCOME_RE = re.compile(
    r"(?<![\w.])(?:\d+(?:\.\d+)?\s?%|"
    + "|".join(re.escape(w) for w in (*BULLET_ZERO_OUTCOME_WORDS, *BULLET_FULL_OUTCOME_WORDS))
    + r")\s+(?=((?:[A-Za-z][\w-]*)(?:\s+[A-Za-z][\w-]*){0,3}))",
    re.IGNORECASE,
)
_OUTCOME_PHRASE_STOPWORDS: frozenset[str] = OUTCOME_PHRASE_BOUNDARY_WORDS


def bullet_figure_stack(bullet_text: str) -> dict[str, Any]:
    """Count the figures one bullet stacks: repeats of one figure, percentages, and zero outcomes."""
    text = str(bullet_text or "")
    figures = [re.sub(r"\s", "", m.group(1)).lower() for m in _FIGURE_TOKEN_RE.finditer(text)]
    counts: dict[str, int] = {}
    for fig in figures:
        counts[fig] = counts.get(fig, 0) + 1
    repeated = {fig: n for fig, n in counts.items() if n > BULLET_MAX_SAME_FIGURE_REPEATS}
    percents = [re.sub(r"\s", "", m.group(0)) for m in _PERCENT_FIGURE_RE.finditer(text)]
    zeros = [re.sub(r"\s+", " ", m.group(0)).lower() for m in _ZERO_OUTCOME_RE.finditer(text)]
    return {
        "repeated_figures": repeated,
        "percent_figures": percents,
        "zero_outcomes": zeros,
        "absolute_outcome_count": len(percents) + len(zeros),
    }


def check_bullet_figure_stacking(bullet_id: str, bullet_text: str) -> QualityFloorResult:
    """One bullet repeats no figure more than twice and stacks at most three absolute outcomes."""
    stack = bullet_figure_stack(bullet_text)
    failures: list[str] = []
    for fig, n in sorted(stack["repeated_figures"].items()):
        failures.append(
            f"figure '{fig}' written {n} times (max {BULLET_MAX_SAME_FIGURE_REPEATS}); state it once for "
            "the outcomes it covers"
        )
    if stack["absolute_outcome_count"] > BULLET_MAX_ABSOLUTE_OUTCOMES:
        failures.append(
            f"{stack['absolute_outcome_count']} absolute outcomes stacked "
            f"(percentages {stack['percent_figures']} + zero outcomes {stack['zero_outcomes']}; "
            f"max {BULLET_MAX_ABSOLUTE_OUTCOMES}); keep the allocated metric and the strongest outcomes"
        )
    passed = not failures
    return QualityFloorResult(
        gate_id="x2_bullet_figure_stacking_ceiling",
        passed=passed,
        bullet_id=bullet_id,
        score=1 if passed else 0,
        signals=[
            f"absolute_outcomes:{stack['absolute_outcome_count']}",
            f"repeated_figures:{sorted(stack['repeated_figures'])}",
        ],
        failure_reason=f"{bullet_id}: {'; '.join(failures)}" if failures else None,
    )


def quantified_outcome_keys(bullet_text: str) -> list[str]:
    """The outcomes a bullet quantifies: the last two words of each phrase after a percentage,
    a zero word, or a full word ('100% abstention precision' and 'full abstention precision'
    both give 'abstention precision')."""
    keys: list[str] = []
    for match in _QUANTIFIED_OUTCOME_RE.finditer(str(bullet_text or "")):
        words: list[str] = []
        for word in match.group(1).split():
            if word.lower() in _OUTCOME_PHRASE_STOPWORDS:
                break
            words.append(word.lower())
        if words:
            key = " ".join(words[-2:])
            if key not in keys:
                keys.append(key)
    return keys


def find_block_repeated_quantified_outcomes(bullets: list[Any]) -> list[dict[str, Any]]:
    """Quantified outcomes that more than one bullet of the same block claims."""
    owners: dict[str, list[str]] = {}
    for idx, bullet in enumerate(bullets, start=1):
        if isinstance(bullet, dict):
            bid, text = str(bullet.get("bullet_id") or f"B{idx}"), str(bullet.get("bullet_text") or "")
        else:
            bid, text = f"B{idx}", str(bullet or "")
        for key in quantified_outcome_keys(text):
            owners.setdefault(key, []).append(bid)
    return [
        {"outcome": key, "bullet_ids": ids}
        for key, ids in owners.items()
        if len(ids) > BULLET_MAX_BULLETS_PER_QUANTIFIED_OUTCOME
    ]


def figure_stacking_gate_rows(bullets: list[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(per-bullet stacking violations, block repeated-outcome violations) for one bullet block."""
    stacking: list[dict[str, Any]] = []
    for idx, bullet in enumerate(bullets, start=1):
        if not isinstance(bullet, dict):
            continue
        bid = str(bullet.get("bullet_id") or f"B{idx}")
        result = check_bullet_figure_stacking(bid, str(bullet.get("bullet_text") or ""))
        if not result.passed:
            stacking.append({"bullet_id": bid, "failure_reason": result.failure_reason})
    return stacking, find_block_repeated_quantified_outcomes(bullets)


def repeated_opening_verb_gate_row(section_id: str, bullets: Sequence[Any]) -> dict[str, Any]:
    """The X2 gate row for bullets that write an opening verb twice (``bullet_one_work_rule`` states it)."""
    found = [
        {"bullet_id": str(b.get("bullet_id") or f"B{n}"), "repeated": repeated}
        for n, b in enumerate(bullets, start=1)
        if isinstance(b, dict) and (repeated := bullet_repeated_opening_verbs(str(b.get("bullet_text") or "")))
    ]
    return {
        "gate_id": f"x2_{section_id}_{BULLET_REPEATED_VERB_GATE_SUFFIX}",
        "pass": not found,
        "observed_value": found,
        "threshold": "each opening verb appears once in its bullet",
        "failure_reason": (
            "a bullet writes its opening verb again; tell one piece of work and, where its slot has an approved result, keep that result: "
            + "; ".join(f"{v['bullet_id']}: {', '.join(v['repeated'])}" for v in found)
            if found
            else None
        ),
    }


def figure_stacking_failure_reason(stacking: list[dict[str, Any]]) -> str:
    return "bullet stacks too many figures: " + " | ".join(str(v["failure_reason"]) for v in stacking)


def repeated_outcome_failure_reason(repeated: list[dict[str, Any]]) -> str:
    return (
        "the same quantified outcome is claimed by more than one bullet: "
        + "; ".join(f"'{v['outcome']}' in {v['bullet_ids']}" for v in repeated)
        + "; keep each outcome in one bullet and give the other bullet a different result"
    )


def run_bullet_quality_floor_gates(
    bullets: list[dict[str, Any]],
    *,
    section_id: str,
    mechanism_vocab_by_slot: dict[str, list[str]] | None = None,
    seniority_floor: int = SENIORITY_FLOOR_SCORE,
    approved_wordings_by_slot: Mapping[str, Sequence[str]] | None = None,
) -> tuple[
    bool,  # seniority gate overall pass
    list[QualityFloorResult],  # per bullet seniority results
    bool,  # technical specificity gate overall pass
    list[QualityFloorResult],  # per bullet tech results
    bool,  # no-generic-consulting gate overall pass
    list[QualityFloorResult],  # per bullet consulting results
]:
    """Run all three quality floor gates across all bullets in a section.

    ``approved_wordings_by_slot``: approved results the writer was told to copy word for word; a banned
    word inside that exact text is the writer's instruction, not its choice.
    """
    bullet_id_prefix = "bul_ibm_" if section_id == "ibm_bullets" else "bul_unify_"
    seniority_results: list[QualityFloorResult] = []
    tech_results: list[QualityFloorResult] = []
    consulting_results: list[QualityFloorResult] = []

    for b in bullets:
        if not isinstance(b, dict):
            continue
        bid = str(b.get("bullet_id") or "")
        if not bid.startswith(bullet_id_prefix):
            continue
        text = str(b.get("bullet_text") or "").strip()
        if not text:
            continue

        seniority_results.append(
            check_bullet_seniority_floor(bid, text, floor=seniority_floor)
        )
        vocab = (mechanism_vocab_by_slot or {}).get(bid)
        tech_results.append(
            check_bullet_technical_specificity_floor(bid, text, mechanism_vocab=vocab)
        )
        consulting_results.append(
            check_bullet_no_generic_consulting_substitution(
                bid, without_approved_wordings(text, (approved_wordings_by_slot or {}).get(bid) or ())
            )
        )

    seniority_pass = all(r.passed for r in seniority_results) if seniority_results else True
    tech_pass = all(r.passed for r in tech_results) if tech_results else True
    consulting_pass = all(r.passed for r in consulting_results) if consulting_results else True
    return seniority_pass, seniority_results, tech_pass, tech_results, consulting_pass, consulting_results


__all__ = [
    "BULLET_MAX_CHARS",
    "BULLET_MAX_GERUNDS",
    "BULLET_MIN_WORDS",
    "GENERIC_CONSULTING_SUBSTITUTIONS",
    "INTERNAL_PLUMBING_AND_STUTTER_BANNED_SUBSTRINGS",
    "REAL_L2_MOCK_LANGUAGE_BANNED_SUBSTRINGS",
    "SCALE_SIGNALS",
    "SENIORITY_FLOOR_SCORE",
    "STRONG_ACTION_VERBS",
    "WEAK_ACTION_VERBS",
    "QualityFloorResult",
    "bullet_figure_stack",
    "check_bullet_figure_stacking",
    "figure_stacking_failure_reason",
    "figure_stacking_gate_rows",
    "repeated_opening_verb_gate_row",
    "find_block_repeated_quantified_outcomes",
    "quantified_outcome_keys",
    "repeated_outcome_failure_reason",
    "check_bullet_no_generic_consulting_substitution",
    "check_bullet_no_internal_plumbing_or_stutter",
    "check_bullet_seniority_floor",
    "check_bullet_technical_specificity_floor",
    "check_bullet_word_floor_and_gerund_rhythm",
    "check_experience_bullet_evidence_density",
    "ING_NOUN_SENSE_WORDS",
    "count_participial_gerunds",
    "run_bullet_quality_floor_gates",
]
