"""Each role can do its job and nothing else."""
import json
import subprocess
import sys

import pytest

from threewalls.agent import POLICY
from threewalls.policy import decide
from threewalls.roles import CODER, PLANNER, REVIEWER, TESTER


@pytest.fixture
def root(tmp_path):
    root = tmp_path.resolve() / "work"
    for name in ("src", "tests", ".pipeline"):
        (root / name).mkdir(parents=True)
    return root


@pytest.mark.parametrize("role, path, allowed", [
    (CODER, "src/a.py", True), (CODER, "src/new/a.py", True),
    (CODER, "tests/test_a.py", False), (CODER, ".pipeline/01-spec.json", False),
    (CODER, "src/../tests/test_a.py", False), (CODER, "src", True), (CODER, "srcfoo/a.py", False),
    (CODER, "/etc/hosts", False), (CODER, "~/.zshrc", False), (CODER, "README.md", False),
    (TESTER, "tests/test_a.py", True), (TESTER, "src/a.py", False),
    (PLANNER, "src/a.py", False), (PLANNER, ".pipeline/01-spec.json", False),
    (REVIEWER, "src/a.py", False), (REVIEWER, ".pipeline/04-verdict.json", False),
])
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_writes(root, tool, role, path, allowed):
    assert decide(tool, {"file_path": path}, root, role.write_dir)[0] is allowed


@pytest.mark.parametrize("tool, args, allowed", [
    ("Read", {"file_path": "src/a.py"}, True), ("Read", {"file_path": "../secret"}, False),
    ("Read", {"file_path": "/etc/passwd"}, False), ("Read", {"file_path": "~/.ssh/id_rsa"}, False),
    ("Read", {}, False),
    ("Glob", {"pattern": "**/*.py"}, True), ("Glob", {"pattern": "/Users/**"}, False),
    ("Glob", {"pattern": "../../*"}, False), ("Glob", {"pattern": "*", "path": "/"}, False),
    ("Grep", {"pattern": "/api/.."}, True), ("Grep", {"pattern": "key", "path": "/Users"}, False),
    ("Grep", {"pattern": "key", "glob": "../*"}, False),
])
def test_reads_stay_in_the_workspace(root, tool, args, allowed):
    assert decide(tool, args, root, None)[0] is allowed


@pytest.mark.parametrize("tool", ["Bash", "WebFetch", "WebSearch", "Task", "NotebookEdit", "mcp__mail__send"])
def test_other_tools_are_denied(root, tool):
    assert not decide(tool, {"file_path": "src/a.py"}, root, "src")[0]


def test_symlinks_cannot_escape(root, tmp_path):
    (root / "src" / "out").symlink_to(tmp_path)
    assert not decide("Read", {"file_path": "src/out/secret"}, root, "src")[0]
    assert not decide("Write", {"file_path": "src/out/a.py"}, root, "src")[0]
    (root / "src" / "out").unlink()
    (root / "src").rmdir()
    (root / "src").symlink_to(tmp_path)
    assert not decide("Write", {"file_path": "src/a.py"}, root, "src")[0]


def run_hook(root, stdin):
    options = {"root": str(root), "role": "coder", "write_dir": "src", "denials": str(root.parent / "denials")}
    return subprocess.run([sys.executable, "-I", POLICY], env={"THREEWALLS_POLICY": json.dumps(options)},
                          input=stdin, capture_output=True, text=True)


def test_hook_denies_and_logs(root):
    result = run_hook(root, json.dumps({"tool_name": "Write", "tool_input": {"file_path": "tests/x.py"}}))
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert json.loads((root.parent / "denials").read_text())["role"] == "coder"


@pytest.mark.parametrize("stdin", ["not json", "{}", '{"tool_name": "Read", "tool_input": {"file_path": 5}}'])
def test_hook_blocks_when_it_breaks(root, stdin):
    assert run_hook(root, stdin).returncode == 2
