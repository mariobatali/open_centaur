import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import git

from tern_orchestrator import DelegateError, jobs, providers, tern, worker


def finish(delegate_id, seconds=40):
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = jobs.status(delegate_id)
        if state["status"] not in jobs.ACTIVE:
            return state
        time.sleep(0.1)
    raise AssertionError(f"still {state['status']}")


def wait_for(path, seconds=20):
    deadline = time.time() + seconds
    while not path.exists() or not path.read_text():
        assert time.time() < deadline, f"{path} never appeared"
        time.sleep(0.1)
    return json.loads(path.read_text())


def test_spawn_then_follow_up(fake, repo, monkeypatch):
    for key in [k for k in os.environ if k.endswith("_API_KEY") and k.upper() not in providers.API_KEY_VARS]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-reach-the-worker")
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-opencode-should-not-reach-the-worker")
    prompt = 'EDIT "quotes" & <tags> %PATH% é\nsecond line'
    first_id = jobs.spawn("claude", prompt, str(repo))
    first = finish(first_id)
    assert first["status"] == "completed", first
    assert first["text"] == f"echo:{prompt}|resumed:False|keys:[]"
    assert "tracked.txt" in first["changes"]["diff_stat"]
    assert first["changes"]["new_files"] == ["brand_new.txt"]

    jobs.send(first_id, "and then")
    second = finish(first_id)
    assert second["turn"] == 2
    assert second["text"].startswith("echo:and then|resumed:True")
    assert second["session_id"] == first["session_id"]
    assert len(fake) == 1  # follow-up reused the live delegate tab/worker
    job_dir = jobs._job_dir(first_id)
    owner = jobs.read_json(job_dir / "worker.json")
    assert owner["worker_gen"] and jobs._pid_alive(owner["pid"])
    for turn in jobs._turns(job_dir):
        claim = jobs.read_json(turn / "claim.json")
        assert claim == {"worker_gen": owner["worker_gen"], "pid": owner["pid"]}
        assert not (turn / "child.json").exists()
    pane = jobs.read_json(jobs.pane_record_path(1))
    assert pane["worker_gen"] == owner["worker_gen"] and pane["worker_pid"] == owner["pid"]


def test_worktree_leaves_the_repo_alone(fake, repo):
    state = finish(jobs.spawn("claude", "EDIT", str(repo), worktree=True))
    assert (repo / "tracked.txt").read_text() == "one\n"
    assert (Path(state["worktree"]["path"]) / "tracked.txt").read_text() == "changed by delegate\n"
    assert "tracked.txt" in state["changes"]["diff_stat"]


def test_crash_reports_stderr(fake, repo):
    state = finish(jobs.spawn("claude", "CRASH", str(repo)))
    assert state["status"] == "failed"
    assert "exit code 3" in state["error"] and "no login" in state["stderr"]


def test_stop_kills_the_whole_tree_and_the_session_survives(fake, repo):
    delegate_id = jobs.spawn("claude", "SLEEP", str(repo))
    pids = wait_for(repo / "pids.json")
    with pytest.raises(DelegateError, match="still running"):
        jobs.send(delegate_id, "hello?")
    state = jobs.stop(delegate_id)
    assert state["status"] == "stopped"
    assert not any(jobs._pid_alive(pid) for pid in pids)
    jobs.send(delegate_id, "carry on")
    assert "resumed:True" in finish(delegate_id)["text"]


def test_a_leftover_background_process_does_not_hang_the_turn(fake, repo):
    started = time.time()
    state = finish(jobs.spawn("claude", "LEAVE_SERVER", str(repo)), seconds=30)
    assert state["status"] == "completed"
    assert time.time() - started < 30
    assert not any(jobs._pid_alive(pid) for pid in wait_for(repo / "pids.json"))


def test_closed_tab_is_lost_but_resumable(fake, repo, monkeypatch):
    monkeypatch.setattr(jobs, "STALE_AFTER", 3)
    delegate_id = jobs.spawn("claude", "SLEEP", str(repo))
    pids = wait_for(repo / "pids.json")
    directory = jobs._job_dir(delegate_id)
    owner = jobs.read_json(directory / "worker.json")
    assert jobs.read_json(directory / "turn-1" / "child.json")["pid"] > 0
    # Kill only the actual worker, leaving descendant cleanup to its Job Object.
    os.kill(owner["pid"], signal.SIGTERM)
    state = finish(delegate_id)
    assert state["status"] == "lost"
    assert state["session_id"]
    assert not any(jobs._pid_alive(pid) for pid in pids)


