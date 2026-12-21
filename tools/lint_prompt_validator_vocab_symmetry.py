#!/usr/bin/env python3
"""Prompt-to-Validator Shared Vocabulary Symmetry Linter (INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY).

Prevents prompt-vs-validator Catch-22 retry loops across apps_rg by enforcing:
1. Canonical SSOT existence at resume_graph_engine/src/apps_rg/runtime/contracts/prompt_validator_vocab_ssot.py.
2. Every noun in HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS matches HEADLINE_EXECUTIVE_ABSTRACTION_RE.
3. Every recommended phrase in headline_pa._ALLOCATION_ROOT_COMPACT_PHRASES matches
   HEADLINE_EXECUTIVE_ABSTRACTION_RE, stays <= 3 words, and avoids HEADLINE_FORBIDDEN_PLUMBING_LABELS.
4. sanitize_allocated_skill_concept_hint(sid) across every skill_id in master_skills_arsenal_ledger.json
   produces zero COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS substrings.
5. Mandatory prompt producers and X2 validators import from prompt_validator_vocab_ssot without
   shadowing canonical regexes or frozenset lexicons locally.
6. Numeric drift: no runtime prompt string states a cosine ceiling or a word band as a literal, and no
   call or threshold dict passes a literal ``max_*cosine``, and no prompt states a literal participial
   cap (they render the check's own constant through
   runtime/contracts/writer_limits_ssot.py or section_product_shape_ssot), and every headline signal-floor
   word the prompt offers passes the headline gate that enforces the floor.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Sequence

SSOT_REL_PATH = "resume_graph_engine/src/apps_rg/runtime/contracts/prompt_validator_vocab_ssot.py"
SSOT_MODULE_IMPORT = "apps_rg.runtime.contracts.prompt_validator_vocab_ssot"
ARSENAL_LEDGER_REL_PATH = "resume_graph_engine/src/apps_rg/fact_inventory/master_skills_arsenal_ledger.json"
HEADLINE_PA_REL_PATH = "resume_graph_engine/src/apps_rg/runtime/sections/headline_pa.py"

MANDATORY_CONSUMER_IMPORTS: dict[str, tuple[str, ...]] = {
    "resume_graph_engine/src/apps_rg/runtime/sections/headline_pa.py": (
        "HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS",
        "HEADLINE_FORBIDDEN_PLUMBING_LABELS",
        "headline_pillar_contract_block",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/headline_v2/x2_invariants.py": (
        "HEADLINE_PILLAR_MAX_WORDS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/executive_summary_v2/prompt_and_generate.py": (
        "executive_summary_s1_opener_rule",
        "executive_summary_sentence_opener_rule",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/executive_summary_v2/x2_invariants.py": (
        "executive_summary_sentence_human_agency",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/headline_v2/blind_judge_and_loop.py": (
        "headline_pillar_revision_rule",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/competencies_pa.py": (
        "COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS",
        "sanitize_allocated_skill_concept_hint",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/ExecutiveVoiceRepairAgent.py": (
        "APPROVED_HEADLINE_SENIORITY_PREFIXES",
        "COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS",
        "COMPETENCY_INTERNAL_NAME_RULE",
        "COMPETENCY_SIBLING_PHRASE_RULE",
        "COMPETENCY_TERM_EVIDENCE_RULE",
        "HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS",
        "headline_pillar_revision_rule",
    ),
    # The first-draft Skills writer table and the unit rewrite prompt state one term-wording contract.
    "resume_graph_engine/src/apps_rg/runtime/sections/competency_term_slots.py": (
        "COMPETENCY_INTERNAL_NAME_RULE",
        "COMPETENCY_SIBLING_PHRASE_RULE",
        "COMPETENCY_TERM_EVIDENCE_RULE",
    ),
    # The Skills X2 sibling-phrase gate enforces the phrase definition and cap the writer is told.
    "resume_graph_engine/src/apps_rg/runtime/validators/competencies_x2.py": (
        "COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES",
        "competency_shared_qualifying_phrases",
    ),
    "resume_graph_engine/src/apps_rg/runtime/validators/headline_x2.py": (
        "APPROVED_HEADLINE_SENIORITY_PREFIXES",
        "HEADLINE_EXECUTIVE_ABSTRACTION_RE",
        "HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/validators/bullet_quality_floor_x2.py": (
        "EXPERIENCE_STRONG_ACTION_VERBS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/validators/narrative_quality_x2.py": (
        "NARRATIVE_AUTHORITY_SIGNALS",
        "NARRATIVE_STRONG_VERBS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/role_narrative_v2/prompt_and_generate.py": (
        "NARRATIVE_AUTHORITY_SIGNALS",
        "NARRATIVE_STRONG_VERBS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/headline_v2/prompt_and_generate.py": (
        "APPROVED_HEADLINE_SENIORITY_PREFIXES",
        "HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS",
        "HEADLINE_EXECUTIVE_ABSTRACTION_RE",
        "HEADLINE_FORBIDDEN_PLUMBING_LABELS",
    ),
    # Every bullet and role-episode narrative writer states the judge checks it is taught, and the
    # judge contract refuses a judge profile that stops asking one of them: one constant per check.
    "resume_graph_engine/src/apps_rg/runtime/sections/role_episode/prompt_compiler.py": (
        "EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS",
        "ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS",
        "taught_judge_checks_rule",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/unify_bullets_pa.py": (
        "EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS",
        "taught_judge_checks_rule",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/ibm_bullets_pa.py": (
        "EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS",
        "taught_judge_checks_rule",
    ),
    "resume_graph_engine/src/apps_rg/runtime/judges/writer_taught_judge_checks.py": (
        "EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS",
        "ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/judges/role_episode_x1d.py": (
        "EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS",
        "ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/sections/section_prompt_judge_alignment.py": (
        "BULLET_DISTINCT_MECHANISM_CHECK",
        "BULLET_NATURAL_VOICE_CHECK",
    ),
}

FORBIDDEN_LOCAL_CALL_SHADOWS: dict[str, tuple[str, ...]] = {
    "resume_graph_engine/src/apps_rg/runtime/sections/executive_summary_v2/x2_invariants.py": (
        "_INANIMATE_OPENER_RE",
        "_HUMAN_ROLE_NOUN_RE",
        "_ACTIVE_HUMAN_LEAD_VERBS",
        "_PREP_LEAD_STARTERS",
    ),
    "resume_graph_engine/src/apps_rg/runtime/validators/headline_x2.py": ("_EXECUTIVE_ABSTRACTION_RE",),
    "resume_graph_engine/src/apps_rg/runtime/validators/bullet_quality_floor_x2.py": ("STRONG_ACTION_VERBS",),
    "resume_graph_engine/src/apps_rg/runtime/validators/narrative_quality_x2.py": (
        "NARRATIVE_STRONG_VERBS",
        "NARRATIVE_AUTHORITY_SIGNALS",
    ),
}


def _load_ssot_module(ssot_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("_apps_rg_prompt_validator_vocab_ssot", ssot_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {ssot_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _extract_dict_str_values(tree: ast.AST, target_name: str) -> dict[str, str]:
    extracted: dict[str, str] = {}
    for node in ast.walk(tree):
        dict_node: ast.Dict | None = None
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == target_name for t in node.targets) and isinstance(
                node.value, ast.Dict
            ):
                dict_node = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == target_name and isinstance(node.value, ast.Dict):
                dict_node = node.value
        if dict_node is not None:
            for k_node, v_node in zip(dict_node.keys, dict_node.values):
                if (
                    isinstance(k_node, ast.Constant)
                    and isinstance(k_node.value, str)
                    and isinstance(v_node, ast.Constant)
                    and isinstance(v_node.value, str)
                ):
                    extracted[k_node.value] = v_node.value
    return extracted


def _collect_ssot_imports_and_shadows(
    tree: ast.AST,
    forbidden_call_targets: tuple[str, ...],
) -> tuple[set[str], list[str]]:
    imported_names: set[str] = set()
    shadowed: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == SSOT_MODULE_IMPORT:
            for alias in node.names:
                imported_names.add(alias.name)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id in forbidden_call_targets:
                    shadowed.append(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call):
            if isinstance(node.target, ast.Name) and node.target.id in forbidden_call_targets:
                shadowed.append(node.target.id)
    return imported_names, shadowed


def audit_prompt_validator_vocab_symmetry(repo_root: Path) -> list[str]:
    """Return deterministic violation messages (empty list == PASS)."""
    violations: list[str] = []
    ssot_path = repo_root / SSOT_REL_PATH
    if not ssot_path.is_file():
        return [f"[Vocab Symmetry] Missing canonical SSOT module: {SSOT_REL_PATH}"]

    try:
        ssot = _load_ssot_module(ssot_path)
    except Exception as exc:  # guardian: allow-broad-exception -- syntax/import failure reported as deterministic lint violation
        return [f"[Vocab Symmetry] Failed to import {SSOT_REL_PATH}: {exc}"]

    nouns: tuple[str, ...] = tuple(getattr(ssot, "HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS", ()))
    abs_re: re.Pattern[str] | None = getattr(ssot, "HEADLINE_EXECUTIVE_ABSTRACTION_RE", None)
    forbidden_plumbing = {
        str(x).strip().lower() for x in getattr(ssot, "HEADLINE_FORBIDDEN_PLUMBING_LABELS", ())
    }
    forbidden_cred = {
        str(x).strip().lower() for x in getattr(ssot, "COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS", ())
    }
    sanitize_fn = getattr(ssot, "sanitize_allocated_skill_concept_hint", None)

    if not nouns or abs_re is None:
        violations.append(
            f"[Vocab Symmetry] {SSOT_REL_PATH}: HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS or HEADLINE_EXECUTIVE_ABSTRACTION_RE missing."
        )
    else:
        for noun in nouns:
            if not abs_re.search(noun):
                violations.append(
                    f"[Vocab Symmetry] Headline prompt noun {noun!r} is NOT accepted by HEADLINE_EXECUTIVE_ABSTRACTION_RE."
                )
            if noun.strip().lower() in forbidden_plumbing:
                violations.append(
                    f"[Vocab Symmetry] Headline prompt noun {noun!r} collides with HEADLINE_FORBIDDEN_PLUMBING_LABELS."
                )

    headline_pa_path = repo_root / HEADLINE_PA_REL_PATH
    if headline_pa_path.is_file() and abs_re is not None:
        pa_tree = ast.parse(headline_pa_path.read_text(encoding="utf-8"), filename=HEADLINE_PA_REL_PATH)
        root_phrases = _extract_dict_str_values(pa_tree, "_ALLOCATION_ROOT_COMPACT_PHRASES")
        for root_id, phrase in sorted(root_phrases.items()):
            wc = len(phrase.split())
            if wc > 3:
                violations.append(
                    f"[Vocab Symmetry] {HEADLINE_PA_REL_PATH}: {root_id} phrase {phrase!r} exceeds 3-word compact cap ({wc} words)."
                )
            if not abs_re.search(phrase):
                violations.append(
                    f"[Vocab Symmetry] {HEADLINE_PA_REL_PATH}: {root_id} phrase {phrase!r} fails HEADLINE_EXECUTIVE_ABSTRACTION_RE."
                )
            if phrase.strip().lower() in forbidden_plumbing:
                violations.append(
                    f"[Vocab Symmetry] {HEADLINE_PA_REL_PATH}: {root_id} phrase {phrase!r} is in HEADLINE_FORBIDDEN_PLUMBING_LABELS."
                )

    ledger_path = repo_root / ARSENAL_LEDGER_REL_PATH
    if ledger_path.is_file() and callable(sanitize_fn):
        ledger_data: dict[str, Any] = json.loads(ledger_path.read_text(encoding="utf-8"))
        skill_ids: set[str] = set()
        for row in ledger_data.get("skill_rows") or []:
            if isinstance(row, dict) and str(row.get("skill_id") or "").strip():
                skill_ids.add(str(row["skill_id"]).strip())
        for node in ledger_data.get("graph_nodes") or []:
            if isinstance(node, dict):
                nid = str(node.get("node_id") or node.get("skill_id") or "").strip()
                if nid.startswith("skill"):
                    skill_ids.add(nid)
        for sid in sorted(skill_ids):
            hint = str(sanitize_fn(sid)).lower()
            hint_tokens = set(re.findall(r"[a-z0-9]+", hint))
            leaked = sorted(hint_tokens & forbidden_cred)
            if leaked:
                violations.append(
                    f"[Vocab Symmetry] Skill concept hint for {sid!r} -> {hint!r} leaks forbidden credential tokens {leaked}."
                )

    for rel_path, expected_symbols in sorted(MANDATORY_CONSUMER_IMPORTS.items()):
        c_path = repo_root / rel_path
        if not c_path.is_file():
            violations.append(f"[Vocab Symmetry] Missing expected consumer module: {rel_path}")
            continue
        c_tree = ast.parse(c_path.read_text(encoding="utf-8"), filename=rel_path)
        imported, shadows = _collect_ssot_imports_and_shadows(
            c_tree,
            FORBIDDEN_LOCAL_CALL_SHADOWS.get(rel_path, ()),
        )
        missing = [sym for sym in expected_symbols if sym not in imported]
        if missing:
            violations.append(
                f"[Vocab Symmetry] {rel_path} must import {missing} from {SSOT_MODULE_IMPORT}."
            )
        for sh in shadows:
            violations.append(
                f"[Vocab Symmetry] {rel_path} locally redefines {sh} via Call instead of binding {SSOT_MODULE_IMPORT}."
            )

    # Bilateral check: outreach_engine spam trigger SSOT & SpamTriggerValidator symmetry
    outreach_spam_ssot = repo_root / "outreach_engine" / "config" / "spam_trigger_phrases.py"
    outreach_lexical = repo_root / "outreach_engine" / "src" / "apps_lic" / "domain" / "validators_pkg" / "lexical_and_style.py"
    if outreach_spam_ssot.is_file() and outreach_lexical.is_file():
        try:
            spam_mod = _load_ssot_module(outreach_spam_ssot)
            spam_map = getattr(spam_mod, "SPAM_TRIGGER_PHRASES", {})
            if not isinstance(spam_map, dict) or not spam_map:
                violations.append("[Vocab Symmetry] outreach_engine/config/spam_trigger_phrases.py missing SPAM_TRIGGER_PHRASES.")
            lex_tree = ast.parse(outreach_lexical.read_text(encoding="utf-8"), filename=str(outreach_lexical))
            lex_defs = {n.name for n in ast.walk(lex_tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
            if "_load_canonical_spam_phrases" not in lex_defs or "SpamTriggerValidator" not in lex_defs:
                violations.append(
                    "[Vocab Symmetry] outreach_engine lexical_and_style.py must bind _load_canonical_spam_phrases and SpamTriggerValidator."
                )
            lex_literals = {
                n.value for n in ast.walk(lex_tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            }
            if "spam_trigger_phrases.py" not in lex_literals:
                violations.append(
                    "[Vocab Symmetry] outreach_engine lexical_and_style.py does not load config/spam_trigger_phrases.py SSOT."
                )
        except Exception as exc:  # guardian: allow-broad-exception -- report bilateral symmetry failure deterministically
            violations.append(f"[Vocab Symmetry] Failed outreach_engine symmetry check: {exc}")

    violations.extend(audit_writer_limit_literals(repo_root))
    violations.extend(audit_headline_signal_floor_words(ssot))
    return violations


RUNTIME_REL_PATH = "resume_graph_engine/src/apps_rg/runtime"
# The modules that own a limit (the policy loader, its dataclass defaults) and the preflight, whose
# docstrings and readers quote the drift it detects.
LIMIT_OWNER_EXCLUDES: tuple[str, ...] = ("model_free_preflight/", "quality/overlap_engine.py")
_COSINE_CEILING_LITERAL_RE = re.compile(r"cosine[^.;\n]{0,70}?(?:<=|≤|<|at most|below|under)\s*0?\.\d+", re.IGNORECASE)
_WORD_BAND_LITERAL_RE = re.compile(r"\b\d{2}\s*(?:-|–|to)\s*\d{2}\s*words\b", re.IGNORECASE)
_GERUND_CAP_LITERAL_RE = re.compile(r"\b\d+\s*participial|\b\d+\+\s*'-ing'", re.IGNORECASE)


def _docstring_constant_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                ids.add(id(first.value))
    return ids


def _is_number(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


def audit_writer_limit_literals(repo_root: Path) -> list[str]:
    """Literal cosine ceilings and word bands in runtime code (numeric prompt-to-check drift)."""
    violations: list[str] = []
    runtime_root = repo_root / RUNTIME_REL_PATH
    if not runtime_root.is_dir():
        return violations
    for path in sorted(runtime_root.rglob("*.py")):
        rel = path.relative_to(runtime_root).as_posix()
        if rel.startswith(LIMIT_OWNER_EXCLUDES):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            violations.append(f"[Vocab Symmetry] {RUNTIME_REL_PATH}/{rel}: unreadable for the numeric drift scan ({exc}).")
            continue
        docstrings = _docstring_constant_ids(tree)
        where = f"{RUNTIME_REL_PATH}/{rel}"
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                for regex, kind in (
                    (_COSINE_CEILING_LITERAL_RE, "cosine ceiling"),
                    (_WORD_BAND_LITERAL_RE, "word band"),
                    (_GERUND_CAP_LITERAL_RE, "participial cap"),
                ):
                    match = regex.search(node.value)
                    if match:
                        violations.append(
                            f"[Vocab Symmetry] {where}:{node.lineno} states a literal {kind} {match.group(0)!r}; "
                            "render the check's constant (contracts/writer_limits_ssot.py, section_product_shape_ssot)."
                        )
            elif isinstance(node, ast.keyword) and node.arg and node.arg.startswith("max_") and "cosine" in node.arg:
                if _is_number(node.value):
                    violations.append(
                        f"[Vocab Symmetry] {where}:{node.value.lineno} passes a literal {node.arg}={node.value.value!r}; "
                        "read the overlap policy (contracts/writer_limits_ssot.py)."
                    )
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (
                        isinstance(key, ast.Constant)
                        and isinstance(key.value, str)
                        and key.value.startswith("max_")
                        and "cosine" in key.value
                        and _is_number(value)
                    ):
                        violations.append(
                            f"[Vocab Symmetry] {where}:{value.lineno} reports a literal {key.value}={value.value!r}; "
                            "read the overlap policy (contracts/writer_limits_ssot.py)."
                        )
    return violations


def audit_headline_signal_floor_words(ssot: Any) -> list[str]:
    """Every platform/governance floor word the headline prompt offers passes the gate that enforces it.

    ``ssot`` is the vocabulary module under audit (its floor-word tuples); the gate predicates are this
    checkout's own headline gate, imported from the linter's repository ahead of any installed copy.
    """
    src_root = str(Path(__file__).resolve().parents[1] / "resume_graph_engine" / "src")
    if src_root not in sys.path:
        sys.path.insert(0, src_root)
    try:
        from apps_rg.runtime.validators.headline_positioning_x2 import (
            governance_signal_families_matched,
            platform_or_runtime_signal_families_matched,
        )
    except ImportError as exc:
        return [f"[Vocab Symmetry] headline signal-floor check could not import the headline gate: {exc}"]
    violations: list[str] = []
    for name, predicate in (
        ("HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS", platform_or_runtime_signal_families_matched),
        ("HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS", governance_signal_families_matched),
    ):
        for word in getattr(ssot, name, ()):
            if not predicate(str(word)):
                violations.append(
                    f"[Vocab Symmetry] {name} offers {word!r}, which the headline gate does not accept as that signal."
                )
    return violations


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit prompt-to-validator shared vocabulary symmetry across apps_rg."
    )
    parser.add_argument("--repo-root", default=".", help="Repository root directory")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    violations = audit_prompt_validator_vocab_symmetry(repo_root)
    report = {
        "policy_id": "INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY",
        "status": "PASS" if not violations else "FAIL",
        "violation_count": len(violations),
        "violations": violations,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        if violations:
            for v in violations:
                print(v, file=sys.stderr)
        else:
            print("[PASS] INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY: 0 violations.")
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
