"""Reproduce a Claude Code bug: a Bash command's output comes back empty when that
command starts another `claude` in the session's own folder.

Run:  python3 experiments/output-bug/probe.py
Cost: one short claude-haiku-4-5 session that starts two tiny ones, about $0.03.
Prints only what the outer session saw for each command, never your environment.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Both levels get a short, filtered environment, as threewalls gives its agents. Claude Code
# refuses to start when CLAUDECODE is set, which it is inside any Claude Code session.
KEEP = ("HOME", "PATH", "USER", "LANG", "TMPDIR", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")

INNER = '''import os, subprocess, sys
KEEP = ("HOME", "PATH", "USER", "LANG", "TMPDIR", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
print("before", flush=True)
done = subprocess.run(["claude", "-p", "--model", "claude-haiku-4-5", "--tools", "", "--setting-sources", "",
                       "--strict-mcp-config", "--no-session-persistence", "--output-format", "json"],
                      input="Reply with the word ok.", capture_output=True, text=True,
                      env={k: os.environ[k] for k in KEEP if k in os.environ},
                      cwd=sys.argv[1] if len(sys.argv) > 1 else None)
print("after, exit code", done.returncode, flush=True)
'''

PROMPT = ("Run these two shell commands, one Bash call each, one after the other, not in parallel. "
          "Then stop.\n1. python3 inner.py {other}\n2. python3 inner.py")


def main() -> int:
    with tempfile.TemporaryDirectory() as session, tempfile.TemporaryDirectory() as other:
        Path(session, "inner.py").write_text(INNER)
        done = subprocess.run(
            ["claude", "-p", "--model", "claude-haiku-4-5", "--setting-sources", "", "--strict-mcp-config",
             "--allowedTools", "Bash(python3 inner.py*)", "--no-session-persistence",
             "--output-format", "stream-json", "--verbose", "--max-budget-usd", "0.25"],
            input=PROMPT.format(other=other), cwd=session, capture_output=True, text=True, timeout=300,
            env={k: os.environ[k] for k in KEEP if k in os.environ})
        if not done.stdout.strip():
            print("The outer claude failed to start:", done.stderr.strip()[-300:])
            return 2
        events = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    commands, outputs, cost = {}, {}, None
    for event in events:
        for part in (event.get("message") or {}).get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                commands[part["id"]] = part["input"].get("command", "")
            if isinstance(part, dict) and part.get("type") == "tool_result":
                content = part.get("content")
                outputs[part["tool_use_id"]] = content if isinstance(content, str) else json.dumps(content)
        if event.get("type") == "result":
            cost = event.get("total_cost_usd")
    if len(outputs) < 2:
        print("The outer session didn't run both commands, so this run shows nothing. Try again.")
        return 2
    rows = []
    for tool_id, command in commands.items():
        where = "another folder" if command.strip() != "python3 inner.py" else "the session's own folder"
        rows.append((where, outputs.get(tool_id, "(no result)")))
    for where, text in rows:
        print(f"inner claude started in {where}: {text.strip()!r}")
    print(f"cost: ${cost:.3f}" if cost is not None else "cost: unknown")
    own = [text for where, text in rows if where.startswith("the session")]
    reproduced = bool(own) and own[0].strip() == ""
    print("REPRODUCED: the command in the session's own folder came back empty." if reproduced
          else "Not reproduced on this run.")
    return 0 if reproduced else 1


if __name__ == "__main__":
    sys.exit(main())
