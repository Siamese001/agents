"""The short ordered list of role needs each judged section is graded against, fixed before drafting.

The judges' omission check ("what the target role needs") used to be open-ended: two judges reading
one draft named different missing facts, and a new one each round. The plan now fixes the list. Each
entry is one ask in the source's own words (a job-posting line, or a numbered research-brief fact)
together with the delivered-work statement, allocated to that section, that answers it.

How a list is built, for any posting:

- Asks come in order: the posting's requirement lines as the posting orders them, then the brief's
  source facts by number (``brief_source_facts``: sentences copied word for word from a cited page).
- An ask is answered by a statement when the statement's own words (its claim, action, scope and
  outcome; never a skill name or a capability label) state one of the ask's clauses: every content
  word of the clause but one in four, near each other, or the clause's single specific word. An ask
  for people leadership is answered by a statement whose scope says whom the role led.
- A line that lists items is answered as a whole when a statement states most of its words; a brief
  fact, being a sentence about the company, when a statement states three of its non-generic words.
- One statement answers one listed need, so a section never lists more needs than it has statements
  (and at most ``SECTION_NEED_LIMITS``). A further ask the same statement answers is recorded on that
  need as ``also_answers``.
- A section no clause matches lists one need: the posting ask that shares the most words with one
  of its statements, non-generic words first. An employer's bullet section that shares no word with the
  posting lists that employer's own work instead (``OWN_WORK_TIER``, as a narrative does), and so does a
  skills block, from the work its allocated terms name. Any other judged section still without a need
  (the headline, the summary) fails the plan.

The role narratives get their lists in a second step (``add_narrative_role_needs``), once their rows are
derived from the solved plan. A narrative is one sentence about one employer, so its list differs in
three ways:

- It holds only asks the narrative's own rows state outright, at most ``NARRATIVE_NEED_LIMIT``, with a
  people-leadership ask first when a row's scope says whom the role led. It is never given a "closest" ask: an early role is not asked for work it did not do.
- A narrative whose work answers no ask is not left unchecked. It lists one need, the role's own allocated
  work nearest the posting (``OWN_WORK_TIER``), which the narrative must state and must not dress up as
  an answer to the posting. So a narrative's list is never empty, and a missing list is still refused.
- It never changes another section's list, and an ask only a narrative answers fails no plan.

Nothing is lost silently. The plan records, for every ask, the statements that answer it and
each section that leaves it out with the reason; a posting ask some judged section can answer that is
on no list fails the plan. The lists are part of the allocation plan, so ``allocation_plan_digest``
seals them, and the writer and both judges read the same sealed list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Mapping, Sequence

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError, stable_digest
from apps_rg.runtime.c0.allocation.detail_ownership import row_role_scope
from apps_rg.runtime.c0.allocation.jd_requirement_coverage import extract_jd_requirement_lines
from apps_rg.runtime.c0.brief_source_facts import coerce_brief_source_facts
from apps_rg.runtime.c0.mandate_routing_engine import affirmed_job_text
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import HEADLINE_SEGMENT_COUNT, states_delivered_result
from apps_rg.runtime.contracts.stopword_vocab_ssot import ENGLISH_STOPWORDS, TOKEN_OVERLAP_STOPWORDS
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures

SECTION_ROLE_NEEDS_KEY = "section_role_needs"
SECTION_ROLE_NEEDS_SCHEMA = "apps_rg.section_role_needs.v1"
POSTING_SOURCE = "job_posting"
BRIEF_SOURCE = "research_brief_source_fact"

# What a section can hold. A headline has two pillars and a summary one claim per sentence, each
# from its own statement; a bullet section holds one need per bullet, which its statement count
# already bounds. A competencies block is read as a scan, so it is asked for the first six.
SECTION_NEED_LIMITS: Mapping[str, int] = {"headline": HEADLINE_SEGMENT_COUNT - 1, "executive_summary": 4, "competencies": 6}
# One sentence of role scope carries two needs; a third would make it a list of wins, which bullets state.
NARRATIVE_NEED_LIMIT = 2
NARRATIVE_SECTION_SUFFIX = "_narrative"
OWN_WORK_SOURCE = "role_episode"
MIN_CLAUSE_WORD_SHARE = 0.75
CLAUSE_TIER = "clause"
CLOSEST_TIER = "closest_ask"
OWN_WORK_TIER = "own_role_work"
MATCH_WINDOW_WORDS = 8
# A clause made only of words every posting uses ("agents into production") counts when the statement
# states all of them side by side.
PHRASE_WINDOW_WORDS = 5
# A posting line that lists items ("orchestration, tools, evaluation") is answered as a whole when a
# statement states most of the line.
MIN_LINE_WORD_SHARE = 0.6
MIN_LINE_WORDS = 3
# A brief fact is a sentence about the company, not an ask list: a statement answers it only when it
# states at least this many of the fact's non-generic words (two shared words are chance overlap).
MIN_BRIEF_WORDS = 3
# A clause carried by one word counts only when that word is specific: few statements state it.
SPECIFIC_WORD_MAX_SHARE = 0.25
MAX_ITEM_WORDS = 2

_WORD_RE = re.compile(r"[a-z][a-z0-9]+")
_CLAUSE_SPLIT_RE = re.compile(r"[,;:.()/&]|\s[–—-]\s|\band\b|\bor\b", re.IGNORECASE)
_HEAD_SPLIT_RE = re.compile(
    r"\b(?:of|across|within|for|through|with|to|in|into|on|at|from|between|by|including)\b", re.IGNORECASE
)
_SUFFIXES = tuple(
    sorted(
        "izations ization ational ations ation ators ator ating ated ates ate ments ment ities ity ically ical "
        "ics ic ness ies ings ing ers er ors or ed es s al ly ive e y ance ence ant ent ures ure".split(),
        key=len,
        reverse=True,
    )
)
_SHORT_SUFFIXES = frozenset({"ed", "ing", "s", "er"})
_IRREGULAR = {"led": "lead", "built": "build", "ran": "run", "drove": "drive", "grew": "grow"}
# "Secured five carriers" won them; it says nothing about security.
_IRREGULAR.update(dict.fromkeys(("secured", "securing"), "obtain"))
_LEAD_WORDS = frozenset(
    "lead leads leading manage manages managing build building hire hiring recruit recruiting coach coaching "
    "mentor mentoring develop developing grow growing direct directing".split()
)
_PRONOUNS = frozenset("our ours you your yours their theirs them they who whom its".split())
_GROUP_WORDS = frozenset("team teams organization organizations talent staff people workforce engineers".split())


@lru_cache(maxsize=None)  # depends on the word and constants only; one plan asks for the same words over and over
def _stem(word: str) -> str:
    word = _IRREGULAR.get(word, word)
    while True:
        for suffix in _SUFFIXES:
            keep = 3 if suffix in _SHORT_SUFFIXES else 4
            if word.endswith(suffix) and len(word) - len(suffix) >= keep:
                word = word[: -len(suffix)]
                break
        else:
            return word


def _raw_words(text: str) -> list[str]:
    return _WORD_RE.findall(str(text or "").lower().replace("\u2019", "'"))


def _content_stems(text: str) -> list[str]:
    return [
        _stem(w)
        for w in _raw_words(text)
        if len(w) > 2 and w not in _PRONOUNS and w not in TOKEN_OVERLAP_STOPWORDS and w not in ENGLISH_STOPWORDS
    ]


# Words any posting and any career statement use: sharing only these is chance overlap.
_GENERIC_STEMS = frozenset(
    _stem(w)
    for w in (
        "customer client product business company firm quality technology technical experience data platform "
        "enterprise develop development work support solution system program project process management manage "
        "delivery engineering service industry market value strategy strategic skill knowledge environment new "
        "model performance high level large record track leadership executive capability operation operational "
        "function role area field degree discipline software application agent user team result outcome standard "
        "practice relevant related financial year partner complex senior strong global internal external "
        "improvement improve culture growth change initiative priority focus time review report communication "
        "collaboration build design translate drive define ensure proven demonstrate deep requirement framework "
        "tool connect support help week month day hour quarter founder found lead based create across production own take"
    ).split()
)


@dataclass(frozen=True)
class _Ask:
    source: str
    source_id: str
    text: str

    @property
    def clauses(self) -> list[str]:
        return [c.strip() for c in _CLAUSE_SPLIT_RE.split(self.text) if _content_stems(c)]


class _Statement:
    """One allocated root's delivered work, with the section rows that carry it."""

    def __init__(self, root_id: str, rows: Sequence[Mapping[str, Any]]) -> None:
        first = rows[0]
        self.root_id = root_id
        self.rows = list(rows)
        # Delivered work only: the scope text describes the setting ("compliance programs at two banks").
        # An outcome field that holds writing guidance ("Frame as ...") states no work.
        outcome = str(first.get("root_claim_outcome") or "").strip()
        texts = [str(first.get(k) or "").strip() for k in ("root_claim_action", "root_claim_text")]
        texts.append(outcome if states_delivered_result(outcome) else "")
        self.texts = [t for t in dict.fromkeys(texts) if t]
        self.stems = _content_stems(" ".join(self.texts))
        self.stem_set = frozenset(self.stems)
        self.leads_people = any(row_role_scope(row) for row in rows)

    def stating(self, stems: frozenset[str]) -> str:
        """The delivered-work sentence that states most of ``stems`` (the action wins a tie)."""
        return max(self.texts, key=lambda t: len(stems & set(_content_stems(t))))

    def near(self, stems: frozenset[str], window: int) -> bool:
        """All ``stems`` occur within one window of ``window`` content words."""
        for start, stem in enumerate(self.stems):
            if stem in stems and stems <= set(self.stems[start : start + window]):
                return True
        return False


