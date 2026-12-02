"""Provider-neutral, non-authoritative external-model telemetry."""
import contextlib
import sys

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)

from apps_model_telemetry.telemetry_facade import record_llm_call

__all__ = ["record_llm_call"]
