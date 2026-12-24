"""Narrative alignment X2 gate helpers (Headline/Competencies/Narrative Rigor plan).

Implements deterministic quality gates for Unify and IBM narrative sections:
- x2_narrative_seniority_floor: strong action verb + authority scope signal required
- x2_narrative_no_consulting_language: consulting phrase blocklist (HARD FAIL)
- x2_narrative_technical_specificity_floor: ≥1 named mechanism/technology token (HARD FAIL)
- x2_narrative_not_bullet_recap: ≤3 shared 5-grams with companion bullet texts (WARN)
- x2_narrative_upstream_graph_proof_required: upstream graph_skill_node_ids gate must pass (WARN)
- x2_narrative_base_prose_ngram_overlap: ≤25% 4-gram overlap with base role_narrative (WARN)
- x2_narrative_e0_ngram_overlap: ≤20% overlap with E0 examples (WARN)
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    NARRATIVE_AUTHORITY_SIGNALS,
    NARRATIVE_CONSULTING_PHRASES,
    NARRATIVE_STRONG_VERBS,
    NARRATIVE_WEAK_VERBS,
)
from apps_rg.runtime.quality.overlap_engine import (
    compute_idf_cosine_similarity,
    evaluate_bullets_section_overlap,
    evaluate_exec_summary_section_overlap,
    evaluate_narrative_section_overlap,
)
from apps_rg.runtime.contracts.writer_limits_ssot import (
    cross_section_cosine_max,
    narrative_bullet_cosine_max,
    within_section_cosine_max,
)
from apps_rg.runtime.quality.rare_term_lexicon import RareTermLexicon
from apps_rg.runtime.quality.text_units import (
    compute_reference_ngram_recall,
    tokenize_text as _tokenize,
    without_negated_terms,
)
from apps_rg.runtime.validators.bullet_ngram_overlap_x2 import (
    compute_max_ngram_overlap_multi_reference,
)

# ---------------------------------------------------------------------------
# Mechanism vocabulary for technical specificity
# ---------------------------------------------------------------------------
MECHANISM_VOCAB: frozenset[str] = frozenset({
    "agentic", "llm", "rag", "graphrag", "graph", "embedding", "vector", "retrieval",
    "orchestration", "evaluation", "eval", "fine-tuning", "inference",
    "lakehouse", "databricks", "microservices", "kubernetes", "spark",
    "streaming", "pipeline", "runtime", "gateway", "api", "aws", "cloud",
    "bi", "dashboard", "dashboards", "telemetry", "tracing", "observability",
    "monitoring", "cicd", "devops", "devsecops", "nlp", "ml", "encryption", "kms", "iam", "soc",
    "lineage", "ccar", "basel", "insuretech",
    "underwriting", "actuarial", "hpc", "hyperscaler", "hyperscalers",
    "salesforce", "m&a", "ebitda", "valuation", "synergy", "synergies",
})

BASE_NGRAM_THRESHOLD = 0.25
E0_NGRAM_THRESHOLD = 0.20
BULLET_RECAP_MAX_SHARED_NGRAMS = 3
NGRAM_SIZE_OVERLAP = 4
NGRAM_SIZE_RECAP = 5


@dataclass
class NarrativeQualityResult:
    gate_id: str
    passed: bool
    observed_value: Any
    threshold: Any
    failure_reason: str | None
    signals: list[str]


def _first_word(text: str) -> str:
    tokens = _tokenize(text)
    return tokens[0] if tokens else ""


def check_narrative_seniority_floor(text: str) -> NarrativeQualityResult:
    """Require ≥1 strong action verb AND ≥1 authority scope signal in the narrative."""
    tokens = set(_tokenize(text))
    strong_hits = list(NARRATIVE_STRONG_VERBS & tokens)
    authority_hits = list(NARRATIVE_AUTHORITY_SIGNALS & tokens)
    first_w = _first_word(text)
    weak_opener = first_w in NARRATIVE_WEAK_VERBS
    passed = bool(strong_hits) and bool(authority_hits) and not weak_opener
    issues: list[str] = []
    if not strong_hits:
        issues.append("no_strong_verb")
    if not authority_hits:
        issues.append("no_authority_scope_signal")
    if weak_opener:
        issues.append(f"weak_opener:{first_w!r}")
    return NarrativeQualityResult(
        gate_id="x2_narrative_seniority_floor",
        passed=passed,
        observed_value={"strong_verbs": strong_hits, "authority": authority_hits, "issues": issues},
        threshold="≥1 strong verb + ≥1 authority scope signal, no weak opener",
        failure_reason=None if passed else (
            f"Seniority floor failed: {', '.join(issues)}. "
            "Narrative must open with a senior executive ownership verb "
            "(Owned, Drove, Scaled, Championed, etc.) and reference a platform, architecture, or role scope an allowed fact states."
        ),
        signals=issues,
    )


def check_narrative_no_consulting_language(text: str) -> NarrativeQualityResult:
    """Fail if narrative contains consulting phrase blocklist patterns."""
    text_low = text.lower()
    found: list[str] = [phrase for phrase in NARRATIVE_CONSULTING_PHRASES if phrase in text_low]
    passed = len(found) == 0
    return NarrativeQualityResult(
        gate_id="x2_narrative_no_consulting_language",
        passed=passed,
        observed_value=found if found else "none",
        threshold="zero consulting phrases",
        failure_reason=None if passed else (
            f"Consulting language detected: {found}. "
            "Remove these vague consulting phrases and replace with specific mechanism vocabulary."
        ),
        signals=[f"consulting:{f}" for f in found],
    )


# ---------------------------------------------------------------------------
# Gate: technical specificity floor (named mechanism token)
# ---------------------------------------------------------------------------


def check_narrative_technical_specificity(
    text: str,
    mechanism_vocab: frozenset[str] | None = None,
) -> NarrativeQualityResult:
    """Require ≥1 named mechanism or technology token from the mechanism vocab."""
    vocab = mechanism_vocab if mechanism_vocab is not None else MECHANISM_VOCAB
    # A hyphenated compound names each of its parts: "hybrid-cloud workloads" names cloud.
    tokens = {part for token in _tokenize(without_negated_terms(text)) for part in (token, *token.split("-"))}
    hits = list(vocab & tokens)
    passed = len(hits) >= 1
    return NarrativeQualityResult(
        gate_id="x2_narrative_technical_specificity_floor",
        passed=passed,
        observed_value=hits if hits else "none",
        threshold="≥1 named mechanism/technology token",
        failure_reason=(
            None
            if passed
            else (
                "No named mechanism or technology token found. "
                "Narrative must name at least one specific mechanism, technology, or platform "
                "(e.g. agentic, LLM, RAG, Databricks, Kubernetes, pipeline, telemetry, CCAR)."
            )
        ),
        signals=hits,
    )


def narrative_rewrite_floor_statement(*, max_words: int | None = None, max_chars: int | None = None) -> str:
    """The deterministic floors every narrative rewrite must keep, read from the vocabularies the gates check.

    A rewrite prompt that names only the gates the draft failed lets the model fix those and break one the
    draft passed (a rewrite that drops every authority scope word fails the seniority floor). Stating the
    floors from the same sets the gates read keeps the prompt and the gates from drifting apart.
    """
    parts = [
        f"open with one strong ownership verb ({', '.join(sorted(NARRATIVE_STRONG_VERBS))}), never a weak opener ({', '.join(sorted(NARRATIVE_WEAK_VERBS))})",
        f"name at least one authority scope word ({', '.join(sorted(NARRATIVE_AUTHORITY_SIGNALS))})",
        f"name at least one concrete mechanism or technology word ({', '.join(sorted(MECHANISM_VOCAB))})",
        f"use none of these phrases ({'; '.join(sorted(NARRATIVE_CONSULTING_PHRASES))})",
    ]
    if max_words is not None and max_chars is not None:
        parts.append(f"stay within {max_words} words and {max_chars} characters")
    return "The rewrite must still clear every deterministic floor: " + "; ".join(parts) + "."


def check_narrative_not_bullet_recap(
    narrative_text: str, bullet_texts: list[str], *, max_shared_ngrams: int = BULLET_RECAP_MAX_SHARED_NGRAMS, warn_only: bool = True,
) -> NarrativeQualityResult:
    """Fail if narrative shares > max_shared_ngrams 5-grams with any companion bullet."""
    if not bullet_texts:
        return NarrativeQualityResult(
            gate_id="x2_narrative_not_bullet_recap", passed=True, observed_value=0.0,
            threshold=f"<={max_shared_ngrams} shared 5-grams with bullets", failure_reason=None, signals=[],
        )
    overlap = compute_max_ngram_overlap_multi_reference(narrative_text, bullet_texts, n=5)
    n_narrative_ngrams = max(1, len(_tokenize(narrative_text)) - 4)
    shared_count = int(round(overlap * n_narrative_ngrams))
    passed_gate = shared_count <= max_shared_ngrams
    return NarrativeQualityResult(
        gate_id="x2_narrative_not_bullet_recap", passed=(passed_gate or warn_only),
        observed_value={"max_5gram_overlap": round(overlap, 4), "est_shared_ngrams": shared_count},
        threshold=f"<={max_shared_ngrams} shared 5-grams (WARN={'Y' if warn_only else 'N'})",
        failure_reason=None if passed_gate else f"Narrative shares ~{shared_count} 5-grams with bullets (threshold: {max_shared_ngrams}). Narrative must frame the role scope the allowed facts state, not echo bullet content.",
        signals=["warn_mode"] if (warn_only and not passed_gate) else [],
    )


def check_narrative_upstream_graph_proof_bundle(
    upstream_x2_results: list[dict[str, Any]], *, gate_id_to_check: str = "x2_bullet_graph_skill_node_ids_required", warn_only: bool = True,
) -> NarrativeQualityResult:
    """Narrative should only pass when upstream graph_skill_node_ids bullet gate passed."""
    relevant = [r for r in (upstream_x2_results or []) if r.get("gate_id") == gate_id_to_check]
    passed_gate = bool(relevant) and all(bool(r.get("pass_")) for r in relevant)
    observed = [{"gate_id": r.get("gate_id"), "pass": r.get("pass_")} for r in relevant] if relevant else "upstream_gate_not_found"
    return NarrativeQualityResult(
        gate_id="x2_narrative_upstream_graph_proof_required", passed=(passed_gate or warn_only),
        observed_value=observed, threshold=f"upstream {gate_id_to_check} == PASS (WARN={'Y' if warn_only else 'N'})",
        failure_reason=None if passed_gate else f"Upstream gate {gate_id_to_check!r} did not pass. Narrative proof authority depends on bullet graph_skill_node_ids being validated. Resolve bullet X2 gates before promoting narrative to HARD FAIL.",
        signals=["warn_mode"] if (warn_only and not passed_gate) else [],
    )


def check_narrative_base_prose_ngram_overlap(
    narrative_text: str, base_narrative_texts: list[str], *, threshold: float = BASE_NGRAM_THRESHOLD, warn_only: bool = True,
) -> NarrativeQualityResult:
    """Fail if narrative has > threshold 4-gram overlap with base resume role_narrative."""
    if not base_narrative_texts:
        return NarrativeQualityResult(
            gate_id="x2_narrative_base_prose_ngram_overlap", passed=True, observed_value=0.0,
            threshold=f"<={threshold:.0%} 4-gram overlap with base role_narrative", failure_reason=None, signals=[],
        )
    overlap = compute_max_ngram_overlap_multi_reference(narrative_text, base_narrative_texts, n=NGRAM_SIZE_OVERLAP)
    passed_gate = overlap <= threshold
    return NarrativeQualityResult(
        gate_id="x2_narrative_base_prose_ngram_overlap", passed=(passed_gate or warn_only),
        observed_value=round(overlap, 4), threshold=f"<={threshold:.0%} 4-gram overlap with base role_narrative (WARN={'Y' if warn_only else 'N'})",
        failure_reason=None if passed_gate else f"Base narrative n-gram overlap {overlap:.1%} exceeds threshold {threshold:.0%}. Narrative must be generated organically from C0 facts, not from base resume prose.",
        signals=["warn_mode"] if (warn_only and not passed_gate) else [],
    )


def check_narrative_e0_ngram_overlap(
    narrative_text: str, e0_texts: list[str], *, threshold: float = E0_NGRAM_THRESHOLD, warn_only: bool = True,
) -> NarrativeQualityResult:
    """Fail if narrative has > threshold 4-gram overlap with E0 example texts."""
    if not e0_texts:
        return NarrativeQualityResult(
            gate_id="x2_narrative_e0_ngram_overlap", passed=True, observed_value=0.0,
            threshold=f"<={threshold:.0%} 4-gram overlap with E0 examples", failure_reason=None, signals=[],
        )
    overlap = compute_max_ngram_overlap_multi_reference(narrative_text, e0_texts, n=NGRAM_SIZE_OVERLAP)
    passed_gate = overlap <= threshold
    return NarrativeQualityResult(
        gate_id="x2_narrative_e0_ngram_overlap", passed=(passed_gate or warn_only),
        observed_value=round(overlap, 4), threshold=f"<={threshold:.0%} 4-gram overlap with E0 examples (WARN={'Y' if warn_only else 'N'})",
        failure_reason=None if passed_gate else f"E0 n-gram overlap {overlap:.1%} exceeds threshold {threshold:.0%}. Narrative appears to reuse E0 example phrasing.",
        signals=["warn_mode"] if (warn_only and not passed_gate) else [],
    )


def compute_text_cosine_similarity(left: str, right: str, *, content_only: bool = True) -> float:
    """Delegate cosine similarity to the shared Overlap Engine IDF cosine."""
    _ = content_only
    lex = RareTermLexicon.from_default_fact_inventory()
    cos, _ = compute_idf_cosine_similarity(str(left or ""), str(right or ""), lex)
    return cos


def _extract_bullet_lines(bullet_texts: list[str] | str) -> list[str]:
    raw_lines = [line.strip() for line in bullet_texts.splitlines() if line.strip()] if isinstance(bullet_texts, str) else [str(item or "").strip() for item in (bullet_texts or []) if str(item or "").strip()]
    return [s for line in raw_lines if (s := re.sub(r"^-\s*(?:bul_[a-z0-9_]+\s*:\s*)?", "", line, flags=re.IGNORECASE).strip())]


def _failing_overlap_channels(rep: Any, cosine: float, cosine_limit: float) -> list[str]:
    """The overlap channels that fail this check: the report's own, plus ``cosine`` when only the
    caller's (stricter) cosine limit fails it."""
    channels = [] if rep.passed else list(rep.failing_channels())
    if cosine > cosine_limit and "cosine" not in channels:
        channels.append("cosine")
    return channels


