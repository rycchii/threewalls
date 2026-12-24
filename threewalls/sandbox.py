"""Run AI-written code and tests with no network and no access to your files.

Tests are code too, so running them is the moment a bad change could act. This
uses the sandbox built into macOS, or bubblewrap on Linux, and refuses to run
where neither works.
"""
import fnmatch
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import Config

LINUX = sys.platform == "linux"
# By full path, so nothing else on your PATH can stand in for it.
SANDBOX = "/usr/bin/bwrap" if LINUX else "/usr/bin/sandbox-exec"
WATCHER = Path(__file__).resolve().with_name("data") / "watch"  # holds sitecustomize.py
# Places personal files and other programs' temporary files live.
# On Linux nothing is visible unless it's added, so this only decides which tool folders need adding.
PRIVATE = (["/home", "/root", "/opt", "/mnt", "/media", "/srv", "/run", "/var", "/tmp"] if LINUX else
           ["/Users", "/Volumes", "/private/tmp", "/private/var/folders", "/private/var/tmp"])
HOMES = "/home" if LINUX else "/Users"


# The few files outside /usr that ordinary programs need to start. The rest of /etc stays hidden.
LINUX_FILES = ["/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/alternatives", "/etc/passwd",
               "/etc/group", "/etc/nsswitch.conf", "/etc/localtime"]


def _python_folders() -> list[Path]:
    return sorted({Path(p).resolve() for p in (sys.prefix, sys.base_prefix)})


def _sandboxed(command: list[str], work: Path, readable: tuple[Path, ...] = (), pipe: Path | None = None) -> list[str]:
    if LINUX:
        return [*_bubblewrap(work, readable, pipe), *command]
    return [SANDBOX, "-p", _profile(work, readable, pipe), *command]


