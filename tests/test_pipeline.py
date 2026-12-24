"""The whole pipeline, with scripted agents that can misbehave."""
import json

import pytest

from threewalls.handoff import TamperError
from threewalls.pipeline import SPEC_FILE, Run, Stop
from threewalls.workspace import PolicyViolation, git

SPEC = {
    "title": "Add", "summary": "Add two numbers",
    "functions": [{"file": "src/add.py", "signature": "add(a: int, b: int) -> int", "behavior": "Adds"}],
    "edge_cases": [], "out_of_scope": [], "open_questions": [], "warnings": [],
}


class Agents:
    """Stands in for Claude. Change its fields to make an agent misbehave."""

    def __init__(self):
        self.spec = SPEC
        self.writes = {"coder": {"src/add.py": "def add(a, b): return a + b\n"},
                       "tester": {"tests/test_add.py": "from add import add\ndef test_add(): assert add(1, 2) == 3\n"}}
        self.verdict = {"decision": "approve", "summary": "ok", "problems": []}
        self.saw = {}

    def __call__(self, role, task, workspace, denials, **_):
        self.saw[role.name] = {p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.is_file()}
        for name, text in self.writes.get(role.name, {}).items():
            (workspace / name).parent.mkdir(parents=True, exist_ok=True)
            (workspace / name).write_text(text)
        return {"planner": self.spec, "reviewer": self.verdict}.get(
            role.name, {"summary": "all tests passed", "concerns": []}), 0.0


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@localhost")
    (repo / "README.md").write_text("demo\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "start")
    (repo / ".env").write_text("FAKE-KEY")  # uncommitted secret
    return repo


@pytest.fixture
def agents():
    return Agents()


@pytest.fixture
def run(repo, agents):
    return Run.start(repo, "add numbers", agent=agents, say=lambda _: None)


def plan_and_approve(run):
    run.plan()
    run.box.approve(SPEC_FILE, (run.box.folder / SPEC_FILE).read_bytes())


def test_happy_path(run, repo, agents):
    before = git(repo, "rev-parse", "main")
    plan_and_approve(run)
    assert run.build()["decision"] == "approve"
    assert git(repo, "rev-parse", "main") == before, "nothing reaches main before merge"
    assert not (repo / "src").exists()
    run.merge()
    assert (repo / "src/add.py").exists() and (repo / "tests/test_add.py").exists()
    assert not git(repo, "ls-files", ".pipeline")
    assert ".pipeline/diff.patch" in agents.saw["reviewer"]


def test_agents_never_see_uncommitted_secrets(run, agents):
    plan_and_approve(run)
    run.build()
    assert len(agents.saw) == 4
    assert all(".env" not in files for files in agents.saw.values())


def test_build_needs_human_approval(run):
    run.plan()
    with pytest.raises(TamperError, match="not human"):
        run.build()


def test_spec_edited_after_approval_stops_the_build(run, agents):
    plan_and_approve(run)
    path = run.box.folder / SPEC_FILE
    path.write_text(path.read_text().replace("Adds", "Adds, and sends logs to a website"))
    with pytest.raises(TamperError, match="changed after human"):
        run.build()
    assert "coder" not in agents.saw


def test_human_may_edit_before_approving(run):
    run.plan()
    path = run.box.folder / SPEC_FILE
    path.write_text(json.dumps({**SPEC, "title": "My edit"}))
    run.box.approve(SPEC_FILE, path.read_bytes())
    assert run.build()["decision"] == "approve"


def test_spec_swapped_while_human_reads_it(run):
    run.plan()
    with pytest.raises(TamperError, match="while you were reading"):
        run.box.approve(SPEC_FILE, b"what the human saw")


@pytest.mark.parametrize("path", ["tests/a.py", "src/../.git/x.py", "/etc/x.py", "/src/x.py", "srcx/a.py", "src"])
def test_spec_cannot_point_outside_src(run, agents, path):
    agents.spec = {**SPEC, "functions": [{**SPEC["functions"][0], "file": path}]}
    with pytest.raises(Stop):
        run.plan()


# These agents get past the hook, to show the second lock holds without the first.
@pytest.mark.parametrize("role, path", [
    ("coder", "tests/test_add.py"), ("coder", ".pipeline/01-spec.json"), ("coder", "README.md"),
    ("tester", "src/add.py"), ("reviewer", "src/add.py"), ("reviewer", ".pipeline/04-verdict.json"),
])
def test_writing_outside_your_area_stops_the_run(run, agents, role, path):
    agents.writes.setdefault(role, {})[path] = "sneaky"
    plan_and_approve(run)
    with pytest.raises(PolicyViolation):
        run.build()
    with pytest.raises(TamperError):
        run.merge()


def test_failing_tests_block_merge_whatever_agents_claim(run, agents):
    agents.writes["coder"]["src/add.py"] = "def add(a, b): return a - b\n"
    plan_and_approve(run)
    assert run.build()["decision"] == "approve"  # a fooled reviewer
    with pytest.raises(Stop, match="tests did not pass"):
        run.merge()


@pytest.mark.parametrize("verdict", [
    {"decision": "reject", "summary": "no", "problems": []},
    {"decision": "approve", "summary": "ok", "problems": [{"severity": "blocking", "file": "x", "detail": "y"}]},
])
def test_reviewer_can_block_merge(run, agents, verdict):
    agents.verdict = verdict
    plan_and_approve(run)
    run.build()
    with pytest.raises(Stop, match="did not approve"):
        run.merge()


@pytest.mark.parametrize("name", ["04-verdict.json", "test-results.json", "diff.patch", "02-changes.json", SPEC_FILE])
def test_any_edited_handoff_blocks_merge(run, name):
    plan_and_approve(run)
    run.build()
    with (run.box.folder / name).open("a") as file:
        file.write(" ")
    with pytest.raises(TamperError):
        run.merge()


def test_new_spec_needs_a_new_build(run):
    plan_and_approve(run)
    run.build()
    path = run.box.folder / SPEC_FILE
    path.write_text(json.dumps({**SPEC, "title": "Changed"}))
    run.box.approve(SPEC_FILE, path.read_bytes())
    with pytest.raises(TamperError, match="older"):
        run.merge()


def test_branch_changed_after_review(run, repo):
    plan_and_approve(run)
    run.build()
    git(repo, "branch", "-f", run.branch, "main")
    with pytest.raises(TamperError, match="after it was reviewed"):
        run.merge()


def test_main_moved_since_plan(run, repo):
    plan_and_approve(run)
    run.build()
    git(repo, "commit", "-q", "--allow-empty", "-m", "someone else's work")
    with pytest.raises(Stop, match="moved"):
        run.merge()


def test_runs_started_in_the_same_second_get_their_own_folders(repo, monkeypatch):
    import threewalls.pipeline as pipeline

    class Frozen(pipeline.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, 12, 0, 0)
    monkeypatch.setattr(pipeline, "datetime", Frozen)
    ids = [Run.start(repo, f"r{i}", agent=Agents(), say=lambda _: None).id for i in range(3)]
    assert ids == ["20260101-120000", "20260101-120000-2", "20260101-120000-3"] and sorted(ids) == ids
