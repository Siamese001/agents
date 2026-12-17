"""apps-test-model: LAW. A role narrative names a group with the relation its evidence states, and
never upgrades it to leading the group.

Run a7df330a02c9 (run 44), ibm_narrative: the role's only statement of a team was two approved scope
metrics on its own role episodes, "technical discovery-to-architecture handoffs directed across a
20-member distributed global team spanning EMEA, APAC, and North America" and "executive AWS partner
architecture workshops and adoption-readiness governance across a 20-member distributed global team
...". The writer was told "who it led: 20-member distributed global team" and to make the group "the
object of a leading verb ('led', 'directed', 'managed', 'built')". Its first draft said "managed a
20-member distributed global team" and the claim judge answered narrative_episode_grounding NO
(HALLUCINATED_FACT); run 41 drew "leading a 20-member distributed global team". X2 passed both.

The role-scope contract now carries the evidence's own relation to each group, read from its words:
the governing verb or link word, the qualifiers, and the clause. Both IBM metrics cite one verified
source fact, "... guiding a 20-member distributed sales team ..." (the same group: same figure, same
group noun), so the group is guided: the writer may say the role "guided" it, with the metrics' regions,
and the role-scope gate fails "managed", "led", "leading" or "directed" for it (operator decision on
run a7df330a02c9). A group the evidence relates only through a link word ("across") takes no leading
verb at all. A relation the evidence states as leadership ("Led 105 software engineers and data
leaders", "scaled the engineering organization from 8 to 28") is unchanged. The judges get the same
evidence words the writer got.
"""
from __future__ import annotations

from typing import Any

import pytest

import apps_rg.runtime.c0.c0_fact_anchor as c0_fact_anchor
from apps_rg.runtime.c0.allocation.detail_ownership import (
    ROLE_SCOPE_METRIC_SOURCE_FIELD,
    decide_detail_ownership,
    scope_metric_for_root,
)
from apps_rg.runtime.c0.c0_fact_anchor import build_judge_allowed_fact_packet, select_disjoint_narrative_candidates
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    ROLE_SCOPE_GATE_ID,
    ROLE_SCOPE_LEADERSHIP_NOUNS,
    ROLE_SCOPE_LEADING_VERB_FORMS,
    ROLE_SCOPE_RELATION_GUIDES,
    ROLE_SCOPE_RELATION_LEADS,
    ROLE_SCOPE_RELATION_LINKED,
    ROLE_SCOPE_RELATION_UNSTATED,
    ROLE_SCOPE_TEAM_CLAUSE_RULE,
    reserved_detail_gates,
    reserved_details_prompt_block,
    role_scope_judge_evidence,
)
from apps_rg.runtime.quality.resume_details import (
    role_scope_relations,
    same_role_scope_group,
    upgraded_role_scope_relations,
)

_TEAM = "20-member distributed global team"
_REGIONS = "spanning EMEA, APAC, and North America"
# Run 44's two IBM scope metrics (root_scope_metric_text on the narrative's derived rows), verbatim.
_HANDOFF_METRIC = f"technical discovery-to-architecture handoffs directed across a {_TEAM} {_REGIONS}"
_WORKSHOP_METRIC = (
    f"executive AWS partner architecture workshops and adoption-readiness governance across a {_TEAM} {_REGIONS}"
)
# The verified source fact both metrics cite (provenance_source_refs), as the candidate fact ledger states it.
_SOURCE_FACT_ID = "fact_sales_accounts_003"
_SOURCE_FACT = (
    "Oversaw strategic sales engagements for top-tier financial institutions across EMEA, APAC, and North "
    "America, guiding a 20-member distributed sales team and securing multimillion-dollar transactions."
)
_GUIDING = "guiding a 20-member distributed sales team"
# Run 44's first draft and final sentence (lanes/ibm_narrative/provider_response.json, ibm_narrative_output.txt),
# and run 41's wording, verbatim.
_RUN44_FIRST_DRAFT = (
    "Steered AWS cloud modernization and ML risk analytics for regulated banking and insurance clients at IBM, "
    "and managed a 20-member distributed global team."
)
_RUN44_FINAL = (
    "Steered the IBM architecture and delivery remit for regulated banking and insurance accounts, spanning "
    "cloud-native AWS platforms and ML for risk and compliance, and directed a 20-member distributed global team "
    "across EMEA, APAC, and North America."
)
_RUN41_WORDING = "leading a 20-member distributed global team with model lineage built for regulatory audit"
_GUIDED = (
    "Steered AWS cloud modernization and ML risk analytics for regulated banking and insurance clients at IBM, "
    "and guided a 20-member distributed global team spanning EMEA, APAC, and North America."
)
_FAITHFUL = (
    "Steered AWS cloud modernization and ML risk analytics for regulated banking and insurance clients at IBM, "
    "directing technical discovery-to-architecture handoffs across a 20-member distributed global team "
    "spanning EMEA, APAC, and North America."
)


