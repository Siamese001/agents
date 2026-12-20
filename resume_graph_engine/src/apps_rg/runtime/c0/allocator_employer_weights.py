"""The allocator's employer- and role-episode-specific constants, read from one config file.

``apps_rg/config/allocator_employer_weights.json`` owns every hand-set number the C0 allocator
used to carry as code literals: the per-archetype role-episode boosts and their trigger words,
the forward-deployed-engineering boosts, the selector-profile to archetype map, the early-career
track ladders by profile, and the metric alignment boosts (the IBM joint-revenue +0.5). The values
were moved unchanged; they only rank candidates the graph already authorizes, so nothing here adds
evidence or bypasses section eligibility.

The loader fails closed: a missing file, a schema mismatch, or a malformed entry raises
``AllocatorEmployerWeightsError`` instead of allocating with silent defaults. Shape alone is not
enough (NEW-6: a boost for a role episode no bundle defines, a -1e9 weight and a negative section
boost all loaded), so every entry is also checked against what it refers to and against its range:

* every role-episode id is a ``role_episode_bundle_id`` in ``fact_inventory/*_role_episode_bundles.json``,
  and an id listed for one section (``fde_section_roots``) is a bundle eligible for that section;
* every section id is a canonical visible section, every profile a selector profile
  (``mandate_routing_engine.SELECTOR_EMPLOYER_WEIGHTS``), every early-career ladder entry an employer
  lane, and every metric boost names an approved metric outcome that a bundle eligible for the
  boost's section links;
* a role-episode boost (archetype, forward-deployed, and the forward-deployed section boost) lies in
  ``ROLE_EPISODE_BOOST_RANGE`` = (0, 4]: these boosts are added to a candidate's alignment, whose
  graph-derived part is about 0 to 2.65 (mean target alignment up to 1, a quantified metric 1.2, a
  selected node 0.45), so a boost may lift an episode the archetype favors but never by more than
  about 1.5 times every graph signal together; zero or a negative value would be a hidden penalty,
  and removing a candidate is section eligibility's job, not a weight's;
* a metric alignment boost lies in ``METRIC_ALIGNMENT_BOOST_RANGE`` = (0, 1], below the 1.2 a
  quantified metric earns, so a hand-set preference never outranks the proof itself;
* trigger words are lowercase and trimmed (they are matched against lowercased candidate text, so
  any other spelling can never match), and no object repeats a key and no list repeats an entry
  (JSON keeps the last duplicate key silently).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from apps_rg.config_root import get_apps_rg_config_root

ALLOCATOR_EMPLOYER_WEIGHTS_FILENAME = "allocator_employer_weights.json"
ALLOCATOR_EMPLOYER_WEIGHTS_SCHEMA = "allocator_employer_weights.v1"
# Inclusive upper bounds; the lower bound is exclusive (a boost is a positive preference).
ROLE_EPISODE_BOOST_RANGE: tuple[float, float] = (0.0, 4.0)
METRIC_ALIGNMENT_BOOST_RANGE: tuple[float, float] = (0.0, 1.0)


class AllocatorEmployerWeightsError(RuntimeError):
    """The allocator weights config is missing or malformed (the allocator does not run on defaults)."""


@dataclass(frozen=True)
class AllocatorReferenceData:
    """The live ids the weights config may name (read from the bundle graphs and the allocator registries)."""

    sections_by_role_episode: Mapping[str, frozenset[str]]
    metric_sections: Mapping[str, frozenset[str]]
    section_ids: frozenset[str]
    selector_profiles: frozenset[str]
    employer_lanes: frozenset[str]


def live_allocator_reference_data() -> AllocatorReferenceData:
    """The ids the shipped bundle graphs and allocator registries define today."""
    from apps_rg.runtime.c0.allocation.contracts_and_validation import (
        CANONICAL_VISIBLE_SECTIONS,
        EMPLOYER_LANE_BY_SECTION,
    )
    from apps_rg.runtime.c0.mandate_routing_engine import SELECTOR_EMPLOYER_WEIGHTS
    from apps_rg.runtime.sections.role_episode_bundle_registry import (
        ROLE_EPISODE_BUNDLE_DIR,
        load_role_episode_bundle_doc,
    )
    from apps_rg.runtime.sections.role_episode_metric_registry import approved_metric_outcome_ids_from_doc

    paths = sorted(Path(ROLE_EPISODE_BUNDLE_DIR).glob("*_role_episode_bundles.json"))
    if not paths:
        raise AllocatorEmployerWeightsError(f"{ROLE_EPISODE_BUNDLE_DIR}: no role-episode bundle graphs to check ids against")
    sections_by_root: dict[str, frozenset[str]] = {}
    metric_sections: dict[str, set[str]] = {}
    for bundle_path in paths:
        try:
            doc = load_role_episode_bundle_doc(bundle_path)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AllocatorEmployerWeightsError(f"{bundle_path}: unreadable bundle graph: {exc}") from exc
        approved = set(approved_metric_outcome_ids_from_doc(doc))
        for bundle in doc.get("bundles") or []:
            if not isinstance(bundle, Mapping):
                continue
            root_id = str(bundle.get("role_episode_bundle_id") or "").strip()
            sections = frozenset(str(s) for s in bundle.get("section_eligibility") or ())
            if root_id:
                sections_by_root[root_id] = sections
            for metric_id in bundle.get("linked_metric_outcome_ids") or ():
                if str(metric_id) in approved:
                    metric_sections.setdefault(str(metric_id), set()).update(sections)
    return AllocatorReferenceData(
        sections_by_role_episode=MappingProxyType(sections_by_root),
        metric_sections=MappingProxyType({k: frozenset(v) for k, v in metric_sections.items()}),
        section_ids=frozenset(CANONICAL_VISIBLE_SECTIONS),
        selector_profiles=frozenset(SELECTOR_EMPLOYER_WEIGHTS),
        employer_lanes=frozenset(EMPLOYER_LANE_BY_SECTION.values()),
    )


@dataclass(frozen=True)
class MetricAlignmentBoost:
    section_id: str
    metric_outcome_id: str
    target_role_profiles: frozenset[str]
    boost: float


@dataclass(frozen=True)
class AllocatorEmployerWeights:
    default_archetype: str
    profile_to_archetype: Mapping[str, str]
    archetype_root_boosts: Mapping[str, tuple[tuple[str, ...], Mapping[str, float]]]
    fde_archetype: str
    fde_root_boosts: Mapping[str, float]
    fde_section_root_boost: float
    fde_section_roots: Mapping[str, frozenset[str]]
    default_track1_candidates: tuple[str, ...]
    track1_candidates_by_profile: Mapping[str, tuple[str, ...]]
    metric_alignment_boosts: tuple[MetricAlignmentBoost, ...]

    def archetype_for_profile(self, profile: str) -> str:
        return self.profile_to_archetype.get(profile, self.default_archetype)

    def track1_candidates_for_profile(self, profile: str) -> tuple[str, ...]:
        return self.track1_candidates_by_profile.get(profile, self.default_track1_candidates)

    def metric_alignment_boost(self, *, section_id: str, metric_outcome_id: str, target_role_profile: str) -> float:
        """The summed boost the config grants this (section, metric, profile); 0.0 when none applies."""
        return sum(
            (
                rule.boost
                for rule in self.metric_alignment_boosts
                if rule.section_id == section_id
                and rule.metric_outcome_id == metric_outcome_id
                and target_role_profile in rule.target_role_profiles
            ),
            0.0,
        )


def default_allocator_employer_weights_path() -> Path:
    return get_apps_rg_config_root() / ALLOCATOR_EMPLOYER_WEIGHTS_FILENAME


def _fail(path: Path, reason: str) -> AllocatorEmployerWeightsError:
    return AllocatorEmployerWeightsError(f"{path}: {reason}")


def _text(path: Path, value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(path, f"{where} must be a non-empty string")
    return value


def _number(path: Path, value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise _fail(path, f"{where} must be a finite number")
    return float(value)


def _mapping(path: Path, value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise _fail(path, f"{where} must be a non-empty object")
    return value


def _texts(path: Path, value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise _fail(path, f"{where} must be a non-empty list")
    items = tuple(_text(path, item, f"{where}[{i}]") for i, item in enumerate(value))
    repeated = sorted({item for item in items if items.count(item) > 1})
    if repeated:
        raise _fail(path, f"{where} repeats {repeated}")
    return items


def _in_range(path: Path, value: float, bounds: tuple[float, float], where: str) -> float:
    low, high = bounds
    if not low < value <= high:
        raise _fail(path, f"{where} = {value} is outside the allowed range ({low}, {high}]")
    return value


def _boost(path: Path, value: Any, bounds: tuple[float, float], where: str) -> float:
    return _in_range(path, _number(path, value, where), bounds, where)


def _weights(path: Path, value: Any, where: str) -> Mapping[str, float]:
    raw = _mapping(path, value, where)
    return MappingProxyType(
        {_text(path, k, where): _boost(path, v, ROLE_EPISODE_BOOST_RANGE, f"{where}.{k}") for k, v in raw.items()}
    )


def _known(path: Path, value: str, known: frozenset[str] | Mapping[str, Any], what: str, where: str) -> str:
    if value not in known:
        raise _fail(path, f"{where} names {what} {value!r} that does not exist")
    return value


def _triggers(path: Path, value: Any, where: str) -> tuple[str, ...]:
    words = _texts(path, value, where)
    for i, word in enumerate(words):
        if word != word.strip().lower():
            raise _fail(path, f"{where}[{i}] = {word!r} must be lowercase and trimmed (it is matched against lowercased text)")
    return words


def _check_references(path: Path, weights: "AllocatorEmployerWeights", ref: AllocatorReferenceData) -> None:
    roots = ref.sections_by_role_episode
    for arch, (_, boosts) in weights.archetype_root_boosts.items():
        for root_id in boosts:
            _known(path, root_id, roots, "role episode", f"archetype_root_boosts.{arch}.root_boosts")
    for root_id in weights.fde_root_boosts:
        _known(path, root_id, roots, "role episode", "fde_root_boosts")
    for section_id, section_roots in weights.fde_section_roots.items():
        _known(path, section_id, ref.section_ids, "section", "fde_section_roots")
        for root_id in sorted(section_roots):
            _known(path, root_id, roots, "role episode", f"fde_section_roots.{section_id}")
            if section_id not in roots[root_id]:
                raise _fail(path, f"fde_section_roots.{section_id} names role episode {root_id!r} that is not eligible for {section_id}")
    for profile in weights.profile_to_archetype:
        _known(path, profile, ref.selector_profiles, "selector profile", "profile_to_archetype")
    for profile, lanes in weights.track1_candidates_by_profile.items():
        _known(path, profile, ref.selector_profiles, "selector profile", "track1_candidates_by_profile")
        for lane in lanes:
            _known(path, lane, ref.employer_lanes, "employer lane", f"track1_candidates_by_profile.{profile}")
    for lane in weights.default_track1_candidates:
        _known(path, lane, ref.employer_lanes, "employer lane", "default_track1_candidates")
    for i, rule in enumerate(weights.metric_alignment_boosts):
        where = f"metric_alignment_boosts[{i}]"
        _known(path, rule.section_id, ref.section_ids, "section", f"{where}.section_id")
        _known(path, rule.metric_outcome_id, ref.metric_sections, "approved linked metric outcome", f"{where}.metric_outcome_id")
        if rule.section_id not in ref.metric_sections[rule.metric_outcome_id]:
            raise _fail(path, f"{where} boosts {rule.metric_outcome_id!r} in {rule.section_id}, where no bundle linking it is eligible")
        for profile in sorted(rule.target_role_profiles):
            _known(path, profile, ref.selector_profiles, "selector profile", f"{where}.target_role_profiles")


def parse_allocator_employer_weights(
    doc: Any, *, path: Path, reference: AllocatorReferenceData | None = None
) -> AllocatorEmployerWeights:
    """Validate the config document and build the frozen weights (raises on any malformed entry).

    Every id is checked against ``reference`` (the live bundle graphs and registries when omitted).
    """
    root = _mapping(path, doc, "document")
    if root.get("schema_version") != ALLOCATOR_EMPLOYER_WEIGHTS_SCHEMA:
        raise _fail(path, f"schema_version must be {ALLOCATOR_EMPLOYER_WEIGHTS_SCHEMA!r}")
    archetypes = _mapping(path, root.get("archetype_root_boosts"), "archetype_root_boosts")
    archetype_root_boosts: dict[str, tuple[tuple[str, ...], Mapping[str, float]]] = {}
    for arch, entry in archetypes.items():
        body = _mapping(path, entry, f"archetype_root_boosts.{arch}")
        archetype_root_boosts[_text(path, arch, "archetype_root_boosts")] = (
            _triggers(path, body.get("triggers"), f"archetype_root_boosts.{arch}.triggers"),
            _weights(path, body.get("root_boosts"), f"archetype_root_boosts.{arch}.root_boosts"),
        )
    profile_to_archetype = {
        _text(path, k, "profile_to_archetype"): _text(path, v, f"profile_to_archetype.{k}")
        for k, v in _mapping(path, root.get("profile_to_archetype"), "profile_to_archetype").items()
    }
    default_archetype = _text(path, root.get("default_archetype"), "default_archetype")
    fde_archetype = _text(path, root.get("fde_archetype"), "fde_archetype")
    for where, arch in (("default_archetype", default_archetype), ("fde_archetype", fde_archetype), *(
        (f"profile_to_archetype.{k}", v) for k, v in profile_to_archetype.items()
    )):
        if arch not in archetype_root_boosts:
            raise _fail(path, f"{where} names archetype {arch!r} that archetype_root_boosts does not define")
    fde_section_roots = {
        _text(path, k, "fde_section_roots"): frozenset(_texts(path, v, f"fde_section_roots.{k}"))
        for k, v in _mapping(path, root.get("fde_section_roots"), "fde_section_roots").items()
    }
    track1 = {
        _text(path, k, "track1_candidates_by_profile"): _texts(path, v, f"track1_candidates_by_profile.{k}")
        for k, v in _mapping(path, root.get("track1_candidates_by_profile"), "track1_candidates_by_profile").items()
    }
    raw_boosts = root.get("metric_alignment_boosts")
    if not isinstance(raw_boosts, list):
        raise _fail(path, "metric_alignment_boosts must be a list")
    metric_boosts = []
    for i, entry in enumerate(raw_boosts):
        body = _mapping(path, entry, f"metric_alignment_boosts[{i}]")
        metric_boosts.append(
            MetricAlignmentBoost(
                section_id=_text(path, body.get("section_id"), f"metric_alignment_boosts[{i}].section_id"),
                metric_outcome_id=_text(path, body.get("metric_outcome_id"), f"metric_alignment_boosts[{i}].metric_outcome_id"),
                target_role_profiles=frozenset(
                    _texts(path, body.get("target_role_profiles"), f"metric_alignment_boosts[{i}].target_role_profiles")
                ),
                boost=_boost(path, body.get("boost"), METRIC_ALIGNMENT_BOOST_RANGE, f"metric_alignment_boosts[{i}].boost"),
            )
        )
    weights = AllocatorEmployerWeights(
        default_archetype=default_archetype,
        profile_to_archetype=MappingProxyType(profile_to_archetype),
        archetype_root_boosts=MappingProxyType(archetype_root_boosts),
        fde_archetype=fde_archetype,
        fde_root_boosts=_weights(path, root.get("fde_root_boosts"), "fde_root_boosts"),
        fde_section_root_boost=_boost(path, root.get("fde_section_root_boost"), ROLE_EPISODE_BOOST_RANGE, "fde_section_root_boost"),
        fde_section_roots=MappingProxyType(fde_section_roots),
        default_track1_candidates=_texts(path, root.get("default_track1_candidates"), "default_track1_candidates"),
        track1_candidates_by_profile=MappingProxyType(track1),
        metric_alignment_boosts=tuple(metric_boosts),
    )
    _check_references(path, weights, reference if reference is not None else live_allocator_reference_data())
    return weights


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ValueError(f"repeated keys {repeated}")
    return dict(pairs)


def load_allocator_employer_weights_from(path: Path) -> AllocatorEmployerWeights:
    path = Path(path)
    if not path.is_file():
        raise _fail(path, "allocator weights config is missing")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (OSError, UnicodeDecodeError, ValueError) as exc:  # JSONDecodeError and repeated keys are ValueErrors
        raise _fail(path, f"allocator weights config is unreadable: {exc}") from exc
    return parse_allocator_employer_weights(doc, path=path)


@lru_cache(maxsize=1)
def allocator_employer_weights() -> AllocatorEmployerWeights:
    """The allocator's weights from the shipped config (cached; fails closed when missing or malformed)."""
    return load_allocator_employer_weights_from(default_allocator_employer_weights_path())


__all__ = [
    "ALLOCATOR_EMPLOYER_WEIGHTS_FILENAME",
    "ALLOCATOR_EMPLOYER_WEIGHTS_SCHEMA",
    "AllocatorEmployerWeights",
    "AllocatorEmployerWeightsError",
    "AllocatorReferenceData",
    "METRIC_ALIGNMENT_BOOST_RANGE",
    "MetricAlignmentBoost",
    "ROLE_EPISODE_BOOST_RANGE",
    "allocator_employer_weights",
    "default_allocator_employer_weights_path",
    "live_allocator_reference_data",
    "load_allocator_employer_weights_from",
    "parse_allocator_employer_weights",
]
