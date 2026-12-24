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
    ROLE_SCOPE_GROUP_DETERMINERS,
    ROLE_SCOPE_GROUP_NOUNS,
    ROLE_SCOPE_HYPHEN_SIZE_UNITS,
    ROLE_SCOPE_IRREGULAR_PARTICIPLES,
    ROLE_SCOPE_GUIDING_VERBS,
    ROLE_SCOPE_LEADERSHIP_NOUNS,
    ROLE_SCOPE_LEADING_VERB_BASE,
    ROLE_SCOPE_LEADING_VERBS,
    ROLE_SCOPE_PEOPLE_HEADS,
    ROLE_SCOPE_RELATION_GUIDES,
    ROLE_SCOPE_RELATION_LEADS,
    ROLE_SCOPE_RELATION_LINKED,
    ROLE_SCOPE_RELATION_LINKS,
    ROLE_SCOPE_RELATION_MAX_MODIFIERS,
    ROLE_SCOPE_RELATION_UNSTATED,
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
    NUMBER_WORD,
    NUMBER_WORDS,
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


def _role_scope_spans(body: str) -> list[tuple[str, str, int, int]]:
    """(statement, who was led, start, end) for each role-scope statement, with where ``body`` states it."""
    out: list[tuple[str, str, int, int]] = []
    for key, label, (start, end) in _count_spans(body):
        if key.rsplit(" ", 1)[-1] in ROLE_SCOPE_PEOPLE_HEADS:
            group_end = _led_group_end(body, end)
            statement = " ".join(f"{label}{body[end:group_end]}".split())
            out.append((statement, statement.split(" ", 1)[1] if " " in statement else statement, start, group_end))
    for match in _HYPHEN_GROUP_SIZE_RE.finditer(body):
        modifiers = match.group(3).split()
        if int(match.group(1)) < 2 or any(word.lower() in ENGLISH_GRAMMAR_STOPWORDS for word in modifiers):
            continue
        group = " ".join([*modifiers, match.group(4)])
        out.append((f"{match.group(1)}-{match.group(2).lower()} {group}", group, match.start(), match.end()))
    for match in _GROUP_GROWTH_RE.finditer(body):
        group = " ".join(match.group(1).split())
        start = match.start(1)
        first = group.split(" ", 1)[0].lower()
        if " " in group and (first in ENGLISH_GRAMMAR_STOPWORDS or first.endswith("ed")):
            group = group.split(" ", 1)[1]  # "the team", "scaled team": keep the group noun only
            start = match.start(1) + match.group(1).index(group.split(" ", 1)[0])
        out.append((f"{group} from {match.group(2)} to {match.group(3)}", group, start, match.end()))
    seen: set[str] = set()
    return [span for span in out if not (span[0].lower() in seen or seen.add(span[0].lower()))]


def role_scope_statements(text: str) -> list[tuple[str, str]]:
    """(statement, who was led) for each people-leadership scale one unit of prose states.

    A statement is a count of people with the whole group the prose names ("105 software engineers
    and data leaders" -> "software engineers and data leaders"), a hyphenated group size ("20-member
    distributed global team" -> "distributed global team"), or a led group's growth ("engineering
    organization from 8 to 28" -> "engineering organization"). The second value names the people
    without the figure, for a writer that must leave the figure out.
    """
    return [(statement, who) for statement, who, _start, _end in _role_scope_spans(str(text or ""))]


