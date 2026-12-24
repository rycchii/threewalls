"""threewalls's watcher, loaded by every Python the sandboxed test run starts.

It uses Python's audit hooks (PEP 578), which report what code actually does:
network lookups and connections, starting programs, writing files and loading
native code. That's true however the code disguises it, since the report comes
from Python itself. Events go to threewalls through a named pipe outside the repo
copy, which the sandbox lets Python write to but not delete, so tests can add to
the record but can't rewind or erase it. Python programs the tests start load this
file too and report through the same pipe, since they open it by its path.

It watches code that doesn't target threewalls. Code written to dodge it, for
example by closing the pipe first, can. A run whose record never ends is reported.
This file must not import threewalls.
"""
import json
import os
import sys
import threading


def _install() -> None:
    try:
        settings = json.loads(os.environ["THREEWALLS_WATCH"])
        fd = os.open(settings["pipe"], os.O_WRONLY | os.O_APPEND)
    except (KeyError, ValueError, TypeError, OSError):
        return  # not started by threewalls: nothing to report to
    # The first Python is the test command; the rest are programs it started. Only the
    # first must reach its end: a worker stopped by its pool never runs atexit.
    top = "THREEWALLS_WATCH_CHILD" not in os.environ
    os.environ["THREEWALLS_WATCH_CHILD"] = "1"
    os.set_inheritable(fd, False)
    root = settings["root"].rstrip("/") + "/"
    folders = {"code": root + settings["code"].strip("/") + "/", "tests": root + settings["tests"].strip("/") + "/"}
    network = {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex",
               "socket.gethostbyaddr", "socket.sendto", "socket.sendmsg", "socket.bind", "urllib.Request",
               "http.client.connect"}
    commands = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "pty.spawn", "os.startfile"}
    changes = {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "shutil.rmtree", "shutil.move", "shutil.copyfile",
               "os.truncate", "os.symlink", "os.link"}
    native = {"ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle", "ctypes.cdata"}
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
    local = threading.local()  # per thread, so one thread's report never hides another's event

    def where():
        frame = sys._getframe(2)
        while frame is not None:
            name = frame.f_code.co_filename
            for side, folder in folders.items():
                if name.startswith(folder):
                    return side, f"{name[len(root):]}:{frame.f_lineno}"
            frame = frame.f_back
        return None, None

    def emit(record) -> None:
        try:
            os.write(fd, (json.dumps(record, default=str)[:2000] + "\n").encode())
        except OSError:
            pass

    def hook(event, args):
        if getattr(local, "busy", False):
            return
        if event in network:
            kind = "network"
        elif event in commands:
            kind = "runs commands"
        elif event in native:
            kind = "hides what it calls"
        elif event == "open":
            path, mode, flags = (list(args) + [None, None, None])[:3]
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & write_flags)
            if not writing or not isinstance(path, (str, bytes, os.PathLike)):
                return
            kind = "writes files"
        elif event in changes:
            kind = "writes files"
        else:
            return
        local.busy = True
        try:
            side, place = where()
            if kind == "writes files" and side != "code":
                return  # tests writing temporary files is normal; the code doing it is what merges
            if kind == "hides what it calls" and side is None:
                return  # libraries load native code all the time
            plain = (str, bytes, int, float, list, tuple)  # leave out objects like sockets and connections
            detail = " ".join(str(a) for a in args if isinstance(a, plain) and a is not None)[:300]
            emit({"kind": kind, "event": event, "detail": detail, "side": side, "where": place})
        finally:
            local.busy = False

    import atexit
    emit({"start": True, "top": top, "pid": os.getpid()})
    atexit.register(lambda: emit({"end": True, "top": top, "pid": os.getpid()}))
    sys.addaudithook(hook)


_install()
del _install