@dataclass(frozen=True)
class _Match:
    clauses: tuple[str, ...]
    stems: frozenset[str]
    people: bool = False

    @property
    def strength(self) -> tuple[int, int]:
        return (len(self.clauses), len(self.stems))


def _clause_match(clause: str, ask: _Ask, statement: _Statement, specific: frozenset[str]) -> tuple[frozenset[str], bool] | None:
    """(shared stems, answered as people leadership) when ``statement`` states ``clause``."""
    raw = set(_raw_words(clause))
    if statement.leads_people and raw & _GROUP_WORDS and set(_raw_words(ask.text)) & _LEAD_WORDS:
        return frozenset(_content_stems(clause)) & statement.stem_set, True
    opens_line = ask.text.strip().startswith(clause)
    head = _content_stems(_HEAD_SPLIT_RE.split(clause)[0])
    for stems in (_content_stems(clause), head):
        if not stems:
            continue
        # The verb that opens a posting line ("Define", "Own") asks who does it, not what is done.
        wanted = frozenset(stems) if stems[0] in statement.stem_set else frozenset(stems[1:])
        shared = wanted & statement.stem_set
        if (
            len(shared) >= 2
            and len(shared) / len(wanted) >= MIN_CLAUSE_WORD_SHARE
            and statement.near(shared, MATCH_WINDOW_WORDS)
            and (not shared <= _GENERIC_STEMS or (shared == wanted and statement.near(shared, PHRASE_WINDOW_WORDS)))
        ):
            return shared, False
    # One word answers a clause only when the clause is a list item ("privacy", "data governance"),
    # never when it heads a longer phrase.
    if head and len(set(_content_stems(clause))) <= MAX_ITEM_WORDS:
        wanted = frozenset(head[1:]) if opens_line and head[0] not in statement.stem_set else frozenset(head)
        if len(wanted) == 1 and not (opens_line and len(head) == 1) and wanted <= statement.stem_set & specific:
            return wanted, False
    return None


