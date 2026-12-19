"""One English function-word vocabulary for every apps_rg tokenizer that drops function words (P10).

Eleven tokenizers kept their own literal stopword lists with no parity check, so one list could gain or
lose a word without any other moving (the W5 re-attack's plant P10 edited one and no preflight row
changed). ``ENGLISH_STOPWORDS`` is now the one list of English function words
(``infrastructure.types.metric_lexical_primitives.COMMON_LEXICAL_STOPWORDS``, shared with the other
subsystems). A tokenizer that drops fewer of them, or drops more words, reads a named variant below:

* ``shared`` is the part of ``ENGLISH_STOPWORDS`` it drops. It must be a subset: a function word a
  variant drops is a function word the one list has, and a word the list loses is lost by every variant
  (or the import fails here, naming the variant, so the selection is revisited on purpose).
* ``added`` is what it drops beyond function words (domain filler such as "platform", or pronouns the
  shared list does not carry), disjoint from ``ENGLISH_STOPWORDS``, with the reason in ``reason``.

Every variant's words equal the literal list it replaced, so behaviour did not move with the
consolidation. ``test_one_stopword_source`` fails on any new private list in apps_rg that looks like a
stopword list (four or more strings, three or more of them core function words) outside this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from infrastructure.types.metric_lexical_primitives import COMMON_LEXICAL_STOPWORDS

ENGLISH_STOPWORDS: frozenset[str] = COMMON_LEXICAL_STOPWORDS


@dataclass(frozen=True)
class StopwordVariant:
    """A tokenizer's stopwords: a declared part of the shared list plus declared non-function words."""

    name: str
    shared: frozenset[str]
    added: frozenset[str]
    reason: str

    @property
    def words(self) -> frozenset[str]:
        return self.shared | self.added


def _variant(name: str, shared: str, added: str = "", *, reason: str) -> StopwordVariant:
    return StopwordVariant(name, frozenset(shared.split()), frozenset(added.split()), reason)


_VARIANTS: tuple[StopwordVariant, ...] = (
    _variant(
        "token_overlap",
        "a an and are as at be by for from in into is it of on or that the this to with",
        reason="target-vs-candidate content-word overlap in the lane perf-sync helpers",
    ),
    _variant(
        "requirement_terms",
        "a an and are as at be by for from has had have in is of on or the to will with",
        reason="JD requirement keywords in the career-thesis alignment plan",
    ),
    _variant(
        "competency_terms",
        "a across an and at between by for from in into of on or over per the to under using via with within without",
        "ai architecture based data delivery engineering enterprise execution management ml operations platform quality systems",
        reason="competency X2: generic platform filler never counts as a distinguishing or grounded term",
    ),
    _variant(
        "outcome_phrase_boundary",
        "a across an and as at by for from in into of on or over per that the through to under via which while with within",
        "against",
        reason="bullet floor: the words that end the noun phrase after an outcome figure",
    ),
    _variant(
        "competency_identity_noise",
        "across and for from the with",
        "p2 skill sr tech w12",
        reason="graph authority: tokens that never identify a skill (id prefixes and connectives)",
    ),
    _variant(
        "surface_composition_connectives",
        "across and for of the through to via with",
        reason="competency surface composition: connectives allowed between grounded words",
    ),
    _variant(
        "copy_guard",
        "a across an and are as at by for from in into is of on or that the to who with",
        reason="executive-summary copy guard: words that never count as copied prose",
    ),
    _variant(
        "judge_span_function_words",
        "across and been for from have into over than that the their this through under was were which while with",
        "its them then",
        reason="judge finding spans: words that are not the content the finding quotes",
    ),
    _variant(
        "rendered_unit_competency_tokens",
        "a and for in of the to with",
        "ai architecture capabilities capability design engineering enterprise platform",
        reason="owner rendered-unit qrels: generic competency words that do not distinguish two units",
    ),
    _variant(
        "code_search_tokens",
        "a an and as for from in is of or the to while with",
        "assert async await break class cls continue def del elif else except false finally global if import "
        "lambda none nonlocal not pass raise return self true try yield",
        reason="sparse code-search sidecar: Python keywords and the English words code comments repeat",
    ),
    _variant(
        "headline_grounding_function_words",
        "across all and any are be been being for from had has have into more most other some such that the "
        "their these this those using very via was were when where which while who with",
        "also another did do does doing hers him his her i me mine my ours them they us we what whom whose "
        "you yours theirs less",
        reason="headline grounding: function words (and pronouns the shared list lacks) need no cited fact",
    ),
)