def _overlap_failure_reason(rep: Any, cosine: float, cosine_limit: float) -> str:
    if not rep.passed:
        return rep.diagnostic_summary()
    return f"OVERLAP_FAIL (failing channel(s): cosine): max pairwise IDF cosine {cosine:.4f} > {cosine_limit:.4f}"


def check_narrative_bullet_cosine_similarity(
    narrative_text: str,
    bullet_texts: list[str] | str,
    *,
    max_pairwise_cosine: float | None = None,
    max_pool_cosine: float = 0.52,
    forbid_shared_opener: bool = False,
    forbid_repeated_metrics: bool = False,
    warn_only: bool = False,
) -> NarrativeQualityResult:
    """Delegate narrative-to-bullet similarity and echo check to the shared Overlap Engine."""
    _ = (max_pool_cosine, forbid_shared_opener, forbid_repeated_metrics)
    if max_pairwise_cosine is None:
        max_pairwise_cosine = narrative_bullet_cosine_max()
    bullets = _extract_bullet_lines(bullet_texts)
    if not narrative_text or not bullets:
        return NarrativeQualityResult(
            gate_id="x2_narrative_bullet_overlap", passed=True,
            observed_value={"status": "no_companion_bullets", "pairs": []},
            threshold=f"pairwise_cosine<={max_pairwise_cosine}",
            failure_reason=None, signals=[],
        )
    rep = evaluate_narrative_section_overlap(narrative_text, bullets, section_id="role_narrative")
    signals = [f.message for f in rep.findings]
    cosine = rep.max_narrative_to_bullet_idf_cosine
    passed_gate = rep.passed and cosine <= max_pairwise_cosine
    return NarrativeQualityResult(
        gate_id="x2_narrative_bullet_overlap",
        passed=(passed_gate or warn_only),
        observed_value={
            "max_pairwise_content_cosine": cosine,
            "repeated_signature_terms": dict(rep.repeated_signature_terms),
            "repeated_numbers": dict(rep.repeated_numbers),
            "verdict": rep.verdict,
            "failing_channels": _failing_overlap_channels(rep, cosine, max_pairwise_cosine),
        },
        threshold={"max_pairwise_cosine": max_pairwise_cosine},
        failure_reason=None if passed_gate else _overlap_failure_reason(rep, cosine, max_pairwise_cosine),
        signals=signals if not passed_gate else [],
    )


