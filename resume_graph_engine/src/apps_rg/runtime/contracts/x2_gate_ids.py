"""X2 gate ids that name their rule, and the retired ids saved runs still record (one alias map).

A gate id names the rule it checks, never the value the rule applies today: the value is the gate's
``threshold`` and the constant the check reads. Ids that embedded a value went stale when the value
moved, or counted one check twice:

* ``x2_v2_sentence_band_3_to_4`` checked 4 to 5 sentences (``executive_summary_v2.x2_invariants``);
* ``x2_v2_visual_char_band_420_to_680`` checked 520 to 980 characters;
* ``x2_exec_summary_sentence_band_3_to_4`` checked 4 to 5 sentences (the v1 executive summary gates);
* ``x2_headline_word_count_10_to_13`` checked 10 to 14 words, today 8 to 10;
* ``x2_headline_pipe_four_segments`` checked four segments, today three;
* ``x2_unify_bullet_count_6`` checked the allocated Unify count, whatever it was;
* ``x2_ibm_bullet_count_<n>`` was emitted with ``x2_ibm_bullet_count_5`` whenever the allocated IBM
  count was not 5, so one failure counted as two;
* ``x2_<lane>_within_section_bullet_cosine_similarity``, ``x2_<lane>_narrative_bullet_cosine_similarity``
  and the shared ``x2_within_section_bullet_cosine_similarity`` / ``x2_narrative_bullet_cosine_similarity``
  / ``x2_exec_summary_bullet_cosine_similarity`` pass and fail on the whole overlap report (a shared opener, a repeated figure, a repeated signature
  term, a phrase echo or a cosine), so they are ``..._overlap`` gates and their detail names the failing
  channel (``quality/overlap_engine.overlap_channel``).

Each is now emitted once under the id below. Validators keep the id as a string literal in their
``add(...)`` call (``section_x2_x1d_contract`` reads those literals); this module is the one place
that maps retired ids to today's. Saved runs keep the retired ids in ``x2_gate_outputs.json`` and
``failed_gate_ids`` and are never rewritten: readers that replay or compare saved runs (the model-free
preflight) pass every id through ``canonical_gate_id``.
"""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import Any, Iterable, Mapping

EXEC_SUMMARY_V2_SENTENCE_BAND_GATE_ID = "x2_v2_sentence_band"
EXEC_SUMMARY_V2_VISUAL_CHAR_BAND_GATE_ID = "x2_v2_visual_char_band"
EXEC_SUMMARY_SENTENCE_BAND_GATE_ID = "x2_exec_summary_sentence_band"
HEADLINE_WORD_COUNT_GATE_ID = "x2_headline_word_count"
HEADLINE_PIPE_SEGMENTS_GATE_ID = "x2_headline_pipe_segments"
IBM_BULLET_COUNT_GATE_ID = "x2_ibm_bullet_count"
UNIFY_BULLET_COUNT_GATE_ID = "x2_unify_bullet_count"

RETIRED_GATE_ID_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "x2_v2_sentence_band_3_to_4": EXEC_SUMMARY_V2_SENTENCE_BAND_GATE_ID,
        "x2_v2_visual_char_band_420_to_680": EXEC_SUMMARY_V2_VISUAL_CHAR_BAND_GATE_ID,
        "x2_exec_summary_sentence_band_3_to_4": EXEC_SUMMARY_SENTENCE_BAND_GATE_ID,
        "x2_headline_word_count_10_to_13": HEADLINE_WORD_COUNT_GATE_ID,
        "x2_headline_pipe_four_segments": HEADLINE_PIPE_SEGMENTS_GATE_ID,
        "x2_unify_bullet_count_6": UNIFY_BULLET_COUNT_GATE_ID,
        "x2_ibm_bullet_count_5": IBM_BULLET_COUNT_GATE_ID,
        "x2_within_section_bullet_cosine_similarity": "x2_within_section_bullet_overlap",
        "x2_narrative_bullet_cosine_similarity": "x2_narrative_bullet_overlap",
        "x2_exec_summary_bullet_cosine_similarity": "x2_exec_summary_bullet_overlap",
    }
)

# The IBM and Unify count gates once carried the allocated count in the id (``x2_ibm_bullet_count_4``);
# any count maps to the one id. Role-episode lanes (``x2_slalom_bullets_bullet_count_<n>``) are not retired.
_RETIRED_COUNT_ID_RE = re.compile(rf"^({re.escape(IBM_BULLET_COUNT_GATE_ID)}|{re.escape(UNIFY_BULLET_COUNT_GATE_ID)})_\d+$")


# Overlap gates once named for one channel (cosine) of the several they fail on; any lane prefix.
_RETIRED_COSINE_OVERLAP_ID_RE = re.compile(r"^(x2_(?:[a-z0-9_]+_)?(?:within_section_bullet|narrative_bullet))_cosine_similarity$")
OVERLAP_GATE_SUFFIX = "_overlap"


