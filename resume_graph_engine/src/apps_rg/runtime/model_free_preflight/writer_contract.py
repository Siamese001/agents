"""Writer contract: every limit the compiled writer prompt states must equal the limit the check enforces.

The writer only sees the compiled prompt; X2 enforces its own constants. When the two disagree (the
prompt says cosine <= 0.35, the gate fails at 0.34; the prompt never states a cap the gate applies),
drafts fail for reasons the writer was never told. This module reads the limits the prompt states
from the prompt today's code compiles for each lane, reads the limits today's checks enforce from
the constants and policy those checks import (or from the lane's replayed X2 gates), and emits one
row per (lane, clause).

A disagreement is a FAIL row whose gate id carries both values
(``writer_contract:<clause>:prompt=<stated|absent>:check=<enforced>``). Drift that already exists on
the base fails there too, so it is reported as pre-existing; a branch that moves either side of a
clause produces a new id, which the readiness gate reports as introduced. A branch that fixes a
drift removes the row.

The registry is ``CLAUSES``. To add a clause, append a ``WriterClause`` with the lanes it covers, a
``stated`` reader over the prompt text and an ``enforced`` resolver; the resolver returns ``None``
when the clause does not apply to a lane (no row is written then).

The same compiled prompt is also scanned for IBM held figures that it offers the writer as allowed
wording (``check_offered_held_figures``): a figure the IBM hold gate rejects may not appear on an
offered line (allowed phrases, approved metrics, allowed metric outcomes, verbatim anchors).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from apps_rg.runtime.model_free_preflight.contracts import FAIL, INFO, PASS, TRACK_DRAFTS, RowSink

STAGE = "writer_contract"
HELD_STAGE = "prompt_held_figures"
ABSENT = "absent"

NARRATIVE_LANES: tuple[str, ...] = ("slalom_narrative", "insurtech_narrative", "unify_narrative", "ibm_narrative")
ROLE_EPISODE_NARRATIVES: tuple[str, ...] = ("slalom_narrative", "insurtech_narrative")
BULLET_LANES: tuple[str, ...] = ("slalom_bullets", "insurtech_bullets", "unify_bullets", "ibm_bullets")
IBM_LANES: tuple[str, ...] = ("ibm_bullets", "ibm_narrative")

Values = frozenset[str]
StatedReader = Callable[[str], Values]
EnforcedResolver = Callable[[str, list[Mapping[str, Any]]], "Values | None"]


@dataclass(frozen=True)
class WriterClause:
    clause_id: str
    sections: tuple[str, ...]
    stated: StatedReader
    enforced: EnforcedResolver
    note: str = ""


# --------------------------------------------------------------------------- prompt text
def prompt_plain_text(compiled: str) -> str:
    """The text the writer reads: message contents joined, or the prompt itself."""
    text = str(compiled or "")
    stripped = text.lstrip()
    if not stripped.startswith("["):
        return text
    try:
        messages = json.loads(stripped)
    except ValueError:
        return text
    if not isinstance(messages, list):
        return text
    parts: list[str] = []
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(str(block.get("text") or "") for block in content if isinstance(block, Mapping))
    return "\n".join(parts)


def _num(value: Any) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"


def _instruction_lines(text: str) -> list[str]:
    # Lines that list gate ids (``- x2_ibm_bullet_count``) name checks; they are not stated limits.
    return [line for line in text.splitlines() if not re.match(r"^\s*-\s*x2_\w+\s*$", line)]


def _findall(patterns: Iterable[str], text: str) -> Values:
    found: set[str] = set()
    for line in _instruction_lines(text):
        for pattern in patterns:
            for match in re.finditer(pattern, line, flags=re.IGNORECASE):
                groups = [group for group in match.groups() if group is not None]
                if len(groups) == 1:
                    found.add(_num(groups[0]))
                elif len(groups) >= 2:
                    found.add(f"{_num(groups[0])}-{_num(groups[1])}")
    return frozenset(found)


# --------------------------------------------------------------------------- stated readers
# A cosine rule is read as a whole sentence, not as one "cosine <= N" phrase: every decimal in the
# sentence that mentions cosine is a value the writer is told, whatever words carry it ("up to 0.45 is
# acceptable", "keep it near 0.30"). Reading only the first phrase let a looser second number through.
COSINE_POOL = "pool"
COSINE_WITHIN_SECTION = "within_section"
COSINE_COMPANION = "companion"
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<!\d)\.(?=\s|$)|[;\n]")
_DECIMAL_RE = re.compile(r"(?<![\w.])(\d*\.\d+)(?!\d)")
_WITHIN_SECTION_RE = re.compile(r"within[- ]section|between any two bullets|bullet[- ](?:to|vs\.?)[- ]bullet", re.IGNORECASE)


def _cosine_kind(before: str, segment: str) -> str:
    if re.search(r"\bpool\W{0,3}$", before, re.IGNORECASE):
        return COSINE_POOL
    if _WITHIN_SECTION_RE.search(segment):
        return COSINE_WITHIN_SECTION
    return COSINE_COMPANION


def cosine_rule_values(text: str) -> dict[str, set[str]]:
    """Every decimal stated in each sentence that mentions cosine, by the comparison it is about.

    A sentence that names two cosines ("<= 0.34 (pool cosine 0.38 is another limit)") is split at the
    second mention: each mention owns the decimals from itself to the next mention, and the first one
    also owns the decimals before it.
    """
    found: dict[str, set[str]] = {COSINE_POOL: set(), COSINE_WITHIN_SECTION: set(), COSINE_COMPANION: set()}
    for line in _instruction_lines(text):
        bounds = [0, *(m.end() for m in _SENTENCE_BOUNDARY_RE.finditer(line)), len(line)]
        for start, end in zip(bounds, bounds[1:]):
            sentence = line[start:end]
            mentions = [m.start() for m in re.finditer(r"cosine", sentence, re.IGNORECASE)]
            for index, at in enumerate(mentions):
                seg_start = 0 if index == 0 else at
                seg_end = mentions[index + 1] if index + 1 < len(mentions) else len(sentence)
                segment = sentence[seg_start:seg_end]
                kind = _cosine_kind(sentence[:at], segment)
                found[kind].update(_num(value) for value in _DECIMAL_RE.findall(segment))
    return found


def stated_bullet_cosine(text: str) -> Values:
    """Every cosine value the prompt states against companion bullets (pool and within-section cosine are other checks)."""
    return frozenset(cosine_rule_values(text)[COSINE_COMPANION])


def stated_narrative_max_words(text: str) -> Values:
    return _findall(
        (
            r"hard max\s*(\d+)\s*words",
            r"\bmax(?:imum)?\s*(\d+)\s*words",
            r"<=\s*(\d+)\s*words",
            r"at most\s*(\d+)\s*words",
        ),
        text,
    )


def stated_narrative_max_chars(text: str) -> Values:
    return _findall(
        (
            r"<=\s*(\d+)\s*(?:chars|characters)\b",
            r"at most\s*(\d+)\s*(?:chars|characters)\b",
            r"hard max\s*\d+\s*words\s*(?:and|/)\s*(\d+)\s*(?:chars|characters)\b",
            r"max\s*\d+\s*words\s*/\s*(\d+)\s*(?:chars|characters)\b",
        ),
        text,
    )


def stated_bullet_max_chars(text: str) -> Values:
    return _findall(
        (
            r"<=\s*(\d+)\s*(?:chars|characters)\b",
            r"at most\s*(\d+)\s*(?:chars|characters)\b",
            r"over\s*(\d+)\s*(?:chars|characters)\s*is\s*rejected",
        ),
        text,
    )


def stated_bullet_count(text: str) -> Values:
    return _findall(
        (
            r"\bexactly\s*(\d+)\s*bullets\b",
            r"\bbullets\[(\d+)\]",
            r"\b(\d+)\s*bullets\s*from\b",
        ),
        text,
    )


def stated_gerund_cap(text: str) -> Values:
    return _findall((r"at most\s*(\d+)\s*participial\s*'?-ing'?\s*words",), text)


def stated_headline_word_band(text: str) -> Values:
    return _findall(
        (
            r"(\d+)\s*<=\s*words\s*<=\s*(\d+)",
            r"(\d+)\s*(?:-|–|to)\s*(\d+)\s*words\s*total",
            r"total\s*MUST\s*be\s*in\s*\[(\d+),\s*(\d+)\]",
        ),
        text,
    )


def stated_headline_max_chars(text: str) -> Values:
    return _findall((r"<=\s*(\d+)\s*(?:chars|characters)\b",), text)


def stated_exec_sentence_band(text: str) -> Values:
    return _findall((r"\b(\d+)\s*(?:to|-|–)\s*(\d+)\s*sentences?\b",), text)


def stated_exec_char_band(text: str) -> Values:
    return _findall((r"\b(\d{3,4})\s*(?:to|-|–)\s*(\d{3,4})\s*(?:chars|characters)\b",), text)


def stated_exec_max_words(text: str) -> Values:
    found: set[str] = set()
    for line in _instruction_lines(text):
        for match in re.finditer(r"\b(\d{2,3})\s*(?:to|-|–)\s*(\d{2,3})\s*words\b", line, re.IGNORECASE):
            found.add(_num(match.group(2)))
        for match in re.finditer(r"\bat most\s*(\d{2,3})\s*words in total\b", line, re.IGNORECASE):
            found.add(_num(match.group(1)))
    return frozenset(found)


def stated_exec_sentence_max_chars(text: str) -> Values:
    return _findall((r"max\s*(\d+)\s*characters\s*(?:and\s*\d+\s*words\s*)?per\s*sentence",), text)


_FIGURE_RE = re.compile(r"\$\s?\d+(?:\.\d+)?\s?[MBK]\b|\b\d+(?:\.\d+)?%", re.IGNORECASE)


def _figures(text: str) -> set[str]:
    out: set[str] = set()
    for raw in _FIGURE_RE.findall(text):
        out.add(re.sub(r"\s+", "", raw).upper())
    for group in re.findall(r"\b(\d+(?:/\d+)+)%", text):
        out.update(f"{part}%" for part in group.split("/"))
    return out


def stated_held_figures(text: str) -> Values:
    """Figures the prompt's hold rule tells the writer never to state."""
    found: set[str] = set()
    for line in _instruction_lines(text):
        for match in re.finditer(r"\bHOLD\b[^\n]{0,60}?\bforbidden\b[^\n]*?(?:\.\s|\.$|$)", line):
            found.update(_figures(match.group(0)))
    return frozenset(found)