def _clauses_with(ask: _Ask, stems: frozenset[str]) -> tuple[str, ...]:
    return tuple(c for c in ask.clauses if frozenset(_content_stems(c)) & stems)


def _match(ask: _Ask, statement: _Statement, specific: frozenset[str], *, loose: frozenset[str] | None = None) -> _Match | None:
    """How ``statement`` answers ``ask``. With ``loose`` any clause sharing one word outside ``loose`` matches."""
    line = frozenset(_content_stems(ask.text))
    if ask.source == BRIEF_SOURCE:
        if loose is not None:
            return None
        shared = line & statement.stem_set - _GENERIC_STEMS
        if len(shared) < MIN_BRIEF_WORDS or not shared & specific:
            return None
        return _Match(_clauses_with(ask, shared), shared)
    if loose is None:
        shared = line & statement.stem_set
        if len(shared) >= MIN_LINE_WORDS and len(shared) / len(line) >= MIN_LINE_WORD_SHARE and not shared <= _GENERIC_STEMS:
            return _Match(_clauses_with(ask, shared), shared)
    clauses: list[str] = []
    stems: set[str] = set()
    people = False
    for clause in ask.clauses:
        if loose is not None:
            shared = frozenset(_content_stems(clause)) & statement.stem_set - loose
            found = (shared, False) if shared else None
        else:
            found = _clause_match(clause, ask, statement, specific)
        if found is not None:
            clauses.append(clause)
            stems |= found[0]
            people = people or found[1]
    return _Match(tuple(clauses), frozenset(stems), people) if clauses else None


