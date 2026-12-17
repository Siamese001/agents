"""apps-test-model: APP CONTRACT. Operator-confirmed skill seniority tags: one owner, projected, read only when confirmed.

A skill row's seniority tier (executive capability or hands-on skill) counts only when the graph
hygiene studio's apply step wrote it with operator provenance (``seniority_confirmed_by`` equal to
"operator" and a ``seniority_confirmed_at`` timestamp). The SQLite graph projects confirmed tiers into
``c03_skill_selection_features``; the runtime competencies lookup reads them from the ledger. A proposed
tier in the review file is metadata awaiting the operator and is never read by either.
"""
from __future__ import annotations

import copy
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
from apps_rg.fact_inventory.c03_graph_node_semantic_hardening import canonical_sha256
from apps_rg.fact_inventory.skills_graph import graph_builder
from apps_rg.fact_inventory.skills_graph.constants import (
    SKILL_SENIORITY_PROPOSALS_FILENAME,
    SKILL_SENIORITY_PROPOSALS_SCHEMA_VERSION,
    SKILL_SENIORITY_TIERS,
)
from apps_rg.fact_inventory.skills_graph.graph_builder import (
    confirmed_skill_seniority,
    confirmed_skill_seniority_tier,
)
from apps_rg.fact_inventory.skills_graph.materializer import materialize_augmented_skills_graph_sqlite
from apps_rg.fact_inventory.skills_graph.promotions import build_skill_rows_by_id
from apps_rg.runtime.sections import competency_term_slots

REPO = Path(__file__).resolve().parents[4]
PROPOSALS_PATH = REPO / "src/apps_rg/fact_inventory/skills_graph" / SKILL_SENIORITY_PROPOSALS_FILENAME
_MATRIX_KEYS = ("skill_rows", "agentic_runtime_matrix")
_STAMP = "2026-12-16T12:00:00Z"


def _confirm(row: dict[str, Any], tier: str, *, by: str = "operator", at: str = _STAMP) -> None:
    row["seniority_tier"] = tier
    row["seniority_confirmed_by"] = by
    row["seniority_confirmed_at"] = at


def test_a_tier_counts_only_with_operator_provenance() -> None:
    row: dict[str, Any] = {"skill_id": "skill_x"}
    assert confirmed_skill_seniority(row) == {"tier": "", "confirmed_by": "", "confirmed_at": ""}
    _confirm(row, "executive")
    assert confirmed_skill_seniority(row) == {"tier": "executive", "confirmed_by": "operator", "confirmed_at": _STAMP}
    assert confirmed_skill_seniority_tier(row) == "executive"
    for broken in (
        {**row, "seniority_confirmed_by": ""},
        {**row, "seniority_confirmed_by": "claude_code_manual_read_no_llm_api"},
        {**row, "seniority_confirmed_at": ""},
        {**row, "seniority_tier": "senior"},
        {"skill_id": "skill_x", "proposed_tier": "executive"},
    ):
        assert confirmed_skill_seniority_tier(broken) == ""
    assert confirmed_skill_seniority_tier(None) == ""


def _strip_seniority_tags(graph: dict[str, Any]) -> None:
    """Return a ledger copy to its untagged state, so a test sets only the tags it names."""
    for rows in graph.values():
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    for field in ("seniority_tier", "seniority_confirmed_by", "seniority_confirmed_at"):
                        row.pop(field, None)


def test_every_seniority_tag_in_the_ledger_is_operator_confirmed() -> None:
    graph = load_augmented_skills_graph(repo_root=REPO)
    tagged = {sid: row for sid, row in build_skill_rows_by_id(graph).items() if row.get("seniority_tier")}
    unconfirmed = sorted(sid for sid, row in tagged.items() if confirmed_skill_seniority_tier(row) != row["seniority_tier"])
    assert unconfirmed == []


def _first_eligible_skill_ids(db: Path, n: int) -> list[str]:
    with sqlite3.connect(db) as conn:
        return [
            r[0]
            for r in conn.execute(
                "SELECT node_id FROM graph_nodes WHERE node_type = 'skill' AND external_eligible = 1 ORDER BY node_id LIMIT ?",
                (n,),
            )
        ]


