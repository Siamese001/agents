"""A Skills term never says what a heading, or another term, already says.

Saved runs 46 to 49 printed "Governed Agentic AI Platform Architecture: Governed agentic systems
architecture" and the Skills judges failed clarity quoting it. The grids below are those runs' drafts.
"""

from __future__ import annotations

import copy
import itertools
import tempfile
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCY_ECHO_RULE,
    competency_echo_words,
    competency_phrase_echoes,
    competency_term_repeats_heading,
)
from apps_rg.runtime.sections.competency_category_labels import (
    CATEGORY_HEADER_FACETS,
    drop_repeated_category_headers,
    join_header_facets,
    printed_category_heading,
)
from apps_rg.runtime.validators.competencies_x2 import (
    ECHO_GATE_ID,
    competency_heading_and_term_echoes,
    competency_section_level_failures,
    competency_unit_gate_failures,
    run_competencies_x2_gates,
)

_AGENTIC = "Governed Agentic AI Platform Architecture"
_NAME = "Governed agentic systems architecture"
_RISK = "AI Governance, Model Risk & Compliance"
_REUSE = "Reusable AI Platforms & Workflow Automation"
_Grid = tuple[tuple[str, tuple[str, ...]], ...]

RUN_GRIDS: dict[str, _Grid] = {
    "run46": (
        (_AGENTIC, (_NAME, "Multi-agent orchestration contract design")),
        (_RISK, ("Policy-bound runtime design", "Enterprise risk and compliance checkpoints", "Model risk explainability frameworks")),
        ("Production Reliability", ("Fail-closed resilience controls",)),
        ("Cloud Architecture", ("Cloud-native data platform engineering", "Industry reference architecture solutions", "Enterprise portfolio data governance")),
        ("Executive AI & Engineering Leadership", ("Engineering organization leadership", "Enterprise workflow adoption", "IT strategy and innovation leadership")),
        (_REUSE, ("Operating model for agentic delivery", "Agentic platform productization", "AI platform commercialization")),
    ),
    "run47": (
        (_AGENTIC, (_NAME, "Multi-agent orchestration handoff contracts")),
        (_RISK, ("Policy-bound runtime design", "Enterprise risk management controls", "Model risk explainability frameworks")),
        ("Production Reliability", ("Fail-closed runtime resilience controls",)),
        ("Cloud Architecture", ("Cloud-native data platform engineering", "Industry reference architecture solutions", "Enterprise portfolio data governance")),
        ("Executive AI & Engineering Leadership", ("Engineering organization leadership", "AI platform commercialization", "IT strategy and technology direction")),
        (_REUSE, ("Operating model for agentic AI", "Agentic platform productization", "Enterprise workflow adoption")),
    ),
    "run48": (
        (_AGENTIC, (_NAME, "Multi-agent orchestration handoff contracts")),
        (_RISK, ("Policy-bound runtime design", "Enterprise risk management controls", "Model risk and explainability frameworks")),
        ("Production Reliability", ("Fail-closed resilience controls",)),
        ("Cloud Architecture", ("Cloud data platform engineering", "Industry-specific reference architecture solutions", "Portfolio data governance and catalogs")),
        ("Executive AI & Engineering Leadership", ("Engineering organization leadership", "AI platform commercialization", "IT strategy and technology direction")),
        (_REUSE, ("Agentic AI delivery operating model", "Agentic platform productization", "Enterprise workflow adoption")),
    ),
    "run49": (
        (_AGENTIC, (_NAME, "Multi-agent orchestration and handoff contract design")),
        (_RISK, ("Human-in-the-loop (HITL) escalation architecture", "Enterprise risk controls and compliance checkpoints", "Model risk and explainability frameworks")),
        ("Production Reliability", ("Runtime release control for agent execution",)),
        ("Cloud Architecture", ("Cloud-native data platform engineering", "Cloud modernization reference architecture", "Portfolio data governance and documentation standards")),
        ("Engineering Leadership", ("Engineering organization and data team leadership", "Reusable AI IP design", "AI platform commercialization and revenue expansion")),
        (_REUSE, ("Operating model for agentic AI delivery", "Agentic platform productization for regulated workflows", "Enterprise workflow adoption with auditability")),
    ),
}


