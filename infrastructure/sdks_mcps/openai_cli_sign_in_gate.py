"""The OpenAI CLI judges only on the operator's enterprise ChatGPT sign-in (operator decision 12/20/2026).

Before any judge call the transport checks which account the CLI is signed in with. The allowed plan types and
email domains are configuration, kept beside the judge pairing in the ``openai_cli_judge_pairing.sign_in`` block of
``config/provider_profiles.yaml`` (``openai_cli_judge_pairing.load_openai_cli_judge_pairing``), never in code.

What is read, and nothing else:
  * the CLI home: ``CODEX_HOME`` (the variable the CLI itself reads), else ``~/.codex``; the sign-in file there
    is read in place and never copied (a copy can rotate the refresh token and sign the operator out);
  * whether the file is an API-key sign-in (its mode field, or a provider key field with a value), never the key;
  * from the id token's payload (base64url, no signature check: this is a local gate): the plan type claim
    ``["https://api.openai.com/auth"]["chatgpt_plan_type"]`` and the domain of ``email``.

Refused, fail closed, with no fallback and no retry on another account: no sign-in
(``JUDGE_SIGN_IN_UNAVAILABLE``), an API-key sign-in (``JUDGE_SIGN_IN_API_KEY``), any other plan or domain
(``JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED``). A result names only the plan type, the email domain and pass/fail;
no token, file content or email user part is ever returned, logged or stored.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from typing import Any

from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError, is_commercial_llm_key

__all__ = [
    "JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED",
    "JUDGE_SIGN_IN_API_KEY",
    "JUDGE_SIGN_IN_UNAVAILABLE",
    "JudgeSignIn",
    "JudgeSignInError",
    "check_judge_sign_in",
    "openai_cli_home",
]

JUDGE_SIGN_IN_UNAVAILABLE = "JUDGE_SIGN_IN_UNAVAILABLE"
JUDGE_SIGN_IN_API_KEY = "JUDGE_SIGN_IN_API_KEY"
JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED = "JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED"

# The CLI's own names: the home variable it reads and the sign-in file it keeps there.
_CLI_HOME_ENV_VAR = "CODEX_HOME"
_SIGN_IN_FILE_NAME = "auth.json"
_AUTH_CLAIMS_KEY = "https://api.openai.com/auth"
_NOT_SIGNED_IN = "the OpenAI CLI is not signed in; run `codex login` with the Slalom account"
# The sign-in file is a few KB; anything far larger is not a sign-in file.
_MAX_SIGN_IN_FILE_BYTES = 1 << 20


class JudgeSignInError(RuntimeError):
    """The OpenAI CLI's sign-in may not judge. ``code`` is one of the ``JUDGE_SIGN_IN_*`` codes."""

    def __init__(self, code: str, detail: str, *, plan_type: str = "", email_domain: str = "") -> None:
        self.code = code
        self.detail = detail
        self.plan_type = plan_type
        self.email_domain = email_domain
        super().__init__(f"{code}: {detail}")

    def receipt(self) -> dict[str, Any]:
        """What a receipt may record about a refused sign-in: plan type, domain, pass/fail and the code."""
        return {"plan_type": self.plan_type, "email_domain": self.email_domain, "passed": False, "code": self.code}


@dataclass(frozen=True)
class JudgeSignIn:
    """An allowed sign-in: only the plan type and the email domain (never the user part or any token)."""

    plan_type: str
    email_domain: str
    passed: bool = True

    def receipt(self) -> dict[str, Any]:
        return asdict(self)


def openai_cli_home() -> Path:
    """The CLI home the OpenAI CLI itself uses: ``CODEX_HOME``, else ``~/.codex``."""
    raw = str(os.environ.get(_CLI_HOME_ENV_VAR) or "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".codex"


def _payload_claims(id_token: str) -> Mapping[str, Any]:
    """The JWT payload as JSON (base64url segment two). Signature is not checked: this is a local gate."""
    parts = id_token.split(".")
    if len(parts) != 3 or not parts[1]:
        raise JudgeSignInError(JUDGE_SIGN_IN_UNAVAILABLE, f"{_NOT_SIGNED_IN} (the id token is not a JWT)")
    segment = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(segment.encode("ascii")).decode("utf-8"))
    except (binascii.Error, UnicodeError, ValueError) as exc:
        raise JudgeSignInError(
            JUDGE_SIGN_IN_UNAVAILABLE, f"{_NOT_SIGNED_IN} (the id token payload is unreadable)"
        ) from exc
    if not isinstance(claims, Mapping):
        raise JudgeSignInError(JUDGE_SIGN_IN_UNAVAILABLE, f"{_NOT_SIGNED_IN} (the id token payload is not an object)")
    return claims


