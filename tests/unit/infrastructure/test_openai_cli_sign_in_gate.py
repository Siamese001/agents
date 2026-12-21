"""The OpenAI CLI judges only on the Slalom enterprise ChatGPT sign-in (operator decision 12/20/2026).

Every sign-in file here is synthetic, written to a tmp CLI home (``CODEX_HOME``); no test reads the real one.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import stat
import sys
from typing import Any

import pytest

from infrastructure.sdks_mcps import openai_cli_transport as cx
from infrastructure.sdks_mcps import openai_cli_sign_in_gate as gate
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing, parse_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError


def _b64(obj: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode("utf-8")).decode("ascii").rstrip("=")


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: dict[str, Any] | str | None) -> Path:
    home = tmp_path / "cli_home"
    home.mkdir(exist_ok=True)
    if doc is not None:
        (home / "auth.json").write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


def _chatgpt(plan: str | None = "enterprise", email: str | None = "pat.lee@slalom.com", **extra: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {"sub": "synthetic"}
    if email is not None:
        claims["email"] = email
    if plan is not None:
        claims["https://api.openai.com/auth"] = {"chatgpt_plan_type": plan}
    token = f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.c3ludGhldGlj"
    return {"tokens": {"id_token": token, "access_token": "synthetic-access", "refresh_token": "synthetic-refresh"}, **extra}


# --- the policy lives in config ---------------------------------------------------------------------------------


def test_the_allowed_plans_and_domains_come_from_the_pairing_config() -> None:
    pairing = load_openai_cli_judge_pairing()
    assert pairing.sign_in_plan_types == ("ent26", "enterprise")
    assert pairing.sign_in_email_domains == ("slalom.com",)
    source = Path(gate.__file__).read_text(encoding="utf-8")
    assert "ent26" not in source and "slalom.com" not in source, "the policy is config, never code"


def test_a_pairing_without_a_sign_in_policy_fails_closed() -> None:
    import yaml

    doc = yaml.safe_load(Path("config/provider_profiles.yaml").read_text(encoding="utf-8"))
    doc["openai_cli_judge_pairing"].pop("sign_in")
    with pytest.raises(UnapprovedJudgeModelError, match="sign_in"):
        parse_openai_cli_judge_pairing(doc)
    doc["openai_cli_judge_pairing"]["sign_in"] = {"allowed_plan_types": [], "allowed_email_domains": ["slalom.com"]}
    with pytest.raises(UnapprovedJudgeModelError, match="at least one"):
        parse_openai_cli_judge_pairing(doc)


# --- allowed --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("plan", ["enterprise", "ent26", "Enterprise"])
def test_the_slalom_enterprise_sign_in_may_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: str) -> None:
    _home(tmp_path, monkeypatch, _chatgpt(plan=plan, email="Pat.Lee@Slalom.com"))
    ok = gate.check_judge_sign_in()
    assert ok.receipt() == {"plan_type": plan.lower(), "email_domain": "slalom.com", "passed": True}
    assert "pat" not in json.dumps(ok.receipt()).lower(), "the email user part is never kept"


# --- refused --------------------------------------------------------------------------------------------------


def test_no_sign_in_is_refused_with_the_login_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _home(tmp_path, monkeypatch, None)
    with pytest.raises(gate.JudgeSignInError) as info:
        gate.check_judge_sign_in()
    assert info.value.code == gate.JUDGE_SIGN_IN_UNAVAILABLE
    assert "the OpenAI CLI is not signed in; run `codex login` with the Slalom account" in str(info.value)


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param({"tokens": None}, id="no_tokens"),
        pytest.param({"tokens": {"id_token": ""}}, id="empty_id_token"),
        pytest.param({"tokens": {"id_token": "not-a-jwt"}}, id="not_a_jwt"),
        pytest.param({"tokens": {"id_token": "a.%%%.c"}}, id="bad_payload"),
        pytest.param("{not json", id="not_json"),
        pytest.param("[]", id="not_an_object"),
    ],
)
def test_an_unusable_sign_in_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: Any) -> None:
    _home(tmp_path, monkeypatch, doc)
    with pytest.raises(gate.JudgeSignInError) as info:
        gate.check_judge_sign_in()
    assert info.value.code == gate.JUDGE_SIGN_IN_UNAVAILABLE


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param({"auth_mode": "apikey", "tokens": None}, id="api_key_mode"),
        pytest.param(_chatgpt(OPENAI_API_KEY="sk-synthetic-not-real"), id="key_beside_tokens"),  # noqa: S106
    ],
)
def test_an_api_key_sign_in_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: dict[str, Any]) -> None:
    _home(tmp_path, monkeypatch, doc)
    with pytest.raises(gate.JudgeSignInError) as info:
        gate.check_judge_sign_in()
    assert info.value.code == gate.JUDGE_SIGN_IN_API_KEY
    assert "sk-synthetic" not in str(info.value)


@pytest.mark.parametrize(
    ("plan", "email", "seen_plan", "seen_domain"),
    [
        pytest.param("plus", "pat.lee@slalom.com", "plus", "slalom.com", id="personal_plan"),
        pytest.param("team", "pat.lee@slalom.com", "team", "slalom.com", id="team_plan"),
        pytest.param("enterprise", "pat.lee@gmail.com", "enterprise", "gmail.com", id="other_domain"),
        pytest.param("enterprise", "pat.lee@slalom.com.evil.io", "enterprise", "slalom.com.evil.io", id="lookalike"),
        pytest.param(None, "pat.lee@slalom.com", "", "slalom.com", id="no_plan_claim"),
        pytest.param("enterprise", None, "enterprise", "", id="no_email_claim"),
    ],
)
def test_any_other_plan_or_domain_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan: str | None,
    email: str | None,
    seen_plan: str,
    seen_domain: str,
) -> None:
    _home(tmp_path, monkeypatch, _chatgpt(plan=plan, email=email))
    with pytest.raises(gate.JudgeSignInError) as info:
        gate.check_judge_sign_in()
    assert info.value.code == gate.JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED
    assert info.value.receipt() == {
        "plan_type": seen_plan,
        "email_domain": seen_domain,
        "passed": False,
        "code": gate.JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED,
    }
    assert "pat.lee" not in str(info.value)


def test_the_home_defaults_to_the_cli_home_and_the_file_is_never_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert gate.openai_cli_home() == tmp_path / ".codex"
    home = _home(tmp_path, monkeypatch, _chatgpt())
    before = sorted(p.name for p in home.iterdir())
    gate.check_judge_sign_in()
    assert sorted(p.name for p in home.iterdir()) == before


# --- the transport enforces it before any call ----------------------------------------------------------------


def _fake_cli(tmp_path: Path) -> Path:
    log = tmp_path / "launched.txt"
    fake = tmp_path / "bin" / "codex"
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_text(
        f"#!{sys.executable}\nimport sys\n"
        "if sys.argv[1:] == ['--version']:\n    print('codex-cli 0.177.3'); sys.exit(0)\n"
        f"open({str(log)!r}, 'a').write('launched\\n')\nsys.exit(1)\n",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    return fake


@pytest.mark.parametrize(
    ("doc", "code"),
    [
        pytest.param(None, gate.JUDGE_SIGN_IN_UNAVAILABLE, id="not_signed_in"),
        pytest.param({"auth_mode": "apikey"}, gate.JUDGE_SIGN_IN_API_KEY, id="api_key"),
        pytest.param(_chatgpt(plan="plus"), gate.JUDGE_SIGN_IN_ACCOUNT_NOT_ALLOWED, id="personal_plan"),
    ],
)
def test_a_refused_sign_in_never_reaches_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: Any, code: str
) -> None:
    fake = _fake_cli(tmp_path)
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, str(fake))
    cx._version_banner.cache_clear()
    _home(tmp_path, monkeypatch, doc)
    ready, reason = cx.openai_cli_ready()
    assert ready is False and code in reason
    with pytest.raises(cx.OpenAICliSignInRefused) as info:
        cx.run_openai_cli("Return {}.", load_openai_cli_judge_pairing().selector().model, timeout_s=30)
    assert info.value.code == code and info.value.sign_in["passed"] is False
    assert not (tmp_path / "launched.txt").exists(), "no CLI call after a refused sign-in"
    cx._version_banner.cache_clear()


def test_the_check_function_reports_only_plan_domain_and_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _home(tmp_path, monkeypatch, _chatgpt(plan="ent26"))
    assert cx.check_openai_cli_sign_in() == {"plan_type": "ent26", "email_domain": "slalom.com", "passed": True}