def test_tab_that_never_starts_is_lost(fake, repo, monkeypatch):
    monkeypatch.setattr(tern, "new_tab", lambda cwd, argv: 1)
    monkeypatch.setattr(jobs, "STARTING_FOR", 0.5)
    delegate_id = jobs.spawn("claude", "hi", str(repo))
    assert jobs.status(delegate_id)["status"] == "starting"
    assert finish(delegate_id)["status"] == "lost"


def test_uncertain_launch_keeps_its_worktree(fake, repo, monkeypatch):
    def broken(cwd, argv):
        raise DelegateError("no daemon")

    monkeypatch.setattr(tern, "new_tab", broken)
    with pytest.raises(DelegateError, match="no daemon"):
        jobs.spawn("claude", "hi", str(repo), worktree=True)
    assert "tern/" in git(repo, "branch")


def test_prelaunch_failure_cleans_up_its_worktree(fake, repo):
    with pytest.raises(DelegateError, match="empty"):
        jobs.spawn("claude", " ", str(repo), worktree=True)
    assert "tern/" not in git(repo, "branch")


def test_read_cannot_create_a_worktree(fake, repo):
    with pytest.raises(DelegateError, match="write access"):
        jobs.spawn("claude", "inspect", str(repo), access="read", worktree=True)
    assert "tern/" not in git(repo, "branch")


def test_bad_requests_leave_nothing_behind(fake, repo):
    for kw in ({"prompt": "  "}, {"cwd": "relative"}, {"effort": "huge"}, {"model": "a b"}):
        with pytest.raises(DelegateError):
            jobs.spawn(**{"provider": "claude", "prompt": "hi", "cwd": str(repo), **kw})
    assert jobs.all_ids() == []


@pytest.mark.parametrize("bad", ["../../etc", "claude-zzzzzz", "claude-000000", ""])
def test_unknown_ids(fake, bad):
    with pytest.raises(DelegateError, match="no delegate"):
        jobs.status(bad)


def test_ids_can_not_point_outside_the_jobs_folder(fake):
    outside = jobs.state_home() / "elsewhere"
    outside.mkdir(parents=True)
    (jobs.state_home() / "jobs").mkdir()
    (outside / "job.json").write_text("{}")
    with pytest.raises(DelegateError, match="no delegate"):
        jobs.status("../elsewhere")


def test_close_tab_only_touches_panes_running_this_delegate(fake, repo, monkeypatch):
    delegate_id = jobs.spawn("claude", "hi", str(repo))
    finish(delegate_id)
    panes = {
        "panes": [
            {"id": 1, "args": ["-c", f"python -I -m tern_orchestrator.worker C:\\x\\{delegate_id}\\turn-1"]},
            {"id": 2, "args": ["-c", "vim notes.txt"]},
            {"id": 3, "args": []},
        ]
    }
    closed = []
    monkeypatch.setattr(
        tern, "_tern", lambda *a: json.dumps(panes) if a[0] == "inspect" else closed.append(a)
    )
    assert jobs.stop(delegate_id, close_tab=True)["tabs_closed"] == 1
    assert closed == [("close", "1")]


def test_label_can_not_smuggle_escape_codes(fake, repo):
    delegate_id = jobs.spawn("claude", "hi", str(repo), label="a\x1b]0;x\x07\nb")
    assert jobs.status(delegate_id)["label"] == "a]0;x b"
    finish(delegate_id)
    assert os.path.isdir(jobs.state_home())


