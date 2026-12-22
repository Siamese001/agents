"""Approved host-drafting models and the no-commercial-LLM guard (shared SSOT).

Operator policy (12/13/2026, mirrors the DIE 12/11/2026 policy) for ``resume_graph_engine``
(``apps_rg``) and ``outreach_engine`` (``apps_lic``):

1. Never call a commercial LLM API and never read a provider key. Every former keyed path calls
   :func:`block_commercial_llm`, which raises :class:`CommercialLLMEgressBlocked` with the
   ``FAIL_CLOSED_NO_COMMERCIAL_LLM`` code.
2. Drafting happens in the operator's host Claude chat (a Claude Code session), and only with an
   approved model: Claude Haiku 4.5, Haiku 5.5, Sonnet 5.5, Sonnet 5.6, Opus 5.5 or Opus 5.6 (Haiku 5.5,
   Sonnet 5.6 and Opus 5.6 added 12/21/2026). Any other
   model (Fable, a non-Claude model, an unapproved Claude version, unknown or missing) fails closed with
   :class:`UnapprovedDraftingModelError` (code ``UNAPPROVED_DRAFTING_MODEL``).
3. Judging, selecting and auditing run only on the keyless headless OpenAI CLI
   (``infrastructure.sdks_mcps.openai_cli_transport``) on the operator's ChatGPT sign-in (operator
   decision 12/18/2026), with only the models in
   :data:`APPROVED_OPENAI_CLI_JUDGE_MODELS` (operator decision 12/20/2026: ``gpt-6.2-sol`` only; the gpt-5.6
   models are retired); anything else fails closed with :class:`UnapprovedJudgeModelError`
   (code ``UNAPPROVED_JUDGE_MODEL``).
4. ``INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`` (enforced here by :func:`assert_openai_cli_judge_model` and
   :func:`assert_openai_cli_judge_panel`): every judge is an approved OpenAI CLI model and no judge shares the
   writer's family (``anthropic`` for every Claude draft; ``openai`` for anything a gpt or OpenAI CLI model
   wrote, which therefore no OpenAI CLI judge may grade). The two judge slots of a panel are two independent
   calls (separate ephemeral ``codex exec`` threads); they may use the same approved model. The pairing of
   models and efforts to judge slots lives in one config place (``openai_cli_judge_pairing`` in
   ``config/provider_profiles.yaml``, read by ``infrastructure.sdks_mcps.openai_cli_judge_pairing``).

The module is stdlib only and deterministic: it never touches the network and never reads an
environment variable. ``COMMERCIAL_LLM_KEY_NAMES`` is the single denylist of provider key names;
other modules derive from it instead of spelling key names themselves.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NoReturn

__all__ = [
    "APPROVED_CLAUDE_DRAFTING_MODELS",
    "APPROVED_OPENAI_CLI_JUDGE_MODELS",
    "APPROVED_DRAFTING_MODEL_LABELS",
    "COMMERCIAL_LLM_KEY_NAMES",
    "CommercialLLMEgressBlocked",
    "FAIL_CLOSED_NO_COMMERCIAL_LLM",
    "OPENAI_CLI_JUDGE_FAMILY",
    "HOST_DRAFTING_HANDOFF",
    "INV_CLAUDE_DRAFTING_OPENAI_CLI_JUDGING",
    "OPENAI_CLI_EVALUATOR_KIND",
    "UNAPPROVED_DRAFTING_MODEL",
    "UNAPPROVED_JUDGE_MODEL",
    "VERDICT_MODEL_EFFORT_SUFFIXES",
    "UnapprovedDraftingModelError",
    "UnapprovedJudgeModelError",
    "WRITER_MODEL_FAMILY",
    "approved_openai_cli_judge_model",
    "approved_openai_cli_judge_model_label",
    "approved_openai_cli_verdict_model",
    "approved_drafting_model_label",
    "assert_openai_cli_judge_model",
    "assert_openai_cli_judge_panel",
    "block_commercial_llm",
    "is_commercial_llm_key",
    "is_secret_env_name",
    "model_family",
    "resolve_host_drafting_model",
    "strip_commercial_llm_keys",
    "strip_secret_env",
]

# ---------------------------------------------------------------------------
# No-commercial-LLM guard
# ---------------------------------------------------------------------------

#: Provider key names this repository must never read, load, forward or require.
COMMERCIAL_LLM_KEY_NAMES: frozenset[str] = frozenset(
    {
        "OPENAI_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "VERTEX_API_KEY",
        "ANTHROPIC_API_KEY",
        "XAI_API_KEY",
        "MISTRAL_API_KEY",  # ssot: exempt(HARDCODED_MODEL_LITERAL)
        "COHERE_API_KEY",
        "GROQ_API_KEY",
    }
)

FAIL_CLOSED_NO_COMMERCIAL_LLM = "FAIL_CLOSED_NO_COMMERCIAL_LLM"
HOST_DRAFTING_HANDOFF = (
    "Draft in the host Claude chat instead (--host-drafts DIR); judging runs only on the local OpenAI CLI."
)


class CommercialLLMEgressBlocked(ValueError, RuntimeError):
    """Raised when code would call a commercial LLM API or read a provider key.

    Subclasses both ``ValueError`` and ``RuntimeError`` so legacy callers that caught either
    credential error type still fail closed instead of crashing on an unexpected type.
    """

    code = FAIL_CLOSED_NO_COMMERCIAL_LLM

    def __init__(self, operation: str) -> None:
        self.operation = str(operation)
        super().__init__(
            f"{FAIL_CLOSED_NO_COMMERCIAL_LLM}: {self.operation} would call a commercial LLM API or read "
            f"a provider key, which this engine never does. {HOST_DRAFTING_HANDOFF}"
        )


def block_commercial_llm(operation: str) -> NoReturn:
    """Fail closed for a code path that would call a commercial LLM API or read a provider key."""
    raise CommercialLLMEgressBlocked(operation)


def is_commercial_llm_key(name: object) -> bool:
    """Return True when ``name`` is a commercial provider key name (case and whitespace insensitive)."""
    if not isinstance(name, str):
        return False
    return name.strip().upper() in COMMERCIAL_LLM_KEY_NAMES


def strip_commercial_llm_keys(mapping: object) -> dict[str, str]:
    """Return a copy of an env-style mapping with every commercial provider key removed.

    Only the key names are inspected; the values of provider keys are never read.
    """
    items = getattr(mapping, "items", None)
    if items is None:
        return {}
    return {k: v for k, v in items() if not is_commercial_llm_key(k)}


#: Variable names that hold a credential: any token, secret, password, private or access key, API key or
#: cookie (``GITHUB_TOKEN``, ``HF_TOKEN``, ``AWS_SECRET_ACCESS_KEY``, ``APPS_RG_ROUTE_HMAC_KEY`` ...). Matched on the
#: name only; a value is never read to decide.
_SECRET_ENV_NAME_RE = re.compile(
    r"(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|HMAC|CREDENTIAL|COOKIE|_KEY$|^KEY$)",
    re.IGNORECASE,
)


def is_secret_env_name(name: object) -> bool:
    """True for a commercial provider key or any variable whose name marks it as a credential."""
    if not isinstance(name, str):
        return False
    return is_commercial_llm_key(name) or bool(_SECRET_ENV_NAME_RE.search(name.strip()))


def strip_secret_env(mapping: object, *, keep: frozenset[str] = frozenset()) -> dict[str, str]:
    """Copy of an env-style mapping without commercial keys and without any credential-named variable.

    ``keep`` names credential variables a child process needs for its own sign-in (never a commercial key).
    Only names are inspected; no value is read to decide.
    """
    items = getattr(mapping, "items", None)
    if items is None:
        return {}
    return {
        k: v
        for k, v in items()
        if not is_commercial_llm_key(k) and (k in keep or not is_secret_env_name(k))
    }


# ---------------------------------------------------------------------------
# Approved host-drafting models
# ---------------------------------------------------------------------------

UNAPPROVED_DRAFTING_MODEL = "UNAPPROVED_DRAFTING_MODEL"

#: (family, version) pairs the operator approved for host-chat drafting.
APPROVED_CLAUDE_DRAFTING_MODELS: frozenset[tuple[str, str]] = frozenset(
    {("Haiku", "4.5"), ("Haiku", "5.5"), ("Sonnet", "5.5"), ("Sonnet", "5.6"), ("Opus", "5.5"), ("Opus", "5.6")}
)

#: Display labels of the approved models, sorted for stable messages.
APPROVED_DRAFTING_MODEL_LABELS: tuple[str, ...] = tuple(
    sorted(f"Claude {family} {version}" for family, version in APPROVED_CLAUDE_DRAFTING_MODELS)
)

#: OpenAI CLI model slugs the operator approved for judge-style calls (12/20/2026: every judge, selector,
#: auditor and research judge uses gpt-6.2-sol; the 12/18 gpt-5.6 sol/luna/terra approvals are retired).
#: Bare slugs only: reasoning effort is a separate argument, never a slug suffix.
APPROVED_OPENAI_CLI_JUDGE_MODELS: frozenset[str] = frozenset(
    {
        "gpt-6.2-sol",  # ssot: exempt(HARDCODED_MODEL_LITERAL)
    }
)

# "Claude Opus 5.5" style engine label.
_ANTHROPIC_ENGINE_LABEL_RE = re.compile(r"^Claude (Opus|Sonnet|Haiku) (\d+\.\d+)$")
# "claude-opus-5-5", "claude-haiku-4-5-20251001", "claude-opus-5-5[1m]" style model ids.
_ANTHROPIC_MODEL_ID_RE = re.compile(
    r"^claude-(opus|sonnet|haiku)-(\d+)-(\d+)(?:-\d{8})?(?:\[[^\]]*\])?$",
    re.IGNORECASE,
)
# Claude Code writes this placeholder model on locally synthesized assistant entries (not a model).
_SYNTHETIC_MODEL_MARKER = "<synthetic>"


class UnapprovedDraftingModelError(RuntimeError):
    """Raised when the host drafting model is missing, unknown or not on the approved list."""

    code = UNAPPROVED_DRAFTING_MODEL

    def __init__(self, detail: str, *, observed: str | None = None) -> None:
        self.detail = str(detail)
        self.observed = observed
        super().__init__(
            f"{UNAPPROVED_DRAFTING_MODEL}: {self.detail}. Drafting is allowed only in the host Claude chat "
            f"with one of: {', '.join(APPROVED_DRAFTING_MODEL_LABELS)}."
        )


def _family_version(text: str) -> tuple[str, str] | None:
    label = _ANTHROPIC_ENGINE_LABEL_RE.match(text)
    if label:
        return label.group(1), label.group(2)
    model_id = _ANTHROPIC_MODEL_ID_RE.match(text)
    if model_id:
        return model_id.group(1).capitalize(), f"{int(model_id.group(2))}.{int(model_id.group(3))}"
    return None


def approved_drafting_model_label(text: object) -> str:
    """Normalize an engine label or Anthropic model id to its approved label (``"Claude Opus 5.5"``).

    Raises :class:`UnapprovedDraftingModelError` for anything that is not an approved model.
    """
    raw = text.strip() if isinstance(text, str) else ""
    if not raw:
        raise UnapprovedDraftingModelError("no drafting model was reported", observed=None)
    parsed = _family_version(raw)
    if parsed is None:
        raise UnapprovedDraftingModelError(f"drafting model {raw!r} is not a recognized Claude model", observed=raw)
    if parsed not in APPROVED_CLAUDE_DRAFTING_MODELS:
        family, version = parsed
        raise UnapprovedDraftingModelError(
            f"drafting model {raw!r} (Claude {family} {version}) is not approved", observed=raw
        )
    family, version = parsed
    return f"Claude {family} {version}"


# ---------------------------------------------------------------------------
# Approved OpenAI CLI judge models
# ---------------------------------------------------------------------------

UNAPPROVED_JUDGE_MODEL = "UNAPPROVED_JUDGE_MODEL"

# "gpt-6.2-sol" style OpenAI CLI slug: version, then one lowercase name word.
_OPENAI_CLI_SLUG_RE = re.compile(r"^gpt-(\d+(?:\.\d+)?)-([a-z]+)$")


class UnapprovedJudgeModelError(RuntimeError):
    """Raised when an OpenAI CLI judge model is missing or not on :data:`APPROVED_OPENAI_CLI_JUDGE_MODELS`."""

    code = UNAPPROVED_JUDGE_MODEL

    def __init__(self, detail: str, *, observed: str | None = None) -> None:
        self.detail = str(detail)
        self.observed = observed
        super().__init__(
            f"{UNAPPROVED_JUDGE_MODEL}: {self.detail}. OpenAI CLI judge calls are allowed only with one of: "
            f"{', '.join(sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS))}."
        )


def approved_openai_cli_judge_model(text: object) -> str:
    """Return the canonical approved OpenAI CLI slug for ``text`` (trimmed, case-insensitive).

    Raises :class:`UnapprovedJudgeModelError` for anything not in :data:`APPROVED_OPENAI_CLI_JUDGE_MODELS`,
    including effort-suffixed slugs (effort is passed separately).
    """
    raw = text.strip() if isinstance(text, str) else ""
    if not raw:
        raise UnapprovedJudgeModelError("no OpenAI CLI judge model was given", observed=None)
    slug = raw.lower()
    if slug not in APPROVED_OPENAI_CLI_JUDGE_MODELS:
        raise UnapprovedJudgeModelError(f"OpenAI CLI model {raw!r} is not approved", observed=raw)
    return slug


#: Effort suffixes a recorded verdict's ``judge_model_id`` / ``requested_model_id`` may carry
#: (``"gpt-6.2-sol-high"``), the form decision-intelligence-engine's runner records and core-governance 1.4.2
#: accepts. Model pins and transport calls stay bare (:func:`approved_openai_cli_judge_model`).
VERDICT_MODEL_EFFORT_SUFFIXES: tuple[str, ...] = ("low", "medium", "high", "xhigh")


def approved_openai_cli_verdict_model(text: object) -> str:
    """Approved base slug named by a recorded verdict's model id, which may carry one effort suffix.

    ``"gpt-6.2-sol"`` and ``"gpt-6.2-sol-high"`` both return ``"gpt-6.2-sol"``. Anything else (an unapproved
    model, two suffixes, an unknown suffix, an empty id) raises :class:`UnapprovedJudgeModelError`.
    """
    try:
        return approved_openai_cli_judge_model(text)
    except UnapprovedJudgeModelError:
        low = text.strip().lower() if isinstance(text, str) else ""
        base, sep, suffix = low.rpartition("-")
        if sep and suffix in VERDICT_MODEL_EFFORT_SUFFIXES and base in APPROVED_OPENAI_CLI_JUDGE_MODELS:
            return base
        raise


def approved_openai_cli_judge_model_label(text: object) -> str:
    """Display label of an approved OpenAI CLI judge model (``"gpt-6.2-sol"`` -> ``"GPT-6.2 Sol"``)."""
    slug = approved_openai_cli_judge_model(text)
    match = _OPENAI_CLI_SLUG_RE.match(slug)
    if match is None:  # an approved slug outside the gpt-<version>-<name> shape: show it as is
        return slug
    return f"GPT-{match.group(1)} {match.group(2).capitalize()}"


# ---------------------------------------------------------------------------
# Claude drafts, OpenAI CLI judges (INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING)
# ---------------------------------------------------------------------------

#: Policy invariant this module enforces (``config/governance/policy_registry.yaml``).
INV_CLAUDE_DRAFTING_OPENAI_CLI_JUDGING = "INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING"  # ssot: exempt(HARDCODED_MODEL_LITERAL)
#: The only family that drafts. A judge, selector or auditor may never share it (no self-grading).
WRITER_MODEL_FAMILY = "anthropic"
#: Family of every approved OpenAI CLI judge model.
OPENAI_CLI_JUDGE_FAMILY = "openai"
#: ``evaluator_kind`` of every verdict an OpenAI CLI judge produces, exactly as decision-intelligence-engine's
#: verdicts carry it; core-governance 1.4.2 refuses any other kind on an OpenAI runner record (and this kind on
#: any other family's record). The one copy in this repo: ``apps_eval.graders.judge.blind_protocol`` takes the
#: plugin's ``OPENAI_CLI_EVALUATOR_KIND`` instead when the plugin exports it, and refuses a mismatch.
OPENAI_CLI_EVALUATOR_KIND = "openai_cli_headless_blind_judge"


def model_family(model: object) -> str:
    """Vendor family of a model slug or author label: ``anthropic``, ``openai``, ``google`` or ``""``.

    Every gpt model, approved or not, and anything labelled OpenAI, ChatGPT or ``codex`` (the OpenAI CLI
    executable's own name) is ``openai``: the family of every OpenAI CLI judge, so OpenAI CLI-written work can
    never be graded by an OpenAI CLI judge.
    """
    low = model.strip().lower() if isinstance(model, str) else ""
    if not low:
        return ""
    if low.startswith("claude") or "anthropic" in low:
        return "anthropic"
    if low.startswith(("gpt", "o1", "o3", "o4", "chatgpt")) or "openai" in low or "codex" in low:
        return "openai"
    if low.startswith("gemini") or "google" in low:
        return "google"
    return ""


def assert_openai_cli_judge_model(model: object, *, writer_family: str = WRITER_MODEL_FAMILY, context: str = "") -> str:
    """Return the canonical slug of one judge-style model, or fail closed.

    The model must be on :data:`APPROVED_OPENAI_CLI_JUDGE_MODELS` and must not belong to the writer's family.
    ``writer_family`` may be a family (``anthropic``, ``openai``) or the writer's model
    or author label (``gpt-5.6-sol``, ``codex``); both normalise through :func:`model_family`.
    """
    where = f" ({context})" if context else ""
    slug = approved_openai_cli_judge_model(model)
    raw_writer = str(writer_family or "").strip().lower()
    writer = model_family(raw_writer) or raw_writer
    if writer and model_family(slug) == writer:
        raise UnapprovedJudgeModelError(f"judge {slug!r} shares the writer's family {writer!r}{where}", observed=slug)
    return slug


def assert_openai_cli_judge_panel(
    models: object, *, writer_family: str = WRITER_MODEL_FAMILY, context: str = ""
) -> tuple[str, ...]:
    """Enforcer of ``INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`` for a judge panel.

    Every judge is an approved OpenAI CLI model (:func:`assert_openai_cli_judge_model`) and none belongs to the
    writer's family. The slots are independent calls, so two slots may name the same approved model
    (operator decision 12/20/2026). Returns the canonical slugs in order.
    """
    where = f" ({context})" if context else ""
    if isinstance(models, (str, bytes)) or not hasattr(models, "__iter__"):
        raise UnapprovedJudgeModelError(f"a judge panel must be a sequence of models{where}")
    slugs = tuple(assert_openai_cli_judge_model(m, writer_family=writer_family, context=context) for m in models)  # type: ignore[union-attr]
    if not slugs:
        raise UnapprovedJudgeModelError(f"empty judge panel{where}")
    return slugs


def _latest_transcript_model(path: Path) -> str:
    """Return the model of the most recent main-chat assistant entry in a Claude Code JSONL transcript."""
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UnapprovedDraftingModelError(
            f"host chat transcript {str(path)!r} is unreadable ({type(exc).__name__})"
        ) from exc
    latest = ""
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain") is True:
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        if entry.get("type") != "assistant" and message.get("role") != "assistant":
            continue
        model = message.get("model")
        if isinstance(model, str) and model.strip() and model.strip() != _SYNTHETIC_MODEL_MARKER:
            latest = model.strip()
    if not latest:
        raise UnapprovedDraftingModelError(
            f"host chat transcript {str(path)!r} has no assistant model entry", observed=None
        )
    return latest


def resolve_host_drafting_model(transcript_hint: Path | str | None) -> str:
    """Return the approved label of the host Claude chat's drafting model.

    ``transcript_hint`` is either the host Claude Code session transcript (JSONL, as a ``Path`` or
    a path string to an existing file), in which case the most recent main-chat assistant entry's
    ``message.model`` wins, or a plain engine label / model id string. Sidechain (subagent) entries
    and ``<synthetic>`` placeholders are ignored. Missing, unreadable, empty or unapproved input
    raises :class:`UnapprovedDraftingModelError`.
    """
    if transcript_hint is None:
        raise UnapprovedDraftingModelError("no host chat transcript or model was provided")
    if isinstance(transcript_hint, Path):
        if not transcript_hint.is_file():
            raise UnapprovedDraftingModelError(f"host chat transcript {str(transcript_hint)!r} does not exist")
        return approved_drafting_model_label(_latest_transcript_model(transcript_hint))
    if not isinstance(transcript_hint, str) or not transcript_hint.strip():
        raise UnapprovedDraftingModelError("no host chat transcript or model was provided")
    hint = transcript_hint.strip()
    if _family_version(hint) is not None:
        return approved_drafting_model_label(hint)
    candidate = Path(hint).expanduser()
    try:
        is_file = candidate.is_file()
    except (OSError, ValueError):
        is_file = False
    if is_file:
        return approved_drafting_model_label(_latest_transcript_model(candidate))
    if "/" in hint or hint.endswith(".jsonl"):
        raise UnapprovedDraftingModelError(f"host chat transcript {hint!r} does not exist", observed=hint)
    return approved_drafting_model_label(hint)
