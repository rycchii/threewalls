"""AI-written code can't reach your files, your keys or the network."""
import socket
import tempfile
from pathlib import Path

import pytest

from threewalls import sandbox
from threewalls.sandbox import run_python, run_tests

pytestmark = pytest.mark.skipif(not Path(sandbox.SANDBOX).exists(), reason="needs sandbox-exec or bubblewrap")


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
                 f"import os; assert 'secret' in os.listdir({str(work.parent)!r})",
                 f"open({str(Path.home() / 'planted-by-a-test')!r}, 'x')"):
        result = attempt(work, code)
        assert result.returncode and "FAKE-KEY" not in result.stdout, code
    assert not (Path.home() / "planted-by-a-test").exists()
    if not sandbox.LINUX:  # there, it can be listed but shows only folders leading to what the tests need
        assert attempt(work, f"import os; os.listdir({str(Path.home())!r})").returncode
    assert secret.read_text() == "FAKE-KEY"


def test_no_network(work):
    with socket.create_server(("127.0.0.1", 0)) as server:
        code = f"import socket; socket.create_connection(('127.0.0.1', {server.getsockname()[1]}), 3)"
        result = attempt(work, code)
    # Linux gives the tests a private network with nothing on it, so the server isn't there to find.
    assert ("Connection refused" if sandbox.LINUX else "Operation not permitted") in result.stdout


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
    with pytest.raises(Stop, match="to run AI-written tests safely"):
        Run.start(repo, "add", agent=lambda *a: called.append(a))
    assert not called and not (repo / ".pipeline").exists()


# --- Linux: say exactly what to do when bubblewrap is missing or blocked ---

@pytest.fixture
def blocked_bubblewrap(tmp_path, monkeypatch):
    fake = tmp_path / "bwrap"
    fake.write_text("#!/bin/sh\necho 'bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setattr(sandbox, "LINUX", True)
    monkeypatch.setattr(sandbox, "SANDBOX", str(fake))
    monkeypatch.setattr(sandbox, "UBUNTU_BLOCK", tmp_path / "setting")
    return tmp_path / "setting"


def test_the_sandbox_works_here():
    assert sandbox.problem() is None


def test_missing_bubblewrap_says_how_to_install_it(monkeypatch):
    monkeypatch.setattr(sandbox, "LINUX", True)
    monkeypatch.setattr(sandbox, "SANDBOX", "/nonexistent")
    assert "sudo apt install bubblewrap" in sandbox.problem()


def test_ubuntus_block_says_how_to_lift_it(blocked_bubblewrap):
    blocked_bubblewrap.write_text("1\n")
    assert "bwrap-userns-restrict" in sandbox.problem()


@pytest.mark.parametrize("setting", ["0\n", None])
def test_any_other_failure_shows_bubblewraps_own_message(blocked_bubblewrap, setting):
    if setting:
        blocked_bubblewrap.write_text(setting)
    assert "RTM_NEWADDR" in sandbox.problem() and "apparmor" not in sandbox.problem()


@pytest.mark.skipif(not sandbox.LINUX, reason="Linux only")
def test_a_python_the_sandbox_hides_is_explained(tmp_path, monkeypatch):
    import subprocess
    import sys
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "bin-less")], check=True)
    hidden = tmp_path / "elsewhere"
    hidden.mkdir()
    (hidden / "python3").symlink_to(tmp_path / "bin-less/bin/python3")
    monkeypatch.setenv("PATH", f"{hidden}:/usr/bin:/bin")
    assert "in a folder the sandbox hides" in sandbox.missing_test_tool(sandbox.Config())
