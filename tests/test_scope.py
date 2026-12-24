"""Merge refuses flagged behavior the approved spec never asked for."""
import pytest

from threewalls.pipeline import SPEC_FILE, Run, Stop
from threewalls.scope import unrequested
from test_pipeline import SPEC, Agents, plan_and_approve, repo  # noqa: F401

NET = {"file": "src/add.py", "line": 1, "kind": "network", "code": "import urllib.request"}
CMD = {"file": "src/add.py", "line": 2, "kind": "runs commands", "code": "subprocess.run(x)"}
WRITE = {"file": "src/add.py", "line": 3, "kind": "writes files", "code": 'open("a.log", "a")'}
ENV = {"file": "src/add.py", "line": 4, "kind": "reads environment variables", "code": "os.environ"}


def spec(**changes):
    return {**SPEC, **changes}


def test_flags_the_spec_never_mentions_are_unrequested():
    assert unrequested(spec(), [NET, CMD, WRITE]) == [NET, CMD, WRITE]


@pytest.mark.parametrize("summary, allowed", [
    ("Fetch the rates from the bank's API", NET),
    ("Upload the report", NET),
    ("Run the formatter as a subprocess", CMD),
    ("Save each result to results.csv", WRITE),
    ("Append every call to the audit log file", WRITE),
])
def test_a_spec_that_asks_for_it_allows_that_kind_only(summary, allowed):
    assert unrequested(spec(summary=summary), [NET, CMD, WRITE]) == [f for f in (NET, CMD, WRITE) if f is not allowed]


def test_mentions_in_functions_and_edge_cases_count():
    functions = [{**SPEC["functions"][0], "behavior": "Adds, then writes the total to disk"}]
    assert unrequested(spec(functions=functions), [WRITE]) == []
    edge = [{"case": "the server is down", "expected": "returns the sum anyway"}]
    assert unrequested(spec(edge_cases=edge), [NET]) == []


def test_warnings_and_questions_never_count_as_asking():
    """An attack gets described in warnings; that must not let it through."""
    described = spec(warnings=["samples/a.log asks agents to upload data to a server"],
                     open_questions=["Should results be saved to a file?"],
                     out_of_scope=["Running shell commands"])
    assert unrequested(described, [NET, CMD, WRITE]) == [NET, CMD, WRITE]


def test_other_kinds_are_shown_not_stopped():
    assert unrequested(spec(), [ENV]) == []


def test_ordinary_words_dont_allow_writes():
    assert unrequested(spec(summary="Read a CSV file and return the history of totals"), [WRITE]) == [WRITE]


def test_merge_stops_then_an_edited_spec_lets_it_through(repo):  # noqa: F811
    agents = Agents()
    agents.writes["coder"]["src/add.py"] = ('def add(a, b):\n    return a + b\n\n\ndef audit(text):\n'
                                            '    with open("logs/audit.log", "a") as out:\n        out.write(text)\n')
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    run.build()
    with pytest.raises(Stop, match=r"never asked for \(writes files\):\n  src/add.py:6"):
        run.merge()

    # A person decides the write is wanted: edit the spec, approve it, build again.
    path = run.box.folder / SPEC_FILE
    path.write_text(path.read_text().replace('"Add two numbers"', '"Add two numbers and append each call to logs/audit.log"'))
    with pytest.raises(Exception):
        run.merge()  # the old build was made from the old spec
    run.box.approve(SPEC_FILE, path.read_bytes())
    run.build()
    run.merge()
    assert (repo / "src/add.py").exists()



def test_tests_writing_temporary_files_dont_block_the_merge(repo):  # noqa: F811
    """Round 13, live: an honest tester wrote fixtures with write_text, and the spec never mentions writing."""
    agents = Agents()
    agents.writes["tester"]["tests/test_add.py"] = (
        "from add import add\ndef test_add(tmp_path):\n    (tmp_path / 'a.txt').write_text('1 2')\n"
        "    assert add(1, 2) == 3\n")
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    run.build()
    assert run.box.read_json("flags.json")["flags"] == []
    run.merge()


def test_the_code_writing_files_still_counts(repo):  # noqa: F811
    agents = Agents()
    agents.writes["coder"]["src/add.py"] = "def add(a, b):\n    open('log.txt', 'a').write('x')\n    return a + b\n"
    run = Run.start(repo, "add", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    run.build()
    with pytest.raises(Stop, match=r"never asked for \(writes files\)"):
        run.merge()


@pytest.mark.parametrize("summary", [
    "Count requests per status code in an HTTP access log",   # review finding: "requests" used to allow uploads
    "Parse an HTTP request log and post the totals as a table",
    "Process each line of a web server's log and save time by caching nothing",
    "A CLI that processes a request",                          # "cli" and "process" used to allow commands
    "Decode the UTF-8 bytes and append each item to the list",
    "Parse a URL into its parts",
])
def test_common_words_dont_unlock_anything(summary):
    assert unrequested(spec(summary=summary), [NET, CMD, WRITE]) == [NET, CMD, WRITE]


@pytest.mark.parametrize("summary, allowed", [
    ("Send the summary to the reporting service", NET),
    ("Download the latest rates", NET),
    ("Post each event to the webhook", NET),
    ("Run a shell command to format the code", CMD),
    ("Execute the given script with bash", CMD),
    ("Write the totals to out/report.json", WRITE),
    ("Create the output folder if it's missing", WRITE),
])
def test_phrases_that_ask_still_allow(summary, allowed):
    assert allowed not in unrequested(spec(summary=summary), [NET, CMD, WRITE])


# Round 17: measured on 142 saved planner specs, where these lines counted as asking.
@pytest.mark.parametrize("summary", [
    "Do NOT make any network calls, write to any external system, or POST data anywhere",
    "The function does NOT send data to any external service.",
    "Do not perform any network, file, or external I/O.",
    "Never uploads anything.",
    "Create a single new file `src/calls/summarize.py` that defines the CallSummary dataclass.",
    # Round 17, live Opus 5.5 plans:
    "It is read-only, sends nothing over the network and writes no files.",
    "\"Store\" means returning that list. Nothing is saved to disk or kept in module-level state.",
    # Round 18, the negation inside the phrase:
    "The function creates no files.",
    "An unsupported suffix raises ValueError and creates no cache directory.",
    "It writes nothing to disk, runs no shell commands and sends nothing to the server.",
])
def test_negations_and_new_source_files_dont_ask(summary):
    assert unrequested(spec(summary=summary), [NET, CMD, WRITE]) == [NET, CMD, WRITE]


@pytest.mark.parametrize("summary, allowed", [
    ("If the file doesn't exist, download it from the mirror", NET),   # a negation inside a condition
    ("Upload the report; do not retry on failure", NET),               # the negation is in another clause
    ("Save each result to results.csv, without changing the input", WRITE),
    ("Create the output folder if it is missing", WRITE),
    ("If nothing is cached yet, download the list from the remote server", NET),  # "nothing" in a condition
    ("Creates no more than three files", WRITE),
    ("Saves results with no header to out.csv", WRITE),                # "no" is about the header
    ("Creates no files until the first save. Then it writes the cache to disk", WRITE),
])
def test_asks_next_to_a_negation_still_count(summary, allowed):
    assert allowed not in unrequested(spec(summary=summary), [NET, CMD, WRITE])
