"""`tern-orch wait`: the background command whose exit wakes the lead."""

import os
import shutil
import subprocess
import time

import pytest
from test_server import call

from tern_orchestrator import cli, jobs, server

A, B, C = "codex-aaaaaa", "codex-bbbbbb", "codex-cccccc"


class Board:
    """Real records on disk. `after` says what happens during the waiter's Nth sleep."""

    def __init__(self, home):
        self.jobs, self.after, self.sleeps, self.clock = home / "jobs", {}, 0, 0.0

    def turn(self, delegate_id, number=1, label=None):
        turn = self.jobs / delegate_id / f"turn-{number}"
        turn.mkdir(parents=True)
        jobs.write_json(turn.parent / "job.json", {"label": label or f"job {delegate_id[-1]}"})
        jobs.write_json(turn / "spec.json", {"started_at": time.time()})
        (turn / "heartbeat").touch()

    def end(self, delegate_id, status="completed", number=1, error=None):
        result = {"status": status, "seconds": 5, "error": error}
        jobs.write_json(self.jobs / delegate_id / f"turn-{number}" / "result.json", result)

    def sleep(self, seconds):
        self.sleeps += 1
        self.clock += seconds
        assert self.sleeps < 60, "it would wait forever"
        self.after.get(self.sleeps, lambda: None)()


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_HOME", str(tmp_path / "state"))
    it = Board(jobs.state_home())

    class Clock:
        sleep = staticmethod(it.sleep)
        monotonic = staticmethod(lambda: it.clock)

    monkeypatch.setattr(cli, "time", Clock)
    return it


def test_waits_for_all_of_them(board, capsys):
    board.turn(A), board.turn(B)
    board.after = {1: lambda: board.end(A), 3: lambda: board.end(B)}
    assert cli.main(["wait", A, B]) == 0
    out = capsys.readouterr().out
    assert board.sleeps == 3
    assert f"{A} turn 1 completed after 5s: job a" in out and f"{B} turn 1 completed" in out
    assert "Still running" not in out and "delegate_status" in out


@pytest.mark.parametrize("status", ["failed", "stopped"])
def test_one_going_wrong_ends_it_and_names_the_rest(board, capsys, status):
    board.turn(A), board.turn(B), board.turn(C)
    board.end(C)
    board.after = {2: lambda: board.end(A, status, error="no login")}
    assert cli.main(["wait", A, B, C]) == 1
    out = capsys.readouterr().out
    assert board.sleeps == 2
    assert f"{A} turn 1 {status}" in out and "no login" in out and f"{C} turn 1 completed" in out
    assert f"Still running: {B}." in out
    assert out.rstrip().endswith(f"wait {B}:1")  # only what is left, or it would end at once again


def test_a_closed_tab_is_not_success(board, capsys):
    board.turn(A)
    old = time.time() - 3600
    os.utime(board.jobs / A / "turn-1" / "heartbeat", (old, old))
    assert cli.main(["wait", A]) == 1
    assert f"{A} turn 1 lost" in capsys.readouterr().out


def test_a_worker_that_was_only_asleep_is_not_lost(board, capsys):
    board.turn(A)
    beat = board.jobs / A / "turn-1" / "heartbeat"
    old = time.time() - 3600
    board.after = {2: lambda: os.utime(beat, (old, old)), 6: beat.touch, 14: lambda: board.end(A)}
    assert cli.main(["wait", A]) == 0
    assert board.sleeps == 14


def test_a_follow_up_does_not_hide_how_the_awaited_turn_ended(board, capsys):
    board.turn(A)

    def failed_then_resent():
        board.end(A, "failed", error="no login")
        board.turn(A, 2)
        board.end(A, number=2)

    board.after = {1: failed_then_resent}
    assert cli.main(["wait", A]) == 1
    out = capsys.readouterr().out
    assert f"{A} turn 1 failed" in out
    assert f"result is only in {board.jobs / A / 'turn-1'}" in out  # delegate_status shows turn 2