# --------------------------------------------------------------------------- enforced resolvers
def _overlap_policy() -> Any:
    from apps_rg.runtime.quality.overlap_engine import load_default_overlap_policy

    return load_default_overlap_policy()


# The cosine limits are measured, not read: the probe below runs the overlap entry points the X2 gates
# call on synthetic pairs whose cosine brackets the policy value, and reports the ceiling the engine
# actually applied. A check-side edit (a literal in the engine's pairwise loop, another policy key) moves
# the measured value while the prompt keeps stating the policy value, so the clause fails (NEW-4).
PROBE_NARRATIVE_TO_BULLET = "NARRATIVE_TO_BULLET"
PROBE_WITHIN_SECTION = "WITHIN_SECTION"
_PROBE_WORDS: tuple[str, ...] = tuple(f"zor{c}{v}" for c in "bcdfghjklmnpqrst" for v in "aeiou")
_PROBE_WINDOW = 0.04


def _probe_shapes(targets: tuple[float, ...]) -> list[tuple[int, int, int]]:
    """(narrative words, shared words, extra bullet words) whose uniform-weight cosine lands near a target,
    plus a coarse sweep of the whole range so a limit far from every target is still bracketed."""
    by_value: dict[float, tuple[int, int, int]] = {}
    for n in range(2, 25):
        for k in range(1, n + 1):
            for m in range(0, 25):
                by_value.setdefault(round(k / ((n * (k + m)) ** 0.5), 4), (n, k, m))
    values = sorted(by_value)
    picked = {v for v in values if any(abs(v - t) <= _PROBE_WINDOW for t in targets)}
    for step in range(1, 50):
        goal = step / 50
        picked.add(min(values, key=lambda v: abs(v - goal)))
    return [by_value[v] for v in sorted(picked)]


