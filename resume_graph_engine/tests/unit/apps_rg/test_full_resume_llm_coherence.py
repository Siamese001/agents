"""Full-resume LLM coherence aggregation gate."""

from __future__ import annotations

import json
from pathlib import Path

from apps_rg.runtime.assembly.final_resume_x2 import gate_x2_full_resume_llm_coherence_aggregation
from apps_rg.runtime.assembly.full_resume_llm_coherence import (
    FULL_RESUME_COHERENCE_RUBRIC_VERSION,
    LENS_DEFINITIONS,
    aggregate_full_resume_coherence,
    build_full_resume_evidence_packet,
    emit_full_resume_llm_coherence_review,
    run_full_resume_coherence_judges,
    _build_prompt,
    _finding_is_negative_assertion,
)
from apps_rg.runtime.judges.executive_summary_x1d import (
    IDE_CLI_SESSION_MARKER,
    JudgeOutput,
    _filesystem_path,
    _write_artifact,
)
from apps_rg.runtime.providers.openai_cli_transport import OpenAICliTransportError


def _judge(
    *,
    key: str,
    pass_: bool,
    blocked: bool = False,
    mocked: bool = False,
    score: float | None = None,
    score_scale: str = "0_to_1",
    normalized_score: float | None = None,
    decisive_failure: bool | None = None,
    findings: list[str] | None = None,
) -> JudgeOutput:
    sc = (0.94 if pass_ else 0.2) if score is None else score
    nsc = (0.94 if pass_ else 0.2) if normalized_score is None else normalized_score
    df = (not pass_) if decisive_failure is None else decisive_failure
    return JudgeOutput(
        judge_id=f"x1d_{key}_full_resume_coherence",
        provider_name=key,
        provider_key=key,
        evaluator_mode="MOCKED" if mocked else "LIVE",
        provider_status="MOCKED" if mocked else ("BLOCKED_PROVIDER_UNAVAILABLE" if blocked else "OK"),
        model_name="test",
        provider_available=not blocked and not mocked,
        provider_blocked=blocked,
        exact_provider_error="blocked" if blocked else None,
        rubric_version="test",
        input_hash="abc",
        output_hash="def",
        score=sc,
        score_scale=score_scale,
        normalized_score=nsc,
        threshold=4.4 if score_scale == "0_to_5" else 0.88,
        normalized_threshold=0.88,
        pass_=pass_,
        decisive_failure=df,
        findings=findings or [],
        cited_sentence_indexes=[],
        remediation_suggestions=[],
    )


def test_provider_blocked_not_counted_as_pass():
    judges = [
        _judge(key="slot1_judge", pass_=True),
        _judge(key="openai_chatgpt", pass_=True, blocked=True),
        _judge(key="anthropic_claude", pass_=False, blocked=True),
    ]
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=[])
    assert agg["model_backed_pass_count"] == 1
    assert agg["full_resume_coherence_pass"] is False


def test_quorum_pass_with_two_live_judges():
    judges = [
        _judge(key="slot1_judge", pass_=True),
        _judge(key="openai_chatgpt", pass_=True),
        _judge(key="anthropic_claude", pass_=False),
    ]
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=[])
    assert agg["full_resume_coherence_pass"] is True


def test_two_judge_split_with_passing_mean_and_no_decisive_failure_passes_quorum():
    judges = [
        _judge(key="slot1_judge", pass_=True),  # score 0.94 >= 0.88
        _judge(
            key="openai_chatgpt",
            pass_=False,
            score=4.2,
            score_scale="0_to_5",
            normalized_score=0.84,
            decisive_failure=False,
            findings=["Dissenting commentary on role fit."],
        ),
    ]
    # Mean normalized score is (0.94 + 0.84) / 2 = 0.89 >= 0.88
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=[])
    assert agg["full_resume_coherence_pass"] is True
    assert agg["decisive_reason"] == "quorum_pass_no_blockers"
    assert "judge_dissent:x1d_openai_chatgpt_full_resume_coherence" in agg["warnings"]