@pytest.mark.parametrize(
    ("text", "statement", "relation", "governor", "verb", "qualifiers", "evidence"),
    [
        (_HANDOFF_METRIC, _TEAM, ROLE_SCOPE_RELATION_LINKED, "across", "directed", _REGIONS, _HANDOFF_METRIC),
        (_WORKSHOP_METRIC, _TEAM, ROLE_SCOPE_RELATION_LINKED, "across", "", _REGIONS, _WORKSHOP_METRIC),
        (
            "Directed technical discovery-to-solution architecture handoffs across a 20-member distributed global team "
            "serving top-tier financial institutions.",
            _TEAM, ROLE_SCOPE_RELATION_LINKED, "across", "Directed", "serving top-tier financial institutions",
            "Directed technical discovery-to-solution architecture handoffs across a 20-member distributed global "
            "team serving top-tier financial institutions",
        ),
        (
            "Led 105 software engineers and data leaders across 33 enterprise AI charters for a utility.",
            "105 software engineers and data leaders", ROLE_SCOPE_RELATION_LEADS, "Led", "Led",
            "across 33 enterprise AI charters for a utility", "Led 105 software engineers and data leaders",
        ),
        (
            "Leadership of 105 software engineers and data leaders across 33 enterprise AI charters",
            "105 software engineers and data leaders", ROLE_SCOPE_RELATION_LEADS, "Leadership of", "",
            "across 33 enterprise AI charters", "Leadership of 105 software engineers and data leaders",
        ),
        (
            "Productized platform capabilities into commercial IP and scaled the engineering organization from 8 to 28",
            "engineering organization from 8 to 28", ROLE_SCOPE_RELATION_LEADS, "scaled", "scaled", "",
            "scaled the engineering organization from 8 to 28",
        ),
        # The upper end of a growth is governed by whatever governs the growth, not by its "to".
        (
            "Scaled ML engineering organization from 8 to 28 specialists",
            "28 specialists", ROLE_SCOPE_RELATION_LEADS, "Scaled", "Scaled", "",
            "Scaled ML engineering organization from 8 to 28 specialists",
        ),
        # A guiding verb: the role guided the group, it did not lead it. "and securing ..." is another
        # clause, not a qualifier of the group.
        (
            _SOURCE_FACT, "20-member distributed sales team", ROLE_SCOPE_RELATION_GUIDES, "guiding", "guiding", "",
            _GUIDING,
        ),
        (
            "105 software engineers and data leaders spanning 33 AI and analytics charters.",
            "105 software engineers and data leaders", ROLE_SCOPE_RELATION_UNSTATED, "", "",
            "spanning 33 AI and analytics charters",
            "105 software engineers and data leaders spanning 33 AI and analytics charters",
        ),
    ],
)
def test_the_relation_is_read_from_the_evidence_words(
    text: str, statement: str, relation: str, governor: str, verb: str, qualifiers: str, evidence: str
) -> None:
    row = next(r for r in role_scope_relations(text) if r["statement"] == statement)
    assert (row["relation"], row["governor"], row["verb"], row["qualifiers"], row["evidence"]) == (
        relation, governor, verb, qualifiers, evidence
    )


