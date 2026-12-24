"""The verified statements a section's judges read, as one view the section's writer is given too.

A GRADE_ONLY judge reads its packet's ``allowed_fact_packet`` (with the episode evidence
``attach_episode_evidence`` adds) as the whole proof boundary. When the writer is shown less, the
judges grade omissions and "unsupported" joins the writer could not have avoided: run 46 refused six
sections whose writers lacked most of what their judges read (truncated chunks, scope signals,
operating context, full claim chunks of the allocated facts).

``judge_evidence_statements`` reads a packet the way the judge sees it: every text value except ids,
digests, matching aids and notes addressed to the judge, split into source sentences, de-duplicated,
and with any sentence that a longer one already contains dropped (a raw chunk repeats its claim).
``render_judge_evidence_block`` gives those statements to the writer word for word, grouped by the
fact that states them, so a result stays next to the statement that states it.
``statements_missing_from`` is the parity measure: the judge-visible statements a writer prompt lacks.

A held IBM figure is masked in every row of IBM work before either reads it
(``ibm_held_source_mask``). A ``redact`` hook masks the other figures a section may not state in the
writer's view and in the parity measure alike; the judge packet itself is never changed here.
"""
from __future__ import annotations

import html
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures

JUDGE_EVIDENCE_BLOCK_MARKER = "JUDGE_VISIBLE_EVIDENCE"
JUDGE_EVIDENCE_BLOCK_END = "END_JUDGE_VISIBLE_EVIDENCE"
# A statement shorter than this many words (a title, a date, a lone tag) is not a claim the judges
# grade an omission or a join on; it is left out of the view and of the parity measure.
MIN_STATEMENT_WORDS = 4

