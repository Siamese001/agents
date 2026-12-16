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

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    DETAIL_COUNT_DURATION_HEADS,
    ROLE_SCOPE_GROUP_NOUNS,
    ROLE_SCOPE_HYPHEN_SIZE_UNITS,
    ROLE_SCOPE_PEOPLE_HEADS,
)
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
    return [(key, label) for key, label, _span in _count_spans(str(text or ""))]


def _count_spans(body: str) -> list[tuple[str, str, tuple[int, int]]]:
    """``extract_counts`` with each label's span in ``body`` (the number through the head noun)."""
    owned = [m.span() for m in _NUMBER_UNIT_RE.finditer(body)]
    out: list[tuple[str, str, tuple[int, int]]] = []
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
        matches = _noun_words(body, end)
        words = [word.group(1) for word in matches]
        head_at = next((i for i, w in enumerate(words) if _plural_noun(w)), None)
        if head_at is not None and head_at + 1 < len(words) and _plural_noun(words[head_at + 1]):
            head_at += 1  # "sales engineers": the head is the second plural
        if head_at is None or words[head_at].lower() in DETAIL_COUNT_DURATION_HEADS:
            continue
        key = f"count:{int(number)} {words[head_at].lower()}"
        if all(k != key for k, _, _ in out):
            out.append((key, " ".join([f"{number}{plus}", *words[: head_at + 1]]), (start, matches[head_at].end())))
    return out


def _noun_words(body: str, pos: int) -> list[re.Match[str]]:
    """Up to ``_COUNT_MAX_WORDS`` words from ``pos``, stopping at a grammar word or a non-word."""
    words: list[re.Match[str]] = []
    while len(words) < _COUNT_MAX_WORDS and (word := _COUNT_WORD_RE.match(body, pos)):
        if word.group(1).lower() in ENGLISH_GRAMMAR_STOPWORDS:
            break
        words.append(word)
        pos = word.end()
    return words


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


# A led group that grew: the group noun (with the word before it), then "from 8 to 28" or "8 to 28"
# in the same clause ("scaled the engineering organization from 8 to 28"). Not a duration or a
# rate ("cut the team's cycle from 6 to 3 weeks").
_GROUP_GROWTH_RE = re.compile(
    r"\b((?:[A-Za-z][A-Za-z/&-]*\s+)?(?:" + "|".join(sorted(ROLE_SCOPE_GROUP_NOUNS)) + r"))\b"
    r"[^.;:,()]{0,40}?\b(?:from\s+)?(\d{1,6})\s+to\s+(\d{1,6})\b"
    r"(?!\s*(?:%|percent\b|x\b|" + "|".join(sorted(DETAIL_COUNT_DURATION_HEADS)) + r"\b))",
    re.IGNORECASE,
)
_LED_WORDS: frozenset[str] = ROLE_SCOPE_PEOPLE_HEADS | ROLE_SCOPE_GROUP_NOUNS
# A hyphenated group size: "20-member distributed global team" (the size, a size unit, up to three
# modifiers, then a group noun). The plain count reader skips "20-member": its number is not
# followed by a space.
_HYPHEN_GROUP_SIZE_RE = re.compile(
    r"(?<![\w$.,/-])(\d{1,6})-(" + "|".join(sorted(ROLE_SCOPE_HYPHEN_SIZE_UNITS)) + r")"
    r"((?:\s+[A-Za-z][A-Za-z&/-]*){0,3}?)\s+(" + "|".join(sorted(ROLE_SCOPE_GROUP_NOUNS)) + r")\b",
    re.IGNORECASE,
)
# A counted group of people goes on over the people nouns coordinated with it: "105 software
# engineers and data leaders", "12 engineers, analysts, and designers". A link is "and" or "or"
# (a comma before it is fine) or a comma inside a list that an "and" or "or" closes; each further
# conjunct is up to ``_COUNT_MAX_WORDS`` words with no number or grammar word, through its last
# people head. A comma with no closing "and" is an aside, not part of the group.
_GROUP_LINK_RE = re.compile(r"(?:\s*,)?\s+(and|or)(?=\s)|\s*,(?=\s)", re.IGNORECASE)


def _led_group_end(body: str, end: int) -> int:
    """Where the group of people a count names ends, its coordinated people nouns included."""
    group_end = pos = end
    while link := _GROUP_LINK_RE.match(body, pos):
        words = _noun_words(body, link.end())
        heads = [i for i, word in enumerate(words) if word.group(1).lower() in ROLE_SCOPE_PEOPLE_HEADS]
        if not heads:
            break
        pos = words[heads[-1]].end()
        if link.group(1):  # "and" / "or" closes the group
            group_end = pos
            break
    return group_end