def test_an_adjective_leading_word_is_no_governor() -> None:
    # "a growing team": the -ing form after a determiner describes the group; "across" still links it.
    assert upgraded_role_scope_relations("Ran handoffs across a growing 20-member distributed global team.", [_TEAM]) == []
    assert upgraded_role_scope_relations("Led the growing 20-member distributed global team.", [_TEAM]) == [
        "Led the growing 20-member distributed global team"
    ]


def _ibm_plan(*, with_source: bool = True) -> dict[str, Any]:
    """Run 44's IBM narrative rows as the allocation stamps them: scope metrics on derived rows, each
    with the verified source fact the metric cites (``ROLE_SCOPE_METRIC_SOURCE_FIELD``)."""
    common = {"section_id": "ibm_narrative", "employer_lane": "ibm", "counts_toward_global_uniqueness": False}
    source = {ROLE_SCOPE_METRIC_SOURCE_FIELD: [{"fact_id": _SOURCE_FACT_ID, "text": _SOURCE_FACT}]} if with_source else {}
    return {
        "assignments": [
            {
                **common, "candidate_id": "d1", "root_id": "reb_ibm_customer_success_value_realization",
                "root_claim_text": "Ran client value-realization motions that connected adoption progress, stakeholder "
                "alignment, and expansion readiness",
                "root_scope_metric_outcome_id": "metric_ibm_executive_workshop_adoption_cadence",
                "root_scope_metric_text": _WORKSHOP_METRIC,
                **source,
            },
            {
                **common, "candidate_id": "d2", "root_id": "reb_ibm_presales_solution_engineering",
                "root_claim_text": "Led AWS Partner pre-sales solution engineering, executive architecture workshops, and "
                "commercial pilot validation across global financial-services pursuits",
                "root_scope_metric_outcome_id": "metric_ibm_presales_discovery_to_solution_handoff",
                "root_scope_metric_text": _HANDOFF_METRIC,
                **source,
            },
        ]
    }


def _section(plan: dict[str, Any], section_id: str) -> dict[str, Any]:
    return {"detail_ownership": decide_detail_ownership(plan, locked_lines=())[section_id]}


def _gate(sentence: str, section: dict[str, Any]) -> dict[str, Any]:
    return next(g for g in reserved_detail_gates(sentence, section) if g["gate_id"] == ROLE_SCOPE_GATE_ID)


def test_the_same_group_is_read_across_wordings() -> None:
    assert same_role_scope_group(_TEAM, "20-member distributed sales team")
    assert not same_role_scope_group(_TEAM, "12-member distributed global team")
    assert not same_role_scope_group(_TEAM, "20-member distributed global organization")


def test_the_ibm_narrative_contract_carries_the_evidence_relation_not_a_bare_group() -> None:
    scope = _section(_ibm_plan(), "ibm_narrative")["detail_ownership"]["role_scope"]
    assert scope["led"] == [_TEAM]
    (statement,) = scope["statements"]
    assert statement["relation"] == ROLE_SCOPE_RELATION_GUIDES
    assert [
        (ev["relation"], ev["evidence"], ev["verb"], ev["governor"], ev["qualifiers"], ev["source_field"], ev["source_id"])
        for ev in statement["relation_evidence"]
    ] == [
        (ROLE_SCOPE_RELATION_GUIDES, _GUIDING, "guiding", "guiding", "", ROLE_SCOPE_METRIC_SOURCE_FIELD, _SOURCE_FACT_ID),
        (ROLE_SCOPE_RELATION_LINKED, _WORKSHOP_METRIC, "", "across", _REGIONS, "root_scope_metric_text",
         "metric_ibm_executive_workshop_adoption_cadence"),
        (ROLE_SCOPE_RELATION_LINKED, _HANDOFF_METRIC, "directed", "across", _REGIONS, "root_scope_metric_text",
         "metric_ibm_presales_discovery_to_solution_handoff"),
    ]
    # Without the cited source fact, the metrics alone only link the role's work to the team.
    (linked,) = _section(_ibm_plan(with_source=False), "ibm_narrative")["detail_ownership"]["role_scope"]["statements"]
    assert linked["relation"] == ROLE_SCOPE_RELATION_LINKED
    assert [ev["evidence"] for ev in linked["relation_evidence"]] == [_WORKSHOP_METRIC, _HANDOFF_METRIC]


