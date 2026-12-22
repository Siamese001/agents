"""Headline pillars name their statement, the opener draws on one role, Skills prefers a category's own field."""

from __future__ import annotations

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import evaluate_executive_summary_opener_binding
from apps_rg.runtime.judges import grade_only_judge_packet, judge_evidence_statements as jes
from apps_rg.runtime.judges.judge_evidence_statements import EvidenceStatement
from apps_rg.runtime.sections import competency_term_slots
from apps_rg.runtime.validators.headline_x2 import check_headline_pillar_statement_binding

_STATEMENTS = (
    EvidenceStatement("reb_a", "claim_text", "Built a governed claims triage platform for regional insurers", "k1"),
    EvidenceStatement("reb_b", "claim_text", "Designed confidence-calibrated human escalation for agent decisions", "k2"),
    EvidenceStatement("reb_c", "architecture_scope_signals", "Privacy isolated advisory copilot", "k3"),
    EvidenceStatement("reb_c", "claim_text", "Shipped a privacy isolated advisory copilot for executives", "k4"),
)


@pytest.fixture(autouse=True)
def _packet_statements(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grade_only_judge_packet, "attach_episode_evidence", lambda packet: packet)
    monkeypatch.setattr(jes, "judge_evidence_statements", lambda packet, redact=None: _STATEMENTS)


def _row(text: str, facts: list[str], sid: str | None) -> dict:
    row: dict = {"claim_text": text, "source_fact_ids": facts}
    if sid is not None:
        row["statement_id"] = sid
    return row


def _check(z: dict) -> tuple[bool, dict, str | None]:
    line = "Production AI Leader | Claims Triage Platform | Human Escalation Design | " + z["claim_text"]
    ledger = [
        _row("Claims Triage Platform", ["reb_a"], "reb_a#1"),
        _row("Human Escalation Design", ["reb_b"], "reb_b#1"),
        z,
    ]
    return check_headline_pillar_statement_binding(headline_line=line, claim_ledger=ledger, allowed_fact_packet=[])


def test_pillar_naming_the_built_thing_of_its_delivered_statement_passes() -> None:
    ok, _obs, reason = _check(_row("Privacy-Isolated Advisory Copilot", ["reb_c"], "reb_c#2"))
    assert ok, reason


@pytest.mark.parametrize(
    ("z", "problem"),
    [
        (_row("Privacy-Isolated Advisory Copilot", ["reb_c"], None), "declares no statement_id"),
        (_row("Privacy-Isolated Advisory Copilot", ["reb_c"], "reb_c#9"), "not a statement the judges read"),
        (_row("Privacy-Isolated Advisory Copilot", ["reb_c"], "reb_c#1"), "capability label"),
        (_row("Privacy-Isolated Advisory Copilot", ["reb_a"], "reb_c#2"), "does not cite"),
        (_row("Agentic Delivery Platforms", ["reb_c"], "reb_c#2"), "only of generic words"),
        (_row("Quantum Ledger Copilot", ["reb_c"], "reb_c#2"), "content words"),
    ],
)
def test_pillar_without_its_own_delivered_statement_fails(z: dict, problem: str) -> None:
    ok, _obs, reason = _check(z)
    assert not ok
    assert problem in str(reason)


_PLAN = {"facts": [
    {"fact_id": "reb_u1", "employer_node_id": "employment_exp_unify_001"},
    {"fact_id": "reb_u2", "employer_node_id": "employment_exp_unify_001"},
    {"fact_id": "reb_s1", "employer_node_id": "employment_exp_slalom_001"},
]}
_OPENER = "AI executive who turned governed platform IP into $25M portfolio growth in regulated banking."


def test_opener_citing_several_facts_of_one_role_passes() -> None:
    ledger = [{"source_fact_ids": ["reb_u1", "reb_u2"], "opener_result": "$25M regulated banking"}]
    ok, detail = evaluate_executive_summary_opener_binding(_OPENER, ledger, "", _PLAN)
    assert ok, detail


def test_opener_merging_two_roles_fails() -> None:
    ledger = [{"source_fact_ids": ["reb_u1", "reb_s1"], "opener_result": "$25M regulated banking"}]
    ok, detail = evaluate_executive_summary_opener_binding(_OPENER, ledger, "", _PLAN)
    assert not ok
    assert detail.startswith("opener_merges_2_roles")


def test_category_fit_ranks_bound_root_only_skills_after_own_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        competency_term_slots, "_bundle_members_and_roots", lambda bid: (frozenset({"skill_member"}), frozenset({"reb_x"}))
    )
    monkeypatch.setattr(competency_term_slots, "_domain_bundle_map", lambda: ({"cloud": {"ccb_cloud"}}, set(), {}))
    monkeypatch.setattr(competency_term_slots, "_skill_domains", lambda: {"skill_mapped": "cloud", "skill_other": "data"})
    fit = competency_term_slots.competency_bundle_fit
    assert fit("ccb_cloud", "skill_member") == 0
    assert fit("ccb_cloud", "skill_mapped") == 0
    assert fit("ccb_cloud", "skill_other") == 1
