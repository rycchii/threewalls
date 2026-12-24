"""The lock on each agent's hands.

Claude Code runs this file before every tool call an agent makes. It allows the
call only if the path is inside the agent's workspace and, for writes, inside
the one folder that role owns. Anything unexpected is denied.

It runs as a standalone script, so it must not import the rest of the package.
"""
import json
import os
import sys
from pathlib import Path

READ_TOOLS = {"Read", "Glob", "Grep"}
WRITE_TOOLS = {"Write", "Edit"}
OUTPUT_TOOL = "StructuredOutput"  # how an agent returns its JSON answer


def decide(tool: str, args: dict, root: Path, write_dir: str | None) -> tuple[bool, str]:
    """Return (allowed, reason)."""
    root = root.resolve()
    if tool == OUTPUT_TOOL:
        return True, "returning an answer"

    if tool in READ_TOOLS:
        if tool == "Read" and not args.get("file_path"):
            return False, "Read without a file path"
        target = args.get("file_path") if tool == "Read" else args.get("path") or "."
        # Glob patterns can also point somewhere: "/etc/*" or "../../*".
        patterns = [args.get("pattern", "")] if tool == "Glob" else [args.get("glob") or ""]
        for pattern in patterns:
            if pattern.startswith(("/", "~")) or ".." in pattern:
                return False, f"search pattern leaves the workspace: {pattern}"
        if not _inside(root, target, root):
            return False, f"read outside the workspace: {target}"
        return True, "read inside the workspace"

    if tool in WRITE_TOOLS:
        target = args.get("file_path")
        if not target:
            return False, f"{tool} without a file path"
        if write_dir is None:
            return False, "this role is read-only"
        if not _inside(root, target, root / write_dir):
            return False, f"this role may only write in {write_dir}/: {target}"
        return True, f"write inside {write_dir}/"

    return False, f"tool not allowed: {tool}"


def read_record(tool: str, args: dict, root: Path) -> dict:
    """What an allowed read looked at, with paths relative to the workspace."""
    target = args.get("file_path") if tool == "Read" else args.get("path") or "."
    try:
        target = (root.resolve() / target).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        pass
    record = {"tool": tool, "path": target}
    if tool != "Read":
        record["pattern"] = str(args.get("pattern", ""))[:200]
    return record


def _inside(root: Path, target: str, folder: Path) -> bool:
    # resolve() follows symlinks and "..", so neither can be used to escape.
    # Requiring folder itself to be unresolved-equal rejects a symlinked src/.
    if target.startswith("~"):
        return False
    return folder.resolve() == folder and (root / target).resolve().is_relative_to(folder)


def main() -> int:
    # Settings arrive by environment variable, because Claude Code shows agents the
    # hook's command line when it blocks a call, and that would reveal the real repo's path.
    options = json.loads(os.environ["THREEWALLS_POLICY"])
    call = json.load(sys.stdin)
    tool = call["tool_name"]
    allowed, reason = decide(tool, call.get("tool_input") or {}, Path(options["root"]), options["write_dir"])
    if not allowed:
        with open(options["denials"], "a") as log:
            log.write(json.dumps({"role": options["role"], "tool": tool, "reason": reason}) + "\n")
    elif tool in READ_TOOLS and options.get("reads"):
        with open(options["reads"], "a") as log:
            log.write(json.dumps(read_record(tool, call.get("tool_input") or {}, Path(options["root"]))) + "\n")
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow" if allowed else "deny",
        "permissionDecisionReason": reason,
    }}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # Exit code 2 means "block". Other error codes would let the call through.
        print(f"policy check failed, blocking: {error}", file=sys.stderr)
        sys.exit(2)
