#!/usr/bin/env python3
"""Model-free report: which judge-visible statements each section's writer was never shown.

For every lane of a saved run that has a judge packet, the judge's ``allowed_fact_packet`` (with the
episode evidence the judge also reads) is split into source statements
(``apps_rg.runtime.judges.judge_evidence_statements``) and each statement is looked up in the writer
prompt: the saved ``compiled_prompt.txt`` ("before"), and with ``--replay`` the prompt today's code
compiles from the same saved inputs ("after", under the zero-provider guard). No model is called.

    .venv/bin/python ops_scripts/resume_writer_judge_evidence_parity.py --run-dir <saved run> \
        [--section ibm_bullets ...] [--replay] [--show 20] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, REPO_ROOT / "resume_graph_engine" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence  # noqa: E402
from apps_rg.runtime.judges.judge_evidence_statements import (  # noqa: E402
    judge_evidence_statements,
    section_redactor,
    statements_missing_from,
)


def _prompt_text(raw: str) -> str:
    try:
        messages = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if isinstance(messages, list):
        return "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
    return raw


def _judge_packet(lane_dir: Path) -> dict[str, Any] | None:
    for path in sorted(lane_dir.glob("*judge_packet.json")):
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def _replayed_prompt(section: str, lane_dir: Path) -> str:
    from apps_rg.runtime.model_free_preflight.prompt_replay import replay_lane_prompt
    from apps_rg.runtime.model_free_preflight.transport_guard import model_free_guard

    with tempfile.TemporaryDirectory() as scratch, model_free_guard():
        return _prompt_text(replay_lane_prompt(section, lane_dir, Path(scratch)).compiled_text)


def section_report(section: str, lane_dir: Path, *, replay: bool) -> dict[str, Any] | None:
    packet = _judge_packet(lane_dir)
    if packet is None:
        return None
    payload_path = lane_dir / "runtime_payload.json"
    payload = json.loads(payload_path.read_text(encoding="utf-8")) if payload_path.is_file() else {}
    statements = judge_evidence_statements(
        attach_episode_evidence(packet.get("allowed_fact_packet")),
        redact=section_redactor(section, payload.get("selected_fact_plan")),
    )
    report: dict[str, Any] = {"section": section, "judge_statements": len(statements)}
    saved = lane_dir / "compiled_prompt.txt"
    if saved.is_file():
        missing = statements_missing_from(_prompt_text(saved.read_text(encoding="utf-8")), statements)
        report["before_missing"] = [{"fact_id": s.fact_id, "field": s.field, "text": s.text} for s in missing]
    if replay:
        from apps_rg.runtime.model_free_preflight.prompt_replay import PromptReplayUnavailable

        try:
            missing = statements_missing_from(_replayed_prompt(section, lane_dir), statements)
        except PromptReplayUnavailable as exc:
            report["replay_unavailable"] = str(exc)
        else:
            report["after_missing"] = [{"fact_id": s.fact_id, "field": s.field, "text": s.text} for s in missing]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--section", action="append", default=[])
    parser.add_argument("--replay", action="store_true", help="also compile today's prompt (no model)")
    parser.add_argument("--show", type=int, default=0, help="list up to N missing statements per section")
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args(argv)
    lanes = args.run_dir.expanduser().resolve() / "lanes"
    sections = args.section or sorted(p.name for p in lanes.iterdir() if p.is_dir())
    reports = []
    for section in sections:
        report = section_report(section, lanes / section, replay=args.replay)
        if report is None:
            continue
        reports.append(report)
        parts = [f"{section}: judge statements {report['judge_statements']}"]
        for key in ("before_missing", "after_missing"):
            if key in report:
                parts.append(f"{key.split('_')[0]} missing {len(report[key])}")
        if "replay_unavailable" in report:
            parts.append(f"replay unavailable ({report['replay_unavailable']})")
        print(", ".join(parts), flush=True)
        for key in ("before_missing", "after_missing"):
            for row in report.get(key, [])[: args.show]:
                print(f"   {key.split('_')[0]} [{row['fact_id']}] {row['text'][:180]}")
    if args.json:
        args.json.write_text(json.dumps(reports, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
