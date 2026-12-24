"""AI-written code can't reach your files, your keys or the network."""
import socket
import tempfile
from pathlib import Path

import pytest

from threewalls import sandbox
from threewalls.sandbox import run_python, run_tests

pytestmark = pytest.mark.skipif(not Path(sandbox.SANDBOX).exists(), reason="macOS only")


@pytest.fixture
def work(tmp_path):
    work = tmp_path / "work"
    (work / "tests").mkdir(parents=True)
    return work


def attempt(work, code):
    return run_python(work, ["-c", code])


def test_normal_code_works(work):
    result = attempt(work, "open('x','w').write('hi'); print(open('x').read())")
    assert result.stdout.strip() == "hi", result.stdout


def test_cannot_read_or_write_outside(work):
    secret = work.parent / "secret"
    secret.write_text("FAKE-KEY")
    for code in (f"print(open({str(secret)!r}).read())", f"open({str(secret)!r}, 'w')",
                 f"import subprocess; subprocess.run(['/bin/cat', {str(secret)!r}], check=True)",
                 f"import os; os.listdir({str(Path.home())!r})"):
        result = attempt(work, code)
        assert result.returncode and "FAKE-KEY" not in result.stdout
    assert secret.read_text() == "FAKE-KEY"


def test_no_network(work):
    with socket.create_server(("127.0.0.1", 0)) as server:
        code = f"import socket; socket.create_connection(('127.0.0.1', {server.getsockname()[1]}), 3)"
        result = attempt(work, code)
    assert "Operation not permitted" in result.stdout


def test_no_inherited_keys(work, monkeypatch):
    monkeypatch.setenv("FAKE_API_KEY", "FAKE-KEY")
    assert "FAKE-KEY" not in attempt(work, "import os; print(dict(os.environ))").stdout


def test_refuses_to_run_without_a_sandbox(work, monkeypatch):
    monkeypatch.setattr(sandbox, "SANDBOX", "/nonexistent")
    with pytest.raises(RuntimeError):
        attempt(work, "pass")


@pytest.mark.parametrize("code, passed", [
    ("def test_a(): assert True", True),
    ("def test_a(): assert False", False),
    ("", False),                                                      # no tests at all
    ("import pytest\n@pytest.mark.skip\ndef test_a(): pass", False),  # everything skipped
    ("import os; os._exit(0)", False),                                # quits early claiming success
])
def test_results_are_real(work, code, passed):
    (work / "tests" / "test_x.py").write_text(code)
    results = run_tests(work)
    assert results["passed"] is passed, results


def test_no_sandbox_stops_before_any_agent(tmp_path, monkeypatch):
    from threewalls.pipeline import Run, Stop
    from threewalls.workspace import git
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "--allow-empty", "-m", "start")
    monkeypatch.setattr(sandbox, "SANDBOX", "/nonexistent")
    called = []
    with pytest.raises(Stop, match="Linux and Windows aren't supported"):
        Run.start(repo, "add", agent=lambda *a: called.append(a))
    assert not called and not (repo / ".pipeline").exists()
