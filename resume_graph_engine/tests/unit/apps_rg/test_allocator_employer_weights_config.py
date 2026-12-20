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
    # 159 until NEW-6 removed the ai_ml_platform boost for a role episode no bundle defines.
    assert total == 158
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
        # NEW-6: shape-valid entries that name nothing live, or sit outside the documented ranges.
        (
            lambda d: d["archetype_root_boosts"]["ai_ml_platform"]["root_boosts"].update(
                reb_slalom_bi_temporal_knowledge_graph_hybrid_retrieval=1.9
            ),
            "names role episode 'reb_slalom_bi_temporal_knowledge_graph_hybrid_retrieval' that does not exist",
        ),
        (lambda d: d["fde_root_boosts"].update(reb_no_such_episode=2.0), "fde_root_boosts names role episode"),
        (lambda d: d["fde_section_roots"]["headline"].append("reb_unify_runtime_reliability_governance"), "not eligible for headline"),
        (lambda d: d["fde_section_roots"].update(no_such_section=["reb_slalom_agentic_client_delivery"]), "names section"),
        (lambda d: d["archetype_root_boosts"]["cloud_arch"]["root_boosts"].update(reb_slalom_ecosystem_accelerators=-1e9), "outside the allowed range"),
        (lambda d: d["archetype_root_boosts"]["cloud_arch"]["root_boosts"].update(reb_slalom_ecosystem_accelerators=0.0), "outside the allowed range"),
        (lambda d: d["fde_root_boosts"].update(reb_slalom_agentic_client_delivery=4.5), "outside the allowed range"),
        (lambda d: d.update(fde_section_root_boost=-2.5), "fde_section_root_boost = -2.5 is outside"),
        (lambda d: d["metric_alignment_boosts"][0].update(boost=1.5), "outside the allowed range"),
        (lambda d: d["metric_alignment_boosts"][0].update(metric_outcome_id="metric_no_such_outcome"), "approved linked metric outcome"),
        (lambda d: d["metric_alignment_boosts"][0].update(section_id="ey_bullets"), "no bundle linking it is eligible"),
        (lambda d: d["metric_alignment_boosts"][0]["target_role_profiles"].append("no_such_profile"), "selector profile"),
        (lambda d: d["profile_to_archetype"].update(no_such_profile="cloud_arch"), "selector profile"),
        (lambda d: d["track1_candidates_by_profile"]["quant_risk_hpc"].append("no_such_lane"), "employer lane"),
        (lambda d: d["default_track1_candidates"].append("ey"), "repeats"),
        (lambda d: d["archetype_root_boosts"]["cloud_arch"]["triggers"].append("Kafka Streams"), "lowercase"),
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


def test_a_repeated_key_fails_closed_instead_of_keeping_the_last(tmp_path: Path) -> None:
    text = default_allocator_employer_weights_path().read_text(encoding="utf-8")
    text = text.replace('"fde_section_root_boost": 2.5,', '"fde_section_root_boost": 2.5,\n  "fde_section_root_boost": 9.0,', 1)
    path = tmp_path / "allocator_employer_weights.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(AllocatorEmployerWeightsError, match="repeated keys"):
        load_allocator_employer_weights_from(path)


def test_the_shipped_config_names_only_live_ids_within_range() -> None:
    """NEW-6: every id resolves in today's bundle graphs and registries, every boost sits in range."""
    ref = weights_mod.live_allocator_reference_data()
    weights = allocator_employer_weights()
    referenced = {root for _, boosts in weights.archetype_root_boosts.values() for root in boosts}
    referenced |= set(weights.fde_root_boosts) | {r for roots in weights.fde_section_roots.values() for r in roots}
    assert referenced <= set(ref.sections_by_role_episode)
    low, high = weights_mod.ROLE_EPISODE_BOOST_RANGE
    boosts = [b for _, bs in weights.archetype_root_boosts.values() for b in bs.values()]
    boosts += [*weights.fde_root_boosts.values(), weights.fde_section_root_boost]
    assert all(low < b <= high for b in boosts)
    low, high = weights_mod.METRIC_ALIGNMENT_BOOST_RANGE
    assert all(low < rule.boost <= high for rule in weights.metric_alignment_boosts)


def test_reference_data_failure_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.sections import role_episode_bundle_registry

    monkeypatch.setattr(role_episode_bundle_registry, "ROLE_EPISODE_BUNDLE_DIR", tmp_path)
    with pytest.raises(AllocatorEmployerWeightsError, match="no role-episode bundle graphs"):
        load_allocator_employer_weights_from(default_allocator_employer_weights_path())
