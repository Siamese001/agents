"""Unified text tokenization, number-unit canonicalization, and n-gram extraction for apps_rg overlap checks."""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from infrastructure.types.metric_lexical_primitives import COMMON_LEXICAL_STOPWORDS

ENGLISH_GRAMMAR_STOPWORDS: Final[frozenset[str]] = COMMON_LEXICAL_STOPWORDS

_WORD_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# A before-and-after pair of times is one figure, whichever time comes first and whatever qualifies the second
# ("12 hours to under 45 minutes", "to <45 minutes from 12 hours"): two times count as a pair only when a "to" or a
# "from" in the same clause ties one to the other, so two durations that merely share a sentence are no figure.
_TIME: Final[str] = r"\d+[\s-]*(?:months?|weeks?|days?|hours?|minutes?|seconds?)\b"
_QUALIFIER: Final[str] = r"(?:[^\d\s,;:.]+\s*){0,2}?"
_FEW_WORDS: Final[str] = r"(?:\s+[^\d\s,;:.]+){0,3}?"
_TIME_PAIR: Final[str] = rf"\b{_TIME}{_FEW_WORDS}\s+to\s+{_QUALIFIER}{_TIME}|\b{_TIME}{_FEW_WORDS}\s+from\s+{_QUALIFIER}{_TIME}"
_TIME_PART_RE: Final[re.Pattern[str]] = re.compile(r"(\d+)[\s-]*([a-z]+)")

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
        return " to ".join(f"{n} {unit.rstrip('s')}{'' if n == '1' else 's'}" for n, unit in times)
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
