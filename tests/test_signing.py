"""Signed ledgers: only threewalls, holding the key in your home folder, can write a valid entry."""
import json
import stat
import sys

import pytest

from threewalls import __main__ as cli
from threewalls.handoff import TamperError, key_file, signing_key
from threewalls.pipeline import SPEC_FILE, Run, Stop
from threewalls.workspace import git

from test_cli import FakeTerminal, repo  # noqa: F401  (repo is a fixture)
from test_pipeline import Agents


@pytest.fixture
def built(repo):  # noqa: F811
    run = Run.start(repo, "add numbers", agent=Agents(), say=lambda _: None)
    run.plan()
    run.box.approve(SPEC_FILE, (run.box.folder / SPEC_FILE).read_bytes())
    run.build()
    return run


def rewrite(run, change):
    path = run.box.folder / "ledger.json"
    entries = json.loads(path.read_text())
    path.write_text(json.dumps(change(entries) or entries))


def test_the_key_is_made_once_and_only_you_can_read_it():
    first = signing_key()
    assert len(first) == 32 and signing_key() == first
    assert stat.S_IMODE(key_file().stat().st_mode) == 0o600
    assert stat.S_IMODE(key_file().parent.stat().st_mode) == 0o700


def test_runs_starting_together_share_one_whole_key():
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        keys = set(pool.map(lambda _: signing_key(), range(32)))
    assert len(keys) == 1 and len(keys.pop()) == 32
    assert [p.name for p in key_file().parent.iterdir()] == ["ledger.key"], "no temporary files left behind"


@pytest.mark.parametrize("text", ["", "abc", "zz" * 32, "00" * 16])
def test_a_damaged_key_stops_everything(text):
    key_file().parent.mkdir(parents=True, exist_ok=True)
    key_file().write_text(text)
    with pytest.raises(TamperError, match="damaged"):
        signing_key()


def test_every_entry_is_signed(built):
    entries = built.box.ledger()
    assert len(entries) >= 8 and all(len(entry["sig"]) == 64 for entry in entries)
    built.ready_to_merge()


@pytest.mark.parametrize("field, value", [("author", "human"), ("file", "other.json"), ("time", "2020-01-01"),
                                          ("made_from", {})])
def test_editing_any_field_is_caught(built, field, value):
    rewrite(built, lambda entries: entries[-1].update({field: value}))
    with pytest.raises(TamperError, match="bad signature"):
        built.box.ledger()


def test_reordering_entries_is_caught(built):
    rewrite(built, lambda entries: [entries[1], entries[0], *entries[2:]])
    with pytest.raises(TamperError, match="bad signature"):
        built.ready_to_merge()


def test_mixing_in_an_unsigned_entry_is_caught(built):
    rewrite(built, lambda entries: entries[-1].pop("sig") and None)
    with pytest.raises(TamperError, match="mixes signed and unsigned"):
        built.box.ledger()


def test_a_run_from_another_computer_is_refused(built, monkeypatch, tmp_path):
    monkeypatch.setenv("THREEWALLS_KEY_FILE", str(tmp_path / "other.key"))
    with pytest.raises(TamperError, match="another computer"):
        built.ready_to_merge()


def test_dropping_the_last_entries_only_loses_them(built):
    """A valid prefix still checks out, but the dropped steps are missing, so merge stops."""
    rewrite(built, lambda entries: entries[:-1])
    with pytest.raises(TamperError, match="never recorded"):
        built.ready_to_merge()


def strip(run):
    rewrite(run, lambda entries: [entry.pop("sig") and None for entry in entries] and None)


def test_an_unsigned_run_can_only_be_merged_by_a_warned_person(built):
    strip(built)
    assert built.box.unsigned
    with pytest.raises(Stop, match="aren't signed"):
        built.merge()
    for step in (built.plan, built.build):
        with pytest.raises(Stop, match="before threewalls signed"):
            step()
    assert built.merge(allow_unsigned=True)


def test_merging_an_unsigned_run_needs_its_own_word(repo, built, monkeypatch, capsys):  # noqa: F811
    strip(built)
    monkeypatch.setattr(sys, "argv", ["threewalls", "--repo", str(repo), "merge"])
    monkeypatch.setattr(sys, "stdin", FakeTerminal("merge\n"))
    assert cli.main() == 1, "typing only 'merge' is not enough"
    assert "records aren't signed" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", FakeTerminal("unsigned\nmerge\n"))
    assert cli.main() == 0
    assert git(repo, "rev-parse", "main") == git(repo, "rev-parse", built.branch)


def test_new_entries_on_an_old_unsigned_run_stay_unsigned(built):
    strip(built)
    built.box.put("note.json", {}, "threewalls")
    assert built.box.unsigned and "sig" not in built.box.ledger()[-1]
