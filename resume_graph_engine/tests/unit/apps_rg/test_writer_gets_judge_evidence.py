"""Writers are shown every statement their judges read (run 46: six sections refused on evidence the
writer never had), and the prompts no longer tell writers to join an action to a result."""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
from apps_rg.runtime.judges.judge_evidence_statements import (
    JUDGE_EVIDENCE_BLOCK_MARKER,
    judge_evidence_block,
    judge_evidence_statements,
    render_judge_evidence_block,
    section_redactor,
    statements_missing_from,
)
from apps_rg.runtime.sections.role_episode.judge_fact_packet import role_episode_judge_fact_packet
from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt

LONG_CHUNK = (
    "Built a governed agent platform with custom tool servers for enterprise workflows. "
    "Integrated customer write-back, escalation routing, and audit-grade execution traces. "
    "Compressed delivery turnaround across live consulting operations."
)


def _role_payload() -> dict[str, Any]:
    return {
        "selected_fact_plan": {
            "facts": [
                {
                    "fact_id": "bul_x_001",
                    "role_episode_bundle_id": "reb_x_platform",
                    "claim_text": "Built a governed agent platform with custom tool servers for enterprise workflows.",
                    "raw_chunk": LONG_CHUNK,
                    "domain": "Agentic delivery platforms and connectors",
                }
            ]
        },
        "allowed_fact_ids": ["bul_x_001"],
        "slalom_header": {"title": "Senior Director", "employer": "Example Co", "start_date": "2026-06", "end_date": "present"},
        "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
    }


def test_statements_split_dedupe_and_skip_ids_and_judge_notes() -> None:
    packet = [
        {
            "fact_id": "f1",
            "kind": "fact",
            "claim_text": "Integrated customer write-back, escalation routing, and audit-grade execution traces.",
            "raw_chunk": LONG_CHUNK,
            "source_fact_ids": ["this is an id list not a statement"],
            "note": "Graph-verified evidence of this employer episode; the writer was bound to it.",
        }
    ]
    statements = judge_evidence_statements(packet)
    texts = [s.text for s in statements]
    # The raw chunk's three sentences; the claim text repeats one of them and is not shown twice.
    assert len(texts) == 3
    assert not any("writer was bound" in t or "id list" in t for t in texts)
    assert all(s.fact_id == "f1" for s in statements)


def test_a_statement_contained_in_a_longer_one_is_dropped() -> None:
    packet = [{"fact_id": "a", "claim_text": "Built a governed agent platform for clients"},
              {"fact_id": "b", "raw_chunk": "Built a governed agent platform for clients and partners"}]
    assert [s.fact_id for s in judge_evidence_statements(packet)] == ["b"]


def test_missing_measure_and_rendered_block_round_trip() -> None:
    statements = judge_evidence_statements([{"fact_id": "f1", "raw_chunk": LONG_CHUNK}])
    assert len(statements_missing_from("nothing relevant here", statements)) == 3
    block = render_judge_evidence_block(statements)
    # The writing rules come first (instructions), then the marked data block with statement ids.
    assert block.startswith("RESULT BINDING") and "ROLE ASK COVERAGE" in block
    assert f"\n{JUDGE_EVIDENCE_BLOCK_MARKER} (" in block and "  - f1#1: " in block
    assert statements_missing_from(block, statements) == ()


def test_ibm_view_masks_held_figures_in_writer_view_and_measure() -> None:
    redact = section_redactor("ibm_bullets", {"facts": [{"metric_raw": "across accounts"}]})
    assert redact is not None and section_redactor("slalom_bullets") is None
    packet = [{"fact_id": "bul_ibm_004", "raw_chunk": "Expanded the alliance pipeline and grew partner revenue by 40% across accounts."}]
    statements = judge_evidence_statements(packet, redact=redact)
    assert statements and "40%" not in statements[0].text
    assert statements_missing_from(render_judge_evidence_block(statements), statements) == ()


def test_role_episode_writer_sees_every_statement_its_judges_read() -> None:
    payload = _role_payload()
    cfg = _ROLE_LANES["slalom_bullets"]
    prompt = _compiled_prompt(cfg, payload)
    judge_packet = role_episode_judge_fact_packet(
        payload["selected_fact_plan"], payload["allowed_fact_ids"], payload[cfg.header_key]
    )
    statements = judge_evidence_statements(attach_episode_evidence(judge_packet))
    assert statements
    assert statements_missing_from(prompt, statements) == ()
    # The full chunk reaches the writer: before, bullet fact lines were cut at a line cap.
    assert "audit-grade execution traces" in prompt


