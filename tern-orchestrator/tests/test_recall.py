"""Notes from earlier work in a delegate's brief, and what other tools can read about delegates."""

import json
import os
import sys
import time

import pytest
from conftest import git
from test_jobs import finish
from test_teamnotes import LEFT, brief_of, note, team  # noqa: F401 (team is a fixture)

from tern_orchestrator import cli, jobs, recall, teamnotes

KNOWN = "Notes from earlier work.\n- the font leaks\n- the board has two layouts"


def test_only_a_delegate_that_shares_gets_them_and_only_at_the_start(team, monkeypatch, repo):  # noqa: F811
    asked = []
    monkeypatch.setattr(recall, "lines", lambda prompt, cwd: asked.append((prompt, cwd)) or KNOWN)
    own, brief = team("build it")
    assert asked == [("build it", repo)]
    assert brief.startswith("build it") and KNOWN in brief and brief.endswith(teamnotes.ASK)
    assert jobs.shared_notes(own, 1, "earlier_notes") == 2
    jobs.send(own, "go on")
    assert finish(own)["status"] == "completed"
    assert "two layouts" not in brief_of(own, 2) and jobs.shared_notes(own, 2, "earlier_notes") == 0
    for mode in ("blind", "off"):
        other, brief = team("judge it", notes=mode)
        assert "two layouts" not in brief and jobs.shared_notes(other, 1, "earlier_notes") == 0
    assert len(asked) == 1


def test_blind_stays_blind_even_if_handed_some():
    assert KNOWN not in teamnotes.brief("Do it.", [], "blind", KNOWN)[0]
    assert KNOWN not in teamnotes.brief("Do it.", [], "off", KNOWN)[0]


def test_they_give_way_when_a_command_line_is_full(fake, repo, monkeypatch):
    monkeypatch.setattr(recall, "lines", lambda *_: KNOWN * 40)
    monkeypatch.setattr(jobs, "_launch_worker", lambda *_: None)
    delegate_id = jobs.spawn("agy", "x" * 31_000, str(repo), notes="share")
    assert brief_of(delegate_id) == "x" * 31_000
    assert jobs.shared_notes(delegate_id, 1, "earlier_notes") == 0


def test_the_lookup_never_holds_the_lock(fake, repo, monkeypatch):
    def lines(prompt, cwd):
        with jobs._state_lock():  # raises or hangs if spawn holds it
            return ""

    monkeypatch.setattr(recall, "lines", lines)
    assert finish(jobs.spawn("claude", "x", str(repo), notes="share"))["status"] == "completed"


@pytest.fixture
def centaur(tmp_path, monkeypatch, no_recall):
    """lines() against a stand-in `centaur` that runs this Python code."""

    def lines(code, prompt="the brief ✓", timeout=20):
        script = tmp_path / "centaur.py"
        script.write_text("import sys, time\nask = sys.stdin.buffer.read().decode('utf-8')\n" + code, encoding="utf-8")
        monkeypatch.setattr(recall.shutil, "which", lambda name: sys.executable if name == "centaur" else None)
        start = recall.subprocess.Popen

        def popen(argv, **more):
            return start([argv[0], str(script), *argv[1:]] if argv[0] == sys.executable else argv, **more)

        monkeypatch.setattr(recall.subprocess, "Popen", popen)
        monkeypatch.setattr(recall, "TIMEOUT_S", timeout)
        try:
            return no_recall(prompt, tmp_path)
        finally:
            monkeypatch.setattr(recall.subprocess, "Popen", start)

    return lines


def test_centaur_gets_the_whole_brief_and_its_answer_comes_back(centaur):
    said = centaur("sys.stdout.buffer.write(('  ' + ' '.join(sys.argv[1:]) + '\\r\\n' + ask).encode('utf-8'))", "two\nlines ✓")
    assert said == "brief --delegate --skip Tern -\ntwo\nlines ✓"


def test_control_characters_never_reach_a_command_line(centaur):
    assert centaur("sys.stdout.buffer.write('- a\\0b\\x1b[31m\\r\\n- caf\u00e9\\u202e\\n'.encode('utf-8'))") == "- a b [31m\n- caf\u00e9"


