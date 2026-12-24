"""The operator's 12/23/2026 ruling on the InsurTech reporting time: the times are right, the 65% is not."""

from __future__ import annotations

import json
from pathlib import Path

from apps_rg.runtime.contracts.metric_lexical_primitives import is_quantified_metric_outcome_text

_SOURCE = Path(__file__).resolve().parents[4] / "src/apps_rg"
_BUNDLES = _SOURCE / "fact_inventory/insurtech_role_episode_bundles.json"
_BASE_RESUME = _SOURCE / "resume/base/amit_ayer_base_resume_v1.json"
_METRIC = "metric_insurtech_reporting_latency_reduction"


def test_the_reporting_result_states_the_times_and_no_percentage() -> None:
    doc = json.loads(_BUNDLES.read_text(encoding="utf-8"))
    node = doc["metric_outcome_nodes"][_METRIC]
    assert node["approved"] is True
    for text in (node["metric"], node["claim_text"], doc["approved_metric_outcome_ids"][_METRIC]):
        assert "from 12 hours to under 45 minutes" in text
        assert "%" not in text
        assert is_quantified_metric_outcome_text(text), "it must still count as a measured result"


def test_the_dropped_percentage_is_stated_nowhere_for_this_role() -> None:
    assert "65%" not in _BUNDLES.read_text(encoding="utf-8")
    resume = _BASE_RESUME.read_text(encoding="utf-8")
    assert "cutting batch reporting from 12 hours to under 45 minutes" in resume
    assert "latency by 65%" not in resume
