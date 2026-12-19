"""Writer limits: each numeric limit a writer prompt states, read from the constant its check enforces.

The numeric sibling of ``prompt_validator_vocab_ssot`` (INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY). A
check owns its limit: the overlap engine reads ``resume_graph_engine/config/quality/overlap_policy.yaml``
(``quality.overlap_engine.load_default_overlap_policy``), and the bullet quality floor owns its
character and gerund caps (``validators/bullet_quality_floor_x2.py``). Every prompt that states one
of those limits renders it through a function here, so the writer is told the number the check
applies. The model-free preflight's writer contract (``model_free_preflight/writer_contract.py``)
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


# --------------------------------------------------------------------------- overlap limits
def narrative_bullet_cosine_max() -> float:
    return float(overlap_limits().max_narrative_to_bullet_idf_cosine)


def within_section_cosine_max() -> float:
    return float(overlap_limits().max_within_section_idf_cosine)


def cross_section_cosine_max() -> float:
    return float(overlap_limits().max_cross_section_idf_cosine)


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
    "figure_max_per_resume",
    "limit_text",
    "narrative_bullet_cosine_max",
    "narrative_bullet_cosine_rule",
    "narrative_length_rule",
    "narrative_word_band",
    "overlap_limits",
    "signature_term_max_per_resume",
    "within_section_cosine_max",
]