def test_confirmed_tiers_project_into_the_selection_features(tmp_path: Path) -> None:
    graph = copy.deepcopy(load_augmented_skills_graph(repo_root=REPO))
    _strip_seniority_tags(graph)
    rows = build_skill_rows_by_id(graph)
    executive_id, hands_on_id, unconfirmed_id = sorted(
        sid for sid, row in rows.items() if str(row.get("activation_status") or "") == "ACTIVE_CONFIRMED"
    )[:3]
    for key in _MATRIX_KEYS:
        for row in graph.get(key) or []:
            sid = row.get("skill_id")
            if sid == executive_id:
                _confirm(row, "executive")
            elif sid == hands_on_id:
                _confirm(row, "hands_on")
            elif sid == unconfirmed_id:
                _confirm(row, "executive", by="", at="")
    # The studio's apply step reseals the authority marker after a ledger edit; mirror that here.
    marker = graph["graph_metadata"]["authority_reconciliation"]
    marker["current_skill_rows_sha256"] = canonical_sha256([r for r in graph["skill_rows"] if isinstance(r, dict)])
    marker["current_graph_nodes_sha256"] = canonical_sha256([n for n in graph["graph_nodes"] if isinstance(n, dict)])
    db = tmp_path / "graph.sqlite"
    materialize_augmented_skills_graph_sqlite(graph=graph, repo_root=REPO, db_path=db)
    with sqlite3.connect(db) as conn:
        got = {
            r[0]: (r[1], r[2], r[3])
            for r in conn.execute(
                "SELECT skill_id, seniority_tier, seniority_confirmed_by, seniority_confirmed_at "
                "FROM c03_skill_selection_features"
            )
        }
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE c03_skill_selection_features SET seniority_tier = 'senior' WHERE skill_id = ?", (executive_id,))
    assert got[executive_id] == ("executive", "operator", _STAMP)
    assert got[hands_on_id] == ("hands_on", "operator", _STAMP)
    assert got[unconfirmed_id] == ("", "", "")
    assert sum(1 for tier, _by, _at in got.values() if tier) == 2


@pytest.fixture
def _ledger_with_tags(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    graph = copy.deepcopy(load_augmented_skills_graph(repo_root=REPO))
    graph["skill_rows"] = [dict(r) for r in graph.get("skill_rows") or []]
    graph["agentic_runtime_matrix"] = []
    ids = [r["skill_id"] for r in graph["skill_rows"]][:3]
    _confirm(graph["skill_rows"][0], "executive")
    _confirm(graph["skill_rows"][1], "hands_on")
    _confirm(graph["skill_rows"][2], "executive", by="", at="")
    import apps_rg.fact_inventory.augmented_skills_graph as asg

    monkeypatch.setattr(asg, "load_augmented_skills_graph", lambda *a, **k: graph)
    competency_term_slots._confirmed_skill_seniority_tiers.cache_clear()
    yield {"executive": ids[0], "hands_on": ids[1], "unconfirmed": ids[2]}
    competency_term_slots._confirmed_skill_seniority_tiers.cache_clear()


def test_the_competencies_lookup_reads_confirmed_tiers_only(_ledger_with_tags: dict[str, str]) -> None:
    lookup = competency_term_slots.confirmed_skill_seniority_tier_for
    assert lookup(_ledger_with_tags["executive"]) == "executive"
    assert lookup(_ledger_with_tags["hands_on"]) == "hands_on"
    assert lookup(_ledger_with_tags["unconfirmed"]) == ""
    assert lookup("skill_that_does_not_exist") == ""
    assert lookup("") == ""


_SNAKE = re.compile(r"\b[a-z0-9]+_[a-z0-9_]+\b")
_BANNED = re.compile(r"[–—]|\s--\s|\b(crucial|synergy|holistic|foster|leverage|robust)\b", re.IGNORECASE)


def test_the_proposals_file_is_review_metadata_that_covers_every_eligible_skill(tmp_path: Path) -> None:
    payload = json.loads(PROPOSALS_PATH.read_text(encoding="utf-8"))
    assert payload["schema_version"] == SKILL_SENIORITY_PROPOSALS_SCHEMA_VERSION
    assert payload["status"] == "PENDING_OPERATOR_REVIEW"
    assert payload["record_kind"] == "operator_review_metadata_not_candidate_facts"
    proposals = payload["proposals"]
    ids = [p["skill_id"] for p in proposals]
    assert ids == sorted(ids) and len(ids) == len(set(ids))
    for p in proposals:
        assert p["proposed_tier"] in SKILL_SENIORITY_TIERS
        reason = str(p["reason"])
        assert 0 < len(reason) <= 140
        assert not _SNAKE.search(reason), reason
        assert not _BANNED.search(reason), reason
    db = tmp_path / "graph.sqlite"
    materialize_augmented_skills_graph_sqlite(repo_root=REPO, db_path=db)
    with sqlite3.connect(db) as conn:
        eligible = {
            r[0]
            for r in conn.execute(
                "SELECT node_id FROM graph_nodes WHERE node_type = 'skill' AND external_eligible = 1"
            )
        }
    assert set(ids) == eligible
    # Labels match the ledger: proposals never restate or rewrite skill wording.
    rows = build_skill_rows_by_id(load_augmented_skills_graph(repo_root=REPO))
    nodes = {str(n.get("node_id")): n for n in load_augmented_skills_graph(repo_root=REPO).get("graph_nodes") or []}
    for p in proposals:
        known = {str(rows.get(p["skill_id"], {}).get("label") or ""), str(nodes.get(p["skill_id"], {}).get("label") or "")}
        assert p["label"] in known


def test_graph_builder_exports_the_owner_functions() -> None:
    assert {"confirmed_skill_seniority", "confirmed_skill_seniority_tier"} <= set(graph_builder.__all__)