# Where a clause ends: a sentence end, a semicolon, a colon, or a parenthesis. A comma ends the
# words that qualify a group unless it is part of a short list an "and" or "or" closes ("spanning
# EMEA, APAC, and North America").
_CLAUSE_BREAK_RE = re.compile(r"[;:()\[\]]|[.!?](?=\s|$)")
_QUALIFIER_LIST_RE = re.compile(
    r",\s+(?:(?:[A-Za-z][\w&/-]*\s?){1,3},\s+)*(?:and|or)\s+(?:[A-Za-z][\w&/-]*\s?){1,3}(?=[,;:.()]|$)"
)
_QUALIFIER_BREAK_RE = re.compile(r"[,;:()\[\]]|[.!?](?=\s|$)")
_GROWTH_RANGE_TAIL_RE = re.compile(r"(?:\bfrom\s+)?\b\d[\d,]*\s+to\s+$", re.IGNORECASE)
_RELATION_TOKEN_RE = re.compile(r"[A-Za-z0-9][\w'’&/+.-]*[A-Za-z0-9]|[A-Za-z0-9]|,")
# The words before a group that may be quoted as the work the role did with it.
_RELATION_MAX_CLAUSE_WORDS = 24


def _clause_start(body: str, pos: int) -> int:
    breaks = [m.end() for m in _CLAUSE_BREAK_RE.finditer(body, 0, pos)]
    start = breaks[-1] if breaks else 0
    words = list(re.finditer(r"\S+", body[start:pos]))
    if len(words) > _RELATION_MAX_CLAUSE_WORDS:
        comma = body.rfind(",", start, pos)
        start = comma + 1 if comma >= 0 else start + words[-_RELATION_MAX_CLAUSE_WORDS].start()
    return start + len(body[start:pos]) - len(body[start:pos].lstrip())


def _qualifier_end(body: str, pos: int) -> int:
    """Where the words that qualify a group ("spanning EMEA, APAC, and North America") end: words
    right after the group that open with a link word or an -ing word ("serving ..."); anything else
    ("and securing multimillion-dollar transactions") is another clause, not a qualifier."""
    first = re.match(r"\s*([A-Za-z][\w'’-]*)", body[pos:])
    head = first.group(1).lower() if first else ""
    if not head or not (head in ROLE_SCOPE_RELATION_LINKS or (head.endswith("ing") and head not in ROLE_SCOPE_LEADING_VERBS)):
        return pos
    end = pos
    while end < len(body):
        nxt = _QUALIFIER_BREAK_RE.search(body, end)
        if nxt is None:
            return len(body.rstrip())
        if nxt.group(0) != ",":
            return nxt.start()
        listed = _QUALIFIER_LIST_RE.match(body, nxt.start())
        if not listed:
            return nxt.start()
        end = listed.end()
    return end


def _bare(word: str) -> str:
    return re.sub(r"['’]s$", "", word.lower())


def _scope_governor(body: str, start: int) -> tuple[str, str, int]:
    """(relation, governing words, where they start) for the group named at ``start``.

    Scanning back from the group over determiners, up to ``ROLE_SCOPE_RELATION_MAX_MODIFIERS``
    modifiers and "and"/"or": a leading verb governs it (leads, or guides for a guiding verb:
    "guiding a 20-member distributed sales team"); a link word reaches it (linked, or leads when a
    leadership noun comes right before the link word: "leadership of"); a comma, a clause break, or
    anything else ends the scan (unstated). A leading-verb form right after a determiner is an
    adjective ("a growing team"), not a governor.
    """
    # The upper end of a growth ("scaled the organization from 8 to 28 specialists") is governed by
    # whatever governs the growth, not by its "to".
    growth = _GROWTH_RANGE_TAIL_RE.search(body, 0, start)
    if growth:
        start = growth.start()
    clause = _clause_start(body, start)
    tokens = list(_RELATION_TOKEN_RE.finditer(body, clause, start))
    modifiers = 0
    for i in range(len(tokens) - 1, -1, -1):
        word = tokens[i].group(0)
        low = _bare(word)
        if word == ",":
            break
        if low in ROLE_SCOPE_GROUP_DETERMINERS or low in {"and", "or"}:
            continue
        before = _bare(tokens[i - 1].group(0)) if i > 0 else ""
        if low in ROLE_SCOPE_RELATION_LINKS:
            if before in ROLE_SCOPE_LEADERSHIP_NOUNS:
                return ROLE_SCOPE_RELATION_LEADS, f"{tokens[i - 1].group(0)} {word}", tokens[i - 1].start()
            return ROLE_SCOPE_RELATION_LINKED, word, tokens[i].start()
        if low in ROLE_SCOPE_LEADING_VERBS and before not in ROLE_SCOPE_GROUP_DETERMINERS:
            relation = ROLE_SCOPE_RELATION_GUIDES if low in ROLE_SCOPE_GUIDING_VERBS else ROLE_SCOPE_RELATION_LEADS
            return relation, word, tokens[i].start()
        modifiers += 1
        if modifiers > ROLE_SCOPE_RELATION_MAX_MODIFIERS:
            break
    return ROLE_SCOPE_RELATION_UNSTATED, "", -1


