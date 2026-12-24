"""Unified text tokenization, number-unit canonicalization, and n-gram extraction for apps_rg overlap checks."""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from infrastructure.types.metric_lexical_primitives import COMMON_LEXICAL_STOPWORDS

ENGLISH_GRAMMAR_STOPWORDS: Final[frozenset[str]] = COMMON_LEXICAL_STOPWORDS

_WORD_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# Whole numbers written as words, two to ninety. "one" is left out: it is mostly an article.
NUMBER_WORDS: Final[dict[str, int]] = {
    word: value
    for value, word in enumerate(
        "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
        "eighteen nineteen".split(),
        start=2,
    )
} | {word: 10 * tens for tens, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}
NUMBER_WORD: Final[str] = "|".join(sorted(NUMBER_WORDS, key=len, reverse=True))

# A before-and-after pair of times is one figure, whichever time comes first and in digits or words ("12 hours to
# under 45 minutes", "to <45 minutes from 12 hours", "six months to three weeks"). The text must state the change: the
# second time stands right behind its "to" or "from", or behind a word that only bounds it. "2 weeks to give clients 5
# days" says what the weeks were for, so it is no pair.
_TIME_NUMBER: Final[str] = rf"(?:\d+|(?:{NUMBER_WORD}|one)(?:[ -](?:{NUMBER_WORD}|one))?)"
_TIME_UNIT: Final[str] = r"(?:months?|weeks?|days?|hours?|minutes?|seconds?)\b"
_TIME: Final[str] = rf"\b{_TIME_NUMBER}[\s-]*{_TIME_UNIT}"
_BOUND: Final[str] = (
    r"(?:[<~\u2264]\s*|(?:under|below|about|around|roughly|nearly|almost|just|only|over|(?:less|fewer|more)\s+than|at\s+most)\s+){0,2}"
)
_FEW_WORDS: Final[str] = r"(?:\s+[^\d\s,;:.]+){0,3}?"
_TIME_PAIR: Final[str] = rf"{_TIME}{_FEW_WORDS}\s+(?:to|from)\s+{_BOUND}{_TIME}"
_TIME_PART_RE: Final[re.Pattern[str]] = re.compile(rf"\b({_TIME_NUMBER})[\s-]*({_TIME_UNIT})")


def _whole_number(text: str) -> int:
    return int(text) if text.isdigit() else sum({"one": 1, **NUMBER_WORDS}[word] for word in re.split(r"[ -]", text))


# Matches numeric KPI figures with units ($10M, $10 million, 99.9%, 20 percent, 3x, 6 months to 3 weeks)
# so code numbers (like BCBS 239 or SOC 2) are captured as code bigrams rather than bare numbers.
_NUMBER_UNIT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:"
    + _TIME_PAIR +
    r"|(?:(?:\$|\busd\s*)\d+(?:,\d{3})*(?:\.\d+)?\s*(?:m|mm|b|bn|k|million|billion|thousand)?\b)"
    r"|(?:\b\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|percent\b|percentage\b|x\b|times\b|bps\b))"
    r"|(?:\b\d+(?:,\d{3})+\+?\s*(?:seats|users|engineers|clients|accounts|workflows|portfolios)?\b)"
    r")",
    re.IGNORECASE,
)


def tokenize_text(text: str) -> list[str]:
    """Tokenize text into lowercase alphanumeric/hyphenated word tokens."""
    if not text:
        return []
    return _WORD_TOKEN_RE.findall(text.lower())


_NEGATED_TERM_RE: Final[re.Pattern[str]] = re.compile(
    r"\bnon[-\u2011][\w&]+(?:[-\u2011][\w&]+)*|\b[\w&]+(?:[-\u2011][\w&]+)*[-\u2011](?:free|less)\b", re.IGNORECASE
)


def without_negated_terms(text: str) -> str:
    """``text`` without the words that say a thing is absent ("non-cloud", "ML-free", "API-less"): they name no
    technology. The bullet and the intro technology checks both read their text through this."""
    return _NEGATED_TERM_RE.sub(" ", str(text or ""))