def test_the_ibm_writer_is_told_the_team_was_guided_and_not_led() -> None:
    block = reserved_details_prompt_block(_section(_ibm_plan(), "ibm_narrative"))
    assert "<ROLE_SCOPE>" in block
    assert "who it led" not in block and ROLE_SCOPE_TEAM_CLAUSE_RULE not in block
    assert f'The verified facts say the role guided the {_TEAM}, not that it led or managed it: "{_GUIDING}".' in block
    assert f'"{_HANDOFF_METRIC}"' in block and f'"{_WORKSHOP_METRIC}"' in block
    assert "with that verb ('guided'), or reach the group through their own link word ('across')" in block
    assert f"'{_REGIONS}'" in block
    assert f"'guided a {_TEAM} {_REGIONS}' keeps it" in block
    # The prompt names every verb and noun the gate checks; the facts' own verb is not among them.
    forbidden = block.split("any other leading verb (", 1)[1].split(")", 1)[0]
    assert all(f"'{forms[0]}'" in forbidden for base, forms in ROLE_SCOPE_LEADING_VERB_FORMS.items() if base != "guide")
    assert "'guided'" not in forbidden
    assert all(f"'{noun}'" in block for noun in ROLE_SCOPE_LEADERSHIP_NOUNS)
    assert f"'managed a {_TEAM}'" in block and f"'led a {_TEAM}'" in block and f"'directed a {_TEAM}'" in block


def test_a_group_the_facts_only_link_to_takes_no_leading_verb() -> None:
    block = reserved_details_prompt_block(_section(_ibm_plan(with_source=False), "ibm_narrative"))
    assert f"The verified facts name the {_TEAM} but do not say the role led it." in block
    assert "their own link word ('across')" in block and "'guided'" in block
    gate = _gate(_GUIDED, _section(_ibm_plan(with_source=False), "ibm_narrative"))
    assert gate["pass"] is False and gate["observed_value"]["upgraded_relations"] == [f"guided a {_TEAM}"]


@pytest.mark.parametrize(
    ("name", "sentence", "upgrade"),
    [
        ("run 44 first draft", _RUN44_FIRST_DRAFT, f"managed a {_TEAM}"),
        ("run 41 wording", _RUN41_WORDING, f"leading a {_TEAM}"),
        ("run 44 final (team made the object of 'directed')", _RUN44_FINAL, f"directed a {_TEAM}"),
        ("led", _GUIDED.replace("guided", "led"), f"led a {_TEAM}"),
        ("a guiding verb the facts do not use", _GUIDED.replace("guided", "coached"), f"coached a {_TEAM}"),
        ("leadership noun", "Provided oversight across a distributed global team at IBM.", "oversight across a distributed global team"),
        ("group noun without its figure", "Directed a distributed global team of 20 at IBM.", "Directed a distributed global team"),
    ],
)
def test_the_role_scope_gate_fails_a_sentence_that_upgrades_the_relation(name: str, sentence: str, upgrade: str) -> None:
    gate = _gate(sentence, _section(_ibm_plan(), "ibm_narrative"))
    assert gate["pass"] is False, name
    assert gate["observed_value"]["upgraded_relations"] == [upgrade], name
    assert f'"{upgrade}"' in gate["failure_reason"] and _GUIDING in gate["failure_reason"], name
    assert "their own verb ('guided')" in gate["failure_reason"], name