def test_an_odd_job_record_only_costs_the_label(board, capsys):
    board.turn(A)
    board.end(A)
    (board.jobs / A / "job.json").write_text("[1]", encoding="utf-8")
    assert cli.main(["wait", A]) == 0
    assert f"{A} turn 1 completed" in capsys.readouterr().out


def test_a_folder_that_may_not_be_read_does_not_cost_the_outcome(board, capsys, monkeypatch):
    board.turn(A)
    board.end(A)
    real = jobs.Path.exists

    def exists(path):  # what Python 3.12 does without permission
        if path.name == "turn-2":
            raise PermissionError("denied")
        return real(path)

    monkeypatch.setattr(jobs.Path, "exists", exists)
    assert cli.main(["wait", A]) == 0
    assert f"{A} turn 1 completed" in capsys.readouterr().out


def test_a_turn_started_while_waiting_for_others_is_mentioned(board, capsys):
    board.turn(A), board.turn(B)
    board.end(A)
    board.after = {2: lambda: board.turn(A, 2), 4: lambda: board.end(B)}
    assert cli.main(["wait", A, B]) == 0
    assert f"result is only in {board.jobs / A / 'turn-1'}" in capsys.readouterr().out


def test_waiting_for_the_rest_keeps_to_the_same_turn(board, capsys):
    """B fails and is sent on before the lead gets to run the line for the rest."""
    board.turn(A), board.turn(B)
    board.end(A, "failed")
    assert cli.main(["wait", A, B]) == 1
    rest = capsys.readouterr().out.rstrip().rsplit(" ", 1)[1]
    board.end(B, "failed", error="no login")
    board.turn(B, 2)
    assert cli.main(["wait", rest]) == 1
    assert f"{B} turn 1 failed" in capsys.readouterr().out


@pytest.mark.parametrize("locked", ["job.json", "spec.json"])
def test_a_known_outcome_is_not_held_back_by_a_locked_file(board, monkeypatch, capsys, locked):
    board.turn(A)
    board.end(A, "failed", error="no login")
    real = jobs.read_json

    def read_json(path):
        if path.name == locked:
            raise PermissionError("in use")
        return real(path)

    monkeypatch.setattr(jobs, "read_json", read_json)
    assert cli.main(["wait", A]) == 1
    assert board.sleeps == 0 and f"{A} turn 1 failed after 5s" in capsys.readouterr().out


def test_one_tidied_away_during_the_first_look_does_not_drop_the_others(board, capsys):
    board.turn(A), board.turn(B)
    shutil.rmtree(board.jobs / A / "turn-1")
    board.after = {1: lambda: shutil.rmtree(board.jobs / A)}
    assert cli.main(["wait", A, B]) == 1
    out = capsys.readouterr().out
    assert f"{A} turn ? unknown" in out and f"Still running: {B}." in out


@pytest.mark.parametrize("text", [f"{A}:", f"{A}:x", f"{A}:0"])
def test_a_turn_that_is_not_a_number_is_refused(text):
    with pytest.raises(SystemExit):
        cli.main(["wait", text])


def test_waits_for_the_newest_turn_when_started_after_a_follow_up(board):
    board.turn(A)
    board.end(A)
    board.turn(A, 2)
    board.after = {2: lambda: board.end(A, number=2)}
    assert cli.main(["wait", A]) == 0
    assert board.sleeps == 2


def test_one_that_finished_and_was_tidied_away_does_not_end_the_wait(board, capsys):
    board.turn(A), board.turn(B)
    board.end(A)
    board.after = {1: lambda: shutil.rmtree(board.jobs / A), 4: lambda: board.end(B)}
    assert cli.main(["wait", A, B]) == 0
    assert board.sleeps == 4 and f"{A} turn 1 completed" in capsys.readouterr().out


def test_records_busy_for_a_while_are_looked_at_again(board, monkeypatch):
    board.turn(A)
    real, busy = jobs.read_json, [True]

    def read_json(path):
        if busy:
            raise PermissionError("in use")
        return real(path)

    monkeypatch.setattr(jobs, "read_json", read_json)
    board.after = {10: busy.clear, 12: lambda: board.end(A)}
    assert cli.main(["wait", A]) == 0
    assert board.sleeps == 12


