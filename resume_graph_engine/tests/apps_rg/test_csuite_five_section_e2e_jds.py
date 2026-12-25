"""End-to-end verification of the unified canonical pipeline across Brown & Brown, AIG, and Citi."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.candidate_record import capability_groups
from apps_rg.runtime.assembly.full_resume_text import (
    format_cert,
    format_edu,
)
from apps_rg.runtime.c0.resume_graph_allocation import build_whole_resume_graph_allocation
from apps_rg.runtime.final_resume_outputs import emit_final_resume_product_outputs
from apps_rg.runtime.reasoning.employment_bullet_pool import (
    CORE_EXPERIENCE_2017_PLUS_EMPLOYERS,
    FINAL_BULLET_COUNT,
    PEDIGREE_CAPSULE_PRE_2017_EMPLOYERS,
    REQUIRED_BULLET_IDS,
)
from apps_rg.runtime.run_output_contract import (
    FINAL_RESUME_ASSEMBLY_JSON_RELPATH,
    FINAL_RESUME_DOCX_RELPATH,
    FINAL_RESUME_OUTPUT_TXT,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
RG_SRC_ROOT = REPO_ROOT / "resume_graph_engine" / "src"
BASE_RESUME_PATH = RG_SRC_ROOT / "apps_rg" / "resume" / "base" / "amit_ayer_base_resume_v1.json"
COMP_BUNDLES_PATH = RG_SRC_ROOT / "apps_rg" / "fact_inventory" / "competency_capability_bundles.json"
TARGETING_DIR = RG_SRC_ROOT / "apps_rg" / "config" / "targeting"

TARGET_JDS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "brown_brown",
        "Brown & Brown",
        "SVP IT Strategy & Innovation",
        "brown_brown_svp_it_strategy_innovation_jd.txt",
        "brown_brown_svp_it_strategy_innovation_briefing.md",
    ),
    (
        "aig",
        "AIG",
        "VP Global Head Agentic AI",
        "aig_vp_global_head_agentic_ai_jd.txt",
        "aig_vp_global_head_agentic_ai_briefing.md",
    ),
    (
        "citi",
        "Citi",
        "Head of AI Strategy - Firmwide AI",
        "citi_head_of_ai_strategy_jd.txt",
        "citi_head_of_ai_strategy_briefing.md",
    ),
)
# Postings whose best unnamed employer is weakly matched insurance work.
SUMMARY_ONLY_JDS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "anthropic",
        "Anthropic",
        "Manager, Applied AI Architecture, Partnerships",
        "anthropic_manager_applied_ai_architecture_partnerships_jd.txt",
        "anthropic_manager_applied_ai_architecture_partnerships_briefing.md",
    ),
    (
        "invesco",
        "Invesco",
        "Global Head of Advanced Engineering",
        "invesco_global_head_advanced_engineering_jd.txt",
        "invesco_global_head_advanced_engineering_briefing.md",
    ),
)


def _load_base_resume() -> dict[str, Any]:
    return json.loads(BASE_RESUME_PATH.read_text(encoding="utf-8"))


def test_canonical_base_fact_store_and_consolidated_role_contract() -> None:
    """Base facts load with consolidated Ernst & Young / Early Career Roles and 2-bullet InsurTech contract."""
    base = _load_base_resume()
    facts = base["facts"]
    employment = facts["employment"]

    assert [e["employer"] for e in employment] == [
        "Slalom",
        "Unify Consulting",
        "IBM",
        "InsurTech Cloud Solutions",
        "Ernst & Young / Early Career Roles",
    ]
    assert FINAL_BULLET_COUNT["insurtech_bullets"] == 2
    assert REQUIRED_BULLET_IDS["insurtech_bullets"] == ("bul_insurtech_001", "bul_insurtech_002")
    # Ernst & Young prints verified base-resume copy; these are the allocation's own evidence slots.
    assert FINAL_BULLET_COUNT["ey_bullets"] == 2
    assert REQUIRED_BULLET_IDS["ey_bullets"] == ("bul_ey_001", "bul_ey_002")

    comp_bundles = json.loads(COMP_BUNDLES_PATH.read_text(encoding="utf-8"))
    bundle_ids = {b["competency_bundle_id"] for b in comp_bundles["bundles"]}
    assert "ccb_insurance_domain_erm" in bundle_ids


def test_canonical_competency_rows_and_role_Consolidation(tmp_path: Path) -> None:
    """Canonical pipeline renders standard headings, 2 InsurTech bullets, and consolidated Early Career."""
    assert CORE_EXPERIENCE_2017_PLUS_EMPLOYERS == ("Slalom", "Unify Consulting", "IBM")
    assert PEDIGREE_CAPSULE_PRE_2017_EMPLOYERS == (
        "InsurTech Cloud Solutions",
        "Ernst & Young / Early Career Roles",
    )

    contract = emit_final_resume_product_outputs(
        tmp_path,
        repo_root=RG_SRC_ROOT,
        required=True,
        target_company="AIG",
        target_role="VP Global Head Agentic AI",
        jd_text=(TARGETING_DIR / "aig_vp_global_head_agentic_ai_jd.txt").read_text(encoding="utf-8"),
        briefing_text=(TARGETING_DIR / "aig_vp_global_head_agentic_ai_briefing.md").read_text(encoding="utf-8"),
    )
    assert contract["status"] == "PASS"
    rendered = (tmp_path / FINAL_RESUME_OUTPUT_TXT).read_text(encoding="utf-8")

    for heading in (
        "EXECUTIVE SUMMARY",
        "ENGINEERING & PLATFORM COMPETENCIES",
        "PROFESSIONAL EXPERIENCE",
        "EDUCATION",
        "CERTIFICATIONS & CREDENTIALS",
    ):
        assert heading in rendered
    assert "\nHEADLINE\n" not in f"\n{rendered}\n"

    insurtech_idx = rendered.index("InsurTech Cloud Solutions \u2014 Co-Founder & VP of Engineering")
    early_idx = rendered.index("Ernst & Young / Early Career Roles \u2014 Principal / Actuarial & Quantitative Consultant")
    edu_idx = rendered.index("EDUCATION")

    insurtech_block = rendered[insurtech_idx:early_idx]
    early_block = rendered[early_idx:edu_idx]

    insurtech_bullets = [ln for ln in insurtech_block.splitlines() if ln.strip().startswith("\u2022")]
    assert len(insurtech_bullets) == 2

    early_bullets = [ln for ln in early_block.splitlines() if ln.strip().startswith("\u2022")]
    assert len(early_bullets) == 4
    assert "multi-Greek hedging" in early_block
    for figure in ("$15M", "40%", "12%"):  # this section prints the base resume's own bullets
        assert figure in early_block
    printed = [g["category"] for g in capability_groups() if g["category"] in rendered]
    assert len(printed) == 6


def test_canonical_education_and_certification_formatters() -> None:
    """Verify format_edu and format_cert support both standard and dateless modes."""
    edu_sample = {"degree": "M.S. in Biostatistics", "institution": "Columbia University", "year": "2002"}
    cert_sample = {"name": "Fellow of the Society of Actuaries", "year": "2010"}
    assert "2002" in format_edu(edu_sample, dateless=False)
    assert "2002" not in format_edu(edu_sample, dateless=True)
    assert "2010" in format_cert(cert_sample, dateless=False)
    assert "2010" not in format_cert(cert_sample, dateless=True)


@pytest.mark.parametrize(("slug", "company", "role", "jd_filename", "briefing_filename"), TARGET_JDS)
def test_canonical_pipeline_e2e_across_three_jds(
    tmp_path: Path,
    slug: str,
    company: str,
    role: str,
    jd_filename: str,
    briefing_filename: str,
) -> None:
    """End-to-end canonical pipeline resume generation, whole-resume graph allocation, and DOCX verification."""
    jd_path = TARGETING_DIR / jd_filename
    briefing_path = TARGETING_DIR / briefing_filename
    assert jd_path.is_file(), f"Missing target JD: {jd_path}"
    assert briefing_path.is_file(), f"Missing target briefing: {briefing_path}"

    run_dir = tmp_path / slug
    contract = emit_final_resume_product_outputs(
        run_dir,
        repo_root=RG_SRC_ROOT,
        required=True,
        target_company=company,
        target_role=role,
        jd_text=jd_path.read_text(encoding="utf-8"),
        briefing_text=briefing_path.read_text(encoding="utf-8"),
    )
    assert contract["status"] == "PASS"
    assert contract["failed_gate_ids"] == []

    gp = contract["graph_evidence_plan"]
    assert len(str(gp.get("plan_digest") or "")) == 64
    assert len(str(gp.get("allocation_plan_digest") or "")) == 64
    # The slot count follows the job's mandate, so compare it with the allocation's own requirement.
    allocation = build_whole_resume_graph_allocation(
        repo_root=RG_SRC_ROOT,
        target_role=role,
        jd_text=jd_path.read_text(encoding="utf-8"),
        briefing_text=briefing_path.read_text(encoding="utf-8"),
    )["allocation_plan"]
    budget = allocation["budget_receipt"]
    required = budget["required_assignment_count_by_section"]
    assert gp["assignment_count"] == sum(required.values())
    assert budget["actual_assignment_count_by_section"] == required
    for lane in ("competencies", "slalom_bullets", "unify_bullets", "ibm_bullets", "insurtech_bullets",
                 "executive_summary", "headline"):
        assert required.get(lane, 0) > 0, lane
    assert gp["selected_skill_ids"]
    # Routing reads the job description only; Brown & Brown's never states an insurance duty.
    if slug == "brown_brown":
        assert gp["target_role_profile"] == "balanced_enterprise_ai"
        assert {"platform_productization", "engineering_leadership"} <= set(gp["selected_competency_families"])
    elif slug == "aig":
        assert gp["target_role_profile"] == "insurance_agentic_ai"
        assert "insurance_domain_modernization" in gp["selected_competency_families"]
        assert "agentic_platforms" in gp["selected_competency_families"]
    elif slug == "citi":
        assert gp["target_role_profile"] == "banking_model_risk_ai"
        assert "data_governance_security" in gp["selected_competency_families"]

    spine_file = run_dir / FINAL_RESUME_ASSEMBLY_JSON_RELPATH
    txt_file = run_dir / FINAL_RESUME_OUTPUT_TXT
    docx_file = run_dir / FINAL_RESUME_DOCX_RELPATH
    assert spine_file.is_file()
    assert txt_file.is_file() and txt_file.stat().st_size > 1500
    assert docx_file.is_file() and docx_file.stat().st_size > 2000

    rendered_txt = txt_file.read_text(encoding="utf-8")
    assert company not in rendered_txt, "a resume names the role it targets, never the employer"
    assert role in rendered_txt
    headline = next(sec for sec in json.loads(spine_file.read_text(encoding="utf-8"))["sections"] if sec["section_id"] == "headline")
    assert headline["l2_output_snapshot"]["headline_line"].count(" | ") == 2, "a lead and two proofs"
    assert rendered_txt.splitlines()[1].split(" | ")[-1] == "github.com/Siamese001"
    assert "Boca Raton, FL" not in rendered_txt.splitlines()[1]


@pytest.mark.parametrize(("slug", "company", "role", "jd_file", "briefing_file"), TARGET_JDS + SUMMARY_ONLY_JDS)
def test_canonical_exec_summary_passes_the_summary_gates(
    tmp_path: Path, slug: str, company: str, role: str, jd_file: str, briefing_file: str
) -> None:
    """Verify canonical executive summary passes the writer's own summary gates."""
    from apps_rg.runtime.validators.executive_summary_x2 import (
        check_exec_summary_meta_filler_patterns,
        check_exec_summary_no_credential_dump,
        check_exec_summary_no_mechanism_inventory,
        check_exec_summary_paragraph_max_words,
        check_exec_summary_sentence_band_4_to_5,
        check_exec_summary_stock_bridge_count,
        check_synthesis_quality,
    )

    run_dir = tmp_path / slug
    emit_final_resume_product_outputs(
        run_dir,
        repo_root=RG_SRC_ROOT,
        required=True,
        target_company=company,
        target_role=role,
        jd_text=(TARGETING_DIR / jd_file).read_text(encoding="utf-8"),
        briefing_text=(TARGETING_DIR / briefing_file).read_text(encoding="utf-8"),
    )
    spine = json.loads((run_dir / FINAL_RESUME_ASSEMBLY_JSON_RELPATH).read_text(encoding="utf-8"))
    exec_sec = next(s for s in spine["sections"] if s["section_id"] == "executive_summary")
    thesis = exec_sec["l2_output_snapshot"]["resume_display_text"]

    for fn in (
        check_exec_summary_sentence_band_4_to_5,
        check_exec_summary_paragraph_max_words,
        check_exec_summary_meta_filler_patterns,
        check_exec_summary_no_credential_dump,
        check_exec_summary_no_mechanism_inventory,
        check_exec_summary_stock_bridge_count,
        check_synthesis_quality,
    ):
        ok, reason = fn(thesis)
        assert ok is True, f"{fn.__name__} failed: {reason}"
    # No insurance or early-career role is told in these summaries, in the plan's sentences or the added one.
    for section in spine["sections"]:
        if section["section_id"] in ("insurtech_bullets", "ey_bullets"):
            for bullet in section["l2_output_snapshot"]["bullets"]:
                assert " ".join(bullet["bullet_text"].split()[1:7]) not in thesis, bullet["bullet_text"]