def _probe_observation(pair_kind: str, n: int, k: int, m: int) -> tuple[float, bool, tuple[float, ...]]:
    from apps_rg.runtime.quality.overlap_engine import (
        evaluate_bullets_section_overlap,
        evaluate_narrative_section_overlap,
    )

    words = _PROBE_WORDS
    left = " ".join(words[:n])
    right = " ".join([*words[:k], *words[40 : 40 + m]])
    if pair_kind == PROBE_NARRATIVE_TO_BULLET:
        report = evaluate_narrative_section_overlap(left, [right], section_id="probe_narrative", employer="probe")
        observed = report.max_narrative_to_bullet_idf_cosine
    else:
        report = evaluate_bullets_section_overlap([left, right], section_id="probe_bullets", employer="probe")
        observed = report.max_within_section_idf_cosine
    hits = [f for f in report.findings if f.finding_type == f"{pair_kind}_IDF_COSINE_EXCEEDED"]
    return float(observed), bool(hits), tuple(round(float(f.threshold), 4) for f in hits)


def applied_cosine_limit(pair_kind: str, targets: tuple[float, ...]) -> str:
    """The IDF cosine ceiling the overlap engine applies to ``pair_kind`` pairs, measured.

    Returns the ceiling the engine's findings report when its pass/fail behavior agrees with it
    (``0.34``); ``lo..hi`` when the behavior contradicts every reported ceiling (the applied ceiling
    lies in [lo, hi)); ``>x`` when no probed pair failed; ``inconsistent`` when a pair passed above one
    that failed.
    """
    from apps_rg.runtime.model_free_preflight.transport_guard import _dense_channel_substituted

    with _dense_channel_substituted():
        observations = [_probe_observation(pair_kind, *shape) for shape in _probe_shapes(targets)]
    failed = sorted(value for value, hit, _ in observations if hit)
    passed = sorted(value for value, hit, _ in observations if not hit)
    if not failed:
        return f">{_num(passed[-1])}" if passed else "unmeasured"
    low, high = (passed[-1] if passed else 0.0), failed[0]
    if passed and any(value > failed[0] for value in passed):
        return "inconsistent"
    reported = {threshold for _, hit, thresholds in observations if hit for threshold in thresholds}
    if len(reported) == 1:
        (threshold,) = reported
        if low <= threshold < high:
            return _num(threshold)
    return f"{_num(low)}..{_num(high)}"


def _probe_targets(policy_value: float) -> tuple[float, ...]:
    return (round(float(policy_value), 4),)


_APPLIED_LIMIT_CACHE: dict[tuple[str, tuple[float, ...]], str] = {}


def clear_cosine_probe_cache() -> None:
    """Forget the measured ceilings (a test that plants a different engine measures again)."""
    _APPLIED_LIMIT_CACHE.clear()