def within_section_bullet_overlap_gate_id(section_id: str | None = None) -> str:
    """The bullets-vs-bullets overlap gate (lane-prefixed for the role-episode lanes)."""
    return f"x2_{section_id}_within_section_bullet{OVERLAP_GATE_SUFFIX}" if section_id else f"x2_within_section_bullet{OVERLAP_GATE_SUFFIX}"


def narrative_bullet_overlap_gate_id(section_id: str | None = None) -> str:
    """The narrative-vs-companion-bullets overlap gate (lane-prefixed for the role-episode lanes)."""
    return f"x2_{section_id}_narrative_bullet{OVERLAP_GATE_SUFFIX}" if section_id else f"x2_narrative_bullet{OVERLAP_GATE_SUFFIX}"


def _regex_retired(gate_id: str) -> bool:
    return bool(_RETIRED_COUNT_ID_RE.match(gate_id) or _RETIRED_COSINE_OVERLAP_ID_RE.match(gate_id))


def validate_retired_aliases(aliases: Mapping[str, str]) -> None:
    """An alias retires an id: it maps one retired id to the one id that replaced it.

    Fails (ValueError) when an alias maps an id to itself, when its target is itself retired (an alias
    chain, or a target the retired-id patterns rewrite again), or when two ids would canonicalise in a
    loop. A key that a live lane still emits is the other half of the rule; it needs the lanes, so it
    is checked by the drift audit (``section_x2_x1d_contract``, ``alias_key_emitted_by_live_lane``) and
    by the model-free preflight on every replayed draft (``retired_gate_id_emitted``).
    """
    problems: list[str] = []
    for retired, today in aliases.items():
        if not retired.startswith("x2_") or not today.startswith("x2_"):
            problems.append(f"{retired!r} -> {today!r}: both ids must be x2 gate ids")
        if retired == today:
            problems.append(f"{retired!r} maps to itself")
        if today in aliases:
            problems.append(f"{retired!r} -> {today!r} chains: the target is itself retired")
        if _regex_retired(today):
            problems.append(f"{retired!r} -> {today!r}: the target has a retired shape")
    if problems:
        raise ValueError("RETIRED_GATE_ID_ALIASES is not a map of retired ids: " + "; ".join(problems))


validate_retired_aliases(RETIRED_GATE_ID_ALIASES)


def canonical_gate_id(gate_id: str) -> str:
    """Today's id for ``gate_id`` (itself when it was never retired)."""
    gid = str(gate_id or "")
    if gid in RETIRED_GATE_ID_ALIASES:
        return RETIRED_GATE_ID_ALIASES[gid]
    match = _RETIRED_COUNT_ID_RE.match(gid)
    if match:
        return match.group(1)
    match = _RETIRED_COSINE_OVERLAP_ID_RE.match(gid)
    return f"{match.group(1)}{OVERLAP_GATE_SUFFIX}" if match else gid


def is_retired_gate_id(gate_id: str) -> bool:
    return canonical_gate_id(gate_id) != str(gate_id or "")


def _row_passed(row: Mapping[str, Any]) -> bool:
    return bool(row.get("pass", row.get("passed")))


def canonical_gate_rows(gates: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Gate rows with every id mapped to today's, one row per id (a saved IBM draft recorded its count
    twice, under two ids, for one check).

    Rows that map to one id merge fail-closed: the first failing row wins, so an alias can never turn a
    failing gate into a passing one by dropping it behind a passing row with the target id. The kept
    row lists every raw id it stands for under ``canonical_from`` when it merged more than one.
    """
    out: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    raw_ids: dict[str, list[str]] = {}
    for gate in gates:
        if not isinstance(gate, Mapping):
            continue
        row = dict(gate)
        raw = str(row.get("gate_id") or "")
        gid = canonical_gate_id(raw)
        if not gid:
            out.append(row)
            continue
        row["gate_id"] = gid
        if gid not in index:
            index[gid] = len(out)
            raw_ids[gid] = [raw]
            out.append(row)
            continue
        raw_ids[gid].append(raw)
        if _row_passed(out[index[gid]]) and not _row_passed(row):
            out[index[gid]] = row
    for gid, position in index.items():
        if len(set(raw_ids[gid])) > 1:
            out[position] = {**out[position], "canonical_from": sorted(set(raw_ids[gid]))}
    return out


__all__ = [
    "EXEC_SUMMARY_SENTENCE_BAND_GATE_ID",
    "EXEC_SUMMARY_V2_SENTENCE_BAND_GATE_ID",
    "EXEC_SUMMARY_V2_VISUAL_CHAR_BAND_GATE_ID",
    "HEADLINE_WORD_COUNT_GATE_ID",
    "IBM_BULLET_COUNT_GATE_ID",
    "RETIRED_GATE_ID_ALIASES",
    "UNIFY_BULLET_COUNT_GATE_ID",
    "canonical_gate_id",
    "canonical_gate_rows",
    "is_retired_gate_id",
    "narrative_bullet_overlap_gate_id",
    "validate_retired_aliases",
    "within_section_bullet_overlap_gate_id",
]