def check_within_section_bullet_cosine_similarity(
    bullet_texts: list[str] | str, *, max_pairwise_cosine: float | None = None, warn_only: bool = False,
) -> NarrativeQualityResult:
    """Delegate within-section bullet similarity and repeat check to the shared Overlap Engine."""
    if max_pairwise_cosine is None:
        max_pairwise_cosine = within_section_cosine_max()
    bullets = _extract_bullet_lines(bullet_texts)
    rep = evaluate_bullets_section_overlap(bullets, section_id="section_bullets")
    signals = [f.message for f in rep.findings]
    cosine = rep.max_within_section_idf_cosine
    passed_gate = rep.passed and cosine <= max_pairwise_cosine
    return NarrativeQualityResult(
        gate_id="x2_within_section_bullet_overlap",
        passed=(passed_gate or warn_only),
        observed_value={
            "max_pairwise_content_cosine": cosine,
            "repeated_signature_terms": dict(rep.repeated_signature_terms),
            "repeated_numbers": dict(rep.repeated_numbers),
            "verdict": rep.verdict,
            "failing_channels": _failing_overlap_channels(rep, cosine, max_pairwise_cosine),
        },
        threshold={"max_pairwise_cosine": max_pairwise_cosine},
        failure_reason=None if passed_gate else _overlap_failure_reason(rep, cosine, max_pairwise_cosine),
        signals=signals if not passed_gate else [],
    )


