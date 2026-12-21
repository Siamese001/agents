"""Prompt ↔ X1D judge rubric lockstep audit for apps_rg generated resume sections.

Ensures PA template / runtime I0 / product-shape blocks teach the same criteria the
X1D judge enforces — complementary to ``section_prompt_drift_audit`` (SSOT shape only)
and ``section_x2_x1d_contract`` (X2 gate vs rubric bounds).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_DISTINCT_MECHANISM_CHECK,
    BULLET_NATURAL_VOICE_CHECK,
    EXEC_SUMMARY_DISTINCT_MECHANISM_CHECK,
    HEADLINE_NATURAL_CLARITY_CHECK,
)
from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.judges.graph_skills_x1d_rubric_contract import (
    FAMILY_MARKER_GROUPS,
    LANE_RUBRIC_MODULES,
    lane_judge_rubric,
)
from apps_rg.runtime.sections.section_product_shape_ssot import (
    SectionProductShape,
    format_product_shape_prompt_block,
    section_product_shape,
)
from apps_rg.runtime.sections.section_prompt_drift_audit import (
    _load_contract,
    _template_paths_for_section,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ALIGNMENT_MATRIX = _REPO_ROOT / "artifacts" / "apps_rg" / "prompt_authority" / "x2_x1d_alignment_matrix.json"
_PA_CORE_LAW = _REPO_ROOT / "apps_rg" / "prompt_assembly" / "pa_core_law_v1.yaml"

# Words that appear in nearly every section prompt. A prompt that merely contains one of them says
# nothing about whether it teaches a judge check, so no concept below may rest on them alone.
GENERIC_PROMPT_TERMS: frozenset[str] = frozenset(
    {
        "proof", "role", "executive", "scale", "metric", "fact", "facts", "allowed", "bullet", "bullets",
        "narrative", "word", "words", "sentence", "concise", "target", "title", "experience", "scope",
        "platform", "voice", "prose", "human", "quality", "evidence", "jd", "targeting", "employer",
        "outcome", "result", "senior", "leader", "resume", "specific", "clear", "label", "domain",
    }
)

# Concept → specific prompt phrasings (OR). Each names an instruction a writer must receive for a
# judge check to be fair; the phrasings are instruction vocabulary, never a bare generic word.
PROMPT_CONCEPTS: dict[str, tuple[str, ...]] = {
    "fact_grounding": (
        r"source_fact", r"claim_ledger", r"allowed_fact", r"verbatim_grounding_anchor",
        r"no fabricat", r"never (?:invent|fabricat)", r"do not invent",
    ),
    "target_not_proof": (
        r"targeting[ _-]only", r"not proof", r"jd.?as.?proof", r"jd_used_as_proof", r"briefing.?as.?proof",
    ),
    "target_emphasis": (
        r"mandate", r"target role", r"jd_targeting", r"jd emphasis", r"emphasis and order", r"targeting brief",
    ),
    # An instruction, never an id: a ``bul_<role>_NNN`` slot id in the fact list names the episode's
    # proof but tells the writer nothing about keeping other episodes out.
    "episode_isolation": (
        r"other employer", r"cross.?employer", r"another employer", r"other (?:career )?episode",
        r"role episode", r"not a candidate employer",
    ),
    "non_duplication": (
        r"distinct", r"non.?duplicate", r"redundan", r"duplicat", r"\brepeat", r"overlap", r"restat",
    ),
    "active_ownership_voice": (
        r"active voice", r"action verb", r"opens? with", r"starts? with", r"opening verb", r"gerund",
        r"first.?person", r"pronoun",
    ),
    "natural_prose": (
        r"spoken", r"noun soup", r"buzzword", r"boilerplate", r"robotic", r"jargon", r"filler",
        r"plain[- ]english", r"readab", r"natural", r"crisp",
    ),
    "length_budget": (r"\d+\s*(?:to|-|–)\s*\d+\s*words", r"\d+\s*words", r"word.?budget", r"one sentence", r"exactly one"),
    "category_structure": (r"categor",),
    "unsupported_domain": (
        r"unsupported", r"unverified", r"stretch", r"absent from (?:the )?(?:allowed|source)", r"only .{0,30}allowed",
    ),
    "seniority_altitude": (
        r"altitude", r"seniority", r"executive (?:remit|scope|level|altitude|sentence|tone)", r"headcount",
        r"span of control", r"leadership scope", r"svp",
    ),
    "anti_clutter": (r"clutter", r"stuffing", r"laundry", r"keyword (?:dump|inventory|list)", r"comma.?(?:stacked|packed)"),
    "mechanism": (r"mechanism",),
    "measured_outcome": (
        r"business (?:outcome|result|impact)", r"measur", r"quantif", r"metric[_ ](?:id|outcome|anchor)",
        r"allowed_metric", r"approved_metric", r"outcome[_ ]ids?", r"outcomes? (?:those|the) facts",
    ),
}

# Judge v3 check id → the concepts the generation prompt must teach (all of them).
# A check id with no entry is itself a violation: map it when the rubric gains it.
DIMENSION_PROMPT_CONCEPTS: dict[str, tuple[str, ...]] = {
    # competencies
    "competency_source_support": ("fact_grounding",),
    "no_unverified_domain_stretch": ("unsupported_domain", "fact_grounding"),
    "target_role_relevance": ("target_emphasis", "seniority_altitude"),
    "non_redundant_category_clarity": ("category_structure", "non_duplication", "anti_clutter"),
    # role-episode bullets
    "episode_fact_grounding": ("fact_grounding", "episode_isolation"),
    "cross_employer_scope_purity": ("episode_isolation",),
    "mandate_relevant_selection": ("target_emphasis", "target_not_proof"),
    BULLET_NATURAL_VOICE_CHECK.check_id: ("active_ownership_voice", "natural_prose"),
    BULLET_DISTINCT_MECHANISM_CHECK.check_id: ("mechanism", "measured_outcome", "non_duplication"),
    # role-episode narratives
    "narrative_episode_grounding": ("fact_grounding", "episode_isolation"),
    "episode_boundary_isolation": ("episode_isolation",),
    "remit_and_mandate_framing": ("target_emphasis", "seniority_altitude"),
    "natural_narrative_flow": ("natural_prose", "length_budget"),
    # executive summary
    "verified_claim_entailment": ("fact_grounding",),
    "proof_boundary_integrity": ("target_not_proof",),
    "executive_altitude_and_scope": ("seniority_altitude", "target_emphasis"),
    "mandate_fit_without_clutter": ("target_emphasis", "anti_clutter"),
    "authentic_human_voice": ("natural_prose",),
    EXEC_SUMMARY_DISTINCT_MECHANISM_CHECK.check_id: ("mechanism", "measured_outcome", "non_duplication"),
    # headline
    "source_fact_grounding": ("fact_grounding",),
    "no_target_as_experience": ("target_not_proof",),
    "target_mandate_alignment": ("target_emphasis",),
    HEADLINE_NATURAL_CLARITY_CHECK.check_id: ("natural_prose", "anti_clutter"),
}


# Product-shape required_all patterns → searchable aliases in prompt and judge corpora.
PRODUCT_SHAPE_ALIGNMENT_ALIASES: dict[str, tuple[str, ...]] = {
    "fit_to_evidence": (r"fit_to_evidence", r"fit to evidence", r"allowed fact", r"proof"),
    "jd_used_as_proof": (r"jd_used_as_proof", r"jd.?as.?proof", r"jd-as-proof", r"JD.*proof"),
    "briefing_used_as_proof": (r"briefing_used_as_proof", r"briefing.?as.?proof", r"briefing-as-proof"),
    "companion_used_as_proof": (r"companion_used_as_proof", r"companion.*proof", r"companion.*not proof"),
    "companion_context_used_as_proof": (
        r"companion_context_used_as_proof",
        r"companion.*not proof",
        r"companion.*targeting",
    ),
    "targeting_only": (r"targeting_only", r"targeting only", r"targeting-only", r"targeting only,"),
    "source_fact_ids": (r"source_fact_ids", r"source_fact_id", r"source fact"),
    "pool_path_count": (r"pool_path", r"sc_paths", r"self[- ]consistency"),
    "bul_unify_": (r"bul_unify_", r"bul_unify"),
    "bul_ibm_": (r"bul_ibm_", r"bul_ibm"),
    "8": (r"\b8\b", r"six to eight", r"6-8", r"6 to 8"),
    "targeting only": (r"targeting only", r"targeting-only", r"targeting_only", r"not proof"),
    "min_selection_score": (r"min_selection_score", r"score floor", r"pool selector"),
}

# Prompt contract field names → how the judge is told the same boundary. Each phrasing states the
# boundary itself ("briefing ... not proof", the packet's ``briefing_is_targeting_context_only``); a
# bare topic word ("briefing", "companion", "targeting", "proof") is not a boundary and never counts.
CONTRACT_FIELD_JUDGE_ALIASES: dict[str, tuple[str, ...]] = {
    "jd_used_as_proof": (
        r"jd.?as.?proof", r"jd_used_as_proof", r"\bjd\b[^\n]{0,60}\bnot proof", r"jd_is_targeting_context_only",
    ),
    "briefing_used_as_proof": (
        r"briefing.?as.?proof", r"briefing_used_as_proof", r"briefing[^\n]{0,60}\bnot proof",
        r"briefing_is_targeting_context_only",
    ),
    "companion_used_as_proof": (
        r"companion_used_as_proof", r"companion[^\n]{0,60}(?:\bnot proof|targeting context|context only)",
        r"companion(?:_context)?_is_targeting_context_only",
    ),
    "companion_context_used_as_proof": (
        r"companion_context_used_as_proof", r"companion[^\n]{0,60}(?:\bnot proof|targeting context|context only)",
        r"companion(?:_context)?_is_targeting_context_only",
    ),
    "targeting_only": (
        r"targeting[_ -]only", r"targeting_context_only", r"targeting_context[^\n]{0,10}\(not proof\)", r"\bnot proof\b",
    ),
    "fit_to_evidence": (r"fit_to_evidence", r"allowed_fact_packet", r"claim_ledger", r"claims_must_be_supported"),
    "source_fact_ids": (r"source_fact", r"claim_ledger", r"allowed_fact_packet"),
}


def judge_prompt_frame(section_id: str, rubric_text: str) -> str:
    """What the section's judge reads besides the candidate: its real packet renderer around ``rubric_text``.

    Replaces a hand-written suffix that carried every alias word, so every judge-side field check
    passed whatever the rubric said, empty included (ADV3-9).
    """
    if section_id == "executive_summary":
        from apps_rg.runtime.judges.executive_summary_judge_packet import render_judge_frame as render_summary_frame

        return render_summary_frame(rubric_text)
    from apps_rg.runtime.judges.grade_only_judge_packet import render_judge_frame

    return render_judge_frame(section_id, rubric_text)


def judge_field_missing(section_id: str, rubric_text: str, field: str) -> bool:
    """True when the judge of ``section_id`` is not told contract field ``field``'s boundary.

    An empty rubric is missing every field: a judge with no rubric grades nothing, whatever its frame says.
    """
    if not rubric_text.strip():
        return True
    return _patterns_missing(judge_prompt_frame(section_id, rubric_text), CONTRACT_FIELD_JUDGE_ALIASES[field])


# Product-shape numeric limits: the prompt corpus must state exactly the value the X2 check enforces,
# read with the writer-contract readers from the constants the writer contract compares against. A
# prompt that only contains the word "words" or the digits "360" somewhere is not a stated limit.
def _numeric_limit_patterns() -> dict[str, tuple[str, Any, int]]:
    from apps_rg.runtime.model_free_preflight.writer_contract import (
        stated_narrative_max_chars,
        stated_narrative_max_words,
    )
    from apps_rg.runtime.sections.section_product_shape_ssot import (
        NARRATIVE_MAX_CHARS,
        NARRATIVE_MAX_WORDS,
        narrative_max_chars_pattern,
        narrative_max_words_pattern,
    )

    return {
        narrative_max_words_pattern(): ("narrative_max_words", stated_narrative_max_words, NARRATIVE_MAX_WORDS),
        narrative_max_chars_pattern(): ("narrative_max_chars", stated_narrative_max_chars, NARRATIVE_MAX_CHARS),
    }


def stated_limit_mismatch(prompt_text: str, pattern: str) -> tuple[str, frozenset[str], int] | None:
    """(limit, stated values, enforced value) when ``pattern`` is a numeric limit the prompt does not
    state exactly; None when it states only the enforced value or ``pattern`` is not a numeric limit."""
    spec = _numeric_limit_patterns().get(pattern)
    if spec is None:
        return None
    limit, reader, enforced = spec
    stated = frozenset(reader(prompt_text))
    return None if stated == {str(enforced)} else (limit, stated, enforced)

# Extra aliases when scanning generation prompts (rubrics use dimension ids).
_PROMPT_MARKER_EXTRA: dict[str, tuple[str, ...]] = {
    "immediate_call_conviction": (r"immediate", r"hiring committee", r"executive", r"scale", r"hook"),
    "spoken_executive_authenticity": (r"spoken", r"boardroom", r"bridge crutch", r"noun soup", r"third.?person"),
    "differentiated_edge": (r"differentiator", r"proof", r"metric", r"scale", r"platform"),
    "six_second_scannability": (r"six.?second", r"520", r"980", r"4 to 5", r"varied sentence"),
    "strategic_mandate_resonance": (r"mandate", r"targeting", r"JD", r"briefing", r"role"),
    "factual_truth_and_non_exaggeration": (r"source_fact", r"claim_ledger", r"allowed", r"proof", r"NO FABRICATION"),
    "factual_support": ("claim_ledger", "proof", "ground truth", "NO FABRICATION", "source_fact"),
    "jd-as-proof": ("jd as proof", "jd-as-proof", "targeting only", "not proof", "JD"),
    "keyword": ("keyword", "stuffing", "ATS"),
}

# Marker groups that apply only to judge rubrics (output schema), not generation prompts.
_JUDGE_ONLY_MARKER_PREFIXES = ("decisive_failure", "[critical")


@dataclass(frozen=True)
class PromptJudgeViolation:
    section_id: str
    kind: str
    detail: str
    path: str = ""


def _lane_family(section_id: str) -> str:
    for family, lane, _mod in LANE_RUBRIC_MODULES:
        if lane == section_id:
            return family
    return section_id


def _alignment_row(section_id: str) -> dict[str, Any]:
    if not _ALIGNMENT_MATRIX.is_file():
        return {}
    data = json.loads(_ALIGNMENT_MATRIX.read_text(encoding="utf-8"))
    for row in data.get("sections") or []:
        if isinstance(row, dict) and row.get("section_id") == section_id:
            return row
    return {}


def generic_only_concepts() -> list[str]:
    """Concepts any of whose phrasings is a bare generic word (so it would match nearly any prompt)."""
    bad: list[str] = []
    for concept, patterns in PROMPT_CONCEPTS.items():
        if any(pattern.strip("\\b").lower() in GENERIC_PROMPT_TERMS for pattern in patterns):
            bad.append(concept)
    return bad


def missing_dimension_concepts(prompt_text: str, dimension_id: str) -> tuple[str, ...] | None:
    """The concepts a check needs that the prompt never teaches; None when the check is unmapped."""
    concepts = DIMENSION_PROMPT_CONCEPTS.get(dimension_id)
    if concepts is None:
        return None
    return tuple(
        concept
        for concept in concepts
        if not any(re.search(pattern, prompt_text, re.IGNORECASE) for pattern in PROMPT_CONCEPTS[concept])
    )


def extract_rubric_dimensions(rubric: str) -> tuple[str, ...]:
    """Check ids of a judge rubric, in order, once each.

    Reads the Judge v3 ``CHECKS:`` block (``- check_id: question``) and the older
    ``- id [CRITICAL|WEIGHTED]`` and ``1. id:`` layouts.
    """
    found: list[str] = []
    for block in re.findall(r"^\s*CHECKS:\s*\n((?:\s*-\s*[a-z][a-z0-9_]*\s*:.*\n?)+)", rubric, flags=re.MULTILINE):
        found.extend(re.findall(r"^\s*-\s*([a-z][a-z0-9_]*)\s*:", block, flags=re.MULTILINE))
    found.extend(re.findall(r"^\s*-\s*([\w]+)\s*\[(?:CRITICAL|WEIGHTED)\b", rubric, flags=re.MULTILINE))
    if not found:
        found.extend(re.findall(r"^\s*\d+\.\s*([\w]+):", rubric, flags=re.MULTILINE))
    return tuple(dict.fromkeys(found))


def _load_judge_rubrics(section_id: str) -> tuple[str, ...]:
    """The rubric the section's judge runner hands its renderer, and nothing else.

    Module constants the runner never renders (other ``*_RUBRIC`` names, the summary packet's
    instruction text) are not read here: an audit that read them could pass on text the judge
    never sees. Instructions the judge does see arrive through ``judge_prompt_frame``.
    """
    texts = [
        lane_judge_rubric(lane, mod_path)
        for _family, lane, mod_path in LANE_RUBRIC_MODULES
        if lane == section_id
    ]
    return tuple(text for text in texts if text)


def _append_pa_runtime_snippet(section_id: str, parts: list[str]) -> None:
    """Include runtime I0 bodies that are not fully duplicated in YAML specs.

    Role headers are the base resume's entries (employer, title, location, dates), never restated.
    """
    from apps_rg.runtime.base_resume_employment import employment_header

    if section_id == "unify_bullets":
        from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0

        parts.append(
            _legacy_i0(
                {
                    "unify_header": employment_header("exp_unify_001"),
                    "selected_fact_plan": {"facts": [{"fact_id": "bul_unify_001", "claim_text": "x"}]},
                }
            )
        )
    elif section_id == "ibm_bullets":
        from apps_rg.runtime.sections.ibm_bullets_pa import _legacy_i0

        parts.append(
            _legacy_i0(
                {
                    "ibm_header": employment_header("exp_ibm_001"),
                    "selected_fact_plan": {"facts": [{"fact_id": "bul_ibm_001", "claim_text": "x"}]},
                }
            )
        )
    elif section_id == "unify_narrative":
        from apps_rg.runtime.sections.unify_narrative_pa import _legacy_i0

        parts.append(
            _legacy_i0(
                {
                    "unify_header": employment_header("exp_unify_001"),
                    "finalized_unify_bullets": [{"bullet_text": "Platform scale outcome."}],
                }
            )
        )


def collect_section_prompt_corpus(section_id: str) -> str:
    """Prompt corpus for lockstep — prefers W4 executable authority manifest when available."""
    parts: list[str] = [format_product_shape_prompt_block(section_id)]
    if section_id in GENERATED_LANES:
        from apps_rg.runtime.sections.section_prompt_authority_ssot import (
            collect_executable_prompt_corpus,
            lane_sends_reference_blocks,
        )

        try:
            executable = collect_executable_prompt_corpus(section_id)
        except (KeyError, FileNotFoundError, ValueError):  # guardian: allow-default-fallback -- P2 burndown: fail-soft optional boundary
            executable = ""
        if len(executable.strip()) >= 200:
            # Only text the writer is sent counts: a role-episode writer gets its compiled prompt alone,
            # without the PRODUCT_SHAPE block or the PA core law.
            if not lane_sends_reference_blocks(section_id):
                return executable
            if _PA_CORE_LAW.is_file():
                parts.append(_PA_CORE_LAW.read_text(encoding="utf-8"))
            parts.append(executable)
            return "\n".join(parts)
    shape = section_product_shape(section_id)
    for path in _template_paths_for_section(shape):
        parts.append(path.read_text(encoding="utf-8"))
    if _PA_CORE_LAW.is_file():
        parts.append(_PA_CORE_LAW.read_text(encoding="utf-8"))
    _append_pa_runtime_snippet(section_id, parts)
    if section_id == "executive_summary":
        tmpl = _REPO_ROOT / "apps_rg/prompt_assembly/templates/executive_summary_v2.yaml"
        if tmpl.is_file():
            parts.append(tmpl.read_text(encoding="utf-8"))
    return "\n".join(parts)


def collect_section_judge_corpus(section_id: str) -> str:
    return "\n\n".join(_load_judge_rubrics(section_id))


def _prompt_marker_groups(lane_family: str) -> tuple[tuple[str, ...], ...]:
    groups = FAMILY_MARKER_GROUPS.get(lane_family, FAMILY_MARKER_GROUPS["executive_summary"])
    return tuple(
        aliases
        for aliases in groups
        if not any(aliases[0].startswith(prefix) for prefix in _JUDGE_ONLY_MARKER_PREFIXES)
    )


def _markers_missing(text: str, *, lane_family: str, for_prompt: bool) -> list[str]:
    lower = text.lower()
    groups = (
        _prompt_marker_groups(lane_family)
        if for_prompt
        else FAMILY_MARKER_GROUPS.get(lane_family, FAMILY_MARKER_GROUPS["executive_summary"])
    )
    missing: list[str] = []
    for idx, aliases in enumerate(groups):
        expanded = list(aliases)
        if for_prompt:
            for alias in aliases:
                expanded.extend(_PROMPT_MARKER_EXTRA.get(alias, ()))
        if not any(alias.lower() in lower for alias in expanded):
            missing.append(f"group_{idx}:{aliases[0]}")
    return missing


def _patterns_missing(text: str, patterns: tuple[str, ...]) -> bool:
    return not any(re.search(p, text, re.IGNORECASE) for p in patterns)


def _product_shape_patterns(pattern: str) -> tuple[str, ...]:
    if pattern in PRODUCT_SHAPE_ALIGNMENT_ALIASES:
        return PRODUCT_SHAPE_ALIGNMENT_ALIASES[pattern]
    # Regex patterns from SSOT (e.g. HEAVY:\s*2) pass through as-is.
    return (pattern,)


def audit_contract_judge_refs(shape: SectionProductShape) -> list[PromptJudgeViolation]:
    out: list[PromptJudgeViolation] = []
    contract = _load_contract(shape.section_id)
    contract_ref = str(contract.get("x1d_judge_profile_ref") or "").strip()
    row = _alignment_row(shape.section_id)
    matrix_ref = str(row.get("x1d_judge_profile_ref") or "").strip()
    if matrix_ref and contract_ref and contract_ref != matrix_ref:
        out.append(
            PromptJudgeViolation(
                shape.section_id,
                "contract_matrix_judge_ref_mismatch",
                f"contract={contract_ref!r} matrix={matrix_ref!r}",
                "section_prompt_contracts",
            )
        )
    expected_mod = None
    for _fam, lane, mod_path in LANE_RUBRIC_MODULES:
        if lane == shape.section_id:
            expected_mod = mod_path.replace(".", "/") + ".py"
            break
    if expected_mod and matrix_ref and matrix_ref != expected_mod:
        out.append(
            PromptJudgeViolation(
                shape.section_id,
                "matrix_lane_rubric_module_mismatch",
                f"matrix={matrix_ref!r} lane_registry={expected_mod!r}",
                str(_ALIGNMENT_MATRIX),
            )
        )
    return out


def audit_section_prompt_judge_alignment(shape: SectionProductShape) -> list[PromptJudgeViolation]:
    violations: list[PromptJudgeViolation] = []
    violations.extend(audit_contract_judge_refs(shape))

    # The judge-visible evidence block is source data the writer chooses from, not taught rules: a
    # statement that happens to say "mechanism" or "role episode" must not satisfy a taught-rule marker.
    from apps_rg.runtime.judges.judge_evidence_statements import without_judge_evidence_blocks

    prompt_text = without_judge_evidence_blocks(collect_section_prompt_corpus(shape.section_id))
    rubric_text = collect_section_judge_corpus(shape.section_id)
    if not rubric_text.strip():
        violations.append(
            PromptJudgeViolation(
                shape.section_id,
                "judge_rubric_missing",
                "no X1D rubric text loaded for section",
                "apps_rg/runtime/judges",
            )
        )
        return violations
    # Every judge-side check reads the prompt the judge is sent (its real packet renderer around the
    # rubric), never module text the renderer leaves out.
    judge_text = judge_prompt_frame(shape.section_id, rubric_text)

    family = _lane_family(shape.section_id)
    missing_prompt_markers = _markers_missing(prompt_text, lane_family=family, for_prompt=True)
    if missing_prompt_markers:
        violations.append(
            PromptJudgeViolation(
                shape.section_id,
                "family_marker_missing_prompt",
                f"{family} markers absent in prompt: {missing_prompt_markers}",
                "FAMILY_MARKER_GROUPS",
            )
        )
    missing_judge_markers = _markers_missing(judge_text, lane_family=family, for_prompt=False)
    if missing_judge_markers:
        violations.append(
            PromptJudgeViolation(
                shape.section_id,
                "family_marker_missing_judge",
                f"{family} markers absent in judge: {missing_judge_markers}",
                "FAMILY_MARKER_GROUPS",
            )
        )

    dimensions = extract_rubric_dimensions(judge_text)
    if not dimensions:
        violations.append(
            PromptJudgeViolation(
                shape.section_id,
                "judge_dimensions_unparsed",
                "no check id could be read from the judge rubric, so no dimension was audited",
                "apps_rg/runtime/judges",
            )
        )
    for dim in dimensions:
        missing = missing_dimension_concepts(prompt_text, dim)
        if missing is None:
            violations.append(
                PromptJudgeViolation(
                    shape.section_id,
                    "judge_dimension_unmapped",
                    f"judge check {dim!r} has no DIMENSION_PROMPT_CONCEPTS entry naming what the prompt must teach",
                    "section_prompt_judge_alignment.DIMENSION_PROMPT_CONCEPTS",
                )
            )
        elif missing:
            violations.append(
                PromptJudgeViolation(
                    shape.section_id,
                    "judge_dimension_missing_in_prompt",
                    f"judge check {dim!r}: the prompt never teaches {list(missing)}",
                    shape.template_ref,
                )
            )

    numeric_limits = _numeric_limit_patterns()
    for pattern in shape.required_all_text_patterns:
        if pattern in numeric_limits:
            mismatch = stated_limit_mismatch(prompt_text, pattern)
            if mismatch is not None:
                limit, stated, enforced = mismatch
                violations.append(
                    PromptJudgeViolation(
                        shape.section_id,
                        "product_shape_limit_mismatch_in_prompt",
                        f"{limit}: the prompt states {sorted(stated) or 'nothing'}; the check enforces {enforced}",
                        shape.template_ref,
                    )
                )
            continue
        prompt_aliases = _product_shape_patterns(pattern)
        if _patterns_missing(prompt_text, prompt_aliases):
            violations.append(
                PromptJudgeViolation(
                    shape.section_id,
                    "product_shape_required_missing_in_prompt",
                    f"required_all /{pattern}/ not in prompt corpus (aliases={prompt_aliases})",
                    shape.template_ref,
                )
            )
        # Under Clean-Slate Judge v3 Two-Stage Separation, Stage A deterministic
        # shape/count bounds live in X2/preflight_lint rather than Stage B judge prompts;
        # only semantic proof-boundary contract fields are checked in judge corpus.
        if pattern in CONTRACT_FIELD_JUDGE_ALIASES:
            judge_aliases = CONTRACT_FIELD_JUDGE_ALIASES[pattern]
            if judge_field_missing(shape.section_id, rubric_text, pattern):
                violations.append(
                    PromptJudgeViolation(
                        shape.section_id,
                        "product_shape_required_missing_in_judge",
                        f"required_all /{pattern}/ not in judge rubric (aliases={judge_aliases})",
                        "x1d_judge",
                    )
                )

    return violations


def audit_all_generated_sections_prompt_judge() -> list[PromptJudgeViolation]:
    out: list[PromptJudgeViolation] = []
    for section_id in GENERATED_LANES:
        out.extend(audit_section_prompt_judge_alignment(section_product_shape(section_id)))
    return out


def assert_all_sections_prompt_judge_lockstep() -> None:
    violations = audit_all_generated_sections_prompt_judge()
    if violations:
        lines = "\n".join(f"  [{v.section_id}:{v.kind}] {v.detail} ({v.path})" for v in violations)
        raise AssertionError(f"prompt/judge alignment drift:\n{lines}")


__all__ = [
    "DIMENSION_PROMPT_CONCEPTS",
    "GENERIC_PROMPT_TERMS",
    "PROMPT_CONCEPTS",
    "PromptJudgeViolation",
    "assert_all_sections_prompt_judge_lockstep",
    "audit_all_generated_sections_prompt_judge",
    "audit_section_prompt_judge_alignment",
    "collect_section_judge_corpus",
    "collect_section_prompt_corpus",
    "extract_rubric_dimensions",
    "generic_only_concepts",
    "judge_field_missing",
    "judge_prompt_frame",
    "missing_dimension_concepts",
    "stated_limit_mismatch",
]
