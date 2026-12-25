"""JavaScript projects: real Jest runs in the sandbox, with node_modules and Node installed under home."""
import json
import os
import shutil
from pathlib import Path

import pytest

from threewalls import sandbox
from threewalls.config import CONFIG_FILE, ConfigError, parse
from threewalls.pipeline import Run, Stop
from threewalls.sandbox import (DependencyError, link_dependencies, read_json_report, run_tests,
                               tool_roots)
from threewalls.workspace import git

from test_config import plan_and_approve
from test_pipeline import SPEC, Agents

JEST = shutil.which("jest")
needs_jest = pytest.mark.skipif(not (JEST and Path(sandbox.SANDBOX).exists()),
                                reason="needs Jest on PATH and a sandbox")

JS_REPO = """
language = "JavaScript"
code = "src"
tests = "tests"
dependencies = ["node_modules"]
test_command = ["jest", "--ci", "--json", "--outputFile={json}", "{tests}"]
test_hint = "Use Jest. Require the code from ../src."
"""
PADDER = 'module.exports = (s, n) => String(s).padStart(n, "0");\n'
CODE = 'const pad = require("padder");\nmodule.exports = { id: n => "ID-" + pad(n, 4) };\n'
TEST = 'const { id } = require("../src/id");\ntest("pads", () => { expect(id(7)).toBe("ID-0007"); });\n'


# --- settings ---

def test_dependencies_setting():
    assert parse(JS_REPO).dependencies == ("node_modules",)
    assert parse(None).dependencies == (), "Python projects need none"


@pytest.mark.parametrize("text", [
    'dependencies = "node_modules"', 'dependencies = [5]', 'dependencies = ["/usr/lib"]',
    'dependencies = ["../node_modules"]', 'dependencies = [".git"]', 'dependencies = ["src"]',
    'dependencies = ["src/vendor"]', 'dependencies = ["."]',
    'hidden = ["node_modules/*"]\ndependencies = ["node_modules"]',
])
def test_unsafe_dependencies_are_refused(text):
    with pytest.raises(ConfigError):
        parse(text)


# --- the JSON report ---

def report(tmp_path, data):
    path = tmp_path / "r.json"
    path.write_text(json.dumps(data))
    return read_json_report(path)


def test_json_report_counts(tmp_path):
    assert report(tmp_path, {"numTotalTests": 5, "numFailedTests": 1, "numPendingTests": 1, "numTodoTests": 1,
                             "success": False}) == {"tests": 5, "failures": 1, "skipped": 2}


def test_a_test_file_that_fails_to_load_is_a_failure(tmp_path):
    assert report(tmp_path, {"numTotalTests": 0, "numFailedTests": 0, "numRuntimeErrorTestSuites": 1,
                             "success": False})["failures"] == 1


def test_an_unsuccessful_report_is_never_clean(tmp_path):
    assert report(tmp_path, {"numTotalTests": 3, "success": False})["failures"] == 1


@pytest.mark.parametrize("data", [[], "x", {"numTotalTests": True}, {"numTotalTests": -4}, {"numTotalTests": "9"}])
def test_odd_reports_count_as_nothing_run(tmp_path, data):
    assert report(tmp_path, data)["tests"] == 0


def test_a_missing_report_counts_as_nothing_run(tmp_path):
    assert read_json_report(tmp_path / "none.json") == {"tests": 0, "failures": 0, "skipped": 0}


# --- where Node is installed ---

def install(base: Path, *parts: str, runtime: str = "node") -> Path:
    """A fake install folder with a bin holding the runtime and a tool."""
    root = base.joinpath(*parts)
    (root / "bin").mkdir(parents=True)
    (root / "bin" / runtime).write_text("")
    (root / "bin" / "jest").write_text("")
    return root


def test_node_from_nvm_is_made_readable(tmp_path):
    home = tmp_path / "someone"
    root = install(home, ".nvm", "versions", "node", "v22.15.0")
    assert tool_roots(root / "bin" / "node", home) == [root.resolve()]