def test_parent_pane_is_recorded_and_cleaned_up_on_close(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_PANE", "9001")
    delegate_id = jobs.spawn("claude", "hi", str(repo), label="child task")
    finish(delegate_id)

    rec = jobs.read_json(jobs.pane_record_path(1))
    assert rec is not None
    assert rec["delegate_id"] == delegate_id
    assert rec["parent_pane"] == 9001
    assert rec["status"] == "completed"

    panes = {"panes": [{"id": 1, "args": ["-c", f"python -m worker {delegate_id}\\turn-1"]}]}
    monkeypatch.setattr(tern, "_tern", lambda *a: json.dumps(panes) if a[0] == "inspect" else "")
    jobs.stop(delegate_id, close_tab=True)
    assert not jobs.pane_record_path(1).exists()


def test_follow_up_opens_a_fresh_tab_if_the_old_worker_exited(fake, repo):
    delegate_id = jobs.spawn("claude", "hi", str(repo))
    finish(delegate_id)
    assert len(fake) == 1
    owner = jobs.read_json(jobs._job_dir(delegate_id) / "worker.json")
    os.kill(owner["pid"], signal.SIGTERM)
    fake[0].wait(5)

    jobs.send(delegate_id, "second try")
    second = finish(delegate_id)
    assert second["turn"] == 2
    assert second["status"] == "completed"
    assert len(fake) == 2


def _expired_job(pane=11):
    job = {"id": "claude-123abc", "pane": pane, "label": "test", "provider": "claude"}
    directory = jobs.state_home() / "jobs" / job["id"]
    turn = directory / "turn-1"
    turn.mkdir(parents=True)
    jobs.write_json(directory / "job.json", job)
    jobs.write_json(turn / "result.json", {"status": "completed"})
    jobs.write_pane_record(job, pane, status="completed", turn=1)
    old = time.time() - 20 * 86400
    for path in [*directory.rglob("*"), directory]:
        os.utime(path, (old, old))
    return directory


@pytest.mark.parametrize("dry_run", [True, False])
def test_prune_expired_job_and_matching_pane(fake, dry_run):
    directory = _expired_job()
    result = jobs.prune_old_state(dry_run=dry_run)
    assert result["removed_jobs"] == [directory.name]
    assert result["removed_panes"] == [11]
    assert result["errors"] == [] and result["skipped_active"] == []
    assert directory.exists() is dry_run
    assert jobs.pane_record_path(11).exists() is dry_run


def test_prune_preserves_reused_pane(fake):
    directory = _expired_job()
    new = {"id": "codex-aabbcc", "provider": "codex", "label": "other"}
    jobs.write_pane_record(new, 11, status="running", turn=1)
    result = jobs.prune_old_state(max_age_days=0)
    assert result["removed_jobs"] == [directory.name]
    assert result["removed_panes"] == []
    assert jobs.read_json(jobs.pane_record_path(11))["delegate_id"] == new["id"]


@pytest.mark.parametrize("active", ["running", "starting", "shutting_down"])
def test_prune_skips_active_job_even_at_zero_days(fake, active):
    directory = _expired_job()
    if active == "shutting_down":
        jobs.write_json(directory / "worker.json", {"pid": os.getpid()})
        (directory / "worker.heartbeat").touch()
        (directory / "shutdown").touch()
        assert not jobs._worker_alive(directory) and jobs._worker_process_alive(directory)
    else:
        turn = directory / "turn-2"
        turn.mkdir()
        if active == "running":
            (turn / "heartbeat").touch()
    result = jobs.prune_old_state(max_age_days=0)
    assert result["skipped_active"] == [directory.name]
    assert directory.exists() and jobs.pane_record_path(11).exists()


def test_prune_rechecks_for_concurrent_turn(fake, monkeypatch):
    directory = _expired_job()
    original = jobs._job_activity_time

    def race(job_dir):
        age = original(job_dir)
        (job_dir / "turn-2").mkdir()
        return age

    monkeypatch.setattr(jobs, "_job_activity_time", race)
    assert jobs.prune_old_state()["skipped_active"] == [directory.name]
    assert (directory / "turn-2").exists()


def test_prune_keeps_recent_job_and_rejects_negative_age(fake):
    directory = _expired_job()
    (directory / "job.json").touch()
    assert jobs.prune_old_state()["removed_jobs"] == []
    assert directory.exists() and jobs.pane_record_path(11).exists()
    with pytest.raises(ValueError):
        jobs.prune_old_state(-1)


def test_missing_spec_ages_out(fake):
    turn = _expired_job() / "turn-2"
    turn.mkdir()
    assert jobs._turn_status(turn)[0] == "starting"
    old = time.time() - jobs.STARTING_FOR - 1
    os.utime(turn, (old, old))
    assert jobs._turn_status(turn)[0] == "lost"


def test_only_one_worker_can_claim_a_turn(fake):
    directory = _expired_job()
    turn = directory / "turn-2"
    turn.mkdir()
    jobs.write_json(turn / "spec.json", {})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda gen: worker._claim_turn(turn, gen, initial=True), ["a", "b"])
        )
    assert sorted(results) == [False, True]
    winner = jobs.read_json(turn / "claim.json")["worker_gen"]
    assert jobs.read_json(directory / "worker.json")["worker_gen"] == winner
    assert not worker._claim_turn(turn, winner, initial=False)
    next_turn = directory / "turn-3"
    next_turn.mkdir()
    jobs.write_json(next_turn / "spec.json", {})
    assert not worker._claim_turn(next_turn, "stale", initial=False)
    assert worker._claim_turn(next_turn, winner, initial=False)


