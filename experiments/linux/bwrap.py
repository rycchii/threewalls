"""The bubblewrap command that stands in for the macOS sandbox. A trial: threewalls doesn't use it yet."""
from pathlib import Path

SYSTEM = ["/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/alternatives", "/etc/passwd",
          "/etc/group", "/etc/nsswitch.conf", "/etc/localtime"]


def command(work, readable=(), pipe=None) -> list[str]:
    """Start from an empty file system and add only what the tests need, so nothing private is there to find."""
    args = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--ro-bind", "/usr", "/usr"]
    for name in ("/bin", "/sbin", "/lib", "/lib32", "/lib64"):
        path = Path(name)
        if path.is_symlink():
            args += ["--symlink", str(path.readlink()), name]
        elif path.exists():
            args += ["--ro-bind", name, name]
    for name in SYSTEM:
        args += ["--ro-bind-try", name, name]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in readable:
        if not Path(path).is_relative_to("/usr"):
            args += ["--ro-bind", str(path), str(path)]
    args += ["--bind", str(work), str(work)]
    if pipe:
        args += ["--bind", str(pipe), str(pipe)]
    # Last, so the folders above exist: a write anywhere else now fails, as on macOS, instead of
    # seeming to work and landing in a throwaway layer.
    args += ["--remount-ro", "/tmp", "--remount-ro", "/"]
    return args + ["--chdir", str(work), "--"]
