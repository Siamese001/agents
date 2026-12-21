"""Graph hygiene Judge v3 routes: OpenAI CLI judges from the one pairing, Claude drafts, guards fail closed.

INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING for ``tools/graph_hygiene_judge_v3.py``:
  * triage = pairing Slot 1 (standard), escalation = Slot 2, promotion jury = Slot 1 (enhanced) + Slot 2,
    each judge its own independent OpenAI CLI call (two threads; the slots may share a model, 12/20/2026);
  * a quota backup is used only when it is a different model (with one approved model a quota error fails
    closed);
  * a jury and a borderline escalation still need two judge families (open operator decision), so a
    OpenAI CLI-only jury or escalation fails closed;
  * a Claude or unapproved judge model is rejected; a Claude CLI answer cannot judge;
  * the drafter runs only on the approved Claude pin from config, with no fallback, and an OpenAI CLI answer
    cannot draft.
Model ids are read from ``config/provider_profiles.yaml``; none is spelled here.
"""
from __future__ import annotations

import copy
import json
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml

import tools.graph_hygiene_judge_v3 as ghj
from apps_eval.graders.judge import blind_protocol as _bp
from infrastructure.sdks_mcps.openai_cli_transport import (
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    clear_openai_cli_quota_cooldowns,
    is_openai_cli_model_quota_cooled_down,
)
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import (
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    approved_openai_cli_judge_model_label,
    approved_drafting_model_label,
)
from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeCliError, ClaudeResult

REPO_ROOT = Path(__file__).resolve().parents[2]
PROFILES = REPO_ROOT / "config" / "provider_profiles.yaml"
PAIRING = load_openai_cli_judge_pairing()
SLOT1_ENHANCED = PAIRING.slot1("enhanced")
SLOT1_STANDARD = PAIRING.slot1("standard")
SLOT2 = PAIRING.slot2()
SELECTOR = PAIRING.selector().model
DRAFTER = ghj.load_graph_hygiene_drafter_pin(REPO_ROOT)

_DIFF_PACKET = {
    "approved_clusters": ["CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS"],
    "applied_deltas": {"item_decisions": [{"item_key": "skill_x", "action_kind": "relabel_skill"}]},
    "post_ledger_sha256": "b" * 64,
}
_ITEM = {
    "item_key": "skill_alpha",
    "node_id": "skill_alpha",
    "label": "Rho Hedging",
    "options": [{"option_id": "keep_distinct", "label": "Keep", "action_kind": "keep_distinct", "impact": "None."}],
}
_LEDGER = {
    "skill_rows": [
        {"skill_id": "skill_alpha", "capability": "Rho Hedging", "subpillar": "actuarial_pricing"},
        {"skill_id": "skill_beta", "capability": "Gamma Scalping", "subpillar": "derivatives_trading"},
    ],
    "graph_nodes": [],
    "graph_edges": [],
}
_DRAFTS = {
    "skill_alpha": "Hedges interest-rate exposure through rho analysis for actuarial pricing books.",
    "skill_beta": "Runs gamma scalping on derivatives books to keep convexity risk inside limits.",
}


@pytest.fixture(autouse=True)
def _no_quota_cooldowns():
    clear_openai_cli_quota_cooldowns()
    yield
    clear_openai_cli_quota_cooldowns()


@pytest.fixture()
def _plugin_1_4_1_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """The loaded core-governance router allows no same-family second opinion (plugin 1.4.1)."""
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", (), raising=False)


@pytest.fixture()
def _plugin_1_4_2_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """The loaded core-governance router lets a second, separate openai call count (plugin 1.4.2)."""
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", ("openai",), raising=False)
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_KIND", "same_family_openai_call", raising=False)