def _relation_verb(body: str, clause: int, link_start: int) -> str:
    """The evidence's verb for a linked group: a participle right before the link word ("handoffs
    directed across"), else the clause's opening verb ("Directed ... handoffs across")."""
    words = re.findall(r"[A-Za-z][\w'’-]*", body[clause:link_start])
    if not words:
        return ""
    last, first = words[-1], words[0]
    if last.lower().endswith("ed") or last.lower() in ROLE_SCOPE_IRREGULAR_PARTICIPLES:
        return last
    if first[0].isupper() and (first.lower().endswith("ed") or first.lower() in ROLE_SCOPE_IRREGULAR_PARTICIPLES):
        return first
    return ""


def role_scope_relations(text: str) -> list[dict[str, str]]:
    """How the prose relates the role to each group it names (``role_scope_statements``).

    Each row: the statement and who was led; ``relation`` (``ROLE_SCOPE_RELATION_*``); ``governor``,
    the evidence's governing words (the leading verb, "leadership of", or the link word); ``verb``,
    the evidence's verb for the clause ("directed" in "handoffs directed across"; the leading verb
    when it leads or guides); ``qualifiers``, the words after the group that say whom or where it
    served; and ``evidence``, the evidence's own words for the relation: from the governing verb for
    a led or guided group ("Led 105 software engineers and data leaders", "guiding a 20-member
    distributed sales team"), else the clause through its qualifiers
    ("technical discovery-to-architecture handoffs directed across a 20-member distributed global team
    spanning EMEA, APAC, and North America"). Words are only quoted, never rewritten.
    """
    body = " ".join(str(text or "").split())
    out: list[dict[str, str]] = []
    for statement, who, start, end in _role_scope_spans(body):
        relation, governor, gov_start = _scope_governor(body, start)
        qual_end = _qualifier_end(body, end)
        qualifiers = body[end:qual_end].strip(" ,")
        clause = _clause_start(body, start)
        if relation in (ROLE_SCOPE_RELATION_LEADS, ROLE_SCOPE_RELATION_GUIDES):
            evidence = body[gov_start:end]
            verb = governor if _bare(governor) in ROLE_SCOPE_LEADING_VERBS else ""
        else:
            evidence = body[clause:qual_end]
            verb = _relation_verb(body, clause, gov_start) if relation == ROLE_SCOPE_RELATION_LINKED else ""
        out.append({
            "statement": statement, "led": who, "relation": relation, "governor": governor, "verb": verb,
            "qualifiers": qualifiers, "evidence": " ".join(evidence.split()).strip(" ,"),
        })
    return out


def _singular(word: str) -> str:
    w = word.lower()
    return w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 3 else w


def _group_heads(who: str) -> set[str]:
    led_words = {_singular(w) for w in _LED_WORDS}
    return {_singular(tok) for tok in tokenize_text(who) if _singular(tok) in led_words}


def same_role_scope_group(statement: str, other: str) -> bool:
    """True when two role-scope statements name the same group: the same figures and a group noun in
    common ("20-member distributed global team" and "20-member distributed sales team")."""
    figures = _figures(statement)
    return bool(figures) and figures == _figures(other) and bool(_group_heads(statement) & _group_heads(other))