def _section(grid: _Grid) -> list[dict[str, Any]]:
    n = itertools.count(1)
    return [
        {
            "competency_bundle_id": f"ccb_{i}",
            "category_label": f"Taxonomy label {i}",
            "resume_display_label": heading,
            "terms": [
                {"text": t, "term": t, "allocation_claim_unit_id": f"competencies:skill:{next(n):02d}", "source_fact_id": "fact_a"}
                for t in terms
            ],
        }
        for i, (heading, terms) in enumerate(grid)
    ]


# Run 49 also printed two terms that hold every word of their own two-word heading.
_WHOLE_HEADING_ROWS = {
    "run49": [
        ("Cloud modernization reference architecture", "competencies:skill:08", "Cloud Architecture"),
        ("Engineering organization and data team leadership", "competencies:skill:10", "Engineering Leadership"),
    ]
}


@pytest.mark.parametrize("run", sorted(RUN_GRIDS))
def test_saved_runs_fail_only_on_terms_that_restate_a_heading(run: str) -> None:
    rows = competency_heading_and_term_echoes(_section(RUN_GRIDS[run]))
    assert [(r["phrase"], r["allocation_claim_unit_id"], r["repeats"]) for r in rows] == [
        (_NAME, "competencies:skill:01", _AGENTIC),
        *_WHOLE_HEADING_ROWS.get(run, []),
    ]


def test_a_term_that_holds_its_whole_heading_goes_back_however_much_it_adds() -> None:
    """A judge failed the first pair in a live redraft: "repeats its heading in the first term"."""
    lead = "Engineering Leadership"
    grid = (
        (lead, ("Distributed engineering team leadership", "Software and data team scaling across regions")),
        ("Cloud Architecture", ("Leadership of regulated engineering delivery teams", "Data catalogs and audit standards")),
        ("Enterprise AI & Analytics", ("Actuarial analytics for reserving models",)),
    )
    section = _section(grid)
    assert [(r["phrase"], r["repeats"]) for r in competency_heading_and_term_echoes(section)] == [
        ("Distributed engineering team leadership", lead),
        ("Leadership of regulated engineering delivery teams", lead),  # another category's heading counts too
    ]
    assert not _x2_gate(section).pass_
    failures = competency_unit_gate_failures(section, proof_pool_metadata=None)
    assert [uid for uid, rows in failures.items() if any(r["gate_id"] == ECHO_GATE_ID for r in rows)] == [
        "competencies:skill:01",
        "competencies:skill:03",
    ]


def test_every_category_is_checked_against_every_heading_and_term() -> None:
    grid = (
        ("Cloud Architecture", ("Streaming ingestion design", "Enterprise cloud solution architecture")),
        ("Engineering Leadership", ("Cloud systems architectures", "Engineers and engineering leaders")),
        (_REUSE, ("Workflow automation solutions", "Release gate evidence review")),
        ("Production Reliability", ("Release evidence and gate reviews", "Rollback and retry controls")),
    )
    assert [(r["phrase"], r["repeats_kind"], r["repeats"]) for r in competency_heading_and_term_echoes(_section(grid))] == [
        ("Enterprise cloud solution architecture", "heading", "Cloud Architecture"),
        ("Cloud systems architectures", "heading", "Cloud Architecture"),
        ("Engineers and engineering leaders", "heading", "Engineering Leadership"),
        ("Workflow automation solutions", "heading", _REUSE),
        ("Release evidence and gate reviews", "term", "Release gate evidence review"),
    ]


