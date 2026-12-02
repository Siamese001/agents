"""Auto-synced standalone Nine-Layer AST and git-tree hydrator fallback."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "14cbc32b3ff59fe62b7033d5f486d333fcfd30c9cd1dea3c60fb3d94df94c5a2"

FENCED_NON_GOVERNED_PLUGINS: frozenset[str] = frozenset({"slalom-visual-mcp-studio"})

def parse_yaml_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter including indented block scalars (`>`, `>-`, `|`, `|-`)."""
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), -1)
    if end_idx < 0:
        return {}, text
    meta: dict[str, Any] = {}
    i = 1
    while i < end_idx:
        raw = lines[i]
        s = raw.strip()
        i += 1
        if not s or s.startswith("#") or ":" not in s:
            continue
        k, v = s.split(":", 1)
        key, val = k.strip(), v.strip()
        if val in (">", ">-", "|", "|-"):
            buf: list[str] = []
            while i < end_idx and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                buf.append(lines[i].strip())
                i += 1
            meta[key] = ("\n" if val.startswith("|") else " ").join(x for x in buf if x).strip()
        else:
            val = val.strip("\"'")
            meta[key] = True if val.lower() == "true" else (False if val.lower() == "false" else val)
    return meta, "\n".join(lines[end_idx + 1 :])

def _eval_ast_expr(node: ast.AST | None, env: Mapping[str, Any], depth: int = 0) -> Any:
    """Resolve >=2-hop `ast.Name` / `ast.Dict` / `ast.List` / `ast.Constant` bindings safely."""
    if node is None or depth > 6:
        return None
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            val = env[node.id]
            return _eval_ast_expr(val, env, depth + 1) if isinstance(val, ast.AST) else val
        return None
    if isinstance(node, ast.Dict):
        out: dict[str, Any] = {}
        for k_node, v_node in zip(node.keys, node.values):
            if k_node is None:
                spread = _eval_ast_expr(v_node, env, depth + 1)
                if isinstance(spread, Mapping):
                    out.update(spread)
            else:
                k_val = _eval_ast_expr(k_node, env, depth + 1)
                if isinstance(k_val, str):
                    out[k_val] = _eval_ast_expr(v_node, env, depth + 1)
        return out
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [_eval_ast_expr(e, env, depth + 1) for e in node.elts]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_ast_expr(node.left, env, depth + 1)
        right = _eval_ast_expr(node.right, env, depth + 1)
        if isinstance(left, str) and isinstance(right, str):
            return left + right
    return None

def _collect_scope_bindings(stmts: Sequence[ast.stmt], base_env: Mapping[str, Any]) -> dict[str, Any]:
    env = dict(base_env)
    for st in stmts:
        if isinstance(st, ast.Assign):
            for tgt in st.targets:
                if isinstance(tgt, ast.Name):
                    env[tgt.id] = st.value
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None:
            env[st.target.id] = st.value
    return env

def _normalize_tool_dict(raw: Mapping[str, Any], server_id: str) -> dict[str, Any] | None:
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    schema = raw.get("inputSchema") if isinstance(raw.get("inputSchema"), Mapping) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
    meta = raw.get("_meta") if isinstance(raw.get("_meta"), Mapping) else {}
    ui_meta = meta.get("ui") if isinstance(meta.get("ui"), Mapping) else {}
    vis = ui_meta.get("visibility") if isinstance(ui_meta.get("visibility"), list) else ["model"]
    res_uri = ui_meta.get("resourceUri") or meta.get("ui/resourceUri") or ""
    return {
        "name": name.strip(),
        "server_id": server_id,
        "description": str(raw.get("description") or ""),
        "inputSchema": {"type": str(schema.get("type") or "object"), "properties": dict(props)},
        "visibility": [str(v) for v in vis],
        "resource_uri": str(res_uri),
    }