def _id_token(doc: Mapping[str, Any]) -> str:
    tokens = doc.get("tokens")
    raw = tokens.get("id_token") if isinstance(tokens, Mapping) else None
    if isinstance(raw, Mapping):  # some CLI builds keep the parsed token beside its raw form
        raw = raw.get("raw_jwt")
    return raw.strip() if isinstance(raw, str) else ""


def _is_api_key_sign_in(doc: Mapping[str, Any]) -> bool:
    mode = str(doc.get("auth_mode") or "").strip().lower().replace("_", "").replace("-", "")
    if mode == "apikey":
        return True
    # A provider key field with any value (the value itself is never looked at beyond being present).
    return any(is_commercial_llm_key(key) and bool(value) for key, value in doc.items())


def check_judge_sign_in(
    *,
    allowed_plan_types: tuple[str, ...] | None = None,
    allowed_email_domains: tuple[str, ...] | None = None,
) -> JudgeSignIn:
    """Return the allowed sign-in, or raise :class:`JudgeSignInError` (fail closed, no fallback).

    The allowed lists default to the ``openai_cli_judge_pairing.sign_in`` configuration.
    """
    if allowed_plan_types is None or allowed_email_domains is None:
        try:
            pairing = load_openai_cli_judge_pairing()
        except UnapprovedJudgeModelError as exc:
            raise JudgeSignInError(JUDGE_SIGN_IN_UNAVAILABLE, f"the judge sign-in policy is unreadable: {exc}") from exc
        allowed_plan_types = pairing.sign_in_plan_types if allowed_plan_types is None else allowed_plan_types
        allowed_email_domains = pairing.sign_in_email_domains if allowed_email_domains is None else allowed_email_domains
    plans = {p.strip().lower() for p in allowed_plan_types if p.strip()}
    domains = {d.strip().lower() for d in allowed_email_domains if d.strip()}
    if not plans or not domains:
        raise JudgeSignInError(JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED, "no plan type or email domain is allowed to judge")

    path = openai_cli_home() / _SIGN_IN_FILE_NAME
    try:
        if path.stat().st_size > _MAX_SIGN_IN_FILE_BYTES:
            raise JudgeSignInError(JUDGE_SIGN_IN_UNAVAILABLE, f"{_NOT_SIGNED_IN} (the sign-in file is not one)")
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise JudgeSignInError(JUDGE_SIGN_IN_UNAVAILABLE, _NOT_SIGNED_IN) from exc
    except (OSError, UnicodeError, ValueError) as exc:
        raise JudgeSignInError(
            JUDGE_SIGN_IN_UNAVAILABLE, f"{_NOT_SIGNED_IN} (the sign-in file is unreadable: {type(exc).__name__})"
        ) from exc
    if not isinstance(doc, Mapping):
        raise JudgeSignInError(JUDGE_SIGN_IN_UNAVAILABLE, f"{_NOT_SIGNED_IN} (the sign-in file is not an object)")
    if _is_api_key_sign_in(doc):
        raise JudgeSignInError(
            JUDGE_SIGN_IN_API_KEY, "the OpenAI CLI is signed in with an API key; judging needs the ChatGPT sign-in"
        )
    token = _id_token(doc)
    if not token:
        raise JudgeSignInError(JUDGE_SIGN_IN_UNAVAILABLE, _NOT_SIGNED_IN)
    claims = _payload_claims(token)
    auth = claims.get(_AUTH_CLAIMS_KEY)
    plan = str(auth.get("chatgpt_plan_type") or "").strip().lower() if isinstance(auth, Mapping) else ""
    email = str(claims.get("email") or "").strip()
    domain = email.rsplit("@", 1)[1].strip().lower() if "@" in email else ""
    if plan not in plans or domain not in domains:
        raise JudgeSignInError(
            JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED,
            f"the OpenAI CLI is signed in on plan {plan or 'unknown'!r} at domain {domain or 'unknown'!r}; judging "
            f"needs plan {sorted(plans)} at domain {sorted(domains)}",
            plan_type=plan,
            email_domain=domain,
        )
    return JudgeSignIn(plan_type=plan, email_domain=domain)
