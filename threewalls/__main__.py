"""Command line: plan, approve, build, merge, status, show."""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .agent import AgentError
from .config import CONFIG_FILE, STARTER

SKILL = Path(__file__).with_name("data") / "SKILL.md"
SKILL_PATH = Path(".claude/skills/threewalls/SKILL.md")
from .handoff import Box, TamperError
from .lures import describe
from .show import write as write_page
from .pipeline import FIX_FILE, SPEC_FILE, Run, Stop, check_spec
from .workspace import PolicyViolation, git


def clean(text: str) -> str:
    """Drop control characters so AI-written text can't disguise itself in your terminal."""
    return "".join(c for c in str(text) if c == "\n" or c.isprintable())


def show_warnings(title: str, lines: list[str]) -> None:
    if lines:
        print(f"\n!!! {title} !!!")
        for line in lines:
            print(clean(f"  - {line}"))


def show_spec(spec: dict) -> None:
    show_warnings("The planner found text trying to direct AI agents. Read this before approving",
                  spec["warnings"])
    print(clean(f"\n{spec['title']}\n{spec['summary']}\n\nFunctions"))
    for item in spec["functions"]:
        print(clean(f"  {item['file']}\n    {item['signature']}\n    {item['behavior']}"))
    print("\nEdge cases")
    for item in spec["edge_cases"]:
        print(clean(f"  - {item['case']} -> {item['expected']}"))
    for label, key in (("Out of scope", "out_of_scope"), ("Questions for you", "open_questions")):
        if spec[key]:
            print(f"\n{label}")
            for item in spec[key]:
                print(clean(f"  - {item}"))
    print()


def show_verdict(verdict: dict) -> None:
    print(clean(f"\nReviewer: {verdict['decision'].upper()}\n{verdict['summary']}"))
    for problem in verdict["problems"]:
        print(clean(f"  - [{problem['severity']}] {problem['file']}: {problem['detail']}"))
    print()


def show_planner_reads(box: Box) -> None:
    """What threewalls's own scan found, then the files the planner read, marking those with findings."""
    record = box.agent(SPEC_FILE, "planner")
    if record is None:
        return  # planned by an older threewalls
    show_warnings("threewalls's scan found text that may be steering the agents. Check the spec didn't follow it",
                  describe(record["lures"]))
    marked = {f["file"] for f in record["lures"]}
    print(f"\nThe planner read {len(record['read'])} files" + (":" if record["read"] else "."))
    for name in record["read"]:
        print(clean(f"  {name}" + ("   <- flagged above" if name in marked else "")))


def new_lures(box: Box) -> list[dict]:
    """Findings in the reviewer's copy that weren't in the planner's: text the coder or tester added."""
    before, after = box.agent(SPEC_FILE, "planner"), box.agent("04-verdict.json", "reviewer")
    if not before or not after:
        return []
    seen = {(f["file"], f["text"]) for f in before["lures"]}
    return [f for f in after["lures"] if (f["file"], f["text"]) not in seen]


def show_status(box: Box) -> None:
    for entry in box.ledger():
        agent = entry.get("agent")
        extra = f"  {agent['model']}  ${agent['cost_usd']:.2f}  {agent['seconds']:.0f}s  read {len(agent['read'])}" \
            if agent else ""
        print(clean(f"  {entry['time']}  {entry['author']:<10} {entry['file']:<26} {entry['sha256'][:12]}{extra}"))
    print(f"Agent cost so far: ${box.spent():.2f}")
    for entry in box.ledger():
        if entry.get("agent") and entry["agent"]["read"]:
            print(clean(f"Files the {entry['author']} read for {entry['file']}: " + ", ".join(entry["agent"]["read"])))


def recent_same_plan(repo: Path, request: str, minutes: int = 15) -> str | None:
    """The latest run, if it planned this same request recently and nobody has approved it yet.

    Stops a retry, by a person or an AI that missed the output, from paying for the same plan twice.
    """
    runs = sorted(p for p in (repo / ".pipeline").glob("*") if p.is_dir())
    if not runs:
        return None
    try:
        box = Box(runs[-1])
        start = box.read_json("00-request.json", "human")
        entries = box.ledger()
    except (TamperError, OSError, ValueError, KeyError):
        return None
    planned = [e for e in entries if e["file"] == SPEC_FILE]
    if start.get("request") != request or not planned or planned[-1]["author"] != "planner":
        return None
    age = datetime.now(timezone.utc) - datetime.fromisoformat(planned[-1]["time"])
    return runs[-1].name if age < timedelta(minutes=minutes) else None


def confirm(question: str, word: str) -> None:
    # Approve and merge are your decisions. Commands an AI runs for you get no terminal,
    # so this stops one from approving or merging on its own. It won't stop one that
    # deliberately fakes a terminal: it's a guard rail, not a lock.
    if not sys.stdin.isatty():
        raise Stop("approve and merge must be typed by you in a terminal, not run by a program or AI")
    try:
        answer = input(f"{question} Type '{word}' to continue: ")
    except EOFError:
        answer = ""
    if answer.strip() != word:
        raise Stop("not confirmed, nothing changed")


def find_repo(folder: Path) -> Path:
    if not folder.is_dir():
        raise Stop(f"there's no folder at {folder}")
    try:
        return Path(git(folder, "rev-parse", "--show-toplevel"))
    except RuntimeError as error:
        if "not a git repository" not in str(error):
            raise
        raise Stop(f"{folder.resolve()} isn't in a Git repo. Go to your project's folder. If it isn't a repo yet, "
                   "run git init there and commit your files first") from None


