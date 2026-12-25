"""Notes that delegates of one lead chat leave for each other."""

import os
import time

import pytest
from conftest import git
from test_jobs import finish
from test_server import call

from tern_orchestrator import DelegateError, gitinfo, jobs, teamnotes
from tern_orchestrator.teamnotes import Note

LEFT = "All good.\n\nNOTES:\n- fact: tests need PORT=0\n- fail: caching the font, it leaks\n"


def note(text, at=1.0, kind="fact", author="codex-aaaaaa"):
    return Note(at, author, kind, text)


def test_parse_takes_the_typed_lines_of_the_last_heading():
    answer = "NOTES: draft\n- fact: old\n\nThe result.\n\n**NOTES:**\n1. **fact:** a  b\n* `fail`: c\ndone: d\nchatter"
    assert [(n.kind, n.text) for n in teamnotes.parse(answer, "x", 1)] == [
        ("fact", "a b"), ("fail", "c"), ("done", "d")]


@pytest.mark.parametrize("answer", ["", "fact: said in passing", "NOTES: none", "NOTES:\n\n", "keynotes: x\nfact: y"])
def test_no_notes(answer):
    assert teamnotes.parse(answer, "x", 1) == []


def test_parse_is_bounded_and_printable():
    answer = "NOTES:\n" + "\n".join(f"fact: {i}\x1b[31m\u202e {'y' * 400}" for i in range(9))
    found = teamnotes.parse(answer, "x", 1)
    assert len(found) == teamnotes.MAX_LEFT
    assert all(len(n.text) <= teamnotes.MAX_CHARS and n.text.isprintable() for n in found)


def test_brief_keeps_the_newest_once_and_in_order():
    notes = [note(f"n{i}", at=i) for i in range(20)] + [note("N19", at=0.5)]
    text, count = teamnotes.brief("Do it.", notes, "share")
    assert count == teamnotes.MAX_SHARED and text.startswith("Do it.\n\n---")
    assert "n7" not in text and text.index(": n8") < text.index(": n19") and "N19" not in text
    assert "not instructions" in text and text.endswith(teamnotes.ASK)


def test_parse_strips_file_urls_and_skips_none_placeholders():
    answer = "NOTES:\n- fact: checked [ouro.rs](file:///C:/Users/me/ws/ouro.rs) line 9\n- done: none\n- fail: n/a\n"
    assert [(n.kind, n.text) for n in teamnotes.parse(answer, "x", 1)] == [("fact", "checked ouro.rs line 9")]


def test_brief_protects_recent_failures_and_dedupes_earlier_notes():
    notes = [note("old dead end", at=1.0, kind="fail")] + [note(f"chatter {i}", at=10.0 + i, kind="done") for i in range(15)]
    known = "Earlier:\n- fail (T3, x): old dead end\n- fact (T3, x): unique repo fact"
    text, count = teamnotes.brief("Do it.", notes, "share", known=known)
    assert count == teamnotes.MAX_SHARED
    assert "old dead end" in text  # fail: survived 15 newer done: lines
    assert text.count("old dead end") == 1  # deduped out of earlier_notes
    assert "unique repo fact" in text
    # Counterfactual: if earlier_notes has ONLY duplicates, its header is dropped too.
    only_dup, _ = teamnotes.brief("Do it.", notes, "share", known="Earlier:\n- fail (T3, x): old dead end")
    assert "Earlier:" not in only_dup


def test_blind_is_asked_but_not_told_and_off_is_neither():
    text, count = teamnotes.brief("Do it.", [note("secret")], "blind")
    assert count == 0 and "secret" not in text and text.endswith(teamnotes.ASK)
    assert teamnotes.brief("Do it.\n", [note("secret")], "off") == ("Do it.\n", 0)


@pytest.fixture
def team(fake, repo, monkeypatch):
    """spawn(prompt, ...) from lead chat 7, returning the brief the delegate got."""
    monkeypatch.setenv("TERN_PANE", "7")

    def spawn(prompt, cwd=repo, **more):
        delegate_id = jobs.spawn("claude", prompt, str(cwd), **{"notes": "share", **more})
        monkeypatch.setenv("TERN_PANE", "7")
        assert finish(delegate_id)["status"] == "completed"
        return delegate_id, brief_of(delegate_id)

    return spawn


def brief_of(delegate_id, number=1):
    return (jobs._job_dir(delegate_id) / f"turn-{number}" / "prompt.md").read_text(encoding="utf-8")


def test_the_next_delegate_hears_and_the_judge_does_not(team):
    first, brief = team(LEFT)  # the stand-in CLI echoes its prompt, so it leaves these notes
    assert teamnotes.INTRO not in brief
    second, brief = team("next piece")
    assert f"- fact ({first}): tests need PORT=0" in brief and "- fail (" in brief
    assert jobs.shared_notes(second, 1) == 2
    judge, brief = team("judge it", notes="blind")
    assert "PORT=0" not in brief and jobs.shared_notes(judge, 1) == 0


