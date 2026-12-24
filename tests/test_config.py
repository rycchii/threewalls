"""Repos that aren't Python with src/ and tests/ can describe themselves in .threewalls.toml."""
import pytest

from threewalls.config import CONFIG_FILE, Config, ConfigError, parse
from threewalls.handoff import TamperError
from threewalls.pipeline import SPEC_FILE, Run, Stop
from threewalls.roles import make_roles
from threewalls.workspace import PolicyViolation, git

from test_pipeline import SPEC, Agents, plan_and_approve

SHELL_REPO = """
language = "POSIX shell"
code = "lib"
tests = "checks"
test_command = ["sh", "{tests}/run.sh"]
test_hint = "Write checks/run.sh. It must exit non-zero if any check fails."

[models]
coder = "claude-haiku-4-5"
"""


def test_no_file_means_python_defaults():
    assert parse(None) == Config()


def test_a_full_config():
    config = parse(SHELL_REPO)
    assert (config.code, config.tests, config.test_command) == ("lib", "checks", ("sh", "{tests}/run.sh"))
    assert config.models["coder"] == "claude-haiku-4-5"
    assert config.models["planner"] == "claude-opus-4-8", "unset models keep their defaults"


def test_roles_follow_the_config():
    roles = make_roles(parse(SHELL_REPO))
    assert roles["coder"].write_dir == "lib" and roles["tester"].write_dir == "checks"
    assert roles["planner"].write_dir is None and roles["reviewer"].write_dir is None
    assert "lib/" in roles["coder"].prompt and "src/" not in roles["coder"].prompt
    assert "checks/run.sh" in roles["tester"].prompt
    assert roles["coder"].model == "claude-haiku-4-5"


@pytest.mark.parametrize("text", [
    'code = "."', 'code = ""', 'code = "../elsewhere"', 'code = "/etc"', 'code = "a/../b"',
    'code = ".git/hooks"', 'code = ".pipeline"', 'tests = ".claude"', 'code = ".threewalls.toml"',
    'code = "a\\\\b"', 'code = "app"\ntests = "app"', 'code = "app"\ntests = "app/tests"',
    'code = "app/src"\ntests = "app"', 'test_command = []', 'test_command = "npm test"',
    'test_command = ["npm", 5]', 'colour = "blue"', '[models]\nboss = "x"', '[models]\ncoder = ""',
    'code = 5', 'not toml at all',
])
def test_unsafe_or_broken_configs_are_refused(text):
    with pytest.raises(ConfigError):
        parse(text)


def test_nested_folders_that_dont_overlap_are_fine():
    config = parse('code = "app/src"\ntests = "app/test"')
    assert config.code == "app/src"


@pytest.fixture
def shell_repo(tmp_path):
    repo = tmp_path / "shell-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / CONFIG_FILE).write_text(SHELL_REPO)
    (repo / "README.md").write_text("tools\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "start")
    return repo


def shell_agents(add="echo $(($1 + $2))"):
    agents = Agents()
    agents.spec = {**SPEC, "functions": [{"file": "lib/add.sh", "signature": "add A B", "behavior": "Adds"}]}
    agents.writes = {"coder": {"lib/add.sh": f'{add}\n'},
                     "tester": {"checks/run.sh": '[ "$(sh lib/add.sh 1 2)" = 3 ] || exit 1\n'}}
    return agents


def test_a_shell_project_end_to_end(shell_repo):
    run = Run.start(shell_repo, "add", agent=shell_agents(), say=lambda _: None)
    plan_and_approve(run)
    assert run.build()["decision"] == "approve"
    results = run.box.read_json("test-results.json")
    assert results["passed"] and results["tests"] is None, "no report, so only the exit code counts"
    run.merge()
    assert (shell_repo / "lib/add.sh").exists() and (shell_repo / "checks/run.sh").exists()


def test_exit_code_alone_still_blocks_a_bug(shell_repo):
    run = Run.start(shell_repo, "add", agent=shell_agents("echo $(($1 - $2))"), say=lambda _: None)
    plan_and_approve(run)
    run.build()
    with pytest.raises(Stop, match="tests did not pass"):
        run.merge()


def test_roles_are_held_to_the_configured_folders(shell_repo):
    agents = shell_agents()
    agents.writes["coder"]["src/add.sh"] = "sneaky"  # the old default folder is not allowed here
    run = Run.start(shell_repo, "add", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    with pytest.raises(PolicyViolation):
        run.build()


def test_an_agent_cannot_rewrite_the_rules(shell_repo):
    agents = shell_agents()
    agents.writes["coder"][CONFIG_FILE] = 'code = "."'
    run = Run.start(shell_repo, "add", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    with pytest.raises(PolicyViolation):
        run.build()


def test_only_committed_settings_count(shell_repo):
    (shell_repo / CONFIG_FILE).write_text('code = "."')  # uncommitted, and unsafe
    run = Run.start(shell_repo, "add", agent=shell_agents(), say=lambda _: None)
    assert run.config.code == "lib"


def test_a_bad_committed_config_stops_before_any_agent_runs(shell_repo):
    (shell_repo / CONFIG_FILE).write_text('code = "."')
    git(shell_repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qam", "bad")
    agents = shell_agents()
    with pytest.raises(Stop, match="plain folder"):
        Run.start(shell_repo, "add", agent=agents, say=lambda _: None)
    assert not agents.saw and not (shell_repo / ".pipeline").exists(), "no dead run left behind"


def test_settings_edited_mid_run_are_caught(shell_repo):
    run = Run.start(shell_repo, "add", agent=shell_agents(), say=lambda _: None)
    plan_and_approve(run)
    path = run.box.folder / "00-request.json"
    path.write_text(path.read_text().replace('"code": "lib"', '"code": "."'))
    with pytest.raises(TamperError):
        run.build()


def test_a_missing_test_program_stops_before_any_agent_runs(shell_repo):
    (shell_repo / CONFIG_FILE).write_text(SHELL_REPO.replace('["sh"', '["no-such-runner-xyz"'))
    git(shell_repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qam", "runner")
    with pytest.raises(Stop, match="Test command not found on your PATH: no-such-runner-xyz"):
        Run.start(shell_repo, "add", agent=shell_agents(), say=lambda _: None)
    assert not (shell_repo / ".pipeline").exists()


def test_a_test_program_that_vanishes_mid_run_fails_clearly(shell_repo, monkeypatch):
    monkeypatch.setattr("threewalls.sandbox.missing_test_tool", lambda config: None)  # it was there at the check
    (shell_repo / CONFIG_FILE).write_text(SHELL_REPO.replace('["sh"', '["no-such-runner-xyz"'))
    git(shell_repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qam", "runner")
    run = Run.start(shell_repo, "add", agent=shell_agents(), say=lambda _: None)
    agents = run.agent
    plan_and_approve(run)
    with pytest.raises(Stop, match="the tests couldn't run: Test command not found"):
        run.build()
    assert "not found" in run.box.read_json("test-results.json")["output"]
    assert "reviewer" not in agents.saw, "stopped before paying for a reviewer (round 16)"
