"""A derived narrative row carries only graph paths its narrative's own C0.3 authority passes.

Run d5c760b2a68d was blocked before any narrative was written: with no Unify root left over for the
narrative, ``select_disjoint_narrative_candidates`` copied bullet ``bul_unify_001`` unchanged, and
that bullet's skill is allowed for the bullets section but ``section_not_allowed`` for the
narrative. The narrative's section slice applies the strict C0.3 authority test to every allocated
path and refused it (``source_authority_not_pass:leaf_skill:...``). These tests build sealed
(canonical) narrative plans and check the derived rows against that same slice test.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.authority_projection import (
    _allocation_authority_projection,
    source_authority_index,
    source_authority_path_failure,
)
from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    ResumeGraphAllocationError,
    stable_edge_id,
)
from apps_rg.runtime.c0.c0_fact_anchor import select_disjoint_narrative_candidates

_KIND = {"leaf_skill": "skill", "source_fact": "fact", "metric_outcome": "metric"}


def _row(
    candidate_type: str,
    root_id: str,
    candidate_id: str = "",
    *,
    ok: bool = True,
    decision: str = "selected",
    rank: float = 1.0,
) -> dict[str, Any]:
    candidate_id = candidate_id or root_id
    path = f"root:{root_id}" if candidate_type == "role_episode_root" else f"root:{root_id}/{_KIND[candidate_type]}:{candidate_id}"
    return {
        "candidate_type": candidate_type,
        "candidate_id": candidate_id,
        "root_id": root_id,
        "candidate_path_id": path,
        "employer_lane": "acme",
        "decision": decision if ok else "rejected",
        "ranking_score": rank if ok else 0.0,
        "authority_pass": ok,
        "authority": {
            "authority_pass": ok,
            "targeting_consulted": False,
            "reason_codes": [] if ok else ["section_not_allowed"],
        },
        "source_refs": [],
    }


def _sealed_plan(ledger: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "section_id": "acme_narrative",
        "plan_digest": "sealed-plan",
        "target_role_profile": "svp_agentic_engineering",
        "canonical_jd_requirement_ids": [],
        "mandate_route": {"fde_context": False, "requires_commercial_pairing": True},
        "graph_candidate_decision_ledger": ledger,
    }


def _bullet(index: int, root_id: str, skill_id: str, fact_id: str, metric_id: str = "") -> dict[str, Any]:
    paths = [f"root:{root_id}", f"root:{root_id}/skill:{skill_id}", f"root:{root_id}/fact:{fact_id}"]
    edges = [
        stable_edge_id(root_id, "role_episode_contains_skill", skill_id),
        stable_edge_id(root_id, "role_episode_supported_by_fact", fact_id),
    ]
    if metric_id:
        paths.append(f"root:{root_id}/metric:{metric_id}")
        edges.append(stable_edge_id(root_id, "role_episode_has_metric_outcome", metric_id))
    return {
        "candidate_id": f"alloc-cand:{index}",
        "claim_unit_id": f"acme_bullets:bul_acme_{index:03d}",
        "section_id": "acme_bullets",
        "root_id": root_id,
        "skill_id": skill_id,
        "skill_label": "",
        "fact_id": fact_id,
        "metric_outcome_id": metric_id,
        "metric_text": "cut cycle time from six months to three weeks" if metric_id else "",
        "employer_lane": "acme",
        "source_family": "acme",
        "graph_path_ids": paths,
        "edge_ids": edges,
        "citation_refs": [fact_id],
        "root_claim_text": "Standardized the delivery lifecycle from lab prototype to production deployment",
        "raw_chunk": (
            "Bullet evidence prose of at least eighteen words that describes this bullet's own skill, "
            "source fact, and metric outcome for the judges that read it as evidence."
        ),
        "embedding_similarity": 0.7,
    }


def _derive(ledger: list[dict[str, Any]], bullets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return select_disjoint_narrative_candidates(
        narrative_section="acme_narrative",
        bullet_section="acme_bullets",
        upstream_bullet_assignments=bullets,
        all_assignments=bullets,
        section_plans={"acme_narrative": _sealed_plan(ledger)},
    )


def _slice_accepts(ledger: list[dict[str, Any]], derived: list[dict[str, Any]]) -> None:
    """The narrative section slice's own strict authority test (raises on a rejected path)."""
    _allocation_authority_projection(
        section_id="acme_narrative",
        section_plan=_sealed_plan(ledger),
        assignments=derived,
        strict_source_authority=True,
    )


def _paths(row: dict[str, Any]) -> tuple[str, str, str, str]:
    return (row["root_id"], row["skill_id"], row["fact_id"], row.get("metric_outcome_id") or "")


