"""The audits do no repeated work: parsed trees are freed, garbage collection is paused, words are stemmed once."""

from __future__ import annotations

import ast
import gc
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
import weakref

import pytest

from apps_rg.runtime.c0.allocation import section_role_needs
from tools import e2e_functionality_auditor, lint_production_purity, retrieval_surface_auditor
from tools import lint_prompt_validator_vocab_symmetry as vocab_lint

_AUDITS = [
    pytest.param(
        e2e_functionality_auditor, "_run_e2e_functionality_audit", e2e_functionality_auditor.run_e2e_functionality_audit,
        id="e2e",
    ),
    pytest.param(
        retrieval_surface_auditor, "_run_retrieval_surface_audit", retrieval_surface_auditor.run_retrieval_surface_audit,
        id="retrieval",
    ),
]


@pytest.fixture
def gc_state() -> Iterator[None]:
    was_enabled = gc.isenabled()
    try:
        yield
    finally:
        gc.enable() if was_enabled else gc.disable()


@pytest.mark.parametrize("enabled_before", [True, False])
@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize(("module", "inner_name", "audit"), _AUDITS)
def test_audit_pauses_garbage_collection_and_puts_it_back(
    module: Any,
    inner_name: str,
    audit: Callable[..., dict[str, Any]],
    fails: bool,
    enabled_before: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    gc_state: None,
) -> None:
    seen: list[tuple[bool, Path, bool]] = []

    def inner(repo_root: Path, *, read_only: bool) -> dict[str, Any]:
        seen.append((gc.isenabled(), repo_root, read_only))
        if fails:
            raise RuntimeError("pillar failed")
        return {"is_clean": True}

    monkeypatch.setattr(module, inner_name, inner)
    gc.enable() if enabled_before else gc.disable()
    if fails:
        with pytest.raises(RuntimeError, match="pillar failed"):
            audit(tmp_path, read_only=True)
    else:
        assert audit(tmp_path, read_only=True) == {"is_clean": True}
    assert seen == [(False, tmp_path, True)]
    assert gc.isenabled() is enabled_before


def test_purity_scan_frees_the_tree_it_parsed_and_leaves_a_shared_tree_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gc_state: None
) -> None:
    source = 'FIXTURE = "tests/fixtures/answers.json"\n\n\ndef load() -> str:\n    return FIXTURE\n'
    module = tmp_path / "agents" / "loader.py"
    module.parent.mkdir()
    module.write_text(source, encoding="utf-8")
    parsed: list[weakref.ref[ast.AST]] = []
    real_parse = ast.parse

    def parse(*args: Any, **kwargs: Any) -> ast.AST:
        tree = real_parse(*args, **kwargs)
        parsed.append(weakref.ref(tree))
        return tree

    listed: list[bool] = []
    real_nodes = lint_production_purity.tree_nodes

    def nodes(tree: ast.AST, *types: type[ast.AST]) -> Any:
        found = real_nodes(tree, *types)
        listed.append("_all_nodes" in tree.__dict__)
        return found

    lint_production_purity._load_backend()  # load it first, so the only tree parsed below is the scanned file's
    monkeypatch.setattr(lint_production_purity, "tree_nodes", nodes)
    monkeypatch.setattr(ast, "parse", parse)
    gc.disable()
    own = lint_production_purity.check_file_production_purity(module, tmp_path)
    assert listed and all(listed), "the scan never listed the tree, so this test would prove nothing"
    assert len(parsed) == 1
    assert parsed[0]() is None, "the parsed tree is still alive without a garbage collection"

    shared = real_parse(source)
    assert lint_production_purity.check_file_production_purity(module, tmp_path, tree=shared) == own
    assert "_all_nodes" in shared.__dict__, "a tree the caller shares keeps its listing for the next audit"


def test_writer_limit_scan_walks_each_file_once_and_still_skips_docstrings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = tmp_path / vocab_lint.RUNTIME_REL_PATH
    runtime.mkdir(parents=True)
    (runtime / "documented.py").write_text('"""Keep cosine <= 0.72."""\n', encoding="utf-8")
    (runtime / "stated.py").write_text('"""Rules."""\nRULE = "Keep cosine <= 0.72."\n', encoding="utf-8")
    walked: list[ast.AST] = []
    real_walk = ast.walk

    def walk(tree: ast.AST) -> Iterator[ast.AST]:
        walked.append(tree)
        return real_walk(tree)

    monkeypatch.setattr(ast, "walk", walk)
    violations = vocab_lint.audit_writer_limit_literals(tmp_path)
    assert len(violations) == 1 and "stated.py:2" in violations[0], violations
    assert len(walked) == 2


def test_cached_stem_matches_the_plain_function() -> None:
    plain = section_role_needs._stem.__wrapped__
    repo_text = Path(section_role_needs.__file__).read_text(encoding="utf-8")
    words = sorted({*section_role_needs._raw_words(repo_text), *section_role_needs._IRREGULAR, "", "governance", "led"})
    assert len(words) > 500
    first = [section_role_needs._stem(word) for word in words]
    assert first == [plain(word) for word in words]
    assert [section_role_needs._stem(word) for word in words] == first
    assert any(stem != word for stem, word in zip(first, words))