class _Judge:
    """Fake OpenAI CLI judge: records every call; ``quota_models`` raise a quota error; all checks YES."""

    def __init__(self, *, quota_models: tuple[str, ...] = (), result_type: str = "openai_cli", same_output: bool = False) -> None:
        self.quota_models = set(quota_models)
        self.result_type = result_type
        self.same_output = same_output
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.threads: list[str] = []

    def __call__(self, prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> Any:
        with self._lock:
            self.calls.append({"model": model, "effort": effort, "timeout_s": timeout_s})
            thread = f"thread-{len(self.calls)}"
            self.threads.append(thread)
        if model in self.quota_models:
            raise OpenAICliQuotaExhaustedError(f"usage limit reached for {model}")
        props = json_schema.get("properties") or {}
        checks = {cid: {"verdict": "YES", "evidence_span": ""} for cid in (props.get("checks") or {}).get("properties") or {}}
        # Separate calls answer in their own words unless ``same_output`` replays one response.
        takeaway = "Every change matches the observed evidence." + ("" if self.same_output else f" ({thread})")
        out: dict[str, Any] = {"cold_read_takeaway": takeaway, "checks": checks, "failure_tags": []}
        if "recommended_option_id" in props:
            out["recommended_option_id"] = "keep_distinct"
            out["forensic_rationale"] = "The evidence supports keeping the skill distinct."
        if self.result_type == "claude":
            return _claude_result(DRAFTER.model, out)
        return OpenAICliResult(
            model_requested=model,
            judge_model_label=approved_openai_cli_judge_model_label(model),
            effort=effort,
            status="SUCCESS",
            response=json.dumps(out),
            structured_output=out,
            usage={"input_tokens": 900, "output_tokens": 120, "total_tokens": 1020, "thinking_tokens": 40},
            thread_id=thread,
        )

    def models(self) -> list[str]:
        return [c["model"] for c in self.calls]


def _claude_result(model: str, payload: dict[str, Any], *, reported: str | None = None) -> ClaudeResult:
    return ClaudeResult(
        model_requested=model,
        model_reported=reported or model,
        drafting_model_label=approved_drafting_model_label(model),
        status="SUCCESS",
        response=json.dumps(payload),
        structured_output=payload,
        usage={"input_tokens": 500, "output_tokens": 90},
        duration_seconds=1.5,
        session_id="session-draft-1",
    )


def _jury(tmp_path: Path, judge: _Judge) -> dict[str, Any]:
    return ghj.evaluate_hygiene_promotion_jury_v3(
        diff_packet=_DIFF_PACKET,
        repo_root=REPO_ROOT,
        receipt_path=tmp_path / "judge" / "receipt.json",
        artifact_path=tmp_path / "judge" / "artifact.json",
        call_fn=judge,
    )


def _repo_with_profiles(tmp_path: Path, mutate) -> Path:
    doc = copy.deepcopy(yaml.safe_load(PROFILES.read_text(encoding="utf-8")))
    mutate(doc)
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "config" / "provider_profiles.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return root


# --------------------------------------------------------------------------- routes and guards


def test_judge_routes_come_from_the_openai_cli_pairing() -> None:
    routes = ghj.load_graph_hygiene_judge_routes(REPO_ROOT)
    assert routes.triage == SLOT1_STANDARD
    assert routes.escalation == SLOT2
    assert routes.promotion_first == SLOT1_ENHANCED
    assert routes.promotion_second == SLOT2
    assert routes.backup_model == SELECTOR
    # The quota backup keeps the slot's own effort; a backup equal to the slot's model collapses into it.
    backups = routes.with_backup(routes.promotion_first)
    assert all(p.effort == SLOT1_ENHANCED.effort for p in backups)
    assert {p.model for p in backups} == {SLOT1_ENHANCED.model, SELECTOR}
    assert routes.with_backup(routes.escalation)[-1].model == SELECTOR


@pytest.mark.parametrize("slot2_model", [pytest.param(DRAFTER.model, id="claude_judge"), pytest.param("gpt-5.6-luna", id="retired")])
def test_pairing_that_seats_a_claude_or_unapproved_judge_is_rejected(tmp_path: Path, slot2_model: str) -> None:
    root = _repo_with_profiles(tmp_path, lambda d: d["openai_cli_judge_pairing"]["slot2"].update(model=slot2_model))
    with pytest.raises(UnapprovedJudgeModelError):
        ghj.load_graph_hygiene_judge_routes(root)


def test_both_slots_may_use_one_approved_model() -> None:
    routes = ghj.load_graph_hygiene_judge_routes(REPO_ROOT)
    assert routes.promotion_first.model == routes.promotion_second.model == SLOT2.model


def test_a_claude_cli_answer_cannot_judge(tmp_path: Path) -> None:
    receipt = _jury(tmp_path, _Judge(result_type="claude"))
    assert receipt["status"] == "FAIL" and receipt["passed"] is False
    assert receipt["blocked_reason"].startswith("BLOCKED_JURY_VERDICT_UNUSABLE:UnapprovedJudgeModelError")


def test_an_unapproved_candidate_fails_before_any_call() -> None:
    judge = _Judge()
    with pytest.raises(UnapprovedJudgeModelError):
        ghj._call_judge_with_quota_failover(
            prompt="judge this",
            candidates=[ghj.OpenAICliJudgePin(DRAFTER.model, "medium")],
            json_schema={"type": "object"},
            call_fn=judge,
            context="test",
        )
    assert judge.calls == []


# --------------------------------------------------------------------------- promotion jury


@pytest.mark.usefixtures("_plugin_1_4_1_rule")
def test_jury_runs_two_independent_calls_and_fails_closed_on_one_family(tmp_path: Path) -> None:
    """Both slots judge as separate OpenAI CLI threads; without the plugin's same-family rule one family cannot PASS."""
    judge = _Judge()
    receipt = _jury(tmp_path, judge)

    assert sorted((c["model"], c["effort"]) for c in judge.calls) == sorted(
        [(SLOT1_ENHANCED.model, SLOT1_ENHANCED.effort), (SLOT2.model, SLOT2.effort)]
    )
    assert all(c["timeout_s"] == ghj.JUDGE_CALL_TIMEOUT_S for c in judge.calls)
    assert receipt["judge_model_ids"] == [SLOT1_ENHANCED.model, SLOT2.model]
    assert receipt["judge_efforts"] == [SLOT1_ENHANCED.effort, SLOT2.effort]
    assert sorted(receipt["judge_thread_ids"]) == sorted(judge.threads)
    assert receipt["independent_judge_calls"] == 2
    assert receipt["judge_transport"] == "openai_cli"
    assert receipt["author_model_family"] == "anthropic"
    for card, pin in zip(receipt["jury_scorecards"], (SLOT1_ENHANCED, SLOT2)):
        assert card["requested_model_id"] == pin.model and card["effort"] == pin.effort
        assert card["thread_id"] in judge.threads
        assert card["transport"] == "openai_cli"
        assert card["model_reported"] is None, "OpenAI CLI never reports the served model"
        assert "conversation_id" not in card
        assert card["usage"]["total_tokens"] == 1020
        assert card["quota_failover_attempts"] == []
        assert card["evaluator_kind"] == "openai_cli_headless_blind_judge"
        assert len(card["raw_response_sha256"]) == 64 and len(card["prompt_sha256"]) == 64
    assert receipt["evaluator_kind"] == "openai_cli_headless_blind_judge"
    # A 1.4.1 router allows no same-family second opinion: one family is one opinion, so the jury fails closed.
    assert receipt["judge_model_families"] == ["openai"]
    assert receipt["jury_opinions"] == 1 and receipt["second_opinion_kind"] == ""
    assert receipt["jury_opinion_notes"] == ["SECOND_OPINION_FAMILY_NOT_ALLOWED:openai"]
    assert receipt["status"] == "FAIL" and receipt["passed"] is False
    assert receipt["provenance_verified"] is False
    assert any("famil" in str(r).lower() for r in receipt["provenance_reasons"]), receipt["provenance_reasons"]
    with pytest.raises(ghj.JudgeV3ProvenanceError):
        ghj.verify_promotion_judge_receipt(tmp_path / "judge" / "receipt.json")


@pytest.mark.usefixtures("_plugin_1_4_2_rule")
def test_two_separate_sol_calls_clear_the_jury_under_the_plugin_rule(tmp_path: Path) -> None:
    """Plugin 1.4.2: two separate blind openai calls are two opinions, so the one-family jury can PASS."""
    judge = _Judge()
    receipt = _jury(tmp_path, judge)
    assert receipt["judge_model_families"] == ["openai"] and receipt["distinct_families"] == 1
    assert receipt["jury_opinions"] == 2 and receipt["jury_opinion_notes"] == []
    assert receipt["second_opinion_kind"] == "same_family_openai_call"
    cards = receipt["jury_scorecards"]
    assert cards[0]["prompt_sha256"] == cards[1]["prompt_sha256"], "both calls saw only the blind packet"
    assert cards[0]["raw_response_sha256"] != cards[1]["raw_response_sha256"]
    assert receipt["provenance_verified"] is True, receipt["provenance_reasons"]
    assert receipt["status"] == "PASS" and receipt["passed"] is True
    res = ghj.verify_promotion_judge_receipt(tmp_path / "judge" / "receipt.json")
    assert res["verified"] is True and res["jury_opinions"] == 2


@pytest.mark.usefixtures("_plugin_1_4_2_rule")
def test_the_same_response_twice_is_one_opinion(tmp_path: Path) -> None:
    """Two threads that return byte-identical answers are not two opinions, even under the plugin rule."""
    receipt = _jury(tmp_path, _Judge(same_output=True))
    assert receipt["jury_opinions"] == 1
    assert receipt["jury_opinion_notes"] == ["SECOND_OPINION_DUPLICATE_RESPONSE:openai"]
    assert receipt["status"] == "FAIL" and receipt["passed"] is False
    with pytest.raises(ghj.JudgeV3ProvenanceError):
        ghj.verify_promotion_judge_receipt(tmp_path / "judge" / "receipt.json")


def test_jury_quota_with_one_approved_model_fails_closed(tmp_path: Path) -> None:
    """The selector backup is the same model, so a quota error leaves no judge: FAIL, never a reused verdict."""
    judge = _Judge(quota_models=(SLOT1_ENHANCED.model,))
    receipt = _jury(tmp_path, judge)

    assert receipt["status"] == "FAIL" and receipt["passed"] is False
    assert receipt["blocked_reason"].startswith("BLOCKED_JURY_VERDICT_UNUSABLE:NoEligibleJudgeModelError")
    assert receipt["distinct_judge_models"] == 0 and receipt["judge_thread_ids"] == []
    assert is_openai_cli_model_quota_cooled_down(SLOT1_ENHANCED.model)
    with pytest.raises(ghj.JudgeV3ProvenanceError):
        ghj.verify_promotion_judge_receipt(tmp_path / "judge" / "receipt.json")


def test_jury_with_an_invalid_pairing_seals_a_fail_receipt(tmp_path: Path) -> None:
    root = _repo_with_profiles(tmp_path, lambda d: d["openai_cli_judge_pairing"]["slot2"].update(model=DRAFTER.model))
    (root / "config" / "governance").mkdir()
    shutil.copy2(REPO_ROOT / "config/governance/judge_rubrics_v3.json", root / "config/governance/judge_rubrics_v3.json")
    judge = _Judge()
    receipt = ghj.evaluate_hygiene_promotion_jury_v3(
        diff_packet=_DIFF_PACKET,
        repo_root=root,
        receipt_path=tmp_path / "judge" / "receipt.json",
        artifact_path=tmp_path / "judge" / "artifact.json",
        call_fn=judge,
    )
    assert receipt["status"] == "FAIL"
    assert receipt["blocked_reason"].startswith("BLOCKED_JUDGE_PAIRING_INVALID")
    assert judge.calls == []


# --------------------------------------------------------------------------- receipt verifier


def _write_receipt(tmp_path: Path, models: list[str], threads: list[str] | None = None, **overrides: Any) -> Path:
    threads = threads if threads is not None else [f"thread-{i}" for i in range(len(models))]
    payload = {
        "passed": True,
        "status": "PASS",
        "judge_transport": "openai_cli",
        "artifact_sha256": "abc123",
        "author_model_family": "anthropic",
        "judge_model_ids": models,
        "jury_scorecards": [
            {
                "passed": True,
                "requested_model_id": m,
                "thread_id": t,
                "prompt_sha256": "p" * 64,
                "raw_response_sha256": f"{i}" * 64,
            }
            for i, (m, t) in enumerate(zip(models, threads))
        ],
        **overrides,
    }
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_receipt_verifier_counts_opinions_by_the_plugin_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two separate blind openai jurors: one opinion under a 1.4.1 router, two under the 1.4.2 rule."""
    path = _write_receipt(tmp_path, [SLOT1_ENHANCED.model, SLOT2.model])
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", (), raising=False)
    with pytest.raises(ghj.JudgeV3ProvenanceError, match="independent opinion"):
        ghj.verify_promotion_judge_receipt(path, expected_artifact_sha256="abc123")
    monkeypatch.setattr(_bp._ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", ("openai",), raising=False)
    res = ghj.verify_promotion_judge_receipt(path, expected_artifact_sha256="abc123")
    assert res["verified"] is True and res["jury_opinions"] == 2
    # Even under the 1.4.2 rule, one response recorded twice, or a call that saw a different prompt, is one opinion.
    doc = json.loads(path.read_text(encoding="utf-8"))
    for field, value in (("raw_response_sha256", "0" * 64), ("prompt_sha256", "q" * 64)):
        bad = copy.deepcopy(doc)
        bad["jury_scorecards"][1][field] = value
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ghj.JudgeV3ProvenanceError, match="independent opinion"):
            ghj.verify_promotion_judge_receipt(path, expected_artifact_sha256="abc123")
    assert res["judge_model_ids"] == [SLOT1_ENHANCED.model, SLOT2.model]
    assert res["judge_thread_ids"] == ["thread-0", "thread-1"]
    assert res["judge_families"] == ["openai"]


@pytest.mark.parametrize(
    ("models", "threads", "overrides"),
    [
        pytest.param([SLOT1_ENHANCED.model, SLOT2.model], ["t", "t"], {}, id="one_thread_twice"),
        pytest.param([SLOT1_ENHANCED.model, SLOT2.model], ["t", ""], {}, id="missing_thread"),
        pytest.param([SLOT1_ENHANCED.model], None, {}, id="single_juror"),
        pytest.param([SLOT1_ENHANCED.model, DRAFTER.model], None, {}, id="claude_juror"),
        pytest.param([SLOT1_ENHANCED.model, "gpt-5.6-luna"], None, {}, id="retired_juror"),
        pytest.param([SLOT1_ENHANCED.model, SLOT2.model], None, {"judge_transport": "claude_cli"}, id="not_openai_cli"),
        pytest.param([SLOT1_ENHANCED.model, SLOT2.model], None, {"judge_model_ids": [SLOT2.model, "x"]}, id="ids_mismatch"),
        pytest.param([], None, {"judge_families": ["openai", "anthropic"]}, id="families_only"),
    ],
)
def test_receipt_verifier_rejects_anything_but_independent_openai_cli_jurors(
    tmp_path: Path, models: list[str], threads: list[str] | None, overrides: dict[str, Any]
) -> None:
    with pytest.raises(ghj.JudgeV3ProvenanceError):
        ghj.verify_promotion_judge_receipt(_write_receipt(tmp_path, models, threads, **overrides), min_jury_opinions=1)


# --------------------------------------------------------------------------- triage and escalation


def _triage(tmp_path: Path, judge: _Judge, **kwargs: Any) -> dict[str, Any]:
    return ghj.evaluate_hygiene_item_v3(
        cluster_id="CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
        item=_ITEM,
        repo_root=REPO_ROOT,
        cache_path=tmp_path / "cache.json",
        call_fn=judge,
        **kwargs,
    )


def test_triage_runs_on_slot1_standard_and_caches_a_openai_cli_verdict(tmp_path: Path) -> None:
    judge = _Judge()
    first = _triage(tmp_path, judge)
    assert judge.calls == [{"model": SLOT1_STANDARD.model, "effort": SLOT1_STANDARD.effort, "timeout_s": ghj.JUDGE_CALL_TIMEOUT_S}]
    assert first["judge_model_ids"] == [SLOT1_STANDARD.model]
    assert first["thread_id"] == judge.threads[0] and first["judge_thread_ids"] == judge.threads
    assert first["judge_transport"] == "openai_cli" and first["model_reported"] is None
    assert "conversation_id" not in first
    second = _triage(tmp_path, judge)
    assert second["cache_hit"] is True and len(judge.calls) == 1


def test_a_legacy_non_openai_cli_cached_verdict_is_never_reused(tmp_path: Path) -> None:
    judge = _Judge()
    fresh = _triage(tmp_path, judge)
    cache = tmp_path / "cache.json"
    doc = json.loads(cache.read_text(encoding="utf-8"))
    legacy = {**fresh, "judge_transport": "legacy_cli", "judge_model_ids": ["legacy-judge"]}
    doc["entries"][fresh["cache_key"]] = legacy
    cache.write_text(json.dumps(doc), encoding="utf-8")

    report = {"hitl_clusters": [{"cluster_id": "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE", "items": [dict(_ITEM)]}]}
    ghj.hydrate_audit_report_with_cached_judges(report, repo_root=REPO_ROOT, cache_path=cache)
    assert "judge_verdict" not in report["hitl_clusters"][0]["items"][0]

    again = _triage(tmp_path, judge)
    assert again["cache_hit"] is False and len(judge.calls) == 2


@pytest.mark.usefixtures("_plugin_1_4_1_rule")
def test_borderline_triage_fails_closed_without_a_second_judge_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under a 1.4.1 router a same-family escalation is no second opinion, so it is blocked with no call."""
    monkeypatch.setattr(ghj, "is_borderline_judge_result", lambda *_a, **_k: True)
    judge = _Judge()
    out = _triage(tmp_path, judge)
    assert [(c["model"], c["effort"]) for c in judge.calls] == [(SLOT1_STANDARD.model, SLOT1_STANDARD.effort)]
    assert out["escalated_to_jury"] is False
    assert out["passed"] is False and out["status"] == "FAILED"
    assert out["escalation_blocked_reason"].startswith("BLOCKED_ESCALATION_NEEDS_SECOND_FAMILY")
    assert not (tmp_path / "cache.json").exists(), "a blocked escalation is never cached"


@pytest.mark.usefixtures("_plugin_1_4_2_rule")
def test_borderline_escalation_is_a_second_separate_call_under_the_plugin_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ghj, "is_borderline_judge_result", lambda *_a, **_k: True)
    judge = _Judge()
    out = _triage(tmp_path, judge)
    assert out["escalated_to_jury"] is True and out["passed"] is True
    assert [(c["model"], c["effort"]) for c in judge.calls] == [
        (SLOT1_STANDARD.model, SLOT1_STANDARD.effort),
        (SLOT2.model, SLOT2.effort),
    ]
    assert out["judge_model_ids"] == [SLOT1_STANDARD.model, SLOT2.model]
    assert out["judge_thread_ids"] == judge.threads and len(set(judge.threads)) == 2


