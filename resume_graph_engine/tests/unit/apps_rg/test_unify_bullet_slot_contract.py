"""Unify's bullet slots are career data, read from unify_role_episode_bundles.json (ruling 12/20/2026).

The slot contract names, in slot order, the role episode bundle that backs each base-resume Unify
bullet and the slots whose verified figure is protected. Code reads it; code restates none of it.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.repository_layout import apps_rg_package_root
from apps_rg.runtime.sections.unify_graph_role_episode_registry import (
    BUNDLES_PATH,
    load_bullet_slot_contract,
)

REPO = Path(__file__).resolve().parents[3]
APP_ROOT = apps_rg_package_root(REPO)
BASE_RESUME = APP_ROOT / "resume" / "base" / "amit_ayer_base_resume_v1.json"


def _contract() -> dict:
    return json.loads(BUNDLES_PATH.read_text(encoding="utf-8"))["bullet_slot_contract"]


def test_slots_are_the_base_resume_unify_bullets_in_order() -> None:
    base = json.loads(BASE_RESUME.read_text(encoding="utf-8"))
    unify = next(e for e in base["facts"]["employment"] if e["fact_id"] == "exp_unify_001")
    slot_ids, _, _ = load_bullet_slot_contract()
    assert slot_ids == tuple(b["bullet_id"] for b in unify["bullets"])


def test_engine_constants_are_the_data_file_contract() -> None:
    from apps_rg.runtime.sections.role_narrative_v2.employer_specs import UNIFY_NARRATIVE_C0_BULLET_PRIORITY
    from apps_rg.runtime.sections.unify_bullets_graph_evidence import UNIFY_LEDGER_METRIC_ANCHOR_SLOTS
    from apps_rg.runtime.sections.unify_role_episode_evidence import (
        UNIFY_BULLET_SLOT_BUNDLE_MAP,
        UNIFY_BULLET_SLOT_IDS,
        UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS,
    )
    from apps_rg.runtime.validators.unify_x2.constants import (
        PROTECTED_BULLET_DEFAULT,
        UNIFY_BULLET_IDS,
        UNIFY_METRIC_ANCHOR_RULES,
    )

    contract = _contract()
    assert UNIFY_BULLET_SLOT_BUNDLE_MAP == contract["slot_bundle_map"]
    assert UNIFY_BULLET_SLOT_IDS == tuple(contract["slot_bundle_map"])
    assert UNIFY_BULLET_IDS == UNIFY_BULLET_SLOT_IDS
    assert UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS == set(contract["metric_protected_slot_ids"])
    assert PROTECTED_BULLET_DEFAULT == contract["protected_figure_slot_id"]
    assert [(r.slot_id, list(r.needles), "all" if r.match_all else "any") for r in UNIFY_METRIC_ANCHOR_RULES] == [
        (r["slot_id"], r["needles"], r["match"]) for r in contract["metric_anchor_rules"]
    ]
    assert UNIFY_LEDGER_METRIC_ANCHOR_SLOTS == contract["ledger_metric_anchor_slots"]
    assert list(UNIFY_NARRATIVE_C0_BULLET_PRIORITY) == contract["narrative_priority_slot_ids"]


# Executable modules that once restated Unify slot ids or bound a figure to a slot. Prompt prose and
# placeholder fact ids in synthetic prompt-compile payloads are not slot bindings.
_SLOT_MODULES = (
    "runtime/sections/unify_role_episode_evidence.py",
    "runtime/validators/unify_x2/constants.py",
    "runtime/validators/unify_x2/anchor_and_role_checks.py",
    "runtime/validators/unify_x2/gate_evals.py",
    "runtime/c0/allocation/slot_candidates.py",
    "runtime/sections/role_narrative_v2/employer_specs.py",
    "runtime/sections/role_narrative_v2/prompt_and_generate.py",
    "runtime/sections/unify_bullets/provider_io.py",
    "runtime/sections/unify_bullets_graph_evidence.py",
    "runtime/package/resume_package_l6_audit.py",
)


@pytest.mark.parametrize("module", _SLOT_MODULES)
def test_no_unify_slot_id_is_restated_in_slot_modules(module: str) -> None:
    source = (APP_ROOT / module).read_text(encoding="utf-8")
    restated = [s for s in _contract()["slot_bundle_map"] if f'"{s}"' in source or f"'{s}'" in source]
    assert not restated, restated


def test_anchor_lookup_binds_figures_to_their_slots() -> None:
    from apps_rg.runtime.sections.unify_graph_role_episode_registry import load_unify_bullet_slot_contract

    contract = load_unify_bullet_slot_contract()
    for rule in _contract()["metric_anchor_rules"]:
        for needle in rule["needles"]:
            assert contract.anchor_slot_for(needle) in {rule["slot_id"]}
    with pytest.raises(ValueError, match="no Unify metric anchor rule"):
        contract.anchor_slot_for("$999M")


def _write(tmp_path: Path, mutate) -> Path:
    doc = json.loads(BUNDLES_PATH.read_text(encoding="utf-8"))
    mutate(doc)
    path = tmp_path / "unify_role_episode_bundles.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d.pop("bullet_slot_contract"), "missing"),
        (lambda d: d["bullet_slot_contract"].update(slot_bundle_map={}), "missing or empty"),
        (lambda d: d["bullet_slot_contract"]["slot_bundle_map"].update(bul_unify_001="reb_unify_unknown"), "unknown bundle"),
        (
            lambda d: d["bullet_slot_contract"]["slot_bundle_map"].update(
                bul_unify_002=d["bullet_slot_contract"]["slot_bundle_map"]["bul_unify_001"]
            ),
            "distinct bundle",
        ),
        (lambda d: d["bullet_slot_contract"].update(metric_protected_slot_ids=["bul_unify_999"]), "not a slot"),
        (lambda d: d["bullet_slot_contract"].update(protected_figure_slot_id="bul_unify_001"), "protected_figure_slot_id"),
        (
            lambda d: d["bullet_slot_contract"]["metric_anchor_rules"].append(
                {"slot_id": "bul_unify_002", "needles": ["$1M"], "match": "any"}
            ),
            "metric anchor rule slot",
        ),
        (
            lambda d: d["bullet_slot_contract"].update(
                metric_anchor_rules=[r for r in d["bullet_slot_contract"]["metric_anchor_rules"] if r["slot_id"] != "bul_unify_004"]
            ),
            "has no metric anchor rule",
        ),
        (lambda d: d["bullet_slot_contract"]["ledger_metric_anchor_slots"].update(fact_x="bul_unify_002"), "not a metric-protected slot"),
        (lambda d: d["bullet_slot_contract"].update(numeric_tail_slot_ids=["bul_unify_999"]), "not a slot"),
        (lambda d: d["bullet_slot_contract"].update(narrative_priority_slot_ids=["bul_unify_001"]), "every slot exactly once"),
        (lambda d: d["bullet_slot_contract"].update(narrative_base_proof_slot_ids=[]), "non-empty list"),
    ],
)
def test_invalid_contract_fails_closed(tmp_path: Path, mutate, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_bullet_slot_contract(_write(tmp_path, mutate))
