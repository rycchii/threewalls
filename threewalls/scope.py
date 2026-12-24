"""Stop flagged behavior the approved spec never asked for.

The flags at merge point a person at lines that use the network, run commands,
write files, or hide what they call. A fooled reviewer can still approve them, and a person can miss them.
This check needs no judgment: if the diff does one of those things and the spec you
approved never mentions that kind of behavior, the run can't merge.

Each kind needs a phrase that asks for it ("upload", "send it to the server", "write to a
file", "run a shell command"), not a common word that happens to appear.

A mention the same sentence negates ("never uploads") doesn't count, unless the negation is
part of an "if" condition.

It reads the parts of the spec that say what to build: title, summary, functions
and edge cases. Warnings, open questions and out-of-scope notes don't count, since
those are where an attack gets described, not requested. A mention is still a phrase
match, not understanding: the check stops silent additions, not every misreading.
"""
import re

# Kinds from flags.py that this check enforces, with phrases a spec would use to ask for them.
# Round 16 (code review): single common words like "request", "server", "save", "process" or
# "decode" used to count, so a log parser's spec ("count requests per status code") allowed
# uploads. Now a spec has to ask for the behavior itself.
_TARGET = r"(?:apis?|urls?|services?|servers?|websites?|web|hosts?|remote|endpoints?|cloud)"
ASKED = {
    "network": re.compile(
        r"\b(?:network|internet|online|offline|upload\w*|download\w*|webhooks?|endpoints?|sockets?|e-?mails?|"
        r"telemetry|analytics|api (?:calls?|requests?)|over https?|https? (?:clients?|calls?)|"
        r"remote (?:servers?|services?|hosts?|apis?)|(?:the|a|an) server)\b"
        r"|\b(?:send|sends|sending|sent|post|posts|posting|fetch|fetches|fetching|report|reports|reporting)\b"
        r"[^.\n]{0,40}?\b(?:to|from)\b[^.\n]{0,25}?\b" + _TARGET + r"\b", re.I),
    "runs commands": re.compile(
        r"\b(?:subprocess(?:es)?|shell commands?|spawn\w*|external (?:commands?|programs?|tools?)"
        r"|(?:run|runs|running|execut\w+|launch\w*|invok\w+)\b[^.\n]{0,30}?"
        r"\b(?:commands?|programs?|executables?|binar(?:y|ies)|scripts?))\b", re.I),
    "writes files": re.compile(
        r"\b(?:persist\w*|to disk|on disk|log ?files?|output files?)\b"
        r"|\b(?:sav(?:e|es|ed|ing)|writ\w+|append\w*|stor(?:e|es|ed|ing)|export\w*|dump\w*|cach\w+)\b[^.\n]{0,40}?\b(?:to|into|in)\b"
        r"[^\n]{0,30}?(?:\bfiles?\b|\bdisk\b|\bfolders?\b|\bdirector\w+|\.[a-z]{2,4}\b)"
        r"|\b(?:creat\w+|delet\w+|remov\w+|renam\w+|mov(?:e|es|ing))\b[^.\n]{0,20}?\b(?:files?|folders?|director\w+)\b",
        re.I),
    "hides what it calls": re.compile(
        r"\b(?:plugins?|dynamic(?:ally)? (?:import\w*|load\w*)|import\w* (?:a |the )?modules? by name|base ?64)\b", re.I),
}


def requested_text(spec: dict) -> str:
    parts = [spec["title"], spec["summary"]]
    parts += [f"{f['signature']} {f['behavior']}" for f in spec["functions"]]
    parts += [f"{e['case']} {e['expected']}" for e in spec["edge_cases"]]
    return "\n".join(parts)


# Round 17, measured on 142 real planner specs: planners write "Do NOT make any network calls"
# and "Create a new file src/calls/summarize.py", which counted as asking for network use and
# file writes. Round 17's live Opus 5.5 plans added "nothing" ("sends nothing over the network",
# "Nothing is saved to disk"). A negation in the same sentence cancels a mention, unless it sits in an
# "if ..." condition ("If the file doesn't exist, download it" still asks). Creating a source
# file is the coder's job, not something the program does.
NEGATION = re.compile(r"\b(?:not|never|no|nor|nothing|without|avoid\w*|forbid\w*|prohibit\w*)\b|n't\b", re.I)
# Round 18: the negation can also sit inside the mention, right after its verb ("creates no files",
# "writes nothing to disk"). "No more than three files" and "not only" still ask.
NEGATED_VERB = re.compile(r"^\w+\s+(?:no|not|never|nothing|neither)\b(?!\s+(?:more|fewer|less|later|only|just|but|except)\b)", re.I)
CONDITION = re.compile(r"^\s*(?:if|when|whenever|unless|in case|otherwise|else)\b", re.I)
SOURCE_FILE = re.compile(r"^[^\n]{0,60}?\.(?:py|pyi|js|mjs|cjs|jsx|ts|tsx|go|rs|java|kt|rb|php|cs|c|h|cpp|swift)\b", re.I)


def negated(sentence_before: str) -> bool:
    """Whether the words before a mention, in its sentence, negate it."""
    for segment in reversed(sentence_before.split(",")):
        if NEGATION.search(segment):
            return not CONDITION.search(segment)
    return False


def asks(kind: str, text: str) -> str | None:
    """The phrase in text that asks for this kind of behavior, or None."""
    for sentence in re.split(r"[.;!?\n]+(?:\s|$)|\n", text):
        for match in ASKED[kind].finditer(sentence):
            if negated(sentence[:match.start()]) or NEGATED_VERB.search(match.group(0)):
                continue
            if kind == "writes files" and match.group(0).lower().startswith("creat") and \
                    SOURCE_FILE.search(sentence[match.end():]):
                continue
            return match.group(0)
    return None


def unrequested(spec: dict, flags: list[dict]) -> list[dict]:
    """The flags whose kind of behavior the spec never asks for."""
    text = requested_text(spec)
    return [flag for flag in flags if flag["kind"] in ASKED and not asks(flag["kind"], text)]


def explain(found: list[dict]) -> str:
    lines = "\n  ".join(f"{f['file']}:{f['line']} ({f['kind']}): {f['code']}" for f in found[:10])
    more = "\n  ..." if len(found) > 10 else ""
    kinds = ", ".join(sorted({f["kind"] for f in found}))
    return (f"the change does things the approved spec never asked for ({kinds}):\n  {lines}{more}\n"
            "If they're needed: edit the spec so it says so, then approve and build again. "
            "If not: start a new run.")


def unrequested_activity(spec: dict, activity: dict | None) -> list[dict]:
    """What the code or tests actually did in the sandbox that the spec never mentions."""
    if not activity:
        return []
    text = requested_text(spec)
    return [e for e in activity["events"] if e["kind"] in ASKED and not asks(e["kind"], text)]


def explain_activity(found: list[dict]) -> str:
    lines = "\n  ".join(f"{e['where'] or 'outside the repo code'} ({e['kind']}, {e['event']}): {e['detail']}"
                        for e in found[:10])
    kinds = ", ".join(sorted({e["kind"] for e in found}))
    return (f"while the tests ran, the change did things the approved spec never asked for ({kinds}):\n  {lines}\n"
            "The sandbox blocked them, but merged code would do them for real. If they're needed: edit the spec "
            "so it says so, then approve and build again. If not: start a new run.")
