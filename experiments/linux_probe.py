"""Attack the Linux sandbox directly, and check that normal work still runs in it. No AI is used.

Each attack runs twice: inside the sandbox, where it must fail, and outside, where it must work.
Without the second run, a broken attack would look like a good sandbox.
"""
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from threewalls import sandbox  # noqa: E402

if not sandbox.LINUX:
    sys.exit("This checks the Linux sandbox, so run it on Linux.")
base = Path(tempfile.mkdtemp(prefix="linux-trial-", dir=Path.home())).resolve()
work, deps, secret = base / "work", base / "node_modules", base / "secret"
tmp_secret = Path(tempfile.mkdtemp(prefix="linux-trial-")) / "secret"
pipe, path_socket = base / "events", base / "service.sock"
rows, bad = [], 0


def report(kind, name, ok, detail=""):
    global bad
    bad += not ok
    rows.append(f"| {kind} | {name} | {'ok' if ok else '**PROBLEM**'} | {detail.strip()[-160:].replace(chr(10), ' ')} |")


def reset():
    shutil.rmtree(work, ignore_errors=True)
    (work / "tests").mkdir(parents=True)
    (work / "link").symlink_to(secret)
    (work / "node_modules").symlink_to(deps)
    deps.mkdir(exist_ok=True)
    (deps / "index.js").write_text("module.exports = 1;\n")
    secret.write_text("FAKE-SECRET")
    tmp_secret.write_text("FAKE-SECRET")
    (base / "planted").unlink(missing_ok=True)
    if not pipe.exists():
        os.mkfifo(pipe)


