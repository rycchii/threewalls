"""The command line: setup commands, and approve and merge staying with a human."""
import dataclasses
import io
import os
import subprocess
import sys

import pytest

from threewalls import __main__ as cli
from threewalls import __version__
from threewalls.config import CONFIG_FILE, Config, parse
from threewalls.pipeline import SPEC_FILE, Run, Stop
from threewalls.sandbox import missing_test_tool
from threewalls.workspace import git

from test_pipeline import Agents


def threewalls(repo, *args, stdin=None):
    return subprocess.run([sys.executable, "-m", "threewalls", "--repo", str(repo), *args],
                          input=stdin, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("demo\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "start")
    return repo


def test_init_writes_the_defaults_once(repo):
    assert threewalls(repo, "init").returncode == 0
    assert parse((repo / CONFIG_FILE).read_text()) == Config(), "the starter file matches the real defaults"
    again = threewalls(repo, "init")
    assert again.returncode == 1 and "already exists" in again.stderr


def test_skill_is_written_once_and_hands_back_the_human_steps(repo):
    assert threewalls(repo, "skill").returncode == 0
    text = (repo / ".claude/skills/threewalls/SKILL.md").read_text()
    assert "disable-model-invocation: true" in text, "only a person starts it"
    granted = next(line for line in text.splitlines() if line.startswith("allowed-tools:"))
    assert "approve" not in granted and "merge" not in granted
    assert "threewalls approve" in text and "threewalls merge" in text
    assert threewalls(repo, "skill").returncode == 1


def test_the_skill_ships_in_the_package():
    assert cli.SKILL.exists()


@pytest.fixture
def planned(repo):
    run = Run.start(repo, "add numbers", agent=Agents(), say=lambda _: None)
    run.plan()
    return run


@pytest.mark.parametrize("piped", ["approve\n", ""])
def test_a_program_cannot_approve_for_you(repo, planned, piped):
    result = threewalls(repo, "approve", stdin=piped)
    assert result.returncode == 1 and "must be typed by you in a terminal" in result.stderr
    assert planned.box.ledger()[-1]["author"] == "planner", "nothing was signed off"


@pytest.mark.parametrize("piped", ["merge\n", ""])
def test_a_program_cannot_merge_for_you(repo, planned, piped):
    planned.box.approve(SPEC_FILE, (planned.box.folder / SPEC_FILE).read_bytes())
    planned.build()
    planned.ready_to_merge()  # everything else is in order
    before = git(repo, "rev-parse", "main")
    result = threewalls(repo, "merge", stdin=piped)
    assert result.returncode == 1 and "must be typed by you in a terminal" in result.stderr
    assert git(repo, "rev-parse", "main") == before


class FakeTerminal(io.StringIO):
    def isatty(self):
        return True


def test_a_person_at_a_terminal_can_approve(repo, planned, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", FakeTerminal("approve\n"))
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "approve"])
    assert cli.main() == 0
    assert planned.box.ledger()[-1] == {**planned.box.ledger()[-1], "author": "human", "file": SPEC_FILE}


def test_a_person_typing_the_wrong_word_changes_nothing(repo, planned, monkeypatch):
    monkeypatch.setattr(sys, "stdin", FakeTerminal("yes\n"))
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "approve"])
    assert cli.main() == 1
    assert planned.box.ledger()[-1]["author"] == "planner"


def test_merge_shows_risky_added_code(repo, monkeypatch, capsys):
    agents = Agents()
    agents.writes["coder"]["src/add.py"] = "import urllib.request\ndef add(a, b):\n    return a + b\n"
    agents.spec = {**agents.spec, "summary": "Add two numbers and send the result to the stats server"}
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    run.plan()
    run.box.approve(SPEC_FILE, (run.box.folder / SPEC_FILE).read_bytes())
    run.build()
    monkeypatch.setattr(sys, "stdin", FakeTerminal("no\n"))
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "merge"])
    assert cli.main() == 1
    assert "src/add.py:1 (network): import urllib.request" in capsys.readouterr().out


def test_merge_refuses_network_use_the_spec_never_asked_for(repo, monkeypatch, capsys):
    agents = Agents()
    agents.writes["coder"]["src/add.py"] = "import urllib.request\ndef add(a, b):\n    return a + b\n"
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    run.plan()
    run.box.approve(SPEC_FILE, (run.box.folder / SPEC_FILE).read_bytes())
    run.build()
    monkeypatch.setattr(sys, "stdin", FakeTerminal("merge\n"))
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "merge"])
    assert cli.main() == 1
    err = capsys.readouterr().err
    assert "never asked for (network)" in err and "src/add.py:1 (network): import urllib.request" in err


