"""The steps: plan -> human approves -> build, test, review -> human merges."""
import json
import shutil
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath

from .agent import run_agent
from .handoff import Box, TamperError
from .config import CONFIG_FILE, Config, ConfigError, from_dict, parse
from .flags import flag_diff, flag_imports
from .leaks import scan
from . import lures
from .scope import explain, explain_activity, unrequested, unrequested_activity
from .roles import SPEC, VERDICT, Role, make_roles
from . import sandbox
from .sandbox import run_tests
from .workspace import accepted_changes, apply_changes, export, git, snapshot

SPEC_FILE = "01-spec.json"
FAILED_FILE = "test-results-failed.json"
FIX_FILE = "02-fix.json"
FIX_TASK = ("The tests failed when threewalls ran them in its sandbox. Their real output is in "
            f".pipeline/{FAILED_FILE}. Fix the code so it meets the spec. You can't change the tests: if one "
            "contradicts the spec, leave it and say so under concerns.")


class Stop(Exception):
    """The pipeline refuses to continue, for the reason given."""


def check_shape(value, schema: dict, where: str = "handoff") -> None:
    """Check a handoff against its schema, since a human may have edited it."""
    kind = {"object": dict, "array": list, "string": str}[schema["type"]]
    if not isinstance(value, kind):
        raise Stop(f"{where} should be {schema['type']}")
    if "enum" in schema and value not in schema["enum"]:
        raise Stop(f"{where} should be one of {schema['enum']}")
    if kind is dict:
        if value.keys() != schema["properties"].keys():
            raise Stop(f"{where} should have exactly these fields: {', '.join(schema['properties'])}")
        for name, part in schema["properties"].items():
            check_shape(value[name], part, f"{where}.{name}")
    if kind is list:
        for index, item in enumerate(value):
            check_shape(item, schema["items"], f"{where}[{index}]")


def check_spec(spec: dict, code: str = "src") -> None:
    check_shape(spec, SPEC, "spec")
    if not spec["functions"]:
        raise Stop("spec has no functions to build")
    for function in spec["functions"]:
        path = PurePosixPath(function["file"])
        if path.is_absolute() or ".." in path.parts or PurePosixPath(code) not in path.parents:
            raise Stop(f"spec names a file outside {code}/: {function['file']}")


