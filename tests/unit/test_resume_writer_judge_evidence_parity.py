"""The model-free writer/judge evidence parity report reads a saved lane and counts the judge
statements its writer prompt never carried."""
from __future__ import annotations

import json
from pathlib import Path

from ops_scripts import resume_writer_judge_evidence_parity as resume_writer_judge_evidence_parity
from ops_scripts.resume_writer_judge_evidence_parity import main, section_report

_CLAIM = "Built a governed claims intake platform for regional carriers."
_RESULT = "Cut intake review time from days to hours across carrier pilots."


def _lane(tmp_path: Path, prompt: str) -> Path:
    lane = tmp_path / "run" / "lanes" / "insurtech_bullets"
    lane.mkdir(parents=True)
    packet = {"allowed_fact_packet": {"facts": [{"fact_id": "bul_x_001", "claim_text": f"{_CLAIM} {_RESULT}"}]}}
    (lane / "insurtech_bullets_judge_packet.json").write_text(json.dumps(packet), encoding="utf-8")
    (lane / "compiled_prompt.txt").write_text(prompt, encoding="utf-8")
    return lane


def test_section_report_counts_the_statement_the_saved_prompt_lacked(tmp_path: Path) -> None:
    report = section_report("insurtech_bullets", _lane(tmp_path, f"FACTS: {_CLAIM}"), replay=False)
    assert report is not None and report["judge_statements"] == 2
    assert [row["text"] for row in report["before_missing"]] == [_RESULT]
    assert "after_missing" not in report


def test_section_report_is_none_without_a_judge_packet(tmp_path: Path) -> None:
    lane = tmp_path / "lane"
    lane.mkdir()
    assert section_report("headline", lane, replay=False) is None


def test_main_prints_counts_and_writes_json(tmp_path: Path, capsys) -> None:
    _lane(tmp_path, json.dumps([{"role": "system", "content": f"{_CLAIM} {_RESULT}"}]))
    out = tmp_path / "parity.json"
    assert main(["--run-dir", str(tmp_path / "run"), "--json", str(out)]) == 0
    assert "insurtech_bullets: judge statements 2, before missing 0" in capsys.readouterr().out
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert resume_writer_judge_evidence_parity.__name__.endswith("parity")
    assert rows and rows[0]["before_missing"] == []
