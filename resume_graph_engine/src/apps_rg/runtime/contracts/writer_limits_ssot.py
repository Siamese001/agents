"""Writer limits: each numeric limit a writer prompt states, read from the constant its check enforces.

The numeric sibling of ``prompt_validator_vocab_ssot`` (INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY). A
check owns its limit: the overlap engine reads ``resume_graph_engine/config/quality/overlap_policy.yaml``
(``quality.overlap_engine.load_default_overlap_policy``), and the bullet quality floor owns its
character and gerund caps (``validators/bullet_quality_floor_x2.py``). Every prompt that states one
of those limits renders it through a function here, so the writer is told the number the check
applies. The cosine ceilings are read through the engine's own per-pair accessor
(``quality.overlap_engine.pair_similarity_limits``), the one the engine's pairwise loop uses. The model-free preflight's writer contract (``model_free_preflight/writer_contract.py``)
reads both sides from saved runs and fails when they differ.

Saved runs showed what drift costs: the narrative-to-bullet gate failed at 0.34 while the prompts
said 0.35, 0.38 or 0.30, and the Unify narrative and every bullet lane were told no cosine, figure or
signature-term limit at all; each draft that crossed a limit it was never told spent a retry.
"""

from __future__ import annotations

from typing import Any


def overlap_limits() -> Any:
    """The overlap policy the overlap checks enforce (read fresh: it is a small YAML file)."""
    from apps_rg.runtime.quality.overlap_engine import load_default_overlap_policy

    return load_default_overlap_policy()


def limit_text(value: float | int) -> str:
    """A limit as the prompt writes it: ``0.34``, ``320``, ``1``."""
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"


# --------------------------------------------------------------------------- approved-fact copying
#: A Unify bullet that shares this many consecutive words with its slot's approved fact text fails
#: ``x2_unify_no_archive_claim_verbatim`` (validators/unify_x2/gate_evals.py).
UNIFY_FACT_COPY_FAILS_AT_WORDS = 8


def unify_fact_copy_rule() -> str:
    """The copied-run limit of that gate, as the Unify bullet writer is told it."""
    return (
        f"FACT COPY LIMIT: no bullet_text may share {UNIFY_FACT_COPY_FAILS_AT_WORDS} or more words in a row with its "
        "slot's own approved fact text (the statement of the slot's work, wherever this prompt shows it); figures "
        "count as words. Keep every figure and name exactly and change the words around them, even where the fact "
        "is already in plain words."
    )


def unify_fact_copy_slot_rule(fact_text: str) -> str:
    """The run of a slot's fact that a writer keeps because it holds the figure ("" when no figure sits in one).

    Told the limit alone, two live drafts of bul_unify_005 still kept "scaled the engineering organization from
    8 to 28": the figures must stay, so the slot names the words around them that must not.
    """
    words = str(fact_text or "").rstrip(" .").split()
    last = max((i for i, word in enumerate(words) if any(ch.isdigit() for ch in word)), default=-1)
    start = last - UNIFY_FACT_COPY_FAILS_AT_WORDS + 1
    if start < 0:
        return ""
    run = " ".join(words[start : last + 1]).strip(",;")
    return (
        f"FACT COPY LIMIT for this slot: its fact says '{run}', which is already {UNIFY_FACT_COPY_FAILS_AT_WORDS} words. "
        "If this bullet states that, keep the figures and use another verb and another name for what was counted."
    )


# --------------------------------------------------------------------------- overlap limits
def _pair_idf_cosine_max(pair_kind: str) -> float:
    """The IDF cosine ceiling the overlap engine's pairwise loop applies to ``pair_kind`` (its own accessor)."""
    from apps_rg.runtime.quality.overlap_engine import pair_similarity_limits

    return pair_similarity_limits(overlap_limits(), pair_kind)[0]


def narrative_bullet_cosine_max() -> float:
    from apps_rg.runtime.quality.overlap_engine import PAIR_NARRATIVE_TO_BULLET

    return _pair_idf_cosine_max(PAIR_NARRATIVE_TO_BULLET)


def within_section_cosine_max() -> float:
    from apps_rg.runtime.quality.overlap_engine import PAIR_WITHIN_SECTION

    return _pair_idf_cosine_max(PAIR_WITHIN_SECTION)


def cross_section_cosine_max() -> float:
    from apps_rg.runtime.quality.overlap_engine import PAIR_CROSS_SECTION

    return _pair_idf_cosine_max(PAIR_CROSS_SECTION)


def signature_term_max_per_resume() -> int:
    return int(overlap_limits().max_signature_term_occurrences_per_resume)


def figure_max_per_resume() -> int:
    return int(overlap_limits().max_number_unit_occurrences_per_resume)


def narrative_bullet_cosine_rule() -> str:
    """What a role narrative is told about its overlap with its companion bullets (one sentence)."""
    return (
        "Keep the content cosine similarity between the narrative and every companion bullet "
        f"<= {limit_text(narrative_bullet_cosine_max())} (the overlap check fails above it), and repeat none of "
        "the companion bullets' figures or rare named terms (the check allows each figure in at most "
        f"{limit_text(figure_max_per_resume())} unit and each signature term in at most "
        f"{limit_text(signature_term_max_per_resume())} unit of the resume)."
    )


def bullet_overlap_rule() -> str:
    """What a bullet writer is told about overlap between the bullets of its section."""
    return (
        "OVERLAP LIMITS: keep the within-section content cosine between any two bullets of this section "
        f"<= {limit_text(within_section_cosine_max())}; use each signature term (a rare named product, "
        "standard, regulation, client or system) in at most "
        f"{limit_text(signature_term_max_per_resume())} unit of the resume, and state each figure in at most "
        f"{limit_text(figure_max_per_resume())} bullet (a second bullet that repeats a named term or a figure "
        "fails the overlap check)."
    )


