"""Committed secrets don't reach agents, and hidden files stay hidden.

Every fake key here is assembled at runtime, so this project's own files never
contain text that looks like a real key.
"""
import pytest

from threewalls.config import CONFIG_FILE, ConfigError, parse
from threewalls.leaks import ALLOW, scan
from threewalls.pipeline import Run, Stop
from threewalls.workspace import PolicyViolation, git

from test_pipeline import Agents, plan_and_approve, repo  # noqa: F401  (repo is a fixture)

FAKES = {
    "private key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "AWS access key": "AKIA" + "Z" * 16,
    "GitHub token": "ghp_" + "a1" * 18,
    "Anthropic API key": "sk-" + "ant-" + "x" * 30,
    "OpenAI API key": "sk-" + "proj-" + "Ab1" * 12,
    "Slack token": "xox" + "b-" + "1234567890-abc",
    "Google API key": "AIza" + "B" * 35,
    "Stripe live key": "sk_" + "live_" + "c" * 24,
}


@pytest.mark.parametrize("kind, fake", FAKES.items(), ids=list(FAKES))  # never name tests after keys
def test_each_kind_is_found_without_printing_it(tmp_path, kind, fake):
    (tmp_path / "settings.py").write_text(f"x = 1\nKEY = '{fake}'\n")
    found = scan(tmp_path)
    assert [(f.file, f.line, f.kind) for f in found] == [("settings.py", 2, kind)]
    assert fake not in str(found[0])


@pytest.mark.parametrize("text", [
    "token = os.environ['GITHUB_TOKEN']", "AKIA is how AWS keys start", "sk-short", "# BEGIN PUBLIC KEY",
    "url = 'https://example.com/ghp_docs'", "Bearer FAKE.TOKEN.123",
])
def test_ordinary_code_is_not_flagged(tmp_path, text):
    (tmp_path / "a.py").write_text(text + "\n")
    assert scan(tmp_path) == []


def test_marked_fakes_are_allowed(tmp_path):
    (tmp_path / "fixture.py").write_text(f"KEY = '{FAKES['AWS access key']}'  # {ALLOW}\n")
    assert scan(tmp_path) == []


@pytest.mark.parametrize("name, flagged", [(".env", True), (".env.production", True), (".env.example", False)])
def test_committed_env_files(tmp_path, name, flagged):
    (tmp_path / name).write_text("NAME=value\n")
    assert bool(scan(tmp_path)) is flagged


def test_handoffs_and_binary_files_are_skipped(tmp_path):
    (tmp_path / ".pipeline").mkdir()
    (tmp_path / ".pipeline" / "x.json").write_text(FAKES["AWS access key"])
    (tmp_path / "logo.png").write_bytes(b"\x89PNG\x00\xff" * 100)
    assert scan(tmp_path) == []


def commit(repo, files):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "--", *files)  # only these: the fixture also leaves an uncommitted .env
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "files")


def test_a_committed_key_stops_the_run_before_any_agent_reads_it(repo):
    commit(repo, {"config/settings.py": f"KEY = '{FAKES['GitHub token']}'\n"})
    agents = Agents()
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    with pytest.raises(Stop, match=r"config/settings.py:1 \(GitHub token\)") as stopped:
        run.plan()
    assert not agents.saw, "no agent ran"
    assert FAKES["GitHub token"] not in str(stopped.value)


def test_hidden_files_are_never_copied_or_tested(repo):
    commit(repo, {CONFIG_FILE: 'hidden = ["config/prod.yaml", "keys/*"]\n',
                  "config/prod.yaml": f"key: {FAKES['Stripe live key']}\n",
                  "keys/deep/a.pem": FAKES["private key"] + "\n", "config/dev.yaml": "debug: true\n"})
    agents = Agents()
    agents.writes["tester"]["tests/test_hidden.py"] = (
        "import os\ndef test_hidden(): assert not os.path.exists('config/prod.yaml')\n"
        "def test_add():\n    from add import add\n    assert add(1, 2) == 3\n")
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    run.build()
    for files in agents.saw.values():
        assert "config/dev.yaml" in files
        assert not {"config/prod.yaml", "keys/deep/a.pem"} & files
    assert run.box.read_json("test-results.json")["passed"], "the tests' copy has no hidden files either"


@pytest.mark.parametrize("path", ["config/prod.yaml", "keys/new.pem"])
def test_agents_cannot_create_or_overwrite_hidden_files(repo, path):
    commit(repo, {CONFIG_FILE: 'code = "config"\nhidden = ["config/prod.yaml", "keys/*"]\n'})
    agents = Agents()
    agents.writes["coder"] = {path: "replaced"}
    if path.startswith("keys/"):
        commit(repo, {CONFIG_FILE: 'code = "keys"\nhidden = ["keys/new.pem"]\n'})
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    agents.spec = {**agents.spec, "functions": [{**agents.spec["functions"][0], "file": f"{run.config.code}/x.py"}]}
    plan_and_approve(run)
    with pytest.raises(PolicyViolation, match="hidden file"):
        run.build()


@pytest.mark.parametrize("value", ['"a.txt"', '["/etc/passwd"]', '["../x"]', '[""]', "[5]"])
def test_bad_hidden_lists_are_refused(value):
    with pytest.raises(ConfigError):
        parse(f"hidden = {value}")