def test_two_judge_split_with_decisive_failure_blocks():
    judges = [
        _judge(key="slot1_judge", pass_=True),
        _judge(
            key="openai_chatgpt",
            pass_=False,
            score=3.7,
            score_scale="0_to_5",
            normalized_score=0.74,
            decisive_failure=True,
            findings=["JD language used as primary proof."],
        ),
    ]
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=[])
    assert agg["full_resume_coherence_pass"] is False


def test_duplicate_certifications_in_competencies_fails_deterministic_blocker(tmp_path: Path):
    final = {
        "final_resume_hash": "deadbeef",
        "candidate_identity": {"candidate_name": "Test", "header_contact": {}},
        "sections": [
            {
                "section_id": "competencies",
                "assemble_order": 10,
                "l2_output_snapshot": {
                    "competencies": [
                        {
                            "category_label": "Certifications",
                            "terms": [
                                {"text": "AWS Certified Solutions Architect", "source_fact_id": "f1"},
                                {"text": "AWS Certified Machine Learning Engineer", "source_fact_id": "f1"},
                                {"text": "Fellow of the Society of Actuaries", "source_fact_id": "f1"},
                            ],
                            "source_fact_ids": ["f1"],
                        }
                    ]
                },
            },
            {
                "section_id": "certifications",
                "assemble_order": 12,
                "copied_text_exact": json.dumps([{"name": "AWS Certified Solutions Architect"}]),
            },
        ],
    }
    review = emit_full_resume_llm_coherence_review(
        final_resume=final,
        final_resume_path=tmp_path / "final_resume.json",
        output_dir=tmp_path,
        mode="mocked",
    )
    assert review["full_resume_coherence_pass"] is False
    assert any("credential" in b for b in review["blockers"])
    gate = gate_x2_full_resume_llm_coherence_aggregation(review, required=True)
    assert gate.pass_ is False


def test_locked_experience_credential_is_not_competencies_duplication(tmp_path: Path):
    final = {
        "final_resume_hash": "f00d",
        "candidate_identity": {"candidate_name": "Test", "header_contact": {}},
        "sections": [
            {
                "section_id": "headline",
                "assemble_order": 1,
                "l2_output_snapshot": {"headline_line": "SVP Engineering | Agentic AI Platforms"},
            },
            {
                "section_id": "executive_summary",
                "assemble_order": 2,
                "l2_output_snapshot": {
                    "resume_display_text": "Executive leader building governed AI platforms."
                },
            },
            {
                "section_id": "competencies",
                "assemble_order": 3,
                "l2_output_snapshot": {
                    "competencies": [
                        {
                            "category_label": "AI Platform Architecture",
                            "terms": [
                                {"text": "runtime governance", "source_fact_id": "f1"},
                                {"text": "multi-agent orchestration", "source_fact_id": "f1"},
                            ],
                            "source_fact_ids": ["f1"],
                        }
                    ]
                },
            },
            {
                "section_id": "early_career",
                "assemble_order": 12,
                "copied_text_exact": json.dumps(
                    {
                        "employer": "Early Career Roles",
                        "title": "Actuarial Consultant and Quantitative Roles",
                        "location": "Philadelphia, PA",
                        "start_date": "2002-10",
                        "end_date": "2009-09",
                        "bullets": [
                            {
                                "text": (
                                    "As a Fellow of the Society of Actuaries (FSA), "
                                    "priced derivatives and built stochastic capital models."
                                )
                            }
                        ],
                    }
                ),
            },
            {
                "section_id": "education",
                "assemble_order": 13,
                "copied_text_exact": json.dumps([]),
            },
            {
                "section_id": "certifications",
                "assemble_order": 14,
                "copied_text_exact": json.dumps([{"name": "Fellow of the Society of Actuaries"}]),
            },
        ],
    }
    review = emit_full_resume_llm_coherence_review(
        final_resume=final,
        final_resume_path=tmp_path / "final_resume.json",
        output_dir=tmp_path / "review",
        mode="mocked",
    )

    assert not any("credential_name_in_competencies_block" in b for b in review["blockers"])
    assert any(
        "credential_section_ownership_duplicate:Fellow of the Society of Actuaries" in b
        for b in review["blockers"]
    )


