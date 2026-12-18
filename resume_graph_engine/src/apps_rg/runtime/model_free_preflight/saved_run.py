"""Read one saved run's inputs and recorded model outputs (read-only).

A saved run is a ``full_resume_<id>`` directory written by a live run. The preflight reads:

* the run's own inputs: the JD (``validated_inputs/job_description_text.*.txt``), the briefing the
  allocation used (``research/delegated_briefing.txt``, the apps_research brief, or a manual brief)
  and the target role;
* the recorded allocation bundle (``modular_r4/resume_graph_allocation``), whose solver picks used
  the embedding model;
* each lane's final attempt directory (``lanes/<section>`` or the newest
  ``modular_r4/sections/<section>/real/<attempt>``), which holds the drafts and their inputs, and
  every earlier attempt the run kept (``lane_attempt_dirs``).

Which briefing text the allocation saw is not guessed: the candidate whose stripped SHA-256 equals
the saved plan's ``targeting_provenance.briefing_sha256`` is used, and the same holds for the JD.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Mapping

ALLOCATION_DIR = Path("modular_r4") / "resume_graph_allocation"
ALLOCATION_PLAN_FILE = "resume_graph_allocation_plan.json"
SECTION_PLANS_FILE = "c03_section_graph_plans.json"
EVIDENCE_CONTRACTS_FILE = "section_final_graph_evidence_contracts.json"
X2_OUTPUTS_FILE = "x2_gate_outputs.json"

_ROLE_RE = re.compile(r'"target_role"\s*:\s*"([^"]+)"')
_COMPANY_RE = re.compile(r'"target_company"\s*:\s*"([^"]+)"')


class SavedRunInputError(ValueError):
    """The saved run lacks an input the preflight needs (fail closed with the reason)."""


def _sha256_stripped(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass
class SavedRun:
    run_dir: Path
    notes: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.run_dir = Path(self.run_dir).expanduser().resolve()

    @property
    def run_id(self) -> str:
        return self.run_dir.name

    # ------------------------------------------------------------------ recorded allocation
    @property
    def allocation_dir(self) -> Path:
        return self.run_dir / ALLOCATION_DIR

    def has_recorded_allocation(self) -> bool:
        return all(
            (self.allocation_dir / name).is_file()
            for name in (ALLOCATION_PLAN_FILE, SECTION_PLANS_FILE, EVIDENCE_CONTRACTS_FILE)
        )

    @cached_property
    def recorded_plan(self) -> dict[str, Any]:
        return read_json(self.allocation_dir / ALLOCATION_PLAN_FILE)

    @cached_property
    def recorded_section_plans(self) -> dict[str, Any]:
        return read_json(self.allocation_dir / SECTION_PLANS_FILE)

    @cached_property
    def recorded_contracts(self) -> dict[str, Any]:
        return read_json(self.allocation_dir / EVIDENCE_CONTRACTS_FILE)

    @property
    def targeting_provenance(self) -> Mapping[str, Any]:
        if not (self.allocation_dir / ALLOCATION_PLAN_FILE).is_file():
            return {}
        provenance = self.recorded_plan.get("targeting_provenance")
        return provenance if isinstance(provenance, Mapping) else {}

    # ------------------------------------------------------------------ targeting inputs
    def _request_texts(self) -> list[str]:
        texts: list[str] = []
        for name in ("apps_rg_u0_validated_request.json", "u0_receipt.json", "validated_request.json"):
            path = self.run_dir / name
            if path.is_file():
                texts.append(path.read_text(encoding="utf-8"))
        return texts

    @cached_property
    def target_role(self) -> str:
        role = str(self.targeting_provenance.get("target_role") or "").strip()
        if role:
            return role
        for text in self._request_texts():
            match = _ROLE_RE.search(text)
            if match:
                return match.group(1).strip()
        raise SavedRunInputError("target role not found (no targeting_provenance and no validated request)")

    @cached_property
    def target_company(self) -> str:
        for text in self._request_texts():
            match = _COMPANY_RE.search(text)
            if match:
                return match.group(1).strip()
        return ""

    @cached_property
    def jd_text(self) -> str:
        candidates = sorted((self.run_dir / "validated_inputs").glob("job_description_text.*.txt"))
        if not candidates:
            raise SavedRunInputError("validated_inputs/job_description_text.*.txt is missing")
        return self._pick(candidates, "jd_sha256", "JD").strip()

    @cached_property
    def briefing_text(self) -> str:
        candidates = [self.run_dir / "research" / "delegated_briefing.txt"]
        candidates += sorted((self.run_dir / "validated_inputs").glob("manual_brief_text.*.txt"))
        present = [path for path in candidates if path.is_file()]
        if not present:
            raise SavedRunInputError("no briefing found (research/delegated_briefing.txt or a manual brief)")
        return self._pick(present, "briefing_sha256", "briefing").strip()

    def _pick(self, candidates: list[Path], provenance_key: str, label: str) -> str:
        expected = str(self.targeting_provenance.get(provenance_key) or "").strip()
        texts = [(path, path.read_text(encoding="utf-8")) for path in candidates]
        if expected:
            for path, text in texts:
                if _sha256_stripped(text) == expected:
                    self.notes.append(f"{label}: {path.relative_to(self.run_dir)} matches the allocation's {provenance_key}")
                    return text
            raise SavedRunInputError(
                f"no saved {label} matches the allocation's {provenance_key} {expected[:12]}: "
                + ", ".join(str(path.relative_to(self.run_dir)) for path, _ in texts)
            )
        path, text = texts[0]
        self.notes.append(f"{label}: {path.relative_to(self.run_dir)} (no recorded allocation to confirm it)")
        return text

    # ------------------------------------------------------------------ lanes
    def lane_dir(self, section_id: str) -> Path | None:
        """The lane's final attempt directory: the one that holds its X2 outputs."""
        flat = self.run_dir / "lanes" / section_id
        if (flat / X2_OUTPUTS_FILE).is_file():
            return flat
        attempts = [
            path.parent
            for path in (self.run_dir / "modular_r4" / "sections" / section_id / "real").glob(f"*/{X2_OUTPUTS_FILE}")
        ]
        if not attempts:
            return None
        return max(attempts, key=lambda path: ((path / X2_OUTPUTS_FILE).stat().st_mtime_ns, path.name))

    def lane_attempt_dirs(self, section_id: str) -> list[Path]:
        """Every saved draft attempt of the lane that kept its X2 outputs: the final one first.

        A lane can keep earlier attempts under ``modular_r4/sections/<section>/real/<attempt>`` (drafts
        the run rejected and redrafted). The flat ``lanes/<section>`` directory mirrors one of them.
        """
        final = self.lane_dir(section_id)
        if final is None:
            return []
        attempts = [
            path.parent
            for path in (self.run_dir / "modular_r4" / "sections" / section_id / "real").glob(f"*/{X2_OUTPUTS_FILE}")
        ]
        others = sorted(
            (path for path in attempts if path != final),
            key=lambda path: ((path / X2_OUTPUTS_FILE).stat().st_mtime_ns, path.name),
            reverse=True,
        )
        return [final, *others]

    def lane_pre_run_failure(self, section_id: str) -> str:
        path = self.run_dir / "lanes" / section_id / "integrated_lane_pre_run_failure.json"
        if not path.is_file():
            return ""
        doc = read_json(path)
        primary = doc.get("primary_failure") if isinstance(doc.get("primary_failure"), Mapping) else {}
        return str(primary.get("fault") or doc.get("blocker") or doc.get("status") or "pre-run failure")


def validate_run_dir(path: Path) -> SavedRun:
    run = SavedRun(Path(path))
    if not run.run_dir.is_dir():
        raise SavedRunInputError(f"run directory does not exist: {run.run_dir}")
    if not any(run.run_dir.iterdir()):
        raise SavedRunInputError(f"run directory is empty: {run.run_dir}")
    return run


__all__ = [
    "ALLOCATION_DIR",
    "SavedRun",
    "SavedRunInputError",
    "X2_OUTPUTS_FILE",
    "read_json",
    "validate_run_dir",
]