# Keys whose values are ids, digests, matching aids or notes to the judge, never verified wording.
_SKIPPED_KEYS: frozenset[str] = frozenset(
    {
        "allowed_fact_ids",
        "allowed_graph_evidence_ids",
        "graph_skill_node_ids",
        "linked_identity_fact_ids",
        "linked_source_fact_ids",
        "source_fact_ids",
        "metric_outcome_ids",
        "selected_metric_ids",
        "technologies",
        "fact_anchor",
        "allocation_claim_unit_ids",
        "allocation_plan_digest",
        "bullet_sibling_owned_figures",
        "surface_tokens",
        "bundle_bindings",
        "section_eligibility",
        "proof_pool_ref",
        "proof_pool_digest",
        "approval_status",
        "display_substrate_authority",
        "kind",
        "note",
    }
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9(\[\"'“$])")
_NON_WORD_RE = re.compile(r"[^a-z0-9%$+]+")

Redactor = Callable[[str, str], str]


@dataclass(frozen=True)
class EvidenceStatement:
    """One source sentence of the judge packet: the fact that states it, the field, the words."""

    fact_id: str
    field: str
    text: str
    key: str


def statement_key(text: str) -> str:
    """Case, punctuation, markup-escape and spacing-insensitive form used for containment."""
    return _NON_WORD_RE.sub(" ", html.unescape(str(text or "")).lower()).strip()


def _skipped(key: str) -> bool:
    return key in _SKIPPED_KEYS or key.endswith("_id") or key.endswith("_ids") or key.endswith("_digest")


def _texts(value: Any, field: str) -> Iterator[tuple[str, str]]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            name = str(key)
            if not _skipped(name):
                yield from _texts(item, name)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item, field)
    elif isinstance(value, str) and value.strip():
        yield field, value


def _rows(packet: Any) -> Iterator[tuple[str, Any]]:
    """(fact id, row) pairs: list rows, a ``facts`` list, and any other top-level entry by its key."""
    if isinstance(packet, Mapping):
        for key, value in packet.items():
            name = str(key)
            if name == "facts" and isinstance(value, (list, tuple)):
                yield from _rows(list(value))
            elif not _skipped(name):
                yield name, value
    elif isinstance(packet, (list, tuple)):
        for index, row in enumerate(packet):
            if isinstance(row, Mapping):
                yield str(row.get("fact_id") or f"row_{index:02d}"), row


def judge_evidence_statements(allowed_fact_packet: Any, *, redact: Redactor | None = None) -> tuple[EvidenceStatement, ...]:
    """Every distinct source sentence a judge reads in ``allowed_fact_packet``, in packet order."""
    found: list[EvidenceStatement] = []
    seen: set[str] = set()
    for fact_id, row in _rows(allowed_fact_packet):
        for field, text in _texts(row, fact_id):
            shown = redact(fact_id, text) if redact else text
            for sentence in _SENTENCE_SPLIT_RE.split(re.sub(r"\s+", " ", shown).strip()):
                key = statement_key(sentence)
                if len(key.split()) < MIN_STATEMENT_WORDS or key in seen:
                    continue
                seen.add(key)
                found.append(EvidenceStatement(fact_id, field, sentence.strip(), key))
    return tuple(s for s in found if not any(s.key != o.key and s.key in o.key for o in found))


def statements_missing_from(prompt_text: str, statements: tuple[EvidenceStatement, ...]) -> tuple[EvidenceStatement, ...]:
    """The judge-visible statements whose words the writer prompt does not contain."""
    prompt_key = f" {statement_key(prompt_text)} "
    return tuple(s for s in statements if f" {s.key} " not in prompt_key)


_CREDITED_TO_ALL = "stays credited to all of them, never to the last one alone ('A, B and C, together cutting X', not"
# A bullet names only the parts its point needs, so it may tell the credited work as a whole instead of listing it.
_BULLET_CREDITS_THE_WHOLE = (
    "stays credited to that work as a whole, never to one piece of it alone ('A, B and C, together cutting X', or the "
    "whole in one plain phrase, not"
)
_JOIN_OTHER_WORK = "join work from another statement only with 'and' in its own clause, never with"
# A bullet holds one piece of work: told to join other work with 'and', a rewrite put two projects in one bullet.
_BULLET_LEAVES_OTHER_WORK_OUT = (
    "leave work only another statement tells out of the bullet (ONE PIECE OF WORK, ONE POINT PER BULLET), and never tie it on with"
)
RESULT_BINDING_RULE = (
    "RESULT BINDING: a result, figure or outcome belongs to the statement that states it. Write an action "
    "as producing, enabling or driving a result only when one statement below states both; when they come "
    "from different statements, give them as separate facts and never as cause and effect, and never add a "
    "result, purpose or effect that no statement states. A figure keeps the work its own statement credits "
    f"with it: name that work beside the figure, and {_JOIN_OTHER_WORK} a linking word that makes it the cause ('which', 'enabling', 'establishing', "
    "'driving', 'by'). A result a statement credits to several pieces of work together "
    f"{_CREDITED_TO_ALL} 'A, B and C that cut X'). Each statement below carries an id (fact_id#n); a sentence or bullet that states a "
    "figure names, in its result_statement_id field when its output has one, the one statement that figure "
    "comes from."
)
BULLET_RESULT_BINDING_RULE = RESULT_BINDING_RULE.replace(_JOIN_OTHER_WORK, _BULLET_LEAVES_OTHER_WORK_OUT).replace(
    "give them as separate facts and never as cause and effect", "never give them as cause and effect"
).replace(_CREDITED_TO_ALL, _BULLET_CREDITS_THE_WHOLE)
ROLE_ASK_COVERAGE_RULE = (
    "ROLE ASK COVERAGE: before choosing what to say, read the job description and brief for what this role "
    "must do and how its work is run (for example who approves work, how it is checked, and what is "
    "escalated to a person). When a statement below answers one of those asks, state it before any "
    "statement that answers none: the reviewers grade an answered ask the section leaves out as an "
    "omission. Never stretch a statement to answer an ask it does not state."
)


def statement_ids(statements: tuple[EvidenceStatement, ...]) -> dict[str, EvidenceStatement]:
    """``fact_id#n`` (n counts that fact's statements from 1, in view order) -> statement."""
    counts: dict[str, int] = {}
    ids: dict[str, EvidenceStatement] = {}
    for statement in statements:
        counts[statement.fact_id] = counts.get(statement.fact_id, 0) + 1
        ids[f"{statement.fact_id}#{counts[statement.fact_id]}"] = statement
    return ids


# Packet fields that name a capability rather than state work: skill names ("skill_*" keys) and the
# bundle's scope signals, domain and theme. The judges read them as names, never as delivered work.
CAPABILITY_LABEL_MARK = "(capability label)"
CAPABILITY_LABEL_RULE = (
    f"CAPABILITY LABELS: a statement marked {CAPABILITY_LABEL_MARK} names a capability the fact's skills "
    "cover; it proves no delivered work or result. A label may name a capability (a Skills term, a headline "
    "pillar); a sentence or bullet that says the work was built, run or delivered, or what it achieved, rests "
    "on an unmarked statement of the same fact that states it."
)


# The judges read some facts a section was not allocated (background for its role). A writer that cannot tell
# them apart cites one, and the citation is refused after the call is spent.
NOT_CITABLE_MARK = "(background only: this section may not cite this fact or name its statements as a statement_id)"


def is_capability_label(statement: EvidenceStatement) -> bool:
    """True for a statement from a field that names a capability rather than states work."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import CAPABILITY_LABEL_FIELDS

    return statement.field.startswith("skill_") or statement.field in CAPABILITY_LABEL_FIELDS


def render_judge_evidence_block(
    statements: tuple[EvidenceStatement, ...],
    *,
    role_needs_block: str = "",
    citable_fact_ids: Collection[str] | None = None,
    bullet_lane: bool = False,
) -> str:
    """The writer's copy of the judge-visible statements, grouped by the fact that states them, each
    with its ``fact_id#n`` id. ``role_needs_block`` (the section's fixed list, when it has one) takes the
    place of the open role-ask rule: the reviewers grade omissions against that list. With ``citable_fact_ids``
    every other fact is marked as background the section may not cite. The writing rules come before the block marker: they are instructions,
    the block itself is source data."""
    if not statements:
        return ""
    lines = [
        BULLET_RESULT_BINDING_RULE if bullet_lane else RESULT_BINDING_RULE,
        role_needs_block or ROLE_ASK_COVERAGE_RULE,
        *([CAPABILITY_LABEL_RULE] if any(is_capability_label(st) for st in statements) else []),
        f"{JUDGE_EVIDENCE_BLOCK_MARKER} (the reviewers grade this section against exactly these verified "
        "statements and nothing else; choose what to say from them, in the order the target role needs it):",
        *_statement_lines(statements, citable_fact_ids),
        JUDGE_EVIDENCE_BLOCK_END,
    ]
    return "\n".join(lines)


def _statement_lines(statements: tuple[EvidenceStatement, ...], citable_fact_ids: Collection[str] | None = None) -> list[str]:
    """The statements as printed lines, each with its id, under the fact that states them."""
    ids = {id(st): sid for sid, st in statement_ids(statements).items()}
    lines: list[str] = []
    current = None
    for statement in statements:
        if statement.fact_id != current:
            current = statement.fact_id
            background = citable_fact_ids is not None and current not in citable_fact_ids
            lines.append(f"[{current}]" + (f" {NOT_CITABLE_MARK}" if background else ""))
        mark = f" {CAPABILITY_LABEL_MARK}" if is_capability_label(statement) else ""
        lines.append(f"  - {ids[id(statement)]}: {statement.text}{mark}")
    return lines


# Where a lane hands the pool selector the fact packet its judges will read.
SELECTOR_EVIDENCE_PACKET_KEY = "judge_fact_packet"


def selector_evidence_block(allowed_fact_packet: Any) -> str:
    """The section judges' statements for the pool selector, from the judges' own packet and masks.

    From its first version the selector was told to require verified evidence and shown only candidate texts and
    fact ids. One model scored about 0.9 and wrote "grounded in ..." for facts it never saw; the next refused
    every candidate with 0. Neither score chose anything.
    """
    from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence

    statements = judge_evidence_statements(attach_episode_evidence(allowed_fact_packet))
    if not statements:
        return ""
    return "\n".join(
        [
            *([CAPABILITY_LABEL_RULE] if any(is_capability_label(st) for st in statements) else []),
            f"{JUDGE_EVIDENCE_BLOCK_MARKER} (the only proof for the candidates below: the ids a candidate "
            "carries name the groups it is written from):",
            *_statement_lines(statements),
            JUDGE_EVIDENCE_BLOCK_END,
        ]
    )


def without_judge_evidence_blocks(text: str) -> str:
    """``text`` with each rendered evidence block removed: the block is source data, so a check of
    what a prompt *teaches* must not read a statement's words as an instruction."""
    pattern = re.compile(
        re.escape(JUDGE_EVIDENCE_BLOCK_MARKER) + r" \(the reviewers.*?^" + re.escape(JUDGE_EVIDENCE_BLOCK_END) + r"$",
        re.S | re.M,
    )
    return pattern.sub("", str(text or ""))


FIGURE_NOT_ALLOCATED_PLACEHOLDER = "[figure not stated in this section]"
_FIGURE_RE = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\+?(?:\s?(?:%|percent\b|[MBK]\b|x\b))?")
_YEAR_RE = re.compile(r"(?:19|20)\d\d")


def allocated_figures(selected_fact_plan: Mapping[str, Any] | None) -> frozenset[str]:
    """The figures a section's plan allocates (its slots' metric text), normalized as the overlap
    engine counts them."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_proof_figures

    facts = (selected_fact_plan or {}).get("facts") if isinstance(selected_fact_plan, Mapping) else None
    found: set[str] = set()
    for fact in facts or ():
        if isinstance(fact, Mapping):
            for key in ("metric_raw", "metric_text", "metric"):
                found.update(bullet_proof_figures(str(fact.get(key) or "")))
    return frozenset(found)


def mask_unallocated_figures(text: str, allowed: frozenset[str]) -> str:
    """``text`` with every figure the section was not allocated replaced by a placeholder."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_proof_figures

    def _swap(match: re.Match[str]) -> str:
        token = match.group(0)
        if _YEAR_RE.fullmatch(token.strip()):
            return token
        figures = bullet_proof_figures(token)
        return token if not figures or set(figures) <= allowed else FIGURE_NOT_ALLOCATED_PLACEHOLDER

    return _FIGURE_RE.sub(_swap, str(text or ""))


# The fields of a fact row the summary judges are told are authorized proof (GRADE_ONLY_INSTRUCTION:
# "the union of claim_text and display_override_text"). A figure that sits only in the raw notes, or only
# in the metric the plan allocated, was accepted by one judge and refused by the other on the same draft.
_FIGURE_AUTHORITY_FIELDS: tuple[str, ...] = ("claim_text", "display_override_text")


def authorized_figures_by_fact(rows: Any) -> dict[str, frozenset[str]]:
    """fact id -> the figures its own claim or display override states."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_proof_figures

    found: dict[str, frozenset[str]] = {}
    for fact_id, row in _rows(rows):
        if isinstance(row, Mapping):
            texts = [text for key in _FIGURE_AUTHORITY_FIELDS for _, text in _texts(row.get(key), key)]
            found[fact_id] = found.get(fact_id, frozenset()) | set(bullet_proof_figures(" ; ".join(texts)))
    return found


def rows_with_authorized_figures(
    rows: Iterable[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """The summary writer's compact fact rows without a metric whose figure the fact's claim or display
    override does not state. A row that loses a metric also stops offering metric ids (they spell figures)."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_proof_figures
    from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges

    facts = [dict(f) for f in ((selected_fact_plan or {}).get("facts") or ()) if isinstance(f, Mapping)]
    by_fact = authorized_figures_by_fact(enrich_allowed_fact_packet_for_judges(facts))
    out: list[dict[str, Any]] = []
    for row in rows:
        fact_id, metrics = str(row.get("fact_id") or ""), list(row.get("verified_metrics") or ())
        allowed = by_fact.get(fact_id)
        kept = metrics if allowed is None else [m for m in metrics if set(bullet_proof_figures(str(m))) <= allowed]
        out.append(dict(row) if len(kept) == len(metrics) else {**row, "verified_metrics": kept, "citable_ids": [fact_id]})
    return mask_ibm_held_figures(out)


def section_redactor(section_id: str, selected_fact_plan: Mapping[str, Any] | None = None) -> Redactor | None:
    """The figure mask a section's writer view uses. The IBM bullets writer may state only the figures
    its slots were allocated and never a held figure (its evidence pack always hid them), so both are
    masked in its view of the judge rows. The executive summary writer is shown a figure only where the
    fact's claim or display override states it, the text its judges are told is authorized. Other sections are shown the rows unmasked."""
    if section_id == "executive_summary":
        from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges

        rows = [dict(f) for f in ((selected_fact_plan or {}).get("facts") or ()) if isinstance(f, Mapping)]
        by_fact = authorized_figures_by_fact(enrich_allowed_fact_packet_for_judges(rows))
        return lambda fact_id, text: mask_unallocated_figures(text, by_fact.get(fact_id, frozenset()))
    if section_id != "ibm_bullets":
        return None
    from apps_rg.runtime.contracts.metric_lexical_primitives import redact_ibm_held_figures

    allowed = allocated_figures(selected_fact_plan)
    return lambda fact_id, text: mask_unallocated_figures(redact_ibm_held_figures(text, slot_id=fact_id), allowed)


def judge_evidence_block(
    allowed_fact_packet: Any,
    *,
    redact: Redactor | None = None,
    role_needs_block: str = "",
    citable_fact_ids: Collection[str] | None = None,
    bullet_lane: bool = False,
) -> str:
    """The writer block for a packet exactly as the judge will read it (episode evidence attached)."""
    from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence

    return render_judge_evidence_block(
        judge_evidence_statements(attach_episode_evidence(allowed_fact_packet), redact=redact),
        role_needs_block=role_needs_block,
        citable_fact_ids=citable_fact_ids,
        bullet_lane=bullet_lane,
    )


__all__ = [
    "JUDGE_EVIDENCE_BLOCK_MARKER",
    "MIN_STATEMENT_WORDS",
    "NOT_CITABLE_MARK",
    "EvidenceStatement",
    "Redactor",
    "SELECTOR_EVIDENCE_PACKET_KEY",
    "judge_evidence_block",
    "selector_evidence_block",
    "judge_evidence_statements",
    "render_judge_evidence_block",
    "FIGURE_NOT_ALLOCATED_PLACEHOLDER",
    "allocated_figures",
    "authorized_figures_by_fact",
    "rows_with_authorized_figures",
    "mask_unallocated_figures",
    "section_redactor",
    "without_judge_evidence_blocks",
    "JUDGE_EVIDENCE_BLOCK_END",
    "statement_key",
    "statements_missing_from",
    "CAPABILITY_LABEL_RULE",
    "BULLET_RESULT_BINDING_RULE",
    "RESULT_BINDING_RULE",
    "is_capability_label",
    "ROLE_ASK_COVERAGE_RULE",
    "statement_ids",
]