def _applied_cosine_limit_cached(pair_kind: str, targets: tuple[float, ...]) -> str:
    # One process replays one checkout's code, so a measurement holds for the whole replay.
    key = (pair_kind, targets)
    if key not in _APPLIED_LIMIT_CACHE:
        _APPLIED_LIMIT_CACHE[key] = applied_cosine_limit(pair_kind, targets)
    return _APPLIED_LIMIT_CACHE[key]


def enforced_narrative_cosine(section: str, gates: list[Mapping[str, Any]]) -> Values:
    """The narrative-vs-companion-bullet ceiling the engine applies, probed around the policy value."""
    policy = _overlap_policy().max_narrative_to_bullet_idf_cosine
    return frozenset({_applied_cosine_limit_cached(PROBE_NARRATIVE_TO_BULLET, _probe_targets(policy))})


def enforced_narrative_max_words(section: str, gates: list[Mapping[str, Any]]) -> Values:
    from apps_rg.runtime.sections.section_product_shape_ssot import NARRATIVE_MAX_WORDS

    return frozenset({_num(NARRATIVE_MAX_WORDS)})


def enforced_narrative_max_chars(section: str, gates: list[Mapping[str, Any]]) -> Values:
    from apps_rg.runtime.sections.section_product_shape_ssot import NARRATIVE_MAX_CHARS

    return frozenset({_num(NARRATIVE_MAX_CHARS)})


def enforced_bullet_max_chars(section: str, gates: list[Mapping[str, Any]]) -> Values:
    from apps_rg.runtime.validators.bullet_line_discipline_x2 import DEFAULT_BULLET_MAX_CHARS
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import BULLET_MAX_CHARS

    return frozenset({_num(BULLET_MAX_CHARS), _num(DEFAULT_BULLET_MAX_CHARS)})


# The IBM and Unify count gates name their rule (``x2_ibm_bullet_count``); the role-episode lanes still
# carry the allocated count in the id (``x2_slalom_bullets_bullet_count_4``). Either way the threshold wins.
_BULLET_COUNT_GATE_RE = re.compile(r"^x2_[a-z0-9_]*?bullet_count(?:_(\d+))?$")


def enforced_bullet_count(section: str, gates: list[Mapping[str, Any]]) -> "Values | None":
    """The count the lane's replayed X2 bullet-count gate applies (its threshold, else its id suffix)."""
    counts: set[str] = set()
    for gate in gates:
        match = _BULLET_COUNT_GATE_RE.match(str(gate.get("gate_id") or ""))
        if not match:
            continue
        threshold = gate.get("threshold")
        if isinstance(threshold, (int, float)) and not isinstance(threshold, bool):
            counts.add(_num(threshold))
        elif match.group(1):
            counts.add(_num(match.group(1)))
    return frozenset(counts) or None


def enforced_gerund_cap(section: str, gates: list[Mapping[str, Any]]) -> "Values | None":
    if not any("gerund" in str(gate.get("gate_id") or "") for gate in gates):
        return None
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import BULLET_MAX_GERUNDS

    return frozenset({_num(BULLET_MAX_GERUNDS)})


def enforced_headline_word_band(section: str, gates: list[Mapping[str, Any]]) -> Values:
    from apps_rg.runtime.sections.section_product_shape_ssot import HEADLINE_WORD_MAX, HEADLINE_WORD_MIN

    return frozenset({f"{_num(HEADLINE_WORD_MIN)}-{_num(HEADLINE_WORD_MAX)}"})


def enforced_headline_max_chars(section: str, gates: list[Mapping[str, Any]]) -> Values:
    from apps_rg.runtime.sections.section_product_shape_ssot import HEADLINE_MAX_CHARS

    return frozenset({_num(HEADLINE_MAX_CHARS)})


def _exec_invariants() -> Any:
    from apps_rg.runtime.sections.executive_summary_v2 import x2_invariants

    return x2_invariants


def enforced_exec_sentence_band(section: str, gates: list[Mapping[str, Any]]) -> Values:
    inv = _exec_invariants()
    return frozenset({f"{_num(inv.MIN_SENTENCES)}-{_num(inv.MAX_SENTENCES)}"})


def enforced_exec_char_band(section: str, gates: list[Mapping[str, Any]]) -> Values:
    inv = _exec_invariants()
    return frozenset({f"{_num(inv.MIN_CHARS)}-{_num(inv.MAX_CHARS)}"})


def enforced_exec_max_words(section: str, gates: list[Mapping[str, Any]]) -> Values:
    return frozenset({_num(_exec_invariants().MAX_WORDS)})


def enforced_exec_sentence_max_chars(section: str, gates: list[Mapping[str, Any]]) -> Values:
    return frozenset({_num(_exec_invariants().MAX_CHARS_PER_SENTENCE)})


def held_figure_hits(section: str, text: str, *, bullet_id: str = "") -> list[str]:
    """Held figures the lane's own IBM hold gate finds in ``text`` (bullet slot exemptions applied)."""
    if section == "ibm_bullets":
        from apps_rg.runtime.validators.ibm_x2.gate_evals import _eval_hold_metrics

        hits, _ = _eval_hold_metrics([{"bullet_id": bullet_id, "bullet_text": text}])
        return [str(hit) for hit in hits]
    from apps_rg.runtime.sections.ibm_role_episode_evidence import scan_forbidden_metrics_in_text

    return [str(hit) for hit in scan_forbidden_metrics_in_text(text)]


