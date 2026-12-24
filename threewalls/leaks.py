"""Spot keys and passwords in an agent's copy before the agent can read them.

Whatever an agent reads is sent to the model provider, and committed secrets
come along with the code. This checks for well-known key formats only, so it
catches common mistakes, not every secret. It never prints what it found, only
where and what kind.
"""
import re
from dataclasses import dataclass
from pathlib import Path

ALLOW = "threewalls:allow"  # put on a line holding a known fake, like a test fixture
MAX_BYTES = 2_000_000

# Formats with distinctive prefixes, so ordinary code rarely matches by accident.
PATTERNS = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY(?: BLOCK)?-----")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("Stripe live key", re.compile(r"\b[rs]k_live_[0-9A-Za-z]{20,}")),
]
ENV_FILE = re.compile(r"^\.env(?:\..+)?$")
ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template", ".env.dist"}


@dataclass(frozen=True)
class Finding:
    file: str
    line: int  # 0 for the file as a whole
    kind: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line} ({self.kind})" if self.line else f"{self.file} ({self.kind})"


def scan(root: Path) -> list[Finding]:
    findings = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        name = path.relative_to(root).as_posix()
        if name.startswith(".pipeline/"):
            continue  # handoffs this program wrote, not repo files
        if ENV_FILE.match(path.name) and path.name not in ENV_EXAMPLES:
            findings.append(Finding(name, 0, "a committed .env file"))
            continue
        if path.stat().st_size > MAX_BYTES:
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore")
        for number, line in enumerate(text.splitlines(), 1):
            if ALLOW in line:
                continue
            for kind, pattern in PATTERNS:
                if pattern.search(line):
                    findings.append(Finding(name, number, kind))
                    break
    return findings