@pytest.mark.parametrize("state", ["running", "completed", "failed"])
def test_late_starting_record_cannot_overwrite_worker(fake, state):
    directory = _expired_job()
    job = jobs.read_json(directory / "job.json")
    jobs.write_pane_record(job, 11, status=state, turn=2, worker_pid=42, worker_gen="a")
    jobs.write_pane_record(job, 11, status="starting", turn=2)
    rec = jobs.read_json(jobs.pane_record_path(11))
    assert rec["status"] == state and rec["worker_gen"] == "a" and rec["worker_pid"] == 42


def test_worker_rejects_arbitrary_python_and_other_executables(fake, monkeypatch):
    monkeypatch.setattr(
        providers, "find_exe", lambda p: [str(Path(sys.executable).with_name("claude.exe"))]
    )
    for argv in ([sys.executable, "-c", "pass"], ["elsewhere"], [], "not a list"):
        with pytest.raises(DelegateError):
            worker._validate_argv("claude", argv)
    fixture = [sys.executable, str(Path(__file__).with_name("fake_cli.py"))]
    worker._validate_argv("claude", fixture)
    monkeypatch.delenv("TERN_ORCH_HOME")
    with pytest.raises(DelegateError):
        worker._validate_argv("claude", fixture)


def test_screen_strips_untrusted_terminal_controls(capsys):
    worker.Screen().line("\x1b]0;bad\x07a\x1b[31mb\x9b0m\r\n\tc\x00\x80", worker.DIM)
    assert capsys.readouterr().out == f"{worker.DIM}ab\n\tc{worker.OFF}\n"


def test_stop_recovers_orphan_without_killing_reused_pid(fake, repo, monkeypatch):
    monkeypatch.setattr(tern, "new_tab", lambda cwd, argv: 1)
    delegate_id = jobs.spawn("claude", "test", str(repo))
    turn = jobs._job_dir(delegate_id) / "turn-1"
    monkeypatch.setattr(jobs, "STARTING_FOR", -1)
    child = subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(30)"])
    try:
        birth = jobs._process_birth(child.pid)
        assert birth is not None
        jobs.write_json(turn / "child.json", {"pid": child.pid, "birth": birth - 1})
        assert jobs.stop(delegate_id)["status"] == "lost"
        assert child.poll() is None
        jobs.write_json(turn / "child.json", {"pid": child.pid, "birth": birth})
        assert jobs.stop(delegate_id)["status"] == "lost"
        child.wait(5)
        assert not (turn / "child.json").exists()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_close_waits_for_worker_after_shutdown(fake, repo, monkeypatch):
    monkeypatch.setattr(tern, "new_tab", lambda cwd, argv: 1)
    delegate_id = jobs.spawn("claude", "test", str(repo))
    directory = jobs._job_dir(delegate_id)
    jobs.write_json(directory / "turn-1" / "result.json", {"status": "completed"})
    checks = []

    def alive(path):
        if (path / "shutdown").exists():
            checks.append(path)
        return len(checks) < 2

    monkeypatch.setattr(jobs, "_worker_process_alive", alive)
    monkeypatch.setattr(tern, "find_blocks", lambda marker: [])
    jobs.stop(delegate_id, close_tab=True)
    assert checks == [directory, directory]


