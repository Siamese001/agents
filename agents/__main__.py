"""CLI entrypoint when agents is executed as a module (python -m agents)."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from agents.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
