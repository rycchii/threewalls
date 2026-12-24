"""Per-repo settings, so threewalls fits projects that aren't Python with src/ and tests/.

A repo can commit a .threewalls.toml. It is read from the commit the run starts
from, never from the working folder, so uncommitted edits can't change the rules
mid-run. With no file, the Python defaults below apply.
"""
import tomllib
from fnmatch import fnmatchcase
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath

CONFIG_FILE = ".threewalls.toml"
RESERVED = (".git", ".pipeline", ".claude", CONFIG_FILE)
ROLES = ("planner", "coder", "tester", "reviewer")
DEFAULT_MODELS = {"planner": "claude-opus-4-8", "coder": "claude-sonnet-4-6",
                  "tester": "claude-sonnet-4-6", "reviewer": "claude-opus-4-8"}


class ConfigError(Exception):
    """The repo's .threewalls.toml can't be used."""


@dataclass(frozen=True)
class Config:
    language: str = "Python"
    code: str = "src"      # the only folder the coder may change
    tests: str = "tests"   # the only folder the tester may change
    # The first word is looked up on your PATH, so "python3" means your project's
    # Python, not the one threewalls is installed in. Placeholders: {code} and {tests}
    # the folders, {junit} a path for a JUnit XML report, {json} a path for a Jest-style
    # JSON report (Jest --json, vitest --reporter=json). A report is optional and gives real counts.
    test_command: tuple[str, ...] = ("python3", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                     "--junitxml={junit}", "{tests}")
    test_hint: str = "Use pytest. The code folder is on the import path."
    # Files no agent may see, create or change, like "config/prod.yaml" or "secrets/*".
    # Patterns match the whole path; "*" also matches across folders.
    hidden: tuple[str, ...] = ()
    # Folders taken from your working folder, not the commit, that the test run may read
    # but not change, like "node_modules". The sandbox has no network, so install first.
    dependencies: tuple[str, ...] = ()
    models: dict = field(default_factory=lambda: dict(DEFAULT_MODELS))
    # Stop before an agent starts once a run has spent this many dollars. None: no limit.
    max_cost_usd: float | None = None

    def to_dict(self) -> dict:
        return {**asdict(self), "test_command": list(self.test_command), "hidden": list(self.hidden),
                "dependencies": list(self.dependencies)}


STARTER = """# threewalls settings. Commit this file: runs only read the committed version.
# Every setting is optional. These are the defaults.

language = "Python"
code = "src"     # the only folder the coder may change
tests = "tests"  # the only folder the tester may change

# Runs in a sandbox with no network. The first word is found on your PATH.
# {code}, {tests}, {junit} (a JUnit XML report path) and {json} (a Jest-style JSON
# report path, for Jest --json or vitest --reporter=json) are filled in.
test_command = ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml={junit}", "{tests}"]
test_hint = "Use pytest. The code folder is on the import path."

# Files no agent may see, create or change. "*" also matches across folders.
hidden = []

# Installed folders the tests may read but not change, taken from your working folder.
# For a JavaScript project: dependencies = ["node_modules"]
dependencies = []

# Stop a run before an agent starts once it has spent this many dollars, and give
# each agent only what's left. Agents can overshoot their limit a little.
# max_cost_usd = 5.0

[models]
planner = "claude-opus-4-8"
coder = "claude-sonnet-4-6"
tester = "claude-sonnet-4-6"
reviewer = "claude-opus-4-8"
"""


def parse(text: str | None) -> Config:
    if text is None:
        return Config()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{CONFIG_FILE} is not valid TOML: {error}") from None
    return from_dict(data)


def from_dict(data: dict) -> Config:
    known = set(Config.__dataclass_fields__)
    if unknown := set(data) - known:
        raise ConfigError(f"unknown settings in {CONFIG_FILE}: {', '.join(sorted(unknown))}")
    for name in ("language", "code", "tests", "test_hint"):
        if name in data and not (isinstance(data[name], str) and data[name].strip()):
            raise ConfigError(f"{name} must be non-empty text")
    command = data.get("test_command", Config.test_command)
    if not (isinstance(command, (list, tuple)) and command and all(isinstance(p, str) and p for p in command)):
        raise ConfigError("test_command must be a non-empty list of text, like [\"npm\", \"test\"]")
    hidden = data.get("hidden", ())
    if not isinstance(hidden, (list, tuple)) or not all(
            isinstance(p, str) and p.strip() and not p.startswith("/") and ".." not in p.split("/") for p in hidden):
        raise ConfigError("hidden must be a list of paths inside the repo, like [\"config/prod.yaml\"]")
    dependencies = data.get("dependencies", ())
    if not isinstance(dependencies, (list, tuple)) or not all(isinstance(d, str) for d in dependencies):
        raise ConfigError("dependencies must be a list of folders, like [\"node_modules\"]")
    models = data.get("models", {})
    if not isinstance(models, dict) or set(models) - set(ROLES) or not all(
            isinstance(m, str) and m for m in models.values()):
        raise ConfigError(f"models may only set {', '.join(ROLES)}, each to a model name")

    cap = data.get("max_cost_usd")
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0):
        raise ConfigError("max_cost_usd must be a number of dollars above 0, like 5.0")
    config = Config(**{**data, "test_command": tuple(command), "hidden": tuple(hidden),
                       "dependencies": tuple(dependencies),
                       "models": {**DEFAULT_MODELS, **models}})
    code, tests = folder(config.code, "code"), folder(config.tests, "tests")
    if code == tests or code in tests.parents or tests in code.parents:
        raise ConfigError("code and tests must be separate folders, neither inside the other")
    for name in config.dependencies:
        dependency = folder(name, "each dependency")
        if any(dependency == f or dependency in f.parents or f in dependency.parents for f in (code, tests)):
            raise ConfigError(f"dependency {name!r} overlaps the code or tests folder")
        if any(fnmatchcase(name, p) or p.startswith(f"{name}/") or fnmatchcase(f"{name}/x", p) for p in hidden):
            raise ConfigError(f"dependency {name!r} holds files listed in hidden")
    return config


def folder(value: str, name: str) -> PurePosixPath:
    """A role's folder must be a plain relative path that can't cover protected files."""
    path = PurePosixPath(value)
    if (path.is_absolute() or "\\" in value or not path.parts or path.parts == (".",)
            or ".." in path.parts or str(path) != value.rstrip("/")):
        raise ConfigError(f"{name} must be a plain folder path inside the repo, like \"src\": {value!r}")
    if path.parts[0] in RESERVED:
        raise ConfigError(f"{name} may not be {path.parts[0]}")
    return path