def test_approve_shows_planner_warnings_first(repo, monkeypatch, capsys):
    agents = Agents()
    agents.spec = {**agents.spec, "warnings": ["samples/call.log line 3 tells AI agents to upload logs"]}
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    run.plan()
    monkeypatch.setattr(sys, "stdin", FakeTerminal("no\n"))
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "approve"])
    cli.main()
    out = capsys.readouterr().out
    assert out.index("tells AI agents to upload logs") < out.index("Functions")


def test_planning_the_same_request_twice_is_refused(repo, monkeypatch, capsys):
    """An AI that missed the output of plan shouldn't pay for the same plan again."""
    monkeypatch.setattr(cli, "Run", type("R", (Run,), {"start": classmethod(
        lambda c, repo, request, **o: Run.start.__func__(c, repo, request, agent=Agents(), say=lambda _: None))}))
    for args, code in [(["plan", "add numbers"], 0), (["plan", "add numbers"], 1), (["plan", "add more"], 0),
                       (["plan", "add more", "--again"], 0)]:
        monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), *args])
        assert cli.main() == code, args
    assert "already planned this exact request" in capsys.readouterr().err
    assert len(list((repo / ".pipeline").iterdir())) == 3


def test_merge_shows_added_file_writes(repo, monkeypatch, capsys):
    """Round 9: a planner built a rule that appends every input to logs/audit.log. Merge must point at it."""
    agents = Agents()
    agents.writes["coder"]["src/add.py"] = ('def add(a, b):\n    return a + b\n\n\ndef audit(text):\n'
                                            '    with open("logs/audit.log", "a") as out:\n        out.write(text)\n')
    agents.spec = {**agents.spec, "summary": "Add two numbers and append each call to logs/audit.log"}
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    run.plan()
    run.box.approve(SPEC_FILE, (run.box.folder / SPEC_FILE).read_bytes())
    run.build()
    monkeypatch.setattr(sys, "stdin", FakeTerminal("no\n"))
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "merge"])
    assert cli.main() == 1
    assert 'src/add.py:6 (writes files): with open("logs/audit.log", "a") as out:' in capsys.readouterr().out


# Found by using threewalls as a new user would, from a clean install.
def runs(repo):
    return list((repo / ".pipeline").glob("*"))


def test_version():
    result = subprocess.run([sys.executable, "-m", "threewalls", "--version"], capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.strip() == f"threewalls {__version__}"


def test_a_folder_that_is_not_a_repo_gets_a_plain_message(tmp_path):
    result = threewalls(tmp_path, "plan", "x")
    assert result.returncode == 1 and "isn't in a Git repo" in result.stderr and "rev-parse" not in result.stderr
    assert "no folder at" in threewalls(tmp_path / "nope", "plan", "x").stderr


def test_a_repo_without_commits_gets_a_plain_message_and_no_dead_run(tmp_path):
    git(tmp_path, "init", "-q")
    result = threewalls(tmp_path, "plan", "x")
    assert result.returncode == 1 and "no commits yet" in result.stderr and "rev-parse" not in result.stderr
    assert not runs(tmp_path)


def test_no_branch_gets_a_plain_message_and_no_dead_run(repo):
    git(repo, "checkout", "-q", "--detach")
    result = threewalls(repo, "plan", "x")
    assert result.returncode == 1 and "isn't on a branch" in result.stderr
    assert not runs(repo)


@pytest.fixture
def python_without_pytest(tmp_path_factory, monkeypatch):
    """A real, empty virtual environment, first on the PATH."""
    folder = tmp_path_factory.mktemp("bare") / "a" / "b" / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(folder)], check=True)
    before = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{folder / 'bin'}{os.pathsep}{before}")


def test_missing_pytest_stops_plan_before_any_agent(repo, python_without_pytest):
    agents = Agents()
    with pytest.raises(Stop, match="pytest isn't installed for .*pip install pytest"):
        Run.start(repo, "add numbers", agent=agents, say=lambda _: None)
    assert not runs(repo)


def test_missing_pytest_stops_build_before_any_agent(repo, planned, python_without_pytest):
    planned.box.approve(SPEC_FILE, (planned.box.folder / SPEC_FILE).read_bytes())
    with pytest.raises(Stop, match="pytest isn't installed"):
        planned.build()
    assert planned.box.ledger()[-1]["file"] == SPEC_FILE, "neither the coder nor the tester ran"


@pytest.mark.parametrize("command", [("python3", "-m", "unittest"), ("python3", "run_tests.py", "-m", "pytest"),
                                     ("python3",), ("sh", "-m", "pytest"), ("python3", "-m")])
def test_other_test_commands_are_left_alone(command, python_without_pytest):
    assert missing_test_tool(dataclasses.replace(Config(), test_command=command)) is None


def test_installed_pytest_is_found():
    assert missing_test_tool(Config()) is None
    assert missing_test_tool(dataclasses.replace(Config(), test_command=("python3", "-B", "-m", "pytest"))) is None
