"""The base resume's held IBM figures ($15M, 30%) reach no rendered section (12/18 ruling, 12/20 check).

The base resume keeps IBM's $15M and 30% in its IBM mandate line, bullets[1] and bullets[4], the value
bar and metrics_summary; the operator holds both everywhere. Each test follows one base location to
the producer that reads it and checks, with the shared held-figure predicate, that the figure stops
there. Model-free: no provider call.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from apps_rg.repository_layout import apps_rg_package_root
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    EXECUTIVE_SUMMARY_HELD_FIGURES,
    VALUE_BAR_SECTION_ID,
    held_figures_for_section,
    scan_held_figures,
    scan_ibm_held_figures,
)

APP = apps_rg_package_root()
BASE_PATH = APP / "resume/base/amit_ayer_base_resume_v1.json"
IBM = "exp_ibm_001"


def _base() -> dict[str, Any]:
    return json.loads(BASE_PATH.read_text(encoding="utf-8"))


def _ibm(base: dict[str, Any]) -> dict[str, Any]:
    return next(e for e in base["facts"]["employment"] if e["fact_id"] == IBM)


def test_the_base_resume_still_carries_the_held_figures() -> None:
    """Guard: the checks below are only meaningful while the base resume holds these figures."""
    base = _base()
    ibm = _ibm(base)
    assert scan_ibm_held_figures(ibm["mandate_line"]) == ["$15M"]
    assert "30%" in scan_ibm_held_figures(ibm["bullets"][1]["text"])
    assert "$15M" in scan_ibm_held_figures(ibm["bullets"][4]["text"])
    items = [i for col in base["facts"]["value_bar"] for i in col["items"]]
    assert "$15M Cloud Co-Sell" in items and "30%-40% Cost Takeout" in items
    assert "30%" in base["facts"]["metrics_summary"]["total_cost_reduction"]


def test_the_value_bar_holds_the_summary_figures() -> None:
    assert held_figures_for_section(VALUE_BAR_SECTION_ID) == EXECUTIVE_SUMMARY_HELD_FIGURES
    assert {"$15M", "30%"} <= set(EXECUTIVE_SUMMARY_HELD_FIGURES)


def test_value_bar_section_states_no_held_figure() -> None:
    from apps_rg.l2_recipe.modular_rg_output_builder import value_bar_from_base

    base = _base()
    value_bar = value_bar_from_base(base)
    assert value_bar is not None and len(value_bar) == len(base["facts"]["value_bar"])
    for column in value_bar:
        for text in (column["header"], *column["items"]):
            assert not scan_held_figures(text, section_id=VALUE_BAR_SECTION_ID), text
    kept = [i for col in value_bar for i in col["items"]]
    assert "$15M Cloud Co-Sell" not in kept and "30%-40% Cost Takeout" not in kept
    # Only held items are dropped; every other item keeps its base wording and order.
    expected = [
        i for col in base["facts"]["value_bar"] for i in col["items"]
        if not scan_held_figures(i, section_id=VALUE_BAR_SECTION_ID)
    ]
    assert kept == expected and "$30M IBM Portfolio" in kept


def test_ibm_role_header_states_no_held_figure() -> None:
    from apps_rg.l2_recipe.modular_rg_output_builder import experience_header_extras
    from apps_rg.runtime.base_resume_employment import employment_header

    base = _base()
    for emp in base["facts"]["employment"]:
        extras = experience_header_extras(emp)
        header = employment_header(emp["fact_id"])
        for text in (*header.values(), *extras.values()):
            assert not scan_ibm_held_figures(str(text)), (emp["fact_id"], text)
        if not scan_ibm_held_figures(str(emp.get("mandate_line") or "")):
            assert extras.get("mandate_line") == str(emp.get("mandate_line") or "").strip() or not emp.get("mandate_line")
    assert "mandate_line" not in experience_header_extras(_ibm(base))


def test_ibm_employment_anchor_offers_no_held_figure() -> None:
    from apps_rg.runtime.c0.c0_fact_anchor import hydrate_judge_allowed_fact_packet_rows

    for compact in (False, True):
        rows = hydrate_judge_allowed_fact_packet_rows(existing_facts=[], target_ids=[IBM], compact_schema=compact)
        assert [r["fact_id"] for r in rows] == [IBM]
        text = json.dumps(rows, ensure_ascii=False)
        assert not scan_ibm_held_figures(text), (compact, text[:300])


def test_metrics_summary_has_no_runtime_reader() -> None:
    readers = [
        str(p.relative_to(APP))
        for p in APP.rglob("*.py")
        if "metrics_summary" in p.read_text(encoding="utf-8") and "/tests/" not in str(p)
        and not p.name.startswith("apply_")
    ]
    assert readers == []


@pytest.mark.parametrize("bullet_index", [1, 4])
def test_held_ibm_bullet_metrics_are_never_offered_to_a_holding_section(bullet_index: int) -> None:
    from apps_rg.runtime.c0.allocation.slot_candidates import slot_may_offer_metric

    bullet = _ibm(_base())["bullets"][bullet_index]
    for section in ("ibm_bullets", "ibm_narrative"):
        assert not slot_may_offer_metric(section, bullet["bullet_id"], bullet["metric_raw"])
        assert not slot_may_offer_metric(section, bullet["bullet_id"], bullet["text"])
    assert scan_held_figures(bullet["text"], section_id="executive_summary")


def test_base_skills_and_headline_inputs_state_no_held_figure() -> None:
    skills = _base()["facts"]["skills"]
    text = json.dumps(skills, ensure_ascii=False)
    assert not scan_held_figures(text, section_id="executive_summary"), re.findall(r".{0,40}\$15M.{0,20}", text)