# Root A: the bullet's skill is bullets-only; two narrative-eligible skills remain on the root.
_LEDGER_A = [
    _row("role_episode_root", "reb_acme_a", decision="rejected"),
    _row("leaf_skill", "reb_acme_a", "skill_bullet_only", ok=False),
    _row("leaf_skill", "reb_acme_a", "skill_low_rank", decision="rejected", rank=2.2),
    _row("leaf_skill", "reb_acme_a", "skill_high_rank", decision="rejected", rank=3.5),
    _row("source_fact", "reb_acme_a", "fact_a"),
    _row("metric_outcome", "reb_acme_a", "metric_a"),
]


def test_a_copied_bullet_skill_the_narrative_may_not_carry_is_replaced_on_the_same_root() -> None:
    bullets = [_bullet(1, "reb_acme_a", "skill_bullet_only", "fact_a", "metric_a")]
    derived = _derive(_LEDGER_A, bullets)

    assert [_paths(row) for row in derived] == [("reb_acme_a", "skill_high_rank", "fact_a", "metric_a")]
    row = derived[0]
    assert row["graph_path_ids"] == [
        "root:reb_acme_a",
        "root:reb_acme_a/skill:skill_high_rank",
        "root:reb_acme_a/fact:fact_a",
        "root:reb_acme_a/metric:metric_a",
    ]
    assert row["edge_ids"][0] == stable_edge_id("reb_acme_a", "role_episode_contains_skill", "skill_high_rank")
    # The bullet's evidence prose and retrieval relevance described its own skill: both are rebuilt.
    assert row["raw_chunk"] != bullets[0]["raw_chunk"]
    assert "embedding_similarity" not in row
    _slice_accepts(_LEDGER_A, derived)


def test_the_unrepaired_copy_is_what_the_narrative_slice_rejects() -> None:
    """The failure mode of run d5c760b2a68d, stated against the same slice test."""
    unrepaired = {**_bullet(1, "reb_acme_a", "skill_bullet_only", "fact_a", "metric_a"), "section_id": "acme_narrative"}
    with pytest.raises(ResumeGraphAllocationError, match="cannot project authority paths") as caught:
        _slice_accepts(_LEDGER_A, [unrepaired])
    assert caught.value.receipt["failure_reasons"] == [
        "source_authority_not_pass:leaf_skill:reb_acme_a:skill_bullet_only"
    ]


def test_a_replacement_skill_prefers_one_the_narrative_has_not_used_then_a_selected_one() -> None:
    ledger = [
        _row("role_episode_root", "reb_acme_a"),
        _row("leaf_skill", "reb_acme_a", "skill_bullet_only", ok=False),
        _row("leaf_skill", "reb_acme_a", "skill_selected", decision="selected", rank=1.0),
        _row("leaf_skill", "reb_acme_a", "skill_rejected_high", decision="rejected", rank=9.0),
        _row("source_fact", "reb_acme_a", "fact_a"),
        _row("source_fact", "reb_acme_a", "fact_b"),
    ]
    bullets = [_bullet(index, "reb_acme_a", "skill_bullet_only", "fact_a") for index in (1, 2, 3)]
    derived = _derive(ledger, bullets)
    # Selected before a higher-ranked rejected skill; an unused skill before a used one; when every
    # eligible skill is used, the rule starts over rather than emitting an ineligible one.
    assert [row["skill_id"] for row in derived] == ["skill_selected", "skill_rejected_high", "skill_selected"]
    _slice_accepts(ledger, derived)


def test_a_bullet_fact_and_metric_the_narrative_may_not_carry_are_replaced_and_dropped() -> None:
    ledger = [
        _row("role_episode_root", "reb_acme_a"),
        _row("leaf_skill", "reb_acme_a", "skill_ok"),
        _row("source_fact", "reb_acme_a", "fact_bullet_only", ok=False),
        _row("source_fact", "reb_acme_a", "fact_narrative"),
        _row("metric_outcome", "reb_acme_a", "metric_bullet_only", ok=False),
    ]
    bullets = [_bullet(1, "reb_acme_a", "skill_ok", "fact_bullet_only", "metric_bullet_only")]
    derived = _derive(ledger, bullets)

    assert [_paths(row) for row in derived] == [("reb_acme_a", "skill_ok", "fact_narrative", "")]
    row = derived[0]
    assert row["metric_text"] == "" and row["normalized_metric_signature"] == ""
    assert row["citation_refs"] == ["fact_narrative"]
    assert row["graph_path_ids"] == [
        "root:reb_acme_a",
        "root:reb_acme_a/skill:skill_ok",
        "root:reb_acme_a/fact:fact_narrative",
    ]
    assert len(row["edge_ids"]) == 2
    _slice_accepts(ledger, derived)