def test_role_episode_prompt_no_longer_tells_the_writer_to_join_action_and_outcome() -> None:
    prompt = _compiled_prompt(_ROLE_LANES["insurtech_bullets"], {**_role_payload(), "insurtech_header": {}})
    assert "pairing the bundle's concrete delivered capability directly with its graph_business_outcome" not in prompt
    assert "explicitly pair concrete AWS modernization" not in prompt
    assert "MCP server counts" not in prompt
    assert "RESULT BINDING" in prompt


def test_ibm_judge_packet_keeps_only_the_slots_own_bundle_metrics() -> None:
    from apps_rg.runtime.sections.ibm_bullets.metric_repairs import ibm_bullets_judge_fact_packet
    from apps_rg.runtime.sections.ibm_role_episode_evidence import approved_promotable_metric_evidence

    every = approved_promotable_metric_evidence("ibm_bullets")
    bound = every[0]["bundle_bindings"][0]
    packet = ibm_bullets_judge_fact_packet(
        ibm_facts=[{"fact_id": "bul_ibm_001", "role_episode_bundle_id": bound, "claim_text": "x"}], ibm_header={}
    )
    metrics = [r for r in packet if r.get("kind") == "approved_metric_outcome"]
    assert metrics and len(metrics) < len(every)
    assert all(bound in r["bundle_bindings"] for r in metrics)


def test_ibm_writer_pack_carries_the_judge_block_and_no_overclaiming_verb_rule() -> None:
    from apps_rg.runtime.sections.ibm_role_episode_evidence import format_ibm_role_episode_evidence_pack

    from apps_rg.runtime.sections.ibm_bullets_lane import IBM_BULLET_IDS  # noqa: F401  (lane import side effects)

    payload: dict[str, Any] = {
        "selected_fact_plan": {"facts": [{"fact_id": "bul_ibm_002", "claim_text": "Packaged explainable models for compliance teams."}]},
        "allowed_fact_ids": ["bul_ibm_002"],
        "ibm_header": {"employer": "IBM", "title": "Partner"},
        "proof_pool_metadata": {},
    }
    pack = format_ibm_role_episode_evidence_pack(payload, section_id="ibm_bullets")
    assert JUDGE_EVIDENCE_BLOCK_MARKER in pack
    assert "STRONG executive verb (Led/Directed/Drove/Owned" not in pack
    assert "owning a role within an effort is not owning the effort" in pack


def test_judge_evidence_block_is_empty_for_an_empty_packet() -> None:
    assert judge_evidence_block([]) == ""


def test_unallocated_figures_are_masked_and_allocated_ones_kept() -> None:
    from apps_rg.runtime.judges.judge_evidence_statements import (
        FIGURE_NOT_ALLOCATED_PLACEHOLDER,
        allocated_figures,
        mask_unallocated_figures,
    )

    allowed = allocated_figures({"facts": [{"metric_raw": "cut review time by 40%"}]})
    text = "Cut review time by 40% and grew revenue 20% in 2019."
    masked = mask_unallocated_figures(text, allowed)
    assert "40%" in masked and "20%" not in masked and "2019" in masked
    assert FIGURE_NOT_ALLOCATED_PLACEHOLDER in masked


def test_a_prompt_rule_audit_ignores_words_inside_the_evidence_block() -> None:
    from apps_rg.runtime.judges.judge_evidence_statements import (
        JUDGE_EVIDENCE_BLOCK_MARKER,
        render_judge_evidence_block,
        statement_key,
        without_judge_evidence_blocks,
        EvidenceStatement,
    )

    text = "A statement naming a distinct mechanism for the role episode."
    block = render_judge_evidence_block((EvidenceStatement("f1", "claim_text", text, statement_key(text)),))
    prompt = f"RULES: keep it short.\n{block}\nOUTPUT: JSON."
    stripped = without_judge_evidence_blocks(prompt)
    assert JUDGE_EVIDENCE_BLOCK_MARKER not in stripped and "mechanism" not in stripped
    assert "RULES: keep it short." in stripped and "OUTPUT: JSON." in stripped


def test_result_binding_flags_a_cause_another_statement_states() -> None:
    from apps_rg.runtime.quality.result_binding import result_binding_violations

    statements = judge_evidence_statements(
        [
            {"fact_id": "f2", "claim_text": "Re-hosted legacy relational database systems to AWS for insurance platforms."},
            {"fact_id": "f2b", "claim_text": "Established early carrier traction, delivering 62% pilot-to-paid conversion (5 of 8 assessments)."},
        ]
    )
    joined = {"bullet_id": "b1", "bullet_text": "Re-hosted legacy relational databases to AWS, establishing carrier traction that converted 5 of 8 assessments (62%)."}
    separate = {"bullet_id": "b2", "bullet_text": "Re-hosted legacy relational databases to AWS and reached 62% pilot-to-paid conversion (5 of 8 assessments)."}
    flagged = result_binding_violations([joined, separate], statements)
    assert [v.bullet_id for v in flagged] == ["b1"]
    assert flagged[0].figure_statement_id == "f2b#1" and flagged[0].cause_statement_id == "f2#1"


