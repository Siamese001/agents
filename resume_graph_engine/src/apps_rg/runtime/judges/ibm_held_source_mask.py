"""Masks the held IBM figures in any evidence that comes from IBM work.

The IBM sections may not state 25, 30, 35, 40 or 50 percent, or $15M, and their own packets always hid them. The
same source sentences also reach the Skills, headline, summary and whole-resume packets, which showed the held
30 percent to writers and judges. Two rules decide, and neither is the number alone:

* everything shown for an IBM section is masked, whatever id it carries (``section_id``);
* elsewhere, a row or text is masked by whose work its source is. A fact, role episode or metric names its
  employer. A skill has the employers of the facts and role episodes it is bound to. Any other id is read by the
  employer word in it ("exp_ibm_001").

A source that belongs to IBM and another employer, or that nothing here knows, is masked too, except a figure
only the other employer's own verified text states: another employer's 30 percent stays. In another employer's own
section a joint source ("IBM / Unify Consulting") hides no sentence that employer's own verified text holds. A text with no source at
all is masked when it is IBM's sentence.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any, NamedTuple

from apps_rg.runtime.contracts.metric_lexical_primitives import (
    IBM_HELD_FIGURE_PLACEHOLDER,
    ibm_held_figure_patterns,
    redact_ibm_held_figures,
    scan_ibm_held_figures,
)

IBM_EMPLOYER = "IBM"
IBM_SECTION_PREFIX = "ibm_"
# The keys a row names its source with, most specific first.
_SOURCE_KEYS: tuple[str, ...] = (
    "fact_id",
    "source_fact_id",
    "candidate_fact_id",
    "metric_outcome_id",
    "metric_id",
    "root_id",
    "role_episode_bundle_id",
    "skill_id",
)
# The same sources as lists, read when no single id settles the row.
_SOURCE_LIST_KEYS: tuple[str, ...] = ("source_fact_ids", "fact_ids", "linked_source_fact_ids", "skill_ids", "graph_skill_node_ids")
_EMPLOYER_KEYS: tuple[str, ...] = ("employer", "source_employment", "company", "employer_lane")
# Ids and digests are matched on, never read as evidence.
_ID_SUFFIXES: tuple[str, ...] = ("_id", "_ids", "_digest", "_ref", "_refs", "_hash", "_sha256")
_WORD_RE = re.compile(r"[a-z]+")
# Fewer words than this say nothing about whose sentence a text is ("30%").
_MIN_MATCHED_WORDS = 4


def _texts(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9$%.]+", text.lower())).rstrip(".")


class _Inventory(NamedTuple):
    employers: dict[str, frozenset[bool]]  # source id -> is it IBM's, for each employer it names (empty: none known)
    texts: dict[str, str]  # source id -> every text it holds
    bound: dict[str, frozenset[str]]  # skill id -> the facts and role episodes it is bound to
    words: dict[str, bool]  # the employer word an id carries -> is it IBM


def _employers(name: Any, words: Mapping[str, bool], known: Mapping[str, bool]) -> frozenset[bool]:
    """Is it IBM's, for each employer ``name`` lists ("IBM / Unify Consulting"); empty for "Multiple"."""
    found: set[bool] = set()
    for part in str(name or "").split("/"):
        first = _WORD_RE.findall(part.lower())[:1]
        owner = known.get(part.strip()) if part.strip() in known else words.get(first[0]) if first else None
        if owner is not None:
            found.add(owner)
    return frozenset(found)


@lru_cache(maxsize=1)
def _known_employers() -> tuple[dict[str, bool], dict[str, bool]]:
    from apps_rg.runtime.sections.role_episode_bundle_registry import role_episode_bundles_by_id

    names: dict[str, bool] = {}
    words: dict[str, bool] = {}
    for bundle_id, bundle in role_episode_bundles_by_id().items():
        employer = str(bundle.get("employer") or "")
        names[employer] = words[bundle_id.split("_")[1]] = employer == IBM_EMPLOYER
    return names, words


@lru_cache(maxsize=1)
def _inventory() -> _Inventory:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
    from apps_rg.fact_inventory.candidate_fact_ledger import load_master_candidate_fact_ledger
    from apps_rg.runtime.sections.role_episode_bundle_registry import role_episode_bundles_by_id
    from apps_rg.runtime.sections.role_episode_metric_registry import role_episode_metric_nodes_by_id

    names, words = _known_employers()
    employers: dict[str, frozenset[bool]] = {}
    texts: dict[str, str] = {}
    bound: dict[str, set[str]] = {}

    def know(source: str, employer: Any, row: Any) -> None:
        employers[source] = _employers(employer, words, names)
        texts[source] = " | ".join(_key(text) for text in _texts(row))

    for row in load_master_candidate_fact_ledger()["candidate_facts"]:
        know(str(row.get("candidate_fact_id") or ""), row.get("company"), row)
    metrics = role_episode_metric_nodes_by_id()
    for bundle_id, bundle in role_episode_bundles_by_id().items():
        know(bundle_id, bundle.get("employer"), bundle)
        for metric_id in map(str, bundle.get("linked_metric_outcome_ids") or ()):
            know(metric_id, bundle.get("employer"), metrics.get(metric_id) or {})
        for skill_id in map(str, bundle.get("graph_skill_node_ids") or ()):
            bound.setdefault(skill_id, set()).add(bundle_id)
    for row in load_augmented_skills_graph().get("skill_rows") or ():
        if isinstance(row, Mapping):
            bound.setdefault(str(row.get("skill_id") or ""), set()).update(map(str, row.get("fact_id_links") or ()))
    return _Inventory(employers, texts, {skill: frozenset(sources) for skill, sources in bound.items() if sources}, words)


