"""Executable prompt authority SSOT — which sources the model actually receives per lane.

Complements ``section_prompt_drift_audit`` (YAML shape patterns) and
``section_prompt_judge_alignment`` (prompt ↔ judge lockstep). W0 minimal manifest;
W4 extends coverage and CI wiring.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, Callable

from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.sections.section_product_shape_ssot import section_product_shape

_APPS_RG_ROOT = Path(__file__).resolve().parents[2]
_REPO_ROOT = _APPS_RG_ROOT.parent

P0_ALIGNMENT_LANES: frozenset[str] = frozenset(
    {
        "executive_summary",
        "competencies",
        "unify_bullets",
        "ibm_bullets",
        "unify_narrative",
        "ibm_narrative",
    }
)

PromptSourceKind = str  # yaml_template | yaml_section_spec | legacy_i0 | pa_u0_snippet | w7_shell_slots | role_episode_compiled_prompt | rendered_system_prompt

# A role-episode lane's writer is sent two messages and nothing else: the compiler's system preamble
# and the prompt ``role_episode.prompt_compiler._compiled_prompt`` builds. Its YAML template and the
# PA core law are never sent, so they are not its prompt sources.
ROLE_EPISODE_COMPILED_PROMPT: PromptSourceKind = "role_episode_compiled_prompt"
# A template-driven writer whose system prompt is the template filled from SSOT slots (the executive
# summary): the audit reads the filled prompt the writer is sent, not the slot names.
RENDERED_SYSTEM_PROMPT: PromptSourceKind = "rendered_system_prompt"


def role_episode_writer_lanes() -> frozenset[str]:
    """Generated lanes whose writer is the role-episode prompt compiler."""
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES

    return frozenset(_ROLE_LANES) & frozenset(GENERATED_LANES)


def resolve_repo_template_path(ref: str) -> Path:
    """Resolve a repo-relative template ref; reject absolute paths and traversal."""
    normalized = str(ref or "").strip().replace("\\", "/")
    if not normalized:
        raise ValueError("empty template ref")
    if normalized.startswith("/"):
        raise ValueError(f"absolute template ref forbidden: {ref!r}")
    if len(normalized) > 1 and normalized[1] == ":":
        raise ValueError(f"absolute template ref forbidden: {ref!r}")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise ValueError(f"path traversal forbidden: {ref!r}")
    resolved = (_REPO_ROOT.joinpath(*parts)).resolve()
    repo_root = _REPO_ROOT.resolve()
    if repo_root not in resolved.parents and resolved != repo_root:
        raise ValueError(f"template ref escapes repo: {ref!r} -> {resolved}")
    return resolved


def _read_repo_ref(ref: str) -> str:
    return resolve_repo_template_path(ref).read_text(encoding="utf-8")


# Minimal stub payloads for runtime I0 snippets (lockstep / authority corpus only). The role headers
# are read from the base resume (the single source of employer, title, location and dates).
def _legacy_i0_stub(section_id: str) -> dict[str, Any]:
    from apps_rg.runtime.base_resume_employment import employment_header

    if section_id == "unify_bullets":
        return {
            "unify_header": employment_header("exp_unify_001"),
            "selected_fact_plan": {"facts": [{"fact_id": "bul_unify_001", "claim_text": "x"}]},
        }
    if section_id == "ibm_bullets":
        return {
            "ibm_header": employment_header("exp_ibm_001"),
            "selected_fact_plan": {"facts": [{"fact_id": "bul_ibm_001", "claim_text": "x"}]},
        }
    if section_id == "unify_narrative":
        return {
            "unify_header": employment_header("exp_unify_001"),
            "finalized_unify_bullets": [{"bullet_text": "Platform scale outcome."}],
        }
    if section_id == "ibm_narrative":
        return {"ibm_header": employment_header("exp_ibm_001")}
    raise KeyError(section_id)


_HEADLINE_STUB: dict[str, Any] = {
    "target_title": "SVP Engineering",
    "target_company": "Example Co",
    "jd_text": "",
    "briefing": "",
    "selected_fact_plan": {
        "section_id": "headline",
        "selection_method": "canonical_base_resume_employment_bullets",
        "required_fact_ids": ["bul_unify_001"],
    },
}

_COMPETENCIES_STUB: dict[str, Any] = {
    "target_title": "SVP Engineering",
    "target_company": "Example Co",
    "jd_text": "",
    "briefing": "",
    "product_visible": False,
    "allowed_fact_ids": ["bul_unify_001"],
    "canonical_final_evidence_contract": {"allowed_fact_ids": ["bul_unify_001"]},
    "proof_pool_metadata": {},
    "selected_fact_plan": {
        "section_id": "competencies",
        "selection_method": "canonical_base_resume_employment_bullets",
        "required_fact_ids": ["bul_unify_001"],
    },
}


def _section_prompt_runtime_payload(section_id: str) -> dict[str, Any]:
    """Build the minimal proof-backed runtime payload needed to compile a lane corpus."""
    from apps_rg.runtime.product_evidence_authority import build_evidence_authority
    from apps_rg.runtime.sections.competency_capability_evidence import (
        attach_competency_bundles_to_proof_pool_metadata,
    )
    from apps_rg.runtime.sections.graph_role_episode_selector import (
        build_selected_graph_evidence_plan_for_section,
    )
    from apps_rg.runtime.sections.headline_positioning_evidence import (
        attach_headline_positioning_bundles_to_proof_pool_metadata,
    )

    target_title = "SVP Engineering"
    target_company = "Example Co"
    jd_text = "agentic multi-agent GraphRAG runtime platform control plane"
    briefing_text = "regulated enterprise"
    plan, _, _ = build_selected_graph_evidence_plan_for_section(
        repo_root=_REPO_ROOT,
        section_id=section_id,
        target_role=target_title,
        jd_text=jd_text,
        briefing_text=briefing_text,
    )
    proof_pool_metadata: dict[str, Any] = {
        "proof_pool_type": "augmented_skills_graph",
        "graph_ref": "apps_rg/fact_inventory/master_skills_arsenal_ledger.json",
        "skills_authority_status": "PASS",
        "evidence_authority": build_evidence_authority(
            graph_ref="apps_rg/fact_inventory/master_skills_arsenal_ledger.json",
            ledger_ref="apps_rg/fact_inventory/candidate_fact_ledger.json",
            skills_authority_status="PASS",
        ),
        "selected_graph_evidence_plan": plan,
    }
    if section_id == "headline":
        proof_pool_metadata = attach_headline_positioning_bundles_to_proof_pool_metadata(
            proof_pool_metadata,
            section_id="headline",
        )
    elif section_id == "competencies":
        proof_pool_metadata = attach_competency_bundles_to_proof_pool_metadata(
            proof_pool_metadata,
            section_id="competencies",
        )
    return {
        "product_visible": False,
        "target_title": target_title,
        "target_company": target_company,
        "jd_text": jd_text,
        "briefing": briefing_text,
        "proof_pool_metadata": proof_pool_metadata,
        "canonical_final_evidence_contract": proof_pool_metadata,
        "selected_fact_plan": {
            "section_id": section_id,
            "selection_method": "canonical_base_resume_employment_bullets",
            "required_fact_ids": ["bul_unify_001"],
        },
        "allowed_fact_ids": ["bul_unify_001"],
    }


def _section_corpus_compile_input(section_id: str, *, fact_lines: str) -> str:
    """Compile a section corpus using the minimal proof-backed runtime payload."""
    runtime_payload = _section_prompt_runtime_payload(section_id)
    if section_id == "headline":
        from apps_rg.runtime.sections.headline_pa import build_headline_assembly_input

        assembly = build_headline_assembly_input(
            runtime_payload,
            fact_lines,
            "- unify\n- ibm\n",
            request_id="authority-corpus",
            run_id="authority-corpus",
            trace_root="headline:authority-corpus",
        )
    elif section_id == "competencies":
        from apps_rg.runtime.sections.competencies_pa import build_competencies_assembly_input

        assembly = build_competencies_assembly_input(
            runtime_payload,
            fact_lines,
            request_id="authority-corpus",
            run_id="authority-corpus",
            trace_root="competencies:authority-corpus",
        )
    else:
        raise KeyError(section_id)
    return str(assembly.u0_user_task or "")


def _slot_keyed_bullet_facts(bullet_section_id: str, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """A bullet lane's facts as its writer sees them live: each bullet slot id carries one bundle.

    A live bullet lane's fact plan names its allocated slots (``bul_<role>_NNN``), each bound to a
    role-episode bundle. The slots come from the lane's own resolver (the allocated slots, else the
    static per-employer tuple) and take the plan's bundles in plan order.
    """
    from apps_rg.runtime.sections.role_episode.lane_config import (
        _ROLE_LANES,
        resolve_role_episode_required_bullet_ids,
    )

    facts = [dict(fact) for fact in plan.get("facts") or [] if isinstance(fact, dict)]
    slots = resolve_role_episode_required_bullet_ids(
        _ROLE_LANES[bullet_section_id],
        facts=facts,
        selected_fact_plan=plan,
        allowed=list(plan.get("required_fact_ids") or []),
    )
    return [
        {
            **fact,
            "fact_id": slot,
            "role_episode_bundle_id": str(fact.get("role_episode_bundle_id") or fact.get("fact_id") or ""),
        }
        for slot, fact in zip(slots, facts)
    ]


def _role_episode_compiled_corpus(section_id: str) -> str:
    """The messages a role-episode lane sends its writer, compiled by the lane's own compiler.

    The runtime payload is the minimal proof-backed one, shaped like a live lane's: the lane's role-
    episode bundles attached the way the proof pool attaches them (which takes the compiler down the
    graph-evidence branch a live lane takes) and its role header read from the base resume. A bullet
    lane's fact plan is its bullet slots, each carrying one bundle of the selected graph evidence plan;
    a narrative lane keeps the plan's bundles as its facts and reads its companion bullet lane's slots
    as the accepted companion bullets (each slot's bundle claim standing in for the accepted text).
    """
    from apps_rg.runtime.base_resume_employment import employment_header
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt, _prompt_object

    cfg = _ROLE_LANES[section_id]
    payload = _section_prompt_runtime_payload(section_id)
    plan = dict(payload["proof_pool_metadata"]["selected_graph_evidence_plan"])
    evidence = importlib.import_module(f"apps_rg.runtime.sections.{cfg.role_key}_role_episode_evidence")
    meta = evidence.attach_role_episode_bundles_to_proof_pool_metadata(
        payload["proof_pool_metadata"], section_id=section_id
    )
    bullet_section_id = next(
        lane for lane, lane_cfg in _ROLE_LANES.items() if lane_cfg.role_key == cfg.role_key and lane_cfg.is_bullet_lane
    )
    slot_facts = _slot_keyed_bullet_facts(bullet_section_id, plan)
    if cfg.is_bullet_lane:
        plan = {**plan, "facts": slot_facts, "required_fact_ids": [fact["fact_id"] for fact in slot_facts]}
    else:
        payload["companion_bullet_texts"] = "\n".join(
            f"- {fact['fact_id']}: {str(fact.get('claim_text') or '').strip()}" for fact in slot_facts
        )
    payload.update(
        {
            "proof_pool_metadata": meta,
            "canonical_final_evidence_contract": meta,
            "selected_fact_plan": plan,
            "allowed_fact_ids": list(plan.get("required_fact_ids") or []),
            cfg.header_key: employment_header(f"exp_{cfg.role_key}_001"),
        }
    )
    compiled = _prompt_object(_compiled_prompt(cfg, payload), run_id="authority-corpus", prompt_hash="")
    return "\n".join(str(block.content) for block in compiled.prompt_blocks)


def lane_sends_reference_blocks(section_id: str) -> bool:
    """Whether the lane's writer is sent the PA core law and the PRODUCT_SHAPE block.

    False for a lane whose writer is sent only its compiled prompt (the role-episode lanes): neither
    block is in what that writer reads, so neither may teach it a check.
    """
    return not any(
        source.get("kind") == ROLE_EPISODE_COMPILED_PROMPT for source in EXECUTABLE_PROMPT_SOURCES.get(section_id, ())
    )


def _executable_sources_for_section(section_id: str) -> list[dict[str, str]]:
    if section_id in role_episode_writer_lanes():
        return [
            {
                "kind": ROLE_EPISODE_COMPILED_PROMPT,
                "ref": "apps_rg.runtime.sections.role_episode.prompt_compiler._compiled_prompt",
            }
        ]
    shape = section_product_shape(section_id)
    sources: list[dict[str, str]] = [
        {"kind": "yaml_template", "ref": shape.template_ref},
    ]
    if section_id in ("unify_bullets", "ibm_bullets", "unify_narrative"):
        sources.append(
            {
                "kind": "legacy_i0",
                "ref": f"apps_rg.runtime.sections.{section_id}_pa._legacy_i0",
            }
        )
    if section_id in ("unify_bullets", "ibm_bullets", "unify_narrative", "ibm_narrative"):
        sources.append({"kind": "w7_shell_slots", "ref": "apps_rg/prompt_assembly/templates/w7_strategic_tailor_shell_slots.yaml"})
    if section_id == "ibm_narrative":
        # The IBM narrative writer's section I0 is built from the spec at run time (``_i0_from_spec``).
        sources.append({"kind": "legacy_i0", "ref": "apps_rg.runtime.sections.ibm_narrative_pa._i0_from_spec"})
        sources.append(
            {
                "kind": "yaml_section_spec",
                "ref": "apps_rg/prompt_assembly/templates/ibm_position_narrative_v1.yaml",
            }
        )
    if section_id == "competencies":
        sources.append(
            {
                "kind": "pa_u0_snippet",
                "ref": "apps_rg.runtime.sections.competencies_pa.build_competencies_assembly_input",
            }
        )
    if section_id == "headline":
        sources.append(
            {
                "kind": "pa_u0_snippet",
                "ref": "apps_rg.runtime.sections.headline_pa.build_headline_assembly_input",
            }
        )
    if section_id == "executive_summary":
        # The YAML template's system prompt holds SSOT slots ("{taught_judge_checks_rule}"); the writer is
        # sent it with every slot filled, so the audit reads the filled text.
        sources.append(
            {
                "kind": RENDERED_SYSTEM_PROMPT,
                "ref": "apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate.render_v2_system_prompt",
            }
        )
    return sources


EXECUTABLE_PROMPT_SOURCES: dict[str, list[dict[str, str]]] = {
    section_id: _executable_sources_for_section(section_id) for section_id in GENERATED_LANES
}


def _rendered_system_prompt_corpus(ref: str) -> str:
    """The system prompt a template-driven writer is sent: the lane's own renderer over its template."""
    module_name, _, fn_name = ref.rpartition(".")
    mod = importlib.import_module(module_name)
    return str(getattr(mod, fn_name)(mod.load_v2_prompt_template()))


def _legacy_i0_corpus(section_id: str, ref: str = "") -> str:
    module_name, _, fn_name = str(ref or "").rpartition(".")
    mod = importlib.import_module(module_name or f"apps_rg.runtime.sections.{section_id}_pa")
    fn: Callable[[dict[str, Any]], str] = getattr(mod, fn_name if module_name else "_legacy_i0")
    return fn(_legacy_i0_stub(section_id))


def _executive_summary_extra_corpus() -> str:
    from apps_rg.runtime.sections.executive_summary_pa import format_graph_only_quality_guardrails_block

    parts = [format_graph_only_quality_guardrails_block()]
    scratch = resolve_repo_template_path(
        "apps_rg/prompt_assembly/templates/executive_summary.generate_scratch_v1.yaml"
    )
    if scratch.is_file():
        parts.append(scratch.read_text(encoding="utf-8"))
    return "\n".join(parts)


def _headline_u0_corpus() -> str:
    return _section_corpus_compile_input(
        "headline",
        fact_lines="- bul_unify_001: platform delivery\n",
    )


def _competencies_u0_corpus() -> str:
    return _section_corpus_compile_input(
        "competencies",
        fact_lines="- bul_unify_001: platform delivery\n",
    )


def collect_executable_prompt_corpus(section_id: str) -> str:
    """Concatenate all sources the runtime actually sends to the model for ``section_id``."""
    if section_id not in GENERATED_LANES:
        raise KeyError(f"unknown generated lane: {section_id}")
    parts: list[str] = []
    for source in EXECUTABLE_PROMPT_SOURCES.get(section_id, ()):
        kind = source.get("kind", "")
        ref = str(source.get("ref", "")).strip()
        if not ref:
            continue
        if kind == "yaml_template" or kind == "yaml_section_spec" or kind == "w7_shell_slots":
            path = resolve_repo_template_path(ref)
            if path.is_file():
                parts.append(path.read_text(encoding="utf-8"))
        elif kind == "legacy_i0":
            parts.append(_legacy_i0_corpus(section_id, ref))
        elif kind == ROLE_EPISODE_COMPILED_PROMPT:
            parts.append(_role_episode_compiled_corpus(section_id))
        elif kind == RENDERED_SYSTEM_PROMPT:
            parts.append(_rendered_system_prompt_corpus(ref))
        elif kind == "pa_u0_snippet":
            if section_id == "executive_summary":
                parts.append(_executive_summary_extra_corpus())
            elif section_id == "competencies":
                parts.append(_competencies_u0_corpus())
            elif section_id == "headline":
                parts.append(_headline_u0_corpus())
    return "\n".join(parts)


def assert_p0_lanes_executable_corpus_non_empty() -> None:
    """Smoke: P0 lanes must yield executable prompt text for lockstep alignment."""
    failures: list[str] = []
    for section_id in sorted(P0_ALIGNMENT_LANES):
        corpus = collect_executable_prompt_corpus(section_id)
        if len(corpus.strip()) < 200:
            failures.append(f"{section_id}: executable corpus too short ({len(corpus)} chars)")
    if failures:
        raise AssertionError("; ".join(failures))


def assert_all_generated_lanes_executable_corpus_non_empty(
    *,
    min_chars: int = 200,
) -> None:
    """W4.1 — every ``GENERATED_LANES`` entry must have non-empty executable prompt corpus."""
    failures: list[str] = []
    for section_id in GENERATED_LANES:
        corpus = collect_executable_prompt_corpus(section_id)
        if len(corpus.strip()) < min_chars:
            failures.append(f"{section_id}: executable corpus too short ({len(corpus)} chars)")
        sources = EXECUTABLE_PROMPT_SOURCES.get(section_id) or []
        if not sources:
            failures.append(f"{section_id}: no EXECUTABLE_PROMPT_SOURCES entries")
    if failures:
        raise AssertionError("; ".join(failures))


__all__ = [
    "EXECUTABLE_PROMPT_SOURCES",
    "P0_ALIGNMENT_LANES",
    "ROLE_EPISODE_COMPILED_PROMPT",
    "assert_all_generated_lanes_executable_corpus_non_empty",
    "assert_p0_lanes_executable_corpus_non_empty",
    "collect_executable_prompt_corpus",
    "lane_sends_reference_blocks",
    "resolve_repo_template_path",
    "role_episode_writer_lanes",
]