def role_scope_statements(text: str) -> list[tuple[str, str]]:
    """(statement, who was led) for each people-leadership scale one unit of prose states.

    A statement is a count of people with the whole group the prose names ("105 software engineers
    and data leaders" -> "software engineers and data leaders"), a hyphenated group size ("20-member
    distributed global team" -> "distributed global team"), or a led group's growth ("engineering
    organization from 8 to 28" -> "engineering organization"). The second value names the people
    without the figure, for a writer that must leave the figure out.
    """
    body = str(text or "")
    out: list[tuple[str, str]] = []
    for key, label, (_start, end) in _count_spans(body):
        if key.rsplit(" ", 1)[-1] in ROLE_SCOPE_PEOPLE_HEADS:
            statement = " ".join(f"{label}{body[end:_led_group_end(body, end)]}".split())
            out.append((statement, statement.split(" ", 1)[1] if " " in statement else statement))
    for match in _HYPHEN_GROUP_SIZE_RE.finditer(body):
        modifiers = match.group(3).split()
        if int(match.group(1)) < 2 or any(word.lower() in ENGLISH_GRAMMAR_STOPWORDS for word in modifiers):
            continue
        group = " ".join([*modifiers, match.group(4)])
        out.append((f"{match.group(1)}-{match.group(2).lower()} {group}", group))
    for match in _GROUP_GROWTH_RE.finditer(body):
        group = " ".join(match.group(1).split())
        first = group.split(" ", 1)[0].lower()
        if " " in group and (first in ENGLISH_GRAMMAR_STOPWORDS or first.endswith("ed")):
            group = group.split(" ", 1)[1]  # "the team", "scaled team": keep the group noun only
        out.append((f"{group} from {match.group(2)} to {match.group(3)}", group))
    seen: set[str] = set()
    return [pair for pair in out if not (pair[0].lower() in seen or seen.add(pair[0].lower()))]


def scope_statement_figures(statement: str) -> tuple[str, ...]:
    """The figures of a role-scope statement ("team from 8 to 28" -> ("8", "28")): its identity."""
    return tuple(re.findall(r"\d+", str(statement).replace(",", "")))


_figures = scope_statement_figures


def restated_role_scope_figures(text: str | Sequence[str], statements: Sequence[str]) -> list[str]:
    """Role-scope statements in the prose that carry the same figures as one of ``statements``."""
    reserved = {figures for statement in statements if (figures := _figures(statement))}
    found: list[str] = []
    for unit in prose_units(text):
        for statement, _who in role_scope_statements(unit):
            if _figures(statement) in reserved and statement not in found:
                found.append(statement)
    return found


def stated_shared_role_scale(text: str | Sequence[str], entries: Iterable[Any]) -> list[str]:
    """Labels of the shared team-size rows (a people count or a led group's growth) the prose states."""
    rows = [row for row in entries if isinstance(row, Mapping)]
    details = [d for row in rows if (d := ResumeDetail.from_mapping(row)) is not None]
    statements = [str(row.get("label") or "") for row in rows if ResumeDetail.from_mapping(row) is None]
    found = [d.display() for d in stated_reserved_details(text, details)]
    found.extend(hit for hit in restated_role_scope_figures(text, statements) if hit not in found)
    return found


def _detail_spans(body: str, detail: ResumeDetail) -> list[tuple[int, int]]:
    """Where ``body`` states ``detail``: the figure, the count's number, or the zero outcome."""
    if detail.kind == "num":
        stated = {
            figure
            for figure, context in extract_number_unit_contexts(body)
            if detail.same_detail(ResumeDetail(key=f"num:{figure}", context=tuple(context)))
        }
        return [
            match.span()
            for match in _NUMBER_UNIT_RE.finditer(body)
            if normalize_number_unit(match.group(0)) in stated
        ]
    if detail.kind == "count":
        spans: list[tuple[int, int]] = []
        for key, label in extract_counts(body):
            if key != detail.key:
                continue
            for match in _term_pattern(label).finditer(body):
                number = re.match(r"\d[\d,]*\+?\s*", match.group(0))
                if number:
                    spans.append((match.start(), match.start() + number.end()))
        return spans
    if detail.kind == "zero":
        return [match.span() for match in _term_pattern(detail.display()).finditer(body)]
    return []


