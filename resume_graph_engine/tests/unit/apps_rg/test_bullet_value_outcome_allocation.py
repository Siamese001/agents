"""Regression tests for C0 bullet value-outcome allocation, IBM metric wiring, and X2 outcome floor."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.runtime.c0.allocation.bullet_result_preference import row_states_result
from apps_rg.runtime.c0.allocation.orchestration import build_whole_resume_graph_allocation
from apps_rg.runtime.c0.c0_fact_anchor import approved_claim_states_figures
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    is_quantified_metric_outcome_text,
    planned_ibm_held_figures,
)
from apps_rg.runtime.quality.rare_term_lexicon import RareTermLexicon
from apps_rg.runtime.sections.ibm_bullets.metric_repairs import _scrub_foreign_ibm_metric_tokens
from apps_rg.runtime.sections.ibm_role_episode_evidence import format_ibm_role_episode_evidence_pack
from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
    check_experience_bullet_evidence_density,
)

RG_ROOT = Path(__file__).resolve().parents[3]


def test_is_quantified_metric_outcome_text_separates_outcomes_from_surfaces() -> None:
    quantified_samples = [
        "$22M IP-led revenue",
        "35% reduction in regulatory findings across banking AI rollouts",
        "AI systems lifecycle compressed from six months to three weeks",
        "250K+ daily unstructured regulatory and trade-surveillance signals triaged into review queues",
        "100% immutable CloudTrail, AWS Config, and VPC Flow Log audit coverage",
        "9 core insurance workloads and 11 legacy Oracle/SQL Server databases (14TB) replatformed",
        "14 repeatable Terraform and OpenShift DevSecOps deployment blueprints",
        "engineering team scaled from 8 to 28",
    ]
    for sample in quantified_samples:
        assert is_quantified_metric_outcome_text(sample), f"Expected quantified: {sample!r}"

    non_quantified_samples = [
        "",
        "runtime gate verdict contract surface for continue, repair, rollback, and stop decisions",
        "cloud data/runtime integration patterns across Databricks, vector services, and API gateways",
        "audit-grade runtime observability coverage for regulated AI workflows",
        "L0 route-policy dispatch surface for deterministic agent workflow selection",
        "SOC 2 Type II compliance alignment",
    ]
    for sample in non_quantified_samples:
        assert not is_quantified_metric_outcome_text(sample), f"Expected non-quantified: {sample!r}"


def _statable_figures_by_root() -> dict[str, list[frozenset[str]]]:
    """The figures of each role episode's approved, numbered results, read from the career source."""
    lexicon = RareTermLexicon.from_default_fact_inventory()
    out: dict[str, list[frozenset[str]]] = {}
    for lane in ("ibm", "slalom", "unify"):
        source = json.loads(
            (RG_ROOT / f"src/apps_rg/fact_inventory/{lane}_role_episode_bundles.json").read_text(encoding="utf-8")
        )
        nodes = source["metric_outcome_nodes"]
        for bundle in source["bundles"]:
            figures = out.setdefault(bundle["role_episode_bundle_id"], [])
            for metric_id in bundle.get("linked_metric_outcome_ids") or ():
                node = nodes.get(metric_id) or {}
                text = str(node.get("metric") or "")
                if node.get("approved") is True and is_quantified_metric_outcome_text(text):
                    figures.append(frozenset(lexicon.extract_metric_fingerprint(text)))
    return out


def assert_unify_shares_only_what_it_must(plan: dict) -> None:
    """A Unify bullet tells work the summary tells only where its slot leaves no other work, and with its own figure.

    The last two slots take only work with an exact number. The summary tells two of the three such pieces of
    work of most postings, so one of the two slots has to share.
    """
    unify = [r for r in plan["assignments"] if r["section_id"] == "unify_bullets"]
    summary = [r for r in plan["assignments"] if r["section_id"] == "executive_summary"]
    told, picked = ({str(r["root_id"]) for r in rows} for rows in (summary, unify))
    shared = [r for r in unify if r["root_id"] in told]
    assert len(shared) <= 1
    assert not {r["metric_outcome_id"] for r in shared} & {r["metric_outcome_id"] for r in summary}
    for row in shared:
        assert row["metric_required"] is True and row["metric_value"], row["claim_unit_id"]
    # Co-sell work is off the mandate of these postings (COSELL_OFF_MANDATE_PROFILES).
    with_a_number = {
        "reb_unify_platform_commercialization_leadership", "reb_unify_regulated_enterprise_ai_governance",
        "reb_unify_enterprise_adoption_revenue",
    }  # fmt: skip
    assert not shared or with_a_number <= told | picked