def _held_probe_figures(text: str) -> set[str]:
    from apps_rg.runtime.contracts.metric_lexical_primitives import ibm_held_metric_figures_label

    return _figures(text) | _figures(ibm_held_metric_figures_label()) | {"$30M", "50%"}


def make_enforced_held_figures(prompt_text_by_lane: Mapping[str, str]) -> EnforcedResolver:
    """Figures the lane's hold gate rejects, probed over every figure the prompt mentions."""

    def resolve(section: str, gates: list[Mapping[str, Any]]) -> Values:
        flagged: set[str] = set()
        for figure in sorted(_held_probe_figures(prompt_text_by_lane.get(section, ""))):
            if held_figure_hits(section, f"Delivered {figure} outcome.", bullet_id=""):
                flagged.add(figure.upper())
        return frozenset(flagged)

    return resolve


def base_clauses() -> list[WriterClause]:
    return [
        WriterClause(
            "narrative_bullet_cosine",
            NARRATIVE_LANES,
            stated_bullet_cosine,
            enforced_narrative_cosine,
            "narrative vs companion bullet IDF cosine (overlap_policy max_narrative_to_bullet_idf_cosine)",
        ),
        WriterClause("narrative_max_words", NARRATIVE_LANES, stated_narrative_max_words, enforced_narrative_max_words),
        WriterClause("narrative_max_chars", NARRATIVE_LANES, stated_narrative_max_chars, enforced_narrative_max_chars),
        WriterClause("bullet_max_chars", BULLET_LANES, stated_bullet_max_chars, enforced_bullet_max_chars),
        WriterClause("bullet_count", BULLET_LANES, stated_bullet_count, enforced_bullet_count),
        WriterClause("bullet_max_gerunds", BULLET_LANES, stated_gerund_cap, enforced_gerund_cap),
        WriterClause("headline_word_band", ("headline",), stated_headline_word_band, enforced_headline_word_band),
        WriterClause("headline_max_chars", ("headline",), stated_headline_max_chars, enforced_headline_max_chars),
        WriterClause("exec_sentence_band", ("executive_summary",), stated_exec_sentence_band, enforced_exec_sentence_band),
        WriterClause("exec_char_band", ("executive_summary",), stated_exec_char_band, enforced_exec_char_band),
        WriterClause("exec_max_words", ("executive_summary",), stated_exec_max_words, enforced_exec_max_words),
        WriterClause(
            "exec_sentence_max_chars",
            ("executive_summary",),
            stated_exec_sentence_max_chars,
            enforced_exec_sentence_max_chars,
        ),
    ]


# --------------------------------------------------------------------------- writer-limit clauses
# Limits the writer prompts state through ``contracts/writer_limits_ssot.py``; each reader matches the
# wording that module renders, each resolver reads the constant the check itself applies.
def stated_within_section_cosine(text: str) -> Values:
    return frozenset(cosine_rule_values(text)[COSINE_WITHIN_SECTION])


def stated_signature_term_cap(text: str) -> Values:
    return _findall((r"signature term[^;\n]{0,120}?\bin at most\s*(\d+)\s*unit",), text)


def stated_bullet_figure_cap(text: str) -> Values:
    return _findall((r"state each figure in at most\s*(\d+)\s*bullet",), text)


def stated_narrative_word_band(text: str) -> Values:
    return _findall((r"\b(\d{2})\s*(?:to|-|–)\s*(\d{2})\s*words\b",), text)


def stated_narrative_min_words(text: str) -> Values:
    return _findall((r"\bat least\s*(\d+)\s*words\b", r"\bmin(?:imum)?\s*(\d+)\s*words\b"), text)


def enforced_within_section_cosine(section: str, gates: list[Mapping[str, Any]]) -> Values:
    """The bullet-vs-bullet ceiling the engine applies, probed around the policy value."""
    policy = _overlap_policy().max_within_section_idf_cosine
    return frozenset({_applied_cosine_limit_cached(PROBE_WITHIN_SECTION, _probe_targets(policy))})


def enforced_signature_term_cap(section: str, gates: list[Mapping[str, Any]]) -> Values:
    return frozenset({_num(_overlap_policy().max_signature_term_occurrences_per_resume)})


def enforced_bullet_figure_cap(section: str, gates: list[Mapping[str, Any]]) -> Values:
    return frozenset({_num(_overlap_policy().max_number_unit_occurrences_per_resume)})


def enforced_narrative_word_band(section: str, gates: list[Mapping[str, Any]]) -> Values:
    from apps_rg.runtime.sections.section_product_shape_ssot import (
        NARRATIVE_PREFERRED_WORD_MAX,
        NARRATIVE_PREFERRED_WORD_MIN,
    )

    return frozenset({f"{_num(NARRATIVE_PREFERRED_WORD_MIN)}-{_num(NARRATIVE_PREFERRED_WORD_MAX)}"})


