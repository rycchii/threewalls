"""Problems with Claude Code itself are reported quickly and plainly."""
import json
import subprocess
from pathlib import Path

import pytest

from threewalls import agent
from threewalls.agent import AgentError, check_ready


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(agent, "_ready", set())


folders = []


def claude_says(monkeypatch, stdout="", returncode=0, error=None):
    calls = []

    def fake_run(command, **options):
        calls.append(command)
        folders.append(options.get("cwd"))
        if error:
            raise error
        return subprocess.CompletedProcess(command, returncode, stdout, "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def reply(is_error, result):
    return json.dumps({"type": "result", "is_error": is_error, "result": result})


def test_expired_sign_in(monkeypatch):
    claude_says(monkeypatch, reply(True, 'Failed to authenticate. API Error: 401 {"type":"error"}'))
    with pytest.raises(AgentError, match="claude auth login"):
        check_ready("claude-haiku-4-5")


def test_unknown_model(monkeypatch):
    claude_says(monkeypatch, reply(True, "model: not-a-model not found"), returncode=1)
    with pytest.raises(AgentError, match="not-a-model"):
        check_ready("not-a-model")


@pytest.mark.parametrize("error, message", [
    (FileNotFoundError(), "isn't installed"),
    (subprocess.TimeoutExpired("claude", 90), "90 seconds"),
])
def test_missing_or_silent_claude(monkeypatch, error, message):
    claude_says(monkeypatch, error=error)
    with pytest.raises(AgentError, match=message):
        check_ready("m")


def test_checks_once_then_trusts_it(monkeypatch):
    calls = claude_says(monkeypatch, reply(False, "ok"))
    check_ready("m")
    check_ready("m")
    assert len(calls) == 1
    assert calls[0][calls[0].index("--tools") + 1] == "", "the test message gets no tools"


def test_checks_each_model_once(monkeypatch):
    calls = claude_says(monkeypatch, reply(False, "ok"))
    check_ready("a")
    check_ready("b")
    check_ready("a")
    assert len(calls) == 2, "a second model is checked too, since it may be mistyped or unavailable"


def test_check_runs_outside_the_repo(monkeypatch, tmp_path):
    """Started in the folder of the Claude Code session running threewalls, `claude` wipes that session's output."""
    monkeypatch.chdir(tmp_path)
    claude_says(monkeypatch, reply(False, "ok"))
    check_ready("m")
    assert folders[-1] and Path(folders[-1]) != tmp_path