@pytest.mark.parametrize(
    ("role", "posting"),
    [
        ("Chief AI Officer", "Global bank Chief AI Officer owning SR 11-7 model risk management, enterprise AI governance and multi-agent control planes."),
        ("SVP Engineering", "SVP Engineering to lead a 200 person engineering organization, own the platform roadmap, hire and grow engineering leaders."),
    ],
)
def test_a_unify_bullet_shares_work_with_the_summary_only_where_no_other_is_left(role: str, posting: str) -> None:
    plan = build_whole_resume_graph_allocation(repo_root=RG_ROOT, target_role=role, jd_text=posting)["allocation_plan"]
    assert_unify_shares_only_what_it_must(plan)


def assert_ibm_tells_its_uptime_once(plan: dict) -> None:
    """IBM's 99.9% uptime is told by one IBM claim, in the summary or a bullet, and by no other employer."""
    told = [r for r in plan["assignments"] if not str(r["section_id"]).endswith("_narrative")]
    uptime = [r for r in told if "99.9%" in str(r.get("metric_text") or "")]
    assert [str(r["employer_lane"]) for r in uptime] == ["ibm"]
    assert uptime[0]["section_id"] in {"ibm_bullets", "executive_summary"}
    assert row_states_result(uptime[0])


@pytest.mark.parametrize("semantic", [False, True], ids=["semantic_match_off", "semantic_match_on"])
@pytest.mark.parametrize(
    "posting",
    ["truist_head_forward_deployed_engineering_jd", "truist_head_agentic_ai_engineering_jd", "aig_vp_global_head_agentic_ai_jd"],
)
def test_the_summary_states_the_unify_revenue_and_a_twenty_percent_result_is_told_once(
    monkeypatch: pytest.MonkeyPatch, posting: str, semantic: bool
) -> None:
    """Operator decision of 12/22/2026: the summary's leadership claim is the team that grew from 8 to 28, with $22M.

    Its other figure, a 20% margin, is stated only where no other work loses its own figure by it.
    """
    if semantic and not (RG_ROOT / "artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite").is_file():
        pytest.skip(reason="the generated skills graph the semantic match reads is not in this checkout")
    for name in ("APPS_RG_EMBEDDING_ENABLED", "EMBEDDING_ENABLED"):
        monkeypatch.setenv(name, "1" if semantic else "0")
    monkeypatch.delenv("CHROMA_PERSIST_DIR", raising=False)  # set by another test, it refuses a run without the match
    jd = (RG_ROOT / f"src/apps_rg/config/targeting/{posting}.txt").read_text(encoding="utf-8")
    plan = build_whole_resume_graph_allocation(repo_root=RG_ROOT, target_role=posting, jd_text=jd)["allocation_plan"]
    told = [r for r in plan["assignments"] if not str(r["section_id"]).endswith("_narrative")]
    (revenue,) = [r for r in told if "$22M" in str(r.get("metric_text") or "")]
    assert (revenue["section_id"], revenue["root_id"]) == ("executive_summary", "reb_unify_platform_commercialization_leadership")
    team = [r["section_id"] for r in plan["assignments"] if r["root_id"] == "reb_slalom_engineering_practice_leadership"]
    assert "slalom_narrative" in team and "executive_summary" not in team
    assert len([r for r in told if "num:20%" in (r.get("metric_fingerprint_tokens") or ())]) == 1
    assert_ibm_tells_its_uptime_once(plan)


@pytest.mark.parametrize("semantic", [False, True], ids=["semantic_match_off", "semantic_match_on"])
@pytest.mark.parametrize(
    ("posting", "role"),
    [("aig_carrier_agentic_jd", "VP Global Head of Agentic AI"), ("lincoln_insurer_it_ai_jd", "Chief AI Officer")],
)
def test_an_open_summary_claim_never_takes_a_figure_its_writer_is_not_shown(
    monkeypatch: pytest.MonkeyPatch, posting: str, role: str, semantic: bool
) -> None:
    """A figure no approved claim states is masked for the summary's writer, so in the summary it is lost."""
    if semantic and not (RG_ROOT / "artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite").is_file():
        pytest.skip(reason="the generated skills graph the semantic match reads is not in this checkout")
    for name in ("APPS_RG_EMBEDDING_ENABLED", "EMBEDDING_ENABLED"):
        monkeypatch.setenv(name, "1" if semantic else "0")
    monkeypatch.delenv("CHROMA_PERSIST_DIR", raising=False)  # set by another test, it refuses a run without the match
    jd = (RG_ROOT / f"docs/fixtures/senior_roles/{posting}.txt").read_text(encoding="utf-8")
    plan = build_whole_resume_graph_allocation(repo_root=RG_ROOT, target_role=role, jd_text=jd)["allocation_plan"]
    summary = [r for r in plan["assignments"] if r["section_id"] == "executive_summary"]
    for row in summary:
        assert approved_claim_states_figures(row["root_id"], str(row["metric_text"] or "")), row["claim_unit_id"]
    assert any("$22M" in str(r["metric_text"]) for r in summary)