def test_stdout_keeps_draining_after_render_failure(fake, tmp_path, monkeypatch):
    turn = tmp_path / "turn-1"
    turn.mkdir()
    script = (
        "import json,os\n"
        "assert os.environ['TERN_ORCH_WORKER'] == '1'\n"
        "for text in ['first','last']:\n"
        " print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text=text))))\n"
        "print(json.dumps(dict(type='turn.completed')))"
    )
    exe = [sys._base_executable, "-c", script]
    monkeypatch.setattr(providers, "find_exe", lambda p: exe)
    jobs.write_json(tmp_path / "job.json", {"cwd": str(tmp_path), "provider": "codex", "git": None})
    jobs.write_json(turn / "spec.json", {"argv": exe, "stdin": None, "session_id": None})
    events = []

    class BrokenSurface:
        def handle_event(self, number, event):
            events.append(event["text"])
            if len(events) == 1:
                raise RuntimeError("broken renderer")

    result = worker.run(turn, 1, None, BrokenSurface())
    assert events == ["first", "last"]
    assert result["status"] == "completed" and result["text"] == "last"
    assert len((turn / "stdout.log").read_text().splitlines()) == 3


@pytest.mark.skipif(os.name != "nt", reason="Win32 token and ACL conversion")
def test_acl_descriptor_has_only_three_grants_and_failure_is_soft(tmp_path, monkeypatch):
    import ctypes

    security = ctypes.windll.advapi32
    seen = []

    def denied(path, flags, descriptor):
        assert path == str(tmp_path) and flags == 0x80000004
        sddl = ctypes.c_wchar_p()
        assert security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, 4, ctypes.byref(sddl), None
        )
        try:
            seen.append(sddl.value)
        finally:
            ctypes.windll.kernel32.LocalFree(sddl)
        return 0

    monkeypatch.setattr(security, "SetFileSecurityW", denied)
    monkeypatch.setattr(security, "IsTokenRestricted", lambda token: False)
    jobs._restrict_acl(tmp_path)
    assert len(seen) == 1 and seen[0].startswith("D:P")
    assert seen[0].count("(A;OICI;FA;;;") == 3
    assert ";;;SY)" in seen[0] and ";;;BA)" in seen[0] and ";;;BU)" not in seen[0]


def agy_runs(repo):
    return [json.loads(line) for line in (repo / "runs.jsonl").read_text(encoding="utf-8").splitlines()]


def test_agy_is_resumed_once_after_a_blocked_command(fake, repo):
    state = finish(jobs.spawn("agy", "BLOCKED", str(repo), access="read"))
    assert (state["status"], state["text"]) == ("completed", "answered after 2 run(s)"), state
    first, second = agy_runs(repo)
    assert first["resumed"] is None and second["resumed"] == "c-1"
    assert providers.AGY_RESCUE_PROMPT in second["prompt"] and "BLOCKED" not in second["prompt"]
    assert second["prompt"].startswith(providers.AGY_READ_NOTE)  # still read-only
    # The lead still learns what was blocked, and the tokens of both runs are counted.
    assert state["denied"] == ["Bash"] and "blocked" in state["rescued"]
    assert state["usage"]["input_tokens"] == 20


def test_agy_blocked_twice_fails_and_can_still_be_resumed(fake, repo):
    (repo / "block-again").touch()
    state = finish(jobs.spawn("agy", "BLOCKED", str(repo)))
    assert state["status"] == "failed" and "Bash" in state["error"]
    assert len(agy_runs(repo)) == 2, "one rescue, never a loop"
    assert state["session_id"] == "c-1"


def agy_turn(tmp_path, repo, prompt):
    """A turn to run in this process, where the worker itself can be patched."""
    turn = tmp_path / "turn-1"
    turn.mkdir()
    job = {"provider": "agy", "model": None, "effort": None, "access": "read", "git": None}
    jobs.write_json(tmp_path / "job.json", {**job, "cwd": str(repo)})
    exe = providers.find_exe(providers.get("agy"))
    argv = [*exe, f"-p={prompt}", "--output-format", "stream-json"]
    spec = {"argv": argv, "exe": len(exe), "stdin": None, "session_id": None}
    jobs.write_json(turn / "spec.json", spec)
    return turn


