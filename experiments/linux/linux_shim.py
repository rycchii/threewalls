"""A pytest plugin that swaps bubblewrap in for the macOS sandbox, so the existing tests can run on Linux."""
import json
import sys
from pathlib import Path

from threewalls import sandbox


def _profile(work, readable=(), pipe=None):
    python = {str(Path(p).resolve()) for p in (sys.prefix, sys.base_prefix)}
    return json.dumps({"work": str(work), "pipe": str(pipe) if pipe else None,
                       "readable": [*sorted(python), str(sandbox.WATCHER), *map(str, readable)]})


sandbox.SANDBOX = str(Path(__file__).resolve().with_name("fake-sandbox-exec"))
sandbox._profile = _profile
sandbox.PRIVATE = ["/home", "/root", "/opt", "/mnt", "/media", "/tmp", "/var/tmp"]