def extract_mcp_tools_from_source(source: str, *, server_id: str) -> list[dict[str, Any]]:
    """Extract MCP tool definitions with >=2-hop `ast.Name` schema resolution (0 imports/spawns)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    mod_env = _collect_scope_bindings(tree.body, {})
    tools: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(td: dict[str, Any] | None) -> None:
        if td and td["name"] not in seen:
            seen.add(td["name"])
            tools.append(td)

    def _scan_node(node: ast.AST, env: Mapping[str, Any]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == "tool":
                    tname = node.name
                    if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                        tname = dec.args[0].value
                    props = {a.arg: {"type": "string"} for a in node.args.args if a.arg not in ("self", "ctx")}
                    _add({"name": tname, "server_id": server_id, "description": ast.get_docstring(node) or "", "inputSchema": {"type": "object", "properties": props}, "visibility": ["model"], "resource_uri": ""})
            fn_env = _collect_scope_bindings(node.body, env)
            for child in node.body:
                _scan_node(child, fn_env)
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Tool":
            kw = {k.arg: _eval_ast_expr(k.value, env) for k in node.keywords if k.arg}
            _add(_normalize_tool_dict(kw, server_id))
        elif isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if "name" in keys and ("inputSchema" in keys or "description" in keys):
                val = _eval_ast_expr(node, env)
                if isinstance(val, Mapping):
                    _add(_normalize_tool_dict(val, server_id))
        for child in ast.iter_child_nodes(node):
            _scan_node(child, env)

    for st in tree.body:
        _scan_node(st, mod_env)
    return tools

def read_git_tree_blobs(repo_root: Path, tree_oid: str, rel_paths: Sequence[str] | None = None) -> dict[str, bytes]:
    """Read blobs from an unmaterialized git tree OID in 1 `git cat-file --batch` call."""
    root = Path(repo_root).resolve()
    ls = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "--name-only", tree_oid], capture_output=True, text=True, check=False, timeout=15)
    if ls.returncode != 0:
        return {}
    all_paths = [ln.strip() for ln in ls.stdout.splitlines() if ln.strip()]
    wanted = [p for p in all_paths if rel_paths is None or p in rel_paths]
    if not wanted:
        return {}
    spec_input = "".join(f"{tree_oid}:{p}\n" for p in wanted).encode("utf-8")
    proc = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=spec_input, capture_output=True, check=False, timeout=20)
    if proc.returncode != 0:
        return {}
    out: dict[str, bytes] = {}
    buf = proc.stdout
    pos = 0
    for rel in wanted:
        nl = buf.find(b"\n", pos)
        if nl < 0:
            break
        header = buf[pos:nl].decode("utf-8", errors="replace").split()
        pos = nl + 1
        if len(header) >= 3 and header[1] == "blob":
            size = int(header[2])
            out[rel] = buf[pos : pos + size]
            pos += size + 1
    return out

def load_external_mcp_lock(lock_path: Path) -> tuple[bool, dict[str, Any], list[str]]:
    """Load and SHA-256-verify `external_mcp_schemas.lock.json`."""
    if not Path(lock_path).is_file():
        return False, {}, [f"Missing external MCP lockfile: {lock_path}"]
    data = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    servers = data.get("servers") if isinstance(data.get("servers"), dict) else {}
    recorded = str(data.get("lock_sha256") or "")
    computed = hashlib.sha256(json.dumps(servers, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    if recorded and recorded != computed:
        return False, {}, [f"External MCP lock_sha256 mismatch: expected {recorded}, computed {computed}"]
    return True, data, []

def hydrate_candidate_state(
    repo_root: Path,
    *,
    tree_oid: str | None = None,
    plugins_dir: Path | None = None,
    central_index_path: Path | None = None,
    external_lock_path: Path | None = None,
) -> dict[str, Any]:
    """Hydrate all 9 governance layers from disk or unmaterialized git tree OID."""
    root = Path(repo_root).resolve()
    blobs: dict[str, bytes] = {}
    if tree_oid:
        blobs = read_git_tree_blobs(root, tree_oid)
    else:
        for pat in (".agents/rules/*.md", "rules/*.md", ".agents/skills/*/SKILL.md", "skills/*/SKILL.md", "mcp/*.py", "tools/mcp/*.py", "hooks.json", ".agents/hooks.json", "config/*.json", "config/governance/*.json", "pyproject.toml", "uv.lock"):
            for fp in sorted(root.glob(pat)):
                if fp.is_file():
                    blobs[fp.relative_to(root).as_posix()] = fp.read_bytes()

    rules, skills, mcp_tools, hooks, rubrics = {}, {}, [], {}, {}
    for rel, raw in sorted(blobs.items()):
        txt = raw.decode("utf-8", errors="ignore")
        if re.match(r"^(?:\.agents/)?rules/[^/]+\.md$", rel):
            fm, body = parse_yaml_frontmatter(txt)
            rules[rel] = {"frontmatter": fm, "body": body, "text": txt}
        elif re.match(r"^(?:\.agents/)?skills/([^/]+)/SKILL\.md$", rel):
            fm, body = parse_yaml_frontmatter(txt)
            skills[Path(rel).parent.name] = {"path": rel, "frontmatter": fm, "body": body}
        elif rel.endswith(".py") and ("mcp/" in rel or rel.endswith("_tool_schemas.py") or rel.endswith("_server.py")):
            srv_id = f"{root.name}_{Path(rel).stem}"
            mcp_tools.extend(extract_mcp_tools_from_source(txt, server_id=srv_id))
        elif rel in ("hooks.json", ".agents/hooks.json"):
            try:
                hooks[rel] = json.loads(txt)
            except Exception:
                hooks[rel] = {}
        elif rel.endswith(("judge_archetypes_v3.json", "surface_human_rubrics_v3.json")):
            rubrics[rel] = hashlib.sha256(raw).hexdigest()

    # Optional sibling plugin hydration (fencing non-governed plugins like slalom-visual-mcp-studio)
    if plugins_dir and Path(plugins_dir).is_dir():
        for pdir in sorted(Path(plugins_dir).iterdir()):
            if not pdir.is_dir() or pdir.name in FENCED_NON_GOVERNED_PLUGINS or pdir.resolve() == root:
                continue
            mcp_sub = pdir / "mcp"
            if mcp_sub.is_dir():
                for pyf in sorted(mcp_sub.glob("*.py")):
                    if pyf.name.endswith(("_server.py", "_tool_schemas.py")):
                        mcp_tools.extend(extract_mcp_tools_from_source(pyf.read_text(encoding="utf-8", errors="ignore"), server_id=f"{pdir.name}_{pyf.stem}"))
    elif central_index_path and Path(central_index_path).is_file():
        idx = json.loads(Path(central_index_path).read_text(encoding="utf-8"))
        for t in idx.get("mcp_tools") or ():
            if isinstance(t, Mapping):
                mcp_tools.append(dict(t))

    ext_ok, ext_data, ext_errs = (True, {}, [])
    if external_lock_path:
        ext_ok, ext_data, ext_errs = load_external_mcp_lock(external_lock_path)
        for srv_name, srv_obj in (ext_data.get("servers") or {}).items():
            for t in (srv_obj.get("tools") or ()):
                mcp_tools.append({"name": str(t["name"]), "server_id": srv_name, "description": str(t.get("description") or ""), "inputSchema": dict(t.get("inputSchema") or {}), "visibility": ["model"], "resource_uri": ""})

    return {
        "repo_root": str(root),
        "tree_oid": tree_oid or "",
        "rules": rules,
        "skills": skills,
        "mcp_tools": mcp_tools,
        "hooks": hooks,
        "rubrics": rubrics,
        "external_lock_ok": ext_ok,
        "external_lock_errors": ext_errs,
        "blobs": {k: hashlib.sha256(v).hexdigest() for k, v in blobs.items()},
    }
