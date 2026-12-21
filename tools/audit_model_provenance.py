#!/usr/bin/env python3
"""Fail-closed model provenance, effort floor, and writer-judge orthogonality auditor.

Policy (operator decision 12/20/2026): approved Claude models draft through the headless Claude CLI
(``ide_cli_generation.drafting_models``); every judge and selector runs on the keyless OpenAI CLI with a model on
``drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS`` and may never be an Anthropic model (nor a family named in
``ide_cli_judging.forbid_vendor_families``). Two judges of one family count only as two separate calls (distinct
``conversation_id``) and only for a family the core-governance plugin allows a same-family second opinion;
otherwise they are a ``DUPLICATE_JUDGE_FAMILY_COLLISION``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Mapping

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from infrastructure.sdks_mcps.drafting_model_ssot import (  # noqa: E402
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    approved_openai_cli_judge_model,
    approved_drafting_model_label,
)

DEFAULT_PROFILES_PATH = REPO_ROOT / "config" / "provider_profiles.yaml"

_EFFORT_RANK = {
    "low": 1,
    "medium": 2,
    "high": 3,
    "xhigh": 4,
    "max": 5,
}
# Retired agy family names, kept only to refuse: two recorded ids sharing one collide as a single family.
_IDE_FAMILY_TOKENS = ("carbon", "neon", "hydrogen")
_EFFORT_SUFFIXES = ("-xhigh", "-high", "-medium", "-low", "-max")
# Judges and selectors run on the OpenAI CLI only; the writer's family is always forbidden for them.
_JUDGE_FORBIDDEN_FAMILIES = frozenset({"anthropic"})


def _same_family_second_opinion_families() -> frozenset[str]:
    """The core-governance plugin's same-family second-opinion families (none under a router without the rule)."""
    from apps_eval.graders.judge.blind_protocol import same_family_second_opinion_families  # noqa: PLC0415

    return same_family_second_opinion_families()


def _check_judge_model_approved(
    model_val: Any, *, rel: str, field: str, section_id: str, violations: list[dict[str, Any]]
) -> None:
    """An OpenAI judge model must be on the approved judge list (an effort suffix is not a model)."""
    slug = str(model_val or "").strip()
    if not slug or _vendor_family(slug) != "openai":
        return
    try:
        approved_openai_cli_judge_model(slug)
    except UnapprovedJudgeModelError:
        violations.append(
            {
                "code": "UNAPPROVED_JUDGE_MODEL",
                "section_id": section_id,
                "file": rel,
                "field": field,
                "model": slug,
                "detail": f"Judge model {slug!r} in {field} is not an approved OpenAI CLI judge model",
            }
        )


def _drafting_label(model: str | None) -> str:
    """Approved drafting label (``"Claude Sonnet 5.5"``) for a Claude id, or ``""`` when unapproved."""
    try:
        return approved_drafting_model_label(str(model or ""))
    except UnapprovedDraftingModelError:
        return ""