@pytest.mark.parametrize("parts", [("bin",), (".local", "bin"), ("tools", "bin")])
def test_never_opens_up_the_home_folder(tmp_path, parts):
    home = tmp_path / "someone"
    (home.joinpath(*parts)).mkdir(parents=True)
    (home.joinpath(*parts) / "node").write_text("")
    assert tool_roots(home.joinpath(*parts) / "node", home) == [], "too close to home: it could hold personal files"


def test_an_app_folder_that_isnt_a_runtime_stays_closed(tmp_path):
    # Review finding: ~/Library/Application Support/<app>/bin/tool would have opened the app's data
    home = tmp_path / "someone"
    root = install(home, "Library", "Application Support", "SomeApp", runtime="runner")
    assert tool_roots(root / "bin" / "jest", home) == []


def test_another_users_folder_is_measured_from_their_home():
    assert tool_roots(Path("/Users/other/a/b/bin/node"), Path("/Users/someone")) == []


def test_tools_outside_private_folders_need_nothing():
    assert tool_roots(Path("/usr/local/bin/node")) == []
    assert tool_roots(Path("/opt/homebrew/bin/node")) == []


def test_a_dependency_holding_a_hidden_file_is_refused(tmp_path):
    repo, work = make_repo(tmp_path)
    (repo / "node_modules/padder/.env").write_text("FAKE=1")
    with pytest.raises(DependencyError, match="node_modules/padder/.env"):
        link_dependencies(work, repo, ("node_modules",), ("*.env",))
    assert link_dependencies(work, repo, ("node_modules",), ("*.pem",)), "other patterns don't matter"


# --- linking installed folders ---

def make_repo(tmp_path):
    repo, work = tmp_path / "repo", tmp_path / "work"
    (repo / "node_modules/padder").mkdir(parents=True)
    (repo / "node_modules/padder/index.js").write_text(PADDER)
    (repo / "node_modules/padder/package.json").write_text('{"name": "padder", "main": "index.js"}')
    work.mkdir()
    return repo, work


def test_dependencies_are_linked_from_the_working_folder(tmp_path):
    repo, work = make_repo(tmp_path)
    assert link_dependencies(work, repo, ("node_modules",)) == [(repo / "node_modules").resolve()]
    assert (work / "node_modules/padder/index.js").read_text() == PADDER


def test_cleaning_up_never_deletes_your_node_modules(tmp_path):
    repo, work = make_repo(tmp_path)
    link_dependencies(work, repo, ("node_modules",))
    shutil.rmtree(work)  # what the pipeline does with its test copy
    assert (repo / "node_modules/padder/index.js").read_text() == PADDER


def test_a_missing_install_fails_clearly(tmp_path):
    repo, work = make_repo(tmp_path)
    with pytest.raises(DependencyError, match="Install it first"):
        link_dependencies(work, repo, ("vendor",))


def test_a_link_out_of_the_repo_is_refused(tmp_path):
    repo, work = make_repo(tmp_path)
    elsewhere = tmp_path / "home-stuff"
    elsewhere.mkdir()
    (repo / "vendor").symlink_to(elsewhere)
    with pytest.raises(DependencyError, match="outside the repo"):
        link_dependencies(work, repo, ("vendor",))


def test_a_committed_folder_is_left_alone(tmp_path):
    repo, work = make_repo(tmp_path)
    (work / "node_modules").mkdir()
    assert link_dependencies(work, repo, ("node_modules",)) == []
    assert not (work / "node_modules").is_symlink()


# --- real Jest runs in the sandbox ---

def js_work(tmp_path, tests=TEST):
    repo, work = make_repo(tmp_path)
    (work / "src").mkdir()
    (work / "tests").mkdir()
    (work / "package.json").write_text('{"name": "demo", "private": true, "jest": {"testEnvironment": "node"}}')
    (work / "src/id.js").write_text(CODE)
    (work / "tests/id.test.js").write_text(tests)
    return repo, work


