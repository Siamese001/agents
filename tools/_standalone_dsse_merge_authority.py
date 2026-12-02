"""Auto-synced standalone DSSE envelope and orthogonal merge authority gate fallback."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "ffb3bf2a0d0c7966aab3510d4112b590847bba23883ddc078b70c87007ba200b"

try:
    import pwd
except ImportError:
    pwd = None  # type: ignore[assignment]

IN_TOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
READINESS_PREDICATE_TYPE = "https://decision-intelligence.engine/attestation/readiness/v1"
PR_REVIEW_PREDICATE_TYPE = "https://decision-intelligence.engine/attestation/pr-review/v1"
MERGE_AUTHORITY_PAYLOAD_TYPE = "application/vnd.agy.merge-authority+json"
VALID_MERGE_OPS: frozenset[str] = frozenset({"merge_noff", "ff", "ff_remote", "rollback", "orphan_reset"})
VALID_MERGE_MODES: frozenset[str] = frozenset({"local-merge", "remote-pr"})
DEFAULT_MERGE_MODE = "local-merge"
ENFORCEMENT_SENTINEL_NAME = "governed_dsse_enforced"
PROTECTED_EXACT_REFS: frozenset[str] = frozenset({"refs/heads/main", "refs/heads/master"})

def _resolve_hmac_key_root(repo_root: Path) -> Path:
    """Resolve primary repository root when `repo_root` is a linked git worktree."""
    base = Path(repo_root).resolve()
    git_marker = base / ".git"
    if not git_marker.is_file():
        return base
    try:
        first_line = git_marker.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
    except (OSError, IndexError):
        return base
    if not first_line.startswith("gitdir:"):
        return base
    raw_dir = Path(first_line.split(":", 1)[1].strip())
    git_dir = raw_dir if raw_dir.is_absolute() else (base / raw_dir)
    resolved = git_dir.resolve()
    if resolved.parent.name == "worktrees" and resolved.parent.parent.name == ".git":
        return resolved.parent.parent.parent
    return base

def _load_or_create_governance_hmac_key(repo_root: Path) -> bytes:
    """Resolve local HMAC-SHA256 key outside git (env override or .local/keys/governance_hmac.key)."""
    for env_name in ("NEE_GOVERNANCE_HMAC_KEY", "GOVERNANCE_HMAC_KEY"):
        env_key = os.environ.get(env_name, "").strip()
        if env_key:
            return hashlib.sha256(env_key.encode("utf-8")).digest()
    key_path = _resolve_hmac_key_root(repo_root) / ".local" / "keys" / "governance_hmac.key"
    if key_path.is_file() and key_path.read_text(encoding="utf-8").strip():
        return hashlib.sha256(key_path.read_text(encoding="utf-8").strip().encode("utf-8")).digest()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    fresh = secrets.token_hex(32)
    key_path.write_text(fresh + "\n", encoding="utf-8")
    try:
        key_path.chmod(0o600)
    except OSError:
        pass
    return hashlib.sha256(fresh.encode("utf-8")).digest()

def compute_governance_hmac(repo_root: Path, payload: Mapping[str, Any]) -> str:
    """Compute canonical HMAC-SHA256 over payload using DIE-compatible byte-math."""
    body = {k: v for k, v in payload.items() if k != "hmac_sha256"}
    canon = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(_load_or_create_governance_hmac_key(_resolve_hmac_key_root(repo_root)), canon, hashlib.sha256).hexdigest()

def verify_governance_hmac(repo_root: Path, payload: Mapping[str, Any]) -> bool:
    sig = str(payload.get("hmac_sha256") or "").strip()
    return bool(sig) and hmac.compare_digest(sig, compute_governance_hmac(repo_root, payload))

def _compute_dsse_hmac_sig(repo_root: Path, payload_type: str, payload_b64: str, payload_hash: str) -> str:
    mac = compute_governance_hmac(
        _resolve_hmac_key_root(repo_root),
        {"payloadType": payload_type, "payload": payload_b64, "payload_sha256": payload_hash},
    )
    return f"hmac-sha256:{mac}"

def create_in_toto_statement(
    tree_digest: str, predicate: dict[str, Any], predicate_type: str = READINESS_PREDICATE_TYPE, subject_name: str = "git-tree"
) -> dict[str, Any]:
    return {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": [{"name": subject_name, "digest": {"sha256": tree_digest}}],
        "predicateType": predicate_type,
        "predicate": predicate,
    }

def wrap_dsse_envelope(statement: dict[str, Any], signatures: list[dict[str, str]] | None = None, *, repo_root: Path) -> dict[str, Any]:
    """Wrap in-toto Statement in an HMAC-SHA256 DSSE envelope (exact DIE envelope.py byte-math)."""
    payload_type = "application/vnd.in-toto+json"
    payload_bytes = json.dumps(statement, sort_keys=True).encode("utf-8")
    payload_b64 = base64.b64encode(payload_bytes).decode("ascii")
    payload_hash = hashlib.sha256(payload_bytes).hexdigest()
    default_sig = _compute_dsse_hmac_sig(repo_root, payload_type, payload_b64, payload_hash)
    return {
        "payloadType": payload_type, "payload": payload_b64, "payload_sha256": payload_hash,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "signatures": signatures or [{"keyid": "local-governance-hmac-v1", "sig": default_sig}],
    }

def unwrap_dsse_envelope(
    envelope: dict[str, Any],
    *,
    repo_root: Path,
    verify_hmac: bool = True,
    allow_pr_train_shards: bool = False,
) -> dict[str, Any]:
    """Extract and verify HMAC-SHA256 DSSE envelope (fail-closed on unsigned dicts)."""
    if not isinstance(envelope, dict):
        raise ValueError("Envelope must be a JSON object")
    if "_type" in envelope and "subject" in envelope:
        if verify_hmac:
            raise ValueError("Unsigned raw in-toto statement rejected; HMAC-SHA256 DSSE envelope required")
        return envelope
    if "payload" not in envelope:
        raise ValueError("Unrecognized attestation format: missing DSSE payload")
    payload_b64 = str(envelope["payload"])
    payload_bytes = base64.b64decode(payload_b64, validate=True)
    computed_hash = hashlib.sha256(payload_bytes).hexdigest()
    recorded_hash = str(envelope.get("payload_sha256") or "").strip()
    if recorded_hash and not hmac.compare_digest(recorded_hash, computed_hash):
        raise ValueError("DSSE payload_sha256 digest mismatch")
    if verify_hmac:
        payload_type = str(envelope.get("payloadType") or "application/vnd.in-toto+json")
        expected_sig = _compute_dsse_hmac_sig(repo_root, payload_type, payload_b64, computed_hash)
        sigs = envelope.get("signatures")
        valid_sig = isinstance(sigs, list) and any(
            isinstance(e, dict)
            and str(e.get("sig") or "").startswith("hmac-sha256:")
            and hmac.compare_digest(str(e.get("sig") or ""), expected_sig)
            for e in sigs
        )
        if not valid_sig:
            raise ValueError("DSSE HMAC-SHA256 signature verification failed")
    decoded = json.loads(payload_bytes.decode("utf-8"))
    if not allow_pr_train_shards and isinstance(decoded, dict):
        pred = decoded.get("predicate")
        if isinstance(pred, dict) and pred.get("pr_train_shard"):
            raise ValueError("PR train shard envelope rejected unless allow_pr_train_shards=True")
    return decoded

def resolve_real_user_home() -> Path:
    """Resolve user home via OS passwd DB (`pwd.getpwuid`), immune to HOME=/tmp env spoofing."""
    if pwd is not None:
        try:
            pw_dir = pwd.getpwuid(os.getuid()).pw_dir
            if pw_dir:
                return Path(pw_dir).resolve()
        except (KeyError, OSError):
            pass
    return Path.home().resolve()

def resolve_merge_authority_key_path() -> Path:
    """Resolve orthogonal merge_authority.key strictly under real OS user home."""
    return resolve_real_user_home() / ".local" / "share" / "agy-governance" / "merge_authority.key"

def _load_or_create_merge_authority_key(key_path: Path | None = None) -> bytes:
    kp = Path(key_path).resolve() if key_path is not None else resolve_merge_authority_key_path()
    if kp.is_file():
        raw = kp.read_text(encoding="utf-8").strip()
        if raw:
            return hashlib.sha256(raw.encode("utf-8")).digest()
    kp.parent.mkdir(parents=True, exist_ok=True)
    fresh = secrets.token_hex(32)
    kp.write_text(fresh + "\n", encoding="utf-8")
    try:
        kp.chmod(0o600)
    except OSError:
        pass
    return hashlib.sha256(fresh.encode("utf-8")).digest()

def resolve_git_common_dir(repo_root: Path) -> Path:
    proc = subprocess.run(
        ["git", "-C", str(Path(repo_root).resolve()), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, check=False, timeout=10,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip()).resolve()
    return (_resolve_hmac_key_root(repo_root) / ".git").resolve()

def is_protected_ref(ref_name: str) -> bool:
    return ref_name in PROTECTED_EXACT_REFS or ref_name.startswith("refs/tags/")

def mint_merge_authority_envelope(
    *,
    repo_root: Path,
    ref_name: str,
    old_oid: str,
    new_oid: str,
    op: str = "merge_noff",
    mode: str = DEFAULT_MERGE_MODE,
    ttl_seconds: int = 120,
    key_path: Path | None = None,
) -> dict[str, Any]:
    """Mint an orthogonal DSSE merge authority envelope signed by merge_authority.key."""
    if op not in VALID_MERGE_OPS:
        raise ValueError(f"Unsupported merge op '{op}'")
    if mode not in VALID_MERGE_MODES:
        raise ValueError(f"Unsupported merge mode '{mode}'")
    now = int(time.time())
    claims = {
        "git_common_dir": str(resolve_git_common_dir(repo_root)),
        "ref": ref_name,
        "old_oid": old_oid,
        "new_oid": new_oid,
        "op": op,
        "mode": mode,
        "iat": now,
        "exp": now + max(1, int(ttl_seconds)),
        "nonce": secrets.token_hex(12),
    }
    payload_bytes = json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.b64encode(payload_bytes).decode("ascii")
    payload_hash = hashlib.sha256(payload_bytes).hexdigest()
    signing_input = json.dumps(
        {"payloadType": MERGE_AUTHORITY_PAYLOAD_TYPE, "payload": payload_b64, "payload_sha256": payload_hash},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    sig = hmac.new(_load_or_create_merge_authority_key(key_path), signing_input, hashlib.sha256).hexdigest()
    return {
        "payloadType": MERGE_AUTHORITY_PAYLOAD_TYPE,
        "payload": payload_b64,
        "payload_sha256": payload_hash,
        "signatures": [{"keyid": "merge-authority-v1", "sig": f"hmac-sha256:{sig}"}],
    }

def verify_merge_authority_envelope(
    envelope: Mapping[str, Any] | str,
    *,
    git_common_dir: Path,
    ref_name: str,
    old_oid: str,
    new_oid: str,
    now_ts: int | None = None,
    key_path: Path | None = None,
) -> tuple[bool, str]:
    """Verify an orthogonal DSSE merge authority envelope (fail-closed)."""
    try:
        env_obj = json.loads(envelope) if isinstance(envelope, str) else dict(envelope)
    except Exception:
        return False, "Malformed merge authority envelope JSON."
    if not isinstance(env_obj, dict) or env_obj.get("payloadType") != MERGE_AUTHORITY_PAYLOAD_TYPE:
        return False, "Invalid merge authority payloadType."
    try:
        payload_b64 = str(env_obj["payload"])
        payload_bytes = base64.b64decode(payload_b64, validate=True)
        computed_hash = hashlib.sha256(payload_bytes).hexdigest()
    except Exception:
        return False, "Invalid base64 payload in merge authority envelope."
    if not hmac.compare_digest(str(env_obj.get("payload_sha256") or ""), computed_hash):
        return False, "Merge authority payload_sha256 mismatch."
    signing_input = json.dumps(
        {"payloadType": MERGE_AUTHORITY_PAYLOAD_TYPE, "payload": payload_b64, "payload_sha256": computed_hash},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    expected_sig = "hmac-sha256:" + hmac.new(_load_or_create_merge_authority_key(key_path), signing_input, hashlib.sha256).hexdigest()
    sigs = env_obj.get("signatures")
    if not (isinstance(sigs, list) and any(isinstance(s, dict) and hmac.compare_digest(str(s.get("sig") or ""), expected_sig) for s in sigs)):
        return False, "Merge authority HMAC-SHA256 signature verification failed."
    claims = json.loads(payload_bytes.decode("utf-8"))
    now = int(time.time()) if now_ts is None else int(now_ts)
    if int(claims.get("exp", 0)) < now:
        return False, "Merge authority envelope expired."
    if claims.get("op") not in VALID_MERGE_OPS or claims.get("mode") not in VALID_MERGE_MODES:
        return False, "Invalid merge authority op or mode."
    if str(Path(str(claims.get("git_common_dir", ""))).resolve()) != str(Path(git_common_dir).resolve()):
        return False, "Merge authority git_common_dir mismatch."
    if claims.get("ref") != ref_name or claims.get("old_oid") != old_oid or claims.get("new_oid") != new_oid:
        return False, "Merge authority ref/old_oid/new_oid binding mismatch."
    return True, "OK"

def verify_reference_transaction(
    git_common_dir: Path,
    state: str,
    ref_updates: Sequence[tuple[str, str, str]],
    *,
    env: Mapping[str, str] | None = None,
    key_path: Path | None = None,
) -> tuple[bool, str]:
    """Fail-closed git reference-transaction gate for protected branches and tags."""
    if state != "prepared":
        return True, "non_prepared_state"
    common = Path(git_common_dir).resolve()
    if not (common / ENFORCEMENT_SENTINEL_NAME).is_file():
        return True, "dsse_not_enforced"
    protected = [(old, new, ref) for old, new, ref in ref_updates if is_protected_ref(ref)]
    if not protected:
        return True, "no_protected_refs"
    cur_env = os.environ if env is None else env
    if str(cur_env.get("GOVERNED_PR_MERGE", "")).strip() != "1":
        return False, "Direct mutation of protected ref blocked: GOVERNED_PR_MERGE=1 required."
    raw_env = str(cur_env.get("GOVERNED_MERGE_AUTHORITY_ENVELOPE", "")).strip()
    if not raw_env:
        return False, "Direct mutation of protected ref blocked: missing GOVERNED_MERGE_AUTHORITY_ENVELOPE."
    for old_oid, new_oid, ref_name in protected:
        ok, reason = verify_merge_authority_envelope(
            raw_env, git_common_dir=common, ref_name=ref_name, old_oid=old_oid, new_oid=new_oid, key_path=key_path
        )
        if not ok:
            return False, f"Protected ref '{ref_name}' rejected: {reason}"
    return True, "OK"

def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) >= 2 and args[0] == "--reference-transaction":
        state = args[1]
        repo_hint = Path(args[2]) if len(args) >= 3 else Path.cwd()
        common = resolve_git_common_dir(repo_hint)
        updates: list[tuple[str, str, str]] = []
        for ln in sys.stdin.read().splitlines():
            parts = ln.strip().split()
            if len(parts) == 3:
                updates.append((parts[0], parts[1], parts[2]))
        ok, reason = verify_reference_transaction(common, state, updates)
        if not ok:
            print(f"[GOVERNED-DSSE-BLOCK] {reason}", file=sys.stderr)
            return 2
        return 0
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
