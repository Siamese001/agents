"""apps_lic_v2: Standalone Lifecycle Intelligence & Communication Engine."""

import contextlib
import sys

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)
__version__ = "2.0.0"