def test_records_gone_for_good_are_reported_with_the_rest(board, capsys):
    board.turn(A), board.turn(B)
    board.after = {1: lambda: shutil.rmtree(board.jobs / A)}
    assert cli.main(["wait", A, B]) == 1
    out = capsys.readouterr().out
    assert f"{A} turn 1 unknown" in out and f"Still running: {B}." in out
    assert board.sleeps >= cli.UNREADABLE_FOR


def test_any_ends_with_the_first(board, capsys):
    board.turn(A), board.turn(B)
    board.after = {1: lambda: board.end(B)}
    assert cli.main(["wait", "--any", A, B]) == 0
    assert f"Still running: {A}." in capsys.readouterr().out


def test_only_a_limit_that_was_asked_for_ends_it_early(board, capsys):
    board.turn(A)
    assert cli.main(["wait", A, "--timeout-s", "3"]) == 124
    assert board.sleeps == 3 and f"Still running: {A}." in capsys.readouterr().out
    assert cli.build_parser().parse_args(["wait", A]).timeout_s is None


def test_unknown_delegate(board, capsys):
    assert cli.main(["wait", "codex-000000"]) == 2
    assert "codex-000000" in capsys.readouterr().err


def test_a_label_the_console_can_not_print(board, capsys):
    board.turn(A, label="\U0001f680 go")
    board.end(A)
    assert cli.main(["wait", A]) == 0
    assert capsys.readouterr().out.isascii()


def test_no_command_when_the_path_needs_quoting(monkeypatch):
    monkeypatch.setattr(server.sys, "executable", r"C:\Program Files\py\python.exe")
    assert server.wait_command("a") is None
    monkeypatch.setattr(server.sys, "executable", r"C:\py\python.exe")
    assert server.wait_command("a", "b") == "C:/py/python.exe -I -m tern_orchestrator.cli wait a b"


def test_nothing_to_wait_for_once_it_has_finished(monkeypatch):
    state = {"delegate_id": A, "status": "completed", "turn": 3}
    monkeypatch.setattr(jobs, "status", lambda _: state)
    monkeypatch.setattr(jobs, "shared_notes", lambda *_: 0)
    assert "wait_command" not in server._started(A, False)
    state["status"] = "running"
    assert server._started(A, False)["wait_command"].endswith(f" wait {A}:3")


def test_the_line_a_lead_gets_really_waits(fake, repo, tmp_path):
    """The exact string, through a shell, with a folder and PYTHONPATH that would shadow our package."""
    decoy = tmp_path / "decoy"
    (decoy / "tern_orchestrator").mkdir(parents=True)
    (decoy / "tern_orchestrator" / "__init__.py").write_text("raise SystemExit(99)")
    results = call(("delegate_spawn", {"provider": "claude", "prompt": "SLEEP", "cwd": str(repo)}))
    started = results[0][1]
    line = started["wait_command"]
    assert line.endswith(f" wait {started['delegate_id']}:1")
    waiting = subprocess.Popen(line, shell=True, cwd=decoy, env={**os.environ, "PYTHONPATH": str(decoy)},
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        time.sleep(3)
        assert waiting.poll() is None  # still waiting while the delegate works
        jobs.stop(started["delegate_id"])
        out, _ = waiting.communicate(timeout=20)
    finally:
        if waiting.poll() is None:
            subprocess.run(["taskkill", "/PID", str(waiting.pid), "/T", "/F"], capture_output=True)
    assert waiting.returncode == 1 and f"{started['delegate_id']} turn 1 stopped" in out


def test_a_follow_up_gets_the_line_too(fake, repo):
    results = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "hi", "cwd": str(repo), "compact": True}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "timeout_s": 40}),
        ("delegate_send", lambda o: {"delegate_id": o[0][1]["delegate_id"], "prompt": "SLEEP"}),
        ("delegate_stop", lambda o: {"delegate_id": o[0][1]["delegate_id"]}),
    )
    assert not any(error for error, _ in results), results
    assert "wait_command" in results[0][1] and "wait_command" in results[2][1]
