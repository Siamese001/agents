"""Question targets are never guessed, and an outreach rebuild keeps every human label."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ops_scripts.build_outreach_qrels_benchmark import _load_prior_outreach_labels
from ops_scripts.build_qrels_benchmark import (
    _count_ledger_labels,
    _resolve_live_anchor_unit_id,
    migrate_verified_human_labels,
)

CATALOG = {"unit:a": {"retrieval_text": "cloud migration"}, "unit:b": {"retrieval_text": "risk controls"}}


def test_declared_target_is_used_as_written() -> None:
    assert _resolve_live_anchor_unit_id("unit:a", "risk controls", CATALOG, set()) == "unit:a"


@pytest.mark.parametrize("missing", ["unit:gone", ""])
def test_missing_target_fails_instead_of_picking_a_similar_passage(missing: str) -> None:
    with pytest.raises(KeyError, match="give this question a new target"):
        _resolve_live_anchor_unit_id(missing, "cloud migration", CATALOG, set())


def test_target_owned_by_another_topic_fails() -> None:
    with pytest.raises(ValueError, match="already belongs to another topic"):
        _resolve_live_anchor_unit_id("unit:a", "cloud migration", CATALOG, {"unit:a"})


def _page(record_id: str) -> dict[str, object]:
    return {
        "qrel_id": "anchor-01", "query_id": "oq_x", "topic_id": "topic_x", "partition": "dev",
        "surface": "outreach_engine", "answerable": True, "query_text": "How is risk controlled?",
        "target_record_id": record_id, "ground_truth_summary": "[Claim] risk controls",
        "candidates": [{"slot": "A", "record_id": record_id, "core_statement": "[Claim] risk controls", "relevance_label": None}],
    }


def test_outreach_rebuild_keeps_saved_labels(tmp_path: Path) -> None:
    assert _load_prior_outreach_labels(tmp_path) == (None, None)
    ledger = {"human_graded_queries": [{
        "query_id": "oq_x", "topic_id": "topic_x", "surface": "outreach_engine", "query_text": "How is risk controlled?",
        "record_grades": {"unit:b": 3}, "passage_texts": {"unit:b": "[Claim] risk controls"},
    }]}
    (tmp_path / "outreach_qrels_human_label_ledger.v1.json").write_text(json.dumps(ledger), encoding="utf-8")
    (tmp_path / "outreach_hitl_qrels_queue.v1.json").write_text(json.dumps([_page("unit:b")]), encoding="utf-8")
    prior_ledger, prior_queue = _load_prior_outreach_labels(tmp_path)
    _queue, rebuilt, _stats = migrate_verified_human_labels(
        [_page("unit:b")], prior_ledger=prior_ledger, prior_queue=prior_queue,
        project_id="agents-outreach", corpus_digest="d",
    )
    assert _count_ledger_labels(rebuilt) == 1


def test_edited_passage_does_not_inherit_a_grade_given_to_other_words() -> None:
    graded_words = "[Claim] risk controls for 105 people"
    ledger = {"human_graded_queries": [{
        "query_id": "oq_x", "topic_id": "topic_x", "surface": "outreach_engine", "query_text": "How is risk controlled?",
        "record_grades": {"unit:b": 3}, "passage_texts": {"unit:b": graded_words},
    }]}
    prior_page = _page("unit:b")
    prior_page["candidates"][0].update(core_statement=graded_words, relevance_label=3)  # type: ignore[index]
    queue, rebuilt, _stats = migrate_verified_human_labels(
        [_page("unit:b")], prior_ledger=ledger, prior_queue=[prior_page], project_id="agents-outreach", corpus_digest="d",
    )
    assert queue[0]["candidates"][0].get("relevance_label") is None
    assert _count_ledger_labels(rebuilt) == 0
    kept = rebuilt["labels_on_changed_wording"]
    assert [(k["record_id"], k["grade"], k["passage_text"]) for k in kept] == [("unit:b", 3, graded_words)]
    assert ledger["human_graded_queries"][0]["record_grades"] == {"unit:b": 3}


def test_reworded_question_sets_aside_every_grade_given_to_the_old_question() -> None:
    ledger = {"human_graded_queries": [{
        "query_id": "oq_x", "topic_id": "topic_x", "surface": "outreach_engine", "query_text": "How was cost controlled?",
        "record_grades": {"unit:b": 2, "unit:off_page": 1},
        "passage_texts": {"unit:b": "[Claim] risk controls", "unit:off_page": "[Claim] other"},
    }]}
    _queue, rebuilt, _stats = migrate_verified_human_labels(
        [_page("unit:b")], prior_ledger=ledger, project_id="agents-outreach", corpus_digest="d",
    )
    assert _count_ledger_labels(rebuilt) == 0
    assert {(k["record_id"], k["grade"], k["query_text"]) for k in rebuilt["labels_on_changed_wording"]} == {
        ("unit:b", 2, "How was cost controlled?"), ("unit:off_page", 1, "How was cost controlled?"),
    }
