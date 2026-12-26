"""Unmocked tests proving live Outreach QRELS calibration shifts PromptCompiler lead-fact selection.

Verifies:
1. Default-profile Outreach draft composition ranks the candidate's own career records with
   ``augmented_skills_graph.sqlite``, read via ``QuadHybridCandidateRetriever(surface="outreach_engine")``.
2. Shifting ``outreach_calibration_bundle.v2.json`` weights (BM25-heavy vs Dense/ColBERT-heavy)
   changes the selected lead ``CandidateFact`` in ``PromptCompiler.render_draft_message`` AND
   keeps downstream ``ExecutiveOutreachJudgePanel.evaluate_authoritative`` validation green while
   leaving ``resume_graph_engine`` weights completely isolated.
3. Custom explicit ``CandidateProfile(verified_facts=[...])`` fixtures stay deterministic and
   unaffected by live QRELS bundles.
4. Tampered ``outreach_calibration_bundle.v2.json`` HMAC/sha256 raises ``ValueError`` fail-closed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_lic.domain.models import (
    AudiencePersona,
    CandidateFact,
    CandidateProfile,
    CandidateProfileLoader,
    ChannelType,
    OutreachMessageDraft,
    TargetOpportunity,
)
from apps_lic.judges.evaluator import ExecutiveOutreachJudgePanel
from apps_lic.pipeline.compiler_pkg.draft_composer import PromptCompiler
from apps_lic.runtime.c0.sequence_allocation import (
    retrieve_calibrated_lead_fact_for_opportunity,
)
from apps_rg.runtime.graph_skill_hybrid_retrieval import resolve_calibrated_hybrid_weights
from infrastructure.candidate_evidence.qrels_runtime_loader import (
    SEALED_CALIBRATION_BUNDLE_SCHEMA,
    active_qrels_bundle_override,
    seal_qrels_calibration_bundle_v2,
)
from infrastructure.config.env_loader import get_outreach_candidate_graph_db_path


def _write_outreach_bundle(path: Path, weights: dict[str, float], *, rrf_k: int = 20) -> Path:
    payload = {
        "schema": SEALED_CALIBRATION_BUNDLE_SCHEMA,
        "project_id": "agents-outreach",
        "corpus_digest": "c" * 64,
        "rrf_k": rrf_k,
        "global_weights": weights,
        "surface_weights": {"outreach_engine": weights},
        "route_weights": {},
        "tau_abstain": 0.0,
    }
    sealed = seal_qrels_calibration_bundle_v2(payload)
    path.write_text(json.dumps(sealed, indent=2) + "\n", encoding="utf-8")
    return path


def test_outreach_qrels_bundle_override_shifts_rendered_lead_fact_and_stays_surface_isolated(
    tmp_path: Path,
) -> None:
    db_path = get_outreach_candidate_graph_db_path()
    if not db_path.is_file():
        import pytest
        pytest.skip(f"Gitignored live candidate graph SQLite absent in hermetic CI: {db_path}")

    bm25_bundle = _write_outreach_bundle(
        tmp_path / "outreach_bm25_heavy.v2.json",
        {"dense": 0.02, "sparse": 0.03, "bm25": 0.93, "colbert": 0.02},
    )
    neural_bundle = _write_outreach_bundle(
        tmp_path / "outreach_neural_heavy.v2.json",
        {"dense": 0.48, "sparse": 0.02, "bm25": 0.02, "colbert": 0.48},
    )

    # This opportunity was picked because the two weightings choose different leads for it; many others keep the
    # same lead under both. Pick a new one if the profile's career_record_ids or the records' wording change.
    opp = TargetOpportunity(
        opportunity_id="opp_qrels_shift_01",
        company_name="Hyperscale Partner Co",
        role_title="Chief Actuary",
        industry="Insurance",
        recipient_name="Marcus Vance",
        recipient_title="VP Alliances",
        strategic_priorities=["variable annuity hedging", "capital stress testing"],
    )
    compiler = PromptCompiler()
    judge = ExecutiveOutreachJudgePanel()

    resume_before = resolve_calibrated_hybrid_weights(
        "Anthropic Claude enablement partner co-sell", surface="resume_graph_engine"
    )

    with active_qrels_bundle_override(bm25_bundle, surface="outreach_engine"):
        cand_bm25 = CandidateProfileLoader.load_default()
        subj_bm25, body_bm25, facts_bm25 = compiler.render_draft_message(
            cand_bm25, opp, ChannelType.EMAIL, audience_persona=AudiencePersona.EXECUTIVE_CONTACT
        )
        verdict_bm25 = judge.evaluate_authoritative(
            OutreachMessageDraft(
                draft_id="d_bm25",
                channel=ChannelType.EMAIL,
                subject=subj_bm25,
                body=body_bm25,
                audience_persona=AudiencePersona.EXECUTIVE_CONTACT,
                grounded_facts_used=facts_bm25,
            ),
            cand_bm25,
            opp,
        )
        resume_during_override = resolve_calibrated_hybrid_weights(
            "Anthropic Claude enablement partner co-sell", surface="resume_graph_engine"
        )

    with active_qrels_bundle_override(neural_bundle, surface="outreach_engine"):
        cand_neural = CandidateProfileLoader.load_default()
        subj_neural, body_neural, facts_neural = compiler.render_draft_message(
            cand_neural, opp, ChannelType.EMAIL, audience_persona=AudiencePersona.EXECUTIVE_CONTACT
        )
        verdict_neural = judge.evaluate_authoritative(
            OutreachMessageDraft(
                draft_id="d_neural",
                channel=ChannelType.EMAIL,
                subject=subj_neural,
                body=body_neural,
                audience_persona=AudiencePersona.EXECUTIVE_CONTACT,
                grounded_facts_used=facts_neural,
            ),
            cand_neural,
            opp,
        )

    assert len(facts_bm25) == 1
    assert len(facts_neural) == 1
    assert facts_bm25 != facts_neural
    assert body_bm25 != body_neural
    # The graph only ranks: both leads are the profile's career records, and no graph fact joins the verified facts.
    own_facts = CandidateProfileLoader.load_default().verified_facts
    assert {facts_bm25[0], facts_neural[0]} <= {f.fact_id for f in own_facts}
    assert cand_bm25.verified_facts == cand_neural.verified_facts == own_facts
    assert resume_before == resume_during_override
    assert verdict_bm25.hard_gate_passed, f"Unexpected BM25 verdict failure: {verdict_bm25.violations}"
    assert verdict_neural.hard_gate_passed, f"Unexpected Neural verdict failure: {verdict_neural.violations}"


def test_custom_verified_facts_remain_deterministic_and_unaffected(tmp_path: Path) -> None:
    neural_bundle = _write_outreach_bundle(
        tmp_path / "outreach_neural_heavy.v2.json",
        {"dense": 0.48, "sparse": 0.02, "bm25": 0.02, "colbert": 0.48},
    )
    custom_candidate = CandidateProfile(
        candidate_id="cand_custom_hermetic",
        full_name="Jordan Reed",
        target_title="VP Engineering",
        executive_summary="Engineering leader scaling resilient cloud platforms.",
        verified_facts=[
            CandidateFact(
                fact_id="fact_custom_01",
                category="governance",
                statement="delivered cloud cost optimization reducing spend by 42%",
                metric="42%",
                source_reference="custom_unit_dossier",
            ),
        ],
    )
    opp = TargetOpportunity(
        opportunity_id="opp_custom_01",
        company_name="Hyperscale Partner Co",
        role_title="SVP Cloud AI Enablement",
        industry="Enterprise AI",
        recipient_name="Marcus Vance",
        recipient_title="VP Alliances",
        strategic_priorities=["cloud cost optimization", "partner co-sell revenue growth"],
    )
    compiler = PromptCompiler()
    with active_qrels_bundle_override(neural_bundle, surface="outreach_engine"):
        selected = retrieve_calibrated_lead_fact_for_opportunity(custom_candidate, opp)
        _, body, fact_ids = compiler.render_draft_message(
            custom_candidate, opp, ChannelType.EMAIL, audience_persona=AudiencePersona.EXECUTIVE_CONTACT
        )

    assert selected is None
    assert fact_ids == ["fact_custom_01"]
    assert "42%" in body


def test_tampered_outreach_calibration_bundle_fails_closed(tmp_path: Path) -> None:
    tampered_path = _write_outreach_bundle(
        tmp_path / "tampered_outreach.v2.json",
        {"dense": 0.25, "sparse": 0.25, "bm25": 0.25, "colbert": 0.25},
    )
    data = json.loads(tampered_path.read_text(encoding="utf-8"))
    data["surface_weights"]["outreach_engine"]["colbert"] = 0.99
    tampered_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    cand = CandidateProfileLoader.load_default()
    opp = TargetOpportunity(
        opportunity_id="opp_tamper_01",
        company_name="Apex Co",
        role_title="CTO",
        industry="Software",
        recipient_name="Alex Kim",
        recipient_title="VP",
        strategic_priorities=["enterprise AI architecture"],
    )
    compiler = PromptCompiler()
    with active_qrels_bundle_override(tampered_path, surface="outreach_engine"):
        with pytest.raises(ValueError):
            compiler.render_draft_message(cand, opp, ChannelType.EMAIL)