def _growth_spans(body: str, scope_statements: Sequence[str]) -> list[tuple[int, int]]:
    """The "from 8 to 28" of each team growth whose figures one of ``scope_statements`` carries,
    with a people noun right after it ("from 8 to 28 specialists"); the group noun stays."""
    reserved = {figures for statement in scope_statements if (figures := _figures(statement))}
    spans: list[tuple[int, int]] = []
    for match in _GROUP_GROWTH_RE.finditer(body):
        if (match.group(2), match.group(3)) not in reserved:
            continue
        lead = re.search(r"\bfrom\s+$", body[: match.start(2)], re.IGNORECASE)
        start = lead.start() if lead else match.start(2)
        end = match.end(3)
        tail = re.match(r"\s+([A-Za-z]+)", body[end:])
        if tail and tail.group(1).lower() in ROLE_SCOPE_PEOPLE_HEADS:
            end += tail.end()
        spans.append((start, end))
    return spans


def without_details(
    text: str,
    reserved: Iterable[ResumeDetail],
    *,
    scope_statements: Sequence[str] = (),
) -> str:
    """The prose with the reserved details' figures and the reserved team growths left out.

    Prompt input for a writer that must not state another section's details: "scaled the
    engineering organization from 8 to 28" reads "scaled the engineering organization", and
    "Directed 105 software engineers" reads "Directed software engineers". Words are only removed,
    so the result stays inside the verified wording.
    """
    body = " ".join(str(text or "").split())
    if not body:
        return ""
    spans = _growth_spans(body, scope_statements)
    for detail in reserved:
        spans.extend(_detail_spans(body, detail))
    if not spans:
        return body
    kept: list[str] = []
    pos = 0
    for start, end in sorted(spans):
        if end <= pos:
            continue
        kept.append(body[pos : max(pos, start)])
        pos = max(pos, end)
    kept.append(body[pos:])
    out = re.sub(r"\(\s*\)", "", " ".join("".join(kept).split()))
    out = re.sub(r"\s+([,.;:)])", r"\1", " ".join(out.split()))
    return out.strip(" ,;:")


def names_who_was_led(text: str | Sequence[str]) -> bool:
    """True when the prose names people or a group a role led ("engineers", "engineering organization")."""
    return any(tok in _LED_WORDS for unit in prose_units(text) for tok in tokenize_text(unit))


def shared_word_runs(
    text: str | Sequence[str],
    sentences: Sequence[str],
    *,
    longer_than: int,
    allowed: Sequence[str] = (),
) -> list[str]:
    """Maximal runs of more than ``longer_than`` consecutive words the prose shares with ``sentences``.

    The words of an ``allowed`` phrase where the prose states it (the team size a role narrative
    shares with the summary, worded as the facts word it) are not reused wording: they end a run
    and are never part of one, so the words around the phrase are counted on their own.
    """
    n = int(longer_than) + 1
    reference: set[tuple[str, ...]] = set()
    for sentence in sentences:
        tokens = tokenize_text(sentence)
        reference.update(tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1))
    found: list[str] = []
    if not reference:
        return found
    phrases = [tokens for phrase in allowed if (tokens := tuple(tokenize_text(phrase)))]
    for unit in prose_units(text):
        tokens = tokenize_text(unit)
        exempt = [False] * len(tokens)
        for phrase in phrases:
            for i in range(len(tokens) - len(phrase) + 1):
                if tuple(tokens[i : i + len(phrase)]) == phrase:
                    exempt[i : i + len(phrase)] = [True] * len(phrase)
        covered = [False] * len(tokens)
        for i in range(len(tokens) - n + 1):
            if not any(exempt[i : i + n]) and tuple(tokens[i : i + n]) in reference:
                covered[i : i + n] = [True] * n
        runs = " ".join(tok if hit else "|" for tok, hit in zip(tokens, covered)).split("|")
        found.extend(run.strip() for run in runs if run.strip() and run.strip() not in found)
    return found


__all__ = [
    "DETAIL_KINDS",
    "ResumeDetail",
    "detail_lexicon",
    "details_for_fingerprint",
    "extract_counts",
    "extract_details",
    "names_detail",
    "names_who_was_led",
    "prose_units",
    "restated_role_scope_figures",
    "role_scope_statements",
    "scope_statement_figures",
    "shared_word_runs",
    "stated_reserved_details",
    "stated_shared_role_scale",
    "without_details",
]
