"""The summary's leadership claim is one that states a result, money first, and a team with none stays in its own section.

Operator decision of 12/22/2026: the summary tells the team that grew from 8 to 28 with its $22M in revenue; the
105-person team appears only in its own section.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.slot_candidates import _executive_summary_slot_specs
from apps_rg.runtime.c0.summary_leadership_claim import choose_summary_leadership_claim, money_metric_texts
from apps_rg.runtime.contracts.metric_lexical_primitives import states_only_configured_shares


def _root(claim: str, outcome: str, score: float = 1.0) -> dict[str, Any]:
    return {"claim_text": claim, "claim_action": claim, "claim_outcome": outcome, "ranking_score": score}


NO_RESULT = _root("Led 105 software engineers and data leaders across a utility", "Led 105 software engineers and data leaders across a utility, managing all client relationships", 9.0)
GROWN = _root("Scaled the engineering organization from 8 to 28", "Generated $22M in revenue and expanded gross margins by 20%.")
NO_TEAM = _root("Deployed document AI for banks", "Accelerated regulatory submissions by 40%.", 9.0)


def test_a_resultless_leadership_episode_is_never_told_by_the_summary() -> None:
    chosen = choose_summary_leadership_claim({"reb_team": (NO_RESULT, []), "reb_grown": (GROWN, []), "reb_ai": (NO_TEAM, [])})
    assert (chosen.root_id, chosen.yielded_root_ids) == ("reb_grown", ("reb_team",))
    alone = choose_summary_leadership_claim({"reb_team": (NO_RESULT, []), "reb_ai": (NO_TEAM, [])})
    assert (alone.root_id, alone.yielded_root_ids) == ("", ("reb_team",))


def test_a_leadership_episode_that_earned_money_comes_before_a_better_fitting_one_that_did_not() -> None:
    better_fit = {**NO_RESULT, "ranking_score": 9.0}
    chosen = choose_summary_leadership_claim({"reb_fit": (better_fit, ["15% lower delivery cost"]), "reb_money": (GROWN, ["$22M in revenue"])})
    assert chosen.root_id == "reb_money" and chosen.yielded_root_ids == ()


def test_work_that_leads_nobody_never_carries_the_leadership_claim() -> None:
    assert choose_summary_leadership_claim({"reb_ai": (NO_TEAM, [])}).root_id == ""


def test_money_is_the_leadership_claims_first_result() -> None:
    assert money_metric_texts(["20% gross margin expansion", "$22M IP-led revenue", "team scaled from 8 to 28"]) == ["$22M IP-led revenue"]


@pytest.mark.parametrize(
    ("text", "setting"),
    [
        ("ambiguity gating with a 20% confidence margin and 65% floor", True),
        ("20% gross margin expansion", False),
        ("expanded gross margins by 20%", False),
        ("reducing false positives by 20%", False),
        ("cut errors 30% with a 65% floor", False),
        ("no share at all", False),
    ],
)
def test_a_share_that_configures_the_work_is_not_a_share_it_achieved(text: str, setting: bool) -> None:
    assert states_only_configured_shares(text) is setting


def _plan(profile: str, credentials: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(root_id: str, lane: str, root: dict[str, Any], metrics: tuple[tuple[str, str], ...]) -> None:
        base = {"role_episode_bundle_id": root_id, "root_id": root_id, "authority_pass": True, "employer_lane": lane}
        rows.append({**base, **root, "candidate_type": "role_episode_root", "candidate_id": root_id})
        rows.append({**base, "candidate_type": "leaf_skill", "candidate_id": f"skill_{root_id}"})
        rows.append({**base, "candidate_type": "source_fact", "candidate_id": f"fact_{root_id}"})
        rows.extend({**base, "candidate_type": "metric_outcome", "candidate_id": mid, "metric": text, "approved": True} for mid, text in metrics)

    add("reb_team", "slalom", NO_RESULT, ())
    add("reb_other", "slalom", NO_TEAM, ())
    add("reb_grown", "unify", GROWN, (("m_margin", "20% gross margin expansion"), ("m_money", "$22M IP-led revenue")))
    add("reb_ai", "unify", NO_TEAM, (("m_forty", "40% faster submissions"),))
    add("reb_older", "ibm", NO_TEAM, ())
    plan = {"graph_candidate_decision_ledger": rows}
    return _executive_summary_slot_specs(plan, mandate_route={"selector_profile": profile, "credential_elevation_ids": list(credentials)})


@pytest.mark.parametrize(
    ("profile", "credentials", "slot"),
    [("svp_agentic_engineering", (), 2), ("ai_partnerships_gtm", (), 4), ("ai_partnerships_gtm", ("cert_fsa_001",), 2)],
)
def test_every_kind_of_posting_tells_the_leadership_claim_with_its_money_result(profile: str, credentials: tuple[str, ...], slot: int) -> None:
    specs = {spec["slot_id"]: spec for spec in _plan(profile, credentials)}
    assert len(specs) == 4
    leading = specs.pop(f"executive_summary:claim:{slot:02d}")
    assert (leading["bound_root_id"], leading["required_metric_ids"], leading["metric_required"]) == ("reb_grown", ("m_money",), True)
    assert all("reb_team" in spec["excluded_root_ids"] for spec in specs.values())