def test_provider_artifact_write_recreates_missing_parent(tmp_path: Path):
    artifact = tmp_path / "missing" / "x1d_provider_request.json"

    written = _write_artifact(artifact, {"ok": True})

    assert Path(written).is_file()
    assert json.loads(artifact.read_text(encoding="utf-8")) == {"ok": True}


def test_provider_artifact_write_handles_long_windows_path(tmp_path: Path):
    base = tmp_path
    filename = "x1d_gemini_provider_request_20260705_185523_857.json"
    while len(str((base / filename).resolve(strict=False))) <= 260:
        base = base / f"deep_segment_{len(base.parts):02d}"
    artifact = base / filename

    written = _write_artifact(artifact, {"ok": True})

    assert json.loads(Path(_filesystem_path(Path(written))).read_text(encoding="utf-8")) == {"ok": True}


def test_full_resume_coherence_judge_request_artifact_survives_long_run_root(
    monkeypatch,
    tmp_path: Path,
):
    base = tmp_path
    filename = "x1d_gemini_provider_request_20260705_185523_857.json"
    while len(str((base / filename).resolve(strict=False))) <= 260:
        base = base / f"deep_segment_{len(base.parts):02d}"
    artifact_base = base / "coherence_judge_providers"
    monkeypatch.setattr(
        "apps_rg.runtime.assembly.full_resume_llm_coherence.resolve_x1d_provider_credentials",
        lambda *_a, **_k: (IDE_CLI_SESSION_MARKER, []),
    )

    def _cli_down(*_args, **_kwargs):
        raise OpenAICliTransportError("backend down")

    monkeypatch.setattr("apps_rg.runtime.judges.x1d_ide_cli.run_openai_cli_structured", _cli_down)

    judges = run_full_resume_coherence_judges(
        full_resume_text="SVP agentic AI platform engineering resume.",
        target_company="Anthropic",
        target_role="Manager of Applied AI Architecture, Partnerships",
        judge_roster=["slot1_judge"],
        artifact_base=artifact_base,
    )

    assert judges[0].provider_blocked is True
    assert "No such file or directory" not in str(judges[0].exact_provider_error)
    request_artifacts = sorted(Path(_filesystem_path(artifact_base)).glob("*provider_request*.json"))
    assert request_artifacts


