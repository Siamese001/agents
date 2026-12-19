"""Bilateral recall-and-precision tests for INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tools.lint_prompt_validator_vocab_symmetry import (
    ARSENAL_LEDGER_REL_PATH,
    HEADLINE_PA_REL_PATH,
    MANDATORY_CONSUMER_IMPORTS,
    RUNTIME_REL_PATH,
    SSOT_REL_PATH,
    audit_headline_signal_floor_words,
    audit_prompt_validator_vocab_symmetry,
    audit_writer_limit_literals,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _stage_minimal_repo(tmp_path: Path) -> Path:
    for rel in (SSOT_REL_PATH, ARSENAL_LEDGER_REL_PATH, *MANDATORY_CONSUMER_IMPORTS.keys()):
        src = REPO_ROOT / rel
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return tmp_path


def test_live_repository_passes_prompt_validator_vocab_symmetry() -> None:
    """Precision gate: live repository SSOT and consumers must pass with zero false positives."""
    violations = audit_prompt_validator_vocab_symmetry(REPO_ROOT)
    assert violations == []


def test_linter_detects_prompt_noun_rejected_by_validator_regex(tmp_path: Path) -> None:
    """Recall gate: adding a prompt noun not matched by HEADLINE_EXECUTIVE_ABSTRACTION_RE fails."""
    staged = _stage_minimal_repo(tmp_path)
    ssot_file = staged / SSOT_REL_PATH
    text = ssot_file.read_text(encoding="utf-8")
    ssot_file.write_text(
        text.replace('"Enterprise",\n)', '"Enterprise",\n    "UnmatchedBuzzwordToken",\n)'),
        encoding="utf-8",
    )
    violations = audit_prompt_validator_vocab_symmetry(staged)
    assert any("UnmatchedBuzzwordToken" in v for v in violations)


def test_linter_detects_root_phrase_violating_compact_or_abstraction_gate(tmp_path: Path) -> None:
    """Recall gate: headline_pa root phrase >3 words or missing abstraction noun fails."""
    staged = _stage_minimal_repo(tmp_path)
    pa_file = staged / HEADLINE_PA_REL_PATH
    text = pa_file.read_text(encoding="utf-8")
    pa_file.write_text(
        text.replace('"Agentic AI Platforms"', '"Four Word Agile Scrum"'),
        encoding="utf-8",
    )
    violations = audit_prompt_validator_vocab_symmetry(staged)
    assert any("exceeds 3-word compact cap" in v for v in violations)
    assert any("fails HEADLINE_EXECUTIVE_ABSTRACTION_RE" in v for v in violations)


def test_linter_detects_credential_leak_and_local_validator_shadow(tmp_path: Path) -> None:
    """Recall gate: unsanitized credential hint or local shadow regex in headline_x2 fails."""
    staged = _stage_minimal_repo(tmp_path)
    ssot_file = staged / SSOT_REL_PATH
    ssot_text = ssot_file.read_text(encoding="utf-8")
    ssot_file.write_text(
        ssot_text.replace(
            "tok not in _FORBIDDEN_CREDENTIAL_TOKEN_SET",
            "True",
        ),
        encoding="utf-8",
    )
    hx2_file = staged / "resume_graph_engine/src/apps_rg/runtime/validators/headline_x2.py"
    hx2_text = hx2_file.read_text(encoding="utf-8")
    hx2_file.write_text(
        hx2_text.replace(
            "_EXECUTIVE_ABSTRACTION_RE = HEADLINE_EXECUTIVE_ABSTRACTION_RE",
            '_EXECUTIVE_ABSTRACTION_RE = re.compile(r"\\bplatforms?\\b")',
        ),
        encoding="utf-8",
    )
    violations = audit_prompt_validator_vocab_symmetry(staged)
    assert any("leaks forbidden credential tokens" in v for v in violations)
    assert any("locally redefines _EXECUTIVE_ABSTRACTION_RE" in v for v in violations)


def test_live_runtime_states_no_literal_cosine_ceiling_or_word_band() -> None:
    """Precision gate: every runtime prompt renders cosine ceilings and word bands from the check's constant."""
    assert audit_writer_limit_literals(REPO_ROOT) == []
    from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as vocab

    assert audit_headline_signal_floor_words(vocab) == []


@pytest.mark.parametrize(
    "source",
    [
        'RULE = "Keep pairwise cosine similarity against every companion bullet low (<= 0.35). "\n',
        'NOTE = "one crisp sentence (28-52 words, <=355 chars)"\n',
        "gate = check(text, max_pairwise_cosine=0.35)\n",
        'THRESHOLD = {"max_pairwise_cosine": 0.34}\n',
        "CAP = \"Keep at most 2 participial '-ing' words per bullet.\"\n",
    ],
)
def test_linter_detects_literal_writer_limits(tmp_path: Path, source: str) -> None:
    """Recall gate: a literal cosine ceiling or word band in runtime code fails (numeric drift)."""
    target = tmp_path / RUNTIME_REL_PATH / "sections" / "drifted_prompt.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    violations = audit_writer_limit_literals(tmp_path)
    assert len(violations) == 1 and "drifted_prompt.py:1" in violations[0], violations
    # A docstring that quotes the old value is not a stated limit.
    target.write_text('"""The prompt used to say cosine <= 0.35."""\n', encoding="utf-8")
    assert audit_writer_limit_literals(tmp_path) == []


def test_linter_detects_headline_signal_word_the_gate_rejects() -> None:
    """Recall gate: a platform floor word the headline gate does not accept fails (run audit ADV3-7)."""
    from types import SimpleNamespace

    vocab = SimpleNamespace(
        HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS=("Platforms", "Architecture"),
        HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS=("Governance",),
    )
    violations = audit_headline_signal_floor_words(vocab)
    assert len(violations) == 1 and "'Platforms'" in violations[0], violations