# --------------------------------------------------------------------------- narrative length
def narrative_word_band() -> tuple[int, int]:
    from apps_rg.runtime.sections.section_product_shape_ssot import (
        NARRATIVE_PREFERRED_WORD_MAX,
        NARRATIVE_PREFERRED_WORD_MIN,
    )

    return int(NARRATIVE_PREFERRED_WORD_MIN), int(NARRATIVE_PREFERRED_WORD_MAX)


def narrative_length_rule(*, min_words: int | None = None) -> str:
    """The one narrative length every role-narrative prompt states: the preferred band and the gate's caps.

    ``min_words`` is the gate's floor for lanes whose gate has one (the role-episode narratives).
    """
    from apps_rg.runtime.sections.section_product_shape_ssot import NARRATIVE_MAX_CHARS, NARRATIVE_MAX_WORDS

    low, high = narrative_word_band()
    floor = f"at least {limit_text(min_words)} words, " if min_words else ""
    return (
        f"{low} to {high} words preferred ({floor}hard max {limit_text(NARRATIVE_MAX_WORDS)} words and "
        f"{limit_text(NARRATIVE_MAX_CHARS)} characters)"
    )


# A role narrative may hold at most this many commas; the IBM and Unify gates (x2_no_five_bullet_roll_up_tone,
# x2_no_six_bullet_summary) read it.
ROLE_NARRATIVE_MAX_COMMAS = 4


def role_narrative_comma_rule() -> str:
    """The comma cap the role narrative gates check, as every IBM and Unify narrative prompt states it."""
    return (
        f"at most {ROLE_NARRATIVE_MAX_COMMAS} commas in the whole sentence, counting those inside a list of places or a "
        "team's qualifiers: when a team's qualifiers already use commas, join the remaining clauses with 'and' or tell "
        "one capability fewer"
    )


# --------------------------------------------------------------------------- executive summary
def _exec_invariants() -> Any:
    from apps_rg.runtime.sections.executive_summary_v2 import x2_invariants

    return x2_invariants


def exec_summary_length_rule() -> str:
    """The summary's length limits as its X2 shape gates apply them."""
    inv = _exec_invariants()
    return (
        f"{limit_text(inv.MIN_SENTENCES)} to {limit_text(inv.MAX_SENTENCES)} sentences ({limit_text(inv.MIN_CHARS)} to "
        f"{limit_text(inv.MAX_CHARS)} characters and at most {limit_text(inv.MAX_WORDS)} words in total, max "
        f"{limit_text(inv.MAX_CHARS_PER_SENTENCE)} characters and {limit_text(inv.MAX_WORDS_PER_SENTENCE)} words per sentence)"
    )


def exec_summary_cadence_rule() -> str:
    """The cadence the summary's x2_v2_cadence_and_opener_variety gate checks."""
    inv = _exec_invariants()
    return (
        f"Vary sentence cadence (>= {limit_text(inv.MIN_WORD_SPREAD)}-word spread between longest and shortest sentence; "
        f"distinct first words; at most {limit_text(inv.MAX_PARTICIPLE_TAILS)} \", <verb>ing...\" clauses across the "
        "entire paragraph)."
    )


def exec_summary_roll_call_rule() -> str:
    """The prior employers the summary's roll-call check looks for, as the writer is told them."""
    names = ", ".join(f'"at {name}"' for name in _exec_invariants().ROLL_CALL_EMPLOYERS)
    return (
        "INTEGRATED CROSS-CAREER NARRATIVE (NO EMPLOYER ROLL-CALL): Synthesize capabilities by leadership theme "
        f"without naming prior employers ({names}) in the Executive Summary."
    )


# --------------------------------------------------------------------------- bullet shape limits
def bullet_max_chars() -> int:
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import BULLET_MAX_CHARS

    return int(BULLET_MAX_CHARS)


def bullet_max_gerunds() -> int:
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import BULLET_MAX_GERUNDS

    return int(BULLET_MAX_GERUNDS)


def bullet_gerund_cap_text() -> str:
    """The participial cap as the gerund gate counts it (an "-ing" noun after a modifier does not count)."""
    return (
        f"at most {limit_text(bullet_max_gerunds())} participial '-ing' words per bullet (an '-ing' noun after a "
        "modifier, such as 'machine learning', 'code scanning' or 'specialized reasoning roles', is not one)"
    )


def bullet_gerund_stack_text() -> str:
    """The smallest stack of participles the gerund gate rejects ("3+ '-ing' words")."""
    return f"{limit_text(bullet_max_gerunds() + 1)}+ '-ing' words"


def bullet_length_rule() -> str:
    """The one bullet length limit every bullet prompt states."""
    return (
        f"LENGTH: each bullet_text is ONE sentence of at most {limit_text(bullet_max_chars())} characters "
        "including spaces (hard cap: a longer bullet is rejected)."
    )


__all__ = [
    "bullet_gerund_cap_text",
    "bullet_gerund_stack_text",
    "bullet_length_rule",
    "bullet_max_gerunds",
    "bullet_max_chars",
    "bullet_overlap_rule",
    "cross_section_cosine_max",
    "exec_summary_cadence_rule",
    "exec_summary_length_rule",
    "exec_summary_roll_call_rule",
    "figure_max_per_resume",
    "ROLE_NARRATIVE_MAX_COMMAS",
    "role_narrative_comma_rule",
    "limit_text",
    "narrative_bullet_cosine_max",
    "narrative_bullet_cosine_rule",
    "narrative_length_rule",
    "narrative_word_band",
    "overlap_limits",
    "signature_term_max_per_resume",
    "within_section_cosine_max",
]