def test_strong_resume_passes_deterministic_preflight_when_judges_pass(tmp_path: Path):
    final = {
        "final_resume_hash": "cafebabe",
        "candidate_identity": {"candidate_name": "Test", "header_contact": {}},
        "sections": [
            {
                "section_id": "headline",
                "assemble_order": 1,
                "l2_output_snapshot": {"headline_line": "SVP Engineering | Agentic AI Platforms"},
            },
            {
                "section_id": "executive_summary",
                "assemble_order": 2,
                "l2_output_snapshot": {
                    "resume_display_text": "Executive leader building agentic AI platforms with governance."
                },
            },
            {
                "section_id": "competencies",
                "assemble_order": 10,
                "l2_output_snapshot": {
                    "competencies": [
                        {
                            "category_label": "Agentic AI Platform Architecture",
                            "terms": [
                                {"text": "deterministic routing", "source_fact_id": "b1"},
                                {"text": "multi-agent orchestration", "source_fact_id": "b1"},
                                {"text": "GraphRAG retrieval", "source_fact_id": "b1"},
                            ],
                            "source_fact_ids": ["b1"],
                        },
                        {
                            "category_label": "AI Reliability and Evaluation",
                            "terms": [
                                {"text": "validation gates", "source_fact_id": "b2"},
                                {"text": "telemetry instrumentation", "source_fact_id": "b2"},
                                {"text": "rollback controls", "source_fact_id": "b2"},
                            ],
                            "source_fact_ids": ["b2"],
                        },
                        {
                            "category_label": "Enterprise Data and Governance",
                            "terms": [
                                {"text": "data catalogs", "source_fact_id": "b3"},
                                {"text": "regulatory reporting controls", "source_fact_id": "b3"},
                                {"text": "automated validation frameworks", "source_fact_id": "b3"},
                            ],
                            "source_fact_ids": ["b3"],
                        },
                        {
                            "category_label": "Cloud and Distributed Infrastructure",
                            "terms": [
                                {"text": "AWS", "source_fact_id": "b4"},
                                {"text": "Databricks Lakehouse", "source_fact_id": "b4"},
                                {"text": "microservices", "source_fact_id": "b4"},
                            ],
                            "source_fact_ids": ["b4"],
                        },
                        {
                            "category_label": "Platform Commercialization",
                            "terms": [
                                {"text": "reusable IP strategy", "source_fact_id": "b5"},
                                {"text": "managed AI services", "source_fact_id": "b5"},
                                {"text": "enterprise adoption", "source_fact_id": "b5"},
                            ],
                            "source_fact_ids": ["b5"],
                        },
                        {
                            "category_label": "Engineering Leadership",
                            "terms": [
                                {"text": "platform roadmap ownership", "source_fact_id": "b6"},
                                {"text": "ML engineering scale-out", "source_fact_id": "b6"},
                                {"text": "cross-functional delivery governance", "source_fact_id": "b6"},
                            ],
                            "source_fact_ids": ["b6"],
                        },
                    ]
                },
            },
            {
                "section_id": "certifications",
                "assemble_order": 12,
                "copied_text_exact": json.dumps([{"name": "AWS Certified Solutions Architect"}]),
            },
        ],
    }
    judges = run_full_resume_coherence_judges(
        full_resume_text="SVP agentic AI platform engineering resume.",
        target_company="Brown & Brown",
        target_role="Senior Vice President, IT Strategy & Innovation",
        mode="mocked",
    )
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=[])
    # mocked judges never pass quorum — artifact still emitted with explicit fail
    assert agg["full_resume_coherence_pass"] is False
    review = emit_full_resume_llm_coherence_review(
        final_resume=final,
        final_resume_path=tmp_path / "final_resume.json",
        output_dir=tmp_path / "strong",
        target_company="Brown & Brown",
        target_role="SVP IT Strategy",
        mode="mocked",
    )
    assert (tmp_path / "strong" / "full_resume_llm_coherence_review.json").is_file()
    pre_blockers = review.get("blockers") or []
    assert not any("credential_duplication" in b for b in pre_blockers)


def test_gate_requires_artifact_when_enabled():
    g = gate_x2_full_resume_llm_coherence_aggregation(None, required=True)
    assert g.pass_ is False
    g2 = gate_x2_full_resume_llm_coherence_aggregation(
        {"full_resume_coherence_pass": True},
        required=True,
    )
    assert g2.pass_ is True


