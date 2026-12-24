"""A career passage names the job its proof came from, and shows only that job's proof and results."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from apps_rg.fact_inventory.semantic_units import (
    _Proof,
    _shown_proof,
    render_semantic_unit_text_v2,
)
from apps_rg.fact_inventory.skills_graph.topology_normalization import (
    EMPLOYMENT_DATES_AND_TITLES,
    FACT_TO_EMPLOYMENT_MAP,
    FACTS_NAMING_NO_JOB,
    fact_employments,
    normalize_employment_id,
    skill_filing_job,
)

ROOT = Path(__file__).resolve().parents[4]
INVENTORY = ROOT / "src/apps_rg/fact_inventory"
LEDGER = ROOT / "artifacts/apps_rg/fact_inventory/master_candidate_skills_fact_ledger_20260518T1100Z.json"
GRAPH = ROOT / "artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
BASE_RESUME = ROOT / "src/apps_rg/resume/base/amit_ayer_base_resume_v1.json"

EARLY = "employment_exp_early_career_001"
IBM = "employment_exp_ibm_001"
UNIFY = "employment_exp_unify_001"
SLALOM = "employment_exp_slalom_001"

# The ledger's own names for each job. "Multiple" and "Credentials" name none.
_LEDGER_COMPANY_JOBS = {
    "Ernst & Young": EARLY,
    "Early Career": EARLY,
    "Early Career - Actuarial": EARLY,
    "IBM": IBM,
    "Unify Consulting": UNIFY,
    "Slalom": SLALOM,
    "InsurTech Cloud Solutions": "employment_exp_insurtech_001",
}


def _facts() -> dict[str, dict]:
    rows = json.loads(LEDGER.read_text(encoding="utf-8"))["candidate_facts"]
    return {row["candidate_fact_id"]: row for row in rows}


def _company_jobs(company: str) -> set[str]:
    return {job for name in company.split(" / ") if (job := _LEDGER_COMPANY_JOBS.get(name.strip()))}


def _field(text: str, name: str) -> str:
    match = re.search(rf"\[{name}\] (.*?)(?= \| \[[A-Z][a-z]+\] |$)", text)
    return match.group(1) if match else ""


@pytest.fixture(scope="module")
def graph() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(f"file:{GRAPH.as_posix()}?mode=ro", uri=True)
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def passages(graph: sqlite3.Connection) -> dict[str, str]:
    return dict(graph.execute("SELECT root_node_id, text FROM semantic_unit"))


# --- where each fact belongs ---------------------------------------------------------------------------------------


def test_the_graph_files_every_fact_under_the_jobs_its_ledger_record_names() -> None:
    facts = _facts()
    wrong = {
        fid: (row["company"], fact_employments(fid))
        for fid, row in facts.items()
        if fid in FACT_TO_EMPLOYMENT_MAP and set(fact_employments(fid)) != _company_jobs(row.get("company") or "")
    }
    assert wrong == {}
    assert {fid for fid in facts if fid in FACT_TO_EMPLOYMENT_MAP and not fact_employments(fid)} == FACTS_NAMING_NO_JOB


@pytest.mark.parametrize(
    ("proof_jobs", "episodes", "expected"),
    (
        # The first proof states the claim, so it decides, even when another job has more proofs.
        ([(UNIFY,), (SLALOM,), (SLALOM,)], {SLALOM}, UNIFY),
        ([(EARLY,), (SLALOM,), (SLALOM,)], {SLALOM}, EARLY),
        # A proof shared by several jobs goes to the one whose role episode uses the skill.
        ([(EARLY, IBM)], {IBM}, IBM),
        ([(EARLY, IBM)], set(), EARLY),
        # When the first proof names no job, a later one decides only if that job's episode uses the skill.
        ([(), (IBM,)], {IBM}, IBM),
        ([(), (EARLY, IBM)], {SLALOM}, ""),
        ([(), ()], {SLALOM}, ""),
    ),
)
def test_the_job_a_skill_is_filed_under(proof_jobs: list[tuple[str, ...]], episodes: set[str], expected: str) -> None:
    assert skill_filing_job(proof_jobs, episode_jobs=episodes) == expected


def test_a_skill_is_filed_under_a_job_its_proof_names(graph: sqlite3.Connection, passages: dict[str, str]) -> None:
    """The passage header is the job the graph files the skill under, and the first proof names that job.

    A first proof that names no job is shown under the job the graph files it at, so it is not compared.
    """
    jobs = {meta["employer"]: job for job, meta in EMPLOYMENT_DATES_AND_TITLES.items()}
    proofs: dict[str, list[str]] = {}
    for skill, fact in graph.execute("SELECT skill_id, fact_id FROM skill_fact_links ORDER BY rowid"):
        proofs.setdefault(skill, []).append(fact)
    checked, wrong = 0, []
    for skill, employer in graph.execute("SELECT node_id, employer FROM graph_nodes WHERE node_type = 'skill'"):
        if skill not in passages:
            continue
        checked += 1
        named = fact_employments(proofs[skill][0])
        if _field(passages[skill], "Unit").split(" · ")[1] != employer or (named and jobs[employer] not in named):
            wrong.append((skill, employer, proofs[skill]))
    assert checked > 150
    assert wrong == []


# --- which proof a passage shows -----------------------------------------------------------------------------------


def test_weaker_proof_shows_only_when_nothing_stronger_exists() -> None:
    own = _Proof("own", "own", (IBM,))
    shared = _Proof("shared", "shared", (EARLY, IBM))
    unnamed = _Proof("unnamed", "unnamed", ())
    other = _Proof("other", "other", (UNIFY,))
    assert _shown_proof(IBM, [other, unnamed, shared, own]) == ["own"]
    assert _shown_proof(IBM, [other, unnamed, shared]) == ["shared"]
    assert _shown_proof(IBM, [other, unnamed]) == ["unnamed"]
    assert _shown_proof(IBM, [other]) == []


def test_the_fact_behind_a_result_comes_first_but_never_from_another_job() -> None:
    first, second = _Proof("first", "first", (IBM,)), _Proof("second", "second", (IBM,))
    other = _Proof("other", "other", (UNIFY,))
    assert _shown_proof(IBM, [first, second, other], frozenset({"second", "other"})) == ["second", "first"]


def test_evidence_keeps_the_callers_order_and_stops_at_three() -> None:
    text = render_semantic_unit_text_v2(
        unit_type="metric_outcome_story",
        employer_label="IBM",
        date_range="",
        primary_claim="claim",
        outcomes=[],
        capabilities=[],
        evidence=["zeta", "beta", "zeta", "alpha", "aardvark"],
    )
    assert _field(text, "Evidence") == "zeta; beta; alpha"


def test_a_source_every_metric_of_a_job_names_is_not_a_backing_fact() -> None:
    # Imported here: this module and the graph package import each other, so the package must load first.
    from apps_rg.fact_inventory.metric_outcome_materializer import metric_backing_facts

    def metric(*refs: str, job: str = IBM) -> dict:
        return {"employer_node_id": job, "employer": "IBM", "provenance_source_refs": list(refs)}

    rows = {
        "m1": metric("fact_data_analytics_001", "fact_revenue_ops_001"),
        "m2": metric("fact_data_analytics_001", "fact_revenue_ops_005"),
        # Another job's fact and a base resume bullet do not back this figure.
        "m3": metric("fact_data_analytics_001", "fact_governance_003", "bul_ibm_001"),
    }
    assert metric_backing_facts(rows) == {"m1": ["fact_revenue_ops_001"], "m2": ["fact_revenue_ops_005"]}


# --- the rebuilt passages ------------------------------------------------------------------------------------------


def test_no_passage_shows_proof_that_names_only_another_employer(
    graph: sqlite3.Connection, passages: dict[str, str]
) -> None:
    jobs = {meta["employer"]: job for job, meta in EMPLOYMENT_DATES_AND_TITLES.items()}
    jobs |= {"Ernst & Young": EARLY, "Early Career Roles": EARLY, "Early Career Roles (Towers Perrin, ING, Aetna)": EARLY}
    fact_text = {
        text: fact_employments(fid)
        for fid, text in graph.execute("SELECT node_id, description FROM graph_nodes WHERE node_type = 'fact'")
        if text
    }
    checked, wrong = 0, []
    for root, text in passages.items():
        unit = _field(text, "Unit").split(" · ")
        if unit[0] == "career_epoch_summary":
            continue
        evidence = _field(text, "Evidence")
        for statement, named in fact_text.items():
            if statement in evidence and named:
                checked += 1
                if jobs[unit[1]] not in named:
                    wrong.append((root, unit[1], named))
    assert checked > 300
    assert wrong == []


def test_a_skill_passage_shows_only_its_header_employers_results(
    graph: sqlite3.Connection, passages: dict[str, str]
) -> None:
    jobs = {meta["employer"]: job for job, meta in EMPLOYMENT_DATES_AND_TITLES.items()}
    bound: dict[str, set[str]] = {}
    for label, job in graph.execute(
        "SELECT n.label, e.target_node_id FROM graph_edges e JOIN graph_nodes n ON n.node_id = e.source_node_id"
        " WHERE e.edge_type = 'metric_outcome_bound_to_employer'"
    ):
        bound.setdefault(label, set()).add(job)
    checked, wrong = 0, []
    for root, text in passages.items():
        unit = _field(text, "Unit").split(" · ")
        if unit[0] != "skill_evidence_cluster":
            continue
        for label in _field(text, "Outcomes").split("; "):
            if label in bound:
                checked += 1
                if jobs[unit[1]] not in bound[label]:
                    wrong.append((root, unit[1], label))
    assert checked > 100
    assert wrong == []


@pytest.mark.parametrize(
    ("metric_id", "fact_id"),
    (
        ("metric_unify_consumption_licensing_renewal_93pct", "fact_sales_accounts_004"),
        ("metric_unify_cosell_bundling_upsell_30pct", "fact_sales_accounts_005"),
        ("metric_unify_banking_regulatory_findings_reduction_35pct", "fact_governance_001"),
        ("metric_unify_consumption_renewal_signal_instrumentation", "fact_revenue_ops_003"),
        ("metric_slalom_cloud_partner_cosell_initiatives", "fact_slalom_004"),
        ("metric_slalom_accelerator_adoption_acceleration_months_to_weeks", "fact_slalom_004"),
        ("metric_early_career_hpc_stochastic_capital_framework", "fact_quant_act_003"),
        ("metric_ey_three_lines_control_owner_count", "fact_three_lines_001"),
        ("metric_ey_bcbs239_risk_data_domain_count", "fact_bcbs239_001"),
        ("metric_ey_core_workflow_maps_count", "fact_ey_guidewire_001"),
    ),
)
def test_a_figure_shows_its_own_backing_fact_first(passages: dict[str, str], metric_id: str, fact_id: str) -> None:
    fact = _facts()[fact_id]
    assert _field(passages[metric_id], "Evidence").startswith(f"[{fact['company']}] {fact['claim_text']}")


def _figures(text: str) -> set[str]:
    return set(re.findall(r"\$?\d[\d.,]*[%MBK]?", text))


def test_an_episode_shows_the_fact_behind_every_figure_it_states(
    graph: sqlite3.Connection, passages: dict[str, str]
) -> None:
    """When a fact that a result names states the result's figure, the episode's evidence states it too."""
    facts = _facts()
    backing: dict[str, set[str]] = {}
    for fact, label in graph.execute(
        "SELECT e.source_node_id, n.label FROM graph_edges e JOIN graph_nodes n ON n.node_id = e.target_node_id"
        " WHERE e.derivation_rule_id = 'rule_metric_names_backing_fact'"
    ):
        backing.setdefault(label, set()).add(fact)
    checked, missing = 0, []
    for root, text in passages.items():
        if not root.startswith("reb_"):
            continue
        shown = _figures(_field(text, "Evidence"))
        for outcome in _field(text, "Outcomes").split("; "):
            stated = {f for fact in backing.get(outcome, ()) for f in _figures(facts[fact]["claim_text"])}
            for figure in _figures(outcome) & stated:
                checked += 1
                if figure not in shown:
                    missing.append((root, figure))
    assert checked >= 10
    assert missing == []


def test_a_claim_that_restates_a_fact_sits_under_that_facts_employer(passages: dict[str, str]) -> None:
    jobs = {meta["employer"]: job for job, meta in EMPLOYMENT_DATES_AND_TITLES.items()}

    def words(text: str) -> set[str]:
        return {w for w in re.findall(r"[a-z0-9%$&+-]+", text.lower()) if len(w) > 3 or re.search(r"\d", w)}

    claims = {fid: words(row["claim_text"]) for fid, row in _facts().items()}
    checked, wrong = 0, []
    for root, text in passages.items():
        claim, unit = words(_field(text, "Claim")), _field(text, "Unit").split(" · ")
        if len(claim) < 5 or unit[0] != "skill_evidence_cluster":
            continue
        restated = [fid for fid, stated in claims.items() if len(claim & stated) >= 0.75 * len(claim)]
        named = {job for fid in restated for job in fact_employments(fid)}
        if named:
            checked += 1
            if jobs[unit[1]] not in named:
                wrong.append((root, unit[1], restated))
    assert checked >= 5
    assert wrong == []


def test_an_episode_links_only_facts_that_name_its_employer_and_skills_that_have_proof() -> None:
    ledger = json.loads((INVENTORY / "master_skills_arsenal_ledger.json").read_text(encoding="utf-8"))
    proven = {row["skill_id"] for row in ledger["skill_rows"] if row["fact_id_links"]}
    known = {row["skill_id"] for row in ledger["skill_rows"]}
    checked, foreign, bare = 0, [], []
    for path in sorted(INVENTORY.glob("*_role_episode_bundles.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        job = normalize_employment_id(doc["employer_node_id"])
        for bundle in doc["bundles"]:
            for fact in bundle["linked_source_fact_ids"]:
                checked += 1
                if fact_employments(fact) and job not in fact_employments(fact):
                    foreign.append((bundle["role_episode_bundle_id"], fact))
            bare += [(bundle["role_episode_bundle_id"], s) for s in bundle["graph_skill_node_ids"] if s in known - proven]
    assert checked > 80
    assert foreign == []
    assert bare == []


@pytest.mark.parametrize("posting", ("truist_head_agentic_ai_engineering", "anthropic_scale_growth_account_executive_ai_native"))
def test_no_planned_bullet_cites_another_employers_fact(posting: str) -> None:
    from apps_rg.runtime.c0.allocation.orchestration import build_whole_resume_graph_allocation

    targeting = ROOT / "src/apps_rg/config/targeting"
    briefing = targeting / f"{posting}_briefing.md"
    plan = build_whole_resume_graph_allocation(
        repo_root=ROOT,
        target_role=posting.replace("_", " "),
        jd_text=(targeting / f"{posting}_jd.txt").read_text(encoding="utf-8"),
        briefing_text=briefing.read_text(encoding="utf-8") if briefing.exists() else "",
    )
    section_jobs = {
        "early_career": EARLY, "ey": EARLY, "ibm": IBM, "unify": UNIFY, "slalom": SLALOM,
        "insurtech": "employment_exp_insurtech_001",
    }
    checked, wrong = 0, []
    for unit in plan["allocation_plan"]["assignments"]:
        job = section_jobs.get(re.sub(r"_(bullets|narrative)$", "", unit["section_id"]))
        named = fact_employments(str(unit.get("fact_id") or ""))
        if job and named:
            checked += 1
            if job not in named:
                wrong.append((unit["claim_unit_id"], unit["fact_id"]))
    assert checked > 10
    assert wrong == []


# --- the operator's rulings of 12/23/2026 --------------------------------------------------------------------------


def test_ibm_records_and_passages_carry_no_ernst_and_young_result(passages: dict[str, str]) -> None:
    raw = (INVENTORY / "ibm_role_episode_bundles.json").read_text(encoding="utf-8")
    assert [term for term in ("$1B", "Basel", "fact_governance_003", "fact_consulting_002") if term in raw] == []
    ibm = {root: text for root, text in passages.items() if " · IBM" in _field(text, "Unit")}
    assert ibm
    assert [root for root, text in ibm.items() if "$1B" in text or "regulatory reporting errors" in text] == []
    facts = _facts()
    assert {facts[f]["company"] for f in ("fact_governance_003", "fact_consulting_002")} == {"Ernst & Young"}


@pytest.mark.parametrize(
    ("skill_id", "job", "blocked"),
    (
        ("skill_capital_regulatory_capital", EARLY, {"ibm_bullets"}),
        ("skill_sr_basel_ccar_lineage_regulatory", EARLY, {"ibm_bullets", "unify_bullets"}),
        ("skill_risk_greek_stress_testing", IBM, {"ey_bullets", "early_career_bullets"}),
    ),
)
def test_a_skill_proven_at_one_job_is_not_offered_to_another_jobs_bullets(
    skill_id: str, job: str, blocked: set[str]
) -> None:
    ledger = json.loads((INVENTORY / "master_skills_arsenal_ledger.json").read_text(encoding="utf-8"))
    row = next(r for r in ledger["skill_rows"] if r["skill_id"] == skill_id)
    assert {j for fact in row["fact_id_links"] for j in fact_employments(fact)} == {job}
    assert blocked.isdisjoint(row["allowed_sections"])
    offered = {e["target_node_id"].removeprefix("section_") for e in ledger["graph_edges"] if e["source_node_id"] == skill_id}
    assert blocked.isdisjoint(offered)


# Each was linked to a fact that does not state its claim, and no other fact in the ledger does.
# The two IBM release skills name only the job record, which says where, not what.
_WITHHELD_SKILLS = {
    "skill_ibm_automated_release_pipelines": ["exp_ibm_001"],
    "skill_ibm_devsecops_pipeline_security": ["exp_ibm_001"],
    "skill_ibm_watson_studio_analytics": [],
    "skill_instruction_data_boundary_design": [],
    "skill_p2_gtm_presales_delivery_handoff": [],
    "skill_provider_and_egress_governance": [],
}


def test_a_skill_with_no_stated_proof_is_withheld(passages: dict[str, str]) -> None:
    ledger = json.loads((INVENTORY / "master_skills_arsenal_ledger.json").read_text(encoding="utf-8"))
    rows = {row["skill_id"]: row for row in ledger["skill_rows"]}
    assert {s for s, row in rows.items() if not row["fact_id_links"]} == {s for s, f in _WITHHELD_SKILLS.items() if not f}
    for skill_id, facts in _WITHHELD_SKILLS.items():
        row = rows[skill_id]
        assert row["fact_id_links"] == facts, skill_id
        assert row["retrieval_eligible"] is False, skill_id
        assert row["external_claim_policy"] == "pending_source_internal_only", skill_id
    assert _WITHHELD_SKILLS.keys().isdisjoint(passages)


def test_the_graph_build_never_puts_a_withheld_skill_back_on_offer() -> None:
    with sqlite3.connect(GRAPH) as conn:
        offered = dict(conn.execute("SELECT node_id, external_eligible FROM graph_nodes WHERE node_type = 'skill'"))
    assert {offered[s] for s in _WITHHELD_SKILLS} == {0}


def test_no_agentic_skill_leans_on_an_ernst_and_young_regulatory_fact() -> None:
    ledger = json.loads((INVENTORY / "master_skills_arsenal_ledger.json").read_text(encoding="utf-8"))
    regulatory = {"fact_governance_003", "fact_governance_004"}
    rows = [r for r in ledger["skill_rows"] if r["career_track_id"] == "TRACK_GENAI_AGENTIC"]
    rows = [r for r in rows if r["skill_id"].startswith("skill_")] + ledger["agentic_runtime_matrix"]
    assert len(rows) > 100
    assert [r["skill_id"] for r in rows if regulatory & set(r["fact_id_links"])] == []


def test_no_competency_group_files_an_ernst_and_young_proof_under_another_job() -> None:
    ledger = json.loads((INVENTORY / "master_skills_arsenal_ledger.json").read_text(encoding="utf-8"))
    ey_only = {
        row["skill_id"]
        for row in ledger["skill_rows"]
        if row["fact_id_links"] and set(row["fact_id_links"]) <= {"fact_governance_003", "fact_governance_004", "fact_consulting_002"}
    }
    assert "skill_sr_basel_ccar_lineage_regulatory" in ey_only
    groups = json.loads((INVENTORY / "competency_capability_bundles.json").read_text(encoding="utf-8"))["bundles"]
    holding = [g for g in groups if ey_only & set(g["graph_skill_node_ids"])]
    assert holding
    assert [g["competency_bundle_id"] for g in holding if EARLY not in g["employer_bindings"]] == []
    governance = next(g for g in groups if g["competency_bundle_id"] == "ccb_data_governance_security")
    assert governance["employer_bindings"] == [EARLY]
    assert governance["role_episode_bindings"] == ["reb_ey_regulatory_analytics_modernization"]


def test_ibm_states_no_result_that_no_ibm_fact_backs(passages: dict[str, str]) -> None:
    """The 20% fewer false positives names Ernst & Young and Unify in the ledger, so IBM does not state it."""
    held = "metric_ibm_ml_output_business_action_packaging"
    doc = json.loads((INVENTORY / "ibm_role_episode_bundles.json").read_text(encoding="utf-8"))
    assert doc["metric_outcome_nodes"][held]["approved"] is False
    assert held not in doc["approved_metric_outcome_ids"] and held not in passages
    assert [r for r, t in passages.items() if " · IBM" in _field(t, "Unit") and "false positives" in t] == []
    sources = [ref for node in doc["metric_outcome_nodes"].values() for ref in node["provenance_source_refs"]]
    assert [ref for ref in sources if fact_employments(ref) and IBM not in fact_employments(ref)] == []


def test_a_skill_atom_names_the_employer_its_passage_names(graph: sqlite3.Connection) -> None:
    from apps_rg.runtime.fact_vectors_bootstrap import build_graph_bundle_and_skill_atoms

    atoms, report = build_graph_bundle_and_skill_atoms(repo_root=ROOT)
    filed = dict(graph.execute("SELECT node_id, employer FROM graph_nodes WHERE node_type = 'skill'"))
    skills = {atom["fact_id"]: atom["company"] for atom in atoms if atom["fact_id"] in filed}
    assert len(skills) > 150
    assert {s: (company, filed[s]) for s, company in skills.items() if company != filed[s]} == {}
    assert report["graph_skills_without_employer"] == []
    # Its only proof is a base resume bullet, which the old lookup could not resolve and filed under Slalom.
    assert skills["skill_sr_w12_hyperscaler_alliance_co_sell"] == "IBM"


def test_passages_name_only_certifications_the_base_resume_lists(passages: dict[str, str]) -> None:
    def certifications(node: object) -> list[dict]:
        if isinstance(node, dict):
            found = node.get("certifications")
            return found if isinstance(found, list) else [c for v in node.values() for c in certifications(v)]
        return [c for v in node for c in certifications(v)] if isinstance(node, list) else []

    def plain(text: str) -> str:
        return re.sub(r"[^a-z]+", " ", text.lower()).strip()

    listed = {plain(row["name"]) for row in certifications(json.loads(BASE_RESUME.read_text(encoding="utf-8")))}
    assert len(listed) == 3
    claim = _facts()["fact_certs_001"]["claim_text"]
    held = [plain(part) for part in re.split(r", (?:and )?", claim.removeprefix("Holds ").removesuffix(" credentials."))]
    assert {name.removeprefix("aws ") for name in held} == listed
    assert [root for root, text in passages.items() if "Lakehouse Fundamentals" in text] == []


def test_the_aws_certificate_is_not_an_early_career_result(passages: dict[str, str]) -> None:
    early = {root: text for root, text in passages.items() if "Early Career" in _field(text, "Unit")}
    assert early
    assert [root for root, text in early.items() if re.search(r"AWS (?:Certified|Solutions Architect)", text)] == []


def test_insurtech_releases_the_confirmed_figures_and_credits_a_co_founder(passages: dict[str, str]) -> None:
    doc = json.loads((INVENTORY / "insurtech_role_episode_bundles.json").read_text(encoding="utf-8"))
    held = [line for bundle in doc["bundles"] for line in bundle.get("held_metrics") or []]
    assert [line for line in held if line.startswith(("40%", "99.99%"))] == []
    from apps_rg.runtime.sections.insurtech_graph_role_episode_registry import HOLD_AND_DO_NOT_PROMOTE_METRICS
    from apps_rg.runtime.sections.insurtech_role_episode_evidence import FORBIDDEN_METRIC_SUBSTRINGS

    for still_held in (HOLD_AND_DO_NOT_PROMOTE_METRICS, FORBIDDEN_METRIC_SUBSTRINGS):
        assert {"40%", "99.99%"}.isdisjoint(still_held) and {"25%", "30%", "35%", "$10M TCO"} <= set(still_held)
    sole = re.compile(r"(?<!Co-)\bFounded (?:and|a)\b")
    sources = [doc, json.loads((INVENTORY / "master_skills_arsenal_ledger.json").read_text(encoding="utf-8"))]
    assert [m.group(0) for source in sources for m in sole.finditer(json.dumps(source, ensure_ascii=False))] == []
    assert [root for root, text in passages.items() if sole.search(text)] == []
