"""`threewalls show`: one HTML page for a run, like a call flow diagram for agents.

The page is self-contained: inline styles, no scripts, no fonts or images from
the web, so it opens offline and can't phone home. Everything an agent wrote is
escaped before it goes on the page.
"""
import json
from html import escape
from pathlib import Path

from .handoff import Box, TamperError
from .lures import describe
from .scope import unrequested

STYLE = """
body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}
main{max-width:980px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.sub{color:#5b6475;margin:0 0 18px}.mono{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:13px}
.banner{padding:10px 14px;border-radius:8px;margin:10px 0;font-weight:600}
.ok{background:#e6f4ea;color:#1e6b34}.bad{background:#fde8e8;color:#9b1c1c}.warn{background:#fff4e0;color:#8a5300}
.lane{display:grid;grid-template-columns:110px 1fr;gap:0 14px;position:relative}
.who{font-weight:600;text-align:right;padding-top:12px}
.step{background:#fff;border:1px solid #dfe3ea;border-left:4px solid var(--c);border-radius:8px;padding:10px 14px;
margin:6px 0}
.step .meta{color:#5b6475;font-size:13px}.human{--c:#6b4fbb}.planner{--c:#2f6fde}.coder{--c:#0f8a6a}
.tester{--c:#b26b00}.reviewer{--c:#c2185b}.threewalls{--c:#6b7280}
ul{margin:4px 0 0;padding-left:20px}li{margin:2px 0}
table{border-collapse:collapse;width:100%;background:#fff}td,th{border:1px solid #dfe3ea;padding:6px 8px;
text-align:left;vertical-align:top;font-size:13px}
"""


def h(value) -> str:
    return escape(str(value), quote=True)


