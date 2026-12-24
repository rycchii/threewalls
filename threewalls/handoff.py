"""The guarded box: the .pipeline folder where handoffs are stored.

Only this program writes here. Every file gets a ledger entry saying who made
it, what it was made from, and its fingerprint (SHA-256). A file that no longer
matches its fingerprint is refused.

Each entry is also signed with a key kept outside the repo, in your home folder
(HMAC-SHA256, chained to the entry before it). Agents and sandboxed tests can't
read your home folder, so they can't forge an entry, drop one or reorder them.
Ledgers from before signing are marked unsigned, and approve and merge warn about them.
"""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path


class TamperError(Exception):
    """A handoff is missing, unrecorded, or changed since it was recorded."""


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key_file() -> Path:
    return Path(os.environ.get("THREEWALLS_KEY_FILE") or Path.home() / ".threewalls" / "ledger.key")


def signing_key() -> bytes:
    """This computer's signing key, made on first use and readable only by you."""
    path = key_file()
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Write the whole key to a private temporary file, then link it into place in one step,
        # so a run starting at the same moment never reads a half-written key.
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".ledger-key-")
        try:
            with os.fdopen(handle, "w") as out:
                out.write(secrets.token_hex(32) + "\n")
            os.link(temporary, path)
        except FileExistsError:
            pass  # another run made it first: use theirs
        finally:
            os.unlink(temporary)
    try:
        key = bytes.fromhex(path.read_text().strip())
    except ValueError:
        key = b""
    if len(key) != 32:
        raise TamperError(f"the signing key in {path} is damaged. If you didn't change it, something else did")
    return key


def sign(entry: dict, previous: str) -> str:
    body = json.dumps({k: v for k, v in entry.items() if k != "sig"}, sort_keys=True) + previous
    return hmac.new(signing_key(), body.encode(), hashlib.sha256).hexdigest()


class Box:
    def __init__(self, folder: Path):
        self.folder = folder
        self.ledger_path = folder / "ledger.json"

    def ledger(self) -> list[dict]:
        """The entries, once every signature checks out."""
        try:
            entries = json.loads(self.ledger_path.read_text()) if self.ledger_path.exists() else []
        except ValueError:
            raise TamperError("ledger.json isn't valid JSON: it was edited outside threewalls") from None
        if not isinstance(entries, list) or not all(
                isinstance(e, dict) and isinstance(e.get("file"), str) and isinstance(e.get("author"), str)
                and isinstance(e.get("sha256"), str) for e in entries):
            raise TamperError("ledger.json isn't a list of entries: it was edited outside threewalls")
        signed = [entry for entry in entries if "sig" in entry]
        if signed and len(signed) != len(entries):
            raise TamperError("ledger.json mixes signed and unsigned entries: it was edited outside threewalls")
        previous = ""
        for entry in signed:
            if not hmac.compare_digest(str(entry["sig"]), sign(entry, previous)):
                raise TamperError(f"ledger.json's entry for {entry.get('file')} has a bad signature: it was edited "
                                  "outside threewalls, or signed on another computer")
            previous = entry["sig"]
        return entries

    @property
    def unsigned(self) -> bool:
        """True for a run started before ledgers were signed."""
        entries = self.ledger()
        return bool(entries) and "sig" not in entries[0]

    def put(self, name: str, content: dict | str, author: str, made_from: list[str] = (),
            agent: dict | None = None) -> None:
        """Store a handoff. `agent` records how an agent made it (model, cost, files read), signed with the rest."""
        sources = {source: fingerprint(self.read(source)) for source in made_from}
        text = content if isinstance(content, str) else json.dumps(content, indent=2) + "\n"
        (self.folder / name).write_text(text, encoding="utf-8", newline="")
        self._record(name, author, sources, agent)

    def approve(self, name: str, reviewed: bytes) -> None:
        """Record that a human approved exactly the bytes they were shown."""
        if (self.folder / name).read_bytes() != reviewed:
            raise TamperError(f"{name} changed while you were reading it")
        self._record(name, "human", {})

    def read(self, name: str, author: str | None = None) -> bytes:
        """Return a handoff only if it still matches its latest ledger entry."""
        entries = [entry for entry in self.ledger() if entry["file"] == name]
        path = self.folder / name
        if not entries or not path.exists():
            raise TamperError(f"{name} is missing or was never recorded")
        if author and entries[-1]["author"] != author:
            raise TamperError(f"{name} was last signed off by {entries[-1]['author']}, not {author}")
        data = path.read_bytes()
        if fingerprint(data) != entries[-1]["sha256"]:
            raise TamperError(f"{name} changed after {entries[-1]['author']} signed it off")
        return data

    def read_json(self, name: str, author: str | None = None) -> dict:
        return json.loads(self.read(name, author))

    def agent(self, name: str, author: str) -> dict | None:
        """How `author` made `name`: the agent record of its first entry by that author."""
        return next((e.get("agent") for e in self.ledger() if e["file"] == name and e["author"] == author), None)

    def spent(self) -> float:
        """Dollars the agents of this run have reported spending."""
        return sum(e.get("agent", {}).get("cost_usd", 0.0) for e in self.ledger())

    def check_chain(self, name: str) -> None:
        """Check that a file's sources are still the versions it was made from."""
        self.read(name)
        entry = [entry for entry in self.ledger() if entry["file"] == name][-1]
        for source, expected in entry["made_from"].items():
            if fingerprint(self.read(source)) != expected:
                raise TamperError(f"{name} was made from an older {source}")
            self.check_chain(source)

    def _record(self, name: str, author: str, sources: dict, agent: dict | None = None) -> None:
        entry = {
            "file": name,
            "author": author,
            "sha256": fingerprint((self.folder / name).read_bytes()),
            "made_from": sources,
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if agent is not None:
            entry["agent"] = agent
        entries = self.ledger()
        if not entries or "sig" in entries[0]:  # older unsigned runs stay unsigned
            entry["sig"] = sign(entry, entries[-1]["sig"] if entries else "")
        self.ledger_path.write_text(json.dumps(entries + [entry], indent=2) + "\n")