def test_triage_quota_with_one_approved_model_fails_closed(tmp_path: Path) -> None:
    judge = _Judge(quota_models=(SLOT1_STANDARD.model,))
    with pytest.raises(ghj.NoEligibleJudgeModelError):
        _triage(tmp_path, judge)
    assert judge.models() == [SLOT1_STANDARD.model], "the same-model selector is no backup"
    assert not (tmp_path / "cache.json").exists()


# --------------------------------------------------------------------------- Claude drafter


def _draft(tmp_path: Path, draft_fn, *, repo_root: Path = REPO_ROOT, sink: list | None = None) -> dict[str, str]:
    return ghj.draft_grounded_skill_descriptions(
        ledger=_LEDGER,
        skill_ids=["skill_alpha", "skill_beta"],
        used_descriptions=set(),
        repo_root=repo_root,
        draft_call_fn=draft_fn,
        verify_with_judge=False,
        receipt_sink=sink,
    )


@pytest.fixture()
def _no_fact_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ghj, "_load_candidate_fact_claims", lambda: {})


def _drafts_payload() -> dict[str, Any]:
    return {"descriptions": [{"skill_id": k, "description": v} for k, v in _DRAFTS.items()]}


@pytest.mark.usefixtures("_no_fact_ledger")
def test_drafter_runs_once_on_the_configured_claude_pin(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []

    def _fn(prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> ClaudeResult:
        calls.append({"model": model, "effort": effort, "timeout_s": timeout_s})
        return _claude_result(model, _drafts_payload())

    sink: list[dict[str, Any]] = []
    drafted = _draft(tmp_path, _fn, sink=sink)
    assert drafted == _DRAFTS
    assert calls == [{"model": DRAFTER.model, "effort": DRAFTER.effort, "timeout_s": ghj.DRAFT_CALL_TIMEOUT_S}]
    assert approved_drafting_model_label(DRAFTER.model) == DRAFTER.label
    assert sink == [
        {
            "attempt": 1,
            "model_requested": DRAFTER.model,
            "model_reported": DRAFTER.model,
            "drafting_model_label": DRAFTER.label,
            "effort": DRAFTER.effort,
            "session_id": "session-draft-1",
            "usage": {"input_tokens": 500, "output_tokens": 90},
            "duration_seconds": 1.5,
            "transport": "claude_cli",
        }
    ]


@pytest.mark.usefixtures("_no_fact_ledger")
def test_a_openai_cli_answer_cannot_draft_and_there_is_no_fallback(tmp_path: Path) -> None:
    calls: list[str] = []

    def _openai_cli_fn(prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> OpenAICliResult:
        calls.append(model)
        return OpenAICliResult(
            model_requested=SLOT1_STANDARD.model,
            judge_model_label=approved_openai_cli_judge_model_label(SLOT1_STANDARD.model),
            effort=effort,
            status="SUCCESS",
            response=json.dumps(_drafts_payload()),
            structured_output=_drafts_payload(),
        )

    with pytest.raises(UnapprovedDraftingModelError):
        _draft(tmp_path, _openai_cli_fn)
    assert calls == [DRAFTER.model]


@pytest.mark.usefixtures("_no_fact_ledger")
def test_a_claude_cli_failure_fails_closed_without_a_backup_drafter(tmp_path: Path) -> None:
    calls: list[str] = []

    def _failing(prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> ClaudeResult:
        calls.append(model)
        raise ClaudeCliError("Claude CLI returned an error result (rate limited)")

    with pytest.raises(ClaudeCliError):
        _draft(tmp_path, _failing)
    assert calls == [DRAFTER.model]


@pytest.mark.usefixtures("_no_fact_ledger")
def test_a_draft_reported_by_another_claude_model_is_rejected(tmp_path: Path) -> None:
    profiles = yaml.safe_load(PROFILES.read_text(encoding="utf-8"))
    other = next(
        m
        for m in profiles["profiles"]["external_claude_generator"]["model_by_section"].values()
        if approved_drafting_model_label(m) != DRAFTER.label
    )

    def _fn(prompt: str, *, model: str, json_schema: dict, effort: str, timeout_s: int) -> ClaudeResult:
        return _claude_result(model, _drafts_payload(), reported=other)

    with pytest.raises(UnapprovedDraftingModelError):
        _draft(tmp_path, _fn)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda d: d["profiles"]["external_claude_generator"]["model_by_section"].update(
                competencies=SLOT1_STANDARD.model
            ),
            id="openai_cli_drafter",
        ),
        pytest.param(
            lambda d: d["profiles"]["external_claude_generator"]["model_by_section"].pop("competencies"),
            id="missing_pin",
        ),
        pytest.param(
            lambda d: d["profiles"]["external_claude_generator"]["effort_by_section"].pop("competencies"),
            id="missing_effort",
        ),
    ],
)
def test_drafter_pin_must_be_an_approved_claude_model_with_an_effort(tmp_path: Path, mutate) -> None:
    root = _repo_with_profiles(tmp_path, mutate)
    with pytest.raises(UnapprovedDraftingModelError):
        ghj.load_graph_hygiene_drafter_pin(root)
