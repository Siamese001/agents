"""Summary sentences tie work to an approved result, and a team states a result of its own claim.

Run 49: both OpenAI CLI judges answered distinct_mechanism_to_outcome NO, quoting "owned the work end to end, from new
business and executive relationships through delivery". The head-count claim states no result, the writer was
not told so, and the leadership-scope check took the noun "delivery" for an outcome. Joining the team to other
work's result was tried next, and both judges refused every such draft, so that is refused here too.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_NO_STATED_RESULT,
    EXEC_SUMMARY_SEVERAL_RESULTS,
    evaluate_executive_summary_leadership_scope,
    executive_summary_claim_result,
    executive_summary_claim_results_block,
    executive_summary_stated_result_rule,
    executive_summary_text_states_result,
)
from apps_rg.runtime.sections.executive_summary_v2 import prompt_and_generate as pg
from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import run_executive_summary_v2_x2_gates
from apps_rg.runtime.validators.exec_summary_x2.summary_result_checks import (
    EXEC_SUMMARY_STATED_RESULT_GATE_ID,
    summary_stated_result_gate,
)

TEAM, PLATFORM, GOVERNANCE = "reb_team", "reb_platform", "reb_governance"


def _row(n: int, root: str, outcome: str, metric: str = "") -> dict[str, object]:
    return {"claim_unit_id": f"executive_summary:claim:0{n}", "section_id": "executive_summary", "root_id": root, "root_claim_text": "Work.", "root_claim_outcome": outcome, "metric_text": metric}


TEAM_ROW = _row(2, TEAM, "Led 105 software engineers and data leaders across a leading energy and utility company, managing all client relationships, delivery execution, and sales pipeline")
PLATFORM_ROW = _row(3, PLATFORM, "Delivered policy-gated, replayable multi-agent execution with audit-grade proof bundles across regulated enterprise deployments.")
GOVERNANCE_ROW = _row(1, GOVERNANCE, "", "40% faster regulatory compliance submissions via LLM document intelligence")


def _plan(*rows: dict[str, object]) -> dict[str, object]:
    facts = [{"fact_id": row["root_id"], "claim_text": f"{row['metric_text']} {row['root_claim_outcome']}"} for row in rows]
    return {"facts": facts, "graph_allocation_binding": {"assignments": list(rows)}, "assignments": list(rows)}


GROWN_ROW = {
    **_row(2, TEAM, "Generated $22M in IP-led revenue, expanded gross margins by 20%, and scaled product engineering capacity.", "20% gross margin expansion"),
    "root_claim_text": "Productized core AI platform capabilities into repeatable IP and scaled the engineering organization from 8 to 28",
}
PLAN_ROWS = (GOVERNANCE_ROW, TEAM_ROW, PLATFORM_ROW)
OPENING = "AI executive who built an agent platform whose every step can be replayed and audited."
RUN49_FINAL = "For a leading utility, headed 105 software engineers and data leaders across analytics and digital operations, and owned the work end to end, from new business and executive relationships through delivery."
RUN49_EARLIER = "For a leading utility, headed 105 software engineers and data leaders and answered to its executives for both new business and delivery."
RUN46_PLATFORM = "Architected and owned a multi-layer agentic AI platform with a control plane that sets how agents route work, grounds their answers in a knowledge graph, and confines their tool use to a sandbox."
JOINED = "Led 105 software engineers and data leaders for a leading energy and utility company, and for banks deployed document-reading AI that made regulatory submissions 40% faster."


def _gate(sentences: list[str], cited: list[list[str]], rows: tuple[dict[str, object], ...] = PLAN_ROWS) -> dict[str, object]:
    ledger = [{"claim_text": s, "source_fact_ids": ids} for s, ids in zip(sentences, cited, strict=True)]
    return summary_stated_result_gate(sentences, ledger, _plan(*rows))


@pytest.fixture(autouse=True)
def _assignments(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.sections import executive_summary_allocated_claims as claims

    def rows(plan: dict[str, object] | None) -> list[object]:
        return list((plan or {}).get("assignments") or ())

    monkeypatch.setattr(claims, "summary_assignments", rows)
    monkeypatch.setattr(pg, "summary_assignments", rows)


@pytest.mark.parametrize("sentence", [RUN49_FINAL, RUN49_EARLIER])
def test_run49_team_sentence_fails_both_checks(sentence: str) -> None:
    gate = _gate([OPENING, sentence], [[PLATFORM], [TEAM]])
    assert gate["pass"] is False and gate["observed_value"][0]["problem"] == "team_alone_without_an_approved_result"
    assert executive_summary_stated_result_rule() in gate["failure_reason"]
    assert evaluate_executive_summary_leadership_scope(sentence)[0] is False


def test_a_result_word_does_not_excuse_a_team_told_alone() -> None:
    made_up = "Led 105 software engineers and data leaders for a utility and accelerated its releases."
    assert _gate([OPENING, made_up], [[PLATFORM], [TEAM]])["pass"] is False


def test_a_team_joined_to_other_works_result_is_refused() -> None:
    gate = _gate([OPENING, JOINED], [[PLATFORM], [TEAM, GOVERNANCE]])
    assert gate["pass"] is False and gate["observed_value"][0]["problem"] == "team_sentence_omits_the_approved_result"


@pytest.mark.parametrize(
    ("sentence", "second"),
    [
        # Two live drafts; both judges answered NO on the second, "without saying what the team delivered".
        ("Led 105 software engineers and data leaders for a leading energy and utility company, and in insurance architected AI assistants for underwriting and claims that grounded their answers in governed, auditable company knowledge.", GOVERNANCE),
        ("For a leading utility, led 105 software engineers and data leaders and held every executive client relationship, and set AI governance rules for banks.", GOVERNANCE),
        ("For a leading utility, led 105 software engineers and data leaders and kept the sales pipeline, and wrote AI governance policy for banks.", GOVERNANCE),
        ("Led 105 software engineers and data leaders for a leading energy and utility company, held its executive relationships, and in insurance architected AI assistants for underwriting.", GOVERNANCE),
        ("Led 105 software engineers and data leaders for a utility, cut its costs 15%, and for banks wrote regulatory compliance policy.", GOVERNANCE),
        ("Led 105 software engineers and data leaders for a utility, improved its audit readiness, and architected a multi-agent platform.", PLATFORM),
        ("Led 105 software engineers and data leaders for a utility, and delivered a multi-agent platform.", PLATFORM),
    ],
)
def test_other_work_in_the_sentence_never_stands_in_for_the_teams_result(sentence: str, second: str) -> None:
    gate = _gate([OPENING, sentence], [[PLATFORM], [TEAM, second]])
    assert gate["pass"] is False and gate["observed_value"][0]["problem"] == "team_sentence_omits_the_approved_result"
    assert gate["observed_value"][0]["approved_result"] in gate["failure_reason"]


def test_the_leadership_check_takes_only_an_outcome() -> None:
    held = "For a leading utility, headed 105 software engineers and data leaders and held every executive client relationship."
    auditable = "Led 105 software engineers and data leaders for a utility, and in insurance architected assistants with auditable answers."
    for sentence in (held, auditable):
        assert evaluate_executive_summary_leadership_scope(sentence)[0] is False
    own = "Scaled the engineering organization from 8 to 28 engineers and expanded gross margins by 20%."
    assert evaluate_executive_summary_leadership_scope(own)[0] is True


GROWTH_ALONE = (
    "For a commercial AI platform business, scaled the engineering organization from 8 to 28 specialists.",
    "For a commercial AI platform business, scaled the engineering organization from 8 to 28 specialists along with its operating model.",
    "Scaled the engineering organization from 8 to 28.",
)


@pytest.mark.parametrize("sentence", GROWTH_ALONE)
def test_a_teams_growth_alone_fails_both_checks(sentence: str) -> None:
    gate = _gate([OPENING, sentence], [[PLATFORM], [TEAM]], (GROWN_ROW, PLATFORM_ROW))
    assert [f["problem"] for f in gate["observed_value"]] == ["team_sentence_omits_the_approved_result"]
    assert evaluate_executive_summary_leadership_scope(sentence)[0] is False


def test_the_verb_of_a_teams_growth_is_no_other_result() -> None:
    row = _row(2, TEAM, "Grew the practice from 8 to 28 engineers and grew repeat client work.")
    rows = (row, PLATFORM_ROW)
    alone = "For a consultancy, grew the practice from 8 to 28 engineers."
    told = "For a consultancy, grew repeat client work while growing the practice from 8 to 28 engineers."
    assert _gate([OPENING, alone], [[PLATFORM], [TEAM]], rows)["pass"] is False
    assert _gate([OPENING, told], [[PLATFORM], [TEAM]], rows)["pass"] is True


def test_growth_counts_for_a_claim_with_no_other_result_and_figures_of_the_work_always_count() -> None:
    only = {**_row(2, TEAM, "Scaled the engineering organization from 8 to 28 specialists."), "root_claim_text": "Ran the engineering organization."}
    assert _gate([OPENING, GROWTH_ALONE[0]], [[PLATFORM], [TEAM]], (only, PLATFORM_ROW))["pass"] is True
    margin = "Expanded gross margins by 20% while growing the engineering organization from 8 to 28 specialists."
    assert _gate([OPENING, margin], [[PLATFORM], [TEAM]], (GROWN_ROW, PLATFORM_ROW))["pass"] is True


def test_a_team_with_its_own_result_states_it() -> None:
    grew = _row(2, TEAM, "Grew the practice from 8 to 28 engineers and earned $22M in platform revenue.")
    told = "Grew the practice from 8 to 28 engineers and earned $20M+ in platform revenue."
    bare = "Ran a practice of 28 engineers and kept its client relationships."
    assert _gate([OPENING, told], [[PLATFORM], [TEAM]], (grew, PLATFORM_ROW))["pass"] is True
    assert _gate([OPENING, bare], [[PLATFORM], [TEAM]], (grew, PLATFORM_ROW))["pass"] is False


def test_either_part_of_a_two_part_result_is_enough() -> None:
    row = {**_row(2, TEAM, "Stewarded $25M+ in client work, sustaining core workstreams with zero red escalations."), "root_claim_text": TEAM_ROW["root_claim_outcome"]}
    told = "Led 105 software engineers and data leaders for a leading utility, keeping its core workstreams free of red escalations."
    bare = "Led 105 software engineers and data leaders for a leading utility, keeping every executive relationship."
    assert _gate([OPENING, told], [[PLATFORM], [TEAM]], (row, PLATFORM_ROW))["pass"] is True
    floored = told.replace("105", "100+")
    assert _gate([OPENING, floored], [[PLATFORM], [TEAM]], (row, PLATFORM_ROW))["pass"] is True
    assert _gate([OPENING, bare], [[PLATFORM], [TEAM]], (row, PLATFORM_ROW))["pass"] is False


def test_a_figure_the_writer_was_not_shown_is_not_quoted_back() -> None:
    plan = {**_plan(GROWN_ROW, PLATFORM_ROW), "facts": []}
    bare = "Ran an organization of 28 engineers and kept its client relationships."
    ledger = [{"claim_text": OPENING, "source_fact_ids": [PLATFORM]}, {"claim_text": bare, "source_fact_ids": [TEAM]}]
    gate = summary_stated_result_gate([OPENING, bare], ledger, plan)
    assert gate["pass"] is False and "20%" not in str(gate["observed_value"])


@pytest.mark.parametrize(
    ("text", "states"),
    [
        ("Halved review time for underwriters.", True),
        ("Doubled the renewal rate.", True),
        ("Scaled the engineering organization from 8 to 28.", True),
        ("Took spend from $2M to $5M.", True),
        ("Led 28 engineers.", False),
    ],
)
def test_growth_and_halving_are_results_and_a_size_is_not(text: str, states: bool) -> None:
    assert executive_summary_text_states_result(text) is states


# Live drafts 4 and 5 on run 49's posting: the judges answered every check YES on the first and refused
# distinct_mechanism_to_outcome on the second, where both sentences tell the same conversion.
PRODUCT_4 = "Converted one-off client projects into reusable platform services deployed across enterprise lines of business, and generated $22M in revenue from that intellectual property."
TEAM_4 = "For a commercial AI platform business, scaled the engineering organization from 8 to 28 specialists along with its operating model, and expanded gross margins by 20%."
PRODUCT_5 = "Commercialized core AI agent functions as packaged services for enterprise business lines, generating $22M in revenue from repeatable intellectual property."
TEAM_5 = "Scaled the engineering organization from 8 to 28 specialists as custom client projects were converted into reusable software, and expanded gross margins by 20%."


def test_two_results_of_one_claim_fill_two_sentences_with_two_mechanisms() -> None:
    second = {**GROWN_ROW, "claim_unit_id": "executive_summary:claim:04", "metric_text": "$22M IP-led revenue"}
    rows = (GROWN_ROW, PLATFORM_ROW, second)
    assert _gate([OPENING, TEAM_4, PRODUCT_4], [[PLATFORM], [TEAM], [TEAM]], rows)["pass"] is True
    gate = _gate([OPENING, TEAM_5, PRODUCT_5], [[PLATFORM], [TEAM], [TEAM]], rows)
    assert [f["problem"] for f in gate["observed_value"]] == ["repeats_how_the_work_was_productized"]
    assert "sentences 2 and 3 cite one claim" in gate["failure_reason"]
    assert _gate([OPENING, TEAM_5, PRODUCT_5], [[PLATFORM], [TEAM], [GOVERNANCE]], (*rows, GOVERNANCE_ROW))["pass"] is True
    block = executive_summary_claim_results_block(rows)
    assert block.count(f"- {TEAM}") == 1 and f"({EXEC_SUMMARY_SEVERAL_RESULTS}): 20% gross margin expansion / $22M" in block


def test_a_teams_growth_beside_its_money_is_one_sentence_and_not_a_second_result() -> None:
    block = executive_summary_claim_results_block([{**GROWN_ROW, "metric_text": "$22M IP-led revenue"}])
    assert EXEC_SUMMARY_SEVERAL_RESULTS not in block
    assert "$22M IP-led revenue / Productized core AI platform capabilities" in block and "from 8 to 28" in block


def test_the_rule_keeps_the_sources_credit_and_never_joins_a_team_to_other_work() -> None:
    rule = executive_summary_stated_result_rule()
    assert "WHO GETS THE CREDIT" in rule and "the result belongs to that last measure alone" in rule
    assert "never one borrowed from other work" in rule and "A TEAM WITH NO RESULT" not in rule
    system = pg.render_v2_system_prompt(pg.load_v2_prompt_template())
    assert "the one sentence that holds two" not in system and "A TEAM WITH NO RESULT" not in system


def test_run46_platform_sentence_fails_and_a_stated_effect_passes() -> None:
    assert _gate([OPENING, RUN46_PLATFORM], [[GOVERNANCE], [PLATFORM]])["observed_value"][0]["problem"] == "states_no_result"
    accepted = "Architected a control plane with routing policy and sandboxed tools, so agent actions follow explicit rules."
    assert _gate([OPENING, accepted], [[GOVERNANCE], [PLATFORM]])["pass"] is True


def test_nothing_is_demanded_where_no_claim_states_a_result() -> None:
    assert _gate([OPENING, RUN49_FINAL], [[TEAM], [TEAM]], (TEAM_ROW,))["pass"] is True
    plain = _row(3, PLATFORM, "")
    assert _gate([OPENING, RUN46_PLATFORM], [[GOVERNANCE], [PLATFORM]], (GOVERNANCE_ROW, plain))["pass"] is True


def test_a_head_count_is_a_size_and_not_a_result() -> None:
    assert executive_summary_claim_result(TEAM_ROW) == ""
    assert executive_summary_claim_result(GOVERNANCE_ROW).startswith("40% faster")
    assert not executive_summary_text_states_result("Headed 105 software engineers through delivery.")
    assert executive_summary_text_states_result("Tightened validation and made the work ready for auditors to review.")


def test_the_writer_is_told_the_rule_and_which_claims_state_a_result() -> None:
    assert executive_summary_stated_result_rule() in pg.render_v2_system_prompt(pg.load_v2_prompt_template())
    block = executive_summary_claim_results_block(PLAN_ROWS)
    assert f"- {TEAM}: {EXEC_SUMMARY_NO_STATED_RESULT}" in block and f"- {GOVERNANCE}: 40% faster" in block
    masked = executive_summary_claim_results_block(PLAN_ROWS, lambda fact_id, text: f"[{fact_id}]")
    assert f"- {GOVERNANCE}: [{GOVERNANCE}]" in masked and "40%" not in masked
    assert executive_summary_claim_results_block(()) == ""
    user = pg.build_v2_prompt_messages(target_company="Acme", target_title="Chief AI Officer", jd_text="Lead AI.", briefing_text="", compact_verified_facts=[], allowed_fact_ids_ordered=[TEAM], selected_fact_plan=_plan(*PLAN_ROWS))[1]["content"]
    assert "CLAIM_RESULTS (" in user


def test_the_summary_x2_runner_applies_the_gate() -> None:
    gates = run_executive_summary_v2_x2_gates(
        resume_display_text=f"{OPENING} {RUN49_FINAL}", claim_ledger=[{"claim_text": OPENING, "source_fact_ids": [PLATFORM]}, {"claim_text": RUN49_FINAL, "source_fact_ids": [TEAM]}],
        parsed_output={}, allowed_fact_ids={TEAM, PLATFORM}, verified_numbers=frozenset({"105"}), verified_corpus_lower="", target_company="Acme", jd_text="", selected_fact_plan=_plan(*PLAN_ROWS),
    )
    assert [g["pass"] for g in gates if g["gate_id"] == EXEC_SUMMARY_STATED_RESULT_GATE_ID] == [False]


def test_the_two_checks_agree_in_the_x2_runner() -> None:
    ids = {EXEC_SUMMARY_STATED_RESULT_GATE_ID, "x2_executive_summary_leadership_scope_present"}
    bare = "Ran an organization of 28 engineers and kept its client relationships."
    for sentence, passes in ((TEAM_4, True), (bare, False), (GROWTH_ALONE[1], False)):
        gates = run_executive_summary_v2_x2_gates(
            resume_display_text=f"{OPENING} {sentence}", claim_ledger=[{"claim_text": OPENING, "source_fact_ids": [PLATFORM]}, {"claim_text": sentence, "source_fact_ids": [TEAM]}],
            parsed_output={}, allowed_fact_ids={TEAM, PLATFORM}, verified_numbers=frozenset({"8", "28", "20%"}), verified_corpus_lower="", target_company="Acme", jd_text="", selected_fact_plan=_plan(GROWN_ROW, PLATFORM_ROW),
        )
        assert {g["gate_id"]: g["pass"] for g in gates if g["gate_id"] in ids} == dict.fromkeys(ids, passes)