def test_result_binding_refuses_a_declared_statement_without_the_figure() -> None:
    from apps_rg.runtime.quality.result_binding import result_binding_gate_row

    packet = [
        {"fact_id": "f1", "claim_text": "Built governed underwriting analytics for insurer operations."},
        {"fact_id": "f2", "claim_text": "Compressed commercial underwriting turnaround by 52% across carriers."},
    ]
    good = {"bullet_id": "b1", "bullet_text": "Compressed underwriting turnaround by 52%.", "result_statement_id": "f2#1"}
    bad = {"bullet_id": "b2", "bullet_text": "Compressed underwriting turnaround by 52%.", "result_statement_id": "f1#1"}
    assert result_binding_gate_row("x_bullets", [good], packet)["pass"] is True
    row = result_binding_gate_row("x_bullets", [bad], packet)
    assert row["pass"] is False and row["gate_id"] == "x2_x_bullets_result_bound_to_its_statement"


def test_every_taught_voice_check_carries_the_source_wording_rule() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        COMPETENCIES_TAUGHT_JUDGE_CHECKS,
        EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS,
        EXECUTIVE_SUMMARY_TAUGHT_JUDGE_CHECKS,
        HEADLINE_TAUGHT_JUDGE_CHECKS,
        SOURCE_WORDING_RESTATEMENT_RULE,
        WriterTaughtJudgeCheck,
    )
    from apps_rg.runtime.judges.writer_taught_judge_checks import (
        assert_writer_taught_checks_are_judged,
        judge_voice_check_ids,
    )

    for section, checks in (
        ("headline", HEADLINE_TAUGHT_JUDGE_CHECKS),
        ("executive_summary", EXECUTIVE_SUMMARY_TAUGHT_JUDGE_CHECKS),
        ("competencies", COMPETENCIES_TAUGHT_JUDGE_CHECKS),
        ("employment_bullets", EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS),
    ):
        voice = judge_voice_check_ids(section)
        taught_voice = [c for c in checks if c.check_id in voice]
        assert taught_voice, section
        assert all(SOURCE_WORDING_RESTATEMENT_RULE in c.rule for c in taught_voice), section
    stripped = WriterTaughtJudgeCheck("natural_executive_clarity", "Be plain.")
    with pytest.raises(ValueError, match="restatement"):
        assert_writer_taught_checks_are_judged("headline", (stripped,))


def test_the_compiled_prompts_teach_the_source_wording_rule() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import SOURCE_WORDING_RESTATEMENT_RULE
    from apps_rg.runtime.judges.writer_taught_judge_checks import (
        competencies_taught_checks_rule,
        executive_summary_taught_checks_rule,
    )
    from apps_rg.runtime.sections.executive_summary_v2 import prompt_and_generate as pg

    sent = pg.build_v2_prompt_messages(
        target_company="Acme", target_title="Chief AI Officer", jd_text="", briefing_text="",
        allowed_fact_ids_ordered=["f1"], compact_verified_facts=[{"fact_id": "f1", "citable_ids": ["f1"]}],
    )
    assert SOURCE_WORDING_RESTATEMENT_RULE in "\n".join(m["content"] for m in sent)
    assert SOURCE_WORDING_RESTATEMENT_RULE in executive_summary_taught_checks_rule()
    assert SOURCE_WORDING_RESTATEMENT_RULE in competencies_taught_checks_rule()



def test_result_binding_accepts_a_chain_each_statement_states() -> None:
    from apps_rg.runtime.quality.result_binding import result_binding_violations

    statements = judge_evidence_statements(
        [
            {"fact_id": "w", "claim_text": "Executive architecture workshops and validation pilots aligning C-suite buyers on ROI."},
            {"fact_id": "m", "claim_text": "Executive C-suite architecture alignments drove $10M in net-new revenue."},
            {"fact_id": "x", "claim_text": "Re-hosted legacy relational database systems to AWS for insurance platforms."},
        ]
    )
    chained = {
        "bullet_id": "b1",
        "bullet_text": "Led pre-sales engineering and executive workshops, which secured C-suite architecture and ROI "
        "alignments driving $10M in net-new revenue.",
    }
    joined = {
        "bullet_id": "b2",
        "bullet_text": "Re-hosted legacy relational databases to AWS, which secured C-suite architecture alignments "
        "driving $10M in net-new revenue.",
    }
    assert [v.bullet_id for v in result_binding_violations([chained, joined], statements)] == ["b2"]