def test_candidate_evidence_packet_preserves_unique_metric_authority_without_diagnostics():
    final = {
        "sections": [
            {
                "section_id": "executive_summary",
                "l2_output_snapshot": {
                    "claim_ledger": [
                        {
                            "claim_text": "Scaled an IP portfolio to $22M in revenue.",
                            "source_fact_ids": ["fact_engineering_platform_006"],
                        }
                    ],
                    "selected_fact_plan": {
                        "allocation_plan_digest": "a" * 64,
                        "graph_candidate_decision_ledger": ["must-not-leak"],
                        "facts": [
                            {
                                "fact_id": "reb_unify_platform_commercialization_leadership",
                                "claim_text": "Platform productization and IP-led revenue",
                                "source_fact_ids": ["fact_engineering_platform_006"],
                                "graph_skill_node_ids": ["skill_agentic_platform_productization"],
                                "metric_outcome_ids": ["metric_unify_22m_ip_led_revenue"],
                                "metric_values": ["$22M IP-led revenue"],
                                "allocation_claim_unit_ids": ["executive_summary:claim:01"],
                                "verification_status": "allocation_authority_pass",
                            }
                        ],
                    },
                },
            }
        ]
    }

    packet = build_full_resume_evidence_packet(final)
    encoded = json.dumps(packet, sort_keys=True)
    fact = packet["sections"][0]["selected_candidate_facts"][0]

    assert fact["metric_outcome_ids"] == ["metric_unify_22m_ip_led_revenue"]
    assert fact["metric_values"] == ["$22M IP-led revenue"]
    assert "graph_candidate_decision_ledger" not in encoded
    prompt = _build_prompt(
        full_resume_text="EXECUTIVE SUMMARY\nScaled an IP portfolio to $22M in revenue.",
        target_company="Anthropic",
        target_role="Partnerships Lead",
        jd_context="JD asks for partner growth.",
        evidence_packet=packet,
    )
    assert "CANDIDATE_EVIDENCE_PACKET (candidate proof)" in prompt
    assert "TARGETING_CONTEXT (not proof)" in prompt
    assert "surface-text repetition is not required" in prompt


def test_target_mandate_divergence_blocks_release_even_with_high_mean():
    judges = [
        _judge(key="slot1_judge", pass_=True),  # score 0.9 >= 0.8
        JudgeOutput(
            judge_id="x1d_openai_chatgpt_full_resume_coherence",
            provider_name="openai_chatgpt",
            provider_key="openai_chatgpt",
            evaluator_mode="LIVE",
            provider_status="OK",
            model_name="gpt-5.6-luna",
            provider_available=True,
            provider_blocked=False,
            exact_provider_error=None,
            rubric_version="test",
            input_hash="abc",
            output_hash="def",
            score=3.6,
            score_scale="0_to_5",
            normalized_score=0.72,
            threshold=4.0,
            normalized_threshold=0.8,
            pass_=False,
            decisive_failure=False,
            findings=["Target mandate divergence: generated engineering platform resume for consulting/PE role."],
            cited_sentence_indexes=[],
            remediation_suggestions=[],
        ),
    ]
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=[])
    assert agg["full_resume_coherence_pass"] is False
    assert any("target_mandate_divergence" in b for b in agg["blockers"])


def test_finding_is_negative_assertion_classifications():
    # Findings asserting absence of defects should be recognized as negative assertions
    assert _finding_is_negative_assertion("No target-mandate divergence, seniority downgrade, or JD-only proof invention is evident.") is True
    assert _finding_is_negative_assertion("Zero credential leakage.") is True
    assert _finding_is_negative_assertion("Target-mandate divergence is not evident.") is True
    assert _finding_is_negative_assertion("Free of credential duplication.") is True
    assert _finding_is_negative_assertion("All metrics demonstrate strict binding without invention or distortion.") is True
    assert _finding_is_negative_assertion("No unsupported JD proof found.") is True

    # Real defect findings should NOT be treated as negative assertions
    assert _finding_is_negative_assertion("Target mandate divergence: generated engineering platform resume for consulting/PE role.") is False
    assert _finding_is_negative_assertion("JD language used as primary proof.") is False
    assert _finding_is_negative_assertion("Briefing proof is unsupported.") is False
    assert _finding_is_negative_assertion("Three EY metrics—$15M, 40%, and 12%—lack explicit candidate-packet bindings and require proof review.") is False


