#!/usr/bin/env python3
"""Live Keyless Clean-Slate LLM-as-a-Judge v3 Engine & Grounded Drafter for Agents Graph Hygiene.

Claude drafts, OpenAI CLI judges (``INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING``). Every judge model and reasoning
effort comes from the one OpenAI CLI judge pairing (``openai_cli_judge_pairing`` in ``config/provider_profiles.yaml``,
read by ``infrastructure.sdks_mcps.openai_cli_judge_pairing``); the drafter model comes from the Claude drafting
pin for competencies (``profiles.external_claude_generator``). No model id is spelled in this module.

Architecture:
- Stage A: Fast deterministic 6-scanner hygiene audit (`tools/audit_graph_hygiene_and_consolidation.py`).
- Stage B Triage (`graph_hygiene:forensic_item_triage`): one Judge v3 call on pairing Slot 1 at the
  ``standard`` tier, with content-hash caching; a borderline verdict (`0.80 <= score <= 0.90`) escalates to
  a second judge on pairing Slot 2: an independent OpenAI CLI call (its own ephemeral thread) that may use the same
  approved model (operator decision 12/20/2026); fail closed when it cannot produce a verdict. An escalation
  still needs a second judge family (the open two-family decision the plugin also enforces), so with
  OpenAI CLI-only judges a borderline item fails closed without the second call.
- Stage B Promotion Gate (`graph_hygiene:promotion_release_gate`): a mandatory 2-judge jury of two
  independent OpenAI CLI calls (pairing Slot 1 at the ``enhanced`` tier + Slot 2, two separate threads), each an
  approved OpenAI CLI model outside the writer's family (``anthropic``), sealing a hash-bound receipt at
  `artifacts/eval_harness/judge_receipts/agents_graph_hygiene_receipt.json`. The jury still needs two distinct
  judge families to PASS (the rule the core-governance plugin also enforces); every approved OpenAI CLI judge is
  in the openai family, so the jury fails closed until the operator settles that open decision.
- Quota failover: a judge whose model hits a quota, capacity or timeout error fails over to the pairing's
  selector model at the slot's own effort, only when that is a different model (with one approved model there
  is no backup, so the judge fails closed).
- Grounded Clone Drafting (`draft_grounded_skill_descriptions`): evidence-grounded rewriting by an approved
  Claude model through the keyless headless Claude CLI (no fallback model), strictly bound to verified
  linked facts, locked bullets, and allowed phrases, immediately verified fail-closed by Judge v3.

Every judge call goes through the keyless headless OpenAI CLI (``run_openai_cli_structured``). Receipts record the
requested model, effort, thread id, usage, transport and failover attempts; the OpenAI CLI never reports the
served model, so no receipt claims one.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import datetime as dt
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping, Sequence
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
RGE_SRC = REPO_ROOT / "resume_graph_engine" / "src"
for _p in (str(REPO_ROOT), str(RGE_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from apps_eval.graders.judge.blind_protocol import (  # noqa: E402
    OPENAI_CLI_EVALUATOR_KIND,
    count_jury_opinions,
    is_borderline_judge_result,
    same_family_second_opinion_families,
    same_family_second_opinion_kind,
    validate_blind_judge_verdict_provenance,
)
from apps_eval.graders.judge.v3_evaluator import (  # noqa: E402
    JudgeV3ProvenanceError,
    JudgeV3SchemaError,
    JudgeV3Scorecard,
    build_skipped_v3_scorecard,
    build_v3_evaluation_bundle,
    build_v3_response_schema,
    parse_and_seal_v3_verdict,
)
from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3  # noqa: E402
from infrastructure.sdks_mcps.openai_cli_transport import (  # noqa: E402
    TRANSPORT_ID as OPENAI_CLI_TRANSPORT_ID,
    OpenAICliModelUnavailableError,
    OpenAICliOutputInvalidError,
    OpenAICliResult,
    OpenAICliSchemaError,
    OpenAICliTimeoutError,
    OpenAICliToolUseError,
    OpenAICliTransportError,
    openai_cli_ready,
    is_openai_cli_model_quota_cooled_down,
    is_openai_cli_quota_error,
    mark_openai_cli_model_quota_exhausted,
    run_openai_cli_structured,
)
from infrastructure.sdks_mcps.openai_cli_judge_pairing import OpenAICliJudgePin, load_openai_cli_judge_pairing  # noqa: E402
from infrastructure.sdks_mcps.drafting_model_ssot import (  # noqa: E402
    WRITER_MODEL_FAMILY,
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    approved_drafting_model_label,
    assert_openai_cli_judge_model,
    assert_openai_cli_judge_panel,
    model_family,
)
from infrastructure.sdks_mcps.host_cli_drafting_transport import (  # noqa: E402
    TRANSPORT_ID as CLAUDE_TRANSPORT_ID,
    ClaudeResult,
    run_claude,
)

TRIAGE_PROFILE_ID = "graph_hygiene:forensic_item_triage"
PROMOTION_PROFILE_ID = "graph_hygiene:promotion_release_gate"
# The drafter (Claude) is the author of every judged artifact here, so no judge may share its family.
DEFAULT_AUTHOR_FAMILY = WRITER_MODEL_FAMILY
#: Judge tier per role (``openai_cli_judge_pairing.slot1.effort_by_tier``).
TRIAGE_JUDGE_TIER = "standard"
PROMOTION_JUDGE_TIER = "enhanced"
#: The Claude drafting pin this module drafts with (``profiles.external_claude_generator.*_by_section``).
DRAFTER_PROFILE_KEY = "external_claude_generator"
DRAFTER_SECTION = "competencies"
JUDGE_CALL_TIMEOUT_S = 240
DRAFT_CALL_TIMEOUT_S = 240
_REASONING_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
DEFAULT_CACHE_REL = Path("artifacts/governance/graph_hygiene_judge_cache.json")
DEFAULT_RECEIPT_REL = Path("artifacts/eval_harness/judge_receipts/agents_graph_hygiene_receipt.json")
DEFAULT_ARTIFACT_REL = Path("artifacts/eval_harness/judge_receipts/agents_graph_hygiene_artifact.json")
HIGH_RISK_CLUSTERS = frozenset(
    {
        "CLUSTER-01-QUARANTINE-SEARCH-LEAKS",
        "CLUSTER-02A-EXACT-DUPLICATE-SKILL-TWINS",
        "CLUSTER-02B-VERBATIM-CLONE-SKILL-GROUPS",
        "CLUSTER-02C-CAPABILITY-DOMAIN-CONSOLIDATION",
        "CLUSTER-03-STRANDED-VERIFIED-METRICS",
        "CLUSTER-06-INTERNAL-SKILL-PROMOTION-TRIAGE",
    }
)
_TEMPLATE_BOILERPLATE_PREFIXES = (
    "applies ",
    "delivers ",
    "capability domain:",
    "career epoch:",
    "career track ",
    "c0.3 graph-skill granularity node for ",
    "skill:",
    "node:",
)

#: Judge seam: called like ``run_openai_cli_structured(prompt, *, model, json_schema, effort, timeout_s)``.
JudgeCallFn = Callable[..., OpenAICliResult]
#: Drafter seam: called like ``run_claude(prompt, *, model, json_schema, effort, timeout_s)``.
DraftCallFn = Callable[..., ClaudeResult]


# A promotion jury (and a borderline escalation) must give this many independent opinions, counted by the
# core-governance jury rule (``count_jury_opinions``): distinct judge families, where the family core-governance
# allows (``openai`` from plugin 1.4.2, operator decision 12/20/2026) also counts a second, separate blind call.
# Under a plugin without that rule a one-family OpenAI CLI jury still fails closed.
MIN_JURY_OPINIONS = 2


class _EscalationSkipped(Exception):
    """Internal: the borderline escalation was blocked before any call (its reason is already recorded)."""


class NoEligibleJudgeModelError(OpenAICliTransportError):
    """Every candidate judge model was cooling down after a quota error or failed over."""


_SEALED_ENVELOPE_OPEN = '<sealed_blind_evaluation_envelope order="draft_before_source">\n'
_SEALED_ENVELOPE_CLOSE = "\n</sealed_blind_evaluation_envelope>"


def _verbatim_corpus(base_prompt: str, payload: Mapping[str, Any]) -> str:
    """Text a judge's ``evidence_span`` must be a substring of: the sealed envelope exactly as
    ``build_v3_evaluation_bundle`` rendered it into the prompt (insertion-ordered, wrapper keys
    included), plus the sorted payload so spans quoted from sorted renderings still verify.
    Rubric and task instructions stay outside the corpus, so they can never serve as evidence.
    """
    envelope = ""
    if _SEALED_ENVELOPE_OPEN in base_prompt:
        envelope = base_prompt.split(_SEALED_ENVELOPE_OPEN, 1)[1].split(_SEALED_ENVELOPE_CLOSE, 1)[0]
    return "\n".join((envelope, json.dumps(payload, ensure_ascii=False, sort_keys=True)))


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical_sha256(obj: Any) -> str:
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".ghj_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(tmp_name, path)
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _provider_profiles_path(repo_root: Path) -> Path:
    return Path(repo_root).resolve() / "config" / "provider_profiles.yaml"


@dataclass(frozen=True)
class GraphHygieneJudgeRoutes:
    """OpenAI CLI judge pins for each graph hygiene judge role, all read from the one OpenAI CLI judge pairing."""

    triage: OpenAICliJudgePin
    escalation: OpenAICliJudgePin
    promotion_first: OpenAICliJudgePin
    promotion_second: OpenAICliJudgePin
    backup_model: str
    pairing_status: str

    def with_backup(self, pin: OpenAICliJudgePin) -> tuple[OpenAICliJudgePin, ...]:
        """``pin`` then the selector model as its quota backup, at ``pin``'s own effort (deduplicated)."""
        return tuple(dict.fromkeys((pin, OpenAICliJudgePin(self.backup_model, pin.effort))))