@pytest.mark.parametrize(
    "sentence",
    [
        _GUIDED,
        "Guided a 20-member distributed global team spanning EMEA, APAC, and North America through IBM cloud and "
        "ML risk pursuits for regulated banks.",
        _FAITHFUL,
        "Led executive AWS architecture workshops and adoption-readiness governance at IBM across a 20-member "
        "distributed global team spanning EMEA, APAC, and North America.",
        "Steered architecture and delivery for regulated insurers and banks with a 20-member distributed global team.",
    ],
)
def test_the_role_scope_gate_passes_a_sentence_that_keeps_the_relation(sentence: str) -> None:
    gate = _gate(sentence, _section(_ibm_plan(), "ibm_narrative"))
    assert gate["pass"] is True and gate["observed_value"]["upgraded_relations"] == []


def test_a_sentence_that_names_no_group_is_told_the_relation_not_who_it_led() -> None:
    gate = _gate("Steered AWS cloud modernization for regulated banks at IBM.", _section(_ibm_plan(), "ibm_narrative"))
    assert gate["pass"] is False
    assert "does not name the group its verified facts relate the role to" in gate["failure_reason"]
    assert "led, managed or directed" in gate["failure_reason"]


def _metric(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "candidate_type": "metric_outcome", "candidate_id": "metric_cs_handoffs", "root_id": "reb_cs",
        "decision": "selected", "authority_pass": True, "approved": True, "ranking_score": 2.8,
        "authority": {"authority_pass": True, "approved": True, "approval_status": "APPROVED_GRAPH_SSOT",
                      "section_allowed": True, "claim_eligible": True},
        "section_eligibility": ["acme_bullets", "acme_narrative"],
        "metric": "technical handoffs directed across a 20-member distributed global team spanning EMEA and APAC",
        "provenance_source_refs": ["exp_acme_001", "fact_src_team", "fact_src_other_team", "fact_src_no_team"],
    }
    row.update(overrides)
    return row


_SOURCE_TEXTS = {
    "fact_src_team": "Ran regional pursuits for insurers, guiding a 20-member distributed sales team.",
    "fact_src_other_team": "Mentored a 12-member analytics team.",
    "fact_src_no_team": "Closed multimillion-dollar transactions with insurers.",
}


def test_a_scope_metric_carries_the_cited_source_facts_that_name_its_group() -> None:
    found = scope_metric_for_root([_metric()], section_id="acme_narrative", allocated_metric_ids=set(), source_fact_texts=_SOURCE_TEXTS)
    assert found[ROLE_SCOPE_METRIC_SOURCE_FIELD] == [{"fact_id": "fact_src_team", "text": _SOURCE_TEXTS["fact_src_team"]}]
    # A fact the section's authority does not pass has no text here, and lends nothing.
    found = scope_metric_for_root([_metric()], section_id="acme_narrative", allocated_metric_ids=set(), source_fact_texts={})
    assert ROLE_SCOPE_METRIC_SOURCE_FIELD not in found