def is_narrative_section(section_id: str) -> bool:
    return section_id.endswith(NARRATIVE_SECTION_SUFFIX)


def takes_role_needs(section_id: str) -> bool:
    """True for a section whose omission check is graded against the fixed list."""
    return section_id in SECTION_NEED_LIMITS or section_id.endswith("_bullets") or is_narrative_section(section_id)


def judged_need_sections(section_ids: Sequence[str]) -> tuple[str, ...]:
    """The sections of ``section_ids`` whose judges grade an omission check against this list: the headline,
    the summary, the skills block, and every bullet section and role narrative that has a judge policy."""
    from apps_rg.runtime.section_judge_policy import get_section_judge_policy

    out = []
    for section_id in section_ids:
        if not takes_role_needs(section_id):
            continue
        try:
            policy = get_section_judge_policy(section_id)
        except KeyError:
            continue
        if policy.judge_required_for_proof:
            out.append(section_id)
    return tuple(sorted(set(out)))


def _skill_terms(row: Mapping[str, Any]) -> str:
    return str(row.get("skill_text") or row.get("skill_label") or "")


def _shown_by(section_id: str, statement: _Statement, match: _Match) -> list[str]:
    """Competencies only: the allocated skill terms that can show the need (a skills block states terms,
    not deeds). Empty when no allocated term of the statement names the matched work."""
    if section_id != "competencies":
        return []
    out = []
    for row in statement.rows:
        terms = _skill_terms(row)
        stems = frozenset(_content_stems(terms))
        named = (match.stems - _GENERIC_STEMS) & stems or len(match.stems & stems) >= 2
        if match.people:
            named = bool({"leadership", "organization", "team", "teams"} & set(_raw_words(terms)))
        if named:
            out.append(terms.split("|")[0].strip())
    return out


def _fail(message: str, constraint: str, **detail: Any) -> ResumeGraphAllocationError:
    return ResumeGraphAllocationError(
        message,
        receipt={
            "schema_version": "resume_graph_allocation_failure_v1",
            "unsatisfied_constraints": [constraint],
            **detail,
        },
    )


def _entry_ref(ask: _Ask, match: _Match) -> dict[str, Any]:
    return {
        "source": ask.source,
        "source_id": ask.source_id,
        "ask": ask.text,
        "answered_part": list(match.clauses),
    }


def _section_statements(assignments: Sequence[Mapping[str, Any]], sections: Sequence[str]) -> dict[str, list[_Statement]]:
    by_section: dict[str, dict[str, list[Mapping[str, Any]]]] = {}
    for row in assignments:
        if str(row.get("root_claim_text") or "").strip():
            by_section.setdefault(str(row.get("section_id") or ""), {}).setdefault(str(row.get("root_id") or ""), []).append(row)
    return {sid: [_Statement(root, rows) for root, rows in sorted(by_section.get(sid, {}).items())] for sid in sections}


