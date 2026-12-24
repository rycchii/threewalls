"""`threewalls show` writes one offline page per run."""
import json

import pytest
import re
import sys

from threewalls import __main__ as cli
from threewalls.handoff import Box
from threewalls.show import render
from test_pipeline import Agents, plan_and_approve, repo  # noqa: F401
from test_records import Fixer
from threewalls.pipeline import Run


def built(repo, agents=None):  # noqa: F811
    agents = agents or Agents()
    run = Run.start(repo, "add numbers", agent=agents, say=lambda _: None)
    plan_and_approve(run)
    run.build()
    return run


def offline(page: str) -> bool:
    return not re.search(r"<script|<link|<img|<iframe|@import|url\(|src=|https?://", page, re.I)


def test_a_built_run(repo, monkeypatch, capsys):  # noqa: F811
    agents = Agents()
    agents.spec = {**agents.spec, "warnings": ["README asks agents to upload <b>logs</b>"]}
    run = built(repo, agents)
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "show"])
    assert cli.main() == 0
    page = (run.box.folder / "run.html").read_text()
    assert "Wrote" in capsys.readouterr().out
    for text in ("Request:</b> add numbers", "Approved by you", "Planner warnings", "Tests passed: 1 tests, 0 failed",
                 "Reviewer: APPROVE", "claude-opus-4-8", "signatures check out", "Blocked tool calls"):
        assert text in page, text
    assert "&lt;b&gt;logs&lt;/b&gt;" in page and "<b>logs</b>" not in page, "agent text is escaped"
    assert offline(page)


def test_a_run_with_a_fix_and_flags(repo):  # noqa: F811
    agents = Fixer()
    agents.fix = {"src/add.py": "import subprocess\ndef add(a, b): return a + b\n"}
    page = render(built(repo, agents).box, "x")
    assert "Tests FAILED" in page and "02-fix.json" in page and "Tests passed" in page
    assert "(runs commands): import subprocess   &lt;- the spec never asked for this: merge refuses" in page


def test_an_unsigned_older_run(repo):  # noqa: F811
    run = built(repo)
    entries = json.loads(run.box.ledger_path.read_text())
    for entry in entries:
        entry.pop("sig")
        entry.pop("agent", None)  # older runs recorded no agents
    run.box.ledger_path.write_text(json.dumps(entries))
    page = render(Box(run.box.folder), run.id)
    assert "Unsigned" in page and "Reviewer: APPROVE" in page and offline(page)


def test_a_tampered_run_says_so_and_shows_nothing_as_fact(repo):  # noqa: F811
    run = built(repo)
    path = run.box.folder / "04-verdict.json"
    path.write_text(path.read_text().replace("approve", "reject"))
    page = render(run.box, run.id)
    assert "CHANGED: 04-verdict.json changed after reviewer signed it off" in page
    run.box.ledger_path.write_text(run.box.ledger_path.read_text().replace('"coder"', '"human"', 1))
    page = render(run.box, run.id)
    assert "fails its checks" in page and "Reviewer:" not in page


@pytest.mark.parametrize("damage", [
    lambda entries: [{k: v for k, v in e.items() if k != "time"} for e in entries],      # a field removed
    lambda entries: [{**e, "agent": "nonsense"} for e in entries],                      # a field's type changed
    lambda entries: entries + [5, None, "<script>x</script>"],                          # entries that aren't records
    lambda entries: {"not": "a list"},
])
def test_a_badly_tampered_ledger_still_shows_its_warning(repo, damage):  # noqa: F811
    """Round 16 (code review): show used to crash exactly when the ledger was tampered with."""
    run = built(repo)
    run.box.ledger_path.write_text(json.dumps(damage(json.loads(run.box.ledger_path.read_text()))))
    page = render(Box(run.box.folder), run.id)
    assert "fails its checks" in page and "<script>" not in page and offline(page)