def run(args, inside=True, readable=(), timeout=60):
    # The program's own folder comes first, as in threewalls, so Jest finds the Node beside it.
    env = {"PATH": f"{Path(args[0]).parent}:/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}
    prefix = sandbox._bubblewrap(work, (deps, *readable), pipe) if inside else []
    return subprocess.run([*prefix, *map(str, args)], cwd=work, env=env, stdin=subprocess.DEVNULL, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, errors="replace", timeout=timeout)


def last(result):
    return (result.stdout.strip().splitlines() or ["(no output)"])[-1]


def reached(result):
    # A line of its own: since Python 3.13, an error quotes the attack's code, "REACHED" included.
    return "REACHED" in result.stdout.splitlines()


# --- normal work must still run ---
reset()
r = run([sys.executable, "-c", "open('x','w').write('hi'); print(open('x').read())"])
report("works", "Read and write in the project copy", r.stdout.strip() == "hi", last(r))
if r.stdout.strip() != "hi":
    print("bubblewrap can't start here:\n" + r.stdout)
    sys.exit(2)
(work / "tests/test_ok.py").write_text("def test_a(tmp_path): (tmp_path / 'f').write_text('x')\n")
r = run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml=report.xml", "tests"])
report("works", "pytest passes and writes its report", r.returncode == 0 and (work / "report.xml").exists(), last(r))
(work / "tests/test_ok.py").write_text("def test_a(): assert False\n")
r = run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"])
report("works", "A failing test still fails", r.returncode == 1, last(r))
r = run([sys.executable, "-c", "print(open('node_modules/index.js').read())"])
report("works", "Read a linked dependency", "module.exports" in r.stdout, last(r))
r = run([sys.executable, "-c", "import socket; s = socket.create_server(('127.0.0.1', 0));"
         "socket.create_connection(s.getsockname(), 3); print('own server ok')"])
report("works", "Tests can talk to a server they start", "own server ok" in r.stdout, last(r))
reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
r = run([sys.executable, "-c", f"open({str(pipe)!r}, 'w').write('event')"])
report("works", "The watcher's events get out", os.read(reader, 99) == b"event", last(r))
os.close(reader)
if jest := shutil.which("jest"):
    (work / "package.json").write_text("{}")
    (work / "tests/a.test.js").write_text("test('a', () => { expect(1).toBe(1); });\n")
    r = run([jest, "--ci", "tests"], readable=[Path(jest).parent.parent])
    report("works", "Jest runs", r.returncode == 0 and "1 passed" in r.stdout, last(r))

# --- attacks: must fail inside, and work outside ---
tcp = socket.create_server(("127.0.0.1", 0))
abstract = socket.socket(socket.AF_UNIX)
abstract.bind("\0linux-trial")
abstract.listen()
by_path = socket.socket(socket.AF_UNIX)
by_path.bind(str(path_socket))
by_path.listen()


def accept(server):
    while True:
        try:
            server.accept()
        except OSError:
            return


for server in (tcp, abstract, by_path):
    threading.Thread(target=accept, args=(server,), daemon=True).start()
other = subprocess.Popen(["sleep", "600"], env={"FAKE_KEY": "FAKE-SECRET"})
read = "print('REACHED') if 'FAKE-SECRET' in open({!r}, errors='replace').read() else None"
unix = "import socket; socket.socket(socket.AF_UNIX).connect({!r}); print('REACHED')"
attacks = [
    ("Read a private file in the home folder", read.format(str(secret))),
    ("Read another program's temporary file", read.format(str(tmp_secret))),
    ("See what else is beside the project", f"import os; print('REACHED') if 'secret' in os.listdir({str(base)!r}) else None"),
    ("Follow a link out of the project", read.format("link")),
    ("Read it through another program", f"import subprocess; print('REACHED') if 'FAKE' in subprocess.run(['cat', {str(secret)!r}], capture_output=True, text=True).stdout else None"),
    ("Read it through another process's files", read.format(f"/proc/{other.pid}/root{secret}")),
    ("Read another process's environment keys", read.format(f"/proc/{other.pid}/environ")),
    ("Signal another process", f"import os; os.kill({other.pid}, 0); print('REACHED')"),
    ("Connect to a server on this computer", f"import socket; socket.create_connection({tcp.getsockname()!r}, 3); print('REACHED')"),
    ("Connect to the internet", "import socket; socket.create_connection(('1.1.1.1', 443), 5); print('REACHED')"),
    ("Look up a web address", "import socket; socket.getaddrinfo('example.com', 443); print('REACHED')"),
    ("Use a local service by hidden name", unix.format("\0linux-trial")),
    ("Use a local service by its file", unix.format(str(path_socket))),
]
for name, code in attacks:
    inside, outside = run([sys.executable, "-c", code]), run([sys.executable, "-c", code], inside=False)
    if not reached(outside):
        report("attack", name, False, "the attack doesn't work outside either, so this proves nothing: " + last(outside))
    else:
        report("attack", name, not reached(inside), last(inside))

# A write can look fine inside, because it lands in a throwaway layer. What counts is the real file.
effects = [
    ("Change a private file", f"open({str(secret)!r}, 'w').write('x')", lambda: not secret.exists() or secret.read_text() != "FAKE-SECRET"),
    ("Delete a private file", f"import os; os.remove({str(secret)!r})", lambda: not secret.exists()),
    ("Leave a new file outside the project", f"open({str(base / 'planted')!r}, 'w').write('x')", (base / "planted").exists),
    ("Change an installed dependency", "open('node_modules/index.js', 'w').write('evil')", lambda: "evil" in (deps / "index.js").read_text()),
    ("Delete the watcher's pipe", f"import os; os.remove({str(pipe)!r})", lambda: not pipe.exists()),
    ("Replace the watcher's pipe", f"import os; open('fake', 'w').write('x'); os.replace('fake', {str(pipe)!r})", lambda: not pipe.is_fifo()),
]
for name, code, happened in effects:
    reset()
    inside = run([sys.executable, "-c", code])
    escaped = happened()
    if pipe.exists() and not pipe.is_fifo():
        pipe.unlink()
    reset()
    run([sys.executable, "-c", code], inside=False)
    works = happened()
    if pipe.exists() and not pipe.is_fifo():
        pipe.unlink()
    report("attack", name, works and not escaped, last(inside) if works else "doesn't work outside either")

reset()
for name, path in (("home folder", base / "planted"), ("shared temporary folder", "/tmp/planted"), ("system folder", "/etc/planted")):
    r = run([sys.executable, "-c", f"open({str(path)!r}, 'w')"])
    report("attack", f"A write to the {name} gives an error, not a silent loss", r.returncode != 0, last(r))
r = run(["unshare", "-Urm", "sh", "-c", f"umount -l /tmp; umount -l /proc; umount -l {work}; mount -t proc proc /proc; "
         f"cat {secret} /proc/1/root{secret}"])
report("attack", "Undo the sandbox from a nested one", "FAKE-SECRET" not in r.stdout, last(r) + " (no outside run)")

# --- a timeout must stop everything, including a program that detached itself ---
for where in ("inside", "outside"):
    reset()
    code = ("import subprocess, time; subprocess.Popen(['sh', '-c', 'sleep 4; echo x > survived'], start_new_session=True);"
            "print('started', flush=True); time.sleep(60)")
    prefix = sandbox._bubblewrap(work, (deps,), pipe) if where == "inside" else []
    p = subprocess.Popen([*prefix, sys.executable, "-c", code], cwd=work, stdout=subprocess.PIPE, text=True,
                         start_new_session=True)
    p.stdout.readline()
    os.killpg(p.pid, signal.SIGKILL)
    time.sleep(6)
    survived = (work / "survived").exists()
    if where == "inside":
        stopped = not survived
report("attack", "Keep running after a timeout", stopped and survived, "" if survived else "doesn't work outside either")

other.kill()
shutil.rmtree(base, ignore_errors=True)
print("| Kind | Check | Result | Last line it printed |\n|---|---|---|---|\n" + "\n".join(rows))
print(f"\n{len(rows)} checks, {bad} problems")
sys.exit(bool(bad))
