"""What handle_pre_file_write allows and denies for plans and other artifacts.

Technical wording is never a reason to deny a write. An implementation plan is denied when it lacks the wave
structure, and an ad-hoc labeling page is denied wherever it is written.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.hook_dispatch import handle_pre_file_write

BRAIN = "/Users/test/.gemini/antigravity/brain/conv-123"
TECHNICAL_SENTENCE = (
    "Update `schema_ddl.py` and `graph_skill_hybrid_retrieval.py` "
    "to add SQLite FTS5 BM25 ranking and RRF fusion."
)
VALID_TECHNICAL_PLAN = f"""# Implementation Plan: Ranking

## Implementation Status Table

| Wave / Component | Description | Status | Deliverables / Receipts |
|---|---|---|---|
| Wave 1: Ranking | {TECHNICAL_SENTENCE} | IN_PROGRESS | `schema_ddl.py` |

## Wave 1: Ranking
### Objective & Scope
{TECHNICAL_SENTENCE}

### Milestones & Deliverables
- [MODIFY] `schema_ddl.py`

### Acceptance Criteria
- Unit tests pass.

### Runtime Receipt & Completion Gate
- Run: pytest tests/test_example.py --timeout=60
- Input: tests/test_example.py
- Expected: 0 failures
- Verify independently: git diff --stat
- Fail if: non-zero exit code
- Record: receipts/wave1.json
"""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _write(capsys: pytest.CaptureFixture[str], name: str, content: str) -> tuple[int, dict[str, str]]:
    """Send one user-facing write through the hook; return its exit code and the decision it printed."""
    payload = {
        "toolCall": {
            "name": "write_file",
            "args": {
                "Path": f"{BRAIN}/{name}",
                "Content": content,
                "ArtifactMetadata": {
                    "Summary": "Technical summary with pytest and SQLite FTS5",
                    "UserFacing": True,
                    "RequestFeedback": False,
                },
            },
        }
    }
    capsys.readouterr()
    rc = handle_pre_file_write(payload, _repo_root())
    return rc, json.loads(capsys.readouterr().out)


def test_pre_file_write_allows_technical_precision_in_rule6_engineering_artifacts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name, content in (
        ("implementation_plan.md", VALID_TECHNICAL_PLAN),
        ("learning_proposal.md", TECHNICAL_SENTENCE),
        ("walkthrough.md", TECHNICAL_SENTENCE),
        ("cross_repo_assessment.md", TECHNICAL_SENTENCE),
    ):
        rc, decision = _write(capsys, name, content)
        assert (rc, decision["decision"]) == (0, "allow"), (name, decision)


def test_pre_file_write_denies_a_plan_without_waves_for_its_structure_not_its_wording(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc, decision = _write(capsys, "implementation_plan.md", TECHNICAL_SENTENCE)
    assert (rc, decision["decision"]) == (1, "deny")
    reason = decision["reason"].lower()
    assert "plan validation rejected for implementation_plan.md" in reason
    assert "title" in reason and "wave" in reason
    assert "jargon" not in reason and "layman" not in reason


def test_pre_file_write_allows_technical_user_facing_notes_but_still_blocks_adhoc_labeling_pages(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The plain-English check on user-facing notes was removed from this hook; the labeling page guard is live."""
    technical_note = "Run `pytest` on `schema_ddl.py` with SQLite WAL and BM25."
    rc, decision = _write(capsys, "customer_note.md", technical_note)
    assert (rc, decision["decision"]) == (0, "allow"), decision

    # Same folder, flags and page name: only the labeling content separates these two pages.
    rc, decision = _write(capsys, "customer_note.html", f"<p>{technical_note}</p>")
    assert (rc, decision["decision"]) == (0, "allow"), decision
    rc, decision = _write(capsys, "customer_note.html", "<h1>Blind QRELS</h1>")
    assert (rc, decision["decision"]) == (1, "deny")
    assert "CENTRALIZED_LABELING_STUDIO_REQUIRED" in decision["reason"]