def test_one_new_word_does_not_hide_a_restated_heading_but_real_additions_pass() -> None:
    assert competency_phrase_echoes("Governed agentic runtime architecture", _AGENTIC)
    for term, heading in (
        ("Engineering organization leadership", "Executive AI & Engineering Leadership"),
        ("Model risk explainability frameworks", _RISK),
        ("Risk analytics for actuarial reserving", "Enterprise AI & Analytics"),  # one word is not a whole heading
        ("Deterministic agent routing and policy gating", _AGENTIC),
        ("Production release control", "Platform Productization & Commercialization"),
        ("Executive strategy", "Agent execution"),
    ):
        assert not competency_term_repeats_heading(term, heading), term
    assert competency_echo_words("AI systems for the enterprise") == []


def _x2_gate(section: list[dict[str, Any]]) -> Any:
    with tempfile.TemporaryDirectory() as tmp:
        gates = run_competencies_x2_gates(
            competencies=section,
            parsed_output={"competencies": section},
            claim_ledger=[],
            jd_text="",
            bullet_texts_lower=[],
            resume_support_blob="",
            allowed_fact_ids={"fact_a"},
            runtime_generation_status="REAL_LLM",
            artifacts_dir=Path(tmp),
        )
    return next(g for g in gates if g.gate_id == ECHO_GATE_ID)


def test_x2_sends_only_the_echoing_unit_back_to_the_writer() -> None:
    section = _section(RUN_GRIDS["run49"])
    gate = _x2_gate(section)
    assert not gate.pass_
    assert _AGENTIC in str(gate.failure_reason)
    failures = competency_unit_gate_failures(section, proof_pool_metadata=None)
    assert [uid for uid, rows in failures.items() if any(r["gate_id"] == ECHO_GATE_ID for r in rows)] == [
        "competencies:skill:01",
        "competencies:skill:08",
        "competencies:skill:10",
    ]
    assert competency_section_level_failures([gate], failures) == []
    for cat, term, text in (
        (0, 0, "Deterministic routing and policy gating"),
        (3, 1, "Industry reference designs for modernization"),
        (4, 0, "Software and data team scaling"),
    ):
        section[cat]["terms"][term]["text"] = section[cat]["terms"][term]["term"] = text
    assert _x2_gate(section).pass_


def test_two_categories_never_print_headings_that_say_the_same() -> None:
    quant = "Actuarial, Quantitative & Risk Analytics"
    cats = [
        {"competency_bundle_id": "ccb_b", "category_label": "Label B", "resume_display_label": "Risk Analytics"},
        {"competency_bundle_id": "ccb_a", "category_label": "Label A", "resume_display_label": quant},
        {"competency_bundle_id": "ccb_c", "category_label": "Label C", "resume_display_label": quant},
        {"competency_bundle_id": "ccb_d", "category_label": "Label D", "resume_display_label": "Enterprise AI & Analytics"},
    ]
    for order in itertools.permutations(cats):
        section = copy.deepcopy(list(order))
        drop_repeated_category_headers(section)
        assert {c["competency_bundle_id"]: printed_category_heading(c) for c in section} == {
            "ccb_a": quant,
            "ccb_b": "Label B",
            "ccb_c": "Label C",
            "ccb_d": "Enterprise AI & Analytics",
        }
        assert competency_heading_and_term_echoes(section) == []


def test_two_quantitative_categories_get_different_headings_from_the_producer() -> None:
    from apps_rg.runtime.reasoning.competencies_graph_pool import align_competency_category_display_labels

    def cat(bundle: str, label: str, *terms: str) -> dict[str, Any]:
        return {"competency_bundle_id": bundle, "category_label": label, "terms": [{"text": t} for t in terms]}

    parsed = {
        "competencies": [
            cat("ccb_platform_productization", "Commercial & Operating Impact", "Actuarial reserving models", "Stochastic derivatives risk pricing"),
            cat("ccb_runtime_governance", "Governance, Risk & Compliance", "Actuarial solvency stress testing", "Quantitative hedging risk analytics"),
        ]
    }
    align_competency_category_display_labels(parsed, target_role_profile="svp_agentic_engineering")
    headings = [printed_category_heading(c) for c in parsed["competencies"]]
    assert headings == ["Actuarial, Quantitative & Risk Analytics", "Governance, Risk & Compliance"]


