"""Regression tests for section artifacts that are final by definition."""

from __future__ import annotations

from pathlib import Path

from apps_rg.runtime.sections import unify_bullets_lane
from apps_rg.runtime.sections.role_narrative_v2 import contract_emitter


def test_unify_bullets_do_not_materialize_fact_check_before_x2(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """The guarded writer must see the final fact receipt's first write."""
    for module, section_id in ((unify_bullets_lane, "unify_bullets"),):
        json_writes: list[tuple[str, dict]] = []
        x2_writes: list[tuple[str, list[dict], str | None]] = []

        monkeypatch.setattr(
            module,
            "write_json",
            lambda path, payload: json_writes.append((Path(path).name, dict(payload))),
        )
        monkeypatch.setattr(
            module,
            "write_x2_gate_outputs",
            lambda path, gates, *, section_id=None: x2_writes.append(
                (Path(path).name, list(gates), section_id)
            ),
        )

        module._write_pre_x2_evaluation_state(tmp_path / section_id)

        assert json_writes == [
            ("x3_disposition.json", {"x3_code": "PENDING", "status": "pending"})
        ]
        assert x2_writes == [("x2_gate_outputs.json", [], section_id)]
        assert all(name != "fact_check_result.json" for name, _ in json_writes)


def test_narrative_emitter_writes_the_fact_check_once_after_final_x2() -> None:
    """Every narrative lane shares this emitter; the fact receipt follows the final gate results."""
    source = Path(contract_emitter.__file__).read_text(encoding="utf-8")
    for section_id in ("unify_narrative", "ibm_narrative"):
        final_x2 = source.index(f'"x2_gate_outputs.json", x2, section_id="{section_id}")')
        lane_start = source.rindex("\ndef ", 0, final_x2)
        lane_end = source.find("\ndef ", final_x2)
        lane = source[lane_start : lane_end if lane_end != -1 else len(source)]
        assert lane.count('"fact_check_result.json"') == 1
        assert lane.index('"fact_check_result.json"') > final_x2 - lane_start