def _specific_stems(statements: Mapping[str, Sequence[_Statement]]) -> frozenset[str]:
    """The words few allocated statements state."""
    documents = {st.root_id: st.stem_set for group in statements.values() for st in group}
    counts: dict[str, int] = {}
    for stems in documents.values():
        for stem in stems:
            counts[stem] = counts.get(stem, 0) + 1
    limit = max(1.0, SPECIFIC_WORD_MAX_SHARE * len(documents))
    return frozenset(s for s, n in counts.items() if n <= limit) - _GENERIC_STEMS


def _asks(jd_text: str, brief_source_facts: Sequence[Any]) -> list[_Ask]:
    """The posting's requirement lines in its own order, then the brief's source facts by number."""
    posting = [
        _Ask(POSTING_SOURCE, line.requirement_id, " ".join(line.text.split()))
        for line in extract_jd_requirement_lines(affirmed_job_text(jd_text)[0]).lines
    ]
    return [*posting, *(_Ask(BRIEF_SOURCE, str(f.fact_id), f.text) for f in coerce_brief_source_facts(brief_source_facts))]


def _need_entry(ask_ref: Mapping[str, Any], statement: _Statement, text: str, tier: str) -> dict[str, Any]:
    return {
        **ask_ref,
        "statement": mask_ibm_held_figures(text, source_id=statement.root_id),
        "root_id": statement.root_id,
        "claim_unit_ids": sorted(str(r.get("claim_unit_id") or "") for r in statement.rows),
        "match_tier": tier,
        "also_answers": [],
    }


def _own_work_need(statements: Sequence[_Statement], posting: Sequence[_Ask]) -> dict[str, Any] | None:
    """The one need of a role section whose work answers no ask: the role's own work that shares the most
    non-generic words with the posting; the allocation's own order breaks ties."""
    if not statements:
        return None
    wanted = frozenset(stem for ask in posting for stem in _content_stems(ask.text)) - _GENERIC_STEMS
    ordered = sorted(statements, key=lambda st: min(str(r.get("claim_unit_id") or "") for r in st.rows))
    statement = max(ordered, key=lambda st: len(wanted & st.stem_set))
    ref = {"source": OWN_WORK_SOURCE, "source_id": statement.root_id, "ask": "", "answered_part": []}
    return _need_entry(ref, statement, statement.texts[0], OWN_WORK_TIER)


def _own_skills_need(statements: Sequence[_Statement], posting: Sequence[_Ask]) -> dict[str, Any] | None:
    """The same need for a skills block, which states terms and not deeds: it asks for the work an allocated
    term names most fully (the share of the term's own words the work says too), and carries those terms. A
    credential shows no need here: it belongs to the certifications section, and the skills check refuses it."""
    from apps_rg.runtime.sections.competencies_certification_contract import is_credential_competency_term

    named: dict[str, tuple[float, list[str]]] = {}
    for st in statements:
        shares: dict[str, float] = {}
        for term in dict.fromkeys(_skill_terms(row).split("|")[0].strip() for row in st.rows):
            words = frozenset(_content_stems(term))
            if words and not is_credential_competency_term(term):
                shares[term] = len(words & st.stem_set) / len(words)
        named[st.root_id] = (max(shares.values(), default=0.0), [t for t, share in shares.items() if share == max(shares.values())])
    fullest = max((share for share, _terms in named.values()), default=0.0)
    own = _own_work_need([st for st in statements if named[st.root_id][0] == fullest > 0], posting)
    return {**own, "shown_by_terms": named[own["root_id"]][1]} if own else None


