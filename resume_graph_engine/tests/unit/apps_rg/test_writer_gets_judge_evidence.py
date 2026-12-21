"""Writers are shown every statement their judges read (run 46: six sections refused on evidence the
writer never had), and the prompts no longer tell writers to join an action to a result."""
from __future__ import annotations

from typing import Any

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
    assert block.startswith(JUDGE_EVIDENCE_BLOCK_MARKER)
    assert "RESULT BINDING" in block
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
