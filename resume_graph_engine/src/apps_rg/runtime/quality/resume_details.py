"""Cross-section resume details: one definition shared by allocation ownership, prompts, and X2.

A detail is something the whole-resume overlap check and the coherence judges treat as an echo
when two sections state it: a rare signature term (``sig:``), a number+unit figure (``num:``), an
absolute zero outcome (``zero:``), or a counted noun phrase (``count:``, "11 core workstreams").
The first three keys match the allocation's ``metric_fingerprint_tokens``; counts are not in the
fingerprint, so a count is never allocated and only the shared-evidence ownership rules apply.
Percentages also carry the local metric context the overlap engine reads, so "20% (cycle time)"
and "20% (adoption)" stay different details, exactly as ``_percentage_contexts_collide`` decides.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import DETAIL_COUNT_DURATION_HEADS
from apps_rg.runtime.quality.overlap_engine import (
    _SENT_SPLIT_RE,
    _percentage_contexts_collide,
    load_default_overlap_policy,
)
from apps_rg.runtime.quality.rare_term_lexicon import RareTermLexicon, extract_zero_outcomes
from apps_rg.runtime.quality.text_units import (
    _NUMBER_UNIT_RE,
    ENGLISH_GRAMMAR_STOPWORDS,
    content_stem,
    extract_number_unit_contexts,
    normalize_number_unit,
    tokenize_text,
)

DETAIL_KINDS: tuple[str, ...] = ("sig", "num", "zero", "count")

# A counted noun phrase: an integer or "N+" then up to two modifiers and a plural head noun
# ("11 core workstreams", "100+ software engineers"). Two mentions are the same detail when the
# number and the head noun match, so "5 of 8 assessments" and "8 telemetry surfaces" differ.
# Not a count: a number the number-unit extractor owns ($, %, x, 1,000+ seats), a year, a
# duration, a number below 2, or a number named by the word before it: an acronym ("SOC 2") or a
# capitalized word inside a sentence ("Fortune 200").
_COUNT_RE = re.compile(r"(?<![\w$.,/-])(\d{1,6})(\+?)(?=\s)")
_COUNT_WORD_RE = re.compile(r"\s+([A-Za-z][A-Za-z&-]*)")
_COUNT_MAX_WORDS = 3


def _plural_noun(word: str) -> bool:
    w = word.lower()
    return len(w) >= 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")) and w not in ENGLISH_GRAMMAR_STOPWORDS


def extract_counts(text: str) -> list[tuple[str, str]]:
    """(``count:`` key, surface label) for each counted noun phrase, in order."""
    body = str(text or "")
    owned = [m.span() for m in _NUMBER_UNIT_RE.finditer(body)]
    out: list[tuple[str, str]] = []
    for match in _COUNT_RE.finditer(body):
        start, end = match.span()
        number, plus = match.group(1), match.group(2)
        if any(a < end and start < b for a, b in owned):
            continue
        if not plus and len(number) == 4 and 1900 <= int(number) <= 2099:
            continue
        before = body[:start].rstrip()
        prev = re.search(r"([A-Za-z][\w&-]*)$", before)
        if int(number) < 2:
            continue
        if prev and (
            (prev.group(1).isupper() and len(prev.group(1)) >= 2)
            or (prev.group(1)[0].isupper() and re.search(r"(?:^|[.!?:;\u2022])\s*$", before[: prev.start()]) is None)
        ):
            continue
        words: list[str] = []
        pos = end
        while len(words) < _COUNT_MAX_WORDS and (word := _COUNT_WORD_RE.match(body, pos)):
            if word.group(1).lower() in ENGLISH_GRAMMAR_STOPWORDS:
                break
            words.append(word.group(1))
            pos = word.end()
        head_at = next((i for i, w in enumerate(words) if _plural_noun(w)), None)
        if head_at is not None and head_at + 1 < len(words) and _plural_noun(words[head_at + 1]):
            head_at += 1  # "sales engineers": the head is the second plural
        if head_at is None or words[head_at].lower() in DETAIL_COUNT_DURATION_HEADS:
            continue
        key = f"count:{int(number)} {words[head_at].lower()}"
        if all(k != key for k, _ in out):
            out.append((key, " ".join([f"{number}{plus}", *words[: head_at + 1]])))
    return out


@lru_cache(maxsize=1)
def detail_lexicon() -> RareTermLexicon:
    """The signature-term lexicon the whole-resume overlap check uses (same policy thresholds)."""
    policy = load_default_overlap_policy()
    return RareTermLexicon.from_default_fact_inventory(
        max_signature_df_ratio=policy.max_signature_df_ratio,
        min_capitalization_ratio=policy.min_capitalization_ratio,
    )


@dataclass(frozen=True)
class ResumeDetail:
    """One detail: ``key`` uses the allocation fingerprint vocabulary; ``label`` is plain wording."""

    key: str
    context: tuple[str, ...] = ()
    label: str = ""

    @property
    def kind(self) -> str:
        return self.key.split(":", 1)[0]

    @property
    def is_percentage(self) -> bool:
        return self.kind == "num" and self.key.endswith("%")

    def same_detail(self, other: ResumeDetail) -> bool:
        """Same key; a percentage also needs colliding local contexts (empty context collides).

        Exactly the overlap engine's comparison, direction words included: on the archived runs
        the summary's "compliance submissions 40% faster" and a role bullet's "40% faster
        regulatory compliance submissions" share only "faster", and that is a real echo.
        """
        if self.key != other.key:
            return False
        if self.is_percentage:
            return _percentage_contexts_collide(self.context, other.context)
        return True

    def display(self) -> str:
        return self.label or self.key.split(":", 1)[-1]

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "context": list(self.context), "label": self.display()}

    @classmethod
    def from_mapping(cls, raw: Any) -> ResumeDetail | None:
        if isinstance(raw, ResumeDetail):
            return raw
        if not isinstance(raw, Mapping):
            return None
        key = str(raw.get("key") or "").strip()
        if key.split(":", 1)[0] not in DETAIL_KINDS or ":" not in key:
            return None
        context = tuple(str(s) for s in (raw.get("context") or ()) if str(s).strip())
        return cls(key=key, context=context, label=str(raw.get("label") or "").strip())


def names_detail(details: Iterable[ResumeDetail], detail: ResumeDetail) -> bool:
    return any(d.same_detail(detail) for d in details)


def _surface_term(text: str, term: str) -> str:
    match = _term_pattern(term).search(text)
    return match.group(0) if match else term


@lru_cache(maxsize=512)
def _term_pattern(term: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(part) for part in term.split())
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


def _context_words(text: str, context: Sequence[str]) -> str:
    by_stem: dict[str, str] = {}
    for tok in tokenize_text(text):
        by_stem.setdefault(content_stem(tok), tok)
    return " ".join(by_stem.get(stem, stem) for stem in context)


def _figure_surfaces(text: str) -> dict[str, str]:
    surfaces: dict[str, str] = {}
    for match in _NUMBER_UNIT_RE.finditer(text):
        norm = normalize_number_unit(match.group(0))
        if norm:
            surfaces.setdefault(norm, " ".join(match.group(0).split()))
    return surfaces


def extract_details(text: str) -> list[ResumeDetail]:
    """Details one unit of prose states (a sentence, a bullet, or one evidence field)."""
    body = str(text or "")
    if not body.strip():
        return []
    out = [
        ResumeDetail(key=f"sig:{term}", label=_surface_term(body, term))
        for term in detail_lexicon().extract_signature_terms(body)
    ]
    surfaces = _figure_surfaces(body)
    for figure, context in extract_number_unit_contexts(body):
        shown = surfaces.get(figure, figure)
        label = f"{shown} ({_context_words(body, context)})" if figure.endswith("%") and context else shown
        out.append(ResumeDetail(key=f"num:{figure}", context=tuple(context), label=label))
    out.extend(ResumeDetail(key=f"zero:{outcome}", label=f"zero {outcome}") for outcome in extract_zero_outcomes(body))
    out.extend(ResumeDetail(key=key, label=label) for key, label in extract_counts(body))
    return out


def details_for_fingerprint(tokens: Iterable[Any], texts: Sequence[str]) -> list[ResumeDetail]:
    """Allocated details for fingerprint tokens; the first text that states one supplies its context."""
    stated = [d for text in texts for d in extract_details(text)]
    out: list[ResumeDetail] = []
    # A malformed plan row (a bare string, a number, a mapping) carries no fingerprint tokens.
    for raw in tokens if isinstance(tokens, (list, tuple, set, frozenset)) else ():
        key = str(raw or "").strip()
        if key.split(":", 1)[0] not in DETAIL_KINDS or ":" not in key:
            continue
        match = next((d for d in stated if d.key == key), None)
        value = key.split(":", 1)[1]
        out.append(match or ResumeDetail(key=key, label=f"zero {value}" if key.startswith("zero:") else value))
    return out


def prose_units(text: str | Sequence[str]) -> list[str]:
    """Sentences of the given prose (bullets stay one unit each), the overlap engine's unit grain."""
    lines = text.splitlines() if isinstance(text, str) else [str(t or "") for t in text]
    return [s.strip() for line in lines for s in _SENT_SPLIT_RE.split(line.strip()) if s.strip()]


def stated_reserved_details(text: str | Sequence[str], reserved: Iterable[ResumeDetail]) -> list[ResumeDetail]:
    """Reserved details the prose states; signature terms match as whole words, case-insensitive."""
    pending = list(reserved)
    if not pending:
        return []
    units = prose_units(text)
    found: list[ResumeDetail] = []
    for detail in pending:
        if detail.kind == "sig":
            hit = any(_term_pattern(detail.key[4:]).search(unit) for unit in units)
        elif detail.kind == "num":
            hit = any(
                detail.same_detail(ResumeDetail(key=f"num:{figure}", context=tuple(context)))
                for unit in units
                for figure, context in extract_number_unit_contexts(unit)
            )
        elif detail.kind == "count":
            hit = any(key == detail.key for unit in units for key, _ in extract_counts(unit))
        else:
            hit = any(f"zero:{outcome}" == detail.key for unit in units for outcome in extract_zero_outcomes(unit))
        if hit and detail not in found:
            found.append(detail)
    return found


__all__ = [
    "DETAIL_KINDS",
    "ResumeDetail",
    "detail_lexicon",
    "details_for_fingerprint",
    "extract_counts",
    "extract_details",
    "names_detail",
    "prose_units",
    "stated_reserved_details",
]