def _same_model(model_a: str | None, model_b: str | None) -> bool:
    """Exact match, or two ids of the same approved Claude drafting model (dated CLI ids included)."""
    a, b = str(model_a or "").strip(), str(model_b or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    label_a = _drafting_label(a)
    return bool(label_a) and label_a == _drafting_label(b)


def _in_models(model: str | None, models: set[str] | frozenset[str]) -> bool:
    return any(_same_model(model, m) for m in models)


def _slug_base(model: str | None) -> str:
    s = str(model or "").strip().lower()
    for suf in _EFFORT_SUFFIXES:
        if s.endswith(suf):
            return s[: -len(suf)]
    return s


def _ide_family_token(model: str | None) -> str:
    low = str(model or "").strip().lower()
    parts = low.replace("_", "-").split("-")
    for tok in _IDE_FAMILY_TOKENS:
        if tok in parts or low == tok:
            return tok
    return ""


def _effort_from_slug(model: str | None) -> str | None:
    low = str(model or "").strip().lower()
    for suf in _EFFORT_SUFFIXES:
        if low.endswith(suf):
            return suf[1:]
    return None


def _vendor_family(model: str | None) -> str:
    low = str(model or "").strip().lower()
    if not low:
        return ""
    if low.startswith("claude") or "anthropic" in low:
        return "anthropic"
    if low.startswith(("gpt", "o1", "o3", "o4")):
        return "openai"
    if low.startswith("gemini"):
        return "google_gemini"
    return ""


def _collides(model_a: str | None, model_b: str | None) -> bool:
    if not model_a or not model_b:
        return False
    if _slug_base(model_a) == _slug_base(model_b):
        return True
    fa, fb = _ide_family_token(model_a), _ide_family_token(model_b)
    return bool(fa and fb and fa == fb)


def _load_ssot(profiles_path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(profiles_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid provider profiles mapping: {profiles_path}")
    expected_models: dict[str, str] = {}
    expected_efforts: dict[str, str] = {}
    for prof in (raw.get("profiles") or {}).values():
        if not isinstance(prof, Mapping):
            continue
        m_sec = prof.get("model_by_section") or {}
        e_sec = prof.get("effort_by_section") or {}
        if isinstance(m_sec, Mapping):
            for sec, mod in m_sec.items():
                if str(sec).strip() and str(mod).strip():
                    expected_models[str(sec).strip()] = str(mod).strip()
        if isinstance(e_sec, Mapping):
            for sec, eff in e_sec.items():
                if str(sec).strip() and str(eff).strip():
                    expected_efforts[str(sec).strip()] = str(eff).strip().lower()
    gen_cfg = raw.get("ide_cli_generation") or {}
    if isinstance(gen_cfg, Mapping):
        for sec, mod in (gen_cfg.get("expected_models_by_section") or {}).items():
            if str(sec).strip() and str(mod).strip():
                expected_models[str(sec).strip()] = str(mod).strip()
    forbid_raw = gen_cfg.get("forbid_vendor_families") if isinstance(gen_cfg, Mapping) else None
    if isinstance(forbid_raw, list):
        forbid = {str(x).strip().lower() for x in forbid_raw if str(x).strip()}
    else:
        forbid = {"anthropic"}
    drafting_models = frozenset(
        str(x).strip()
        for x in ((gen_cfg.get("drafting_models") if isinstance(gen_cfg, Mapping) else None) or [])
        if str(x).strip() and _drafting_label(x)
    )
    judging_cfg = raw.get("ide_cli_judging") or {}
    judge_forbid_raw = judging_cfg.get("forbid_vendor_families") if isinstance(judging_cfg, Mapping) else None
    judge_forbid = set(_JUDGE_FORBIDDEN_FAMILIES)
    if isinstance(judge_forbid_raw, list):
        judge_forbid |= {str(x).strip().lower() for x in judge_forbid_raw if str(x).strip()}
    global_backups = [
        str(x).strip()
        for x in ((gen_cfg.get("quota_backup_models") if isinstance(gen_cfg, Mapping) else None) or [])
        if str(x).strip()
    ]
    section_backups: dict[str, list[str]] = {}
    raw_sb = (gen_cfg.get("quota_backup_models_by_section") if isinstance(gen_cfg, Mapping) else None) or {}
    if isinstance(raw_sb, Mapping):
        for sec, items in raw_sb.items():
            if isinstance(items, list):
                section_backups[str(sec).strip()] = [str(x).strip() for x in items if str(x).strip()]
    return {
        "expected_models": expected_models,
        "expected_efforts": expected_efforts,
        "forbid_vendor_families": forbid,
        "judge_forbid_vendor_families": judge_forbid,
        "drafting_models": drafting_models,
        "global_backups": global_backups,
        "section_backups": section_backups,
    }


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _infer_section_id(
    artifact_path: Path,
    payload: Mapping[str, Any] | None = None,
    known_sections: set[str] | frozenset[str] = frozenset(),
) -> str:
    if isinstance(payload, Mapping):
        for key in ("section_id", "section"):
            val = str(payload.get(key) or "").strip()
            if val:
                return val
    if artifact_path.parent.name in known_sections:
        return artifact_path.parent.name
    for parent in artifact_path.parents:
        if parent.name in known_sections:
            return parent.name
    return artifact_path.parent.name


def _selector_call_was_skipped(receipt: Mapping[str, Any], timing: Mapping[str, Any]) -> bool:
    """True when a pool selector's own artifacts show no model was called.

    ``passthrough`` is how receipts written before the skip contract recorded the same thing.
    """
    return (
        "SELECTOR_SKIPPED" in (receipt.get("evaluator_mode"), receipt.get("provider_status"))
        or receipt.get("model_called") is False
        or timing.get("model_called") is False
        or timing.get("passthrough") is True
    )


def _check_skipped_selector_claims_nothing(
    receipt: Mapping[str, Any],
    timing: Mapping[str, Any],
    *,
    rel: str,
    section_id: str,
    violations: list[dict[str, Any]],
) -> None:
    """Flag a selector receipt that names a model or a verdict for a call nobody made."""
    if not _selector_call_was_skipped(receipt, timing):
        return
    model = str(receipt.get("model_actual") or receipt.get("model_name") or receipt.get("model_requested") or "").strip()
    verdict = isinstance(receipt.get("pass"), bool) or str(receipt.get("provider_status") or "").startswith("MODEL_BACKED")
    if model or verdict:
        violations.append(
            {
                "code": "SELECTOR_VERDICT_WITHOUT_CALL",
                "section_id": section_id,
                "file": rel,
                "observed_model": model,
                "provider_status": str(receipt.get("provider_status") or ""),
                "detail": f"No selector model was called for {section_id}, but its receipt names one or a verdict",
            }
        )


def _check_forbidden_model(
    model_val: Any,
    *,
    forbid: set[str],
    rel: str,
    field: str,
    section_id: str,
    violations: list[dict[str, Any]],
    drafting_models: frozenset[str] = frozenset(),
) -> None:
    """Flag a forbidden family; a Claude id passes only as an approved drafting pin (``drafting_models``)."""
    slug = str(model_val or "").strip()
    if not slug:
        return
    fam = _vendor_family(slug)
    is_claude = slug.lower().startswith("claude") or fam == "anthropic"
    approved_drafter = is_claude and _in_models(slug, drafting_models)
    if not approved_drafter and (fam in forbid or is_claude):
        violations.append(
            {
                "code": "FORBIDDEN_VENDOR_MODEL",
                "section_id": section_id,
                "file": rel,
                "field": field,
                "model": slug,
                "detail": f"Forbidden vendor/Claude model {slug!r} in {field}",
            }
        )


def _allowed_models_for_section(section_id: str, ssot: Mapping[str, Any]) -> tuple[str, set[str]]:
    expected = str((ssot["expected_models"] or {}).get(section_id) or "")
    allowed: set[str] = set()
    if expected:
        allowed.add(expected)
    if expected and _drafting_label(expected):
        # Claude CLI drafting has no quota fallback model: only the pinned drafting model is allowed.
        return expected, allowed
    for b in (ssot["section_backups"] or {}).get(section_id, ()):
        allowed.add(b)
    if expected and not expected.lower().startswith(("gpt", "o1", "o3", "o4")):
        for b in ssot["global_backups"] or ():
            allowed.add(b)
    return expected, allowed


def _observed_models_from_response(data: Mapping[str, Any]) -> tuple[str, str | None, bool, str | None]:
    pr = data.get("provider_response") if isinstance(data.get("provider_response"), Mapping) else {}
    tr = pr.get("transport_response") if isinstance(pr.get("transport_response"), Mapping) else {}
    rr = tr.get("raw_response") if isinstance(tr.get("raw_response"), Mapping) else {}
    receipt = data.get("reasoning_execution_receipt") if isinstance(data.get("reasoning_execution_receipt"), Mapping) else {}
    observed = str(
        data.get("model")
        or pr.get("model")
        or tr.get("model")
        or rr.get("model")
        or ""
    ).strip()
    eff = (
        receipt.get("effective_effort")
        or pr.get("reasoning_effort")
        or tr.get("reasoning_effort")
        or rr.get("reasoning_effort")
        or _effort_from_slug(observed)
    )
    eff_norm = str(eff).strip().lower() if eff else None
    degraded = bool(
        pr.get("degraded_writer")
        or tr.get("degraded_writer")
        or rr.get("degraded_writer")
    )
    degraded_reason = (
        pr.get("degraded_writer_reason")
        or tr.get("degraded_writer_reason")
        or rr.get("degraded_writer_reason")
    )
    return observed, eff_norm, degraded, (str(degraded_reason) if degraded_reason else None)


def audit_run_provenance(
    run_dir: Path,
    *,
    profiles_path: Path = DEFAULT_PROFILES_PATH,
    fail_on_degraded_writer: bool = False,
) -> dict[str, Any]:
    """Audit a run bundle directory for forbidden models, effort drops, and judge collisions."""
    root = Path(run_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Run directory does not exist: {root}")
    ssot = _load_ssot(Path(profiles_path).resolve())
    forbid: set[str] = ssot["forbid_vendor_families"]
    judge_forbid: set[str] = ssot["judge_forbid_vendor_families"]
    drafting_models: frozenset[str] = ssot["drafting_models"]
    known_sections = frozenset(ssot["expected_models"]) | frozenset(ssot["expected_efforts"])

    violations: list[dict[str, Any]] = []
    degraded_writers: list[dict[str, Any]] = []
    lane_observed_writer: dict[str, str] = {}
    scanned_files = 0

    for req_path in sorted(root.rglob("provider_request.json")):
        scanned_files += 1
        rel = str(req_path.relative_to(root))
        try:
            data = _read_json(req_path)
        except (OSError, json.JSONDecodeError) as exc:
            violations.append({"code": "MALFORMED_ARTIFACT", "file": rel, "detail": str(exc)})
            continue
        if not isinstance(data, Mapping):
            continue
        sid = _infer_section_id(req_path, data, known_sections)
        req_model = data.get("model") or (data.get("payload") or {}).get("model") if isinstance(data.get("payload"), Mapping) else data.get("model")
        _check_forbidden_model(
            req_model,
            forbid=forbid,
            rel=rel,
            field="model",
            section_id=sid,
            violations=violations,
            drafting_models=drafting_models,
        )
        expected_model, _allowed = _allowed_models_for_section(sid, ssot)
        if expected_model and req_model and not _same_model(req_model, expected_model):
            violations.append(
                {
                    "code": "REQUESTED_MODEL_MISMATCH",
                    "section_id": sid,
                    "file": rel,
                    "expected_model": expected_model,
                    "requested_model": str(req_model).strip(),
                    "detail": f"Requested model {req_model!r} != expected {expected_model!r} for {sid}",
                }
            )
        cfg_eff = ssot["expected_efforts"].get(sid)
        req_eff = str(data.get("reasoning_effort") or "").strip().lower()
        if cfg_eff and req_eff and _EFFORT_RANK.get(req_eff, 0) < _EFFORT_RANK.get(cfg_eff, 0):
            violations.append(
                {
                    "code": "REQUESTED_EFFORT_DOWNGRADE",
                    "section_id": sid,
                    "file": rel,
                    "expected_effort": cfg_eff,
                    "requested_effort": req_eff,
                    "detail": f"Requested effort {req_eff!r} below configured {cfg_eff!r} for {sid}",
                }
            )

    for resp_path in sorted(root.rglob("provider_response.json")):
        scanned_files += 1
        rel = str(resp_path.relative_to(root))
        try:
            data = _read_json(resp_path)
        except (OSError, json.JSONDecodeError) as exc:
            violations.append({"code": "MALFORMED_ARTIFACT", "file": rel, "detail": str(exc)})
            continue
        if not isinstance(data, Mapping):
            continue
        sid = _infer_section_id(resp_path, data, known_sections)
        pr = data.get("provider_response") if isinstance(data.get("provider_response"), Mapping) else {}
        tr = pr.get("transport_response") if isinstance(pr.get("transport_response"), Mapping) else {}
        rr = tr.get("raw_response") if isinstance(tr.get("raw_response"), Mapping) else {}
        cache_rc = data.get("prompt_cache_receipt") if isinstance(data.get("prompt_cache_receipt"), Mapping) else {}
        for field_name, val in (
            ("model", data.get("model")),
            ("prompt_cache_receipt.model", cache_rc.get("model")),
            ("provider_response.model", pr.get("model")),
            ("provider_response.expected_model", pr.get("expected_model")),
            ("transport_response.model", tr.get("model")),
            ("raw_response.model", rr.get("model")),
            ("raw_response.model_requested", rr.get("model_requested")),
            ("raw_response.cli_slug", rr.get("cli_slug")),
        ):
            _check_forbidden_model(
                val,
                forbid=forbid,
                rel=rel,
                field=field_name,
                section_id=sid,
                violations=violations,
                drafting_models=drafting_models,
            )

        observed, eff_norm, degraded, degraded_reason = _observed_models_from_response(data)
        if observed:
            lane_observed_writer[sid] = observed
        expected_model, allowed_models = _allowed_models_for_section(sid, ssot)
        if expected_model and observed:
            if not _in_models(observed, allowed_models):
                violations.append(
                    {
                        "code": "UNEXPECTED_OBSERVED_MODEL",
                        "section_id": sid,
                        "file": rel,
                        "expected_model": expected_model,
                        "observed_model": observed,
                        "allowed_models": sorted(allowed_models),
                        "detail": f"Observed model {observed!r} outside allowed set {sorted(allowed_models)} for {sid}",
                    }
                )
            elif not _same_model(observed, expected_model) or degraded:
                rec = {
                    "section_id": sid,
                    "file": rel,
                    "expected_model": expected_model,
                    "observed_model": observed,
                    "reason": degraded_reason or "fallback_model_used",
                }
                degraded_writers.append(rec)
                if fail_on_degraded_writer:
                    violations.append({"code": "DEGRADED_WRITER", **rec, "detail": f"Degraded writer for {sid}: {observed} (expected {expected_model})"})
        cfg_eff = ssot["expected_efforts"].get(sid)
        slug_eff = _effort_from_slug(observed)
        if cfg_eff:
            if eff_norm and _EFFORT_RANK.get(eff_norm, 0) < _EFFORT_RANK.get(cfg_eff, 0):
                violations.append(
                    {
                        "code": "EFFORT_DOWNGRADE",
                        "section_id": sid,
                        "file": rel,
                        "expected_effort": cfg_eff,
                        "observed_effort": eff_norm,
                        "observed_model": observed,
                        "detail": f"Observed effort {eff_norm!r} below configured {cfg_eff!r} for {sid}",
                    }
                )
            elif slug_eff == "low" and _EFFORT_RANK.get(cfg_eff, 0) >= _EFFORT_RANK["medium"]:
                violations.append(
                    {
                        "code": "EFFORT_SLUG_DOWNGRADE",
                        "section_id": sid,
                        "file": rel,
                        "expected_effort": cfg_eff,
                        "observed_model": observed,
                        "detail": f"Observed -low model {observed!r} violates configured {cfg_eff!r} for {sid}",
                    }
                )

    for ledger_path in sorted(root.rglob("external_model_usage_ledger.jsonl")):
        scanned_files += 1
        rel = str(ledger_path.relative_to(root))
        for line_no, raw_line in enumerate(ledger_path.read_text(encoding="utf-8").splitlines(), start=1):
            text = raw_line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError as exc:
                violations.append({"code": "MALFORMED_ARTIFACT", "file": f"{rel}:{line_no}", "detail": str(exc)})
                continue
            if not isinstance(row, Mapping):
                continue
            sid = _infer_section_id(ledger_path, row, known_sections)
            for field_name in ("model", "requested_model", "observed_model"):
                _check_forbidden_model(
                    row.get(field_name),
                    forbid=forbid,
                    rel=f"{rel}:{line_no}",
                    field=field_name,
                    section_id=sid,
                    violations=violations,
                    drafting_models=drafting_models,
                )
            obs = str(row.get("observed_model") or "").strip()
            if obs:
                expected_model, allowed_models = _allowed_models_for_section(sid, ssot)
                if expected_model and not _in_models(obs, allowed_models):
                    violations.append(
                        {
                            "code": "UNEXPECTED_OBSERVED_MODEL",
                            "section_id": sid,
                            "file": f"{rel}:{line_no}",
                            "expected_model": expected_model,
                            "observed_model": obs,
                            "detail": f"Ledger observed_model {obs!r} outside allowed set for {sid}",
                        }
                    )
                slug_eff = _effort_from_slug(obs)
                cfg_eff = ssot["expected_efforts"].get(sid)
                if cfg_eff and slug_eff == "low" and _EFFORT_RANK.get(cfg_eff, 0) >= _EFFORT_RANK["medium"]:
                    violations.append(
                        {
                            "code": "EFFORT_SLUG_DOWNGRADE",
                            "section_id": sid,
                            "file": f"{rel}:{line_no}",
                            "expected_effort": cfg_eff,
                            "observed_model": obs,
                            "detail": f"Ledger observed -low model {obs!r} violates {cfg_eff!r} for {sid}",
                        }
                    )

    for sel_path in sorted(root.rglob("bullet_pool_claude_selector_judge.json")):
        scanned_files += 1
        rel = str(sel_path.relative_to(root))
        try:
            data = _read_json(sel_path)
        except (OSError, json.JSONDecodeError) as exc:
            violations.append({"code": "MALFORMED_ARTIFACT", "file": rel, "detail": str(exc)})
            continue
        if not isinstance(data, Mapping):
            continue
        sid = _infer_section_id(sel_path, data, known_sections)
        for field_name in ("model_name", "model_requested", "model_actual"):
            _check_forbidden_model(
                data.get(field_name), forbid=judge_forbid, rel=rel, field=field_name, section_id=sid, violations=violations
            )
        timing_path = sel_path.with_name("bullet_pool_claude_selector_timing.json")
        timing: Any = {}
        if timing_path.is_file():
            try:
                timing = _read_json(timing_path)
            except (OSError, json.JSONDecodeError) as exc:
                violations.append(
                    {"code": "MALFORMED_ARTIFACT", "file": str(timing_path.relative_to(root)), "detail": str(exc)}
                )
        _check_skipped_selector_claims_nothing(
            data, timing if isinstance(timing, Mapping) else {}, rel=rel, section_id=sid, violations=violations
        )

    for judge_path in sorted(root.rglob("x1d_llm_judge_outputs.json")):
        scanned_files += 1
        rel = str(judge_path.relative_to(root))
        try:
            data = _read_json(judge_path)
        except (OSError, json.JSONDecodeError) as exc:
            violations.append({"code": "MALFORMED_ARTIFACT", "file": rel, "detail": str(exc)})
            continue
        judges = data.get("judges") if isinstance(data, Mapping) else data
        if not isinstance(judges, list):
            continue
        sid = _infer_section_id(judge_path, data if isinstance(data, Mapping) else None, known_sections)
        writer_model = lane_observed_writer.get(sid) or ssot["expected_models"].get(sid) or ""
        active_judge_models: list[tuple[str, str, str]] = []
        for idx, j in enumerate(judges):
            if not isinstance(j, Mapping):
                continue
            for field_name in ("model_name", "model_requested", "model_actual", "original_model", "fallback_model"):
                _check_forbidden_model(
                    j.get(field_name),
                    forbid=judge_forbid,
                    rel=f"{rel}:judges[{idx}]",
                    field=field_name,
                    section_id=sid,
                    violations=violations,
                )
                _check_judge_model_approved(
                    j.get(field_name), rel=f"{rel}:judges[{idx}]", field=field_name, section_id=sid, violations=violations
                )
            _check_skipped_selector_claims_nothing(
                j, {}, rel=f"{rel}:judges[{idx}]", section_id=sid, violations=violations
            )
            if j.get("provider_blocked") is True:
                continue
            j_model = str(j.get("model_actual") or j.get("model_name") or "").strip()
            pkey = str(j.get("provider_key") or f"judge_{idx}")
            call_id = str(j.get("conversation_id") or j.get("thread_id") or "").strip()
            if j_model:
                active_judge_models.append((pkey, j_model, call_id))
                if writer_model and _collides(j_model, writer_model):
                    violations.append(
                        {
                            "code": "WRITER_JUDGE_FAMILY_COLLISION",
                            "section_id": sid,
                            "file": rel,
                            "writer_model": writer_model,
                            "judge_provider": pkey,
                            "judge_model": j_model,
                            "detail": f"Judge {pkey}={j_model!r} collides with writer {writer_model!r} for {sid}",
                        }
                    )
        if len(active_judge_models) >= 2:
            same_family_ok = _same_family_second_opinion_families()
            for i in range(len(active_judge_models)):
                for k in range(i + 1, len(active_judge_models)):
                    pk_a, m_a, call_a = active_judge_models[i]
                    pk_b, m_b, call_b = active_judge_models[k]
                    if not _collides(m_a, m_b):
                        continue
                    # A same-family pair is two opinions only as two separate calls, and only for a family the
                    # plugin allows a same-family second opinion (the jury itself checks blindness and the author).
                    fam = _vendor_family(m_a)
                    separate_calls = bool(call_a and call_b and call_a != call_b)
                    if fam and fam in same_family_ok and fam == _vendor_family(m_b) and separate_calls:
                        continue
                    if fam and fam in same_family_ok and not separate_calls:
                        why = "are not two separate calls (missing or shared conversation_id)"
                    else:
                        why = "share a model family the jury rule does not allow twice"
                    violations.append(
                        {
                            "code": "DUPLICATE_JUDGE_FAMILY_COLLISION",
                            "section_id": sid,
                            "file": rel,
                            "judges": [f"{pk_a}={m_a}", f"{pk_b}={m_b}"],
                            "detail": f"Judges {pk_a}={m_a!r} and {pk_b}={m_b!r} {why} for {sid}",
                        }
                    )

    if scanned_files == 0:
        violations.append(
            {
                "code": "NO_PROVENANCE_ARTIFACTS_FOUND",
                "file": str(root),
                "detail": f"No provenance artifacts found under {root}",
            }
        )

    by_code: dict[str, int] = {}
    for v in violations:
        code = str(v.get("code") or "UNKNOWN")
        by_code[code] = by_code.get(code, 0) + 1

    return {
        "status": "PASS" if not violations else "FAIL",
        "run_dir": str(root),
        "scanned_files": scanned_files,
        "violation_count": len(violations),
        "violations_by_code": by_code,
        "degraded_writer_count": len(degraded_writers),
        "degraded_writers": degraded_writers,
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit run artifact model provenance and effort floors.")
    parser.add_argument("run_dir", type=Path, help="Run output directory containing lane artifacts")
    parser.add_argument("--profiles", type=Path, default=DEFAULT_PROFILES_PATH, help="Path to provider_profiles.yaml")
    parser.add_argument("--fail-on-degraded-writer", action="store_true", help="Fail if any lane used a quota backup model")
    parser.add_argument("--json", action="store_true", help="Emit full JSON report")
    args = parser.parse_args(argv)

    try:
        report = audit_run_provenance(
            args.run_dir,
            profiles_path=args.profiles,
            fail_on_degraded_writer=bool(args.fail_on_degraded_writer),
        )
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(
            f"[PROVENANCE AUDIT] status={report['status']} scanned_files={report['scanned_files']} "
            f"violations={report['violation_count']} degraded_writers={report['degraded_writer_count']}"
        )
        if report["violations_by_code"]:
            print(f"  violations_by_code: {json.dumps(report['violations_by_code'], sort_keys=True)}")
        for v in report["violations"][:20]:
            print(f"  - [{v['code']}] {v.get('section_id', '')}: {v['detail']} ({v.get('file', '')})")
        if report["violation_count"] > 20:
            print(f"  ... ({report['violation_count'] - 20} more violations)")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