def test_a_long_brief_nobody_reads_costs_no_more_than_the_limit(no_recall, monkeypatch, tmp_path):
    start = recall.subprocess.Popen
    deaf = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(recall.shutil, "which", lambda name: sys.executable)
    monkeypatch.setattr(recall.subprocess, "Popen", lambda argv, **more: start(deaf if argv[1] == "brief" else argv, **more))
    monkeypatch.setattr(recall, "TIMEOUT_S", 1)
    before = time.monotonic()
    assert no_recall("x" * 2_000_000, tmp_path) == "" and time.monotonic() - before < 15


@pytest.mark.parametrize("code", ["print('half'); sys.exit(1)", "print('x' * 7000)", "print()"])
def test_a_failed_or_endless_answer_is_dropped(centaur, code):
    assert centaur(code) == ""


def test_a_slow_or_missing_centaur_is_no_reason_to_wait(centaur, no_recall, monkeypatch, tmp_path):
    helper = "import subprocess\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
    before = time.monotonic()
    assert centaur(helper + "time.sleep(30)", timeout=2) == "" and time.monotonic() - before < 15
    monkeypatch.setattr(recall.shutil, "which", lambda name: None)
    assert no_recall("x", tmp_path) == ""


@pytest.mark.parametrize("broken", ["tempfile.TemporaryFile", "subprocess.Popen"])
def test_a_full_disk_or_a_blocked_program_doesnt_stop_the_spawn(no_recall, monkeypatch, tmp_path, broken):
    def fails(*_, **__):
        raise OSError("no room")

    module, name = broken.split(".")
    monkeypatch.setattr(getattr(recall, module), name, fails)
    monkeypatch.setattr(recall.shutil, "which", lambda name: sys.executable)
    assert no_recall("x", tmp_path) == ""


def test_other_tools_see_who_works_where_and_what_they_noted(team, repo, capsys, monkeypatch):  # noqa: F811
    first, _ = team(LEFT, label="fix the font")
    team("x\nNOTES:\nfact: private", notes="off")
    judge, _ = team("x\nNOTES:\nfact: judged", notes="blind")
    assert cli.main(["agents", "--json"]) == 0
    board = json.loads(capsys.readouterr().out)
    agent = next(a for a in board["agents"] if a["name"] == "fix the font")
    assert (agent["app"], agent["state"], agent["folder"]) == ("Tern", "done", str(repo))
    assert agent["model"].endswith(" medium") and time.time() - agent["at"] < 60
    assert {(n["author"], n["text"]) for n in board["notes"]} == {
        (first, "tests need PORT=0"), (first, "caching the font, it leaks"), (judge, "judged")}


def test_states_ages_and_damaged_records(team, capsys, monkeypatch):  # noqa: F811
    ids = {name: team(LEFT, label=name)[0] for name in ("old", "busy", "halted", "lost", "broken")}
    long_ago = time.time() - teamnotes.MAX_AGE_S - 60
    for name in ("old", "busy"):
        turn = jobs._job_dir(ids[name]) / "turn-1"
        for path in (turn / "result.json", turn / "heartbeat", turn):
            os.utime(path, (long_ago, long_ago)) if path.exists() else None
    states = {"busy": "running", "halted": "stopped", "lost": "lost"}
    real = jobs._turn_status
    monkeypatch.setattr(jobs, "_turn_status", lambda turn: next(
        ((s, {}) for name, s in states.items() if turn.parent.name == ids[name]), None) or real(turn))
    (jobs._job_dir(ids["broken"]) / "job.json").write_text("{", encoding="utf-8")
    listed, _ = team(LEFT, label="list")
    (jobs._job_dir(listed) / "turn-1" / "result.json").write_text("[]", encoding="utf-8")
    found = {a["name"]: a["state"] for a in jobs.board()["agents"]}
    assert found == {"busy": "working", "halted": "stopped", "lost": "failed"}
    assert cli.main(["agents"]) == 0
    assert "working  busy (" in capsys.readouterr().out
