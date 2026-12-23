"""The committed label queues must show the passages the committed career facts produce.

People grade the words in these queues. When a career fact changes and the queues are not rebuilt, they grade
wording the resume and outreach engines no longer use. Rebuild with ops_scripts/build_qrels_benchmark.py, then
ops_scripts/build_outreach_qrels_benchmark.py.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from apps_eval.qrels.qrels_rubric_contract import split_core_and_boilerplate
from apps_rg.fact_inventory import semantic_units
from apps_rg.fact_inventory.skills_graph.materializer import materialize_augmented_skills_graph_sqlite
from apps_rg.runtime import bge_multi_head

REPO_ROOT = Path(__file__).resolve().parents[3]
QUEUES = ("hitl_qrels_queue.v1.json", "resume_hitl_qrels_queue.v1.json", "outreach_hitl_qrels_queue.v1.json")


def _queue_problems(queue: list[dict[str, object]], passages: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for page in queue:
        shown = {str(c["record_id"]): str(c["core_statement"]) for c in page["candidates"]}  # type: ignore[attr-defined]
        for record_id, words in shown.items():
            if record_id not in passages:
                problems.append(f"{page['query_id']}: passage {record_id} is no longer in the career graph")
            elif passages[record_id] != words:
                problems.append(f"{page['query_id']}: passage {record_id} has been reworded")
        if page["answerable"] and page["target_record_id"] not in shown:
            problems.append(f"{page['query_id']}: the intended answer is not on the page")
    return problems


@pytest.fixture(scope="module")
def current_passages(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Passage text built from the committed facts; vectors are skipped because only the words are compared."""
    db_path = tmp_path_factory.mktemp("graph") / "graph.sqlite"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(semantic_units, "_resolve_live_bge_m3_packed_vectors", lambda *_a, **_k: (None, {}))
        patch.setattr(bge_multi_head, "populate_quad_embedding_tables", lambda *_a, **_k: (0, 0))
        materialize_augmented_skills_graph_sqlite(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT unit_id, text FROM semantic_unit WHERE external_eligible = 1").fetchall()
    return {str(uid): split_core_and_boilerplate(str(text))[0] for uid, text in rows}


@pytest.mark.parametrize("name", QUEUES)
def test_label_queue_matches_the_current_career_facts(name: str, current_passages: dict[str, str]) -> None:
    queue = json.loads((REPO_ROOT / "data" / "qrels" / name).read_text(encoding="utf-8"))
    assert len(queue) == 50
    assert _queue_problems(queue, current_passages) == []


def test_a_changed_or_missing_passage_is_reported(current_passages: dict[str, str]) -> None:
    queue = json.loads((REPO_ROOT / "data" / "qrels" / QUEUES[0]).read_text(encoding="utf-8"))
    first, second = (str(c["record_id"]) for c in queue[0]["candidates"][:2])
    changed = {k: v for k, v in current_passages.items() if k != second} | {first: "other words"}
    problems = "\n".join(_queue_problems(queue, changed))
    assert f"passage {first} has been reworded" in problems
    assert f"passage {second} is no longer in the career graph" in problems