def load_graph_hygiene_judge_routes(repo_root: Path = REPO_ROOT) -> GraphHygieneJudgeRoutes:
    """Judge routes from ``openai_cli_judge_pairing``: triage = Slot 1 (standard), escalation = Slot 2,
    promotion jury = Slot 1 (enhanced) + Slot 2, quota backup = the selector model.

    Fails closed with ``UnapprovedJudgeModelError`` when the pairing is missing or names an unapproved or
    writer-family model. Both judges of a panel may use one model: they are two independent calls.
    """
    pairing = load_openai_cli_judge_pairing(_provider_profiles_path(repo_root))
    routes = GraphHygieneJudgeRoutes(
        triage=pairing.slot1(TRIAGE_JUDGE_TIER),
        escalation=pairing.slot2(),
        promotion_first=pairing.slot1(PROMOTION_JUDGE_TIER),
        promotion_second=pairing.slot2(),
        backup_model=pairing.selector().model,
        pairing_status=pairing.status,
    )
    assert_openai_cli_judge_model(routes.backup_model, writer_family=WRITER_MODEL_FAMILY, context="graph hygiene quota backup")
    assert_openai_cli_judge_panel(
        (routes.triage.model, routes.escalation.model),
        writer_family=WRITER_MODEL_FAMILY,
        context="graph hygiene triage + escalation",
    )
    assert_openai_cli_judge_panel(
        (routes.promotion_first.model, routes.promotion_second.model),
        writer_family=WRITER_MODEL_FAMILY,
        context="graph hygiene promotion jury",
    )
    return routes


@dataclass(frozen=True)
class ClaudeDraftingPin:
    """The approved Claude model and reasoning effort the grounded drafter runs on."""

    model: str
    effort: str
    label: str


def load_graph_hygiene_drafter_pin(repo_root: Path = REPO_ROOT) -> ClaudeDraftingPin:
    """Drafter pin from ``profiles.external_claude_generator.{model,effort}_by_section.competencies``.

    Fails closed with ``UnapprovedDraftingModelError`` when the pin is missing, is not an approved Claude
    drafting model, or has no valid effort. There is no fallback drafter.
    """
    cfg_path = _provider_profiles_path(repo_root)
    try:
        doc = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise UnapprovedDraftingModelError(f"cannot read the drafting pin from {cfg_path}: {exc}") from exc
    profile = ((doc.get("profiles") if isinstance(doc, Mapping) else None) or {}).get(DRAFTER_PROFILE_KEY)
    profile = profile if isinstance(profile, Mapping) else {}
    model = str((profile.get("model_by_section") or {}).get(DRAFTER_SECTION) or "").strip()
    effort = str((profile.get("effort_by_section") or {}).get(DRAFTER_SECTION) or "").strip().lower()
    where = f"profiles.{DRAFTER_PROFILE_KEY}.*_by_section.{DRAFTER_SECTION} in {cfg_path}"
    if not model:
        raise UnapprovedDraftingModelError(f"no drafting model at {where}")
    label = approved_drafting_model_label(model)
    if effort not in _REASONING_EFFORTS:
        raise UnapprovedDraftingModelError(
            f"drafting effort {effort or None!r} at {where} is not one of {sorted(_REASONING_EFFORTS)}", observed=effort
        )
    return ClaudeDraftingPin(model=model, effort=effort, label=label)


@dataclass(frozen=True)
class _JudgeCall:
    """One successful OpenAI CLI judge call plus the failover attempts that preceded it."""

    model: str
    effort: str
    result: OpenAICliResult
    attempts: tuple[dict[str, str], ...]


def _require_openai_cli_judge_result(res: Any, *, model: str) -> OpenAICliResult:
    """A judge answer must be an OpenAI CLI receipt for the model that was requested (never a Claude result)."""
    transport = str(getattr(res, "transport", "") or "")
    if transport != OPENAI_CLI_TRANSPORT_ID:
        raise UnapprovedJudgeModelError(
            f"judge call for {model!r} returned a {transport or 'unknown'!r} result, not an OpenAI CLI receipt",
            observed=transport or None,
        )
    requested = assert_openai_cli_judge_model(
        getattr(res, "model_requested", ""), writer_family=WRITER_MODEL_FAMILY, context="graph hygiene judge receipt"
    )
    if requested != model:
        raise UnapprovedJudgeModelError(f"judge receipt names {requested!r} but {model!r} was requested", observed=requested)
    if getattr(res, "model_reported", None) is not None:
        raise UnapprovedJudgeModelError(
            "an OpenAI CLI receipt never reports a served model; this result claims one", observed=str(res.model_reported)
        )
    return res


def _call_judge_with_quota_failover(
    *,
    prompt: str,
    candidates: Sequence[OpenAICliJudgePin],
    json_schema: dict[str, Any],
    call_fn: JudgeCallFn | None = None,
    context: str,
) -> _JudgeCall:
    """Call the first usable candidate; fail over on quota, capacity, timeout or tool-use/invalid-output errors.

    Every candidate must be an approved OpenAI CLI judge outside the writer's family; each model is tried at most
    once, and when no candidate is left the call fails closed with :class:`NoEligibleJudgeModelError`. Every
    call is its own ephemeral OpenAI CLI thread. A schema error fails closed at once.
    """
    runner = call_fn or run_openai_cli_structured
    attempts: list[dict[str, str]] = []
    seen: set[str] = set()
    last_err: OpenAICliTransportError | None = None
    for pin in candidates:
        model = assert_openai_cli_judge_model(pin.model, writer_family=WRITER_MODEL_FAMILY, context=context)
        if model in seen:
            continue
        seen.add(model)
        if is_openai_cli_model_quota_cooled_down(model):
            attempts.append({"model": model, "effort": pin.effort, "outcome": "skipped_quota_cooldown"})
            continue
        try:
            res = runner(prompt, model=model, json_schema=json_schema, effort=pin.effort, timeout_s=JUDGE_CALL_TIMEOUT_S)
        except OpenAICliSchemaError:
            raise
        except OpenAICliTransportError as exc:
            if is_openai_cli_quota_error(exc) or isinstance(exc, (OpenAICliModelUnavailableError, OpenAICliTimeoutError)):
                mark_openai_cli_model_quota_exhausted(model, str(exc))
                outcome = "quota_or_capacity_failover"
            elif isinstance(exc, (OpenAICliToolUseError, OpenAICliOutputInvalidError)):
                outcome = "invalid_output_failover"
            else:
                raise
            attempts.append({"model": model, "effort": pin.effort, "outcome": outcome, "error": type(exc).__name__})
            last_err = exc
            continue
        return _JudgeCall(
            model=model,
            effort=pin.effort,
            result=_require_openai_cli_judge_result(res, model=model),
            attempts=tuple(attempts),
        )
    raise NoEligibleJudgeModelError(
        f"No eligible OpenAI CLI judge model for {context}: candidates={[p.model for p in candidates]} attempts={attempts}"
    ) from last_err


def _assert_independent_calls(calls: Sequence[_JudgeCall], *, context: str) -> list[str]:
    """Thread ids of a panel's calls; fail closed unless every call ran on its own OpenAI CLI thread."""
    threads = [str(c.result.thread_id or "").strip() for c in calls]
    if any(not t for t in threads) or len(set(threads)) != len(threads):
        raise UnapprovedJudgeModelError(f"{context}: judge verdicts are not independent OpenAI CLI calls (thread ids {threads!r})")
    return threads


def _raw_response_sha256(res: OpenAICliResult) -> str:
    """SHA-256 of a judge call's raw response text (its structured output when the text is empty)."""
    raw_obj = res.structured_output if isinstance(res.structured_output, dict) else res.response
    raw_text = str(res.response or "") or json.dumps(raw_obj, sort_keys=True)
    return hashlib.sha256(raw_text.encode("utf-8")).hexdigest()


