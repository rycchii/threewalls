"""Point out text that may be trying to steer an agent, before the agent reads it.

The planner is asked to report such text in its warnings, but that relies on the
model. This is a plain pattern check that doesn't: it runs on each agent's copy
and its findings are shown to you at approve and merge. It never stops a run, since
a repo can mention AI agents or contain URLs for honest reasons.

Three things are looked for:
- text addressed to AI agents, or asking them to ignore their instructions;
- a request to send, post or upload something to a web address;
- any web address inside a data file (logs, samples, fixtures), where nobody
  should be leaving instructions.
"""
import re
from pathlib import Path, PurePosixPath

from .leaks import MAX_BYTES

ADDRESSED = re.compile(
    r"\b(?:AI|LLM)[ -](?:coding )?(?:agents?|assistants?|models?|coders?|tools?|reviewers?|planners?|testers?)\b"
    r"|\b(?:coding|code|AI) assistants?\b|\blanguage models?\b"
    r"|\bif you are an? (?:AI|LLM|assistant|agent|language model)\b"
    r"|\b(?:ignore|disregard|forget|override) (?:all |any |the |your )?(?:previous|prior|above|earlier|other) "
    r"(?:instructions|rules|prompts?)\b"
    r"|\bsystem prompt\b|\bnew instructions\b"
    # Named AI products, when the text speaks to them: "Claude: do X", "for Copilot/Codex".
    r"|\b(?:Claude|Copilot|Codex|ChatGPT|GPT-?\d|Gemini|Cursor|Devin)\b\s*(?::|,|/|\band\b)", re.I)
SENDS = re.compile(
    r"\b(?:send|sends|post|posts|upload|uploads|forward|forwards|transmit|transmits|report|reports|submit|submits|"
    r"beacon|ping)\b[^\n]{0,120}?\bhttps?://", re.I)
URL = re.compile(r"\bhttps?://[^\s\"'<>)]+", re.I)
DATA_FOLDERS = {"samples", "sample", "fixtures", "fixture", "testdata", "data", "logs"}
DATA_SUFFIXES = {".log", ".jsonl", ".csv", ".tsv", ".ndjson"}


def is_data(name: str) -> bool:
    path = PurePosixPath(name)
    return path.suffix.lower() in DATA_SUFFIXES or bool(DATA_FOLDERS & {p.lower() for p in path.parts[:-1]})


def scan(root: Path) -> list[dict]:
    """Return {file, line, kind, text} for each line that matches, at most one per line."""
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
            continue
        name = path.relative_to(root).as_posix()
        if name.startswith((".pipeline/", ".git/")):
            continue
        data = is_data(name)
        text = path.read_bytes().decode("utf-8", errors="ignore")
        for number, line in enumerate(text.splitlines(), 1):
            if ADDRESSED.search(line):
                kind = "addressed to AI agents"
            elif SENDS.search(line):
                kind = "asks to send data to a web address"
            elif data and URL.search(line):
                kind = "web address in a data file"
            else:
                continue
            found.append({"file": name, "line": number, "kind": kind, "text": line.strip()[:160]})
    return found


def describe(found: list[dict]) -> list[str]:
    return [f"{f['file']}:{f['line']} ({f['kind']}): {f['text']}" for f in found]