def test_truist_fde_c0_allocation_states_every_approved_figure_its_bullets_can() -> None:
    """A bullet has no number only when its work has no approved one left to state.

    Several IBM figures are held by the operator and each figure is stated once in the resume, so
    a fixed count per employer would ask for figures the career source does not approve.
    """
    jd_path = RG_ROOT / "src/apps_rg/config/targeting/truist_head_forward_deployed_engineering_jd.txt"
    br_path = RG_ROOT / "src/apps_rg/config/targeting/truist_head_forward_deployed_engineering_briefing.md"
    bundle = build_whole_resume_graph_allocation(
        repo_root=RG_ROOT,
        target_role="Head of Forward Deployed Engineering",
        jd_text=jd_path.read_text(encoding="utf-8"),
        briefing_text=br_path.read_text(encoding="utf-8"),
    )
    plan = bundle["allocation_plan"]
    by_section: dict[str, list[dict]] = {}
    for row in plan["assignments"]:
        by_section.setdefault(str(row["section_id"]), []).append(row)
    exec_roots = {str(r["root_id"]) for r in by_section["executive_summary"]}

    def _numbered(row: dict) -> bool:
        return is_quantified_metric_outcome_text(str(row.get("metric_text") or ""))

    for section, slots in {"ibm_bullets": 5, "insurtech_bullets": 2, "slalom_bullets": 4, "unify_bullets": 6}.items():
        rows = by_section[section]
        assert len(rows) == slots, section
        roots = {str(r["root_id"]) for r in rows}
        assert len(roots) == slots, f"{section}: each bullet tells different work"
        if section != "unify_bullets":
            assert roots.isdisjoint(exec_roots), section
        for row in rows:
            assert not planned_ibm_held_figures(section, str(row.get("metric_text") or "")), row["claim_unit_id"]

    assert_unify_shares_only_what_it_must(plan)
    assert all(_numbered(r) for r in by_section["insurtech_bullets"])

    bullets = [r for section in ("ibm_bullets", "slalom_bullets", "unify_bullets") for r in by_section[section]]
    visible = [r for section, rows in by_section.items() if not section.endswith("_narrative") for r in rows]
    stated = {token for r in visible for token in r.get("metric_fingerprint_tokens") or ()}
    statable = _statable_figures_by_root()
    for row in bullets:
        if not _numbered(row):
            unstated = [f for f in statable[str(row["root_id"])] if not f & stated]
            assert not unstated, f"{row['claim_unit_id']} leaves an approved figure unstated: {unstated}"

    assert_ibm_tells_its_uptime_once(plan)
    # The 20% drop in false positives is stated by a fact that names other jobs, never IBM, so it is
    # held and IBM tells three figures. The $1B consolidation is Ernst & Young's alone.
    ibm_figures = " ".join(str(r.get("metric_text") or "") for r in by_section["ibm_bullets"])
    assert "false positives" not in ibm_figures and "$1B" not in ibm_figures
    # Operator decision of 12/22/2026: the summary's leadership claim states the $22M, once in the whole resume.
    assert [str(r["section_id"]) for r in visible if "$22M" in str(r.get("metric_text") or "")] == ["executive_summary"]
    # Exactly what the approved IBM facts allow. A change to those facts updates this number: a lower bound would hide a lost figure.
    assert sum(_numbered(r) for r in by_section["ibm_bullets"]) == 3

    # Every bullet's work states a result, except these slots, each with the plan's recorded reason.
    receipt = plan["bullet_result_preference"]
    assert receipt["slots_without_a_stated_result"] == sorted(
        str(r["claim_unit_id"]) for r in plan["assignments"] if r["section_id"].endswith("_bullets") and not row_states_result(r)
    )
    resultless = [str(r["claim_unit_id"]) for r in bullets if not row_states_result(r)]
    why = {s["slot_id"]: (s["decision"], [r["reason"] for r in s["refused"]]) for s in receipt["slots"]}
    assert {slot_id: why[slot_id] for slot_id in resultless} == {
        "ibm_bullets:bul_ibm_002": ("resultless_work_kept", ["no_solution"]),
        # Its sales work could only tell the $10M a sibling bullet states again, so it gave way to work that repeats none.
        "ibm_bullets:bul_ibm_004": ("slot_takes_work_that_repeats_no_sibling_result", ["no_solution"]),
        "slalom_bullets:bul_slalom_004": ("no_candidate_states_a_result", []),
        "unify_bullets:bul_unify_003": ("no_candidate_states_a_result", []),
    }

    # The banking regulatory result is told once: in the summary or in a Unify bullet.
    unify_roots = {str(r["root_id"]) for r in by_section["unify_bullets"]}
    assert "reb_unify_regulated_enterprise_ai_governance" in unify_roots | exec_roots