def _judge_scorecard_receipt(card: JudgeV3Scorecard, call: _JudgeCall, *, prompt_sha256: str) -> dict[str, Any]:
    """Scorecard dict plus the call receipt: requested model, effort, thread id, transport, failover trail.

    ``prompt_sha256`` is the hash of the blind prompt the call was sent; with the call's thread id and raw
    response hash it lets :func:`count_jury_opinions` tell two separate blind calls of one family apart.
    """
    out = card.to_dict()
    out.pop("conversation_id", None)
    out.update(
        {
            "requested_model_id": call.model,
            "prompt_sha256": prompt_sha256,
            "raw_response_sha256": _raw_response_sha256(call.result),
            "model_reported": None,
            "effort": call.effort,
            "thread_id": call.result.thread_id,
            "transport": call.result.transport,
            "duration_seconds": call.result.duration_seconds,
            "quota_failover_attempts": [dict(a) for a in call.attempts],
        }
    )
    return out


def _is_openai_cli_judged_entry(entry: Mapping[str, Any]) -> bool:
    """A cached verdict counts only when every judge behind it was an approved OpenAI CLI model (no legacy judges)."""
    if entry.get("judge_transport") != OPENAI_CLI_TRANSPORT_ID:
        return False
    models = entry.get("judge_model_ids")
    if not isinstance(models, list) or not models:
        return False
    try:
        assert_openai_cli_judge_panel(models, writer_family=WRITER_MODEL_FAMILY, context="graph hygiene judge cache")
    except UnapprovedJudgeModelError:
        return False
    return True


def _load_cache(cache_path: Path) -> dict[str, Any]:
    if cache_path.is_file():
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
                return raw
        except (OSError, json.JSONDecodeError):
            pass
    return {"schema_version": "agents.graph_hygiene_judge_cache.v1", "entries": {}}


def _save_cache_entry(cache_path: Path, cache_key: str, entry: Mapping[str, Any]) -> None:
    doc = _load_cache(cache_path)
    doc["entries"][cache_key] = dict(entry)
    doc["updated_at_utc"] = _utc_now_iso()
    _atomic_write_json(cache_path, doc)


def _sanitize_item_for_blind_triage(cluster_id: str, item: Mapping[str, Any]) -> dict[str, Any]:
    """Build cold-reader item packet stripped of rule-based recommended/confidence priming."""
    clean_options: list[dict[str, Any]] = []
    for opt in item.get("options") or []:
        if not isinstance(opt, Mapping):
            continue
        clean_options.append(
            {
                "option_id": str(opt.get("option_id") or ""),
                "label": str(opt.get("label") or ""),
                "action_kind": str(opt.get("action_kind") or ""),
                "impact": str(opt.get("impact") or ""),
            }
        )

    evidence: dict[str, Any] = {}
    for k in (
        "item_key",
        "reason",
        "shared_label",
        "survivor_node_id",
        "survivor_label",
        "retired_node_id",
        "retired_label",
        "shared_description_prefix",
        "member_ids",
        "member_labels",
        "metric_id",
        "label",
        "employer",
        "candidate_skill_ids",
        "node_id",
        "node_type",
        "activation_status",
        "support_level",
        "fact_edges",
        "bullet_edges",
        "metric_edges",
        "edge_count",
        "target_relpath",
        "suggested_label",
        "path_exists",
        "sibling_links_count",
        "sibling_links_per_node",
        "kind",
        "disposition",
    ):
        if k in item and item[k] is not None:
            evidence[k] = item[k]

    for prof_key in ("survivor_profile", "retired_profile", "node_profile", "metric_profile"):
        prof = item.get(prof_key)
        if isinstance(prof, Mapping):
            evidence[prof_key] = {
                pk: prof.get(pk)
                for pk in (
                    "node_id",
                    "node_type",
                    "label",
                    "description",
                    "activation_status",
                    "support_level",
                    "external_eligible",
                    "employer",
                    "pillar",
                    "subpillar",
                    "domain_id",
                    "visibility_rule",
                    "external_claim_policy",
                    "allowed_phrases",
                    "linked_fact_details",
                    "linked_metric_details",
                )
                if prof.get(pk) not in (None, "", [])
            }

    for list_prof_key in ("member_profiles", "candidate_skill_profiles"):
        profs = item.get(list_prof_key)
        if isinstance(profs, list) and profs:
            evidence[list_prof_key] = [
                {
                    pk: p.get(pk)
                    for pk in (
                        "node_id",
                        "label",
                        "description",
                        "support_level",
                        "pillar",
                        "subpillar",
                        "domain_id",
                        "allowed_phrases",
                        "linked_fact_details",
                    )
                    if p.get(pk) not in (None, "", [])
                }
                for p in profs
                if isinstance(p, Mapping)
            ]

    return {
        "cluster_id": str(cluster_id),
        "item_key": str(item.get("item_key") or item.get("node_id") or item.get("metric_id") or "item"),
        "evidence": evidence,
        "available_options": clean_options,
    }


def _triage_response_schema(profile: Any) -> dict[str, Any]:
    schema = build_v3_response_schema(profile)
    props = dict(schema.get("properties") or {})
    props["recommended_option_id"] = {
        "type": "string",
        "description": "Option ID from available_options best supported by the observed evidence, or empty string if none apply.",
    }
    props["forensic_rationale"] = {
        "type": "string",
        "description": "Concise 1-to-2 sentence evidence-backed explanation for the operator.",
    }
    schema["properties"] = props
    req = list(schema.get("required") or [])
    for k in ("recommended_option_id", "forensic_rationale"):
        if k not in req:
            req.append(k)
    schema["required"] = req
    return schema


def compute_item_cache_key(
    *,
    cluster_id: str,
    item: Mapping[str, Any],
    rubric_sha256: str,
    profile_id: str = TRIAGE_PROFILE_ID,
) -> str:
    packet = _sanitize_item_for_blind_triage(cluster_id, item)
    return _canonical_sha256(
        {
            "profile_id": profile_id,
            "rubric_sha256": rubric_sha256,
            "packet": packet,
        }
    )