def test_the_narrative_pool_stamps_cited_source_facts_its_authority_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger_facts = {fid: {"candidate_fact_id": fid, "claim_text": text} for fid, text in _SOURCE_TEXTS.items()}
    monkeypatch.setattr(c0_fact_anchor, "_load_canonical_fact_corpora", lambda _root: ({}, ledger_facts))

    def _root(root_id: str, text: str, score: float, facts: tuple[str, ...]) -> list[dict[str, Any]]:
        return [
            {"candidate_type": "role_episode_root", "root_id": root_id, "candidate_id": root_id, "authority_pass": True,
             "ranking_score": score, "employer_lane": "acme", "claim_text": text},
            *({"candidate_type": "source_fact", "root_id": root_id, "candidate_id": fid, "authority_pass": True} for fid in facts),
            {"candidate_type": "leaf_skill", "root_id": root_id, "candidate_id": f"skill_{root_id}", "skill_label": "l", "authority_pass": True},
        ]

    bullets = [
        {"section_id": "acme_bullets", "candidate_id": "c1", "claim_unit_id": "acme_bullets:01", "root_id": "reb_b1", "employer_lane": "acme"},
        {"section_id": "acme_bullets", "candidate_id": "c2", "claim_unit_id": "acme_bullets:02", "root_id": "reb_b2", "employer_lane": "acme"},
    ]

    def _derive(facts: tuple[str, ...]) -> dict[str, Any]:
        ledger = [
            *_root("reb_other", "Built an evaluation harness for claims models.", 9.0, ("fact_reb_other",)),
            *_root("reb_cs", "Drove customer-success value realization for regulated banks.", 1.0, ("fact_reb_cs", *facts)),
            _metric(),
        ]
        rows = select_disjoint_narrative_candidates(
            narrative_section="acme_narrative", bullet_section="acme_bullets", upstream_bullet_assignments=bullets,
            all_assignments=bullets, section_plans={"acme_narrative": {"graph_candidate_decision_ledger": ledger}},
        )
        return next(row for row in rows if row["root_id"] == "reb_cs")

    assert _derive(("fact_src_team", "fact_src_other_team"))[ROLE_SCOPE_METRIC_SOURCE_FIELD] == [
        {"fact_id": "fact_src_team", "text": _SOURCE_TEXTS["fact_src_team"]}
    ]
    assert ROLE_SCOPE_METRIC_SOURCE_FIELD not in _derive(())


def _slalom_unify_plan() -> dict[str, Any]:
    led = (
        "Led 105 software engineers and data leaders across 33 enterprise AI and analytics charters for a Fortune 200 "
        "energy and utility company"
    )
    grew = "Productized core agentic AI platform capabilities into repeatable commercial IP and scaled the engineering organization from 8 to 28"
    return {
        "assignments": [
            {"section_id": "executive_summary", "root_id": "reb_led", "root_claim_text": led},
            {"section_id": "acme_narrative", "root_id": "reb_led", "counts_toward_global_uniqueness": False,
             "root_bundle_theme": "Leadership of 105 software engineers and data leaders across 33 enterprise AI charters",
             "root_claim_text": led},
            {"section_id": "beta_narrative", "root_id": "reb_grew", "counts_toward_global_uniqueness": False, "root_claim_text": grew},
        ]
    }


@pytest.mark.parametrize(
    ("section_id", "group", "worded", "sentence"),
    [
        (
            "acme_narrative", "105 software engineers and data leaders",
            '"Leadership of 105 software engineers and data leaders"; "Led 105 software engineers and data leaders"',
            # Run 44's Slalom narrative sentence.
            "Directed 105 software engineers and data leaders serving an energy and utility company, with a mandate "
            "to turn enterprise AI and analytics work into production systems that executives could trust for "
            "high-stakes decisions.",
        ),
        (
            "beta_narrative", "engineering organization from 8 to 28", '"scaled the engineering organization from 8 to 28"',
            # Run 44's Unify narrative sentence.
            "Directed Unify Consulting's expanding engineering organization, with an SVP Engineering mandate to set the "
            "course of the agentic AI platform roadmap.",
        ),
    ],
)
def test_a_relation_the_evidence_states_as_leadership_is_unchanged(section_id: str, group: str, worded: str, sentence: str) -> None:
    section = _section(_slalom_unify_plan(), section_id)
    (statement,) = section["detail_ownership"]["role_scope"]["statements"]
    assert statement["relation"] == ROLE_SCOPE_RELATION_LEADS
    block = reserved_details_prompt_block(section)
    assert f"who it led: {group}. They word it: {worded}." in block
    assert ROLE_SCOPE_TEAM_CLAUSE_RULE in block and "do not say the role led it" not in block
    rows = {g["gate_id"]: g for g in reserved_detail_gates(sentence, section)}
    assert rows[ROLE_SCOPE_GATE_ID]["pass"] is True
    assert rows[ROLE_SCOPE_GATE_ID]["observed_value"]["upgraded_relations"] == []


