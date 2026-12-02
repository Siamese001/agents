"""tools package."""
import contextlib
import sys
from pkgutil import extend_path

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)
__path__ = extend_path(__path__, __name__)