def upgraded_role_scope_relations(
    text: str | Sequence[str],
    groups: Sequence[str],
    *,
    led_groups: Sequence[str] = (),
    allowed_verbs: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Where the prose makes one of ``groups`` (statements the evidence does not relate to the role as
    leadership) the object of a leading verb or of a leadership noun: "managed a 20-member
    distributed global team". A guiding verb whose base the evidence itself uses for that group
    (``allowed_verbs``: statement -> verb bases, "guide" for "guiding a 20-member distributed sales
    team") keeps the relation and is not an upgrade; any other leading verb is. A mention is one of
    those groups when it carries its figure or, with no figure, its group noun ("directed a
    distributed global team"); a group noun that a group the evidence says the role led also has is
    left to that group (``led_groups``)."""
    allowed = {str(k): {str(v) for v in vs} for k, vs in (allowed_verbs or {}).items()}
    heads_of = {statement: _group_heads(statement) for statement in groups}
    led_heads = set().union(*(_group_heads(statement) for statement in led_groups)) if led_groups else set()
    heads = set().union(*heads_of.values()) - led_heads if groups else set()
    found: list[str] = []

    def _check(unit: str, start: int, end: int, matched: Sequence[str]) -> None:
        relation, governor, gov_start = _scope_governor(unit, start)
        if relation in (ROLE_SCOPE_RELATION_UNSTATED, ROLE_SCOPE_RELATION_LINKED):
            return
        base = ROLE_SCOPE_LEADING_VERB_BASE.get(_bare(governor), "")
        if relation == ROLE_SCOPE_RELATION_GUIDES and any(base in allowed.get(group, set()) for group in matched):
            return
        phrase = " ".join(unit[gov_start:end].split())
        if phrase not in found:
            found.append(phrase)

    for unit in prose_units(text):
        body = " ".join(unit.split())
        covered: list[tuple[int, int]] = []
        for statement, who, start, end in _role_scope_spans(body):
            covered.append((start, end))
            matched = [
                group for group in groups
                if (_figures(statement) and _figures(statement) == _figures(group))
                or (_group_heads(who) & (heads_of[group] - led_heads))
            ]
            if matched:
                _check(body, start, end, matched)
        for word in re.finditer(r"[A-Za-z][\w'’-]*", body):
            noun = _singular(_bare(word.group(0)))
            if any(a <= word.start() < b for a, b in covered) or noun not in heads:
                continue
            _check(body, word.start(), word.end(), [group for group in groups if noun in heads_of[group]])
    return found


def ruled_team_relation_upgrades(text: str | Sequence[str], *, allowed_verb_bases: Iterable[str]) -> list[str]:
    """Where the prose makes a group of people the object of a leading verb outside
    ``allowed_verb_bases`` or of a leadership noun ("directed a 20-member distributed global team",
    "head of the delivery team"), for a role the operator ruled relates to its teams only through
    those verbs. Counted groups ("20-member ... team", "105 engineers") and bare group or people
    nouns ("the team", "architects") are both read; a group the prose reaches through a link word
    ("handoffs across a 20-member team", "packaged for compliance teams") is not an upgrade."""
    allowed = {str(base) for base in allowed_verb_bases}
    group_words = {_singular(word) for word in _LED_WORDS}
    found: list[str] = []
    for unit in prose_units(text):
        body = " ".join(unit.split())
        spans = [(start, end) for _statement, _who, start, end in _role_scope_spans(body)]
        bare = [
            (word.start(), word.end())
            for word in re.finditer(r"[A-Za-z][\w'’-]*", body)
            if _singular(_bare(word.group(0))) in group_words and not any(a <= word.start() < b for a, b in spans)
        ]
        for start, end in [*spans, *bare]:
            relation, governor, gov_start = _scope_governor(body, start)
            if relation in (ROLE_SCOPE_RELATION_UNSTATED, ROLE_SCOPE_RELATION_LINKED):
                continue
            if ROLE_SCOPE_LEADING_VERB_BASE.get(_bare(governor), "") in allowed:
                continue
            phrase = " ".join(body[gov_start:end].split())
            if phrase not in found:
                found.append(phrase)
    return found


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


_GROWTH_LABEL_RE = re.compile(r"^(.+?) from (\d{1,6}) to (\d{1,6})$")


def shared_growth_parts(label: str) -> tuple[str, int, int] | None:
    """("engineering organization", 8, 28) for a shared growth label; None for a head count."""
    match = _GROWTH_LABEL_RE.match(" ".join(str(label or "").split()))
    return (match.group(1), int(match.group(2)), int(match.group(3))) if match else None


def _group_name_stem(word: str) -> str:
    stem = _singular(word)
    return stem[:-3] if stem.endswith("ing") and len(stem) > 6 else stem


# A plain whole number, in digits or words. Money, a percent, a decimal and "24/7" are none; "one" is an article.
_PLAIN_NUMBER_RE = re.compile(
    rf"(?<![\w$.,/])(?:(?P<digits>\d{{1,6}})(?P<plus>\+?)|(?P<words>(?:{NUMBER_WORD})(?:[ -](?:{NUMBER_WORD}))?))"
    r"(?![\w%/]|[.,]\d|\s*(?:%|percent\b))",
    re.IGNORECASE,
)
_VAGUE_HEAD_COUNT_RE = re.compile(r"\b(?:dozens?|scores|hundreds?|thousands?)\b", re.IGNORECASE)
_RANGE_JOIN_RE = re.compile(r"\s*(?:to|or|and|-|–)\s*\Z", re.IGNORECASE)
_PEOPLE_WORDS: frozenset[str] = frozenset({_singular(head) for head in ROLE_SCOPE_PEOPLE_HEADS}) | {
    "people", "person", "staff", "headcount", "workforce", "strong",
}
_DURATION_WORDS: frozenset[str] = frozenset({_singular(head) for head in DETAIL_COUNT_DURATION_HEADS})


def _words_counted(after: str, limit: int = 4) -> list[str]:
    """The words a number stands in front of: up to the next grammar word or punctuation mark."""
    words: list[str] = []
    for tok in re.findall(r"[A-Za-z]+|[^\sA-Za-z-]", after)[:limit]:
        if not tok.isalpha() or tok.lower() in ENGLISH_GRAMMAR_STOPWORDS:
            break
        words.append(tok.lower())
    return words


def _is_people_count(before: str, value: int, after: str) -> bool:
    """Whether a number counts people: it stands before a people word, or before no other counted thing."""
    if re.search(r"[A-Za-z]-\Z", before):  # "GPT-4"
        return False
    counted = _words_counted(after)
    if any(_singular(word) in _PEOPLE_WORDS for word in counted):
        return True
    if any(_singular(word) in _DURATION_WORDS or (word.endswith("s") and not word.endswith("ss")) for word in counted):
        return False
    # "Llama 3", "Phase 2": a capitalized word inside the sentence takes the number into its name.
    if re.search(r"[^\s.:;]\s+[A-Z][A-Za-z]*\s\Z", before) and not after.startswith("-"):
        return False
    # "in 2023", "SOC 2": a year, or part of a name.
    return not 1900 <= value <= 2100 and not re.search(r"\b[A-Z]{2,}\s\Z", before)


def _number_value(match: re.Match[str]) -> int:
    """The whole number ``_PLAIN_NUMBER_RE`` matched, in digits or words."""
    if words := match.group("words"):
        return sum(NUMBER_WORDS[word] for word in re.split(r"[ -]", words.lower()))
    return int(match.group("digits"))


def _tells_growth_backwards(sentence: str, low: int, high: int) -> bool:
    """True for "from 28 to 8" where the team grew from 8 to 28. "To 28 people, up from 8" keeps the order."""
    ends: dict[int, re.Match[str]] = {}
    for match in _PLAIN_NUMBER_RE.finditer(sentence):
        ends.setdefault(_number_value(match), match)
    first, second = ends.get(high), ends.get(low)
    if first is None or second is None or first.start() > second.start():
        return False
    return bool(
        re.search(r"\bfrom\s+(?:[a-z]+\s+){0,2}\Z", sentence[: first.start()], re.IGNORECASE)
        or re.search(r"(?:\bto|[-\u2013])\s*\Z", sentence[: second.start()], re.IGNORECASE)
    )


def head_counts(sentence: str) -> list[str]:
    """Every head count one sentence states, as a number ("eight" is "8"; "28+" and "dozens" stay as written)."""
    found: list[str] = []
    follows: tuple[int, bool] | None = None  # where the next number starts, and whether it counts people
    for match in reversed(list(_PLAIN_NUMBER_RE.finditer(sentence))):
        value = _number_value(match)
        # Both ends of "8 to 28 people" count what the last one counts.
        if follows and _RANGE_JOIN_RE.fullmatch(sentence[match.end() : follows[0]]):
            people = follows[1]
        else:
            people = _is_people_count(sentence[: match.start()], value, sentence[match.end() :])
        follows = (match.start(), people)
        if people:
            found.insert(0, f"{value}{match.group('plus') or ''}")
    for match in _VAGUE_HEAD_COUNT_RE.finditer(sentence):
        after = re.sub(r"\A\s*of\b", "", sentence[match.end() :])
        if any(_singular(word) in _PEOPLE_WORDS for word in _words_counted(after)):
            found.append(match.group(0).lower())
    return found


def _named_groups(text: str) -> list[set[str]]:
    """The words naming each group ``text`` mentions, in order (empty for a bare "the team")."""
    tokens = tokenize_text(text)
    groups: list[set[str]] = []
    for index, tok in enumerate(tokens):
        if tok not in ROLE_SCOPE_GROUP_NOUNS or tok == "people":
            continue
        name: set[str] = set()
        for word in reversed(tokens[max(0, index - 3) : index]):
            if word in ENGLISH_GRAMMAR_STOPWORDS or word in ROLE_SCOPE_LEADING_VERBS or word.isdigit():
                break
            name.add(_group_name_stem(word))
        groups.append(name)
    return groups


def _growth_counts_other_things(body: str, group: str, low: int, high: int) -> list[str]:
    """What "from 8 to 28" counts where that is not the people of ``group``: "from 8 to 28 managers", "grew clients
    from 8 to 28". The approved growth counts the group's people, so its noun is a word for people in general or for
    this group ("engineers" of the engineering organization)."""
    own = {_group_name_stem(word) for word in tokenize_text(group)}
    general = _PEOPLE_WORDS - {_singular(head) for head in ROLE_SCOPE_PEOPLE_HEADS}

    def _other(words: Sequence[str]) -> list[str]:
        things = [w for w in words if w not in ROLE_SCOPE_LEADING_VERBS and _singular(w) not in _DURATION_WORDS and (
            _singular(w) in _PEOPLE_WORDS or w in ROLE_SCOPE_GROUP_NOUNS or (w.endswith("s") and not w.endswith("ss")))]  # fmt: skip
        named = any(_singular(w) in general or w in ROLE_SCOPE_GROUP_NOUNS or _group_name_stem(w) in own for w in things)
        return [] if named else things[:1]

    numbers = list(_PLAIN_NUMBER_RE.finditer(body))
    found: list[str] = []
    for first, second in zip(numbers, numbers[1:], strict=False):
        between = body[first.end() : second.start()]
        if (_number_value(first), _number_value(second)) != (low, high) or not re.fullmatch(r"\s+(?:[A-Za-z-]+\s+){0,3}to\s+|\s*[-\u2013]\s*", between):
            continue
        grown = re.search(r"([A-Za-z]+)\s+(?:from\s+)?\Z", body[: first.start()])
        found += _other([grown.group(1).lower()] if grown else []) or _other(_words_counted(body[second.end() :]))
    return found


def shared_growth_problems(text: str | Sequence[str], label: str) -> list[str]:
    """What is wrong with how the prose tells a shared team growth ("engineering organization from 8 to 28").

    The rule reads numbers, not grammar, so any wording is free: in a sentence about this team the head counts are
    the growth's two figures, both or neither, and no other head count. A sentence that gives those two figures to
    another named group is wrong too. Prose that tells no head count has no problem.
    """
    parts = shared_growth_parts(label)
    if parts is None:
        return []
    group, low, high = parts
    names = {_group_name_stem(tok) for tok in tokenize_text(group) if _singular(tok) not in _group_heads(group)}
    growth = (str(low), str(high))
    problems: list[str] = []
    for unit in prose_units(text):
        body = " ".join(unit.split())
        counts = head_counts(body)
        for thing in _growth_counts_other_things(body, group, low, high):
            problems.append(f"gives the growth from {low} to {high} to {thing}; it counts the people of the {group}")
        if not counts:
            continue
        first = next((m.start() for m in _PLAIN_NUMBER_RE.finditer(body)), len(body))
        before, everywhere = _named_groups(body[:first]), _named_groups(body)
        # The group the counts follow, else the one they stand in front of ("a 28-person sales team").
        told_of = before[-1] if before else next(iter(everywhere), None)
        counted_by_name = names <= {_group_name_stem(tok) for tok in tokenize_text(body[first:])}
        if told_of and not names <= told_of and not counted_by_name:
            if set(growth) <= set(counts):
                problems.append(f"gives the growth from {low} to {high} to another group than the {group}")
            continue
        if told_of is None and not set(growth) & set(counts):
            continue  # a head count of a group this sentence does not name
        for count in dict.fromkeys(c for c in counts if c not in growth):
            problems.append(f"gives the {group} a head count of {count}, which does not state {low} to {high}")
        if _tells_growth_backwards(body, low, high):
            problems.append(f"gives the growth of the {group} backwards; it grew from {low} to {high}")
        missing = [figure for figure in growth if figure not in counts]
        if len(missing) == 1:
            stated = growth[1 - growth.index(missing[0])]
            problems.append(f"gives {stated} without the other figure of the growth from {low} to {high}")
    return list(dict.fromkeys(problems))


def stated_shared_role_scale(text: str | Sequence[str], entries: Iterable[Any]) -> list[str]:
    """Labels of the shared team-size rows (a people count or a led group's growth) the prose states."""
    rows = [row for row in entries if isinstance(row, Mapping)]
    details = [d for row in rows if (d := ResumeDetail.from_mapping(row)) is not None]
    statements = [str(row.get("label") or "") for row in rows if ResumeDetail.from_mapping(row) is None]
    found = [d.display() for d in stated_reserved_details(text, details)]
    found.extend(hit for hit in restated_role_scope_figures(text, statements) if hit not in found)
    counts = [set(head_counts(unit)) for unit in prose_units(text)]
    for label in statements:  # a growth told in other words than its label's
        growth = shared_growth_parts(label)
        if growth and not found and any({str(growth[1]), str(growth[2])} <= stated for stated in counts):
            found.append(label)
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
    "role_scope_relations",
    "role_scope_statements",
    "ruled_team_relation_upgrades",
    "scope_statement_figures",
    "head_counts",
    "shared_growth_parts",
    "shared_growth_problems",
    "shared_word_runs",
    "stated_reserved_details",
    "same_role_scope_group",
    "upgraded_role_scope_relations",
    "stated_shared_role_scale",
    "without_details",
]