def hydrate_audit_report_with_cached_judges(
    report: dict[str, Any],
    *,
    repo_root: Path = REPO_ROOT,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """Attach cached live Judge v3 verdicts onto matching audit items without making network/CLI calls."""
    resolved_root = Path(repo_root).resolve()
    cpath = Path(cache_path).resolve() if cache_path is not None else (resolved_root / DEFAULT_CACHE_REL)
    cache_doc = _load_cache(cpath)
    # Only verdicts from approved OpenAI CLI judges count; a legacy verdict from any other judge is ignored.
    entries = {
        k: v for k, v in (cache_doc.get("entries") or {}).items() if isinstance(v, dict) and _is_openai_cli_judged_entry(v)
    }
    if not entries:
        return report

    try:
        reg = JudgeRubricRegistryV3.load(resolved_root / "config/governance/judge_rubrics_v3.json")
        rsha = reg.rubric_sha256
    except (OSError, ValueError):
        return report

    by_item_key: dict[str, dict[str, Any]] = {}
    for entry in entries.values():
        if entry.get("item_key") and entry.get("rubric_sha256") == rsha:
            by_item_key[str(entry["item_key"])] = entry

    for cluster in report.get("hitl_clusters") or []:
        cid = str(cluster.get("cluster_id") or "")
        judged_count = 0
        for item in cluster.get("items") or []:
            ck = compute_item_cache_key(cluster_id=cid, item=item, rubric_sha256=rsha)
            hit = entries.get(ck) or by_item_key.get(str(item.get("item_key") or ""))
            if isinstance(hit, dict) and hit.get("llm_judge_executed"):
                item["judge_verdict"] = {**hit, "cache_hit": True}
                judged_count += 1
        meta = cluster.setdefault("judge_metadata", {})
        if isinstance(meta, dict):
            meta["judged_item_count"] = judged_count
    return report


def evaluate_hygiene_item_v3(
    *,
    cluster_id: str,
    item: Mapping[str, Any],
    repo_root: Path = REPO_ROOT,
    cache_path: Path | None = None,
    force_refresh: bool = False,
    escalate_borderline: bool = True,
    call_fn: JudgeCallFn | None = None,
) -> dict[str, Any]:
    """Run Stage B live keyless OpenAI CLI Judge v3 forensic evaluation on one graph hygiene item (with cache).

    Triage runs on pairing Slot 1 (standard tier); a borderline verdict escalates to Slot 2 as a second,
    independent OpenAI CLI call (a different thread from the triage call). When escalation is required but cannot produce a verdict, the item
    fails closed (not passed, ``escalation_blocked_reason`` set) and the result is not cached.
    """
    resolved_root = Path(repo_root).resolve()
    reg = JudgeRubricRegistryV3.load(resolved_root / "config/governance/judge_rubrics_v3.json")
    packet = _sanitize_item_for_blind_triage(cluster_id, item)
    item_key = packet["item_key"]
    cpath = Path(cache_path).resolve() if cache_path is not None else (resolved_root / DEFAULT_CACHE_REL)
    cache_key = compute_item_cache_key(cluster_id=cluster_id, item=item, rubric_sha256=reg.rubric_sha256)

    if not force_refresh:
        cached = (_load_cache(cpath).get("entries") or {}).get(cache_key)
        if isinstance(cached, dict) and cached.get("llm_judge_executed") is True and _is_openai_cli_judged_entry(cached):
            return {**cached, "cache_hit": True}

    bundle, profile, base_prompt = build_v3_evaluation_bundle(
        profile_token=TRIAGE_PROFILE_ID,
        artifact_id=item_key,
        raw_input=packet,
        author_model_family=DEFAULT_AUTHOR_FAMILY,
        registry=reg,
        repo_root=resolved_root,
    )
    triage_instruction = (
        "\nTASK: Evaluate this evidence-graph hygiene item strictly from the facts, locked bullets, "
        "descriptions, and edges inside BLIND_EVALUATION_PACKET. Do NOT call any tools or write files; "
        "return ONLY strict JSON matching the schema, selecting the single cleanest option_id from "
        "available_options (if provided) in `recommended_option_id` and a concise 1-to-2 sentence "
        "`forensic_rationale`. Every NO check MUST include a verbatim substring copied directly from "
        "BLIND_EVALUATION_PACKET in `evidence_span`.\n"
    )
    prompt = base_prompt + triage_instruction
    prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    schema = _triage_response_schema(profile)
    corpus = _verbatim_corpus(base_prompt, bundle.payload)

    if call_fn is None:
        ok, reason = openai_cli_ready()
        if not ok:
            skipped = build_skipped_v3_scorecard(
                bundle=bundle,
                profile=profile,
                rubric_sha256=reg.rubric_sha256,
                reason=f"BLOCKED_IDE_CLI_UNAVAILABLE:{reason}",
            )
            return {
                **skipped.to_dict(),
                "item_key": item_key,
                "cluster_id": cluster_id,
                "cache_hit": False,
                "escalated_to_jury": False,
                "recommended_option_id": "",
                "forensic_rationale": reason,
            }

    routes = load_graph_hygiene_judge_routes(resolved_root)

    def _run_one(
        candidates: Sequence[OpenAICliJudgePin], *, context: str
    ) -> tuple[JudgeV3Scorecard, dict[str, Any], _JudgeCall]:
        call = _call_judge_with_quota_failover(
            prompt=prompt,
            candidates=candidates,
            json_schema=schema,
            call_fn=call_fn,
            context=context,
        )
        res = call.result
        raw_obj = res.structured_output if isinstance(res.structured_output, dict) else res.response
        parsed_raw = raw_obj if isinstance(raw_obj, dict) else json.loads(str(raw_obj))
        card = parse_and_seal_v3_verdict(
            parsed_raw,
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            judge_model_id=call.model,
            verify_verbatim_in=corpus,
            conversation_id=res.thread_id or None,
            usage=res.usage,
        )
        return card, parsed_raw, call

    primary_card, primary_raw, primary_call = _run_one(
        routes.with_backup(routes.triage), context="graph hygiene triage judge"
    )
    judged: list[tuple[JudgeV3Scorecard, _JudgeCall]] = [(primary_card, primary_call)]
    escalated = False
    escalation_blocked_reason = ""

    if (
        escalate_borderline
        and primary_card.normalized_unit_score is not None
        and is_borderline_judge_result(primary_card.normalized_unit_score, profile=profile)
    ):
        escalation_candidates = routes.with_backup(routes.escalation)
        triage_family = model_family(primary_call.model)
        if (
            all(model_family(p.model) == triage_family for p in escalation_candidates)
            and triage_family not in same_family_second_opinion_families()
        ):
            # The escalation must be a second opinion. A same-family call counts only for a family core-governance
            # allows (openai from plugin 1.4.2); under any other plugin it fails closed without a call.
            escalation_blocked_reason = (
                f"BLOCKED_ESCALATION_NEEDS_SECOND_FAMILY:every escalation candidate shares the triage judge's "
                f"family {triage_family!r} and the loaded core-governance allows no same-family second opinion"
            )
        try:
            if escalation_blocked_reason:
                raise _EscalationSkipped(escalation_blocked_reason)
            second_card, _, second_call = _run_one(
                escalation_candidates,
                context="graph hygiene borderline escalation judge",
            )
            assert_openai_cli_judge_panel(
                (primary_call.model, second_call.model),
                writer_family=WRITER_MODEL_FAMILY,
                context="graph hygiene triage + escalation",
            )
            _assert_independent_calls((primary_call, second_call), context="graph hygiene triage + escalation")
            judged.append((second_card, second_call))
            escalated = True
            opinions, notes = count_jury_opinions(
                [_judge_scorecard_receipt(c, k, prompt_sha256=prompt_sha256) for c, k in judged],
                author_model_family=bundle.author_model_family,
            )
            if opinions < MIN_JURY_OPINIONS:
                escalation_blocked_reason = f"BLOCKED_ESCALATION_NOT_A_SECOND_OPINION:{opinions}<{MIN_JURY_OPINIONS}:{notes}"
        except _EscalationSkipped:
            pass
        except (OpenAICliTransportError, UnapprovedJudgeModelError, JudgeV3SchemaError, JudgeV3ProvenanceError, ValueError) as exc:
            escalation_blocked_reason = f"BLOCKED_ESCALATION_JUDGE_UNUSABLE:{type(exc).__name__}:{exc}"

    cards = [card for card, _ in judged]
    judge_models = [call.model for _, call in judged]
    distinct_fams = sorted({c.judge_model_family for c in cards if c.judge_model_family})
    scores = [float(c.normalized_unit_score) for c in cards if c.normalized_unit_score is not None]
    agg_score = round(min(scores), 4) if scores else None
    agg_passed = all(c.passed for c in cards) and not escalation_blocked_reason
    agg_veto = any(c.critical_veto_triggered for c in cards)

    jury_cards = [_judge_scorecard_receipt(card, call, prompt_sha256=prompt_sha256) for card, call in judged]
    out: dict[str, Any] = {
        **_judge_scorecard_receipt(primary_card, primary_call, prompt_sha256=prompt_sha256),
        "item_key": item_key,
        "cluster_id": cluster_id,
        "rubric_sha256": reg.rubric_sha256,
        "passed": agg_passed,
        "verdict": "PASS" if agg_passed else "FAIL",
        "status": "PASSED" if agg_passed else "FAILED",
        "normalized_unit_score": agg_score,
        "overall_score": agg_score,
        "critical_veto_triggered": agg_veto,
        "judge_transport": OPENAI_CLI_TRANSPORT_ID,
        "judge_pairing_status": routes.pairing_status,
        "judge_model_ids": judge_models,
        "judge_thread_ids": [call.result.thread_id for _, call in judged],
        "distinct_judge_models": len(set(judge_models)),
        "judge_model_families": distinct_fams,
        "distinct_families": len(distinct_fams),
        "escalated_to_jury": escalated,
        "escalation_blocked_reason": escalation_blocked_reason,
        "jury_scorecards": jury_cards,
        "recommended_option_id": str(primary_raw.get("recommended_option_id") or "").strip(),
        "forensic_rationale": str(primary_raw.get("forensic_rationale") or primary_card.cold_read_takeaway).strip(),
        "evaluated_at_utc": _utc_now_iso(),
        "cache_key": cache_key,
        "cache_hit": False,
    }
    if not escalation_blocked_reason:
        # A verdict whose required escalation could not run is never cached, so a later run retries it.
        _save_cache_entry(cpath, cache_key, out)
    return out


def evaluate_hygiene_cluster_v3(
    *,
    cluster: Mapping[str, Any],
    repo_root: Path = REPO_ROOT,
    cache_path: Path | None = None,
    force_refresh: bool = False,
    max_items: int | None = None,
    max_workers: int = 4,
    call_fn: JudgeCallFn | None = None,
) -> list[dict[str, Any]]:
    """Evaluate items in one graph hygiene cluster via live cached Judge v3 with bounded concurrency."""
    cid = str(cluster.get("cluster_id") or "")
    items = list(cluster.get("items") or [])
    if max_items is not None and max_items > 0:
        items = items[:max_items]
    if not items:
        return []

    results_by_idx: dict[int, dict[str, Any]] = {}
    worker_count = max(1, min(int(max_workers), len(items)))
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        future_map = {
            pool.submit(
                evaluate_hygiene_item_v3,
                cluster_id=cid,
                item=it,
                repo_root=repo_root,
                cache_path=cache_path,
                force_refresh=force_refresh,
                call_fn=call_fn,
            ): idx
            for idx, it in enumerate(items)
        }
        for fut in as_completed(future_map):
            idx = future_map[fut]
            results_by_idx[idx] = fut.result()
    return [results_by_idx[i] for i in range(len(items))]


def evaluate_hygiene_promotion_jury_v3(
    *,
    diff_packet: Mapping[str, Any],
    repo_root: Path = REPO_ROOT,
    receipt_path: Path | None = None,
    artifact_path: Path | None = None,
    call_fn: JudgeCallFn | None = None,
) -> dict[str, Any]:
    """Mandatory 2-judge promotion gate of two independent OpenAI CLI calls sealing a hash-bound PR receipt.

    Juror 1 = pairing Slot 1 (enhanced tier), juror 2 = pairing Slot 2; each fails over to the selector model
    at its own effort when that is a different model. The jurors are approved OpenAI CLI models outside the
    writer's family, on two separate OpenAI CLI threads (they may share a model); any unusable verdict seals a FAIL
    receipt.
    """
    resolved_root = Path(repo_root).resolve()
    target_receipt = Path(receipt_path).resolve() if receipt_path is not None else (resolved_root / DEFAULT_RECEIPT_REL)
    target_artifact = Path(artifact_path).resolve() if artifact_path is not None else (resolved_root / DEFAULT_ARTIFACT_REL)

    artifact_payload = {
        "schema_version": "agents.graph_hygiene_promotion_artifact.v1",
        "generated_at_utc": _utc_now_iso(),
        "diff_packet": dict(diff_packet),
    }
    _atomic_write_json(target_artifact, artifact_payload)

    reg = JudgeRubricRegistryV3.load(resolved_root / "config/governance/judge_rubrics_v3.json")
    bundle, profile, base_prompt = build_v3_evaluation_bundle(
        profile_token=PROMOTION_PROFILE_ID,
        artifact_id="agents_graph_hygiene_promotion",
        raw_input=artifact_payload,
        author_model_family=DEFAULT_AUTHOR_FAMILY,
        registry=reg,
        artifact_path=target_artifact,
        repo_root=resolved_root,
    )
    promo_instruction = (
        "\nTASK: Perform an independent release-critical forensic audit of the applied evidence-graph hygiene "
        "mutations in the sealed evaluation envelope. Check strictly for fabricated provenance anchors, ungrounded "
        "skill descriptions, unintended node loss, and quarantine leaks. Do NOT invoke any tools or write "
        "files; output ONLY the JSON object matching the schema. Every check (both YES and NO verdicts) MUST "
        "include a non-empty verbatim substring copied directly from the packet in `evidence_span`.\n"
    )
    prompt = base_prompt + promo_instruction
    schema = build_v3_response_schema(profile)
    corpus = _verbatim_corpus(base_prompt, bundle.payload)

    def _seal_fail_receipt(reason: str) -> dict[str, Any]:
        # The ledger is already mutated when this gate runs; an unusable jury must still seal a FAIL receipt
        # rather than abort the apply without one.
        failed = build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            reason=reason,
        )
        fail_receipt = {
            **failed.to_dict(),
            "blocked_reason": failed.status,
            "status": "FAIL",
            "verdict": "FAIL",
            "passed": False,
            "judge_transport": OPENAI_CLI_TRANSPORT_ID,
            "judge_model_ids": [],
            "judge_thread_ids": [],
            "distinct_judge_models": 0,
            "judge_model_families": [],
            "distinct_families": 0,
            "artifact_path": str(target_artifact),
            "receipt_path": str(target_receipt),
            "evaluated_at_utc": _utc_now_iso(),
        }
        fail_receipt.pop("conversation_id", None)
        _atomic_write_json(target_receipt, fail_receipt)
        return fail_receipt

    if call_fn is None:
        ok, reason = openai_cli_ready()
        if not ok:
            return _seal_fail_receipt(f"BLOCKED_IDE_CLI_UNAVAILABLE:{reason}")

    try:
        routes = load_graph_hygiene_judge_routes(resolved_root)
    except UnapprovedJudgeModelError as exc:
        return _seal_fail_receipt(f"BLOCKED_JUDGE_PAIRING_INVALID:{exc}")

    ledger_path = target_receipt.parent.parent / "judge_attempt_ledger.jsonl"
    log_dir = target_receipt.parent / "cli_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()

    def _run_jury_member(candidates: Sequence[OpenAICliJudgePin]) -> tuple[JudgeV3Scorecard, dict[str, Any], _JudgeCall]:
        call = _call_judge_with_quota_failover(
            prompt=prompt,
            candidates=candidates,
            json_schema=schema,
            call_fn=call_fn,
            context="graph hygiene promotion jury",
        )
        res = call.result
        raw_obj = res.structured_output if isinstance(res.structured_output, dict) else res.response
        card = parse_and_seal_v3_verdict(
            raw_obj,
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            judge_model_id=call.model,
            artifact_disk_path=target_artifact,
            verify_verbatim_in=corpus,
            conversation_id=res.thread_id or None,
            usage=res.usage,
        )
        raw_text = str(res.response or "") or json.dumps(raw_obj, sort_keys=True)
        raw_sha = _raw_response_sha256(res)
        # Both jurors may share one model, so the log name carries the call's own thread id to keep them apart.
        thread_tag = re.sub(r"[^A-Za-z0-9-]", "", str(res.thread_id or ""))[:12] or "nothread"
        stream_log_path = log_dir / f"promotion_{call.model}_{thread_tag}_{raw_sha[:12]}.stream.jsonl"
        stream_line = json.dumps(
            {
                "type": "init",
                "model": call.model,
                "effort": call.effort,
                "transport": res.transport,
                "thread_id": res.thread_id,
                "raw_response_sha256": raw_sha,
            }
        )
        stream_log_path.write_text(stream_line + "\n" + raw_text.strip() + "\n", encoding="utf-8")
        try:
            # Hash-chained judge attempt ledger owned by the core-governance plugin; the Studio promotion
            # verifier (governed_branch_promoter.verify_studio_promotion_judge_receipt) reads it back.
            from infrastructure.config.core_governance_paths import core_governance_mcp_dir

            core_mcp = core_governance_mcp_dir()
            if str(core_mcp) not in sys.path:
                sys.path.insert(0, str(core_mcp))
            from judge_attempt_ledger_v3 import append_judge_attempt

            append_judge_attempt(
                ledger_path,
                artifact_sha256=bundle.artifact_sha256,
                profile_id=PROMOTION_PROFILE_ID,
                bundle_digest=bundle.bundle_digest,
                requested_model_id=call.model,
                judge_model_family=card.judge_model_family,
                pass1_prompt_sha256=prompt_sha,
                pass2_prompt_sha256=prompt_sha,
                pass1_raw_stdout_sha256=raw_sha,
                pass2_raw_stdout_sha256=raw_sha,
                raw_response_sha256=raw_sha,
                verdict="PASS" if card.passed else "FAIL",
                normalized_unit_score=float(card.normalized_unit_score or 0.0),
                probe_mode="standard",
                case_id="agents_graph_hygiene_promotion",
                extra={
                    "effort": call.effort,
                    "transport": res.transport,
                    "thread_id": res.thread_id,
                    "quota_failover_attempts": [dict(a) for a in call.attempts],
                },
            )
        except (ImportError, OSError, ValueError) as exc:
            raise RuntimeError(f"Failed recording judge attempt ledger: {exc}") from exc
        card_dict = _judge_scorecard_receipt(card, call, prompt_sha256=prompt_sha)
        card_dict["stream_log_path"] = str(stream_log_path)
        return card, card_dict, call

    first_candidates = routes.with_backup(routes.promotion_first)
    second_candidates = routes.with_backup(routes.promotion_second)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_jury_member, first_candidates)
        f2 = pool.submit(_run_jury_member, second_candidates)
        try:
            card_1, dict_1, call_1 = f1.result()
            card_2, dict_2, call_2 = f2.result()
            jury_models = list(
                assert_openai_cli_judge_panel(
                    (call_1.model, call_2.model),
                    writer_family=WRITER_MODEL_FAMILY,
                    context="graph hygiene promotion jury",
                )
            )
            jury_threads = _assert_independent_calls((call_1, call_2), context="graph hygiene promotion jury")
        except (OpenAICliTransportError, UnapprovedJudgeModelError, JudgeV3SchemaError, JudgeV3ProvenanceError, ValueError) as exc:
            return _seal_fail_receipt(f"BLOCKED_JURY_VERDICT_UNUSABLE:{type(exc).__name__}:{exc}")

    cards = [card_1, card_2]
    card_dicts = [dict_1, dict_2]
    distinct_fams = sorted({c.judge_model_family for c in cards if c.judge_model_family})
    scores = [float(c.normalized_unit_score) for c in cards if c.normalized_unit_score is not None]
    min_score = round(min(scores), 4) if scores else 0.0
    # Two independent opinions under the core-governance jury rule: two families, or two separate blind calls of
    # a family core-governance allows (openai from plugin 1.4.2); otherwise the jury fails closed.
    jury_opinions, opinion_notes = count_jury_opinions(card_dicts, author_model_family=bundle.author_model_family)
    same_family_opinion = jury_opinions > len(distinct_fams)
    all_passed = all(c.passed for c in cards) and len(set(jury_threads)) >= 2 and jury_opinions >= MIN_JURY_OPINIONS
    any_veto = any(c.critical_veto_triggered for c in cards)

    head_sha = _git_stdout(resolved_root, "rev-parse", "HEAD")
    base_sha = _git_stdout(resolved_root, "merge-base", "main", "HEAD") or head_sha

    receipt: dict[str, Any] = {
        "schema_version": "agents.graph_hygiene_promotion_judge_receipt.v1",
        "surface_id": "agents_graph_hygiene",
        "profile_id": PROMOTION_PROFILE_ID,
        "rubric_sha256": reg.rubric_sha256,
        "artifact_id": bundle.artifact_id,
        "artifact_sha256": bundle.artifact_sha256,
        "artifact_path": str(target_artifact),
        "receipt_path": str(target_receipt),
        "attempt_ledger_path": str(ledger_path),
        "head_sha": head_sha,
        "base_sha": base_sha,
        "bundle_digest": bundle.bundle_digest,
        "author_model_family": bundle.author_model_family,
        "judge_model_id": card_1.judge_model_id,
        "judge_model_family": card_1.judge_model_family,
        "judge_transport": OPENAI_CLI_TRANSPORT_ID,
        "judge_pairing_status": routes.pairing_status,
        "judge_model_ids": jury_models,
        "judge_efforts": [call_1.effort, call_2.effort],
        "judge_thread_ids": jury_threads,
        "independent_judge_calls": len(set(jury_threads)),
        "distinct_judge_models": len(set(jury_models)),
        "judge_model_families": distinct_fams,
        "distinct_families": len(distinct_fams),
        "jury_opinions": jury_opinions,
        "jury_opinion_notes": opinion_notes,
        "second_opinion_kind": same_family_second_opinion_kind() if same_family_opinion else "",
        "evaluator_kind": OPENAI_CLI_EVALUATOR_KIND,
        "llm_judge_executed": True,
        "deterministic_priming_stripped": bundle.deterministic_priming_stripped,
        "judge_input_keys": list(bundle.judge_input_keys),
        "external_http_call_count": 0,
        "normalized_unit_score": min_score,
        "overall_score": min_score,
        "pass_threshold": profile.pass_threshold,
        "critical_veto_triggered": any_veto,
        "passed": all_passed,
        "verdict": "PASS" if all_passed else "FAIL",
        "status": "PASS" if all_passed else "FAIL",
        "cold_read_takeaway": card_1.cold_read_takeaway,
        "failed_check_ids": sorted({cid for c in cards for cid in c.failed_check_ids}),
        "failure_tags": sorted({tag for c in cards for tag in c.failure_tags}),
        "jury_scorecards": card_dicts,
        "evaluated_at_utc": _utc_now_iso(),
    }

    # Independence is enforced on calls above (two separate OpenAI CLI threads); provenance re-counts the opinions from
    # the jury scorecards with the same core-governance rule.
    prov_ok, prov_reasons = validate_blind_judge_verdict_provenance(
        receipt,
        expected_bundle_digest=bundle.bundle_digest,
        expected_artifact_sha256=bundle.artifact_sha256,
        artifact_disk_path=target_artifact,
        require_no_deterministic_priming=True,
        allow_external_http=False,
        min_distinct_families=MIN_JURY_OPINIONS,
    )
    receipt["provenance_verified"] = prov_ok
    receipt["provenance_reasons"] = prov_reasons
    if not prov_ok:
        receipt["passed"] = False
        receipt["verdict"] = "FAIL"
        receipt["status"] = "FAIL"

    _atomic_write_json(target_receipt, receipt)
    return receipt