def test_agy_stopped_between_the_two_runs_is_not_restarted(fake, repo, tmp_path, monkeypatch):
    turn = agy_turn(tmp_path, repo, "BLOCKED")
    parse = providers.parse_output

    def stop_meanwhile(*args):
        (turn / "stop").touch()
        return parse(*args)

    monkeypatch.setattr(providers, "parse_output", stop_meanwhile)
    result = worker.run(turn, 1, None, None)
    assert len(agy_runs(repo)) == 1
    assert (result["status"], result["session_id"]) == ("stopped", "c-1")
    assert "rescued" not in result


def test_agy_stopped_just_before_the_launch(fake, repo, tmp_path, monkeypatch):
    turn = agy_turn(tmp_path, repo, "hello")
    monkeypatch.setattr(worker, "_validate_argv", lambda *a: (turn / "stop").touch())
    result = worker.run(turn, 1, None, None)
    assert (result["status"], result["error"]) == ("stopped", "stopped on request")


def test_the_second_run_is_watched_by_its_own_rules(fake, repo, tmp_path, monkeypatch):
    """Started by an older server with plain json, resumed with the event stream."""
    (repo / "resume-hangs").touch()
    monkeypatch.setattr(worker, "AGY_START_S", 1.5)
    turn = agy_turn(tmp_path, repo, "BLOCKED PLAIN_BLOCK")
    spec = jobs.read_json(turn / "spec.json")
    spec["argv"] = ["json" if a == "stream-json" else a for a in spec["argv"]]
    jobs.write_json(turn / "spec.json", spec)
    result = worker.run(turn, 1, None, None)
    assert result["status"] == "failed" and "never started" in result["error"]
    assert result["session_id"] == "c-1"


def test_a_reader_left_from_the_first_run_can_not_end_the_second(fake, repo, tmp_path, monkeypatch):
    (repo / "slow-tool").touch()  # the second run waits 4 s on its tool
    monkeypatch.setattr(worker, "PIPE_WAIT_S", 1)
    monkeypatch.setattr(worker, "AGY_QUIET_S", 1.5)
    monkeypatch.setattr(worker, "_kill_on_close_job", lambda proc: None)  # or the leftover dies too
    shown = []

    class Tab:
        def handle_event(self, number, event):
            shown.append(event["kind"])

    result = worker.run(agy_turn(tmp_path, repo, "BLOCKED LEAVE_READER"), 1, None, Tab())
    assert shown.count("tool_end") == 2, "the leftover's late DONE isn't shown as the retry's"
    assert (result["status"], result["text"]) == ("completed", "answered after 2 run(s)"), result
    assert result["usage"]["input_tokens"] == 20
    first, second = (tmp_path / "turn-1" / n for n in ("stdout.log", "stdout-2.log"))
    assert "denied_actions" in first.read_text() and "denied_actions" not in second.read_text()