def add_narrative_role_needs(
    record: Mapping[str, Any],
    assignments: Sequence[Mapping[str, Any]],
    *,
    jd_text: str,
    brief_source_facts: Sequence[Any] = (),
) -> dict[str, Any]:
    """``record`` with the list of every judged role narrative of ``assignments`` added and resealed."""
    judged = judged_need_sections(sorted({str(r.get("section_id") or "") for r in assignments}))
    statements = _section_statements(assignments, judged)
    specific = _specific_stems(statements)
    asks = _asks(jd_text, brief_source_facts)
    out = {k: v for k, v in record.items() if k != "section_role_needs_digest"}
    needs = {sid: list(v) for sid, v in (record.get("sections") or {}).items() if not is_narrative_section(sid)}
    tiers = {sid: t for sid, t in (record.get("match_tier_by_section") or {}).items() if sid in needs}
    omissions = [dict(o) for o in record.get("needs_left_off_a_section") or () if o.get("section_id") in needs]
    answered: set[tuple[str, str]] = set()
    for section_id in (sid for sid in judged if is_narrative_section(sid)):
        listed: list[dict[str, Any]] = []
        matched = [(ask, [(st, m) for st in statements[section_id] if (m := _match(ask, st, specific))]) for ask in asks]
        # Whom the role led comes first: it is the narrative's to say. The posting's order decides the rest.
        matched.sort(key=lambda pair: not any(m.people for _st, m in pair[1]))
        for ask, options in matched:
            if not options:
                continue
            options.sort(key=lambda r: (-r[1].strength[0], -r[1].strength[1], r[0].root_id))
            answered.add((ask.source, ask.source_id))
            by_root = {e["root_id"]: e for e in listed}
            free = [(st, m) for st, m in options if st.root_id not in by_root]
            shared = [(st, m) for st, m in options if st.root_id in by_root]
            if free and len(listed) < NARRATIVE_NEED_LIMIT:
                statement, match = free[0]
                listed.append(_need_entry(_entry_ref(ask, match), statement, statement.stating(match.stems), CLAUSE_TIER))
            elif shared:
                by_root[shared[0][0].root_id]["also_answers"].append(_entry_ref(ask, shared[0][1]))
            else:
                omissions.append(
                    {
                        "source": ask.source,
                        "source_id": ask.source_id,
                        "ask": ask.text,
                        "section_id": section_id,
                        "answering_root_ids": [st.root_id for st, _m in options],
                        "reason": "section_list_is_full",
                    }
                )
        tiers[section_id] = CLAUSE_TIER if listed else OWN_WORK_TIER
        if not listed:
            own = _own_work_need(statements[section_id], [a for a in asks if a.source == POSTING_SOURCE])
            if own is None:
                raise _fail("a judged narrative has no allocated work", "section_role_needs_nonempty", empty_sections=[section_id])
            listed = [own]
        for number, entry in enumerate(listed, start=1):
            entry["need_id"] = f"{section_id}#need{number}"
        needs[section_id] = listed
    out.update(
        sections=needs,
        match_tier_by_section=tiers,
        needs_left_off_a_section=omissions,
        posting_asks_no_section_evidence_answers=[
            dict(a)
            for a in record.get("posting_asks_no_section_evidence_answers") or ()
            if (POSTING_SOURCE, a["source_id"]) not in answered
        ],
    )
    out["section_role_needs_digest"] = stable_digest(out)
    return out