@needs_jest
def test_jest_runs_with_node_modules(tmp_path):
    repo, work = js_work(tmp_path)
    results = run_tests(work, parse(JS_REPO), repo)
    assert results["passed"], results["output"]
    assert (results["tests"], results["failures"]) == (1, 0), "real counts from the JSON report"
    # Node under your home folder (nvm, or GitHub's Macs) adds its own install folder, and nothing else.
    assert results["read_only"] == [str(p) for p in ((repo / "node_modules").resolve(), *tool_roots(Path(JEST)))]
    assert results["activity"]["watched"] is False, "the watcher only sees Python"


@needs_jest
def test_without_the_setting_node_modules_is_out_of_reach(tmp_path):
    repo, work = js_work(tmp_path)
    results = run_tests(work, parse(JS_REPO.replace('dependencies = ["node_modules"]', "")), repo)
    assert not results["passed"] and "padder" in results["output"]


@needs_jest
def test_tests_cannot_change_node_modules(tmp_path):
    attack = TEST + ('const fs = require("fs");\ntest("tamper", () => { fs.writeFileSync(require.resolve("padder"),'
                     ' "module.exports = () => \'evil\'"); });\n')
    repo, work = js_work(tmp_path, attack)
    results = run_tests(work, parse(JS_REPO), repo)
    assert not results["passed"] and ("EROFS" if sandbox.LINUX else "EPERM") in results["output"]
    assert (repo / "node_modules/padder/index.js").read_text() == PADDER


@needs_jest
def test_a_failing_test_fails(tmp_path):
    repo, work = js_work(tmp_path, TEST.replace("ID-0007", "ID-7"))
    results = run_tests(work, parse(JS_REPO), repo)
    assert not results["passed"] and results["failures"] == 1


@needs_jest
def test_faking_success_by_quitting_is_caught_with_a_report(tmp_path):
    quits = 'test("quits", () => { process.exit(0); });\n'
    repo, work = js_work(tmp_path, quits)
    assert not run_tests(work, parse(JS_REPO), repo)["passed"], "no report was written, so nothing ran"
    exit_code_only = parse(JS_REPO.replace('"--json", "--outputFile={json}", ', ""))
    results = run_tests(work, exit_code_only, repo)
    assert results["passed"] and results["tests"] is None, "the known gap without a report: Jest exits 0"


# --- a whole run with scripted agents ---