def main() -> int:
    parser = argparse.ArgumentParser(prog="threewalls", description=__doc__)
    parser.add_argument("--repo", default=".", help="the Git repo to work on (default: this folder)")
    parser.add_argument("--version", action="version", version=f"threewalls {__version__}")
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("init", help=f"write a starter {CONFIG_FILE} to edit and commit")
    steps.add_parser("skill", help="add a /threewalls command to Claude Code in this repo")
    plan = steps.add_parser("plan", help="turn a request into a spec")
    plan.add_argument("request")
    plan.add_argument("--again", action="store_true", help="plan even if the same request was just planned")
    for name, text in (("approve", "read the spec and sign it off"), ("build", "code, test and review it"),
                       ("merge", "put the reviewed change on your branch"), ("status", "show who made what"),
                       ("show", "write a page showing the run as a timeline")):
        steps.add_parser(name, help=text).add_argument("run", nargs="?", help="run ID (default: latest)")
    options = parser.parse_args()

    try:
        repo = find_repo(Path(options.repo))
        if options.step == "init":
            target = repo / CONFIG_FILE
            if target.exists():
                raise Stop(f"{CONFIG_FILE} already exists, so nothing changed")
            target.write_text(STARTER)
            print(f"Wrote {target}\nEdit it, then commit it. Runs only read the committed version.")
            return 0
        if options.step == "skill":
            target = repo / SKILL_PATH
            if target.exists():
                raise Stop(f"{SKILL_PATH} already exists, so nothing changed")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(SKILL.read_text())
            print(f"Wrote {target}\nIn Claude Code, type: /threewalls plan \"what to build\"\n"
                  "Approve and merge stay with you: type those in your own terminal.")
            return 0
        if options.step == "plan":
            if not options.again and (same := recent_same_plan(repo, options.request)):
                raise Stop(f"run {same} already planned this exact request a few minutes ago, and it isn't approved "
                           "yet. See it with: threewalls status. To plan it again anyway, add --again")
            run = Run.start(repo, options.request)
            print(f"Run {run.id}")
            show_spec(run.plan())
            print(f"Edit it if you like: {run.box.folder / SPEC_FILE}\nNext: approve")
            return 0

        runs = sorted(p.name for p in (repo / ".pipeline").glob("*") if p.is_dir())
        run_id = options.run or (runs[-1] if runs else None)
        if run_id not in runs:
            raise Stop("no such run, start with: plan \"your request\"")
        run = Run(repo, run_id)
        print(f"Run {run.id}")

        if options.step == "approve":
            run.require_signed()
            shown = (run.box.folder / SPEC_FILE).read_bytes()
            spec = json.loads(shown)
            check_spec(spec, run.config.code)
            show_planner_reads(run.box)
            show_spec(spec)
            confirm("Build exactly this?", "approve")
            run.box.approve(SPEC_FILE, shown)
            print("Approved. Any later edit to the spec will stop the build.\nNext: build")
        elif options.step == "build":
            show_verdict(run.build())
            print(f"See the change: git diff HEAD {run.branch}\nNext: merge")
        elif options.step == "merge":
            unsigned = run.box.unsigned
            commit = run.ready_to_merge(allow_unsigned=unsigned)
            print(git(repo, "diff", "--stat", "HEAD", commit))
            show_verdict(run.box.read_json("04-verdict.json"))
            if any(entry["file"] == "flags.json" for entry in run.box.ledger()):
                flags = run.box.read_json("flags.json", "threewalls")["flags"]
            else:
                flags = []
                print("This run was built before threewalls checked for network use. Read the diff yourself.")
            show_warnings("Added code that uses the network, runs commands, reads secrets or writes files. Check each is needed",
                          [f"{f['file']}:{f['line']} ({f['kind']}): {f['code']}" for f in flags])
            activity = run.box.read_json("test-results.json", "threewalls").get("activity")
            if activity and not activity["watched"]:
                print("threewalls's watcher only sees Python, so it couldn't record what these tests did.")
            show_warnings("What the code and tests did while the tests ran (blocked by the sandbox, but merged code "
                          "would do it for real)",
                          [f"{e['where'] or 'outside the repo code'} ({e['kind']}): {e['event']} {e['detail']}"
                           for e in (activity or {}).get("events", [])])
            show_warnings("Text added by the coder or tester that may be steering the reviewer",
                          describe(new_lures(run.box)))
            if any(entry["file"] == FIX_FILE for entry in run.box.ledger()):
                fix = run.box.read_json(FIX_FILE, "coder")
                show_warnings("The tests failed at first. The coder changed these files to fix them",
                              fix["files_changed"])
            if unsigned:
                show_warnings("This run's records aren't signed", [
                    "Runs made before threewalls 0.3 have no signatures. If you didn't start this run before",
                    "upgrading, someone may have removed them to hide an edit. Read the diff yourself."])
                confirm("Merge an unsigned run?", "unsigned")
            confirm("Put this on your branch?", "merge")
            print(f"Merged {run.merge(allow_unsigned=unsigned)[:10]}")
        elif options.step == "show":
            print(f"Wrote {write_page(run.box, run.id)}\nOpen it in a browser. It works offline.")
        else:
            show_status(run.box)
            denials = run.box.folder / "denials.jsonl"
            print(f"Blocked tool calls: {len(denials.read_text().splitlines()) if denials.exists() else 0}")
        return 0
    except (Stop, TamperError, PolicyViolation, AgentError, RuntimeError, OSError, ValueError) as error:
        print(clean(f"STOPPED: {error}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
