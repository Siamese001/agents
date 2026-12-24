"""apps-test-model: LAW. A role narrative names the group it led in a clause of its own.

Run 2186a600ca45 (run 41), ibm_narrative: ROLE_SCOPE said only "Say in the sentence that the role led
them", and review found the writer hanging a mechanism off the team phrase (a "team with <mechanism>"
build), so the sentence read as a stitched fact list. The Slalom narrative of the same run,
"Directed 105 software engineers and data leaders serving an energy and utility company, with a mandate
to move enterprise AI and analytics work into production ...", keeps the group in its own clause. The
shared ROLE_SCOPE wording now says how to name the group, for every role narrative that gets the block.
"""
from __future__ import annotations

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    DETAIL_OWNERSHIP_SLICE_KEY,
    ROLE_SCOPE_GATE_ID,
    ROLE_SCOPE_SLICE_KEY,
    ROLE_SCOPE_TEAM_CLAUSE_RULE,
    ROLE_SCOPE_TEAM_SETTING_OWN_RULE,
    reserved_details_prompt_block,
    role_scope_gates,
    role_scope_prompt_block,
)

# Who each role led, as run 41's allocation stated it.
IBM_LED = "20-member distributed global team"
SLALOM_LED = "105 software engineers and data leaders"
# Run 41's final Slalom narrative sentence (verbatim).
SLALOM_SENTENCE = (
    "Directed 105 software engineers and data leaders serving an energy and utility company, with a mandate "
    "to move enterprise AI and analytics work into production, including agentic and regulatory compliance "
    "solutions."
)


def _plan(led: str) -> dict:
    return {DETAIL_OWNERSHIP_SLICE_KEY: {ROLE_SCOPE_SLICE_KEY: {"led": [led]}}}


def test_every_role_scope_block_says_to_end_the_team_clause_at_the_group() -> None:
    for led in (IBM_LED, SLALOM_LED):
        block = role_scope_prompt_block(_plan(led))
        assert f"who it led: {led}." in block
        assert ROLE_SCOPE_TEAM_CLAUSE_RULE in block
        # Every narrative writer reads ROLE_SCOPE through the reserved-details block.
        assert ROLE_SCOPE_TEAM_CLAUSE_RULE in reserved_details_prompt_block(_plan(led))


def test_the_rule_forbids_a_fact_hung_off_the_team_and_allows_the_slalom_shape() -> None:
    rule = ROLE_SCOPE_TEAM_CLAUSE_RULE
    assert "object of a leading verb" in rule
    assert "never hang another fact, system, control or result off the team phrase" in rule
    assert "'a 20-member team with model lineage controls'" in rule
    # The Slalom narrative's two continuations are both allowed; whom the group served only where the
    # executive summary does not already say it (test_coherence_plan_evidence.py).
    assert "whom or where the group served may follow it" in ROLE_SCOPE_TEAM_SETTING_OWN_RULE
    assert "'..., with a mandate to ...'" in rule


def test_the_slalom_sentence_still_passes_the_role_scope_gate() -> None:
    rows = role_scope_gates(SLALOM_SENTENCE, _plan(SLALOM_LED))
    assert [r["gate_id"] for r in rows] == [ROLE_SCOPE_GATE_ID]
    assert rows[0]["pass"] is True


def test_no_led_group_means_no_block() -> None:
    assert role_scope_prompt_block({}) == ""
