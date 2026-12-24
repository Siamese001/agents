"""Read the approved career records by path, for engines that may not import the resume engine.

What the candidate did, and every figure, comes from the career graph's role-episode records, never from
the base resume. The base resume supplies only the job behind a record: employer, title and dates. Each
record is matched to its job by employment id. The reader fails closed: a missing or broken file, job or
record raises :class:`CareerRecordError`. Nothing here imports ``apps_rg``, ``resume_engine`` or
``outreach_engine``.

A record is offered only when it is active and verified, and a result only when it is approved. IBM figures
the user holds never leave this module. ``claim_outcome`` is not read: it can hold writer instructions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Iterator, Mapping

from infrastructure.config.base_resume_reader import BaseResumeJob, held_figures_in, load_base_resume

CAREER_RECORD_SOURCE_PREFIX: Final[str] = "career_record:"

_RECORDS_REL: Final[Path] = Path("resume_graph_engine") / "src" / "apps_rg" / "fact_inventory"
_RECORDS_GLOB: Final[str] = "*_role_episode_bundles.json"
_EMPLOYMENT_NODE_PREFIX: Final[str] = "employment_"
# Same list as the resume engine's approved-result check; a test compares the two engines' output.
_BLOCKED_RESULT_SUPPORT: Final[frozenset[str]] = frozenset(
    {"quarantined_unverified_synthetic", "approved_by_graph_presence", "blocked"}
)


class CareerRecordError(RuntimeError):
    """The career records are missing, unreadable or do not hold what was asked for."""


class HeldCareerFigureError(CareerRecordError):
    """The record states a figure the user holds, so it may not be used."""


@dataclass(frozen=True)
class CareerRecord:
    record_id: str
    job: BaseResumeJob
    statement: str
    results: tuple[str, ...] = ()
    domain: str = ""

    @property
    def source_reference(self) -> str:
        return f"{CAREER_RECORD_SOURCE_PREFIX}{self.record_id}"


@dataclass(frozen=True)
class CareerRecords:
    records: tuple[CareerRecord, ...]
    held_record_ids: frozenset[str] = frozenset()

    def find(self, record_id: str) -> CareerRecord:
        """Return one record; held and unknown ids raise."""
        if record_id in self.held_record_ids:
            raise HeldCareerFigureError(f"Career record {record_id!r} states a figure the user holds.")
        for record in self.records:
            if record.record_id == record_id:
                return record
        raise CareerRecordError(f"The approved career records hold no record {record_id!r}.")


def _record_paths(repo_root: Path | None) -> tuple[Path, ...]:
    folder = (repo_root or Path(__file__).resolve().parents[2]).resolve() / _RECORDS_REL
    paths = tuple(sorted(folder.glob(_RECORDS_GLOB)))
    if not paths:
        raise CareerRecordError(f"No career records at {folder}.")
    return paths


def _read(path: Path) -> Mapping[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CareerRecordError(f"Cannot read the career records at {path}: {exc}") from exc
    if not isinstance(data, Mapping) or not isinstance(data.get("bundles"), list):
        raise CareerRecordError(f"The career records at {path} list no bundles.")
    return data


def _approved_results(data: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    nodes = data.get("metric_outcome_nodes") or {}
    rows = nodes.items() if isinstance(nodes, Mapping) else ((n.get("metric_outcome_id"), n) for n in nodes if isinstance(n, Mapping))
    for result_id, node in rows:
        if not isinstance(node, Mapping) or node.get("approved") is not True:
            continue
        text = str(node.get("metric") or "").strip()
        if text and str(node.get("support_level") or "").strip().lower() not in _BLOCKED_RESULT_SUPPORT:
            yield str(result_id), text


def _is_approved(bundle: Mapping[str, Any]) -> bool:
    return (
        str(bundle.get("activation_status") or "").strip().upper() == "ACTIVE_CONFIRMED"
        and str(bundle.get("support_level") or "").strip().lower().startswith("verified_")
    )


@lru_cache(maxsize=8)
def _load(files: tuple[tuple[str, int, int], ...], jobs: tuple[BaseResumeJob, ...]) -> CareerRecords:
    documents = [_read(Path(path)) for path, _mtime, _size in files]
    results = {result_id: text for data in documents for result_id, text in _approved_results(data)}
    jobs_by_id = {job.job_id: job for job in jobs}
    records: list[CareerRecord] = []
    held: set[str] = set()
    for bundle in (b for data in documents for b in data["bundles"] if isinstance(b, Mapping) and _is_approved(b)):
        record_id = str(bundle.get("role_episode_bundle_id") or "").strip()
        statement = str(bundle.get("claim_text") or "").strip()
        if not record_id or not statement:
            continue
        job_id = str(bundle.get("employer_node_id") or "").strip().removeprefix(_EMPLOYMENT_NODE_PREFIX)
        job = jobs_by_id.get(job_id)
        if job is None:
            raise CareerRecordError(f"Career record {record_id!r} names a job the base resume does not list: {job_id!r}.")
        if held_figures_in(statement, employer=job.employer):
            held.add(record_id)
            continue
        linked = dict.fromkeys(results.get(str(i), "") for i in bundle.get("linked_metric_outcome_ids") or ())
        records.append(
            CareerRecord(
                record_id=record_id,
                job=job,
                statement=statement,
                results=tuple(r for r in linked if r and not held_figures_in(r, employer=job.employer)),
                domain=str(bundle.get("domain") or "").strip(),
            )
        )
    return CareerRecords(records=tuple(records), held_record_ids=frozenset(held))


def career_records_fingerprint(repo_root: Path | None = None) -> tuple[tuple[str, int, int], ...]:
    """Path, modified time and size of every career record file, for cache keys."""
    return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in _record_paths(repo_root))


def load_career_records(repo_root: Path | None = None) -> CareerRecords:
    """Load the approved career records; edits to the files or the base resume are picked up on the next call."""
    return _load(career_records_fingerprint(repo_root), load_base_resume(repo_root).jobs)


__all__ = [
    "CAREER_RECORD_SOURCE_PREFIX",
    "CareerRecord",
    "CareerRecordError",
    "CareerRecords",
    "HeldCareerFigureError",
    "career_records_fingerprint",
    "load_career_records",
]