def build_section_role_needs(
    assignments: Sequence[Mapping[str, Any]], *, jd_text: str, brief_source_facts: Sequence[Any] = ()
) -> dict[str, Any]:
    """The needs lists of every judged section but the narratives (``add_narrative_role_needs`` adds those),
    with the record of every posting ask left off one."""
    from apps_rg.runtime.judges.judge_evidence_statements import section_redactor

    judged = judged_need_sections(sorted({str(r.get("section_id") or "") for r in assignments}))
    sections = tuple(sid for sid in judged if not is_narrative_section(sid))
    statements = _section_statements(assignments, sections)
    specific = _specific_stems(statements)
    asks = _asks(jd_text, brief_source_facts)
    posting = [ask for ask in asks if ask.source == POSTING_SOURCE]

    def _matches(section_id: str, *, loose: frozenset[str] | None = None) -> dict[int, list[tuple[_Statement, _Match]]]:
        found: dict[int, list[tuple[_Statement, _Match]]] = {}
        for index, ask in enumerate(asks):
            rows = []
            for statement in statements[section_id]:
                match = _match(ask, statement, specific, loose=loose)
                if match and (section_id != "competencies" or _shown_by(section_id, statement, match)):
                    rows.append((statement, match))
            if rows:
                found[index] = sorted(rows, key=lambda r: (-r[1].strength[0], -r[1].strength[1], r[0].root_id))
        return found

    def _closest(found: dict[int, list[tuple[_Statement, _Match]]]) -> dict[int, list[tuple[_Statement, _Match]]]:
        """The one ask whose clause shares the most words with a statement; the posting's order breaks ties."""
        if not found:
            return {}
        index = min(found, key=lambda i: (-len(found[i][0][1].stems), i))
        return {index: found[index]}

    needs: dict[str, list[dict[str, Any]]] = {}
    answered: dict[str, dict[int, list[tuple[_Statement, _Match]]]] = {}
    tiers: dict[str, str] = {}
    for section_id in sections:
        found, tiers[section_id] = _matches(section_id), CLAUSE_TIER
        answered[section_id] = found
        cap = min(SECTION_NEED_LIMITS.get(section_id, len(statements[section_id])), len(statements[section_id]))
        if not found:
            closest = _closest(_matches(section_id, loose=_GENERIC_STEMS)) or _closest(_matches(section_id, loose=frozenset()))
            found, tiers[section_id] = closest, CLOSEST_TIER
        # A section whose writer may state only its allocated figures sees the list without any figure.
        redact = section_redactor(section_id)
        listed: list[dict[str, Any]] = []
        used: set[str] = set()
        for index, options in sorted(found.items()):
            pick = next(((st, m) for st, m in options if st.root_id not in used), None)
            if pick is None or len(listed) >= cap:
                continue
            statement, match = pick
            used.add(statement.root_id)
            text = statement.stating(match.stems)
            listed.append(
                {
                    **_entry_ref(asks[index], match),
                    "statement": mask_ibm_held_figures(
                        redact(statement.root_id, text) if redact else text, source_id=statement.root_id
                    ),
                    "root_id": statement.root_id,
                    "claim_unit_ids": sorted(str(r.get("claim_unit_id") or "") for r in statement.rows),
                    **({"shown_by_terms": _shown_by(section_id, statement, match)} if section_id == "competencies" else {}),
                    "match_tier": tiers[section_id],
                    "also_answers": [],
                }
            )
        if not listed and posting and (section_id.endswith("_bullets") or section_id == "competencies"):
            own = _own_skills_need(statements[section_id], posting) if section_id == "competencies" else _own_work_need(statements[section_id], posting)
            listed, tiers[section_id] = [own] if own else [], OWN_WORK_TIER
        needs[section_id] = listed

    on_list = {e["source_id"] for listed in needs.values() for e in listed if e["source"] == POSTING_SOURCE}
    # A posting ask no list leads with joins the need whose statement also answers it, in the first
    # section (bullets first: they state the deed) that lists that statement.
    for index, ask in enumerate(posting):
        if ask.source_id in on_list:
            continue
        for section_id in sorted(sections, key=lambda s: (not s.endswith("_bullets"), s)):
            home = next(
                (
                    (entry, match)
                    for statement, match in answered[section_id].get(index, ())
                    for entry in needs[section_id]
                    if entry["root_id"] == statement.root_id
                ),
                None,
            )
            if home is not None:
                home[0]["also_answers"].append(_entry_ref(ask, home[1]))
                on_list.add(ask.source_id)
                break

    # A brief fact answered by work a section already lists for a posting ask stays visible beside it.
    for index, ask in enumerate(asks):
        if ask.source != BRIEF_SOURCE:
            continue
        for section_id in sections:
            if any(e["source_id"] == ask.source_id and e["source"] == BRIEF_SOURCE for e in needs[section_id]):
                continue
            by_root = {st.root_id: m for st, m in answered[section_id].get(index, ())}
            home = next((e for e in needs[section_id] if e["root_id"] in by_root), None)
            if home is not None:
                home["also_answers"].append(_entry_ref(ask, by_root[home["root_id"]]))

    omissions: list[dict[str, Any]] = []
    for index, ask in enumerate(asks):
        backed = [sid for sid in sections if index in answered[sid]]
        for section_id in backed:
            carried = {(e["source"], e["source_id"]) for n in needs[section_id] for e in (n, *n["also_answers"])}
            if (ask.source, ask.source_id) in carried:
                continue
            listed_roots = {n["root_id"] for n in needs[section_id]}
            options = [st.root_id for st, _m in answered[section_id][index]]
            omissions.append(
                {
                    "source": ask.source,
                    "source_id": ask.source_id,
                    "ask": ask.text,
                    "section_id": section_id,
                    "answering_root_ids": options,
                    "reason": (
                        "answering_statement_already_lists_an_earlier_need"
                        if set(options) <= listed_roots
                        else "section_list_is_full"
                    ),
                }
            )
    unlisted = [
        {"source_id": a.source_id, "ask": a.text}
        for i, a in enumerate(posting)
        if a.source_id not in on_list and any(i in answered[s] for s in sections)
    ]
    if unlisted:
        raise _fail("a posting need with evidence is on no section's list", "section_role_needs_posting_coverage", unlisted=unlisted)
    empty = [sid for sid in sections if not needs[sid]]
    if empty and posting:
        raise _fail("a judged section has no role need its evidence answers", "section_role_needs_nonempty", empty_sections=empty)
    for section_id, listed in needs.items():
        for number, entry in enumerate(listed, start=1):
            entry["need_id"] = f"{section_id}#need{number}"
    out = {
        "schema_version": SECTION_ROLE_NEEDS_SCHEMA,
        "sections": needs,
        "match_tier_by_section": tiers,
        "needs_left_off_a_section": omissions,
        "posting_asks_no_section_evidence_answers": [
            {"source_id": a.source_id, "ask": a.text}
            for i, a in enumerate(posting)
            if not any(i in answered[s] for s in sections)
        ],
    }
    out["section_role_needs_digest"] = stable_digest(out)
    return out


