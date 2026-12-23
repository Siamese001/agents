"""The executive summary never ends a sentence on a purpose its cited facts do not state.

Live OpenAI CLI rehearsal on run 44 (a7df330a02c9): sentence 3 closed with "so autonomous agents act
only within defined boundaries"; its one cited fact names the control plane, route policy, grounding
and sandboxed tool execution, and nothing of boundaries or autonomous agents. The judge scored
verified_claim_entailment NO. The writer is now told the rule and X2 fails the clause before any judge.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_PURPOSE_CONNECTORS,
    executive_summary_growth_rule,
    executive_summary_live_use_rule,
    executive_summary_purpose_clause_rule,
)
from apps_rg.runtime.sections.executive_summary_v2 import prompt_and_generate as pg
from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import run_executive_summary_v2_x2_gates
from apps_rg.runtime.validators.exec_summary_x2.purpose_clause_checks import (
    EXEC_SUMMARY_GROWTH_GATE_ID,
    EXEC_SUMMARY_LIVE_USE_GATE_ID,
    EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID,
    executive_summary_purpose_clause_gates,
    unstated_growth_claims,
    unstated_live_use_claims,
    unstated_purpose_clauses,
)

FACT_ID = "reb_unify_agentic_platform_architecture"
FACT = {
    "fact_id": FACT_ID,
    "claim_text": (
        "Architected and owned a multi-layer agentic AI platform control plane with deterministic route "
        "policy, GraphRAG grounding, and sandboxed tool execution"
    ),
    "raw_chunk": (
        "Designed and operationalized governed agentic AI platform capabilities for regulated enterprise "
        "workflows, including deterministic routing, multi-agent orchestration, GraphRAG retrieval, sandboxed "
        "execution, policy gating, validation controls, and replayable execution traces."
    ),
    "domain": "SVP Engineering agentic AI platform control-plane architecture",
}
PLAN = {"facts": [FACT]}
RUN44 = (
    "Architected and owned a multi-layer agentic AI platform control plane with deterministic route policy, "
    "knowledge grounding, and sandboxed tool execution so autonomous agents act only within defined boundaries."
)
GROUNDED = (
    "Architected and owned a multi-layer agentic AI platform control plane with deterministic route policy, "
    "knowledge grounding, and sandboxed tool execution for regulated enterprise workflows."
)
GROUNDED_PURPOSE = (
    "Architected a multi-layer agentic AI platform control plane with sandboxed execution so regulated "
    "enterprise workflows run with policy gating and replayable execution traces."
)


def _ledger(sentence: str) -> list[dict[str, object]]:
    return [{"claim_text": sentence, "source_fact_ids": [FACT_ID]}]


def test_run44_purpose_clause_fails_and_the_fact_bound_sentence_passes() -> None:
    found = unstated_purpose_clauses([RUN44], _ledger(RUN44), PLAN)
    assert [f["clause"] for f in found] == ["so autonomous agents act only within defined boundaries"]
    assert {"autonomous", "boundaries", "only"} <= set(found[0]["unstated_words"])
    gate = executive_summary_purpose_clause_gates([RUN44], _ledger(RUN44), PLAN)[0]
    assert gate["gate_id"] == EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID and gate["pass"] is False
    assert "No unstated purpose" in gate["failure_reason"]
    assert executive_summary_purpose_clause_gates([GROUNDED], _ledger(GROUNDED), PLAN)[0]["pass"] is True


def test_a_purpose_clause_its_fact_states_passes() -> None:
    assert unstated_purpose_clauses([GROUNDED_PURPOSE], _ledger(GROUNDED_PURPOSE), PLAN) == []


def test_a_sentence_citing_no_plan_fact_is_left_to_the_ledger_gates() -> None:
    ledger = [{"claim_text": RUN44, "source_fact_ids": ["fact_not_in_plan"]}]
    assert unstated_purpose_clauses([RUN44], ledger, PLAN) == []


def test_the_summary_x2_runner_applies_the_gate() -> None:
    gates = run_executive_summary_v2_x2_gates(
        resume_display_text=RUN44, claim_ledger=_ledger(RUN44), parsed_output={"resume_display_text": RUN44},
        allowed_fact_ids={FACT_ID}, verified_numbers=frozenset(), verified_corpus_lower=FACT["raw_chunk"].lower(),
        target_company="", jd_text="", selected_fact_plan=PLAN,
    )
    row = next(g for g in gates if g["gate_id"] == EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID)
    assert row["pass"] is False


def test_the_writer_is_told_the_rule_the_gate_applies() -> None:
    rule = executive_summary_purpose_clause_rule()
    for connector in EXEC_SUMMARY_PURPOSE_CONNECTORS:
        if not connector.startswith("which"):
            assert f"'{connector}'" in rule
    system = pg.render_v2_system_prompt(pg.load_v2_prompt_template())
    assert rule in system


# A judge refused this sentence (12/22/2026): the fact says the platform was built for regulated
# workflows, never that it was running them for anyone.
WIDENED = (
    "Engineering executive who owned the roadmap and architecture for a production agentic AI platform "
    "running regulated workflows for financial institutions."
)


def test_a_live_use_its_fact_does_not_state_fails_before_any_judge() -> None:
    assert [f["clause"] for f in unstated_live_use_claims([WIDENED], _ledger(WIDENED), PLAN)] == [
        "platform running regulated workflows for financial institutions"
    ]
    gates = run_executive_summary_v2_x2_gates(
        resume_display_text=WIDENED, claim_ledger=_ledger(WIDENED), parsed_output={"resume_display_text": WIDENED},
        allowed_fact_ids={FACT_ID}, verified_numbers=frozenset(), verified_corpus_lower=FACT["raw_chunk"].lower(),
        target_company="", jd_text="", selected_fact_plan=PLAN,
    )
    row = next(g for g in gates if g["gate_id"] == EXEC_SUMMARY_LIVE_USE_GATE_ID)
    assert row["pass"] is False and executive_summary_live_use_rule() in row["failure_reason"]


def test_a_live_use_the_fact_states_and_a_built_for_claim_pass() -> None:
    live = {"facts": [{**FACT, "raw_chunk": FACT["raw_chunk"] + " The platform has been live in production since March."}]}
    assert unstated_live_use_claims([WIDENED], _ledger(WIDENED), live) == []
    for sentence in (GROUNDED, "Built agent runs that clients could replay and audit."):
        assert unstated_live_use_claims([sentence], _ledger(sentence), PLAN) == []


def test_the_writer_is_told_the_live_use_rule() -> None:
    assert executive_summary_live_use_rule() in pg.render_v2_system_prompt(pg.load_v2_prompt_template())


MANAGED = "Led a delivery team, managing client relationships and commercial sales pipeline growth across two regions."
GREW = "Led a delivery team and grew the sales pipeline across two regions."


def _plan(text: str) -> dict:
    return {"facts": [{**FACT, "claim_text": text, "raw_chunk": text, "domain": "delivery"}]}


def test_managing_a_thing_is_not_growing_it() -> None:
    """Round 4 of run 48's fixes: a repair turned "managing ... sales pipeline growth" into a result."""
    # A count of something else, run together with the clause as stored chunks are, is no figure for the pipeline.
    for fact in (MANAGED, "Managing client relationships and sales pipeline 40 engineers across two regions."):
        assert unstated_growth_claims([GREW], _ledger(GREW), _plan(fact)) == [
            {"sentence": 1, "clause": "grew the sales pipeline"}
        ]
    row = next(
        g for g in executive_summary_purpose_clause_gates([GREW], _ledger(GREW), _plan(MANAGED))
        if g["gate_id"] == EXEC_SUMMARY_GROWTH_GATE_ID
    )
    assert row["pass"] is False and executive_summary_growth_rule() in row["failure_reason"]


@pytest.mark.parametrize(
    ("sentence", "fact"),
    [
        (GREW, "Grew the sales pipeline across two regions."),
        (GREW, "Built a $4M sales pipeline across two regions."),
        ("Expanded gross margins by 20%.", "Commercialized the platform, delivering 20% gross margin expansion."),
        ("Managed client relationships and the sales pipeline.", MANAGED),
        ("Grew the engineering team from 8 to 28.", "Scaled the organization from 8 to 28 specialists."),
    ],
)
def test_a_growth_the_fact_states_passes(sentence: str, fact: str) -> None:
    assert unstated_growth_claims([sentence], _ledger(sentence), _plan(fact)) == []


def test_the_writer_is_told_the_growth_rule() -> None:
    assert executive_summary_growth_rule() in pg.render_v2_system_prompt(pg.load_v2_prompt_template())