def enforced_narrative_min_words(section: str, gates: list[Mapping[str, Any]]) -> "Values | None":
    from apps_rg.runtime.sections.section_product_shape_ssot import role_episode_narrative_min_words

    floor = role_episode_narrative_min_words(section)
    return frozenset({_num(floor)}) if floor else None


def stated_exec_word_spread(text: str) -> Values:
    return _findall((r">=\s*(\d+)-word spread",), text)


def stated_exec_participle_tails(text: str) -> Values:
    return _findall((r"at most\s*(\d+)\s*\", <verb>ing",), text)


def enforced_exec_word_spread(section: str, gates: list[Mapping[str, Any]]) -> Values:
    return frozenset({_num(_exec_invariants().MIN_WORD_SPREAD)})


def enforced_exec_participle_tails(section: str, gates: list[Mapping[str, Any]]) -> Values:
    return frozenset({_num(_exec_invariants().MAX_PARTICIPLE_TAILS)})


WRITER_LIMIT_CLAUSES: list[WriterClause] = [
    WriterClause(
        "bullet_within_section_cosine",
        BULLET_LANES,
        stated_within_section_cosine,
        enforced_within_section_cosine,
        "bullet vs bullet IDF cosine (overlap_policy max_within_section_idf_cosine)",
    ),
    WriterClause(
        "bullet_signature_term_cap",
        BULLET_LANES,
        stated_signature_term_cap,
        enforced_signature_term_cap,
        "units a signature term may appear in (overlap_policy max_signature_term_occurrences_per_resume)",
    ),
    WriterClause(
        "bullet_figure_cap",
        BULLET_LANES,
        stated_bullet_figure_cap,
        enforced_bullet_figure_cap,
        "units a figure may appear in (overlap_policy max_number_unit_occurrences_per_resume)",
    ),
    WriterClause(
        "narrative_word_band",
        NARRATIVE_LANES,
        stated_narrative_word_band,
        enforced_narrative_word_band,
        "the one preferred narrative word band (section_product_shape_ssot NARRATIVE_PREFERRED_WORD_MIN/MAX)",
    ),
    WriterClause(
        "exec_word_spread",
        ("executive_summary",),
        stated_exec_word_spread,
        enforced_exec_word_spread,
        "x2_v2_cadence_and_opener_variety word spread (executive_summary_v2/x2_invariants MIN_WORD_SPREAD)",
    ),
    WriterClause(
        "exec_participle_tails",
        ("executive_summary",),
        stated_exec_participle_tails,
        enforced_exec_participle_tails,
        "x2_v2_cadence_and_opener_variety participle tails (executive_summary_v2/x2_invariants MAX_PARTICIPLE_TAILS)",
    ),
    WriterClause(
        "narrative_min_words",
        ROLE_EPISODE_NARRATIVES,
        stated_narrative_min_words,
        enforced_narrative_min_words,
        "the role-episode narrative word floor (section_product_shape_ssot ROLE_EPISODE_NARRATIVE_MIN_WORDS)",
    ),
]

# Extension point for later branches: append clauses here (they run after the base ones).
EXTRA_CLAUSES: list[WriterClause] = [*WRITER_LIMIT_CLAUSES]


def clauses_for(prompt_text_by_lane: Mapping[str, str]) -> list[WriterClause]:
    return [
        *base_clauses(),
        WriterClause(
            "ibm_held_figures",
            IBM_LANES,
            stated_held_figures,
            make_enforced_held_figures(prompt_text_by_lane),
            "figures the prompt's hold rule names vs figures the lane's hold gate rejects",
        ),
        *EXTRA_CLAUSES,
    ]


def clause_gate_id(clause_id: str, stated: Values, enforced: Values) -> str:
    return f"writer_contract:{clause_id}:prompt={','.join(sorted(stated)) or ABSENT}:check={','.join(sorted(enforced))}"


def check_writer_contract(
    sink: RowSink,
    section: str,
    compiled_prompt: str,
    replayed_gates: list[Mapping[str, Any]],
) -> None:
    """One row per clause that covers ``section``: PASS when the prompt states exactly what the check enforces."""
    text = prompt_plain_text(compiled_prompt)
    for clause in clauses_for({section: text}):
        if section not in clause.sections:
            continue
        enforced = clause.enforced(section, list(replayed_gates))
        if enforced is None:
            continue
        stated = clause.stated(text)
        detail = {"clause": clause.clause_id, "prompt": sorted(stated), "check": sorted(enforced)}
        if stated == enforced:
            sink.add(TRACK_DRAFTS, STAGE, section, PASS, detail=detail)
            continue
        sink.add(
            TRACK_DRAFTS,
            STAGE,
            section,
            FAIL,
            gate_ids=(clause_gate_id(clause.clause_id, stated, enforced),),
            reasons=(
                f"{clause.clause_id}: the compiled prompt states {sorted(stated) or 'nothing'}, "
                f"the check enforces {sorted(enforced)}" + (f" ({clause.note})" if clause.note else ""),
            ),
            detail=detail,
        )


