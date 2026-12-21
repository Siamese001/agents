"""An operator ruling on how a role relates to its teams is one constant the writer and X2 both read.

Live OpenAI CLI rehearsal on run 44 (a7df330a02c9): the IBM narrative said "directed a 20-member
distributed global team"; the evidence says the role guided that team and directed handoffs across
it, and the operator ruled IBM team work is "guided", never "led", "managed" or "directed". The saved
plan carried no role-scope relation, so the role-scope gate passed it. The ruling now gates every
IBM section from the draft alone and the writers are told the same verbs.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EMPLOYER_TEAM_RELATION_GATE_ID,
    EMPLOYER_TEAM_RELATION_RULINGS,
    ROLE_SCOPE_LEADING_VERB_FORMS,
    employer_team_relation_gates,
    employer_team_relation_rule,
    employer_team_relation_ruling,
)
from apps_rg.runtime.validators.ibm_bullets_x2 import run_ibm_bullets_x2_gates
from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates

RUN44_IBM_NARRATIVE = (
    "Steered the IBM architecture and delivery remit for regulated banks and insurers, spanning AWS "
    "modernization, governed data foundations, and ML risk decision support, and directed a 20-member "
    "distributed global team across EMEA, APAC, and North America."
)
GUIDED = RUN44_IBM_NARRATIVE.replace("directed a 20-member", "guided a 20-member")


def _team_gate(gates: list) -> object:
    return next(g for g in gates if g.gate_id == EMPLOYER_TEAM_RELATION_GATE_ID)


def test_run44_ibm_narrative_fails_and_the_guided_wording_passes() -> None:
    bad = employer_team_relation_gates(RUN44_IBM_NARRATIVE, "ibm_narrative")[0]
    assert bad["pass"] is False
    assert bad["observed_value"]["upgraded_relations"] == ["directed a 20-member distributed global team"]
    assert "guided" in bad["failure_reason"]
    assert employer_team_relation_gates(GUIDED, "ibm_narrative")[0]["pass"] is True


@pytest.mark.parametrize(
    "text",
    [
        "Led a 20-member distributed sales team through regulated pursuits.",
        "Managed the delivery team across three banks.",
        "Served as head of the architecture team.",
        "Built and scaled an engineering organization.",
    ],
)
def test_every_leading_verb_or_leadership_noun_on_a_team_fails(text: str) -> None:
    assert employer_team_relation_gates([text], "ibm_bullets")[0]["pass"] is False


@pytest.mark.parametrize(
    "text",
    [
        "Directed technical discovery-to-architecture handoffs across a 20-member distributed global team.",
        "Explainable anomaly models packaged for compliance teams reduced false positives by 20%.",
        "Guided a 20-member distributed sales team through regulated pursuits.",
        "Directed decision-support data models for executive budget decisions.",
    ],
)
def test_work_reached_across_a_team_or_guided_is_not_an_upgrade(text: str) -> None:
    assert employer_team_relation_gates([text], "ibm_bullets")[0]["pass"] is True


def test_both_ibm_x2_runners_apply_the_ruling() -> None:
    narrative = run_ibm_narrative_x2_gates(
        narrative_sentence=RUN44_IBM_NARRATIVE, parsed_output=None, claim_ledger=[], jd_text="",
        runtime_generation_status="REAL_LLM", companion_bullet_texts=None,
    )
    assert _team_gate(narrative).pass_ is False
    bullets = run_ibm_bullets_x2_gates(
        bullets=[{"bullet_text": "Directed a 20-member distributed global team that shipped risk models."}],
        parsed_output=None, claim_ledger=[], allowed_fact_ids=set(), jd_text="", runtime_generation_status="REAL_LLM",
    )
    assert _team_gate(bullets).pass_ is False


def test_writer_rule_and_gate_read_one_constant() -> None:
    ruling = employer_team_relation_ruling("ibm_narrative")
    assert ruling is not None and ruling in EMPLOYER_TEAM_RELATION_RULINGS
    assert employer_team_relation_ruling("ibm_bullets") is ruling
    assert employer_team_relation_ruling("unify_narrative") is None
    assert employer_team_relation_rule("unify_bullets") == ""
    assert employer_team_relation_gates("Led a 20-member team.", "unify_bullets") == []
    rule = employer_team_relation_rule("ibm_bullets")
    for base in ruling.allowed_verb_bases:
        assert f"'{ROLE_SCOPE_LEADING_VERB_FORMS[base][0]}'" in rule
    for verb in ("led", "managed", "directed"):
        assert f"'{verb}'" in rule


def test_both_ibm_writers_are_told_the_ruling() -> None:
    from pathlib import Path

    import apps_rg.runtime.sections.ibm_bullets_pa as bullets_pa
    import apps_rg.runtime.sections.ibm_narrative_pa as narrative_pa

    for module, section_id in ((bullets_pa, "ibm_bullets"), (narrative_pa, "ibm_narrative")):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert f"employer_team_relation_rule('{section_id}')" in source
