import os
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def this_python_first(monkeypatch):
    """Test commands find "python3" on the PATH, so point it at the Python running these tests."""
    folder = Path(sys.executable).parent
    if not (folder / "python3").exists():
        pytest.exit(f"expected python3 beside {sys.executable}")
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture(autouse=True)
def own_signing_key(monkeypatch, tmp_path_factory):
    """Tests sign ledgers with a throwaway key, never the one in your home folder."""
    monkeypatch.setenv("THREEWALLS_KEY_FILE", str(tmp_path_factory.mktemp("key") / "ledger.key"))