def test_every_skill_can_be_worded_without_repeating_any_heading() -> None:
    """The check can always be met: no skill's graph wording is made only of a heading's words."""
    from apps_rg.runtime.sections.competency_category_labels import _graph_wording_by_skill_id

    headings = {
        join_header_facets(names)
        for facets in CATEGORY_HEADER_FACETS.values()
        for size in range(1, len(facets) + 1)
        for names in itertools.combinations([name for name, _ in facets], size)
    }
    stuck = [
        (skill_id, heading)
        for skill_id, wording in _graph_wording_by_skill_id().items()
        for heading in headings
        if competency_term_repeats_heading(wording.split(" | ")[0], heading)
        and len(set(competency_echo_words(wording)) - set(competency_echo_words(heading))) < 2
    ]
    assert stuck == []


def test_the_writer_table_and_both_rewrite_prompts_state_the_rule_and_the_headings() -> None:
    from apps_rg.runtime.sections.competencies_pa import _allocated_only_u0
    from apps_rg.runtime.sections.competency_term_slots import (
        allocated_competency_term_table,
        competency_unit_rewrite_request,
    )
    from apps_rg.runtime.sections.ExecutiveVoiceRepairAgent import (
        _build_competencies_repair_prompt,
        _build_competency_unit_rewrite_prompt,
    )

    rows = [
        {
            "section_id": "competencies",
            "claim_unit_id": f"competencies:skill:0{i}",
            "competency_bundle_id": "ccb_0",
            "skill_id": f"skill_{i}",
            "skill_text": skill_text,
            "fact_id": "fact_a",
        }
        for i, skill_text in enumerate(
            (f"{_NAME} | deterministic routing and policy gating", "agent handoff contract design"), start=1
        )
    ]
    table = allocated_competency_term_table(
        rows, category_headers={"ccb_0": _AGENTIC}, category_labels={"ccb_0": "AI Platform Leadership"}
    )
    marked = [line for line in table.splitlines() if "repeats the heading" in line and "claim_unit_id=" in line]
    assert COMPETENCY_ECHO_RULE in table and COMPETENCY_ECHO_RULE in _allocated_only_u0()
    assert len(marked) == 1 and 'competencies:skill:01"' in marked[0] and f'"{_AGENTIC}"' in marked[0]

    # A skill whose name holds a whole two-word heading is marked before the first draft.
    lead_row = {**rows[0], "skill_text": "Engineering organization leadership | software and data teams across regions"}
    lead_table = allocated_competency_term_table([lead_row], category_headers={"ccb_0": "Engineering Leadership"})
    assert 'its name "Engineering organization leadership" repeats the heading "Engineering Leadership"' in lead_table

    section = _section(((_AGENTIC, (_NAME, "Multi-agent handoff contract design")),))
    request = competency_unit_rewrite_request(
        section, allocation_rows=rows, unit_reasons={"competencies:skill:01": [f"{ECHO_GATE_ID}: repeats"]}
    )
    prompt = _build_competency_unit_rewrite_prompt(request, {}, None)
    assert COMPETENCY_ECHO_RULE in prompt
    assert f'printed under the heading: "{_AGENTIC}"' in prompt and f'- "{_AGENTIC}"' in prompt
    assert COMPETENCY_ECHO_RULE in _build_competencies_repair_prompt(section, {}, [], None)


# --- A skill goes to its home category when the section shows it ------------------------------

_PRODUCT, _LEADERSHIP = "ccb_platform_productization", "ccb_engineering_leadership"
_BOTH = (_PRODUCT, _LEADERSHIP)


