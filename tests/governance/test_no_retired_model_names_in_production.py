"""No Gemini, agy or Antigravity judge model name comes back into live production code or config.

Operator ruling 12/20/2026: every Antigravity model is retired for good. Every judge, selector and reviewer
runs on the keyless OpenAI CLI and every draft on the Claude CLI. This test scans the tracked production
files (the package roots, ``tools/``, ``ops_scripts/``, ``scripts/`` and ``config/``; tests, docs and
archives are out of scope) for Gemini model ids and keys, the agy judge families, agy transport names,
Antigravity judge kinds, Vertex model paths and the Gemini HTTP API.

Every remaining hit is on ``ALLOWED`` with its exact count and the reason it stays. A new hit fails, and so
does a count that changed, so the list only shrinks as residue is deleted.
"""
from __future__ import annotations

import re
import subprocess
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

PRODUCTION_ROOTS: tuple[str, ...] = (
    "agents/",
    "apps_eval/",
    "apps_model_telemetry/",
    "apps_research/",
    "outreach_engine/",
    "resume_engine/",
    "resume_graph_engine/",
    "infrastructure/",
    "ops_scripts/",
    "scripts/",
    "tools/",
    "config/",
)

# Signature- and key-bound ids that keep their historical spelling (never a model): stripped before matching.
SIGNATURE_BOUND = re.compile(r"vnd\.agy\.merge-authority\+json|agy-governance|urn:agy:governance:", re.I)

PATTERNS: dict[str, re.Pattern[str]] = {
    # gemini-<x> / gemini_<x> model ids and config keys; `.gemini/` plugin install paths are not models.
    "gemini_id_or_key": re.compile(r"(?<![./])gemini[-_][a-z0-9]", re.I),
    "agy_judge_family": re.compile(r"\b(?:carbon|neon|argon|hydrogen)\b", re.I),
    "agy_transport": re.compile(r"run_agy|\bAGY_[A-Z_]+|agy_cli|\bagy\b", re.I),
    "antigravity_judge_kind": re.compile(r"antigravity_\w*judge", re.I),
    "vertex_model_path": re.compile(r"vertex[_-]?ai/|publishers/google/models", re.I),
    "gemini_http_api": re.compile(r"generativelanguage\.googleapis\.com", re.I),
}

_REFUSAL = "refusal: recognises a retired Gemini/agy name or key in order to refuse it"
_HISTORY = "history: reads or records saved runs from before the retirement; calls no model"
_HARNESS = "Antigravity harness env var (not a model); retired in the follow-up branch"
_FROZEN_BRIEF = "owned by fix/frozen-brief-skips-rejudge; renamed or deleted after that branch lands"
_WORD = "an ordinary English word in eval data, not a judge family"

