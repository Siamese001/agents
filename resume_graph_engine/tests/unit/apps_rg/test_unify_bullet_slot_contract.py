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
    from apps_rg.runtime.sections.unify_role_episode_evidence import (
        UNIFY_BULLET_SLOT_BUNDLE_MAP,
        UNIFY_BULLET_SLOT_IDS,
        UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS,
    )
    from apps_rg.runtime.validators.unify_x2.constants import (
        METRIC_ANCHOR_BULLET_004,
        PROTECTED_BULLET_DEFAULT,
        UNIFY_BULLET_IDS,
    )

    contract = _contract()
    assert UNIFY_BULLET_SLOT_BUNDLE_MAP == contract["slot_bundle_map"]
    assert UNIFY_BULLET_SLOT_IDS == tuple(contract["slot_bundle_map"])
    assert UNIFY_BULLET_IDS == UNIFY_BULLET_SLOT_IDS
    assert UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS == set(contract["metric_protected_slot_ids"])
    assert {PROTECTED_BULLET_DEFAULT, METRIC_ANCHOR_BULLET_004} <= UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS


@pytest.mark.parametrize(
    "module",
    ["runtime/sections/unify_role_episode_evidence.py", "runtime/validators/unify_x2/constants.py"],
)
def test_slot_ids_are_not_restated_in_the_slot_modules(module: str) -> None:
    source = (APP_ROOT / module).read_text(encoding="utf-8")
    for slot_id, bundle_id in _contract()["slot_bundle_map"].items():
        assert f'"{slot_id}": "{bundle_id}"' not in source
    # The validator keeps two named roles (protected slot, lifecycle-metric slot); nothing else.
    restated = [s for s in _contract()["slot_bundle_map"] if f'"{s}"' in source]
    assert len(restated) <= 2, restated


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
    ],
)
def test_invalid_contract_fails_closed(tmp_path: Path, mutate, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_bullet_slot_contract(_write(tmp_path, mutate))
