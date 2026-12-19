"""X2 gate ids that name their rule, and the retired ids saved runs still record (one alias map).

A gate id names the rule it checks, never the value the rule applies today: the value is the gate's
``threshold`` and the constant the check reads. Ids that embedded a value went stale when the value
moved, or counted one check twice:

* ``x2_v2_sentence_band_3_to_4`` checked 4 to 5 sentences (``executive_summary_v2.x2_invariants``);
* ``x2_v2_visual_char_band_420_to_680`` checked 520 to 980 characters;
* ``x2_exec_summary_sentence_band_3_to_4`` checked 4 to 5 sentences (the v1 executive summary gates);
* ``x2_headline_word_count_10_to_13`` checked 10 to 14 words;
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
IBM_BULLET_COUNT_GATE_ID = "x2_ibm_bullet_count"
UNIFY_BULLET_COUNT_GATE_ID = "x2_unify_bullet_count"

RETIRED_GATE_ID_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "x2_v2_sentence_band_3_to_4": EXEC_SUMMARY_V2_SENTENCE_BAND_GATE_ID,
        "x2_v2_visual_char_band_420_to_680": EXEC_SUMMARY_V2_VISUAL_CHAR_BAND_GATE_ID,
        "x2_exec_summary_sentence_band_3_to_4": EXEC_SUMMARY_SENTENCE_BAND_GATE_ID,
        "x2_headline_word_count_10_to_13": HEADLINE_WORD_COUNT_GATE_ID,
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


def canonical_gate_rows(gates: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Gate rows with every id mapped to today's; a later row whose id maps to one already seen is
    dropped (a saved IBM draft recorded its count twice, under two ids, for one check)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for gate in gates:
        if not isinstance(gate, Mapping):
            continue
        row = dict(gate)
        gid = canonical_gate_id(str(row.get("gate_id") or ""))
        if gid:
            if gid in seen:
                continue
            seen.add(gid)
            row["gate_id"] = gid
        out.append(row)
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
    "within_section_bullet_overlap_gate_id",
]