def _validate(variants: tuple[StopwordVariant, ...]) -> Mapping[str, StopwordVariant]:
    problems: list[str] = []
    by_name: dict[str, StopwordVariant] = {}
    for variant in variants:
        if variant.name in by_name:
            problems.append(f"{variant.name}: declared twice")
        by_name[variant.name] = variant
        lost = sorted(variant.shared - ENGLISH_STOPWORDS)
        if lost:
            problems.append(f"{variant.name}: selects {lost}, which ENGLISH_STOPWORDS does not have")
        hidden = sorted(variant.added & ENGLISH_STOPWORDS)
        if hidden:
            problems.append(f"{variant.name}: adds {hidden}, which are shared function words (select them)")
    if problems:
        raise ValueError("stopword variants drifted from ENGLISH_STOPWORDS: " + "; ".join(problems))
    return MappingProxyType(by_name)


STOPWORD_VARIANTS: Mapping[str, StopwordVariant] = _validate(_VARIANTS)

TOKEN_OVERLAP_STOPWORDS: frozenset[str] = STOPWORD_VARIANTS["token_overlap"].words
REQUIREMENT_TERM_STOPWORDS: frozenset[str] = STOPWORD_VARIANTS["requirement_terms"].words
COMPETENCY_TERM_STOPWORDS: frozenset[str] = STOPWORD_VARIANTS["competency_terms"].words
OUTCOME_PHRASE_BOUNDARY_WORDS: frozenset[str] = STOPWORD_VARIANTS["outcome_phrase_boundary"].words
COMPETENCY_IDENTITY_NOISE: frozenset[str] = STOPWORD_VARIANTS["competency_identity_noise"].words
SURFACE_COMPOSITION_CONNECTIVES: frozenset[str] = STOPWORD_VARIANTS["surface_composition_connectives"].words
COPY_GUARD_STOPWORDS: frozenset[str] = STOPWORD_VARIANTS["copy_guard"].words
JUDGE_SPAN_FUNCTION_WORDS: frozenset[str] = STOPWORD_VARIANTS["judge_span_function_words"].words
RENDERED_UNIT_COMPETENCY_STOPWORDS: frozenset[str] = STOPWORD_VARIANTS["rendered_unit_competency_tokens"].words
HEADLINE_GROUNDING_FUNCTION_WORDS: frozenset[str] = STOPWORD_VARIANTS["headline_grounding_function_words"].words
CODE_SEARCH_STOPWORDS: frozenset[str] = STOPWORD_VARIANTS["code_search_tokens"].words

__all__ = [
    "CODE_SEARCH_STOPWORDS",
    "COMPETENCY_IDENTITY_NOISE",
    "COMPETENCY_TERM_STOPWORDS",
    "COPY_GUARD_STOPWORDS",
    "ENGLISH_STOPWORDS",
    "HEADLINE_GROUNDING_FUNCTION_WORDS",
    "JUDGE_SPAN_FUNCTION_WORDS",
    "OUTCOME_PHRASE_BOUNDARY_WORDS",
    "RENDERED_UNIT_COMPETENCY_STOPWORDS",
    "REQUIREMENT_TERM_STOPWORDS",
    "STOPWORD_VARIANTS",
    "SURFACE_COMPOSITION_CONNECTIVES",
    "StopwordVariant",
    "TOKEN_OVERLAP_STOPWORDS",
]