def _summary_plan() -> dict[str, Any]:
    return {
        "facts": [
            {
                "fact_id": "f_claims",
                "claim_text": "Set up claims review controls for 12 regional insurers.",
                "raw_chunk": "Set up claims review controls for 12 regional insurers. Cut audit findings by 45% and sped filings by 40%.",
                "metric_values": ["40% faster filings"],
            },
            {
                "fact_id": "f_team",
                "claim_text": "Led 30 engineers and cut rework by 45%.",
                "raw_chunk": "Led 30 engineers and cut rework by 45%.",
            },
        ]
    }


def test_the_summary_writer_sees_only_figures_its_judges_are_told_are_authorized() -> None:
    from apps_rg.runtime.judges.executive_summary_judge_packet import GRADE_ONLY_INSTRUCTION
    from apps_rg.runtime.judges.writer_taught_judge_checks import executive_summary_judge_evidence_block

    assert "union of claim_text and display_override_text as authorized proof" in GRADE_ONLY_INSTRUCTION
    block = executive_summary_judge_evidence_block(_summary_plan(), ["f_claims", "f_team"])
    claims, team = block.split("[f_team]")
    # Neither the raw-note figure nor the allocated metric is authorized by the claim, so both are masked.
    assert "45%" not in claims.split("[f_claims]")[1] and "40%" not in claims
    assert "12 regional insurers" in claims
    # Authority is per fact: the same figure stays where the fact's own claim states it.
    assert "45%" in team


def test_a_metric_the_claim_does_not_state_leaves_the_summary_fact_row_with_its_id() -> None:
    from apps_rg.runtime.judges.judge_evidence_statements import rows_with_authorized_figures

    rows = [
        {"fact_id": "f_claims", "citable_ids": ["f_claims", "metric_40pct"], "verified_metrics": ["40% faster filings"]},
        {"fact_id": "f_team", "citable_ids": ["f_team", "metric_rework"], "verified_metrics": ["45% less rework"]},
    ]
    claims, team = rows_with_authorized_figures(rows, _summary_plan())
    assert claims["verified_metrics"] == [] and claims["citable_ids"] == ["f_claims"]
    assert team == rows[1]
    assert rows[0]["verified_metrics"] == ["40% faster filings"]  # the caller's rows are not changed


def test_the_summary_prompt_carries_no_unauthorized_figure_anywhere() -> None:
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import build_v2_prompt_messages

    rows = [{"fact_id": "f_claims", "citable_ids": ["f_claims", "metric_40pct"], "employer": "Example Co",
             "claim": "Set up claims review controls for 12 regional insurers.", "verified_metrics": ["40% faster filings"]}]
    user = build_v2_prompt_messages(
        target_company="Example Co", target_title="CTO", jd_text="Lead claims technology.", briefing_text="",
        allowed_fact_ids_ordered=["f_claims"], compact_verified_facts=rows, selected_fact_plan=_summary_plan(),
    )[1]["content"]
    assert "40%" not in user and "40pct" not in user and "12 regional insurers" in user


def test_an_allocated_figure_reaches_the_summary_writer_and_judges_through_its_approved_claim() -> None:
    """The plan allocates the summary an approved 35% result its fact's claim_text does not state. The
    writer saw it masked, stated no result, and the judges refused the summary for having none."""
    from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges
    from apps_rg.runtime.judges.judge_evidence_statements import section_redactor

    approved = (
        "Steered enterprise AI rollout for a major banking client, establishing data usage controls and "
        "compliance checkpoints that lowered regulatory findings by 35% in the first year."
    )
    fact = {
        "fact_id": "reb_unify_regulated_enterprise_ai_governance",
        "claim_text": "Established regulated financial-services AI governance.",
        "linked_source_fact_ids": ["fact_governance_001", "fact_governance_002"],
        "metric_values": ["35% reduction in regulatory findings across banking AI rollouts"],
    }
    row = enrich_allowed_fact_packet_for_judges([fact])[0]
    assert row["display_override_text"] == approved
    redact = section_redactor("executive_summary", {"facts": [fact]})
    assert redact is not None
    assert "35%" in redact(fact["fact_id"], approved)
    # Only the allocated figure is opened; a linked claim's other figure stays masked.
    assert "40%" not in redact(fact["fact_id"], "accelerate regulatory submissions by 40%")


def test_a_figure_no_linked_claim_states_stays_out_of_the_authorized_field() -> None:
    from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges

    fact = {"fact_id": "f1", "claim_text": "Ran governance.", "linked_source_fact_ids": ["fact_governance_001"]}
    for metrics in (["99% auditability"], []):
        assert "display_override_text" not in enrich_allowed_fact_packet_for_judges([{**fact, "metric_values": metrics}])[0]