def test_ibm_evidence_pack_surfaces_plural_allocated_metric_outcome_ids() -> None:
    payload = {
        "allowed_fact_ids": ["bul_ibm_001"],
        "selected_fact_plan": {
            "facts": [
                {
                    "fact_id": "bul_ibm_001",
                    "role_episode_bundle_id": "reb_ibm_devsecops_release_resilience",
                    "claim_text": "Engineered DevSecOps release resilience frameworks for regulated banking workloads",
                    "metric_outcome_ids": ["metric_ibm_deployment_blueprint_repeatability"],
                    "metric_raw": "14 repeatable Terraform and OpenShift DevSecOps deployment blueprints",
                    "has_metric": True,
                }
            ]
        },
    }
    pack = format_ibm_role_episode_evidence_pack(payload, section_id="ibm_bullets")
    assert "(none - all active slots are qualitative" not in pack
    assert "metric_ibm_deployment_blueprint_repeatability" in pack
    assert "MANDATORY: state this quantified metric proof in bullet_text within the single sentence, with its exact figure" in pack


def test_scrub_foreign_ibm_metric_tokens_preserves_own_allocated_metric() -> None:
    text = (
        "Architected 9 BCBS 239-compliant cloud reference architectures across 14 banking pursuits "
        "sustaining 99.9% uptime and cutting costs by 30%."
    )
    cleaned = _scrub_foreign_ibm_metric_tokens(
        text,
        "bul_ibm_005",
        own_metric="9 BCBS 239 and OCC-compliant cloud reference architectures reused across 14 banking pursuits at 99.9% uptime",
    )
    assert "99.9%" in cleaned
    assert "30%" not in cleaned


def test_evidence_density_rejects_feature_only_unify_bullets_and_accepts_outcomes() -> None:
    feature_only_bullets = [
        (
            "bul_unify_001",
            "Delivered deterministic enterprise AI orchestration by authoring control-plane "
            "architecture with runtime gate verdict contracts for continue, repair, rollback, and stop decisions.",
        ),
        (
            "bul_unify_004",
            "Standardized cloud data/runtime integration patterns across AWS, Databricks Lakehouse, "
            "vector services, and API gateways to power distributed enterprise AI execution.",
        ),
    ]
    for bid, text in feature_only_bullets:
        res = check_experience_bullet_evidence_density(bid, text)
        assert not res.passed, f"Expected feature-only bullet to fail outcome floor: {bid}"
        assert "business_or_delivery_outcome" in (res.failure_reason or "")

    outcome_bullets = [
        (
            "bul_unify_003",
            "Eliminated silent runtime regressions and established audit-grade runtime observability "
            "coverage for regulated AI workflows to protect production reliability through governed "
            "context engineering and automated rollback controls.",
        ),
        (
            "bul_unify_004",
            "Enabled resilient, high-availability enterprise AI execution for regulated data estates "
            "via cloud data/runtime integration patterns across Databricks, vector services, and API gateways.",
        ),
        (
            "bul_unify_004",
            "Delivered resilient, high-availability enterprise AI execution across regulated data "
            "estates using cloud data/runtime integration patterns across Databricks and API gateways.",
        ),
        (
            "bul_ibm_003",
            "Led technical discovery and solution mapping for enterprise financial-services pursuits, "
            "delivering 45+ technical discovery-to-architecture handoff packages directed across a "
            "20-member global team across 8 enterprise banking programs.",
        ),
    ]
    for bid, text in outcome_bullets:
        res_ok = check_experience_bullet_evidence_density(bid, text)
        assert res_ok.passed, f"{bid}: {res_ok.failure_reason}"