def test_a_reuse_or_commercialization_skill_ranks_after_the_leadership_categorys_own_skills() -> None:
    from apps_rg.runtime.sections.competency_term_slots import competency_bundle_fit

    for skill in ("skill_reusable_ai_ip_design", "skill_ai_platform_commercialization", "skill_enterprise_workflow_adoption"):
        assert competency_bundle_fit(_PRODUCT, skill, _BOTH) == 0
        assert competency_bundle_fit(_LEADERSHIP, skill, _BOTH) == 1
        # Without a productization category in the section, leadership may still show it.
        assert competency_bundle_fit(_LEADERSHIP, skill, (_LEADERSHIP,)) == 0
    assert competency_bundle_fit(_LEADERSHIP, "skill_operating_model_for_agentic_ai", _BOTH) == 0
    assert competency_bundle_fit(_PRODUCT, "skill_operating_model_for_agentic_ai", _BOTH) == 1


def test_every_declared_home_category_is_one_the_skill_may_fill() -> None:
    from apps_rg.runtime.sections import competency_term_slots as slots

    doc = slots._domain_map_doc()
    for domain, home in doc["domain_home_bundle"].items():
        assert home in doc["domain_bundles"][domain]
    for skill, home in doc["skill_home_bundle"].items():
        assert home in doc["domain_bundles"][slots._skill_domains()[skill]]


def _slots_and_pool(leadership_skills: tuple[str, ...]) -> tuple[list[dict], dict[str, list[dict]]]:
    from tests.unit.apps_rg.runtime.c0.test_competencies_mandate_theme_allocation import _cand

    product = ("skill_reusable_ai_ip_design", "skill_agentic_platform_productization", "skill_ai_platform_commercialization")
    specs, pool = [], {}
    for index, (bundle, skills) in enumerate(((_PRODUCT, product), (_LEADERSHIP, (*product, *leadership_skills))), start=1):
        slot = f"competencies:skill:{index:02d}"
        specs.append({"slot_id": slot, "section_id": "competencies", "metric_required": False, "competency_bundle_id": bundle})
        pool[slot] = [
            {
                **_cand(slot, "competencies", skill, root_id=f"reb_{skill}", fact_id=f"fact_{skill}", align=9.0 - n),
                "competency_bundle_id": bundle,
            }
            for n, skill in enumerate(skills)
        ]
    return specs, pool


def test_the_solver_gives_leadership_its_own_skill_before_a_better_aligned_product_skill() -> None:
    from tests.unit.apps_rg.runtime.c0.test_competencies_mandate_theme_allocation import _allocate

    chosen = _allocate(*_slots_and_pool(("skill_engineering_organization_leadership",)))
    assert chosen["competencies:skill:02"] == "skill_engineering_organization_leadership"
    # A preference, never a filter: with no leadership skill left the slot is still filled.
    chosen = _allocate(*_slots_and_pool(()))
    assert len(set(chosen.values())) == 2


def test_an_engine_component_phrase_never_prints_even_when_the_rows_engine_note_spells_it() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        COMPETENCY_ENGINE_COMPONENT_PHRASES,
        COMPETENCY_INTERNAL_NAME_RULE,
    )
    from apps_rg.runtime.validators.competencies_x2 import find_opaque_internal_shorthand

    note = "Designed gate verdict contracts that decide whether agent outputs continue, repair, roll back, or stop."
    assert find_opaque_internal_shorthand("Runtime Gate Verdicts for Agent Release Control", note) == "gate verdict"
    assert find_opaque_internal_shorthand("Release-control verdict contracts for agent execution", note) == "verdict contract"
    # The same row's plain wording, which the writer used in another draft, passes.
    assert find_opaque_internal_shorthand("Agent execution release and rollback gates", note) is None
    # The writer is told about every phrase the check refuses.
    assert all(f"'{phrase}'" in COMPETENCY_INTERNAL_NAME_RULE for phrase in COMPETENCY_ENGINE_COMPONENT_PHRASES)