def test_negative_assertion_praise_finding_does_not_block_and_allows_mean_quorum():
    judges = [
        _judge(key="slot1_judge", pass_=True),  # score 0.94 >= 0.88
        _judge(
            key="openai_chatgpt",
            pass_=False,
            score=4.2,
            score_scale="0_to_5",
            normalized_score=0.84,
            decisive_failure=False,
            findings=[
                "The summary is coherent but dense.",
                "No target-mandate divergence, seniority downgrade, or JD-only proof invention is evident.",
                "Competencies are structured and free of credential duplication.",
            ],
        ),
    ]
    # Mean normalized score: (0.94 + 0.84) / 2 = 0.89 >= 0.88
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=[])
    assert agg["full_resume_coherence_pass"] is True
    assert agg["blockers"] == []
    assert agg["decisive_reason"] == "quorum_pass_no_blockers"
    assert "judge_dissent:x1d_openai_chatgpt_full_resume_coherence" in agg["warnings"]


def test_build_full_resume_evidence_packet_includes_locked_inline_sections():
    final = {
        "final_resume_hash": "test1234",
        "sections": [
            {
                "section_id": "early_career",
                "section_kind": "locked_copy_inline",
                "copied_text_exact": json.dumps({
                    "employer": "Ernst & Young",
                    "fact_id": "exp_early_career_001",
                    "role_narrative": "Led quantitative analytics.",
                    "bullets": [
                        {
                            "bullet_id": "bul_ey_001",
                            "text": "Regulatory Modernization: Directed a $15M transformation program.",
                            "metric_raw": "$15M transformation program",
                            "technologies": ["predictive modeling", "data lineage"],
                        }
                    ],
                }),
            },
            {
                "section_id": "education",
                "section_kind": "locked_copy_inline",
                "copied_text_exact": json.dumps([
                    {
                        "fact_id": "edu_columbia_001",
                        "degree": "Master of Science in Biostatistics",
                        "institution": "Columbia University",
                    }
                ]),
            },
            {
                "section_id": "certifications",
                "section_kind": "locked_copy_inline",
                "copied_text_exact": json.dumps([
                    {
                        "fact_id": "cert_aws_001",
                        "name": "AWS Certified Solutions Architect",
                        "issuing_organization": "Amazon Web Services",
                    }
                ]),
            },
        ],
    }

    packet = build_full_resume_evidence_packet(final)
    section_ids = [s["section_id"] for s in packet["sections"]]
    assert "early_career" in section_ids
    assert "education" in section_ids
    assert "certifications" in section_ids

    early_career_sec = next(s for s in packet["sections"] if s["section_id"] == "early_career")
    assert early_career_sec["selected_candidate_facts"][0]["metric_values"] == ["$15M transformation program"]
    assert early_career_sec["graph_claim_bindings"][0]["metric_value"] == "$15M transformation program"


def test_emit_skipped_full_resume_llm_coherence_review_writes_fail_closed_stubs(tmp_path: Path) -> None:
    from apps_rg.runtime.assembly.final_resume_x2 import gate_x2_full_resume_llm_coherence_aggregation
    from apps_rg.runtime.assembly.full_resume_llm_coherence import (
        emit_skipped_full_resume_llm_coherence_review,
    )

    out_dir = tmp_path / "asm"
    final_resume = {"final_resume_hash": "hash123", "sections": []}
    review = emit_skipped_full_resume_llm_coherence_review(
        final_resume=final_resume,
        final_resume_path=out_dir / "final_resume.json",
        output_dir=out_dir,
        skip_reason="upstream_lanes_not_x3_allow",
        non_allow_lanes=["headline", "ibm_narrative"],
        review_lanes=["headline"],
    )
    assert review["skipped"] is True
    assert review["full_resume_coherence_pass"] is False
    assert review["decisive_reason"] == "skipped_upstream_lanes_not_x3_allow"
    assert review["non_allow_lanes"] == ["headline", "ibm_narrative"]
    x1d = json.loads((out_dir / "x1d_full_resume_judge_outputs.json").read_text(encoding="utf-8"))
    assert x1d["policy_valid"] is True
    assert x1d["judges"] == []
    assert x1d["aggregation"]["full_resume_coherence_pass"] is False
    gate = gate_x2_full_resume_llm_coherence_aggregation(review, required=True)
    assert gate.pass_ is False
    assert gate.failure_reason == "skipped_upstream_lanes_not_x3_allow"
    assert gate.observed_value["skipped"] is True
    assert gate.observed_value["non_allow_lanes"] == ["headline", "ibm_narrative"]