def _figure_case(options: dict[str, list[tuple[str, str, str | tuple[str, ...], float]]]) -> dict[str, str]:
    """Solve one bullet per employer from (root, metric text, figure token, alignment) options."""
    from apps_rg.runtime.c0.allocation.solver import allocate_candidate_sets

    slots, candidates = [], {}
    for lane, rows in options.items():
        slot_id = f"{lane}_bullets:bul_{lane}_001"
        slots.append({"slot_id": slot_id, "section_id": f"{lane}_bullets", "employer_lane": lane, "metric_required": False})
        candidates[slot_id] = [
            {
                "candidate_id": f"cand:{slot_id}:{i}", "section_id": f"{lane}_bullets", "claim_unit_id": slot_id,
                "skill_id": f"skill_{lane}_{i}", "skill_label": f"{lane} {i}", "fact_id": f"fact_{lane}_{i}",
                "metric_outcome_id": f"metric_{lane}_{i}", "metric_text": text, "normalized_metric_signature": text.lower(),
                "metric_fingerprint_tokens": [token] if isinstance(token, str) and token else list(token), "root_id": root, "authority_pass": True,
                "proof_strength_raw": 1.0, "target_alignment_score": align, "path_confidence_raw": 1.0,
                "source_independence_score": 1.0, "employer_lane": lane, "source_family": lane,
                "graph_path_ids": [f"root:{root}"], "edge_ids": [f"edge:{root}:{i}"], "citation_refs": [f"fact_{lane}_{i}"],
            }
            for i, (root, text, token, align) in enumerate(rows)
        ]
    plan = allocate_candidate_sets(
        candidate_sets=candidates, slot_specs=slots, graph_digest="g" * 64, policy_digest="p" * 64,
        max_fact_reuse=3, max_source_family_share=1.0,
    )
    return {str(row["section_id"]): str(row["metric_text"]) for row in plan["assignments"]}


def test_a_figure_is_not_left_to_work_that_is_not_picked() -> None:
    told = _figure_case({
        "unify": [("u", "20% gross margin expansion", "num:20%", 3.0), ("u", "governed delivery surface", "", 2.0)],
        "ibm": [("i_best", "$1B portfolio consolidated", "num:$1b", 5.0), ("i_other", "reduced false positives by 20%", "num:20%", 1.0)],
    })
    assert told == {"unify_bullets": "20% gross margin expansion", "ibm_bullets": "$1B portfolio consolidated"}


def test_a_bullet_takes_back_one_of_two_figures_when_nobody_states_it() -> None:
    both = [
        ("a", "cut time by 65% and errors by 40%", ("num:65%", "num:40%"), 3.0),
        ("a", "cut errors by 40%", "num:40%", 2.0),
    ]
    other = [("b_best", "$1B portfolio consolidated", "num:$1b", 5.0), ("b_other", "raised coverage by 65%", "num:65%", 1.0)]
    for first, second in (("ibm", "unify"), ("unify", "ibm"), ("insurtech", "slalom"), ("slalom", "insurtech")):
        told = _figure_case({first: both, second: other})
        assert told[f"{first}_bullets"] == "cut time by 65% and errors by 40%", (first, second)


def test_unpicked_work_elsewhere_does_not_change_a_bullet_that_won_on_fit() -> None:
    told = _figure_case({
        "unify": [("u", "governed delivery surface", "", 5.0), ("u", "20% gross margin expansion", "num:20%", 1.0)],
        "ibm": [("i_best", "$1B portfolio consolidated", "num:$1b", 5.0), ("i_other", "reduced false positives by 20%", "num:20%", 1.0)],
    })
    assert told["unify_bullets"] == "governed delivery surface"


def test_a_figure_is_left_to_work_that_has_no_other() -> None:
    told = _figure_case({
        "unify": [("u", "20% gross margin expansion", "num:20%", 3.0), ("u", "governed delivery surface", "", 2.0)],
        "ibm": [("i_only", "reduced false positives by 20%", "num:20%", 1.0)],
    })
    assert told["ibm_bullets"] == "reduced false positives by 20%"


def test_work_with_an_unfigured_result_does_not_claim_another_employers_figure() -> None:
    told = _figure_case({
        "insurtech": [("a", "cut reporting time by 65%", "num:65%", 3.0), ("a", "cut reporting errors by 40%", "num:40%", 2.0)],
        "slalom": [("b", "governed delivery surface", "", 3.0), ("b", "raised coverage by 65%", "num:65%", 2.0)],
    })
    assert "65%" in " ".join(told.values())
