# /// script
# requires-python = ">=3.14.5,<3.15"
# dependencies = ["cinderx==2026.12.21.0"]
# ///
"""Run a CI module with the CinderX JIT enabled."""

import runpy
import sys

import cinderx.jit


if __name__ == "__main__":
    cinderx.jit.auto()
    if not cinderx.jit.is_enabled():
        raise RuntimeError("CinderX JIT is unavailable") from cinderx.get_import_error()
    runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)