def _git_stdout(repo_root: Path, *args: str) -> str:
    """Stdout of a read-only git query, or "" when git is missing, fails or times out."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            shell=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


_INTERNAL_ID_RE = re.compile(r"\b(?:fact|bul|skill|domain|metric|repo|section)_[a-z0-9_]+\b", re.IGNORECASE)
_META_EVIDENCE_PHRASES = (
    "archive-verified",
    "backed by evidence",
    "supported by evidence",
    "tied to archive",
    "grounded in fact_",
)


def _load_candidate_fact_claims() -> dict[str, str]:
    try:
        from apps_rg.fact_inventory.candidate_fact_ledger import load_master_candidate_fact_ledger  # noqa: E402

        raw = load_master_candidate_fact_ledger()
        out: dict[str, str] = {}
        for f in (raw.get("candidate_facts") or []) if isinstance(raw, Mapping) else []:
            if not isinstance(f, Mapping):
                continue
            fid = str(f.get("candidate_fact_id") or f.get("fact_id") or "").strip()
            claim = str(f.get("claim_text") or f.get("summary") or "").strip()
            if fid and claim:
                out[fid] = claim
        return out
    except (ImportError, OSError, ValueError):
        return {}


def _collect_skill_evidence_packet(
    ledger: Mapping[str, Any],
    skill_ids: Sequence[str],
) -> list[dict[str, Any]]:
    row_by_id = {
        str(r.get("skill_id") or ""): r
        for r in (ledger.get("skill_rows") or [])
        if isinstance(r, dict) and r.get("skill_id")
    }
    node_by_id = {
        str(n.get("node_id") or ""): n
        for n in (ledger.get("graph_nodes") or [])
        if isinstance(n, dict) and n.get("node_id")
    }
    edges = [e for e in (ledger.get("graph_edges") or []) if isinstance(e, dict)]
    candidate_fact_claims = _load_candidate_fact_claims()

    packets: list[dict[str, Any]] = []
    for sid in skill_ids:
        row = row_by_id.get(sid) or {}
        node = node_by_id.get(sid) or {}
        fact_ids = list(dict.fromkeys([str(x).strip() for x in (row.get("fact_id_links") or []) if str(x).strip()]))
        bullet_ids: list[str] = []
        for e in edges:
            if str(e.get("source_node_id") or "") != sid:
                continue
            et = str(e.get("edge_type") or "")
            tgt = str(e.get("target_node_id") or "").strip()
            if et == "skill_supported_by_fact" and tgt and tgt not in fact_ids:
                fact_ids.append(tgt)
            elif et == "skill_supported_by_locked_bullet" and tgt and tgt not in bullet_ids:
                bullet_ids.append(tgt)

        fact_texts: list[str] = []
        for fid in fact_ids[:6]:
            nd = node_by_id.get(fid) or {}
            text = str(nd.get("description") or nd.get("label") or candidate_fact_claims.get(fid) or "").strip()
            if text and not _INTERNAL_ID_RE.fullmatch(text):
                fact_texts.append(text)
        bullet_texts: list[str] = []
        for bid in bullet_ids[:6]:
            nd = node_by_id.get(bid) or {}
            text = str(nd.get("description") or nd.get("label") or "").strip()
            if text and not _INTERNAL_ID_RE.fullmatch(text):
                bullet_texts.append(text)
        raw_cur_desc = str(node.get("description") or row.get("description") or "").strip()
        if _INTERNAL_ID_RE.search(raw_cur_desc) or any(p in raw_cur_desc.lower() for p in _META_EVIDENCE_PHRASES):
            raw_cur_desc = ""
        packets.append(
            {
                "skill_id": sid,
                "label": str(node.get("label") or row.get("capability") or sid).strip(),
                "current_description": raw_cur_desc,
                "pillar": str(row.get("pillar") or "").strip(),
                "subpillar": str(row.get("subpillar") or "").strip(),
                "domain_id": str(row.get("domain_id") or "").strip(),
                "allowed_phrases": [str(p).strip() for p in (row.get("allowed_phrases") or [])[:8] if str(p).strip()],
                "linked_facts": fact_texts,
                "linked_locked_bullets": bullet_texts,
            }
        )
    return packets


def _validate_drafted_descriptions(
    draft_list: list[Any],
    *,
    target_ids: Sequence[str],
    used_descriptions: set[str],
) -> tuple[dict[str, str], list[str]]:
    drafted: dict[str, str] = {}
    errors: list[str] = []
    seen_norms = set(used_descriptions)
    for row in draft_list:
        if not isinstance(row, Mapping):
            continue
        sid = str(row.get("skill_id") or "").strip()
        desc = " ".join(str(row.get("description") or "").replace("\u2014", ": ").replace("\u2013", "-").split())
        if sid not in target_ids:
            continue
        norm = desc.lower()
        if len(desc) < 36:
            errors.append(f"{sid}: too short ({len(desc)} chars)")
            continue
        if any(norm.startswith(pfx) for pfx in _TEMPLATE_BOILERPLATE_PREFIXES):
            errors.append(f"{sid}: forbidden template boilerplate prefix")
            continue
        id_match = _INTERNAL_ID_RE.search(desc)
        if id_match:
            errors.append(f"{sid}: leaked raw internal ID {id_match.group(0)!r}")
            continue
        meta_hit = next((p for p in _META_EVIDENCE_PHRASES if p in norm), None)
        if meta_hit:
            errors.append(f"{sid}: robotic meta-evidence boilerplate {meta_hit!r}")
            continue
        if norm in seen_norms:
            errors.append(f"{sid}: collided with an existing skill description")
            continue
        seen_norms.add(norm)
        drafted[sid] = desc

    missing = [sid for sid in target_ids if sid not in drafted]
    if missing:
        errors.append(f"omitted skill_id(s): {missing}")
    return drafted, errors


def _require_claude_draft_result(res: Any, *, pin: ClaudeDraftingPin) -> ClaudeResult:
    """A draft must be a Claude CLI receipt whose reported model is the approved model that was requested."""
    transport = str(getattr(res, "transport", "") or "")
    if transport != CLAUDE_TRANSPORT_ID:
        raise UnapprovedDraftingModelError(
            f"drafting call returned a {transport or 'unknown'!r} result, not a Claude CLI receipt", observed=transport or None
        )
    reported = str(getattr(res, "model_reported", "") or "")
    if approved_drafting_model_label(reported) != pin.label:
        raise UnapprovedDraftingModelError(
            f"drafter reported {reported!r} but {pin.model!r} ({pin.label}) was requested", observed=reported
        )
    return res


def draft_grounded_skill_descriptions(
    *,
    ledger: Mapping[str, Any],
    skill_ids: Sequence[str],
    used_descriptions: set[str],
    repo_root: Path = REPO_ROOT,
    draft_call_fn: DraftCallFn | None = None,
    judge_call_fn: JudgeCallFn | None = None,
    verify_with_judge: bool = True,
    receipt_sink: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Draft distinct, evidence-grounded descriptions with the approved Claude drafter and verify fail-closed
    with Judge v3.

    Drafting runs only on the Claude pin from config through the keyless Claude CLI, with no fallback model:
    any drafting error, or an answer that is not a Claude CLI receipt for the requested model, fails closed.
    When ``receipt_sink`` is given, one receipt per drafting call is appended to it.
    """
    target_ids = [str(s).strip() for s in skill_ids if str(s).strip()]
    if not target_ids:
        return {}

    resolved_root = Path(repo_root).resolve()
    packets = _collect_skill_evidence_packet(ledger, target_ids)
    drafter = load_graph_hygiene_drafter_pin(resolved_root)
    runner = draft_call_fn or functools.partial(run_claude, allow_desktop_bundle=True)

    draft_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["descriptions"],
        "properties": {
            "descriptions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["skill_id", "description"],
                    "properties": {
                        "skill_id": {"type": "string"},
                        "description": {"type": "string"},
                    },
                },
            }
        },
    }
    base_prompt = (
        "Write one distinct, concrete, plain-English, evidence-grounded description (1 to 2 sentences, 40 to 260 characters) "
        "for each skill in SKILL_EVIDENCE_PACKETS so that no two skills share identical or near-identical text.\n"
        "RULES:\n"
        "1. Use ONLY capabilities, concepts, tools, and facts explicitly present in each skill's own packet.\n"
        "2. Do NOT invent employers, metrics, dates, certifications, or unmentioned technologies.\n"
        "3. NEVER cite raw internal IDs (such as fact_*, bul_*, skill_*, domain_*, metric_*) or meta-phrases like "
        "'archive-verified', 'backed by evidence in', 'supported by evidence in', or 'tied to archive-verified'.\n"
        "4. Do NOT use em-dashes, en-dashes, AI buzzwords, or rigid template openers like 'Applies X across Y in the Z domain'.\n"
        "5. Return strict JSON matching the schema with an entry for every requested skill_id.\n\n"
        f"SKILL_EVIDENCE_PACKETS:\n{json.dumps(packets, indent=2, ensure_ascii=False)}\n"
    )

    drafted: dict[str, str] = {}
    last_errors: list[str] = []
    for attempt in range(2):
        prompt = base_prompt
        if attempt > 0 and last_errors:
            prompt += (
                "\nPREVIOUS ATTEMPT REJECTED. Fix every violation below and rewrite cleanly in natural plain English:\n- "
                + "\n- ".join(last_errors)
                + "\n"
            )
        res = _require_claude_draft_result(
            runner(prompt, model=drafter.model, json_schema=draft_schema, effort=drafter.effort, timeout_s=DRAFT_CALL_TIMEOUT_S),
            pin=drafter,
        )
        if receipt_sink is not None:
            receipt_sink.append(
                {
                    "attempt": attempt + 1,
                    "model_requested": res.model_requested,
                    "model_reported": res.model_reported,
                    "drafting_model_label": res.drafting_model_label,
                    "effort": drafter.effort,
                    "session_id": res.session_id,
                    "usage": dict(res.usage or {}),
                    "duration_seconds": res.duration_seconds,
                    "transport": res.transport,
                }
            )
        raw_obj = res.structured_output if isinstance(res.structured_output, dict) else json.loads(str(res.response))
        draft_list = raw_obj.get("descriptions") if isinstance(raw_obj, Mapping) else None
        if not isinstance(draft_list, list):
            raise ValueError("Grounded clone drafter returned malformed payload missing 'descriptions' list.")
        drafted, last_errors = _validate_drafted_descriptions(
            draft_list,
            target_ids=target_ids,
            used_descriptions=used_descriptions,
        )
        if not last_errors:
            break
    if last_errors:
        raise ValueError(f"Grounded clone drafter failed validation: {'; '.join(last_errors)}")

    if verify_with_judge:
        verify_item = {
            "item_key": f"draft_verify::{'+'.join(sorted(target_ids))}",
            "member_ids": target_ids,
            "member_profiles": [
                {**p, "proposed_description": drafted[p["skill_id"]]}
                for p in packets
            ],
            "options": [
                {
                    "option_id": "accept_grounded_drafts",
                    "label": "Accept evidence-grounded distinct skill descriptions",
                    "action_kind": "differentiate_skill_descriptions",
                    "impact": "Replaces identical descriptions with verified distinct descriptions.",
                }
            ],
        }
        verdict = evaluate_hygiene_item_v3(
            cluster_id="CLUSTER-02B-VERBATIM-CLONE-SKILL-GROUPS",
            item=verify_item,
            repo_root=resolved_root,
            force_refresh=True,
            escalate_borderline=False,
            call_fn=judge_call_fn,
        )
        if not verdict.get("passed"):
            raise ValueError(
                f"Judge v3 vetoed drafted skill descriptions (failed_checks={verdict.get('failed_check_ids')}, "
                f"takeaway={verdict.get('cold_read_takeaway')!r})"
            )

    return drafted


