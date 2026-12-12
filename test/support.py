"""Shared pieces of the test suites."""

import importlib.util
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "update.py")
STUB = os.path.join(HERE, "stubs", "pnpm")


def load_script():
    """Import scripts/update.py as a module, without running it."""
    spec = importlib.util.spec_from_file_location("update", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
