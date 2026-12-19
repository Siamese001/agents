"""Every X2 gate id a lane's ``run_*_x2_gates`` can emit, read through its whole call closure.

The drift audit used to read only the string literals passed to ``add(...)`` inside the lane's run
function. A gate emitted one call away (``add(result.gate_id, ...)`` where a helper built
``Result(gate_id="x2_...")``, a ``{"gate_id": ...}`` row a helper appended, an id built by an
f-string with the lane id) was invisible to it, so an alias that retired a live id, or a retired id a
helper still emitted, passed the audit (plant X2, ADV re-attack W5).

The scan starts at the run function (located through the runtime object, so re-exports and the
role-episode wrappers resolve to their real definition) and follows, transitively, every call and
every function reference that resolves statically to a function defined in an ``apps_rg`` module.
In each function body it collects:

* string constants shaped like a gate id (``x2_<snake_case>``), docstrings excluded;
* module constants with such a value, read by name (local or imported);
* ``+`` joins of those (``GATE_ID_BASE_RESUME + "_unify"``);
* f-strings whose head is ``x2_`` (literal or constant), as a template (``x2_{section_id}_word_budget``)
  that the caller specialises with the lane id.

It is a superset of what one call emits (an id a helper only reads is collected too), which is the
safe side for the question it answers: is a retired or aliased id reachable from a live lane?
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

GATE_ID_SHAPE = re.compile(r"^x2_[a-z0-9_]+$", re.IGNORECASE)
_PACKAGE_PREFIX = "apps_rg."
_MAX_DEPTH = 16
# Placeholder names that carry the lane id in templated gate ids (``f"x2_{section_id}_..."``).
_LANE_PLACEHOLDERS = frozenset({"section_id", "sid", "lane", "lane_id", "section"})
_LANE_TOKEN = "\x00LANE\x00"
_ANY_PART = "[a-z0-9_]+"


@dataclass(frozen=True)
class EmittedGateIds:
    """Gate ids reachable from one run function: literal ids and templated ids (as regexes)."""

    literals: frozenset[str]
    templates: frozenset[str]
    functions_scanned: int

    @property
    def opaque_templates(self) -> frozenset[str]:
        """Templates with no fixed rule text (``f"x2_{prefix}_{suffix}"``): they could name any id."""
        return frozenset(t for t in self.templates if not re.sub(r"x2_|_|\[a-z0-9_\]\+|\x00LANE\x00", "", t))

    def for_lane(self, section_id: str) -> frozenset[re.Pattern[str]]:
        """The templates that name a rule, as full-match patterns with the lane placeholder set."""
        lane = re.escape(section_id)
        return frozenset(
            re.compile("^" + template.replace(_LANE_TOKEN, lane) + "$")
            for template in self.templates - self.opaque_templates
        )

    def may_emit(self, gate_id: str, section_id: str) -> bool:
        return gate_id in self.literals or any(p.match(gate_id) for p in self.for_lane(section_id))


@dataclass
class _Module:
    name: str
    tree: ast.Module
    defs: dict[str, ast.AST]
    consts: dict[str, str]
    str_consts: dict[str, str]
    imports: dict[str, tuple[str, str]]
    module_aliases: dict[str, str]


@lru_cache(maxsize=None)
def _module(name: str) -> _Module | None:
    if not name.startswith(_PACKAGE_PREFIX):
        return None
    try:
        mod = importlib.import_module(name)
    except ImportError:
        return None
    path = getattr(mod, "__file__", None)
    if not path or not str(path).endswith(".py"):
        return None
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    defs: dict[str, ast.AST] = {}
    consts: dict[str, str] = {}
    str_consts: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defs[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if (
                len(targets) == 1
                and isinstance(targets[0], ast.Name)
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                str_consts[targets[0].id] = value.value
                if GATE_ID_SHAPE.match(value.value):
                    consts[targets[0].id] = value.value
    imports: dict[str, tuple[str, str]] = {}
    module_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                imports[alias.asname or alias.name] = (node.module, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    module_aliases[alias.asname] = alias.name
    return _Module(name, tree, defs, consts, str_consts, imports, module_aliases)


def _string_constant(module: _Module, name: str, depth: int = 0) -> str | None:
    """The value of a module-level string constant ``name`` (local or imported), else None."""
    if name in module.str_consts:
        return module.str_consts[name]
    if name in module.imports and depth < 6:
        source, attr = module.imports[name]
        target = _module(source)
        if target is not None:
            return _string_constant(target, attr, depth + 1)
    return None


def _resolve(module: _Module, name: str, depth: int = 0) -> tuple[str, Any] | None:
    """('def', (module, node)) or ('const', value) for ``name`` as seen from ``module``."""
    if name in module.defs:
        return "def", (module, module.defs[name])
    if name in module.consts:
        return "const", module.consts[name]
    if name in module.imports and depth < 6:
        source, attr = module.imports[name]
        target = _module(source)
        if target is not None:
            return _resolve(target, attr, depth + 1)
        submodule = _module(f"{source}.{attr}")
        if submodule is not None:
            return "module", submodule
    return None


def _resolve_attribute(module: _Module, node: ast.Attribute) -> tuple[str, Any] | None:
    if not isinstance(node.value, ast.Name):
        return None
    base = node.value.id
    target: _Module | None = None
    if base in module.module_aliases:
        target = _module(module.module_aliases[base])
    else:
        resolved = _resolve(module, base)
        if resolved is not None and resolved[0] == "module":
            target = resolved[1]
    return _resolve(target, node.attr) if target is not None else None


def _static_string(module: _Module, node: ast.AST) -> str | None:
    """A string an expression always evaluates to (constant, module constant, ``+`` of those)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return _string_constant(module, node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _static_string(module, node.left), _static_string(module, node.right)
        return left + right if left is not None and right is not None else None
    return None


def _docstring_nodes(node: ast.AST) -> set[int]:
    out: set[int] = set()
    for sub in ast.walk(node):
        body = getattr(sub, "body", None)
        if (
            isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module))
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
        ):
            out.add(id(body[0].value))
    return out