def test_a_root_without_any_narrative_eligible_skill_takes_another_eligible_root() -> None:
    ledger = [
        _row("role_episode_root", "reb_acme_a"),
        _row("leaf_skill", "reb_acme_a", "skill_bullet_only", ok=False),
        _row("source_fact", "reb_acme_a", "fact_a"),
        _row("role_episode_root", "reb_acme_b"),
        _row("leaf_skill", "reb_acme_b", "skill_b"),
        _row("source_fact", "reb_acme_b", "fact_b"),
    ]
    # Both roots are bullet roots, so no disjoint root exists and each row starts as a copy.
    bullets = [
        _bullet(1, "reb_acme_a", "skill_bullet_only", "fact_a", "metric_a"),
        _bullet(2, "reb_acme_b", "skill_b", "fact_b"),
    ]
    derived = _derive(ledger, bullets)
    assert [_paths(row) for row in derived] == [
        ("reb_acme_b", "skill_b", "fact_b", ""),
        ("reb_acme_b", "skill_b", "fact_b", ""),
    ]
    _slice_accepts(ledger, derived)


def test_a_root_the_narrative_may_not_carry_takes_another_eligible_root() -> None:
    ledger = [
        _row("role_episode_root", "reb_acme_a", ok=False),
        _row("leaf_skill", "reb_acme_a", "skill_a"),
        _row("source_fact", "reb_acme_a", "fact_a"),
        _row("role_episode_root", "reb_acme_b"),
        _row("leaf_skill", "reb_acme_b", "skill_b"),
        _row("source_fact", "reb_acme_b", "fact_b"),
    ]
    bullets = [_bullet(1, "reb_acme_a", "skill_a", "fact_a"), _bullet(2, "reb_acme_b", "skill_b", "fact_b")]
    derived = _derive(ledger, bullets)
    assert {row["root_id"] for row in derived} == {"reb_acme_b"}
    _slice_accepts(ledger, derived)


def test_with_no_narrative_eligible_root_no_row_is_emitted() -> None:
    ledger = [
        _row("role_episode_root", "reb_acme_a"),
        _row("leaf_skill", "reb_acme_a", "skill_bullet_only", ok=False),
        _row("source_fact", "reb_acme_a", "fact_a"),
    ]
    assert _derive(ledger, [_bullet(1, "reb_acme_a", "skill_bullet_only", "fact_a")]) == []


def test_an_eligible_copy_is_unchanged() -> None:
    ledger = [
        _row("role_episode_root", "reb_acme_a"),
        _row("leaf_skill", "reb_acme_a", "skill_a"),
        _row("source_fact", "reb_acme_a", "fact_a"),
        _row("metric_outcome", "reb_acme_a", "metric_a"),
    ]
    bullet = _bullet(1, "reb_acme_a", "skill_a", "fact_a", "metric_a")
    (row,) = _derive(ledger, [bullet])
    for key in ("root_id", "skill_id", "fact_id", "metric_outcome_id", "graph_path_ids", "edge_ids", "citation_refs", "raw_chunk"):
        assert row[key] == bullet[key]
    _slice_accepts(ledger, [row])


def test_a_disjoint_root_row_carries_its_own_edges() -> None:
    ledger = [
        _row("role_episode_root", "reb_acme_a"),
        _row("leaf_skill", "reb_acme_a", "skill_a"),
        _row("source_fact", "reb_acme_a", "fact_a"),
        _row("role_episode_root", "reb_acme_c"),
        _row("leaf_skill", "reb_acme_c", "skill_c"),
        _row("source_fact", "reb_acme_c", "fact_c"),
    ]
    (row,) = _derive(ledger, [_bullet(1, "reb_acme_a", "skill_a", "fact_a")])
    assert _paths(row) == ("reb_acme_c", "skill_c", "fact_c", "")
    assert row["edge_ids"] == [
        stable_edge_id("reb_acme_c", "role_episode_contains_skill", "skill_c"),
        stable_edge_id("reb_acme_c", "role_episode_supported_by_fact", "fact_c"),
    ]
    _slice_accepts(ledger, [row])


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], "missing_or_ambiguous_source_authority_path"),
        ([_row("leaf_skill", "reb_x", "skill_x"), _row("leaf_skill", "reb_x", "skill_x")], "missing_or_ambiguous_source_authority_path"),
        ([_row("leaf_skill", "reb_x", "skill_x", ok=False)], "source_authority_not_pass"),
        ([{**_row("leaf_skill", "reb_x", "skill_x"), "authority": {"authority_pass": True, "targeting_consulted": True}}], "source_authority_targeting_boundary"),
        ([_row("leaf_skill", "reb_x", "skill_x")], ""),
    ],
)
def test_the_shared_path_test_names_each_slice_failure(rows: list[dict[str, Any]], expected: str) -> None:
    assert source_authority_path_failure(source_authority_index(rows), ("leaf_skill", "reb_x", "skill_x")) == expected