# --------------------------------------------------------------------------- offered held figures
_OFFERED_LINE_RE = re.compile(
    r"allowed_phrases\s*:|approved_metric\s*:|allowed_metric_outcome_ids\s*:|verbatim_grounding_anchor|"
    r"^\s*-\s*metric_ibm_\w+\s*\|",
    re.IGNORECASE,
)
_SLOT_RE = re.compile(r"^\s*(bul_ibm_\d{3})\s*\|\s*compose_one_bullet_from", re.IGNORECASE)
_GUIDANCE_HEADER_RE = re.compile(r"^\s*allowed_phrases\s*\(guidance\)\s*:\s*$", re.IGNORECASE)
IBM_HOLD_GATE_BY_SECTION: Mapping[str, str] = {
    "ibm_bullets": "x2_ibm_hold_metric_forbidden_in_output",
    "ibm_narrative": "x2_ibm_narrative_hold_metric_forbidden",
}


def offered_lines(text: str) -> list[tuple[str, str]]:
    """(bullet slot or "", line) for every line that offers the writer wording or a metric."""
    out: list[tuple[str, str]] = []
    slot = ""
    in_guidance = False
    for line in text.splitlines():
        slot_match = _SLOT_RE.match(line)
        if slot_match:
            slot = slot_match.group(1).lower()
        if _GUIDANCE_HEADER_RE.match(line):
            in_guidance, slot = True, ""
            continue
        if in_guidance:
            if re.match(r"^\s*-\s+\S", line):
                out.append(("", line))
                continue
            in_guidance = False
        if _OFFERED_LINE_RE.search(line):
            out.append((slot, line))
    return out


def check_offered_held_figures(sink: RowSink, section: str, compiled_prompt: str) -> None:
    """FAIL per held figure the lane's hold gate rejects that the prompt offers as allowed wording."""
    gate_id = IBM_HOLD_GATE_BY_SECTION[section]
    text = prompt_plain_text(compiled_prompt)
    hits: dict[str, list[str]] = {}
    lines = offered_lines(text)
    for slot, line in lines:
        for figure in held_figure_hits(section, line, bullet_id=slot):
            hits.setdefault(figure.strip().lower(), []).append(f"{slot or 'shared'}: {line.strip()[:140]}")
    if not hits:
        sink.add(TRACK_DRAFTS, HELD_STAGE, section, PASS, detail={"offered_lines": len(lines)})
        return
    for figure, where in sorted(hits.items()):
        sink.add(
            TRACK_DRAFTS,
            HELD_STAGE,
            section,
            FAIL,
            gate_ids=(f"{gate_id}:{figure}",),
            reasons=(
                f"the compiled prompt offers held figure {figure!r} that {gate_id} rejects in the draft",
                *where[:4],
            ),
            detail={"offered_lines_with_figure": len(where)},
        )


# --------------------------------------------------------------------------- prompt drift (ADV6-3)
# Today's compiled prompt can differ from the one a saved run's writer got. Which drift may stay INFO
# and which must FAIL was decided from saved run 45 (the only discovered live run whose saved prompts
# are readable; the archived runs keep a redacted stub): its 11 prompts all differ from today's, and
# every difference that carries contract content is one of three kinds the checks can be compared with.
#
# FAIL, always when the saved prompt is readable (stage ``prompt_drift``):
#   * a limit the saved prompt states that today's check does not enforce (10 clause rows on run 45, all
#     the prompts B2 moved toward their checks: 0.35 -> 0.34 cosine, 20-34 -> 22-36 word band, ...). A
#     limit the saved prompt does not state at all (16 rows on run 45) is not a contradiction: whether
#     the drafts meet it is what the X2 replay of the saved drafts reports;
#   * a held figure the saved prompt offered as allowed wording that today's hold gate rejects;
#   * a gate the saved prompt named and the live run checked that today's lane no longer runs.
#   Each is keyed by the saved and the enforced value, so drift that predates a branch fails on the
#   base too (pre-existing) and a branch that moves a check away from what the writer was told (plant
#   P4a, X1) produces a new key.
# FAIL on the prompt_compile row: today's prompt moves a clause's stated values away from what the check
#   enforces (plant X3). INFO: drift that moves no clause, or moves it onto the check (a fix), and drift
#   that cannot be classified because the saved prompt was redacted when the run was archived.
DRIFT_STAGE = "prompt_drift"
_NAMED_GATE_RE = re.compile(r"\bx2_[a-z0-9_]+\b")


def _clause_values(section: str, text: str, gates: list[Mapping[str, Any]]) -> dict[str, tuple[Values, Values]]:
    """clause id -> (stated in ``text``, enforced by today's check) for the clauses covering ``section``."""
    out: dict[str, tuple[Values, Values]] = {}
    for clause in clauses_for({section: text}):
        if section not in clause.sections:
            continue
        enforced = clause.enforced(section, gates)
        if enforced is None:
            continue
        out[clause.clause_id] = (clause.stated(text), enforced)
    return out


def _values_text(values: Values) -> str:
    return ",".join(sorted(values)) or ABSENT


