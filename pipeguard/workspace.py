"""Throwaway copies of the repo for agents to work in.

Agents never touch the real repo. Each gets a copy of the committed files only,
so an uncommitted .env is never there to leak. Afterwards we compare the copy
with the original and accept changes only from the folder that role owns.
"""
import fnmatch
import io
import shutil
import subprocess
import tarfile
from pathlib import Path

from .handoff import fingerprint

HIDDEN = (".pipeline", ".claude")  # never copied from the repo


class PolicyViolation(Exception):
    """An agent changed something its role does not own."""


def git(repo: Path, *args: str, binary: bool = False):
    # Repo hooks are disabled so that a step here never runs unexpected code.
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout if binary else result.stdout.decode(errors="replace").strip()


def is_hidden(name: str, hidden: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in hidden)


def export(repo: Path, commit: str, destination: Path, hidden: tuple[str, ...] = ()) -> None:
    """Copy the files of one commit, without Git history or hidden files, into destination."""
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", "--format=tar", commit, binary=True))) as tar:
        tar.extractall(destination, filter="data")
    for name in HIDDEN:
        shutil.rmtree(destination / name, ignore_errors=True)
    for path in list(destination.rglob("*")):
        if (path.is_file() or path.is_symlink()) and is_hidden(path.relative_to(destination).as_posix(), hidden):
            path.unlink()


def snapshot(root: Path) -> dict[str, str]:
    """Map every file to its fingerprint. Symlinks are marked, not followed."""
    files = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            files[name] = f"symlink:{path.readlink()}"
        elif path.is_file():
            files[name] = fingerprint(path.read_bytes())
    return files


def accepted_changes(root: Path, before: dict[str, str], write_dir: str | None,
                     hidden: tuple[str, ...] = ()) -> list[str]:
    """List what changed, or raise if any of it is outside write_dir."""
    after = snapshot(root)
    changed = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    for name in changed:
        if is_hidden(name, hidden):
            raise PolicyViolation(f"touched a hidden file: {name}")
        if write_dir is None or not name.startswith(f"{write_dir}/"):
            raise PolicyViolation(f"changed a file outside its area: {name}")
        if after.get(name, "").startswith("symlink:"):
            raise PolicyViolation(f"created a symlink: {name}")
    return changed


def apply_changes(source: Path, destination: Path, names: list[str]) -> None:
    for name in names:
        target = destination / name
        if not target.parent.resolve().is_relative_to(destination.resolve()) or target.is_symlink():
            raise PolicyViolation(f"would write through a symlink: {name}")
        if (source / name).exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, target)
        else:
            target.unlink()
