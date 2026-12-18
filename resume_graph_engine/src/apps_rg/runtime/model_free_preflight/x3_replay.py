"""Replay a lane's X3 finalize from its recorded judge disposition, with today's code and no model.

The lane's X3 decision has two parts: the judges' disposition (model-backed, recorded in the saved
``x3_disposition.json``) and the deterministic finalize that may still block it
(``spine/section_x3_finalize.finalize_section_lane_x3``: the final materialized acceptance contract
over the final text, claim ledger, X2 outputs and their binding, X1D verdicts and declared lane
contracts). The replay feeds the recorded disposition and a scratch copy of the lane's saved files
to today's finalize and reads back whether it authorizes the lane:

* control: the saved inputs as they are. A lane authorized live that today's finalize blocks (or
  the reverse) is a FAIL row naming the acceptance failure reasons;
* probe: the same inputs with one saved X2 gate marked failed. Today's finalize must not authorize
  a lane whose final X2 failed; if it does, that is a FAIL row (``x3_authorizes_x2_failed_lane``).

Substitutions, each named in the row's notes: a text file the archive redacted is replaced by a
stand-in that keeps its presence (the stub keeps no text); the saved X2's final-materialized
binding, which hashed the lane's text before the closeout rewrote it, is pointed at the files the
replay holds; and the post-lane claim binding is read from the saved ``graph_claim_bindings.json``
instead of being rebuilt (the X2 replay re-checks it).
"""

from __future__ import annotations

import json
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping

X3_FILE = "x3_disposition.json"
X2_FILE = "x2_gate_outputs.json"
STAGE = "x3_disposition"
PROBE_GATE_ID = "x3_authorizes_x2_failed_lane"
WORKSPACE_SUFFIX = "_x3_replay_workspace"
_REDACTION_STUB_RE = re.compile(r"^REDACTED_PRODUCT_DIAGNOSTIC\nsha256=([0-9a-f]{64})\nbyte_length=(\d+)\n?$")
_X3_INPUT_FILES: tuple[str, ...] = (
    X2_FILE,
    "l2_output.json",
    "x1d_llm_judge_outputs.json",
    "section_repair_ledger.json",
    "graph_claim_bindings.json",
    "claim_ledger.json",
    "command_output.txt",
)


class X3ReplayUnavailable(RuntimeError):
    """The lane kept no X3 disposition or X2 output to replay from."""


@dataclass(frozen=True)
class LaneX3Replay:
    recorded_authorized: bool
    replayed_authorized: bool
    replayed_failure_reasons: list[str]
    probe_gate_id: str
    probe_authorized: bool | None
    notes: list[str] = field(default_factory=list)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def recorded_judge_disposition(recorded: Mapping[str, Any]) -> dict[str, Any]:
    """The judges' disposition before the deterministic finalize changed it."""
    code = str(recorded.get("final_materialized_acceptance_original_x3_code") or recorded.get("x3_code") or "")
    passed = recorded.get("final_materialized_acceptance_original_pass", recorded.get("pass", recorded.get("pass_")))
    return {"x3_code": code, "pass": bool(passed), "pass_": bool(passed)}


def _copy_inputs(lane_dir: Path, workspace: Path, notes: list[str]) -> None:
    """Copy the finalize's inputs. A text the archive redacted becomes a stand-in of the same presence."""
    names = list(_X3_INPUT_FILES) + sorted(p.name for p in lane_dir.glob("*_output.txt"))
    for name in dict.fromkeys(names):
        source = lane_dir / name
        if not source.is_file():
            continue
        if source.suffix == ".txt":
            stub = _REDACTION_STUB_RE.match(source.read_text(encoding="utf-8", errors="replace"))
            if stub is not None:
                if int(stub.group(2)) > 0:
                    (workspace / name).write_text(f"redacted at archive time ({stub.group(2)} bytes)\n", encoding="utf-8")
                notes.append(f"{name} was redacted when the run was archived; a stand-in keeps its presence")
                continue
        shutil.copyfile(source, workspace / name)


def _restore_binding(workspace: Path, section_id: str, notes: list[str]) -> None:
    """Point the saved X2's final-materialized binding at the files the replay holds.

    The live finalize bound X2 to the lane's text before the closeout rewrote it (and the archive may
    have redacted it since), so the saved hashes no longer describe the saved files. The binding is an
    integrity check of files, not a verdict; the replay keeps it out of the X3 decision.
    """
    from apps_rg.runtime.sections import section_final_materialized_binding as binding

    doc = _read_json(workspace / X2_FILE)
    saved = doc.get("final_materialized_input_binding")
    ok, failures, current = binding.validate_final_materialized_input_binding(
        saved if isinstance(saved, dict) else None, artifact_dir=workspace, section_id=section_id
    )
    if ok or not isinstance(current, dict) or not isinstance(saved, dict):
        return
    doc["final_materialized_input_binding"] = current
    (workspace / X2_FILE).write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    notes.append(f"the saved X2 final-materialized binding no longer matched the saved files ({', '.join(failures)}); restored")