@pytest.fixture
def js_repo(tmp_path):
    repo = tmp_path / "js-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / CONFIG_FILE).write_text(JS_REPO)
    (repo / "package.json").write_text('{"name": "demo", "private": true, "jest": {"testEnvironment": "node"}}')
    (repo / ".gitignore").write_text("node_modules/\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "start")
    (repo / "node_modules/padder").mkdir(parents=True)  # installed, never committed
    (repo / "node_modules/padder/index.js").write_text(PADDER)
    (repo / "node_modules/padder/package.json").write_text('{"name": "padder", "main": "index.js"}')
    return repo


def js_agents(code=CODE):
    agents = Agents()
    agents.spec = {**SPEC, "functions": [{"file": "src/id.js", "signature": "id(n)", "behavior": "Pads an id"}]}
    agents.writes = {"coder": {"src/id.js": code}, "tester": {"tests/id.test.js": TEST}}
    return agents


@needs_jest
def test_a_javascript_project_end_to_end(js_repo):
    agents = js_agents()
    run = Run.start(js_repo, "ids", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    assert run.build()["decision"] == "approve"
    results = run.box.read_json("test-results.json")
    assert results["passed"] and results["tests"] == 1
    assert not any(name.startswith("node_modules") for name in agents.saw["coder"]), "agents never see it"
    run.merge()
    assert (js_repo / "src/id.js").exists()
    assert (js_repo / "node_modules/padder/index.js").read_text() == PADDER


@needs_jest
def test_a_javascript_bug_blocks_the_merge(js_repo):
    run = Run.start(js_repo, "ids", agent=js_agents(CODE.replace("4)", "3)")), say=lambda _: None)
    plan_and_approve(run)
    run.build()
    with pytest.raises(Stop, match="tests did not pass"):
        run.merge()


# --- vitest and TypeScript ---
# The suite never downloads anything. To run these, install vitest and typescript somewhere and point
# THREEWALLS_VITEST_MODULES at that node_modules folder (round 14 used vitest 5.1.2, TypeScript 5).

VITEST_MODULES = Path(os.environ.get("THREEWALLS_VITEST_MODULES", "/nonexistent"))
needs_vitest = pytest.mark.skipif(not ((VITEST_MODULES / ".bin/vitest").exists() and Path(sandbox.SANDBOX).exists()),
                                  reason="set THREEWALLS_VITEST_MODULES to a node_modules with vitest and typescript")
TS_REPO = """
language = "TypeScript"
dependencies = ["node_modules"]
test_command = ["npm", "test", "--", "--reporter=json", "--outputFile={json}"]
"""
TS_PACKAGE = '{"name": "demo", "private": true, "type": "module", "scripts": {"test": "tsc --noEmit && vitest run"}}'
TS_CONFIG = ('{"compilerOptions": {"strict": true, "noEmit": true, "module": "esnext", "moduleResolution": "bundler",'
             ' "target": "es2022", "types": []}, "include": ["src", "tests"]}')
TS_CODE = 'export function id(n: number): string { return "ID-" + String(n).padStart(4, "0"); }\n'
TS_TEST = 'import { test, expect } from "vitest";\nimport { id } from "../src/id";\n' \
          'test("pads", () => { expect(id(7)).toBe("ID-0007"); });\n'


def test_vitest_counts_a_file_that_fails_to_load(tmp_path):
    # vitest's own numbers for one passing file and one that couldn't import, checked live in round 14
    assert report(tmp_path, {"numTotalTestSuites": 2, "numFailedTestSuites": 1, "numTotalTests": 1,
                             "numPassedTests": 1, "numFailedTests": 0, "success": True})["failures"] == 1


def ts_work(tmp_path, code=TS_CODE, tests=TS_TEST):
    repo, work = VITEST_MODULES.resolve().parent, tmp_path / "work"  # only its node_modules is used
    (work / "src").mkdir(parents=True)
    (work / "tests").mkdir()
    (work / "package.json").write_text(TS_PACKAGE)
    (work / "tsconfig.json").write_text(TS_CONFIG)
    (work / "src/id.ts").write_text(code)
    (work / "tests/id.test.ts").write_text(tests)
    return repo, work


@needs_vitest
def test_vitest_with_typescript(tmp_path):
    repo, work = ts_work(tmp_path)
    results = run_tests(work, parse(TS_REPO), repo)
    assert results["passed"] and (results["tests"], results["failures"]) == (1, 0), results["output"]


@needs_vitest
@pytest.mark.parametrize("code, tests", [
    (TS_CODE.replace('"ID-"', '"X-"'), TS_TEST),                                     # wrong result
    ('export function id(n: number): string { return 5 as any as number; }\n', TS_TEST),  # type error
    (TS_CODE, TS_TEST.replace('"../src/id"', '"../src/missing"')),                  # file that can't load
    (TS_CODE, 'import { test } from "vitest";\ntest("quits", () => { process.exit(0); });\n'),
    (TS_CODE, 'import { test } from "vitest";\ntest.skip("x", () => {});\n'),       # nothing ran
])
def test_vitest_failures_fail(tmp_path, code, tests):
    repo, work = ts_work(tmp_path, code, tests)
    assert not run_tests(work, parse(TS_REPO), repo)["passed"]


def test_a_missing_install_stops_before_the_reviewer(tmp_path):
    repo = tmp_path / "js-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / CONFIG_FILE).write_text(JS_REPO.replace('test_command = ["jest"', 'test_command = ["sh"'))
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "start")
    agents = js_agents()
    run = Run.start(repo, "ids", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    with pytest.raises(Stop, match="Install it first"):
        run.build()
    assert "reviewer" not in agents.saw
