"""W3 regression: resolve_scratch_max_output_tokens must not be function-local.

E2E-06: a function-local ``from ... import resolve_scratch_max_output_tokens`` made the
name local to the whole function, so an earlier use raised ``UnboundLocalError`` before
generation. The v2 engine imports it at module scope. This guard is provider-independent.
"""
from __future__ import annotations

import types

import pytest

from apps_rg.runtime.sections.executive_summary_v2 import contract_emitter, prompt_and_generate


@pytest.mark.parametrize("module", [prompt_and_generate, contract_emitter])
def test_scratch_token_cap_is_a_module_global_in_the_v2_engine(module: types.ModuleType) -> None:
    assert callable(module.resolve_scratch_max_output_tokens)
    functions = [
        value
        for value in vars(module).values()
        if isinstance(value, types.FunctionType) and value.__module__ == module.__name__
    ]
    assert not [fn.__name__ for fn in functions if "resolve_scratch_max_output_tokens" in fn.__code__.co_varnames]
    assert [fn.__name__ for fn in functions if "resolve_scratch_max_output_tokens" in fn.__code__.co_names]