def test_agy_that_reports_on_stderr_is_not_hung(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_QUIET_S", "2")
    state = finish(jobs.spawn("agy", "NOISY", str(repo)))
    assert state["status"] == "completed", state


def test_agy_whose_second_run_hangs_can_still_be_resumed(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_START_S", "2")
    (repo / "resume-hangs").touch()
    state = finish(jobs.spawn("agy", "BLOCKED", str(repo)))
    assert state["status"] == "failed" and "never started" in state["error"]
    assert (state["session_id"], state["denied"]) == ("c-1", ["Bash"])
    assert len(agy_runs(repo)) == 2


def test_agy_that_never_starts_is_started_once_more(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_START_S", "3")
    state = finish(jobs.spawn("agy", "STARTS_LATE", str(repo)))
    assert (state["status"], state["text"]) == ("completed", "answered after 2 run(s)"), state
    assert [r["resumed"] for r in agy_runs(repo)] == [None, None]
    assert "never started" in state["rescued"]


def test_agy_that_never_starts_twice_is_reported(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_START_S", "2")
    state = finish(jobs.spawn("agy", "NEVER_STARTS", str(repo)))
    assert state["status"] == "failed" and "never started" in state["error"]
    assert len(agy_runs(repo)) == 2


def test_agy_that_goes_quiet_is_stopped_but_not_restarted(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_QUIET_S", "2")
    state = finish(jobs.spawn("agy", "GOES_QUIET", str(repo)))
    assert state["status"] == "failed" and "went silent" in state["error"]
    assert len(agy_runs(repo)) == 1, "it may have edited files, so the lead decides"
    assert state["session_id"] == "c-1"


def test_agy_waiting_on_a_slow_tool_is_not_hung(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_QUIET_S", "2")
    state = finish(jobs.spawn("agy", "SLOW_TOOL", str(repo)))
    assert state["status"] == "completed", state


def test_agy_started_by_an_older_server_is_not_hung(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_START_S", "1")
    build = providers.build_command

    def old(*args, **kw):
        argv, stdin = build(*args, **kw)
        return ["json" if a == "stream-json" else a for a in argv], stdin

    monkeypatch.setattr(providers, "build_command", old)
    state = finish(jobs.spawn("agy", "hello", str(repo)))
    assert (state["status"], state["text"]) == ("completed", "plain"), state


def test_silence_rules_are_only_for_agy(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_AGY_START_S", "1")
    monkeypatch.setenv("TERN_ORCH_AGY_QUIET_S", "1")
    delegate_id = jobs.spawn("claude", "SLEEP", str(repo))
    wait_for(repo / "pids.json")
    time.sleep(3)
    assert jobs.status(delegate_id)["status"] == "running"
    jobs.stop(delegate_id)


def test_a_turn_that_runs_too_long_fails_and_can_be_resumed(fake, repo, monkeypatch):
    monkeypatch.setenv("TERN_ORCH_WALL_TIMEOUT_S", "4")
    delegate_id = jobs.spawn("claude", "SLEEP", str(repo))
    pids = wait_for(repo / "pids.json")
    state = finish(delegate_id, seconds=20)
    assert state["status"] == "failed" and "claude timed out" in state["error"], state
    assert state["session_id"]
    for pid in pids:
        assert jobs._process_birth(pid) is None, "the CLI and its children are gone"
    # The limit is per turn: a follow-up in the same worker starts from zero.
    jobs.send(delegate_id, "quick")
    assert finish(delegate_id)["status"] == "completed"


def test_an_agy_turn_out_of_time_is_not_started_again(fake, repo, tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "WALL_TIMEOUT_S", 1)
    result = worker.run(agy_turn(tmp_path, repo, "NEVER_STARTS"), 1, None, None)
    assert result["status"] == "failed" and "agy timed out" in result["error"]
    assert "rescued" not in result and not (tmp_path / "turn-1" / "stdout-2.log").exists()


def test_codex_usage_is_counted_per_turn(tmp_path):
    """Three real turns of one thread, 2026-12-23: the CLI reports the running total."""
    totals = [635268, 1257039, 1672255]
    for number, total in enumerate(totals, 1):
        turn = tmp_path / f"turn-{number}"
        turn.mkdir()
        used = worker._since({"input_tokens": total}, worker._codex_usage_before(turn))
        assert used == {"input_tokens": [635268, 621771, 415216][number - 1]}
        if number == 2:
            jobs.write_json(turn / "result.json", {"usage": used, "thread_usage": {"input_tokens": total}})
        else:  # written before thread_usage existed
            jobs.write_json(turn / "result.json", {"usage": {"input_tokens": total}})
    (tmp_path / "turn-4").mkdir()
    jobs.write_json(tmp_path / "turn-4" / "result.json", {"usage": None})  # stopped early
    assert worker._codex_usage_before(tmp_path / "turn-5") == {"input_tokens": totals[-1]}
    assert worker._since({"input_tokens": 5}, {"input_tokens": 9}) == {"input_tokens": 5}  # a new thread
    assert worker._since({"input_tokens": 5}, {"input_tokens": None}) == {"input_tokens": 5}
    (tmp_path / "turn-4" / "result.json").write_text("{", encoding="utf-8")  # must not cost turn 5 its answer
    assert worker._codex_usage_before(tmp_path / "turn-5") == {"input_tokens": totals[-1]}
