"""ADV4-4: the allocator's employer constants come from one config file, unchanged, and fail closed.

The per-archetype role-episode boosts, the forward-deployed boosts, the profile ladders and the
IBM joint-revenue +0.5 metric boost were code literals in ``c0_perf_sync_helpers`` and
``allocation/slot_candidates``. They now live in ``apps_rg/config/allocator_employer_weights.json``
and the allocator reads them through ``allocator_employer_weights``. Saved-run allocations were
proved byte-identical before and after the move (``b6/alloc_probe.py``, ``b6/alloc_jobs_probe.py``).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from apps_rg.runtime.c0 import allocator_employer_weights as weights_mod
from apps_rg.runtime.c0.allocator_employer_weights import (
    AllocatorEmployerWeightsError,
    allocator_employer_weights,
    default_allocator_employer_weights_path,
    load_allocator_employer_weights_from,
)

_C0 = Path(weights_mod.__file__).resolve().parent


def _config() -> dict:
    return json.loads(default_allocator_employer_weights_path().read_text(encoding="utf-8"))


def test_the_ibm_joint_revenue_boost_is_read_from_config_and_equals_the_old_value() -> None:
    weights = allocator_employer_weights()
    for profile in ("insurance_it_strategy", "ai_partnerships_gtm"):
        assert weights.metric_alignment_boost(
            section_id="ibm_bullets", metric_outcome_id="metric_ibm_20pct_joint_revenue_growth", target_role_profile=profile
        ) == 0.5
    assert weights.metric_alignment_boost(
        section_id="ibm_bullets", metric_outcome_id="metric_ibm_20pct_joint_revenue_growth", target_role_profile="svp_agentic_engineering"
    ) == 0.0
    assert weights.metric_alignment_boost(
        section_id="unify_bullets", metric_outcome_id="metric_ibm_20pct_joint_revenue_growth", target_role_profile="insurance_it_strategy"
    ) == 0.0


def test_the_hand_set_role_episode_weights_live_in_config_not_code() -> None:
    weights = allocator_employer_weights()
    total = sum(len(boosts) for _, boosts in weights.archetype_root_boosts.values()) + len(weights.fde_root_boosts)
    assert total == 159
    assert weights.archetype_root_boosts["ai_partnerships_gtm"][1]["reb_ibm_aws_alliance_partner_cosell_gtm"] == 2.4
    assert weights.archetype_for_profile("insurance_it_strategy") == "insurance_domain"
    assert weights.archetype_for_profile("no_such_profile") == "cloud_arch"
    assert weights.track1_candidates_for_profile("banking_model_risk_ai") == ("ey", "early_career")
    assert weights.track1_candidates_for_profile("no_such_profile") == ("early_career", "ey", "insurtech")
    # No role-episode weight table and no metric boost literal is left in the allocator code.
    for rel in ("c0_perf_sync_helpers.py", "allocation/slot_candidates.py"):
        src = (_C0 / rel).read_text(encoding="utf-8")
        assert "metric_ibm_20pct_joint_revenue_growth" not in src
        assert "_ARCHETYPE_ROOT_BOOSTS" not in src and "_TRACK1_CANDIDATES_BY_PROFILE" not in src
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Dict) and node.keys:
                keys = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                assert not any(k.startswith("reb_") for k in keys), f"{rel}: role-episode weight table at line {node.lineno}"


def test_a_missing_config_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(AllocatorEmployerWeightsError, match="missing"):
        load_allocator_employer_weights_from(tmp_path / "allocator_employer_weights.json")


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda d: d.update(schema_version="v0"), "schema_version"),
        (lambda d: d["archetype_root_boosts"]["cloud_arch"]["root_boosts"].update(reb_x="high"), "finite number"),
        (lambda d: d["metric_alignment_boosts"][0].pop("boost"), "boost"),
        (lambda d: d["profile_to_archetype"].update(new_profile="no_such_archetype"), "does not define"),
        (lambda d: d.update(track1_candidates_by_profile={}), "track1_candidates_by_profile"),
    ],
)
def test_a_malformed_config_fails_closed(tmp_path: Path, mutate, reason: str) -> None:
    doc = _config()
    mutate(doc)
    path = tmp_path / "allocator_employer_weights.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(AllocatorEmployerWeightsError, match=reason):
        load_allocator_employer_weights_from(path)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(AllocatorEmployerWeightsError, match="unreadable"):
        load_allocator_employer_weights_from(path)