def content_stem(token: str) -> str:
    """Light inflectional stemmer for English content words (zero domain hardcoding)."""
    w = token.lower().strip("-")
    if len(w) <= 4:
        return w
    for suffix in ("izations", "ization", "ments", "ment", "ings", "ing", "tions", "tion", "ities", "ity", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 4:
            return w[: -len(suffix)]
    return w


def extract_content_stems(text: str) -> list[str]:
    """Return ordered content-word stems (excluding grammar stopwords and 1-char tokens)."""
    stems: list[str] = []
    for tok in tokenize_text(text):
        if tok in ENGLISH_GRAMMAR_STOPWORDS or len(tok) < 2:
            continue
        stems.append(content_stem(tok))
    return stems


def normalize_number_unit(raw: str) -> str:
    """Canonicalize a KPI number+unit expression (e.g. '$10 million' -> '$10m', '99.9 percent' -> '99.9%')."""
    s = raw.strip().lower().replace(",", "")
    if len(times := _TIME_PART_RE.findall(s)) == 2:
        if re.search(r"\sfrom\s", s):
            times.reverse()
        return " to ".join(f"{_whole_number(n)} {unit.rstrip('s')}{'' if _whole_number(n) == 1 else 's'}" for n, unit in times)
    s = re.sub(r"^usd\s*", "$", s)
    s = re.sub(r"\s+", "", s)
    s = (
        s.replace("million", "m")
        .replace("mm", "m")
        .replace("billion", "b")
        .replace("bn", "b")
        .replace("thousand", "k")
        .replace("percentage", "%")
        .replace("percent", "%")
        .replace("times", "x")
    )
    # Strip trailing noun labels after 1,000+ counts (e.g., 5750+seats -> 5750+)
    m_plus = re.match(r"^(\d+\+?)[a-z]{3,}$", s)
    if m_plus:
        return m_plus.group(1)
    return s


_CLAUSE_BOUNDARY_RE: Final[re.Pattern[str]] = re.compile(r"[,;:.!?()—]")


def _local_metric_context_stems(text: str, start: int, end: int) -> tuple[str, ...]:
    """Extract clause-bounded local metric noun-phrase stems around a numeric figure span."""
    raw_after = text[end:]
    after_clause = _CLAUSE_BOUNDARY_RE.split(raw_after, maxsplit=1)[0]
    after_tokens = tokenize_text(after_clause)
    if after_tokens and after_tokens[0] not in ENGLISH_GRAMMAR_STOPWORDS and len(after_tokens[0]) >= 2:
        right_stems = extract_content_stems(after_clause)[:3]
        if right_stems:
            return tuple(right_stems)

    raw_before = text[:start]
    before_parts = _CLAUSE_BOUNDARY_RE.split(raw_before)
    before_clause = before_parts[-1] if before_parts else ""
    before_tokens = tokenize_text(before_clause)
    if len(before_parts) == 1 and len(before_tokens) > 1:
        before_tokens = before_tokens[1:]
    left_stems = [
        content_stem(tok)
        for tok in before_tokens
        if tok not in ENGLISH_GRAMMAR_STOPWORDS and len(tok) >= 2
    ][-3:]
    if left_stems:
        return tuple(left_stems)

    return tuple(extract_content_stems(after_clause)[:3])


def extract_number_unit_contexts(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Extract unique normalized KPI number+unit strings paired with local metric context stems."""
    if not text:
        return []
    seen: dict[str, list[str]] = {}
    order: list[str] = []
    for m in _NUMBER_UNIT_RE.finditer(text):
        norm = normalize_number_unit(m.group(0))
        if not norm:
            continue
        ctx = _local_metric_context_stems(text, m.start(), m.end())
        if norm not in seen:
            seen[norm] = list(ctx)
            order.append(norm)
        else:
            for stem in ctx:
                if stem not in seen[norm]:
                    seen[norm].append(stem)
    return [(norm, tuple(seen[norm])) for norm in order]


def extract_normalized_number_units(text: str) -> list[str]:
    """Extract unique normalized KPI number+unit strings in appearance order."""
    return [norm for norm, _ in extract_number_unit_contexts(text)]


def extract_word_ngrams(text: str, n: int = 3, *, content_only: bool = False) -> set[tuple[str, ...]]:
    """Extract n-gram tuples from text."""
    if n <= 0:
        return set()
    tokens = extract_content_stems(text) if content_only else tokenize_text(text)
    if len(tokens) < n:
        return set()
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def compute_ngram_jaccard(left: str, right: str, n: int = 3, *, content_only: bool = True) -> float:
    """Jaccard overlap of n-grams between two strings."""
    a = extract_word_ngrams(left, n=n, content_only=content_only)
    b = extract_word_ngrams(right, n=n, content_only=content_only)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def compute_reference_ngram_recall(candidate_text: str, reference_text: str, n: int = 4) -> float:
    """Fraction of candidate n-grams that appear verbatim in a reference text (base resume / E0)."""
    cand = extract_word_ngrams(candidate_text, n=n, content_only=False)
    ref = extract_word_ngrams(reference_text, n=n, content_only=False)
    if not cand or not ref:
        return 0.0
    return len(cand & ref) / len(cand)