def test_wave27_full_resume_evidence_packet_hydrates_allowed_graph_metrics_and_prevents_catch22() -> None:
    from apps_rg.runtime.assembly.coherence_prompt_compact import compact_evidence_packet_for_prompt
    from apps_rg.runtime.assembly.full_resume_llm_coherence import _build_prompt

    final = {
        "final_resume_hash": "wave27hash",
        "sections": [
            {
                "section_id": "executive_summary",
                "section_kind": "generated_lane",
                "l2_output_snapshot": {
                    "claim_ledger": [
                        {
                            "claim_text": (
                                "Established financial-services AI governance and model-risk controls that "
                                "cut regulatory findings by 35% and accelerated compliance submissions by 40%."
                            ),
                            "source_fact_ids": [
                                "reb_unify_regulated_enterprise_ai_governance",
                                "metric_unify_banking_regulatory_findings_reduction_35pct",
                                "metric_unify_compliance_submission_acceleration_40pct",
                            ],
                        }
                    ],
                    "selected_fact_plan": {
                        "facts": [
                            {
                                "fact_id": "reb_unify_regulated_enterprise_ai_governance",
                                "claim_text": "Established regulated financial-services AI governance, model-risk controls, and automated compliance verification workflows",
                                "metric_outcome_ids": [],
                                "selected_metric_ids": [],
                                "metric_values": [],
                                "allowed_graph_evidence_ids": [
                                    "reb_unify_regulated_enterprise_ai_governance",
                                    "metric_unify_banking_regulatory_findings_reduction_35pct",
                                    "metric_unify_compliance_submission_acceleration_40pct",
                                ],
                                "graph_skill_node_ids": ["skill_llm_judge_packet_design"],
                            }
                        ]
                    },
                    "graph_claim_bindings": [
                        {
                            "visible_claim_text": "Established financial-services AI governance and model-risk controls that cut regulatory findings by 35% and accelerated compliance submissions by 40%.",
                            "fact_ids": ["fact_governance_002"],
                            "skill_ids": ["skill_llm_judge_packet_design"],
                            "binding_status": "PASS",
                        }
                    ],
                },
            }
        ],
    }

    packet = build_full_resume_evidence_packet(final)
    exec_sec = next(s for s in packet["sections"] if s["section_id"] == "executive_summary")
    fact = exec_sec["selected_candidate_facts"][0]
    assert "metric_unify_banking_regulatory_findings_reduction_35pct" in fact["metric_outcome_ids"]
    assert "metric_unify_compliance_submission_acceleration_40pct" in fact["metric_outcome_ids"]
    joined_vals = " ".join(fact["metric_values"])
    assert "35%" in joined_vals
    assert "40%" in joined_vals
    assert len(exec_sec.get("verified_claim_metrics") or []) == 2

    compact = compact_evidence_packet_for_prompt(packet)
    compact_exec = next(s for s in compact["sections"] if s["section_id"] == "executive_summary")
    assert len(compact_exec.get("verified_claim_metrics") or []) == 2
    assert len(compact_exec.get("verified_claim_ledger") or []) == 1

    prompt = _build_prompt(
        full_resume_text="EXECUTIVE SUMMARY\nEstablished financial-services AI governance...",
        target_company="New York Life Insurance Company",
        target_role="VP, Head of Artificial Intelligence",
        jd_context="Insurance AI leadership",
        evidence_packet=packet,
    )
    assert "35%" in prompt
    assert "40%" in prompt
    assert "zero_cross_section_metric_echo" in prompt
    assert "HALLUCINATED_FACT" in prompt