def _template(module: _Module, node: ast.JoinedStr) -> str | None:
    """``f"x2_{section_id}_word_budget"`` -> a regex; None for f-strings that are not gate ids."""
    parts: list[str] = []
    for index, value in enumerate(node.values):
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            if not re.fullmatch(r"[a-z0-9_]*", value.value):
                return None  # a message ("x2_failed lanes: ...") is not a gate id
            parts.append(value.value)
        elif isinstance(value, ast.FormattedValue):
            inner = value.value
            constant = _string_constant(module, inner.id) if isinstance(inner, ast.Name) else None
            if constant is not None and re.fullmatch(r"[a-z0-9_]*", constant):
                parts.append(constant)
            elif (isinstance(inner, ast.Name) and inner.id in _LANE_PLACEHOLDERS) or (
                isinstance(inner, ast.Attribute) and inner.attr in _LANE_PLACEHOLDERS
            ):
                parts.append(_LANE_TOKEN)
            else:
                parts.append(_ANY_PART)
        else:
            return None
        if index == 0 and not parts[0].startswith("x2_"):
            return None
    return "".join(parts) if parts else None


def _scan(module: _Module, node: ast.AST, seen: set[tuple[str, int]], out: dict[str, set[str]], depth: int) -> None:
    key = (module.name, getattr(node, "lineno", 0))
    if key in seen or depth > _MAX_DEPTH:
        return
    seen.add(key)
    skip = _docstring_nodes(node)
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if id(sub) not in skip and GATE_ID_SHAPE.match(sub.value):
                out["literals"].add(sub.value)
        elif isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Add):
            joined = _static_string(module, sub)
            if joined is not None and GATE_ID_SHAPE.match(joined):
                out["literals"].add(joined)
        elif isinstance(sub, ast.JoinedStr):
            template = _template(module, sub)
            if template:
                out["templates"].add(template)
        elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            resolved = _resolve(module, sub.id)
            if resolved is None:
                continue
            kind, value = resolved
            if kind == "const":
                out["literals"].add(value)
            elif kind == "def" and not isinstance(value[1], ast.ClassDef):
                _scan(value[0], value[1], seen, out, depth + 1)
        elif isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Load):
            resolved = _resolve_attribute(module, sub)
            if resolved is None:
                continue
            kind, value = resolved
            if kind == "const":
                out["literals"].add(value)
            elif kind == "def" and not isinstance(value[1], ast.ClassDef):
                _scan(value[0], value[1], seen, out, depth + 1)


def emitted_gate_ids(function: Any) -> EmittedGateIds:
    """Gate ids reachable from ``function`` (a run function object) through its call closure."""
    return emitted_gate_ids_from([_definition(function)])


def emitted_gate_ids_from(roots: list[tuple[str, str]]) -> EmittedGateIds:
    """Gate ids reachable from several ``(module, function)`` roots, scanned as one closure."""
    seen: set[tuple[str, int]] = set()
    out: dict[str, set[str]] = {"literals": set(), "templates": set()}
    for module_name, name in roots:
        module = _module(module_name)
        if module is None or name not in module.defs:
            raise LookupError(f"cannot locate the definition of {module_name}.{name}")
        _scan(module, module.defs[name], seen, out, 0)
    return EmittedGateIds(frozenset(out["literals"]), frozenset(out["templates"]), len(seen))


# Post-X2 stamping every lane goes through: the gate-outputs writer (C0 metrics gates, canonical
# block ids) and the post-lane claim binding.
SHARED_POST_X2_ROOTS: tuple[tuple[str, str], ...] = (
    ("apps_rg.runtime.sections.section_x2_gate_outputs", "write_section_x2_gate_outputs"),
    ("apps_rg.runtime.sections.section_x2_gate_outputs", "write_x2_gate_outputs"),
    ("apps_rg.runtime.c0.resume_graph_claim_binding", "bind_final_claims_to_resume_graph_allocation"),
)


def _definition(function: Any) -> tuple[str, str]:
    target = inspect.unwrap(function)
    return str(getattr(target, "__module__", "")), str(getattr(target, "__name__", ""))


@lru_cache(maxsize=None)
def lane_emitted_gate_ids(section_id: str) -> EmittedGateIds:
    """Gate ids reachable from ``section_id``'s X2 run function and from its lane execution module.

    The lane execution module stamps gates after the run function returns (the base-resume n-gram
    gates, lane-specific post-X2 gates); every function it defines is a root, with the post-X2
    stamping every lane shares (``SHARED_POST_X2_ROOTS``).
    """
    from apps_rg.runtime.sections.section_x2_x1d_contract import _module_from_repo_ref, lane_x2_x1d_spec

    spec = lane_x2_x1d_spec(section_id)
    roots = [_definition(getattr(_module_from_repo_ref(spec.x2_module_ref), spec.x2_run_function)), *SHARED_POST_X2_ROOTS]
    lane_module = _module(spec.lane_module_import)
    if lane_module is not None:
        roots.extend(
            (lane_module.name, name)
            for name, node in lane_module.defs.items()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        )
    return emitted_gate_ids_from(roots)


__all__ = [
    "SHARED_POST_X2_ROOTS",
    "GATE_ID_SHAPE", "EmittedGateIds", "emitted_gate_ids", "emitted_gate_ids_from", "lane_emitted_gate_ids"]