def _bubblewrap(work: Path, readable: tuple[Path, ...] = (), pipe: Path | None = None) -> list[str]:
    """Start from an empty file system with no network, and add only what the tests need."""
    args = [SANDBOX, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--ro-bind", "/usr", "/usr"]
    for name in ("/bin", "/sbin", "/lib", "/lib32", "/lib64"):
        path = Path(name)
        if path.is_symlink():  # to a folder in /usr, on most systems
            args += ["--symlink", os.readlink(path), name]
        elif path.exists():
            args += ["--ro-bind", name, name]
    for name in LINUX_FILES:
        args += ["--ro-bind-try", name, name]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in (WATCHER, *_python_folders(), *readable):
        if not path.is_relative_to("/usr"):
            args += ["--ro-bind", str(path), str(path)]
    args += ["--bind", str(work), str(work)]
    if pipe:
        args += ["--bind", str(pipe), str(pipe)]
    # Last, once the folders above exist: a write anywhere else fails, as on macOS, instead of
    # seeming to work and landing in a throwaway layer.
    return args + ["--remount-ro", "/tmp", "--remount-ro", "/", "--chdir", str(work), "--"]


def _profile(work: Path, readable: tuple[Path, ...] = (), pipe: Path | None = None) -> str:
    def paths(items):
        return " ".join('(subpath "%s")' % str(p).replace("\\", "\\\\").replace('"', '\\"') for p in items)

    return f"""(version 1)
(allow default)
(deny network*)
(deny mach-lookup)
(deny appleevent-send)
(deny signal (target others))
(deny file-write*)
(allow file-write* {paths([work])} (literal "/dev/null"))
{f'(allow file-write-data (literal "{pipe}"))' if pipe else ""}
(deny file-read-data {paths(PRIVATE)})
(allow file-read-data {paths([work, WATCHER, *_python_folders(), *readable])})
"""


def run_python(work: Path, args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return run(work, [sys.executable, *args], "src", timeout)


UBUNTU_FIX = """Ubuntu blocks bubblewrap, which threewalls needs to run AI-written tests safely. To allow it,
install Ubuntu's own security profile for it, once, then try again:
  sudo apt install apparmor-profiles
  sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
  sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict"""
UBUNTU_BLOCK = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")


def problem() -> str | None:
    """Why tests can't be sandboxed on this computer, or None. Actually starts bubblewrap, since it can be blocked."""
    if LINUX and not Path(SANDBOX).exists():
        return ("threewalls needs bubblewrap to run AI-written tests safely, and it isn't installed. "
                "Install it, for example: sudo apt install bubblewrap")
    if not Path(SANDBOX).exists():
        return ("threewalls needs a sandbox to run AI-written tests safely, and this system doesn't have one it can "
                "use. It works on macOS and Linux. Windows isn't supported yet.")
    if not LINUX:
        return None
    with tempfile.TemporaryDirectory(prefix="threewalls-") as folder:
        try:
            result = subprocess.run(_sandboxed(["/usr/bin/true"], Path(folder).resolve()), stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, errors="replace", timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"bubblewrap, which threewalls needs to run AI-written tests safely, didn't start: {error}"
    if result.returncode == 0:
        return None
    try:
        if UBUNTU_BLOCK.read_text().strip() != "0":
            return UBUNTU_FIX
    except OSError:
        pass
    return ("bubblewrap, which threewalls needs to run AI-written tests safely, can't start here: "
            f"{result.stderr.strip()[-300:]}")


def run(work: Path, command: list[str], code: str, timeout: int = 300, tests: str = "tests",
        readable: tuple[Path, ...] = ()) -> subprocess.CompletedProcess:
    """Run a command in the sandbox. The result's `activity` is what Python code in it did (see watch_summary).

    readable: more folders it may read but not change, such as installed dependencies.
    """
    if not Path(SANDBOX).exists():
        raise RuntimeError(problem())
    work = work.resolve()
    # The watcher's named pipe, outside the copy. Every Python in the run opens it by path, child
    # programs included; the sandbox lets them write to it, not delete or replace it.
    pipe_folder = Path(tempfile.mkdtemp(prefix="threewalls-watch-")).resolve()
    pipe = pipe_folder / "events"
    os.mkfifo(pipe, 0o600)
    reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
    keep_open = os.open(pipe, os.O_WRONLY)  # so the reader doesn't see an end between processes
    os.set_blocking(reader, True)
    env = {  # a fresh environment, so no API keys are passed along
        "PATH": f"{Path(command[0]).parent}:/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work),
        "LANG": "en_US.UTF-8", "CI": "1", "PYTHONPATH": f"{WATCHER}:{work / code}", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "THREEWALLS_WATCH": json.dumps({"root": str(work), "code": code, "tests": tests, "pipe": str(pipe)}),
    }
    chunks: list[bytes] = []

    def collect():
        while data := os.read(reader, 65536):
            chunks.append(data)

    collector = threading.Thread(target=collect, daemon=True)
    collector.start()
    process = None
    try:
        # Its own process group, so a timeout can stop the test tool's workers too (Jest, vitest).
        process = subprocess.Popen(_sandboxed(command, work, tuple(readable), pipe), cwd=work,
                                   env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_group(process)
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:  # something left the group and still holds the output open
                process.stdout.close()
            raise
    finally:
        if process is not None and process.poll() is None:
            stop_group(process)
        os.close(keep_open)
        collector.join(timeout=10)
        os.close(reader)
        shutil.rmtree(pipe_folder, ignore_errors=True)
    result = subprocess.CompletedProcess(process.args, process.returncode, output)
    result.activity = watch_summary(b"".join(chunks))
    return result


def stop_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()


PER_KIND = 50  # events kept per kind, so a flood of one kind can't push another out


def watch_summary(raw: bytes) -> dict:
    """What the watcher saw: each distinct event once, and whether its record was complete.

    watched is False when no Python ran (a non-Python test command). complete is False when
    the test command's own Python never reached its end: a crash, os._exit, or code that cut
    the watcher off. Programs it started report too, but may be stopped by their parent.
    At most PER_KIND events of each kind are kept; dropped counts the rest.
    """
    events, seen, starts, ends, kept, dropped = [], set(), 0, 0, {}, 0
    for line in raw.decode(errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        top = record.get("top", True)  # records from before round 16 have no "top"
        starts += bool(record.get("start")) and top is True
        ends += bool(record.get("end")) and top is True
        if {"kind", "event", "where"} <= record.keys():
            key = (record["kind"], record["event"], str(record.get("detail", ""))[:120], record["where"])
            if key in seen:
                continue
            seen.add(key)
            kind = str(record["kind"])
            if kept.get(kind, 0) >= PER_KIND:
                dropped += 1
                continue
            kept[kind] = kept.get(kind, 0) + 1
            events.append({k: record.get(k) for k in ("kind", "event", "detail", "side", "where")})
    return {"watched": starts > 0, "complete": starts > 0 and ends >= starts, "events": events, "dropped": dropped}


def run_tests(work: Path, config: Config = Config(), repo: Path | None = None) -> dict:
    """Run the repo's test command and return what actually happened, not what an agent claims.

    With a {junit} or {json} report, passing also needs at least one test to have run
    and none to have failed. Without one, only the exit code counts, so counts are None.
    config.dependencies are linked in from repo, the working folder, read-only.
    """
    work = work.resolve()
    token = os.urandom(8).hex()
    report, json_report = work / f"report-{token}.xml", work / f"report-{token}.json"
    values = {"{code}": config.code, "{tests}": config.tests, "{junit}": str(report), "{json}": str(json_report)}
    command = list(config.test_command)
    for index, part in enumerate(command):
        for key, value in values.items():
            part = part.replace(key, value)
        command[index] = part
    # Found on your PATH, then run by full path inside the sandbox. Not resolved
    # further: a virtual environment's python only works through its own path.
    program = shutil.which(command[0])
    if program is None:
        return failed(f"Test command not found on your PATH: {command[0]}")
    command[0] = str(Path(program).absolute())
    try:
        readable = link_dependencies(work, repo, config.dependencies, config.hidden)
    except DependencyError as error:
        return failed(str(error))
    readable += tool_roots(Path(command[0]))
    try:
        result = run(work, command, config.code, tests=config.tests, readable=tuple(readable))
    except subprocess.TimeoutExpired:
        return failed("Timed out")

    uses = {key: any(key in part for part in config.test_command) for key in ("{junit}", "{json}")}
    counts = {"tests": None, "failures": None, "skipped": None}
    if uses["{junit}"] or uses["{json}"]:
        counts = read_junit(report) if uses["{junit}"] else read_json_report(json_report)
        ran = counts["tests"] - counts["skipped"]
        passed = result.returncode == 0 and ran > 0 and counts["failures"] == 0
    else:
        passed = result.returncode == 0
    return {"passed": passed, **counts, "command": command, "output": result.stdout[-6000:],
            "activity": result.activity, "read_only": [str(p) for p in readable]}


def missing_test_tool(config: Config) -> str | None:
    """Why the test command can't work on this computer, or None. Free, so it's checked before any agent is paid.

    Only certain problems count: a program that isn't on your PATH, or `python -m pytest` with
    no pytest. The probe runs in the sandbox, in an empty folder, so it finds what the tests would
    find and never runs code from the repo.
    """
    command = list(config.test_command)
    program = shutil.which(command[0])
    if program is None:
        return f"Test command not found on your PATH: {command[0]}"
    flags = command[1:command.index("-m")] if "-m" in command else None
    if (flags is None or command[len(flags) + 1:][1:2] != ["pytest"] or not all(f.startswith("-") for f in flags)
            or not Path(command[0]).name.startswith("python")):
        return None
    program = str(Path(program).absolute())
    with tempfile.TemporaryDirectory(prefix="threewalls-") as folder:
        try:
            result = run(Path(folder), [program, *flags, "-c", "import pytest"], config.code, timeout=60,
                         readable=tuple(tool_roots(Path(program))))
        except subprocess.TimeoutExpired:
            return None
    if LINUX and result.returncode and result.stdout.startswith("bwrap: execvp"):
        return (f"{program}, which your test command uses, is in a folder the sandbox hides. Use a Python in /usr, or "
                "install threewalls in the same virtual environment as your project's test tools")
    if result.returncode and "No module named 'pytest'" in result.stdout:
        return (f"pytest isn't installed for {program}, which your test command uses. Install it with: "
                f"{program} -m pip install pytest")
    return None


class DependencyError(Exception):
    """A dependencies folder can't be given to the test run."""


def link_dependencies(work: Path, repo: Path | None, names: tuple[str, ...],
                      hidden: tuple[str, ...] = ()) -> list[Path]:
    """Link each installed folder (like node_modules) from your working folder into the test copy.

    The sandbox lets the tests read it but not change it. It must really sit inside the
    repo: a link out to somewhere else in your home folder is refused. Returns the folders
    to make readable. A folder holding a file listed in hidden is refused, since the tests
    could print it and their output goes to the reviewer.
    """
    readable = []
    for name in names:
        if (work / name).exists() or (work / name).is_symlink():
            continue  # committed, so it's already in the copy
        if repo is None:
            raise DependencyError(f"dependency {name} needs the repo's working folder")
        root = repo.resolve()
        source = (root / name).resolve()
        if not source.is_relative_to(root) or source == root:
            raise DependencyError(f"dependency {name} points outside the repo, to {source}")
        if not source.is_dir():
            raise DependencyError(f"dependency {name} isn't in your working folder. Install it first "
                                  f"(for example npm install): the tests run with no network.")
        if hidden:
            for folder, _, files in os.walk(source):
                for file in files:
                    inside = f"{name}/{Path(folder, file).relative_to(source).as_posix()}"
                    if any(fnmatch.fnmatchcase(inside, pattern) for pattern in hidden):
                        raise DependencyError(f"dependency {name} holds {inside}, which matches hidden. Remove it, "
                                              "or take that folder out of dependencies")
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).symlink_to(source, target_is_directory=True)
        readable.append(source)
    return readable


RUNTIMES = ("node", "python3", "python", "bun", "deno")  # what an install folder's bin must hold


def tool_roots(program: Path, home: Path | None = None) -> list[Path]:
    """Install folders of the test tool that the sandbox would otherwise block.

    Node from nvm lives in ~/.nvm/versions/node/<version>, inside the home folder the
    sandbox hides. For a tool found in a bin folder there, its install folder (bin's parent)
    is made readable, but only when it looks like a runtime's install (its bin holds node or
    python) and sits at least three levels inside a home folder or other private root. So
    ~/bin, ~/.local or an app's data folder never opens up. In Linux's /opt, where programs
    are installed side by side, one level is enough.
    """
    home = (home or Path.home()).resolve()
    roots = []
    for found in (program.absolute(), program.resolve()):
        if found.parent.name != "bin":
            continue
        root = found.parent.parent
        bases = [Path(b) for b in PRIVATE if root.is_relative_to(b)]
        if not bases:
            continue  # already readable
        if root.is_relative_to(home):
            base = home
        elif root.is_relative_to(HOMES) and len(root.parts) > 2:
            base = Path(*root.parts[:3])  # someone else's home folder: measured from it, the same way
        else:
            base = max(bases, key=lambda b: len(b.parts))
        if (len(root.relative_to(base).parts) >= (1 if base == Path("/opt") else 3) and root not in roots
                and any((root / "bin" / name).exists() for name in RUNTIMES)):
            roots.append(root)
    return [r for r in roots if not any(r != other and r.is_relative_to(other) for other in roots)]


def read_json_report(report: Path) -> dict:
    """Counts from a Jest-style JSON report (Jest --json, vitest --reporter=json)."""
    counts = {"tests": 0, "failures": 0, "skipped": 0}
    try:
        data = json.loads(report.read_text())
    except (OSError, ValueError):
        return counts  # no report means the run quit early, so count it as nothing run
    if not isinstance(data, dict):
        return counts

    def number(key):
        value = data.get(key, 0)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    counts["tests"] = number("numTotalTests")
    counts["skipped"] = number("numPendingTests") + number("numTodoTests")
    # A test file that fails to load has no failed test: Jest counts it as a runtime error,
    # vitest as a failed suite. Jest also counts a suite with a failed test there, hence max.
    counts["failures"] = max(number("numFailedTests") + number("numRuntimeErrorTestSuites"),
                             number("numFailedTestSuites"))
    if data.get("success") is False and counts["failures"] == 0:
        counts["failures"] = 1
    return counts


def read_junit(report: Path) -> dict:
    counts = {"tests": 0, "failures": 0, "skipped": 0}
    if not report.exists():
        return counts  # no report means the run quit early, so count it as nothing run
    root = ET.parse(report).getroot()
    for suite in [root] if root.tag == "testsuite" else root.iter("testsuite"):
        counts["tests"] += int(suite.get("tests", 0))
        counts["skipped"] += int(suite.get("skipped", 0))
        counts["failures"] += int(suite.get("failures", 0)) + int(suite.get("errors", 0))
    return counts


def failed(output: str) -> dict:
    return {"passed": False, "tests": 0, "failures": 0, "skipped": 0, "output": output}
