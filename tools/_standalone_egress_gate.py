"""Auto-synced standalone fail-closed egress sanitization gate fallback."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Sequence
import zipfile

CORE_GOVERNANCE_LINTERS_SHA256 = "bcdf0d665b553d82ef31feadf265bea34fc959dd99ff760d04a0d5e6de3aa93c"

ZERO_SHA = "0" * 40
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_UNICODE_ESC_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_PRIVATE_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@(?!example\.com\b|users\.noreply\.github\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)
_SECRET_RE = re.compile(
    r"(?:\bsk-[A-Za-z0-9_\-]{16,}\b|\bAIza[0-9A-Za-z\-_]{20,}\b|\bAKIA[0-9A-Z]{12,}\b|"
    r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----)",
)
_COMP_TRAP_RE = re.compile(
    r"(?:\bCONFIDENTIAL_COMPENSATION\b|\bprivate\s+rate\s+card\b|\bclient\s+billing\s+rate\b|"
    r"\b(?:base\s+salary|total\s+compensation)\s*[:=\$]\s*\$?\d+)",
    re.IGNORECASE,
)
_HOST_HOME_RE = re.compile(r"/Users/[a-zA-Z0-9._-]+/(?:Git|git|\.gemini)/")
# SHA-256[:16] of lowercased restricted client/org/person tokens (zero plaintext literals).
_RESTRICTED_TOKEN_HASHES: frozenset[str] = frozenset({
    "276cc4711fb44f39",
    "630a78299ecbe3d5",
    "dafb0853c34bd28d",
})
_FORBIDDEN_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|/)\.agents/teamwork(?:/|$)", re.IGNORECASE),
    re.compile(r"(?:^|/)uploaded_org_charts(?:/|$)", re.IGNORECASE),
    re.compile(r"\.(?:docx|pem|key|p12|pfx)$", re.IGNORECASE),
    re.compile(r"(?:^|/)\.env(?:\..+)?$", re.IGNORECASE),
    re.compile(r"(?:^|/)[^/]*org[_-]?chart[^/]*\.(?:png|jpe?g|webp|pdf)$", re.IGNORECASE),
)
_BINARY_IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".bmp"})
_TEXT_SKIP_EXTS: frozenset[str] = frozenset({".woff", ".woff2", ".ttf", ".ico", ".pyc", ".so", ".dylib"})

def _tok_hash(word: str) -> str:
    return hashlib.sha256(word.lower().encode("utf-8")).hexdigest()[:16]

def _decode_bytes_fail_closed(raw: bytes, rel_path: str) -> tuple[str | None, list[str]]:
    if not raw:
        return "", []
    if raw[:2] in _UTF16_BOMS:
        try:
            return raw.decode("utf-16"), []
        except UnicodeDecodeError as exc:
            return None, [f"UNDECODABLE_UTF16:{rel_path}:{exc}"]
    if b"\x00" in raw:
        # Detect BOM-less UTF-16LE/BE before treating as corrupt binary text.
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                decoded = raw.decode(enc)
                if decoded.isprintable() or "\n" in decoded:
                    return decoded, []
            except UnicodeDecodeError:
                continue
        return None, [f"NUL_BYTE_ANOMALY:{rel_path}"]
    try:
        return raw.decode("utf-8"), []
    except UnicodeDecodeError as exc:
        return None, [f"UNDECODABLE_UTF8:{rel_path}:{exc}"]

def _expand_unicode_escapes(text: str) -> str:
    if "\\u" not in text:
        return text
    return _UNICODE_ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), text)

def scan_text_content(
    text: str,
    source_label: str,
    *,
    check_host_paths: bool = True,
    check_private_emails: bool = False,
    allow_token_hashes: frozenset[str] = frozenset(),
) -> list[str]:
    findings: list[str] = []
    expanded = _expand_unicode_escapes(text)
    for variant in (text, expanded) if expanded != text else (text,):
        if _SECRET_RE.search(variant):
            findings.append(f"SECRET_LEAK:{source_label}")
        if _COMP_TRAP_RE.search(variant):
            findings.append(f"COMPENSATION_TRAP:{source_label}")
        if check_host_paths and _HOST_HOME_RE.search(variant):
            findings.append(f"HOST_HOME_PATH:{source_label}")
        if check_private_emails and _PRIVATE_EMAIL_RE.search(variant):
            findings.append(f"PRIVATE_EMAIL:{source_label}")
        active_hashes = _RESTRICTED_TOKEN_HASHES - allow_token_hashes
        if active_hashes:
            for w in _WORD_RE.findall(variant):
                if _tok_hash(w) in active_hashes:
                    findings.append(f"RESTRICTED_TOKEN:{source_label}")
                    break
    return list(dict.fromkeys(findings))

def scan_file_bytes(
    rel_path: str,
    raw: bytes,
    *,
    allow_paths: frozenset[str] = frozenset(),
    check_host_paths: bool = True,
    check_private_emails: bool = False,
    allow_token_hashes: frozenset[str] = frozenset(),
) -> list[str]:
    norm = rel_path.replace("\\", "/").lstrip("./")
    if norm in allow_paths:
        return []
    findings: list[str] = []
    for pat in _FORBIDDEN_PATH_PATTERNS:
        if pat.search(norm):
            findings.append(f"FORBIDDEN_PATH:{norm}")
            break
    low = norm.lower()
    if low.endswith(".docx"):
        try:
            import io

            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for member in zf.namelist():
                    if member.endswith(".xml"):
                        xml_txt = zf.read(member).decode("utf-8", errors="replace")
                        findings.extend(
                            scan_text_content(
                                xml_txt,
                                f"{norm}!{member}",
                                check_host_paths=check_host_paths,
                                check_private_emails=check_private_emails,
                                allow_token_hashes=allow_token_hashes,
                            )
                        )
        except Exception as exc:
            findings.append(f"CORRUPT_DOCX:{norm}:{exc}")
        return list(dict.fromkeys(findings))
    ext = Path(low).suffix
    if ext in _BINARY_IMAGE_EXTS:
        if any(seg in low for seg in ("fixture", "org_chart", "screenshot", "resume", "intake", "output")):
            findings.append(f"RESTRICTED_IMAGE:{norm}")
        return list(dict.fromkeys(findings))
    if ext in _TEXT_SKIP_EXTS or low.endswith((".sqlite", ".sqlite3", ".db", ".bundle", ".zip", ".gz")):
        return list(dict.fromkeys(findings))
    decoded, dec_errs = _decode_bytes_fail_closed(raw, norm)
    if dec_errs:
        return list(dict.fromkeys([*findings, *dec_errs]))
    if decoded is not None:
        findings.extend(
            scan_text_content(
                decoded,
                norm,
                check_host_paths=check_host_paths,
                check_private_emails=check_private_emails,
                allow_token_hashes=allow_token_hashes,
            )
        )
    return list(dict.fromkeys(findings))

def _git(repo: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=not binary,
        check=False,
        timeout=60,
    )

def _read_commit_blobs(repo: Path, sha: str, rels: Sequence[str]) -> dict[str, bytes | None]:
    """Read every `<sha>:<rel>` blob through one `git cat-file --batch` process (None = unreadable)."""
    out: dict[str, bytes | None] = {rel: None for rel in rels}
    batchable = [rel for rel in rels if "\n" not in rel]  # batch protocol is newline-delimited
    if batchable:
        proc = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "--batch"],
            input="".join(f"{sha}:{rel}\n" for rel in batchable).encode("utf-8", errors="surrogateescape"),
            capture_output=True,
            check=False,
            timeout=60,
        )
        buf, pos = proc.stdout, 0
        for rel in batchable if proc.returncode == 0 else ():
            eol = buf.find(b"\n", pos)
            if eol < 0:
                break
            header = buf[pos:eol].split()
            pos = eol + 1
            if len(header) != 3 or not header[2].isdigit():
                continue  # "<spec> missing" / "ambiguous" -> stays None
            size = int(header[2])
            out[rel] = buf[pos:pos + size]
            pos += size + 1
    for rel in rels:
        if out[rel] is None and "\n" in rel:
            blob = _git(repo, "cat-file", "-p", f"{sha}:{rel}", binary=True)
            out[rel] = blob.stdout if blob.returncode == 0 else None
    return out

def _load_repo_allowlist(repo: Path) -> tuple[frozenset[str], frozenset[str]]:
    cfg = repo / "config" / "governance" / "egress_allowlist.json"
    if not cfg.is_file():
        return frozenset(), frozenset()
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        paths = frozenset(str(p).replace("\\", "/") for p in data.get("allow_paths", ()))
        hashes = frozenset(str(h).lower() for h in data.get("allow_token_hashes", ()))
        return paths, hashes
    except Exception:
        return frozenset(), frozenset()

def scan_worktree_head(repo: Path, *, check_host_paths: bool = True, check_private_emails: bool = False) -> dict[str, Any]:
    allow_paths, allow_hashes = _load_repo_allowlist(repo)
    proc = _git(repo, "ls-files", "-z", binary=True)
    if proc.returncode != 0:
        return {"passed": False, "mode": "worktree_head", "files_scanned": 0, "findings": ["GIT_LS_FILES_FAILED"]}
    rels = [b.decode("utf-8", errors="surrogateescape") for b in proc.stdout.split(b"\x00") if b]
    findings: list[str] = []
    for rel in rels:
        p = repo / rel
        if not p.is_file():
            continue
        try:
            raw = p.read_bytes()
        except OSError as exc:
            findings.append(f"UNREADABLE_FILE:{rel}:{exc}")
            continue
        findings.extend(
            scan_file_bytes(
                rel,
                raw,
                allow_paths=allow_paths,
                check_host_paths=check_host_paths,
                check_private_emails=check_private_emails,
                allow_token_hashes=allow_hashes,
            )
        )
    return {"passed": len(findings) == 0, "mode": "worktree_head", "files_scanned": len(rels), "findings": findings}

def scan_commit_shas(
    repo: Path,
    commits: Sequence[str],
    *,
    public_author_check: bool = False,
    check_host_paths: bool = True,
) -> dict[str, Any]:
    allow_paths, allow_hashes = _load_repo_allowlist(repo)
    findings: list[str] = []
    for sha in commits:
        meta = _git(repo, "show", "-s", "--format=%ae%n%ce%n%B", sha)
        if meta.returncode != 0:
            findings.append(f"UNREADABLE_COMMIT:{sha}")
            continue
        lines = meta.stdout.splitlines()
        ae = lines[0].strip().lower() if len(lines) > 0 else ""
        ce = lines[1].strip().lower() if len(lines) > 1 else ""
        body = "\n".join(lines[2:])
        if public_author_check:
            for role, em in (("author", ae), ("committer", ce)):
                if em and not em.endswith("@users.noreply.github.com"):
                    findings.append(f"NON_NOREPLY_{role.upper()}:{sha[:10]}:{em}")
        findings.extend(scan_text_content(body, f"commit:{sha[:10]}", check_host_paths=check_host_paths, allow_token_hashes=allow_hashes))
        fl = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-filter=ACMR", "-z", "--root", sha, binary=True)
        if fl.returncode != 0:
            findings.append(f"DIFF_TREE_FAILED:{sha[:10]}")
            continue
        rels = [b.decode("utf-8", errors="surrogateescape") for b in fl.stdout.split(b"\x00") if b]
        blobs = _read_commit_blobs(repo, sha, rels)
        for rel in rels:
            raw_blob = blobs[rel]
            if raw_blob is None:
                findings.append(f"UNREADABLE_BLOB:{sha[:10]}:{rel}")
                continue
            findings.extend(
                scan_file_bytes(
                    rel,
                    raw_blob,
                    allow_paths=allow_paths,
                    check_host_paths=check_host_paths,
                    allow_token_hashes=allow_hashes,
                )
            )
    return {"passed": len(findings) == 0, "mode": "commits", "commits_scanned": len(commits), "findings": list(dict.fromkeys(findings))}

def resolve_commits_for_range(repo: Path, local_sha: str, remote_sha: str) -> list[str]:
    if not local_sha or local_sha == ZERO_SHA:
        return []
    if not remote_sha or remote_sha == ZERO_SHA:
        proc = _git(repo, "rev-list", local_sha, "--not", "--remotes")
        # Empty here can still mean "new to THIS remote" (e.g. first push of private history to a public
        # remote), so keep the full-history fallback: it is the fail-closed path for new-remote pushes.
        if proc.returncode != 0 or not proc.stdout.strip():
            proc = _git(repo, "rev-list", local_sha)
    else:
        proc = _git(repo, "rev-list", f"{remote_sha}..{local_sha}")
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()] if proc.returncode == 0 else []

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fail-Closed Egress Sanitization Gate.")
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--worktree-head", action="store_true")
    ap.add_argument("--all-commits", action="store_true")
    ap.add_argument("--range", dest="rev_range", default="")
    ap.add_argument("--stdin-pre-push", action="store_true")
    ap.add_argument("--public-author-check", action="store_true")
    ap.add_argument("--no-host-path-check", action="store_true")
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args(argv)

    if os.environ.get("GOVERNED_PUSH_FORCE", "").strip() == "1":
        res = {"passed": False, "findings": ["FORBIDDEN_FORCE_BYPASS:GOVERNED_PUSH_FORCE=1"]}
        print(json.dumps(res, indent=2) if args.as_json else "\n".join(res["findings"]))
        return 2

    repo = args.repo.expanduser().resolve()
    check_hp = not args.no_host_path_check
    if args.worktree_head:
        res = scan_worktree_head(repo, check_host_paths=check_hp)
    elif args.all_commits:
        shas = [ln.strip() for ln in _git(repo, "rev-list", "HEAD").stdout.splitlines() if ln.strip()]
        res = scan_commit_shas(repo, shas, public_author_check=args.public_author_check, check_host_paths=check_hp)
    elif args.rev_range:
        parts = args.rev_range.split("..", 1)
        shas = resolve_commits_for_range(repo, parts[1], parts[0]) if len(parts) == 2 else [parts[0]]
        res = scan_commit_shas(repo, shas, public_author_check=args.public_author_check, check_host_paths=check_hp)
    elif args.stdin_pre_push:
        shas_all: list[str] = []
        for raw_ln in sys.stdin.read().splitlines():
            cols = raw_ln.split()
            if len(cols) >= 4:
                shas_all.extend(resolve_commits_for_range(repo, cols[1], cols[3]))
        res = scan_commit_shas(repo, list(dict.fromkeys(shas_all)), public_author_check=args.public_author_check, check_host_paths=check_hp)
    else:
        res = scan_worktree_head(repo, check_host_paths=check_hp)

    print(json.dumps(res, indent=2) if args.as_json else ("PASS" if res["passed"] else "\n".join(res["findings"])))
    return 0 if res["passed"] else 2

if __name__ == "__main__":
    raise SystemExit(main())