#: path -> ({pattern: exact count}, reason)
ALLOWED: dict[str, tuple[dict[str, int], str]] = {
    "apps_eval/graders/judge/blind_protocol.py": (
        {"agy_transport": 11, "agy_judge_family": 8, "antigravity_judge_kind": 3},
        _REFUSAL,
    ),
    "apps_eval/graders/judge/external_rubric_store.py": ({"agy_judge_family": 3}, _REFUSAL),
    "apps_eval/graders/judge/ide_judge_drift_evaluator.py": ({"agy_transport": 2}, _REFUSAL),
    "apps_eval/graders/judge/multi_judge_jury.py": ({"agy_transport": 2}, _REFUSAL),
    "apps_eval/qrels/holdout_query_specs_v3.py": (
        {"gemini_id_or_key": 2},
        "domain content: QRELS query ids about the candidate's Gemini/Claude/Codex adoption work",
    ),
    "apps_research/engines/company_brief/synthesis.py": ({"gemini_id_or_key": 2}, _FROZEN_BRIEF),
    "apps_research/engines/company_brief/targeting_brief.py": ({"gemini_id_or_key": 1}, _FROZEN_BRIEF),
    "apps_research/engines/company_brief_engine.py": ({"gemini_id_or_key": 1}, _FROZEN_BRIEF),
    "config/governance/judge_archetypes_v3.json": ({"agy_judge_family": 4}, _REFUSAL),
    "infrastructure/sdks_mcps/drafting_model_ssot.py": ({"gemini_id_or_key": 1}, _REFUSAL),
    "ops_scripts/generation_parity_probe.py": ({"gemini_id_or_key": 2}, _HISTORY),
    "ops_scripts/judge_parity_probe.py": ({"agy_judge_family": 2, "gemini_id_or_key": 1}, _HISTORY),
    "ops_scripts/mark_stub_judge_artifacts.py": ({"agy_judge_family": 3}, _HISTORY),
    "outreach_engine/data/evals/holdout/calibration_report.outreach_quality.v1.json": (
        {"gemini_id_or_key": 3},
        _HISTORY,
    ),
    "resume_graph_engine/data/certification/calibration_pairs.json": ({"agy_judge_family": 2}, _WORD),
    "resume_graph_engine/data/eval/golden/rag/context_precision/rag-context_precision-0002-seed.json": (
        {"agy_judge_family": 1},
        _WORD,
    ),
    "resume_graph_engine/src/apps_rg/config/fixtures/historical_qualification_expectations.json": (
        {"gemini_id_or_key": 3},
        _HISTORY,
    ),
    "resume_graph_engine/src/apps_rg/runtime/apps_runtime_compat.py": (
        {"gemini_http_api": 1},
        "GoogleJudge request shape, used only by the frozen-brief-owned apps_rg_handoff; " + _FROZEN_BRIEF,
    ),
    "resume_graph_engine/src/apps_rg/runtime/model_free_preflight/draft_x2_replay.py": (
        {"gemini_id_or_key": 1},
        "the one read-only alias for the Slot 1 key in receipts saved before the rename",
    ),
    "resume_graph_engine/src/apps_rg/runtime/plan_only/model_call_tripwire.py": (
        {"agy_transport": 1, "gemini_http_api": 1},
        _REFUSAL,
    ),
    "resume_graph_engine/src/apps_rg/runtime/providers/ide_cli_generation.py": ({"gemini_http_api": 1}, _REFUSAL),
    "tools/_standalone_security_purity.py": ({"gemini_id_or_key": 1}, _REFUSAL),
    "tools/agent_runtime_auditor.py": ({"gemini_id_or_key": 1}, _REFUSAL),
    "tools/audit_model_provenance.py": ({"agy_transport": 1, "agy_judge_family": 3}, _REFUSAL),
    "tools/harvest_resume_judge_calibration_pool.py": ({"agy_judge_family": 10}, _HISTORY),
    "tools/hook_dispatch.py": ({"agy_transport": 5}, _HARNESS),
    "tools/lint_model_pins.py": ({"gemini_id_or_key": 1}, _REFUSAL),
    "tools/loophole_redteam_auditor.py": ({"agy_judge_family": 5}, _REFUSAL),
    "tools/prompt_scope_isolation.py": ({"agy_transport": 7}, _HARNESS),
    "tools/prune_merged_chat_worktrees.py": ({"agy_transport": 1}, _HARNESS),
    "tools/run_sidecar.py": ({"agy_transport": 6}, _HARNESS),
    "tools/validate_implementation_plan.py": ({"agy_transport": 1}, _HARNESS),
}


def _is_production(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (
        path.startswith(PRODUCTION_ROOTS)
        and "/tests/" not in path
        and "/docs/" not in path
        and "/artifacts/" not in path
        and not name.startswith("test_")
        and name != "conftest.py"
        and not name.endswith(".md")
    )


def count_retired_names(text: str) -> Counter[str]:
    """Hits per pattern in ``text``, after the signature-bound ids are stripped."""
    counts: Counter[str] = Counter()
    for line in text.splitlines():
        line = SIGNATURE_BOUND.sub("", line)
        for name, pattern in PATTERNS.items():
            found = len(pattern.findall(line))
            if found:
                counts[name] += found
    return counts


def _production_hits() -> dict[str, dict[str, int]]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, check=True
    ).stdout.split("\0")
    hits: dict[str, dict[str, int]] = {}
    for rel in listed:
        if not rel or not _is_production(rel):
            continue
        try:
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        counts = count_retired_names(text)
        if counts:
            hits[rel] = dict(counts)
    return hits


def test_scanner_catches_each_retired_name_and_spares_signature_ids() -> None:
    planted = "\n".join(
        [
            'judge = "gemini-4-carbon-high"',
            "run_agy(argv)",
            'os.environ["AGY_CLI_BIN"]',
            'kind = "antigravity_headless_blind_judge"',
            'route = "vertex_ai/gemini-pro"',
            'url = "https://generativelanguage.googleapis.com/v1beta"',
        ]
    )
    counts = count_retired_names(planted)
    assert set(counts) == set(PATTERNS), counts
    spared = 'media = "application/vnd.agy.merge-authority+json"; key = "~/.local/share/agy-governance/k"; urn:agy:governance:x'
    assert count_retired_names(spared) == Counter()
    assert count_retired_names("~/.gemini/config/plugins/core-governance/mcp") == Counter()


def test_no_retired_model_name_in_live_production_code() -> None:
    hits = _production_hits()
    unexpected = {path: found for path, found in hits.items() if path not in ALLOWED}
    assert not unexpected, f"Gemini/agy/Antigravity model names reappeared in production code: {unexpected}"
    drifted = {
        path: {"allowed": ALLOWED[path][0], "found": hits.get(path, {})}
        for path in ALLOWED
        if hits.get(path, {}) != ALLOWED[path][0]
    }
    assert not drifted, (
        "Allowlisted residue changed; shrink ALLOWED when residue is deleted, never grow it without a reason: "
        f"{drifted}"
    )
    assert all(reason.strip() for _counts, reason in ALLOWED.values())