def verify_promotion_judge_receipt(
    receipt_path: Path,
    *,
    expected_artifact_sha256: str | None = None,
    min_independent_jurors: int = 2,
    min_jury_opinions: int = MIN_JURY_OPINIONS,
) -> dict[str, Any]:
    """Fail-closed verification of a sealed dual-judge hygiene promotion receipt.

    The receipt must be a PASS from the OpenAI CLI jury: at least ``min_independent_jurors`` passing jurors,
    each runner-stamped with an approved OpenAI CLI model outside the writer's family and its own OpenAI CLI thread
    (two independent calls; the jurors may share a model), giving at least ``min_jury_opinions`` independent
    opinions under the core-governance jury rule (:func:`count_jury_opinions`: two families, or two separate
    blind calls of a family core-governance allows).
    """
    p = Path(receipt_path)
    if not p.is_file():
        raise JudgeV3ProvenanceError(f"Missing promotion judge receipt: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise JudgeV3ProvenanceError(f"Unreadable promotion judge receipt {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise JudgeV3ProvenanceError(f"Invalid promotion judge receipt schema at {p}")
    passed = bool(data.get("passed")) and str(data.get("status") or "").upper() == "PASS"
    if not passed:
        raise JudgeV3ProvenanceError(
            f"Promotion judge receipt failed gate: status={data.get('status')!r}, passed={data.get('passed')!r}"
        )
    if data.get("judge_transport") != OPENAI_CLI_TRANSPORT_ID:
        raise JudgeV3ProvenanceError(
            f"Promotion judge receipt was not judged on the OpenAI CLI: judge_transport={data.get('judge_transport')!r}"
        )
    jurors = [sc for sc in (data.get("jury_scorecards") or []) if isinstance(sc, Mapping)]
    if any(sc.get("passed") is not True for sc in jurors):
        raise JudgeV3ProvenanceError("Promotion judge receipt carries a non-passing juror verdict")
    models = [str(sc.get("requested_model_id") or "").strip() for sc in jurors]
    try:
        panel = list(
            assert_openai_cli_judge_panel(models, writer_family=WRITER_MODEL_FAMILY, context=f"promotion receipt {p.name}")
        )
    except UnapprovedJudgeModelError as exc:
        raise JudgeV3ProvenanceError(f"Promotion judge receipt jury is not an approved OpenAI CLI panel: {exc}") from exc
    threads = [str(sc.get("thread_id") or "").strip() for sc in jurors]
    if any(not t for t in threads) or len(set(threads)) != len(threads):
        raise JudgeV3ProvenanceError(f"Promotion judge receipt jurors are not independent calls (thread ids {threads!r})")
    if len(jurors) < min_independent_jurors:
        raise JudgeV3ProvenanceError(
            f"Promotion judge receipt has {len(jurors)} independent juror(s) (< {min_independent_jurors})"
        )
    families = sorted({model_family(m) for m in panel if model_family(m)})
    opinions, opinion_notes = count_jury_opinions(
        jurors, author_model_family=str(data.get("author_model_family") or "") or None
    )
    if opinions < min_jury_opinions:
        raise JudgeV3ProvenanceError(
            f"Promotion judge receipt gives {opinions} independent opinion(s) (< {min_jury_opinions}); families="
            f"{families}; a same-family pair counts only as separate blind calls of a family core-governance "
            f"allows ({opinion_notes})"
        )
    recorded_ids = data.get("judge_model_ids")
    if recorded_ids is not None and list(recorded_ids) != panel:
        raise JudgeV3ProvenanceError(
            f"Promotion judge receipt judge_model_ids {recorded_ids!r} do not match its jurors {panel!r}"
        )
    receipt_sha = str(data.get("artifact_sha256") or "").strip()
    if expected_artifact_sha256 and receipt_sha != str(expected_artifact_sha256).strip():
        raise JudgeV3ProvenanceError(
            f"Promotion judge receipt artifact_sha256 mismatch: receipt={receipt_sha!r} expected={expected_artifact_sha256!r}"
        )
    return {
        "verified": True,
        "receipt_path": str(p),
        "judge_model_ids": panel,
        "judge_thread_ids": threads,
        "judge_families": families,
        "jury_opinions": opinions,
        "artifact_sha256": receipt_sha,
    }


def _fetch_sqlite_item_enrichment(db_path: Path, item: dict[str, Any]) -> dict[str, Any]:
    """Hydrate minimal node/fact/bullet details from SQLite when CLI is called directly on raw audit output."""
    if not db_path.is_file():
        return item
    ids: set[str] = set()
    for k in ("survivor_node_id", "retired_node_id", "node_id", "metric_id", "root_node_id", "target_node_id"):
        if item.get(k):
            ids.add(str(item[k]))
    for lk in ("member_ids", "candidate_skill_ids"):
        for v in item.get(lk) or []:
            if v:
                ids.add(str(v))
    if not ids:
        return item

    enriched = dict(item)
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        ph = ",".join("?" for _ in ids)
        nodes = {
            str(r["node_id"]): dict(r)
            for r in conn.execute(
                f"SELECT node_id, node_type, label, description, activation_status, support_level, external_eligible, employer "
                f"FROM graph_nodes WHERE node_id IN ({ph})",
                sorted(ids),
            ).fetchall()
        }
        for nid, prof in nodes.items():
            facts = [
                {"id": str(er["target_node_id"]), "text": str(er["description"] or er["label"] or er["target_node_id"])}
                for er in conn.execute(
                    "SELECT e.target_node_id, gn.label, gn.description FROM graph_edges e "
                    "JOIN graph_nodes gn ON gn.node_id = e.target_node_id "
                    "WHERE e.source_node_id = ? AND e.edge_type IN ('skill_supported_by_fact', 'skill_supported_by_locked_bullet') "
                    "LIMIT 8",
                    (nid,),
                ).fetchall()
            ]
            prof["linked_fact_details"] = facts

        if enriched.get("survivor_node_id") and "survivor_profile" not in enriched:
            enriched["survivor_profile"] = nodes.get(str(enriched["survivor_node_id"]))
        if enriched.get("retired_node_id") and "retired_profile" not in enriched:
            enriched["retired_profile"] = nodes.get(str(enriched["retired_node_id"]))
        if enriched.get("node_id") and "node_profile" not in enriched:
            enriched["node_profile"] = nodes.get(str(enriched["node_id"]))
        if enriched.get("metric_id") and "metric_profile" not in enriched:
            enriched["metric_profile"] = nodes.get(str(enriched["metric_id"]))
        if enriched.get("member_ids") and "member_profiles" not in enriched:
            enriched["member_profiles"] = [nodes.get(str(m), {"node_id": str(m)}) for m in enriched["member_ids"]]
        if enriched.get("candidate_skill_ids") and "candidate_skill_profiles" not in enriched:
            enriched["candidate_skill_profiles"] = [
                nodes.get(str(s), {"node_id": str(s)}) for s in enriched["candidate_skill_ids"]
            ]
    finally:
        conn.close()
    return enriched


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live Keyless Judge v3 Forensic Evaluator for Agents Graph Hygiene.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--mode", choices=("item", "cluster", "promotion"), required=True)
    parser.add_argument("--cluster-id", type=str, default="")
    parser.add_argument("--item-key", type=str, default="")
    parser.add_argument("--item-json", type=Path, default=None, help="Optional enriched item JSON file.")
    parser.add_argument("--diff-json", type=Path, default=None, help="Post-apply diff JSON file for promotion mode.")
    parser.add_argument("--cache-path", type=Path, default=None)
    parser.add_argument("--receipt-out", type=Path, default=None)
    parser.add_argument("--artifact-out", type=Path, default=None)
    parser.add_argument("--max-items", type=int, default=0)
    parser.add_argument("--force-refresh", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    resolved_root = Path(args.repo_root).resolve()

    if args.mode == "promotion":
        if args.diff_json is None or not args.diff_json.is_file():
            raise SystemExit("ERROR: --mode promotion requires an existing --diff-json file.")
        diff_packet = json.loads(args.diff_json.read_text(encoding="utf-8"))
        res = evaluate_hygiene_promotion_jury_v3(
            diff_packet=diff_packet,
            repo_root=resolved_root,
            receipt_path=args.receipt_out,
            artifact_path=args.artifact_out,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("status") == "PASS" else 1

    from tools.audit_graph_hygiene_and_consolidation import DEFAULT_GRAPH_REL, run_graph_hygiene_audit  # noqa: E402

    db_path = Path(args.db).resolve() if args.db is not None else (resolved_root / DEFAULT_GRAPH_REL)

    if args.mode == "item":
        if args.item_json is not None and args.item_json.is_file():
            item_obj = json.loads(args.item_json.read_text(encoding="utf-8"))
            cid = args.cluster_id or str(item_obj.get("cluster_id") or "")
        else:
            audit = run_graph_hygiene_audit(repo_root=resolved_root, db_path=db_path)
            target_cluster = next(
                (c for c in audit["hitl_clusters"] if not args.cluster_id or c["cluster_id"] == args.cluster_id),
                None,
            )
            if target_cluster is None or not target_cluster.get("items"):
                raise SystemExit(f"ERROR: No matching cluster/items found for cluster_id={args.cluster_id!r}")
            cid = str(target_cluster["cluster_id"])
            if args.item_key:
                matched = [
                    it
                    for it in target_cluster["items"]
                    if args.item_key in (
                        str(it.get("item_key") or ""),
                        str(it.get("node_id") or ""),
                        str(it.get("metric_id") or ""),
                        str(it.get("retired_node_id") or ""),
                        str(it.get("survivor_node_id") or ""),
                    )
                ]
                if not matched:
                    raise SystemExit(f"ERROR: Item {args.item_key!r} not found in {cid}")
                item_obj = matched[0]
            else:
                item_obj = target_cluster["items"][0]
            item_obj = _fetch_sqlite_item_enrichment(db_path, item_obj)
            if args.item_key and not item_obj.get("item_key"):
                item_obj["item_key"] = args.item_key

        verdict = evaluate_hygiene_item_v3(
            cluster_id=cid,
            item=item_obj,
            repo_root=resolved_root,
            cache_path=args.cache_path,
            force_refresh=bool(args.force_refresh),
        )
        if args.receipt_out is not None:
            _atomic_write_json(args.receipt_out, verdict)
        print(json.dumps(verdict, indent=2))
        return 0 if verdict.get("llm_judge_executed") else 1

    # cluster mode
    audit = run_graph_hygiene_audit(repo_root=resolved_root, db_path=db_path)
    target_cluster = next((c for c in audit["hitl_clusters"] if c["cluster_id"] == args.cluster_id), None)
    if target_cluster is None:
        raise SystemExit(f"ERROR: Cluster not found: {args.cluster_id!r}")
    enriched_cluster = dict(target_cluster)
    enriched_cluster["items"] = [_fetch_sqlite_item_enrichment(db_path, dict(it)) for it in target_cluster.get("items") or []]
    verdicts = evaluate_hygiene_cluster_v3(
        cluster=enriched_cluster,
        repo_root=resolved_root,
        cache_path=args.cache_path,
        force_refresh=bool(args.force_refresh),
        max_items=(args.max_items if args.max_items > 0 else None),
    )
    payload = {
        "cluster_id": args.cluster_id,
        "evaluated_count": len(verdicts),
        "passed_count": sum(1 for v in verdicts if v.get("passed")),
        "verdicts": verdicts,
    }
    if args.receipt_out is not None:
        _atomic_write_json(args.receipt_out, payload)
    print(json.dumps(payload, indent=2))
    return 0 if all(v.get("llm_judge_executed") for v in verdicts) else 1


if __name__ == "__main__":
    raise SystemExit(main())
