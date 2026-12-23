"""Masks the held IBM figures in any evidence that comes from IBM work.

The IBM sections may not state 25, 30, 35, 40 or 50 percent, or $15M, and their own packets always hid them. The
same source sentences also reach the Skills, headline, summary and whole-resume packets, which showed the held
30 percent to writers and judges. What is masked is decided by whose work a row states, never by the number:
another employer's 30 percent stays.
"""
from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from apps_rg.runtime.contracts.metric_lexical_primitives import redact_ibm_held_figures

IBM_EMPLOYER = "IBM"
# The keys a row names its source with, most specific first.
_SOURCE_KEYS: tuple[str, ...] = (
    "fact_id",
    "source_fact_id",
    "candidate_fact_id",
    "metric_outcome_id",
    "metric_id",
    "root_id",
    "role_episode_bundle_id",
)
_EMPLOYER_KEYS: tuple[str, ...] = ("employer", "source_employment", "company")
# Ids and digests are matched on, never read as evidence.
_ID_SUFFIXES: tuple[str, ...] = ("_id", "_ids", "_digest", "_ref", "_refs", "_hash", "_sha256")


def _is_ibm(employer: Any) -> bool:
    return IBM_EMPLOYER in {part.strip() for part in str(employer or "").split("/")}


@lru_cache(maxsize=1)
def _ibm_by_source() -> dict[str, bool]:
    """Every fact, role episode and metric id that names its employer -> whether IBM is (one of) them."""
    from apps_rg.fact_inventory.candidate_fact_ledger import load_master_candidate_fact_ledger
    from apps_rg.runtime.sections.role_episode_bundle_registry import role_episode_bundles_by_id

    found = {
        str(row.get("candidate_fact_id") or ""): _is_ibm(row.get("company"))
        for row in load_master_candidate_fact_ledger()["candidate_facts"]
    }
    for bundle_id, bundle in role_episode_bundles_by_id().items():
        for source in (bundle_id, *(bundle.get("linked_metric_outcome_ids") or ())):
            found[str(source)] = _is_ibm(bundle.get("employer"))
    return found


def states_ibm_work(source_id: str) -> bool | None:
    """Whether ``source_id`` is IBM evidence (None when the id names no employer this inventory knows)."""
    source = str(source_id or "").strip()
    if source.startswith("bul_"):
        return source.startswith("bul_ibm_")
    return _ibm_by_source().get(source)


def _row_is_ibm(row: Mapping[str, Any], inherited: bool) -> bool:
    for key in _SOURCE_KEYS:
        known = states_ibm_work(str(row.get(key) or ""))
        if known is not None:
            return known
    for key in _EMPLOYER_KEYS:
        if row.get(key):
            return _is_ibm(row[key])
    return inherited


def mask_ibm_held_figures(evidence: Any, *, source_id: str = "", _ibm: bool = False, _slot: str = "") -> Any:
    """``evidence`` (text, a row, or a packet of rows) with each held figure masked where the work is IBM's.

    ``source_id`` names the source of a bare text or of a list of texts. A row inside a row follows its own
    source when it names one, else the row around it.
    """
    if source_id:
        _ibm, _slot = bool(states_ibm_work(source_id)), source_id
    if isinstance(evidence, str):
        return redact_ibm_held_figures(evidence, slot_id=_slot) if _ibm else evidence
    if isinstance(evidence, Mapping):
        ibm = _row_is_ibm(evidence, _ibm)
        slot = str(evidence.get("fact_id") or _slot)
        out: dict[Any, Any] = {}
        for key, value in evidence.items():
            name = str(key)
            if name.endswith(_ID_SUFFIXES):
                out[key] = value
                continue
            known = states_ibm_work(name)
            out[key] = mask_ibm_held_figures(value, _ibm=ibm if known is None else known, _slot=slot if known is None else name)
        return out
    if isinstance(evidence, (list, tuple)):
        return [mask_ibm_held_figures(item, _ibm=_ibm, _slot=_slot) for item in evidence]
    return evidence


__all__ = ["IBM_EMPLOYER", "mask_ibm_held_figures", "states_ibm_work"]