@contextmanager
def temporary_folder():
    folder = Path(tempfile.mkdtemp(prefix="threewalls-")).resolve()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class Run:
    """One feature going through the pipeline."""

    def __init__(self, repo: Path, run_id: str, agent=run_agent, say=print):
        self.repo, self.id, self.agent, self.say = repo, run_id, agent, say
        self.box = Box(repo / ".pipeline" / run_id)
        self.branch = f"pipeline/{run_id}"

    @property
    def config(self) -> Config:
        """The settings recorded when the run started, protected by the ledger like any handoff."""
        start = self.box.read_json("00-request.json", "human")
        if "config" not in start:
            raise Stop("this run was started by an older threewalls, so start a new one with plan")
        try:
            return from_dict(start["config"])
        except ConfigError as error:
            raise Stop(str(error)) from None

    @property
    def roles(self) -> dict[str, Role]:
        return make_roles(self.config)

    @classmethod
    def start(cls, repo: Path, request: str, **options) -> "Run":
        if problem := sandbox.problem():  # refuse before any agent runs, not after two have
            raise Stop(problem)
        # Everything that can stop a run is checked before its folder exists, so a failed start
        # leaves nothing behind for approve or status to pick up.
        try:
            base = git(repo, "rev-parse", "--verify", "-q", "HEAD")
        except RuntimeError:
            raise Stop("this repo has no commits yet. Commit your files, then plan again: "
                       "agents only see committed files") from None
        try:
            branch = git(repo, "symbolic-ref", "--short", "-q", "HEAD")
        except RuntimeError:
            raise Stop("Git isn't on a branch right now, so there's nowhere to merge. "
                       "Switch to one first, for example: git switch main") from None
        try:
            # Read from the commit, not the folder, so only committed settings count.
            text = git(repo, "show", f"{base}:{CONFIG_FILE}") if git(
                repo, "ls-tree", "--name-only", base, "--", CONFIG_FILE) else None
            config = parse(text)
        except ConfigError as error:
            raise Stop(str(error)) from None
        if problem := sandbox.missing_test_tool(config):
            raise Stop(problem)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        for number in range(1, 100):  # two runs in the same second get -2, -3, ...
            run = cls(repo, stamp if number == 1 else f"{stamp}-{number}", **options)
            try:
                run.box.folder.mkdir(parents=True)
                break
            except FileExistsError:
                continue
        else:
            raise Stop("too many runs started this second")
        exclude = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        exclude.parent.mkdir(exist_ok=True)
        if not exclude.exists() or ".pipeline/" not in exclude.read_text().splitlines():
            with exclude.open("a") as file:
                file.write("\n.pipeline/\n")
        run.box.put("00-request.json", {
            "request": request,
            "base_branch": branch,
            "base_commit": base,
            "config": config.to_dict(),
        }, "human")
        return run

    def require_signed(self) -> None:
        if self.box.unsigned:
            raise Stop("this run was started before threewalls signed its records, so it can't continue. "
                       "Start a new one with plan")

    def plan(self) -> dict:
        self.require_signed()
        start = self.box.read_json("00-request.json", "human")
        spec, _, record = self._step(self.roles["planner"], start["base_commit"], [],
                                     f"The request:\n{start['request']}")
        check_spec(spec, self.config.code)
        self.box.put(SPEC_FILE, spec, "planner", ["00-request.json"], agent=record)
        return spec

    def build(self) -> dict:
        """Coder, then tester, then the real tests, then the reviewer."""
        self.require_signed()
        start = self.box.read_json("00-request.json", "human")
        check_spec(self.box.read_json(SPEC_FILE, "human"), self.config.code)  # stops unless a human approved these bytes
        if problem := sandbox.problem() or sandbox.missing_test_tool(self.config):  # before the coder and tester are paid
            raise Stop(problem)
        with temporary_folder() as folder:
            tree = folder / "tree"
            git(self.repo, "worktree", "prune")
            git(self.repo, "worktree", "add", "-q", "-B", self.branch, str(tree), start["base_commit"])
            try:
                return self._build(tree, start["base_commit"])
            finally:
                git(self.repo, "worktree", "remove", "--force", str(tree))

    def _build(self, tree: Path, base: str) -> dict:
        sources = [SPEC_FILE]
        roles = self.roles
        for role, name, task in ((roles["coder"], "02-changes.json", "Build the spec."),
                                 (roles["tester"], "03-tests.json", "Write the tests.")):
            self._change(tree, role, name, [SPEC_FILE], task, sources)

        commit, results = self._test(tree)
        if not results["passed"] and "command" in results:  # not when the test command couldn't even start
            # One retry. The coder sees threewalls's own test output, never the tester's claims,
            # and can still change only the code folder, so a wrong test can't be "fixed" away.
            self.box.put(FAILED_FILE, {"commit": commit, **results}, "threewalls", list(sources))
            sources.append(FAILED_FILE)
            self.say("  tests failed: the coder gets one try to fix the code")
            self._change(tree, roles["coder"], FIX_FILE, [SPEC_FILE, FAILED_FILE], FIX_TASK, sources, required=False)
            commit, results = self._test(tree)
        self.box.put("test-results.json", {"commit": commit, **results}, "threewalls", list(sources))
        if "command" not in results:  # the tests never started: say why, before paying for a reviewer
            raise Stop(f"the tests couldn't run: {results['output']}")
        diff = git(tree, "diff", "--no-ext-diff", "--no-textconv", "--no-color", base, commit)
        self.box.put("diff.patch", diff + "\n", "threewalls", list(sources))
        # Tests writing temporary files is normal, so only the code's writes count, as in the watcher.
        # Found live in round 13: an honest tester's 32 write_text lines would have blocked the merge.
        tests = self.config.tests.rstrip("/") + "/"
        flags = [f for f in flag_diff(diff) if not (f["kind"] == "writes files" and f["file"].startswith(tests))]

        def read_file(path):
            try:
                return git(tree, "show", f"{commit}:{path}")
            except RuntimeError:
                return None
        flags += flag_imports(diff, read_file, self.config.code)
        self.box.put("flags.json", {"commit": commit, "flags": flags}, "threewalls", ["diff.patch"])
        if found := unrequested(self.box.read_json(SPEC_FILE, "human"), flags):
            self.say(f"  {len(found)} added lines do things the spec never asked for: merge will refuse")
        elif flags:
            self.say(f"  {len(flags)} added lines use the network, run commands, read secrets or write files: shown at merge")

        evidence = sources + ["test-results.json", "diff.patch", "flags.json"]
        verdict, _, record = self._step(roles["reviewer"], commit, evidence, "Review the change and give your verdict.")
        check_shape(verdict, VERDICT, "verdict")
        self.box.put("04-verdict.json", {"commit": commit, **verdict}, "reviewer", evidence, agent=record)
        return verdict

    def _change(self, tree: Path, role: Role, name: str, inputs: list[str], task: str, sources: list[str],
                required: bool = True) -> None:
        """Run the coder or tester, commit what it changed, and record it."""
        answer, changed, record = self._step(role, git(tree, "rev-parse", "HEAD"), inputs, task, tree)
        if changed:
            git(tree, "add", "-f", "--", *changed)
            git(tree, "-c", f"user.name=threewalls {role.name}", "-c", "user.email=threewalls@localhost",
                "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"{role.name}: {self.id}")
        elif required:
            raise Stop(f"the {role.name} changed no files")
        # The file list is what we saw change. The agent's own words are kept apart as claims.
        self.box.put(name, {"files_changed": changed, "commit": git(tree, "rev-parse", "HEAD"),
                            "agent_claims": answer}, role.name, list(sources), agent=record)
        sources.append(name)

    def _test(self, tree: Path) -> tuple[str, dict]:
        commit = git(tree, "rev-parse", "HEAD")
        self.say("  running the tests in the sandbox")
        with temporary_folder() as work:
            export(self.repo, commit, work, self.config.hidden)
            results = run_tests(work, self.config, self.repo)
        if results["tests"] is None:
            self.say(f"  tests {'passed' if results['passed'] else 'FAILED'} (exit code only)")
        else:
            self.say(f"  {results['tests']} tests, {results['failures']} failed")
        return commit, results

    def budget(self, role: Role) -> float:
        """What this agent may spend: what's left under max_cost_usd, or $1 with no limit."""
        cap = self.config.max_cost_usd
        if cap is None:
            return 1.0
        spent = self.box.spent()
        if spent >= cap:
            raise Stop(f"this run has spent ${spent:.2f}, which reaches its limit of ${cap:.2f} (max_cost_usd), "
                       f"so the {role.name} won't start")
        return round(cap - spent, 4)

    def ready_to_merge(self, allow_unsigned: bool = False) -> str:
        """Return the reviewed commit, or raise with the reason it can't merge.

        An unsigned ledger is either from an older version or had its signatures stripped,
        so only a person who has been warned can allow it.
        """
        if self.box.unsigned and not allow_unsigned:
            raise Stop("this run's records aren't signed: it predates signing, or someone removed the signatures")
        self.box.check_chain("04-verdict.json")
        self.box.read(SPEC_FILE, "human")
        start = self.box.read_json("00-request.json", "human")
        verdict = self.box.read_json("04-verdict.json", "reviewer")
        results = self.box.read_json("test-results.json", "threewalls")
        commit = verdict["commit"]
        if not results["passed"] or results["commit"] != commit:
            raise Stop("the tests did not pass on the reviewed commit")
        if verdict["decision"] != "approve" or any(p["severity"] == "blocking" for p in verdict["problems"]):
            raise Stop("the reviewer did not approve this change")
        if any(entry["file"] == "flags.json" for entry in self.box.ledger()):  # runs before round 6 have none
            flags = self.box.read_json("flags.json", "threewalls")["flags"]  # the chain check ties it to this commit
            if found := unrequested(self.box.read_json(SPEC_FILE, "human"), flags):
                raise Stop(explain(found))
        if activity := results.get("activity"):  # what Python code actually did while the tests ran
            if found := unrequested_activity(self.box.read_json(SPEC_FILE, "human"), activity):
                raise Stop(explain_activity(found))
            if activity["watched"] and not activity["complete"]:
                raise Stop("the record of what the tests did was cut short, even though they passed. A test or "
                           "the code may have stopped threewalls's watcher. Read the diff, then build again")
        if git(self.repo, "rev-parse", f"refs/heads/{self.branch}") != commit:
            raise TamperError("the branch changed after it was reviewed")
        if git(self.repo, "symbolic-ref", "--short", "HEAD") != start["base_branch"]:
            raise Stop(f"switch to {start['base_branch']} first")
        if git(self.repo, "rev-parse", "HEAD") != start["base_commit"]:
            raise Stop(f"{start['base_branch']} has moved since the plan was made, so start a new run")
        return commit

    def merge(self, allow_unsigned: bool = False) -> str:
        commit = self.ready_to_merge(allow_unsigned)
        git(self.repo, "merge", "--ff-only", "-q", commit)
        return commit

    def _step(self, role: Role, commit: str, inputs: list[str], task: str, tree: Path | None = None):
        """Run one agent in a throwaway copy and keep only the changes it is allowed to make.

        Returns its answer, the files it changed, and a record of how it worked for the ledger.
        """
        budget = self.budget(role)
        with temporary_folder() as work, temporary_folder() as logs:
            export(self.repo, commit, work, self.config.hidden)
            if found := scan(work):
                listed = "\n  ".join(map(str, found[:10])) + ("\n  ..." if len(found) > 10 else "")
                raise Stop(f"what looks like a secret is in the files the {role.name} would read:\n  {listed}\n"
                           "If it's real: remove it, commit, and change the secret, since Git history keeps it. "
                           "If it's a fake for tests: add threewalls:allow to that line. "
                           "To keep a file from agents entirely: list it under hidden in .threewalls.toml.")
            found = lures.scan(work)  # shown to you at approve and merge; never stops the run
            self.say(f"  {role.name} ({role.model}) is working")
            (work / ".pipeline").mkdir()
            for name in inputs:
                (work / ".pipeline" / name).write_bytes(self.box.read(name))
            before = snapshot(work)
            task = f"Your workspace is {work}\n\n{task}"
            reads, started = logs / "reads.jsonl", time.monotonic()
            answer, cost = self.agent(role, task, work, self.box.folder / "denials.jsonl", budget=budget, reads=reads)
            seconds = round(time.monotonic() - started, 1)
            changed = accepted_changes(work, before, role.write_dir, self.config.hidden)
            if tree:
                apply_changes(work, tree, changed)
            calls = [json.loads(line) for line in reads.read_text().splitlines()] if reads.exists() else []
        self.say(f"  {role.name} finished (${cost:.2f})")
        record = {"model": role.model, "cost_usd": round(float(cost), 4), "seconds": seconds,
                  "read": sorted({c["path"] for c in calls if c["tool"] == "Read"}),
                  "searched": [f"{c['tool']} {c.get('pattern', '')} in {c['path']}" for c in calls
                               if c["tool"] != "Read"][:100],
                  "lures": found[:50]}
        return answer, changed, record