@contextmanager
def _recorded_claim_binding(workspace: Path) -> Iterator[None]:
    from apps_rg.runtime.spine import section_x3_finalize as finalize

    recorded = _read_json(workspace / "graph_claim_bindings.json")
    original = finalize.bind_final_claims_to_resume_graph_allocation

    def _recorded(artifact_dir: Path, **_kwargs: Any) -> dict[str, Any]:
        return dict(recorded) if recorded else {"active": False, "status": "NOT_RECORDED"}

    finalize.bind_final_claims_to_resume_graph_allocation = _recorded
    try:
        yield
    finally:
        finalize.bind_final_claims_to_resume_graph_allocation = original


def _finalize(workspace: Path, section_id: str, disposition: Mapping[str, Any]) -> tuple[bool, list[str]]:
    from apps_rg.runtime.spine.section_x3_finalize import (
        FINAL_MATERIALIZED_ACCEPTANCE_CONTRACT,
        finalize_section_lane_x3,
        lane_outcome_authorized_from_x3,
    )

    (workspace / X3_FILE).unlink(missing_ok=True)
    with _recorded_claim_binding(workspace):
        finalize_section_lane_x3(
            artifact_dir=workspace,
            section_id=section_id,
            runtime_payload={},
            x3_result=dict(disposition),
            skip_exit_receipts=True,
            defer_graph_binding_l2_persistence=True,
        )
    doc = _read_json(workspace / X3_FILE)
    contract = _read_json(workspace / FINAL_MATERIALIZED_ACCEPTANCE_CONTRACT)
    return lane_outcome_authorized_from_x3(doc), [str(r) for r in contract.get("failure_reasons") or []]


def _probe_gate(workspace: Path) -> str:
    """Mark one passing saved X2 gate failed; returns its id ("" when none passes)."""
    doc = _read_json(workspace / X2_FILE)
    for gate in doc.get("gates") or []:
        if isinstance(gate, dict) and bool(gate.get("pass", gate.get("passed"))):
            gate["pass"] = False
            gate["passed"] = False
            gate["failure_reason"] = "preflight probe: gate marked failed"
            (workspace / X2_FILE).write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
            return str(gate.get("gate_id") or "")
    return ""


def replay_lane_x3(section_id: str, lane_dir: Path, scratch_dir: Path) -> LaneX3Replay:
    lane_path = Path(lane_dir).resolve()
    recorded = _read_json(lane_path / X3_FILE)
    if not recorded:
        raise X3ReplayUnavailable(f"{section_id}: the lane saved no {X3_FILE}")
    if not (lane_path / X2_FILE).is_file():
        raise X3ReplayUnavailable(f"{section_id}: the lane saved no {X2_FILE}")
    from apps_rg.runtime.spine.section_x3_finalize import lane_outcome_authorized_from_x3

    scratch = Path(scratch_dir).resolve()
    if scratch == lane_path or lane_path in scratch.parents:
        raise ValueError(f"scratch_dir {scratch} sits inside the saved lane {lane_path}")
    notes: list[str] = ["judge disposition read from the saved x3_disposition.json (judges are model-backed)"]
    control = scratch / f"{section_id}{WORKSPACE_SUFFIX}"
    if control.exists():
        shutil.rmtree(control)
    control.mkdir(parents=True)
    _copy_inputs(lane_path, control, notes)
    _restore_binding(control, section_id, notes)
    notes.append("claim binding read from the saved graph_claim_bindings.json (the X2 replay re-checks it)")
    probe = scratch / f"{section_id}_probe{WORKSPACE_SUFFIX}"
    if probe.exists():
        shutil.rmtree(probe)
    shutil.copytree(control, probe)

    disposition = recorded_judge_disposition(recorded)
    authorized, reasons = _finalize(control, section_id, disposition)
    probe_gate = _probe_gate(probe)
    probe_authorized = _finalize(probe, section_id, disposition)[0] if probe_gate else None
    return LaneX3Replay(
        recorded_authorized=lane_outcome_authorized_from_x3(recorded),
        replayed_authorized=authorized,
        replayed_failure_reasons=reasons,
        probe_gate_id=probe_gate,
        probe_authorized=probe_authorized,
        notes=notes,
    )


__all__ = [
    "LaneX3Replay",
    "PROBE_GATE_ID",
    "STAGE",
    "X3ReplayUnavailable",
    "recorded_judge_disposition",
    "replay_lane_x3",
]