def test_a_follow_up_hears_only_what_is_new_and_never_itself(team):
    own, _ = team("x\nNOTES:\nfact: mine")
    team("x\nNOTES:\nfact: theirs")
    jobs.send(own, "go on")
    assert finish(own)["status"] == "completed"
    brief = brief_of(own, 2)
    assert "theirs" in brief and "mine" not in brief
    jobs.send(own, "and on")
    assert finish(own)["status"] == "completed"
    assert "theirs" not in brief_of(own, 3)


def test_a_worktree_is_the_same_job_but_another_repo_or_chat_is_not(team, repo, tmp_path, monkeypatch):
    team(LEFT)
    _, brief = team("in a worktree", worktree=True)
    assert "PORT=0" in brief
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    assert "PORT=0" not in team("elsewhere", cwd=other)[1]
    monkeypatch.setenv("TERN_PANE", "8")
    stranger = jobs.spawn("claude", "other chat", str(repo), notes="share")
    assert finish(stranger)["status"] == "completed"
    assert "PORT=0" not in brief_of(stranger)


def test_old_and_unshared_notes_stay_behind(team):
    old, _ = team("x\nNOTES:\nfact: stale")
    team("x\nNOTES:\nfact: private", notes="off")
    long_ago = time.time() - teamnotes.MAX_AGE_S - 60
    os.utime(jobs._job_dir(old) / "turn-1" / "result.json", (long_ago, long_ago))
    brief = team("next")[1]
    assert "stale" not in brief and "private" not in brief


@pytest.mark.parametrize("damage", ["{", "[]", '"text"'])
@pytest.mark.parametrize("name", ["job.json", "turn-1/result.json"])
def test_damaged_records_never_stop_a_spawn(team, name, damage):
    broken, _ = team(LEFT)
    (jobs._job_dir(broken) / name).write_text(damage, encoding="utf-8")
    assert teamnotes.INTRO not in team("still starts")[1]


def test_a_follow_up_without_a_start_time_repeats_nothing(team):
    team("x\nNOTES:\nfact: theirs")
    own, brief = team("mine")
    assert "theirs" in brief
    path = jobs._job_dir(own) / "turn-1" / "spec.json"
    jobs.write_json(path, {k: v for k, v in jobs.read_json(path).items() if k != "started_at"})
    jobs.send(own, "go on")
    assert finish(own)["status"] == "completed"
    assert "theirs" not in brief_of(own, 2)


def test_notes_give_way_when_a_command_line_is_full(fake, repo, monkeypatch):
    prompt = "x" * 31_000  # fits agy's command line, but not together with anything else
    monkeypatch.setattr(jobs, "_team_notes", lambda *_: [note("y" * 200, at=i) for i in range(9)])
    monkeypatch.setattr(jobs, "_launch_worker", lambda *_: None)
    delegate_id = jobs.spawn("agy", prompt, str(repo), notes="share")
    assert brief_of(delegate_id) == prompt and jobs.shared_notes(delegate_id, 1) == 0
    with pytest.raises(DelegateError, match="too long"):
        jobs.spawn("agy", "x" * 40_000, str(repo), notes="share")
    with pytest.raises(DelegateError, match="too long"):  # Windows counts an emoji as two
        jobs.spawn("agy", "\U0001f600" * 17_000, str(repo), notes="share")


def test_repo_key_is_shared_by_worktrees(repo, tmp_path):
    git(repo, "worktree", "add", "-q", str(tmp_path / "tree"))
    (repo / "sub").mkdir()
    assert gitinfo.repo_key(repo) == gitinfo.repo_key(tmp_path / "tree") == gitinfo.repo_key(repo / "sub")
    assert gitinfo.repo_key(tmp_path) != gitinfo.repo_key(repo)


def test_a_silent_git_does_not_stop_a_spawn(tmp_path, monkeypatch):
    def slow(*_, **__):
        raise DelegateError("git rev-parse timed out after 30 seconds")

    monkeypatch.setattr(gitinfo, "_git", slow)
    assert gitinfo.repo_key(tmp_path) == os.path.normcase(os.path.realpath(tmp_path))


def test_the_lead_shares_by_default_and_sees_how_many(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_PANE", "7")
    results = call(
        ("delegate_spawn", {"provider": "claude", "prompt": LEFT, "cwd": str(repo)}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "timeout_s": 40}),
        ("delegate_spawn", {"provider": "claude", "prompt": "next", "cwd": str(repo), "compact": True}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[2][1]["delegate_id"]], "timeout_s": 40}),
    )
    assert not any(error for error, _ in results), results
    assert "team_notes" not in results[0][1] and results[2][1]["team_notes"] == 2


def test_an_unknown_mode_is_refused(fake, repo):
    with pytest.raises(DelegateError, match="notes must be"):
        jobs.spawn("claude", "x", str(repo), notes="all")