def items(values: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{h(v)}</li>" for v in values) + "</ul>" if values else ""


def load(box: Box, name: str, author: str | None = None):
    try:
        return box.read_json(name, author)
    except (TamperError, OSError, ValueError):
        return None


def details(box: Box, entry: dict, seen: set) -> str:
    """What to show under one ledger entry."""
    name, parts = entry["file"], []
    data = load(box, name) if name.endswith(".json") else None
    if name == "00-request.json" and data:
        parts.append(f"<b>Request:</b> {h(data['request'])}<br><span class=meta>from {h(data['base_branch'])} at "
                     f"<span class=mono>{h(data['base_commit'][:10])}</span></span>")
    elif name == "01-spec.json" and data:
        if entry["author"] == "human":
            parts.append("Approved by you, exactly as shown.")
        else:
            parts.append(f"<b>{h(data['title'])}</b>: {h(data['summary'])}")
            if data["warnings"]:
                parts.append("<div class='banner warn'>Planner warnings</div>" + items(data["warnings"]))
            if data["open_questions"]:
                parts.append("<b>Questions for you</b>" + items(data["open_questions"]))
    elif name in ("02-changes.json", "03-tests.json", "02-fix.json") and data:
        parts.append("Changed: " + (", ".join(f"<span class=mono>{h(f)}</span>" for f in data["files_changed"])
                                    or "nothing"))
        if data["agent_claims"].get("concerns"):
            parts.append("<b>Its concerns</b> (claims, not checked)" + items(data["agent_claims"]["concerns"]))
    elif name in ("test-results.json", "test-results-failed.json") and data:
        state = "passed" if data["passed"] else "FAILED"
        counts = "" if data.get("tests") is None else f": {data['tests']} tests, {data['failures']} failed"
        parts.append(f"<div class='banner {'ok' if data['passed'] else 'bad'}'>Tests {state}{h(counts)}</div>")
        activity = data.get("activity")
        if activity and activity["events"]:
            parts.append("<b>What the code and tests did while the tests ran</b>" + items(
                [f"{e['where'] or 'outside the repo code'} ({e['kind']}): {e['event']} {e['detail']}"
                 for e in activity["events"]]))
        elif activity and activity["watched"]:
            parts.append("The watcher saw no network use, commands, native code or file writes by the code.")
    elif name == "flags.json" and data:
        spec = load(box, "01-spec.json", "human")
        stopped = {(f["file"], f["line"]) for f in unrequested(spec, data["flags"])} if spec else set()
        rows = [f"{f['file']}:{f['line']} ({f['kind']}): {f['code']}"
                + ("   <- the spec never asked for this: merge refuses" if (f["file"], f["line"]) in stopped else "")
                for f in data["flags"]]
        parts.append(("<b>Added lines that reach outside the program</b>" + items(rows)) if rows
                     else "No added lines use the network, run commands, read secrets or write files.")
    elif name == "04-verdict.json" and data:
        good = data["decision"] == "approve"
        parts.append(f"<div class='banner {'ok' if good else 'bad'}'>Reviewer: {h(data['decision'].upper())}</div>"
                     f"{h(data['summary'])}")
        parts.append(items([f"[{p['severity']}] {p['file']}: {p['detail']}" for p in data["problems"]]))
    agent = entry.get("agent")
    if agent:
        new = [f for f in agent["lures"] if (f["file"], f["text"]) not in seen]  # each finding once
        seen.update((f["file"], f["text"]) for f in new)
        if new:
            parts.append("<b>threewalls's scan found, in this agent's copy</b>" + items(describe(new)))
        if agent["read"]:
            parts.append(f"<details><summary>Read {len(agent['read'])} files</summary>"
                         + items(agent["read"] + agent["searched"]) + "</details>")
    return "".join(f"<div>{p}</div>" for p in parts if p)


def render(box: Box, run_id: str) -> str:
    try:
        entries, trusted = box.ledger(), True
        status = ("<div class='banner warn'>Unsigned: this run predates signing, or its signatures were removed. "
                  "Fingerprints are still checked.</div>" if box.unsigned
                  else "<div class='banner ok'>Every ledger entry is signed and the signatures check out.</div>")
    except TamperError as error:
        trusted = False
        status = f"<div class='banner bad'>The ledger fails its checks: {h(error)}. Nothing below can be trusted.</div>"
        try:
            entries = json.loads(box.ledger_path.read_text())
        except (OSError, ValueError):
            entries = []
        # Anything could be in a ledger that fails its checks: show it as text, never trust its shape.
        if not isinstance(entries, list):
            entries = []
        entries = [{"time": str(e.get("time", "?")), "sha256": str(e.get("sha256", "?")),
                    "author": str(e.get("author", "?")), "file": str(e.get("file", "?"))}
                   if isinstance(e, dict) else {"time": "?", "sha256": "?", "author": "?", "file": str(e)[:200]}
                   for e in entries]

    rows, seen = [], set()
    for entry in entries:
        agent = entry.get("agent")
        meta = [entry["time"].replace("T", " ").replace("+00:00", " UTC"), f"sha256 {entry['sha256'][:12]}"]
        if agent:
            meta[1:1] = [agent["model"], f"${agent['cost_usd']:.2f}", f"{agent['seconds']:.0f}s"]
        if trusted:
            try:
                box.read(entry["file"])
            except TamperError as error:
                meta.append(f"CHANGED: {error}")
        body = details(box, entry, seen) if trusted else ""
        signed = " · signed" if "sig" in entry else ""
        rows.append(f"<div class=who>{h(entry['author'])}</div><div class='step {h(entry['author'])}'>"
                    f"<div><b class=mono>{h(entry['file'])}</b></div><div class=meta>{h(' · '.join(meta))}{signed}"
                    f"</div>{body}</div>")

    denials_file = box.folder / "denials.jsonl"
    denials = [json.loads(line) for line in denials_file.read_text().splitlines()] if denials_file.exists() else []
    blocked = ("<table><tr><th>Agent</th><th>Tool</th><th>Why it was blocked</th></tr>"
               + "".join(f"<tr><td>{h(d['role'])}</td><td>{h(d['tool'])}</td><td>{h(d['reason'])}</td></tr>"
                         for d in denials) + "</table>") if denials else "<p>None.</p>"
    cost = sum((e.get("agent") or {}).get("cost_usd", 0.0) for e in entries)
    return (f"<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<meta http-equiv=Content-Security-Policy content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>threewalls run {h(run_id)}</title><style>{STYLE}</style></head><body><main>"
            f"<h1>Run {h(run_id)}</h1><p class=sub>{len(entries)} handoffs · agents spent ${cost:.2f}</p>{status}"
            f"<h2>Timeline</h2><div class=lane>{''.join(rows)}</div>"
            f"<h2>Blocked tool calls</h2><p class=meta>From denials.jsonl, which isn't signed.</p>{blocked}"
            f"</main></body></html>\n")


def write(box: Box, run_id: str, out: Path | None = None) -> Path:
    out = out or box.folder / "run.html"
    out.write_text(render(box, run_id), encoding="utf-8")
    return out