@lru_cache(maxsize=8192)
def _owners(source_id: str) -> tuple[frozenset[bool | None], frozenset[str]]:
    """``(is it IBM's, for each owner of the named sources, the sources resolved)``.

    ``source_id`` may list several ids. None stands for a bound source whose employer is not settled.
    """
    inventory = _inventory()
    found: set[bool | None] = set()
    resolved: set[str] = set()
    for part in filter(None, (p.strip() for p in source_id.split(","))):
        # "ibm_bullets:bul_ibm_002" is slot bul_ibm_002; "competencies:skill:19" names no source.
        sources = inventory.bound.get(part) or {part if part in inventory.employers else part.rsplit(":", 1)[-1]}
        for source in sources:
            owners = inventory.employers.get(source)
            if owners is None:
                named = {inventory.words[w] for w in _WORD_RE.findall(source.lower()) if w in inventory.words}
                owners = frozenset({True}) if True in named else frozenset(named)
            if owners:
                resolved.add(source)
            found |= owners or ({None} if part in inventory.bound else set())
    return frozenset(found), frozenset(resolved)


def states_ibm_work(source_id: str) -> bool | None:
    """Whether ``source_id`` is IBM evidence (None when it is not settled: no known owner, or IBM and another)."""
    owners, _ = _owners(str(source_id or "").strip())
    return next(iter(owners)) if len(owners) == 1 else None


@lru_cache(maxsize=2)
def _employer_text(ibm: bool) -> str:
    inventory = _inventory()
    return " | ".join(text for source, text in inventory.texts.items() if inventory.employers[source] == {ibm})


def _is_another_employers(section_id: str) -> bool:
    """Whether ``section_id`` is a role section of an employer other than IBM ("unify_bullets")."""
    return _known_employers()[1].get(section_id.split("_", 1)[0]) is False


def _mask(text: str, source_id: str, section_id: str = "") -> str:
    """``text`` with its held figures masked, unless its source or its own words are another employer's."""
    held = scan_ibm_held_figures(text)
    if not held:
        return text
    owners, resolved = _owners(source_id)
    if owners == {False}:
        return text
    if owners == {True}:
        return redact_ibm_held_figures(text)
    key = _key(text)
    quoted = len(key.split()) >= _MIN_MATCHED_WORDS
    if not source_id:  # nothing says whose work it is but the words themselves
        return redact_ibm_held_figures(text) if quoted and key in _employer_text(True) else text
    if not owners:
        return text if quoted and key in _employer_text(False) else redact_ibm_held_figures(text)
    if quoted and _is_another_employers(section_id) and key in _employer_text(False):
        return text
    inventory = _inventory()
    ours, others = (
        " | ".join(inventory.texts.get(s, "") for s in sorted(resolved) if inventory.employers.get(s) == {ibm})
        for ibm in (True, False)
    )
    if quoted and key in others and key not in ours:
        return text
    out = text
    for figure, pattern in ibm_held_figure_patterns():
        if figure in held and (pattern.search(ours) or not pattern.search(others)):
            out = pattern.sub(IBM_HELD_FIGURE_PLACEHOLDER, out)
    return out


def _row_source(row: Mapping[str, Any], inherited: str) -> str:
    """The id that says whose work ``row`` is: the first of its ids with one owner, else its employer, else the
    first id it names, else the row around it."""
    ids = [str(row[key]) for key in _SOURCE_KEYS if row.get(key)]
    ids += [", ".join(map(str, row[key])) for key in _SOURCE_LIST_KEYS if row.get(key) and isinstance(row[key], (list, tuple))]
    for source in ids:
        if states_ibm_work(source) is not None:
            return source
    names, words = _known_employers()
    for key in _EMPLOYER_KEYS:
        if len(owner := _employers(row.get(key), words, names)) == 1:
            return next(f"reb_{word}" for word, ibm in words.items() if ibm in owner)
    return next((source for source in ids if _owners(source)[0]), ids[0] if ids else inherited)


def mask_ibm_held_figures(evidence: Any, *, source_id: str = "", section_id: str = "") -> Any:
    """``evidence`` (text, a row, or a packet of rows) with each held figure masked where the work is IBM's.

    ``source_id`` names the source of a bare text or of a list of texts, ``section_id`` the section the evidence is
    shown for: in an IBM section every text is masked. A row inside a row follows its own source when it names
    one, else the row around it.
    """
    if isinstance(evidence, str):
        if section_id.startswith(IBM_SECTION_PREFIX):
            return redact_ibm_held_figures(evidence)
        return _mask(evidence, source_id, section_id)
    if isinstance(evidence, Mapping):
        source = _row_source(evidence, source_id)
        out: dict[Any, Any] = {}
        for key, value in evidence.items():
            name = str(key)
            if name.endswith(_ID_SUFFIXES):
                out[key] = value
                continue
            out[key] = mask_ibm_held_figures(value, source_id=name if _owners(name)[0] else source, section_id=section_id)
        return out
    if isinstance(evidence, (list, tuple)):
        return [mask_ibm_held_figures(item, source_id=source_id, section_id=section_id) for item in evidence]
    return evidence


__all__ = ["IBM_EMPLOYER", "mask_ibm_held_figures", "states_ibm_work"]
