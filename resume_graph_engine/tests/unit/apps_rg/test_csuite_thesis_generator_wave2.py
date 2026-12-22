"""Wave 2 tests: thesis-led 4-5 sentence C-suite generator, positioning roots, FSA-only elevation, and Quantifier-Support Rule."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from apps_rg.runtime.c0.resume_graph_allocation import (
    build_whole_resume_graph_allocation,
    validate_resume_graph_allocation_plan,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXECUTIVE_SUMMARY_INTERNAL_PLUMBING_ROOTS,
    find_unsupported_exec_summary_quantifiers,
    floor_1sig,
)
from apps_rg.runtime.sections.executive_summary_v2.evidence_firewall import (
    verify_and_compact_fact_slice,
)
from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import (
    _build_offline_mock_stub,
    build_v2_prompt_messages,
)
from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import (
    EXEC_SUMMARY_V2_CORE_GATE_IDS,
    evaluate_executive_summary_v2_x2,
    split_sentences,
)
from apps_rg.runtime.validators.executive_summary_x2 import (
    EXEC_SUMMARY_MAX_CHARS,
    EXEC_SUMMARY_MAX_CHARS_PER_SENTENCE,
    EXEC_SUMMARY_MAX_SENTENCES,
    EXEC_SUMMARY_MAX_WORDS,
    EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE,
    EXEC_SUMMARY_MIN_CHARS,
    EXEC_SUMMARY_MIN_SENTENCES,
    EXEC_SUMMARY_TARGET_SENTENCES,
    check_exec_summary_sentence_band_4_to_5,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
RGE_ROOT = REPO_ROOT / "resume_graph_engine"
V2_DIR = RGE_ROOT / "src" / "apps_rg" / "runtime" / "sections" / "executive_summary_v2"
EXAMPLES_PATH = RGE_ROOT / "src" / "apps_rg" / "prompt_assembly" / "examples" / "executive_summary_examples.yaml"


def _valid_4sent_summary() -> str:
    return (
        "Enterprise AI and transformation executive uniting commercial platform productization with regulated governance to accelerate durable growth. "
        "Directed 105 software engineers and data leaders across complex cloud modernization portfolios to establish repeatable delivery. "
        "Productized reusable agentic AI IP generating $22M in revenue and lifting gross margins by 20% while scaling specialized teams. "
        "Grounds model-risk oversight in Fellow of the Society of Actuaries (FSA) rigor, cutting regulatory findings by 35% for enterprise mandates."
    )


def _valid_facts_rows() -> list[dict[str, object]]:
    return [
        {
            "fact_id": "reb_unify_platform_commercialization_leadership",
            "citable_ids": ["reb_unify_platform_commercialization_leadership"],
            "employer": "Unify Consulting",
            "claim": "Productized reusable AI platforms generating $22M in IP-led revenue and expanding gross margins by 20%.",
            "verified_metrics": ["$22M IP-led revenue", "20% gross margin expansion"],
        },
        {
            "fact_id": "reb_slalom_engineering_practice_leadership",
            "citable_ids": ["reb_slalom_engineering_practice_leadership"],
            "employer": "Slalom",
            "claim": "Directed 105 software engineers and data leaders across complex modernization portfolios.",
            "verified_metrics": ["105 software engineers and data leaders"],
        },
        {
            "fact_id": "reb_unify_regulated_enterprise_ai_governance",
            "citable_ids": ["reb_unify_regulated_enterprise_ai_governance"],
            "employer": "Unify Consulting",
            "claim": "Cut regulatory audit findings by 35% across regulated banking AI rollouts.",
            "verified_metrics": ["35% reduction in regulatory findings"],
        },
        {
            "fact_id": "reb_early_career_credentials_quantitative_pedigree",
            "citable_ids": ["reb_early_career_credentials_quantitative_pedigree"],
            "employer": "Early Career Roles",
            "claim": "Fellow of the Society of Actuaries (FSA) and Columbia University M.S. in Biostatistics.",
            "verified_metrics": ["FSA Charter + Columbia M.S. Biostatistics"],
        },
    ]


def test_shape_ssot_constants_and_aliases_agree_on_4_to_5_band() -> None:
    assert (EXEC_SUMMARY_MIN_SENTENCES, EXEC_SUMMARY_TARGET_SENTENCES, EXEC_SUMMARY_MAX_SENTENCES) == (4, 5, 5)
    assert (EXEC_SUMMARY_MIN_CHARS, EXEC_SUMMARY_MAX_CHARS, EXEC_SUMMARY_MAX_CHARS_PER_SENTENCE) == (520, 980, 250)
    assert (EXEC_SUMMARY_MAX_WORDS, EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE) == (145, 40)

    four_sent = "One. Two. Three. Four."
    five_sent = "One. Two. Three. Four. Five."
    three_sent = "One. Two. Three."
    for fn in (
        check_exec_summary_sentence_band_4_to_5,
    ):
        assert fn(four_sent)[0] is True
        assert fn(five_sent)[0] is True
        assert fn(three_sent)[0] is False

    reg = yaml.safe_load((REPO_ROOT / "config" / "governance" / "centralization_registry.yaml").read_text(encoding="utf-8"))
    syms = reg["domain_threshold_owners"]["resume_executive_summary_shape"]["canonical_symbols"]
    assert syms["EXEC_SUMMARY_MIN_SENTENCES"] == 4
    assert syms["EXEC_SUMMARY_MAX_SENTENCES"] == 5
    assert syms["EXEC_SUMMARY_MIN_CHARS"] == 520
    assert syms["EXEC_SUMMARY_MAX_CHARS"] == 980
    assert syms["EXEC_SUMMARY_MAX_WORDS"] == 145
    assert syms["EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE"] == 40
    assert (
        (REPO_ROOT / "config" / "provider_profiles.yaml").read_bytes()
        == (RGE_ROOT / "src" / "apps_rg" / "config" / "provider_profiles.yaml").read_bytes()
    )


def test_executive_summary_v2_loc_stays_under_1100() -> None:
    total_loc = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in sorted(V2_DIR.glob("*.py")))
    assert total_loc <= 1100, f"executive_summary_v2/*.py LOC={total_loc} > 1100"


def test_compiled_prompt_and_examples_enforce_thesis_first_csuite_arc_without_banned_tokens() -> None:
    compact_rows = _valid_facts_rows()
    msgs = build_v2_prompt_messages(
        target_company="New York Life Insurance Company",
        target_title="VP of AI Architecture & Platform Engineering",
        jd_text="Lead enterprise AI platform strategy, model-risk governance, and commercial transformation.",
        briefing_text="Focus on commercial IP productization, regulated AI governance, and engineering scale.",
        allowed_fact_ids_ordered=[str(r["fact_id"]) for r in compact_rows],
        compact_verified_facts=compact_rows,
        credential_elevation_ids=("cert_fsa_001", "edu_columbia_ms_001", "cert_aws_sa_pro_001"),
    )
    compiled_blob = f"{msgs[0]['content']}\n{msgs[1]['content']}"
    low = compiled_blob.lower()

    assert "executive_strategy_thesis" in compiled_blob
    assert "4 to 5 sentences" in low
    assert "520 to 980" in low
    # The length rule is rendered from the X2 shape constants (audit ADV4-10): no word floor the gate lacks.
    assert "at most 145 words in total" in low and "95 to 145" not in low
    assert "fellow of the society of actuaries (fsa)" in low
    assert "cert_aws_sa_pro_001" not in msgs[1]["content"]
    assert "abstention precision" not in low
    assert "sow portfolio" not in low

    ex_doc = yaml.safe_load(EXAMPLES_PATH.read_text(encoding="utf-8"))
    positives = [e for e in ex_doc["examples"] if e.get("category") == "positive_variant"]
    assert len(positives) >= 4
    for ex in positives:
        after = str(ex.get("after") or "").strip()
        sents = split_sentences(after)
        assert 4 <= len(sents) <= 5, f"{ex['id']} has {len(sents)} sentences"
        assert "[" in after and "]" in after, f"{ex['id']} must use bracket placeholders only"
        after_low = after.lower()
        for banned in ("abstention precision", "sow portfolio", "charters", "aws"):
            assert banned not in after_low, f"{ex['id']} contains banned token {banned!r}"


def test_quantifier_support_rule_derivations_and_rejections() -> None:
    assert floor_1sig(105) == 100
    assert floor_1sig(33) == 30
    assert floor_1sig(25) == 20

    facts = _valid_facts_rows()
    v_nums = frozenset({"105", "$22m", "22m", "20%", "35%"})
    v_corpus = "105 software engineers and data leaders $22m ip-led revenue 20% gross margin 35% regulatory audit findings fsa"
    ledger_with_22m = [
        {"claim_text": "S1", "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]},
        {"claim_text": "S2", "source_fact_ids": ["reb_unify_platform_commercialization_leadership"]},
        {"claim_text": "S3", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
        {"claim_text": "S4", "source_fact_ids": ["reb_early_career_credentials_quantitative_pedigree"]},
    ]

    # 100+ accepted for 105; $20M+ accepted for $22M; multi-million-dollar accepted with bound $22M; valid plural domain nouns pass.
    valid_plus = (
        "Enterprise AI executive directing 100+ software engineers across regulated financial institutions and global enterprises. "
        "Productized multi-million-dollar AI platform IP stewarding $20M+ in revenue and expanding margins by 20%. "
        "Established model-risk controls cutting regulatory findings by 35% across core operating units. "
        "Grounds executive oversight in Fellow of the Society of Actuaries (FSA) quantitative discipline."
    )
    assert (
        find_unsupported_exec_summary_quantifiers(
            valid_plus,
            verified_numbers=v_nums,
            verified_corpus_lower=v_corpus,
            claim_ledger=ledger_with_22m,
            compact_facts=facts,
        )
        == []
    )

    # Unsupported tenure ("20+ years" even though 20% is verified; "two decades") must fail.
    for bad_tenure in (
        "Enterprise AI executive with 20+ years scaling regulated platforms for financial institutions.",
        "Enterprise AI executive bringing two decades of experience across enterprise transformations.",
    ):
        hits = find_unsupported_exec_summary_quantifiers(
            bad_tenure,
            verified_numbers=v_nums,
            verified_corpus_lower=v_corpus,
            claim_ledger=ledger_with_22m,
            compact_facts=facts,
        )
        assert any("unsupported_tenure" in h for h in hits), f"Expected tenure failure for {bad_tenure!r}, got {hits}"

    # "multi-million-dollar" rejected when bound ledger/facts lack any >= $2M dollar figure.
    ledger_without_2m = [
        {"claim_text": "S1", "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]},
        {"claim_text": "S2", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
    ]
    mm_hits = find_unsupported_exec_summary_quantifiers(
        "Built multi-million-dollar enterprise AI governance platforms.",
        verified_numbers=v_nums,
        verified_corpus_lower=v_corpus,
        claim_ledger=ledger_without_2m,
        compact_facts=facts,
    )
    assert "unsupported_multiplier:multi-million" in mm_hits

    # Fabricated org stretch ("dozens of enterprises", "multiple Fortune 100 insurers", "100+ organizations" backed only by 105 engineers) fails.
    for bad_org in (
        "Scaled AI governance across dozens of enterprises and banking clients.",
        "Advised multiple Fortune 100 insurers on cloud modernization.",
        "Led 100+ organizations through enterprise AI modernization programs.",
    ):
        hits = find_unsupported_exec_summary_quantifiers(
            bad_org,
            verified_numbers=v_nums,
            verified_corpus_lower=v_corpus,
            claim_ledger=ledger_with_22m,
            compact_facts=facts,
        )
        assert any("unsupported_org_quantifier" in h for h in hits), f"Expected org failure for {bad_org!r}, got {hits}"


def test_evidence_firewall_and_x2_ban_aws_certs_and_zero_tolerance_tokens() -> None:
    compact_rows, nums, corpus = verify_and_compact_fact_slice(
        selected_fact_plan={
            "facts": [
                {
                    "fact_id": "reb_early_career_credentials_quantitative_pedigree",
                    "employer": "Early Career Roles",
                    "claim_text": "Fellow of the Society of Actuaries (FSA) and Columbia University M.S. in Biostatistics.",
                    "metric_outcome_ids": ["metric_early_career_fsa_biostat_credential_elevation"],
                    "allowed_graph_evidence_ids": ["reb_early_career_credentials_quantitative_pedigree"],
                },
            ]
        },
        allowed_fact_ids={"reb_early_career_credentials_quantitative_pedigree"},
        base_resume={"facts": {"certifications": [{"name": "AWS Certified Solutions Architect", "year": "2023"}], "metrics_summary": {"total_revenue_impact": "$82M+"}}},
    )
    assert "aws solutions architect" not in json.dumps(compact_rows).lower()
    assert "82m" not in nums and "2023" not in nums

    base_text = _valid_4sent_summary()
    ledger = [{"claim_text": f"S{i}", "source_fact_ids": [r["fact_id"]]} for i, r in enumerate(_valid_facts_rows(), 1)]
    v_nums = frozenset({"105", "$22m", "22m", "20%", "35%"})
    v_corpus = "105 software engineers and data leaders $22m 20% 35% fsa slalom unify consulting"

    aws_draft = base_text.replace(
        "Grounds model-risk oversight in Fellow of the Society of Actuaries (FSA) rigor",
        "Grounds model-risk oversight in AWS Solutions Architect Professional and FSA rigor",
    )
    aws_gates = {
        g["gate_id"]: g
        for g in evaluate_executive_summary_v2_x2(
            resume_display_text=aws_draft,
            claim_ledger=ledger,
            parsed_output={"resume_display_text": aws_draft},
            allowed_fact_ids={str(r["fact_id"]) for r in _valid_facts_rows()},
            verified_numbers=v_nums,
            verified_corpus_lower=v_corpus,
            target_company="New York Life Insurance Company",
            jd_text="Enterprise AI architecture.",
            credential_elevation_ids=("cert_fsa_001", "edu_columbia_ms_001", "cert_aws_sa_pro_001"),
        )
    }
    assert aws_gates["x2_executive_summary_credential_elevation"]["pass"] is False
    assert aws_gates["x2_executive_summary_implementation_jargon_cap"]["pass"] is False


def test_offline_mock_stub_emits_thesis_first_4_sentence_summary() -> None:
    facts = _valid_facts_rows()
    allowed = {str(r["fact_id"]) for r in facts}
    stub = _build_offline_mock_stub(facts, allowed)
    assert isinstance(stub.get("executive_strategy_thesis"), str) and len(stub["executive_strategy_thesis"].split()) >= 10
    gates = evaluate_executive_summary_v2_x2(
        resume_display_text=stub["resume_display_text"],
        claim_ledger=stub["claim_ledger"],
        parsed_output=stub,
        allowed_fact_ids=allowed,
        verified_numbers=frozenset({"105", "$22m", "22m", "20%", "35%"}),
        verified_corpus_lower="105 software engineers and data leaders $22m 20% 35% fsa",
        target_company="New York Life Insurance Company",
        jd_text="Enterprise AI leadership.",
        credential_elevation_ids=("cert_fsa_001",),
    )
    by_id = {g["gate_id"]: g for g in gates}
    for gid in EXEC_SUMMARY_V2_CORE_GATE_IDS:
        assert by_id[gid]["pass"] is True, f"{gid} failed on mock stub: {by_id[gid]}"


def test_slot_candidates_excludes_internal_runtime_plumbing_from_executive_summary() -> None:
    # Third field: whether the JD carries an actuarial/insurance/biostat requirement that elevates credentials.
    for role, jd, expects_credential_root in (
        (
            "VP of AI Architecture & Platform Engineering",
            "New York Life Insurance Company - Lead enterprise AI platform productization, regulated model-risk governance, and engineering scale.",
            True,
        ),
        (
            "Senior Vice President, IT Strategy & Innovation",
            "Brown & Brown Insurance - Lead enterprise technology strategy, core P&C insurance platform modernization, and AI governance.",
            True,
        ),
        (
            "Head of Forward Deployed Engineering",
            "Truist Financial Corporation - Build Forward Deployed Engineering organization, AWS modernization, and SR 11-7 governance.",
            False,
        ),
    ):
        bundle = build_whole_resume_graph_allocation(
            repo_root=RGE_ROOT,
            target_role=role,
            jd_text=jd,
            briefing_text=jd,
        )
        assert validate_resume_graph_allocation_plan(bundle["allocation_plan"]) == []
        exec_rows = [r for r in bundle["allocation_plan"]["assignments"] if r["section_id"] == "executive_summary"]
        exec_roots = {str(r["root_id"]) for r in exec_rows}
        assert not (exec_roots & EXECUTIVE_SUMMARY_INTERNAL_PLUMBING_ROOTS), (
            f"{role} leaked internal plumbing roots into executive_summary: {exec_roots & EXECUTIVE_SUMMARY_INTERNAL_PLUMBING_ROOTS}"
        )
        claim01 = next(r for r in exec_rows if r["claim_unit_id"] == "executive_summary:claim:01")
        assert claim01["root_id"] != "reb_slalom_governed_runtime_scaling"
        # A credential claim follows JD relevance: the summary's JD-driven fourth claim carries the
        # elevated actuarial credential only when the JD asks for it.
        (gap_decision,) = bundle["allocation_plan"]["optional_slot_decisions"]
        assert (gap_decision["reason"] == "covers_uncovered_credential") is expects_credential_root, (
            f"{role}: credential claim presence must follow JD relevance ({exec_roots}, {gap_decision['reason']})"
        )


def test_a_posting_no_allocated_skill_answers_is_refused_not_matched_by_a_stray_word() -> None:
    """This one line used to pass because "33 enterprise AI and analytics charters", wording no older
    source holds, shares "analytics" with it. With that wording held, no allocated skill answers it."""
    from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError

    with pytest.raises(ResumeGraphAllocationError) as err:
        build_whole_resume_graph_allocation(
            repo_root=RGE_ROOT,
            target_role="VP, Head of Artificial Intelligence",
            jd_text="Lead Generative AI, applied AI platforms, underwriting and actuarial analytics transformation.",
            briefing_text="Internal field enablement through NYL360.",
        )
    assert err.value.receipt["empty_sections"] == ["competencies"]


def test_whole_resume_allocation_and_prompt_align_required_vs_citable_with_zero_plumbing() -> None:
    """The executive summary slice of a real whole-resume allocation (the only slice a lane gets)."""
    from apps_rg.runtime.c0.resume_graph_allocation import slice_section_plan_for_allocation
    from apps_rg.runtime.c0.resume_graph_claim_binding import required_allocation_fact_bindings
    from apps_rg.runtime.sections.graph_evidence_contract import build_allowed_fact_ids_for_plan_facts

    for company, role, jd, briefing in (
        (
            "New York Life Insurance Company",
            "VP, Head of Artificial Intelligence",
            "Lead Generative AI, applied AI platforms, model risk governance, underwriting and actuarial analytics transformation.",
            "Internal field enablement through NYL360.",
        ),
        (
            "Citigroup",
            "Head of AI Strategy - Firmwide AI",
            "Firmwide AI strategy, model risk governance, capital allocation, strategic partnerships.",
            "OCC Bulletin 2026-13 governance and RoTCE leverage.",
        ),
    ):
        bundle = build_whole_resume_graph_allocation(
            repo_root=RGE_ROOT,
            target_role=role,
            jd_text=jd,
            briefing_text=briefing,
        )
        sliced = slice_section_plan_for_allocation(
            section_plan=bundle["section_plans"]["executive_summary"],
            allocation_plan=bundle["allocation_plan"],
            final_evidence_contract=bundle["section_final_evidence_contracts"]["executive_summary"],
            section_id="executive_summary",
        )
        ordered, allowed = build_allowed_fact_ids_for_plan_facts(sliced["facts"])
        compact_rows, _nums, _corpus = verify_and_compact_fact_slice(sliced, allowed, {"facts": {}})
        msgs = build_v2_prompt_messages(
            target_company=company,
            target_title=role,
            jd_text=jd,
            briefing_text=briefing,
            allowed_fact_ids_ordered=ordered,
            compact_verified_facts=compact_rows,
            credential_elevation_ids=sliced.get("credential_elevation_ids") or (),
            selected_fact_plan=sliced,
        )
        user_msg = msgs[1]["content"]
        req_block = user_msg.split("REQUIRED_ALLOCATION_FACT_IDS", 1)[1].split("ALLOWED_SOURCE_FACT_IDS:", 1)[0]
        req_json = json.loads(req_block.split("\n", 1)[1].strip())
        allowed_block = user_msg.split("ALLOWED_SOURCE_FACT_IDS:\n", 1)[1].split("\n\nVERIFIED_FACTS_JSON", 1)[0]
        allowed_citable_ids = json.loads(allowed_block.strip())

        req_fids = [row["fact_id"] for row in req_json]
        assert len(req_fids) == len(set(req_fids))
        assert len(req_fids) <= 4
        assert set(req_fids) <= set(allowed_citable_ids)
        assert not (set(req_fids) & EXECUTIVE_SUMMARY_INTERNAL_PLUMBING_ROOTS)
        assert not (set(allowed_citable_ids) & EXECUTIVE_SUMMARY_INTERNAL_PLUMBING_ROOTS)
        assert len(required_allocation_fact_bindings(sliced, section_id="executive_summary")) == len(req_fids)


def test_evidence_firewall_prioritizes_allocated_roots_and_prompt_deduplicates_req_alloc() -> None:
    facts = [
        {"fact_id": f"reb_filler_{i:02d}", "claim_text": f"Filler claim {i}.", "allowed_graph_evidence_ids": [f"reb_filler_{i:02d}"]}
        for i in range(1, 9)
    ] + [
        {"fact_id": "reb_tail_alloc_a", "claim_text": "Tail allocated claim A.", "allowed_graph_evidence_ids": ["reb_tail_alloc_a"]},
        {"fact_id": "reb_tail_alloc_b", "claim_text": "Tail allocated claim B.", "allowed_graph_evidence_ids": ["reb_tail_alloc_b"]},
    ]
    plan = {
        "facts": facts,
        "allocation_assignments": [
            {"section_id": "executive_summary", "claim_unit_id": "executive_summary:claim:01", "root_id": "reb_tail_alloc_a"},
            {"section_id": "executive_summary", "claim_unit_id": "executive_summary:claim:02", "root_id": "reb_tail_alloc_a"},
            {"section_id": "executive_summary", "claim_unit_id": "executive_summary:claim:03", "root_id": "reb_tail_alloc_b"},
        ],
    }
    allowed = {f["fact_id"] for f in facts}
    compact_rows, _nums, _corpus = verify_and_compact_fact_slice(plan, allowed, {"facts": {}})
    compact_fids = [r["fact_id"] for r in compact_rows]
    assert "reb_tail_alloc_a" in compact_fids
    assert "reb_tail_alloc_b" in compact_fids

    msgs = build_v2_prompt_messages(
        target_company="TestCo",
        target_title="VP AI",
        jd_text="Enterprise AI",
        briefing_text="",
        allowed_fact_ids_ordered=sorted(allowed),
        compact_verified_facts=compact_rows,
        selected_fact_plan=plan,
    )
    user_msg = msgs[1]["content"]
    req_block = user_msg.split("REQUIRED_ALLOCATION_FACT_IDS", 1)[1].split("ALLOWED_SOURCE_FACT_IDS:", 1)[0]
    req_json = json.loads(req_block.split("\n", 1)[1].strip())
    assert [r["fact_id"] for r in req_json] == ["reb_tail_alloc_a", "reb_tail_alloc_b"]