def check_saved_prompt_contract(
    sink: RowSink,
    section: str,
    saved_prompt: str,
    replayed_gates: Iterable[Mapping[str, Any]],
    saved_gates: Mapping[str, Mapping[str, Any]] | None = None,
    not_replayed: Mapping[str, str] | None = None,
) -> None:
    """FAIL per limit, offered held figure or checked rule the live writer was told that today's checks do not apply."""
    from apps_rg.runtime.contracts.x2_gate_ids import canonical_gate_id

    text = prompt_plain_text(saved_prompt)
    gates = list(replayed_gates)
    failures: list[tuple[str, str]] = []
    unstated: list[str] = []
    for clause_id, (stated, enforced) in sorted(_clause_values(section, text, gates).items()):
        if not stated:
            # The live writer was not told this limit; whether its drafts meet it is the X2 replay's row.
            unstated.append(clause_id)
            continue
        if stated != enforced:
            failures.append(
                (
                    f"{DRIFT_STAGE}:{clause_id}:saved={_values_text(stated)}:check={_values_text(enforced)}",
                    f"{clause_id}: the live writer was told {sorted(stated) or 'nothing'}; today's check enforces "
                    f"{sorted(enforced)}, so the saved drafts were written to a limit today's check does not apply",
                )
            )
    if section in IBM_HOLD_GATE_BY_SECTION:
        held: dict[str, str] = {}
        for slot, line in offered_lines(text):
            for figure in held_figure_hits(section, line, bullet_id=slot):
                held.setdefault(figure.strip().lower(), line.strip()[:140])
        for figure, line in sorted(held.items()):
            failures.append(
                (
                    f"{DRIFT_STAGE}:offered_held_figure:{figure}",
                    f"the live writer was offered held figure {figure!r}, which today's hold gate rejects: {line}",
                )
            )
    if saved_gates is not None:
        today = {canonical_gate_id(str(g.get("gate_id") or "")) for g in gates}
        skipped = {canonical_gate_id(gid) for gid in (not_replayed or {})}
        checked_live = {canonical_gate_id(gid) for gid in saved_gates}
        for gid in sorted({canonical_gate_id(g) for g in _NAMED_GATE_RE.findall(text)}):
            if gid in checked_live and gid not in today and gid not in skipped:
                failures.append(
                    (
                        f"{DRIFT_STAGE}:rule_not_checked:{gid}",
                        f"the live writer was told rule {gid} and the live run checked it; today's lane no longer runs it",
                    )
                )
    if not failures:
        sink.add(TRACK_DRAFTS, DRIFT_STAGE, section, PASS, detail={"saved_prompt_compared": True, "unstated_clauses": unstated})
        return
    for gate_id, reason in failures:
        sink.add(TRACK_DRAFTS, DRIFT_STAGE, section, FAIL, gate_ids=(gate_id,), reasons=(reason,))


def classify_prompt_drift(
    section: str,
    saved_prompt: str,
    compiled_prompt: str,
    replayed_gates: Iterable[Mapping[str, Any]],
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """(status, gate ids, reasons) of the prompt_compile row when today's prompt differs from the saved one.

    FAIL when the drift moves a clause's stated values and today's values are not what the check
    enforces; INFO otherwise (wording only, a clause moved onto the check, or a redacted saved prompt).
    """
    if not saved_prompt:
        return INFO, (), ("the saved prompt is missing or was redacted when the run was archived: contract content not compared",)
    gates = list(replayed_gates)
    saved = _clause_values(section, prompt_plain_text(saved_prompt), gates)
    today = _clause_values(section, prompt_plain_text(compiled_prompt), gates)
    moved = sorted(clause for clause in today if saved.get(clause, (frozenset(), frozenset()))[0] != today[clause][0])
    away = [clause for clause in moved if today[clause][0] != today[clause][1]]
    if away:
        return (
            FAIL,
            tuple(
                f"{DRIFT_STAGE}:{clause}:today={_values_text(today[clause][0])}:check={_values_text(today[clause][1])}"
                for clause in away
            ),
            tuple(
                f"contract drift away from the check: {clause} moved from {sorted(saved.get(clause, (frozenset(),))[0])} "
                f"to {sorted(today[clause][0])}; the check enforces {sorted(today[clause][1])}"
                for clause in away
            ),
        )
    if moved:
        return INFO, (), (f"contract drift onto the check (clauses {', '.join(moved)}): today's prompt states what the check enforces",)
    return INFO, (), ("wording drift only: no stated limit, held figure or rule moved",)


__all__ = [
    "COSINE_COMPANION",
    "COSINE_POOL",
    "COSINE_WITHIN_SECTION",
    "DRIFT_STAGE",
    "EXTRA_CLAUSES",
    "HELD_STAGE",
    "IBM_HOLD_GATE_BY_SECTION",
    "STAGE",
    "WRITER_LIMIT_CLAUSES",
    "WriterClause",
    "applied_cosine_limit",
    "base_clauses",
    "check_offered_held_figures",
    "check_saved_prompt_contract",
    "check_writer_contract",
    "classify_prompt_drift",
    "clause_gate_id",
    "clauses_for",
    "clear_cosine_probe_cache",
    "cosine_rule_values",
    "offered_lines",
    "prompt_plain_text",
]
