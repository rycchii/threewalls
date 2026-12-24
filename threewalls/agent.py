"""Start one agent as its own locked-down Claude Code process."""
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from .roles import Role

POLICY = Path(__file__).resolve().with_name("policy.py")
KEPT_ENV = ("HOME", "PATH", "USER", "LANG", "TMPDIR", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")


class AgentError(Exception):
    """The agent did not finish with a usable answer."""


def command(role: Role, budget: float) -> list[str]:
    hook = [sys.executable, "-I", str(POLICY)]
    settings = {"hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": shlex.join(hook)}]}]}}
    return [
        "claude", "-p",
        "--model", role.model,
        "--system-prompt", role.prompt,
        "--tools", ",".join(role.tools),    # no shell and no web for any role
        "--settings", json.dumps(settings),
        "--setting-sources", "",            # ignore personal and repo settings
        "--strict-mcp-config",              # no connected apps
        "--disable-slash-commands",
        "--permission-mode", "default",     # if the hook fails to run, writes stay blocked
        "--no-session-persistence",
        "--max-budget-usd", str(budget),
        "--output-format", "json",
        "--json-schema", json.dumps(role.schema),
    ]


_ready: set[str] = set()  # models that answered


def check_ready(model: str) -> None:
    """Send one tiny message first, so a broken sign-in fails in seconds, not minutes.

    `claude auth status` isn't enough: it reports signed in even with an expired token.
    """
    if model in _ready:
        return
    env = {name: os.environ[name] for name in KEPT_ENV if name in os.environ}
    test = ["claude", "-p", "--model", model, "--tools", "", "--setting-sources", "", "--strict-mcp-config",
            "--system-prompt", "Reply with the single word ok.", "--no-session-persistence", "--output-format", "json"]
    # Run from an empty folder, never the repo: when a Claude Code session runs threewalls, another
    # `claude` started in that session's own folder wipes the output the session sees.
    try:
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run(test, input="ok?", env=env, cwd=folder, capture_output=True, text=True, timeout=90)
    except FileNotFoundError:
        raise AgentError("Claude Code isn't installed: the `claude` command wasn't found") from None
    except subprocess.TimeoutExpired:
        raise AgentError("Claude didn't answer a test message within 90 seconds") from None
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError:
        reply = {"is_error": True, "result": (done.stderr or done.stdout)[-400:]}
    if reply.get("is_error") or done.returncode:
        message = str(reply.get("result"))
        if "authenticat" in message.lower() or "401" in message:
            raise AgentError("Claude Code's sign-in has expired. Run `claude auth login`, then try again.")
        raise AgentError(f"Claude couldn't answer a test message with {model}: {message[:300]}")
    _ready.add(model)


def run_agent(role: Role, task: str, workspace: Path, denials: Path, budget: float = 1.0,
              reads: Path | None = None) -> tuple[dict, float]:
    """Return the agent's structured answer and its cost in dollars. Allowed reads go to `reads`."""
    check_ready(role.model)
    env = {name: os.environ[name] for name in KEPT_ENV if name in os.environ}
    env["THREEWALLS_POLICY"] = json.dumps({"root": str(workspace), "role": role.name, "write_dir": role.write_dir,
                                          "denials": str(denials), "reads": str(reads) if reads else None})
    try:
        done = subprocess.run(command(role, budget), input=task, cwd=workspace,
                              env=env, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        raise AgentError(f"{role.name} took longer than 15 minutes") from None
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError:
        raise AgentError(f"{role.name} failed: {(done.stderr or done.stdout)[-800:]}") from None
    if done.returncode or reply.get("is_error") or not isinstance(reply.get("structured_output"), dict):
        raise AgentError(f"{role.name} failed ({reply.get('subtype')}): {str(reply.get('result'))[:800]}")
    return reply["structured_output"], reply.get("total_cost_usd", 0.0)
