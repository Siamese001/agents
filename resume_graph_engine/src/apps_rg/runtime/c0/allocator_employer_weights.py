"""The allocator's employer- and role-episode-specific constants, read from one config file.

``apps_rg/config/allocator_employer_weights.json`` owns every hand-set number the C0 allocator
used to carry as code literals: the per-archetype role-episode boosts and their trigger words,
the forward-deployed-engineering boosts, the selector-profile to archetype map, the early-career
track ladders by profile, and the metric alignment boosts (the IBM joint-revenue +0.5). The values
were moved unchanged; they only rank candidates the graph already authorizes, so nothing here adds
evidence or bypasses section eligibility.

The loader fails closed: a missing file, a schema mismatch, or a malformed entry raises
``AllocatorEmployerWeightsError`` instead of allocating with silent defaults.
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


class AllocatorEmployerWeightsError(RuntimeError):
    """The allocator weights config is missing or malformed (the allocator does not run on defaults)."""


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
    return tuple(_text(path, item, f"{where}[{i}]") for i, item in enumerate(value))


def _weights(path: Path, value: Any, where: str) -> Mapping[str, float]:
    raw = _mapping(path, value, where)
    return MappingProxyType({_text(path, k, where): _number(path, v, f"{where}.{k}") for k, v in raw.items()})


def parse_allocator_employer_weights(doc: Any, *, path: Path) -> AllocatorEmployerWeights:
    """Validate the config document and build the frozen weights (raises on any malformed entry)."""
    root = _mapping(path, doc, "document")
    if root.get("schema_version") != ALLOCATOR_EMPLOYER_WEIGHTS_SCHEMA:
        raise _fail(path, f"schema_version must be {ALLOCATOR_EMPLOYER_WEIGHTS_SCHEMA!r}")
    archetypes = _mapping(path, root.get("archetype_root_boosts"), "archetype_root_boosts")
    archetype_root_boosts: dict[str, tuple[tuple[str, ...], Mapping[str, float]]] = {}
    for arch, entry in archetypes.items():
        body = _mapping(path, entry, f"archetype_root_boosts.{arch}")
        archetype_root_boosts[_text(path, arch, "archetype_root_boosts")] = (
            _texts(path, body.get("triggers"), f"archetype_root_boosts.{arch}.triggers"),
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
                boost=_number(path, body.get("boost"), f"metric_alignment_boosts[{i}].boost"),
            )
        )
    return AllocatorEmployerWeights(
        default_archetype=default_archetype,
        profile_to_archetype=MappingProxyType(profile_to_archetype),
        archetype_root_boosts=MappingProxyType(archetype_root_boosts),
        fde_archetype=fde_archetype,
        fde_root_boosts=_weights(path, root.get("fde_root_boosts"), "fde_root_boosts"),
        fde_section_root_boost=_number(path, root.get("fde_section_root_boost"), "fde_section_root_boost"),
        fde_section_roots=MappingProxyType(fde_section_roots),
        default_track1_candidates=_texts(path, root.get("default_track1_candidates"), "default_track1_candidates"),
        track1_candidates_by_profile=MappingProxyType(track1),
        metric_alignment_boosts=tuple(metric_boosts),
    )


def load_allocator_employer_weights_from(path: Path) -> AllocatorEmployerWeights:
    path = Path(path)
    if not path.is_file():
        raise _fail(path, "allocator weights config is missing")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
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
    "MetricAlignmentBoost",
    "allocator_employer_weights",
    "default_allocator_employer_weights_path",
    "load_allocator_employer_weights_from",
    "parse_allocator_employer_weights",
]