def check_exec_summary_bullet_cosine_similarity(
    exec_text: str, bullet_texts: list[str] | str, *, max_pairwise_cosine: float | None = None, max_internal_cosine: float | None = None, warn_only: bool = False,
) -> NarrativeQualityResult:
    """Delegate Executive Summary internal and bullet similarity check to the shared Overlap Engine."""
    if max_pairwise_cosine is None:
        max_pairwise_cosine = cross_section_cosine_max()
    if max_internal_cosine is None:
        max_internal_cosine = within_section_cosine_max()
    bullets = _extract_bullet_lines(bullet_texts)
    rep = evaluate_exec_summary_section_overlap(exec_text, bullets)
    signals = [f.message for f in rep.findings]
    passed_gate = (
        rep.passed
        and rep.max_within_section_idf_cosine <= max_internal_cosine
        and rep.max_cross_section_idf_cosine <= max_pairwise_cosine
    )
    return NarrativeQualityResult(
        gate_id="x2_exec_summary_bullet_overlap",
        passed=(passed_gate or warn_only),
        observed_value={
            "max_internal_cosine": rep.max_within_section_idf_cosine,
            "max_bullet_cosine": rep.max_cross_section_idf_cosine,
            "issues": signals,
        },
        threshold={"max_pairwise_cosine": max_pairwise_cosine, "max_internal_cosine": max_internal_cosine},
        failure_reason=None if passed_gate else rep.diagnostic_summary(),
        signals=signals if not passed_gate else [],
    )


__all__ = [
    "BASE_NGRAM_THRESHOLD", "BULLET_RECAP_MAX_SHARED_NGRAMS", "E0_NGRAM_THRESHOLD",
    "MECHANISM_VOCAB", "NARRATIVE_CONSULTING_PHRASES", "NARRATIVE_STRONG_VERBS",
    "NARRATIVE_WEAK_VERBS", "NarrativeQualityResult", "NGRAM_SIZE_OVERLAP",
    "check_exec_summary_bullet_cosine_similarity", "check_narrative_base_prose_ngram_overlap",
    "check_narrative_bullet_cosine_similarity", "check_narrative_e0_ngram_overlap",
    "check_narrative_no_consulting_language", "check_narrative_not_bullet_recap",
    "check_narrative_seniority_floor", "check_narrative_technical_specificity",
    "check_narrative_upstream_graph_proof_bundle", "check_within_section_bullet_cosine_similarity",
    "compute_text_cosine_similarity", "narrative_rewrite_floor_statement",
]