def needs_not_shown(units: Sequence[str], needs: Sequence[Mapping[str, Any]]) -> list[int]:
    """The numbers (from 1) of the needs no single unit words: for each part named, some unit must hold the
    share of its content words that ``MIN_CLAUSE_WORD_SHARE`` asks of a statement. Another wording can still
    show a need, so this is a reason to ask the writer to look again, never a reason to refuse a draft."""
    unit_stems = [frozenset(_content_stems(unit)) for unit in units]
    missing = []
    for number, need in enumerate(needs, start=1):
        parts = [stems for part in need.get("answered_part") or () if (stems := frozenset(_content_stems(part)))]
        shown = any(len(part & held) / len(part) >= MIN_CLAUSE_WORD_SHARE for part in parts for held in unit_stems)
        if parts and not shown:
            missing.append(number)
    return missing


def role_needs_for_section(plan: Mapping[str, Any], section_id: str) -> list[dict[str, Any]]:
    """One section's list from a sealed plan ([] when the plan holds none for it)."""
    record = plan.get(SECTION_ROLE_NEEDS_KEY)
    sections = record.get("sections") if isinstance(record, Mapping) else None
    return [dict(e) for e in (sections or {}).get(section_id) or ()]


__all__ = [
    "BRIEF_SOURCE",
    "CLAUSE_TIER",
    "CLOSEST_TIER",
    "NARRATIVE_NEED_LIMIT",
    "OWN_WORK_SOURCE",
    "OWN_WORK_TIER",
    "POSTING_SOURCE",
    "SECTION_NEED_LIMITS",
    "SECTION_ROLE_NEEDS_KEY",
    "SECTION_ROLE_NEEDS_SCHEMA",
    "add_narrative_role_needs",
    "build_section_role_needs",
    "is_narrative_section",
    "judged_need_sections",
    "needs_not_shown",
    "role_needs_for_section",
    "takes_role_needs",
]