def test_a_led_groups_noun_is_left_to_that_group() -> None:
    # A narrative that led one team and worked across another: "led the platform team" is the led group's.
    assert upgraded_role_scope_relations("Led the platform team.", [_TEAM], led_groups=["12-person platform team"]) == []
    assert upgraded_role_scope_relations("Led the 20-member distributed global team.", [_TEAM], led_groups=["12-person platform team"]) == [
        "Led the 20-member distributed global team"
    ]


def test_the_judges_get_the_scope_evidence_the_writer_was_given() -> None:
    section = _section(_ibm_plan(), "ibm_narrative")
    evidence = role_scope_judge_evidence(section)
    assert evidence == {
        "note": "Verified wording of each group this role's facts name; the writer was given these words.",
        "groups": [{
            "group": _TEAM,
            "relation_stated": "the facts say the role guided this group; they do not say the role led or managed it",
            "evidence": [_GUIDING, _WORKSHOP_METRIC, _HANDOFF_METRIC],
            "source_ids": [
                _SOURCE_FACT_ID,
                "metric_ibm_executive_workshop_adoption_cadence",
                "metric_ibm_presales_discovery_to_solution_handoff",
            ],
        }],
    }
    linked = role_scope_judge_evidence(_section(_ibm_plan(with_source=False), "ibm_narrative"))
    assert linked["groups"][0]["relation_stated"] == (
        "the facts relate the role's work to this group through 'across'; they do not say the role led it"
    )
    packet = build_judge_allowed_fact_packet(facts=[], allowed_fact_ids=[], role_scope_evidence=evidence)
    assert packet["role_scope_evidence"] == evidence
    assert "role_scope_evidence" not in build_judge_allowed_fact_packet(facts=[], allowed_fact_ids=[])
    assert role_scope_judge_evidence({}) is None


def test_the_role_episode_judges_read_the_same_scope_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Slalom and InsurTech narratives: the judge packet carries the role-scope evidence of the plan
    their prompt and X2 read."""
    import apps_rg.runtime.judges.role_episode_x1d as role_episode_x1d
    from apps_rg.runtime.providers.provider_contract import ProviderResult
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.x2_gates import _judge_rows

    seen: dict[str, Any] = {}

    def _capture(**kwargs: Any) -> list[Any]:
        seen.update(kwargs)
        return []

    monkeypatch.setattr(role_episode_x1d, "run_role_episode_judges", _capture)
    section = _section(_slalom_unify_plan(), "acme_narrative")
    _judge_rows(
        cfg=_ROLE_LANES["slalom_narrative"],
        provider_result=ProviderResult(
            provider_requested="claude_cli", provider_attempted=True, provider_available=True, exact_provider_error=None,
            runtime_generation_status="REAL_LLM", model="m", raw_model_output="{}", provider_response=None,
        ),
        x2_gates=[],
        l2={"narrative_sentence": "x", "selected_fact_plan": {**section, "facts": []}},
        allowed_fact_ids=[],
        mock_judges=True,
    )
    assert seen["allowed_fact_packet"]["role_scope_evidence"] == role_scope_judge_evidence(section)
    assert seen["allowed_fact_packet"]["role_scope_evidence"]["groups"][0]["evidence"] == [
        "Leadership of 105 software engineers and data leaders",
        "Led 105 software engineers and data leaders",
    ]
