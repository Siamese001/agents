"""P10: apps_rg tokenizers read their stopwords from one source (``contracts/stopword_vocab_ssot``).

The W5 re-attack found nine (a closer scan: eleven) independent literal stopword lists with no parity check: plant P10 edited
one and no preflight row moved. Every list is now a named variant of ``ENGLISH_STOPWORDS`` (the
shared function-word list) with its difference declared, and this file fails on a new private list.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from apps_rg.runtime.contracts import stopword_vocab_ssot as ssot
from apps_rg.runtime.contracts.stopword_vocab_ssot import ENGLISH_STOPWORDS, STOPWORD_VARIANTS, StopwordVariant
from infrastructure.types.metric_lexical_primitives import COMMON_LEXICAL_STOPWORDS

_APPS_RG = Path(ssot.__file__).resolve().parents[2]
_CORE_FUNCTION_WORDS = frozenset({"the", "and", "of", "for", "to", "a", "in", "with", "an", "on", "or", "by", "from"})

# Literal word sets that contain function words but are rules, not tokenizer stopwords. Each is read
# by one rule that tests its own meaning; none decides which words of a text are content.
RULE_VOCABULARIES: dict[tuple[str, str], str] = {
    ("runtime/contracts/prompt_validator_vocab_ssot.py", "ROLE_SCOPE_RELATION_LINKS"): (
        "link words that relate a role to a group without leading it (role-scope rule)"
    ),
    ("runtime/contracts/prompt_validator_vocab_ssot.py", "ROLE_SCOPE_GROUP_DETERMINERS"): (
        "determiners between a governing word and its group (role-scope rule)"
    ),
    ("runtime/contracts/prompt_validator_vocab_ssot.py", "PARTICIPIAL_CLAUSE_OPENERS"): (
        "words after which an -ing word opens a clause (gerund rule)"
    ),
    ("runtime/validators/narrative_mechanical_x2.py", "NARRATIVE_FORBIDDEN_LEADIN_PREPOSITIONS"): (
        "prepositions a narrative may not open with (opener rule)"
    ),
}

# Lists in contracts/metric_lexical_primitives.py, which another branch owns while this one lands
# (fix/producer-held-figures-and-brief-identity). They are not edited here; their parity with the one
# source is pinned below, with each one's words outside it declared.
FOREIGN_OWNED_LISTS: dict[str, frozenset[str]] = {
    # Derived there already: the shared list minus short words, plus resume-structure nouns.
    "STOPWORDS": frozenset({"role", "episode", "bundle", "claim", "unit", "section", "slot", "root"}),
    "NARRATIVE_LEDGER_STOPWORDS": frozenset(),
    "CITATION_REPAIR_STOPWORDS": frozenset(),
    "SOURCE_FACT_TOKEN_STOPWORDS": frozenset(
        {"ai", "aws", "cloud", "fact", "gtm", "ibm", "led", "metric", "reb", "skill", "unify"}
    ),
    "SEMANTIC_OVERLAP_STOPWORDS": frozenset(),
    "METRIC_STEM_STOPWORDS": frozenset(),
    "PROOF_FACT_COMPOSITION_CONNECTIVES": frozenset(),
    "MODEL_SURFACE_NON_ANCHOR_TOKENS": frozenset(
        {"built", "created", "delivered", "designed", "directed", "drove", "implemented", "led", "managed", "owned", "scaled"}
    ),
}
_FOREIGN_OWNED_FILE = "runtime/contracts/metric_lexical_primitives.py"
_SSOT_FILE = "runtime/contracts/stopword_vocab_ssot.py"


def _word_literal(node: ast.AST) -> list[str] | None:
    """The words of a set/list/tuple literal of strings (or a ``"a b c".split()`` call), else None."""
    if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        words = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return words if len(words) == len(node.elts) else None
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "split"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        return node.func.value.value.split()
    return None


def _names_by_node(tree: ast.Module) -> dict[int, str]:
    """Literal node id -> the name it is assigned to (module or function scope), for the report."""
    names: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            name = next((t.id for t in targets if isinstance(t, ast.Name)), None)
            if name:
                for sub in ast.walk(node.value):
                    names[id(sub)] = name
    return names


def private_stopword_lists(root: Path = _APPS_RG) -> list[tuple[str, str, int, tuple[str, ...]]]:
    """(file, name, line, core words) for every literal that looks like a stopword list."""
    found: list[tuple[str, str, int, tuple[str, ...]]] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == _SSOT_FILE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = _names_by_node(tree)
        for node in ast.walk(tree):
            words = _word_literal(node)
            if not words or len(words) < 4:
                continue
            core = tuple(sorted(_CORE_FUNCTION_WORDS & set(words)))
            if len(core) >= 3:
                found.append((rel, names.get(id(node), f"<line {node.lineno}>"), node.lineno, core))
    return found


def test_no_private_stopword_list_outside_the_one_source() -> None:
    unexpected = [
        hit
        for hit in private_stopword_lists()
        if (hit[0], hit[1]) not in RULE_VOCABULARIES
        and not (hit[0] == _FOREIGN_OWNED_FILE and hit[1] in FOREIGN_OWNED_LISTS)
    ]
    assert unexpected == [], (
        "private stopword lists: add a named variant to contracts/stopword_vocab_ssot.py and import it\n"
        + "\n".join(f"  {rel}:{line} {name} core={core}" for rel, name, line, core in unexpected)
    )


def test_the_scan_finds_a_planted_private_list(tmp_path: Path) -> None:
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "lane.py").write_text(
        '_STOP = frozenset({"the", "and", "of", "for", "platform"})\nWORDS = "a an the of with".split()\n',
        encoding="utf-8",
    )
    hits = {(rel, name) for rel, name, _line, _core in private_stopword_lists(tmp_path)}
    assert hits == {("runtime/lane.py", "_STOP"), ("runtime/lane.py", "WORDS")}


def test_the_allowlists_name_lists_that_exist() -> None:
    present = {(rel, name) for rel, name, _line, _core in private_stopword_lists()}
    assert set(RULE_VOCABULARIES) <= present
    assert {(_FOREIGN_OWNED_FILE, name) for name in FOREIGN_OWNED_LISTS} <= present


def test_the_one_source_is_the_shared_function_word_list() -> None:
    assert ENGLISH_STOPWORDS is COMMON_LEXICAL_STOPWORDS
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_REPETITION_STOPWORDS
    from apps_rg.runtime.quality.text_units import ENGLISH_GRAMMAR_STOPWORDS

    assert ENGLISH_GRAMMAR_STOPWORDS == ENGLISH_STOPWORDS == COMPETENCY_REPETITION_STOPWORDS


@pytest.mark.parametrize("name", sorted(STOPWORD_VARIANTS))
def test_every_variant_declares_its_difference_from_the_one_source(name: str) -> None:
    variant = STOPWORD_VARIANTS[name]
    assert variant.shared <= ENGLISH_STOPWORDS, name
    assert not (variant.added & ENGLISH_STOPWORDS), name
    assert variant.reason.strip(), name


def test_a_variant_that_selects_a_word_the_source_lost_fails_at_import() -> None:
    """Plant P10 removed "and", "the" ... from the shared list: every variant selecting them now fails
    to load, naming itself, instead of silently keeping its own copy."""
    lost = StopwordVariant("planted", frozenset({"and", "zzzz"}), frozenset(), "test")
    with pytest.raises(ValueError, match="planted: selects \\['zzzz'\\]"):
        ssot._validate((lost,))
    hidden = StopwordVariant("hidden", frozenset(), frozenset({"the"}), "test")
    with pytest.raises(ValueError, match="hidden: adds \\['the'\\]"):
        ssot._validate((hidden,))


def test_consumers_read_the_variants() -> None:
    from apps_rg.evals.owner_solo import c03_rendered_unit_qrel
    from apps_rg.runtime.c0 import competencies_graph_authority, competencies_surface_synthesis
    from apps_rg.runtime.contracts import prompt_validator_vocab_ssot
    from apps_rg.runtime.reasoning import CareerThesisAlignmentAgent
    from apps_rg.runtime.sections import lane_perf_sync_helpers
    from apps_rg.runtime.validators import bullet_quality_floor_x2, competencies_x2, headline_x2

    assert lane_perf_sync_helpers._STOPWORDS is ssot.TOKEN_OVERLAP_STOPWORDS
    assert CareerThesisAlignmentAgent._STOPWORDS is ssot.REQUIREMENT_TERM_STOPWORDS
    assert competencies_x2._STOPWORDS is ssot.COMPETENCY_TERM_STOPWORDS
    assert bullet_quality_floor_x2._OUTCOME_PHRASE_STOPWORDS is ssot.OUTCOME_PHRASE_BOUNDARY_WORDS
    assert competencies_graph_authority._IDENTITY_NOISE is ssot.COMPETENCY_IDENTITY_NOISE
    assert competencies_graph_authority._SURFACE_COMPOSITION_CONNECTIVES is ssot.SURFACE_COMPOSITION_CONNECTIVES
    assert competencies_surface_synthesis._SURFACE_COMPOSITION_CONNECTIVES is ssot.SURFACE_COMPOSITION_CONNECTIVES
    assert prompt_validator_vocab_ssot._COPY_GUARD_STOPWORDS is ssot.COPY_GUARD_STOPWORDS
    assert prompt_validator_vocab_ssot._SPAN_FUNCTION_WORDS is ssot.JUDGE_SPAN_FUNCTION_WORDS
    assert c03_rendered_unit_qrel._COMPETENCY_TOKEN_STOPWORDS is ssot.RENDERED_UNIT_COMPETENCY_STOPWORDS
    from apps_rg.runtime.c0 import sparse_sidecar

    assert sparse_sidecar._STOP is ssot.CODE_SEARCH_STOPWORDS
    assert ssot.HEADLINE_GROUNDING_FUNCTION_WORDS <= headline_x2._HEADLINE_GENERIC_NOUN_STOPLIST
    assert not (headline_x2._HEADLINE_GENERIC_TERMS & _CORE_FUNCTION_WORDS)


@pytest.mark.parametrize("name", sorted(FOREIGN_OWNED_LISTS))
def test_foreign_owned_lists_stay_within_the_one_source(name: str) -> None:
    from apps_rg.runtime.contracts import metric_lexical_primitives

    words = getattr(metric_lexical_primitives, name)
    assert words - ENGLISH_STOPWORDS == FOREIGN_OWNED_LISTS[name], name
