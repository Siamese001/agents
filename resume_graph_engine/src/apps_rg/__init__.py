"""apps_rg package."""
from __future__ import annotations

import contextlib
import sys

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)
__version__ = "0.1.0"


def ensure_dotenv_loaded() -> None:
    """Load the repo-root ``.env`` lazily on explicit runtime entry rather than package import."""
    import sys
    from apps_rg.config.runtime_env import get_runtime_env_str

    if "pytest" in sys.modules:
        return
    if get_runtime_env_str("APPS_RG_TEST_HARNESS"):
        return
    if get_runtime_env_str("APPS_RG_SKIP_DOTENV_AUTOLOAD"):
        return
    try:
        from apps_rg.runtime.env_bootstrap import bootstrap_apps_rg_env

        bootstrap_apps_rg_env()
    except Exception:  # noqa: BLE001  # guardian: allow-broad-exception -- explicitly approved governance exemption
        pass