def test_brown_brown_resume_keeps_its_capability_rows_and_contact_line(tmp_path: Path) -> None:
    bb_dir = tmp_path / "bb"
    emit_final_resume_product_outputs(
        bb_dir,
        repo_root=RG_SRC_ROOT,
        required=True,
        target_company="Brown & Brown",
        target_role="SVP IT Strategy & Innovation",
        jd_text=(TARGETING_DIR / "brown_brown_svp_it_strategy_innovation_jd.txt").read_text(encoding="utf-8"),
        briefing_text=(TARGETING_DIR / "brown_brown_svp_it_strategy_innovation_briefing.md").read_text(encoding="utf-8"),
    )
    bb_rendered = (bb_dir / FINAL_RESUME_OUTPUT_TXT).read_text(encoding="utf-8")
    assert bb_rendered.splitlines()[1].split(" | ")[-1] == "github.com/Siamese001"
    assert "Boca Raton, FL" not in bb_rendered.splitlines()[1]
    assert len([g for g in capability_groups() if g["category"] in bb_rendered]) == 6
    assert "Ernst & Young / Early Career Roles" in bb_rendered
    assert "\nHEADLINE\n" not in f"\n{bb_rendered}\n"


def test_exec_summary_calibration_is_mirrored_and_rejects_past_titles() -> None:
    import yaml
    from apps_rg.runtime.validators.executive_summary_x2 import check_exec_summary_meta_filler_patterns

    for bad_phrase in ("former CTO", "Big-4 Principal", "past principal", "past CTO"):
        ok_bad, _ = check_exec_summary_meta_filler_patterns(f"Enterprise executive and {bad_phrase} scaling AI.")
        assert ok_bad is False

    root_prof = yaml.safe_load((REPO_ROOT / "config" / "provider_profiles.yaml").read_text(encoding="utf-8"))
    rg_prof = yaml.safe_load((RG_SRC_ROOT / "apps_rg" / "config" / "provider_profiles.yaml").read_text(encoding="utf-8"))
    cal_root = root_prof["cli_routing_policy"]["executive_summary_synthesis_calibration"]
    cal_rg = rg_prof["cli_routing_policy"]["executive_summary_synthesis_calibration"]
    assert cal_root == cal_rg
    assert cal_root["sentence_count_band"] == [4, 5]
    assert cal_root["thesis_first_generation"] is True
    assert cal_root["forbid_past_title_stacking"] is True
