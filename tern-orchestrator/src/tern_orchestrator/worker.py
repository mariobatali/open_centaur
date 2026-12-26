"""Runs one or more turns of one delegate inside its Tern tab.

python -I -m tern_orchestrator.worker <turn folder>

Inside Tern (TTY + TERM_PROGRAM=tern), opens a native TSP `chat: true` surface and emits
OSC 7501 + OSC 9;4 status updates so the tab registers as a first-class Tern agent (chat UI,
Agents widget, Notification Center, provider icon). Outside Tern (or in tests), prints plain
ANSI text. Stays alive while idle so follow-up turns (`delegate_send`) reuse the same tab.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import DelegateError, gitinfo, providers, surface, tern
from .jobs import (
    WORKER_FLAG,
    _process_birth,
    _state_lock,
    _turns,
    read_json,
    read_record,
    tab_label,
    write_json,
    write_pane_record,
)

DIM, BOLD, RED, GREEN, OFF = "\x1b[2m", "\x1b[1m", "\x1b[31m", "\x1b[32m", "\x1b[0m"
# agy prints its first event within seconds. On 2026-12-23 three parallel runs printed nothing at
# all until they were stopped by hand after ten minutes.
AGY_START_S = float(os.environ.get("TERN_ORCH_AGY_START_S") or 120)
# Between events, with no tool running. The longest whole agy turn before this rule took 258 s.
AGY_QUIET_S = float(os.environ.get("TERN_ORCH_AGY_QUIET_S") or 600)
# A whole turn of any provider, both agy attempts included. Claude prints nothing until it is done, so
# only the clock can tell that it hangs.
WALL_TIMEOUT_S = float(os.environ.get("TERN_ORCH_WALL_TIMEOUT_S") or 3600)
# Bounded: a dev server the agent left running holds its output pipes open for good.
PIPE_WAIT_S = 5
MARK = {"completed": "✓", "failed": "✗", "stopped": "■"}
_CONTROLS = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)


class Screen:
    """Plain ANSI fallback when stdout is not a Tern TTY."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._live = sys.stdout.isatty()

    def _write(self, text: str) -> None:
        with self._lock:
            sys.stdout.write(("\r\x1b[2K" if self._live else "") + text)
            sys.stdout.flush()

    def line(self, text: str, color: str = "") -> None:
        text = _CONTROLS.sub("", text)
        self._write((f"{color}{text}{OFF}" if color else text) + "\n")

    def clock(self, seconds: float) -> None:
        if self._live:
            self._write(f"{DIM}working {int(seconds) // 60}:{int(seconds) % 60:02}{OFF}")


def _pane_id(job: dict[str, Any]) -> int | None:
    raw = os.environ.get("TERN_PANE")
    if raw and raw.strip().isdigit():
        val = int(raw.strip())
        if val != job.get("parent_pane"):
            return val
    pane = job.get("pane")
    return pane if isinstance(pane, int) else None


def name_tab(name: str, parent_pane: int | None = None) -> None:
    """A name set this way outlives the program; a terminal title is dropped when it exits."""
    if pane := os.environ.get("TERN_PANE"):
        if parent_pane is not None and pane.strip().isdigit() and int(pane.strip()) == parent_pane:
            return
        try:
            if tern.has_own_tab(int(pane)):
                tern.rename(pane, name)
        except (DelegateError, OSError, ValueError):
            pass  # only a label


def kill_tree(proc: subprocess.Popen) -> None:
    """The CLI and everything it started. codex.cmd alone is three processes deep."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                check=False,
                timeout=10,
                capture_output=True,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass  # fall back to the child handle
    if proc.poll() is None:
        proc.kill()


class _JobLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION including the six IO_COUNTERS fields."""

    _fields_ = [
        ("process_time", ctypes.c_int64),
        ("job_time", ctypes.c_int64),
        ("flags", ctypes.c_uint32),
        ("min_ws", ctypes.c_size_t),
        ("max_ws", ctypes.c_size_t),
        ("active_processes", ctypes.c_uint32),
        ("affinity", ctypes.c_size_t),
        ("priority", ctypes.c_uint32),
        ("scheduling", ctypes.c_uint32),
        ("io", ctypes.c_uint64 * 6),
        ("memory", ctypes.c_size_t * 4),
    ]


def _kill_on_close_job(proc: subprocess.Popen) -> ctypes.c_void_p | None:
    """An anonymous, non-inheritable handle dies with the worker, including on taskkill."""
    if os.name != "nt":
        return None
    kernel = ctypes.windll.kernel32
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
    if not job:
        return None
    limits = _JobLimits()
    limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if kernel.SetInformationJobObject(
        job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
    ) and kernel.AssignProcessToJobObject(job, ctypes.c_void_p(int(proc._handle))):
        return job
    kernel.CloseHandle(job)  # nested jobs may be disallowed; retain taskkill fallback
    return None


def _validate_argv(provider: str, argv: Any) -> None:
    if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
        raise DelegateError("invalid worker argv")
    cli = providers.get(provider)
    # Only the repository's fixture, never arbitrary Python or a script named by the spec.
    fixture = Path(__file__).resolve().parents[2] / "tests" / "fake_cli.py"
    if os.environ.get("TERN_ORCH_HOME") and argv[:2] == [sys.executable, str(fixture)]:
        return
    expected = providers.find_exe(cli)
    if not Path(argv[0]).is_absolute() or argv[: len(expected)] != expected:
        raise DelegateError(f"worker executable does not match the {provider} CLI on PATH")


@dataclass
class Attempt:
    """One run of the CLI. A reader left over from the first attempt can't touch the second."""

    argv: list[str]
    suffix: str = ""  # of its log files
    at: float = field(default_factory=time.time)  # when it last printed something
    spoke: bool = False  # printed at least one event
    tools: set = field(default_factory=set)  # running right now
    code: int | None = None
    stopped: bool = False
    hung: str | None = None
    over: bool = False  # what a leftover process prints later is logged, not shown


def run(
    turn: Path,
    turn_num: int,
    screen: Screen | None,
    surf: surface.SurfaceScreen | None,
) -> dict[str, Any]:
    job, spec = read_json(turn.parent / "job.json"), read_json(turn / "spec.json")
    provider, started = job["provider"], time.time()
    if (turn / "stop").exists():
        return {"status": "stopped", "error": "stopped before it started", "session_id": None}

    env = {k: v for k, v in os.environ.items() if k.upper() not in providers.API_KEY_VARS}
    env[WORKER_FLAG] = "1"
    env.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")

    def pump_stdout(stream, attempt: Attempt) -> None:
        with (turn / f"stdout{attempt.suffix}.log").open("ab") as log:
            for raw in stream:
                log.write(raw)
                log.flush()
                attempt.at, attempt.spoke = time.time(), True
                try:
                    line = raw.decode("utf-8", "replace").rstrip()
                    ev = providers.parse_stream_event(provider, line)
                    if ev and ev["kind"] == "tool_start":
                        attempt.tools.add(ev.get("id"))
                    elif ev and ev["kind"] == "tool_end":
                        attempt.tools.discard(ev.get("id"))
                    if attempt.over:
                        continue
                    if surf is not None:
                        if ev:
                            surf.handle_event(turn_num, ev)
                    elif screen is not None and (text := providers.describe_event(provider, line)):
                        screen.line(text)
                except Exception:  # noqa: BLE001, S112
                    continue  # keep draining the pipe; raw event is already in the log

    def pump_stderr(stream, attempt: Attempt) -> None:
        with (turn / f"stderr{attempt.suffix}.log").open("ab") as log:
            for raw in stream:
                log.write(raw)
                log.flush()
                attempt.at = time.time()
                if screen is not None:
                    line = raw.decode("utf-8", "replace").rstrip()
                    if line:
                        try:
                            screen.line(line, DIM)
                        except OSError:
                            pass

    def silence(attempt: Attempt) -> str | None:
        """Why agy counts as hung, or None."""
        # A chat opened before agy streamed still asks for plain json, which is silent until the end.
        if provider != "agy" or "stream-json" not in attempt.argv or attempt.tools:
            return None
        quiet, limit = time.time() - attempt.at, AGY_QUIET_S if attempt.spoke else AGY_START_S
        if quiet < limit:
            return None
        return f"agy {'went silent' if attempt.spoke else 'never started'}: no output for {quiet:.0f}s"

    def overdue() -> str | None:
        """Why the turn counts as hung whatever it prints, or None."""
        if time.time() - started < WALL_TIMEOUT_S:
            return None
        return f"{provider} timed out: the turn ran longer than {WALL_TIMEOUT_S:.0f}s"

    def launch(argv: list[str], suffix: str = "") -> Attempt:
        _validate_argv(provider, argv)
        attempt = Attempt(argv, suffix)
        if (turn / "stop").exists():
            attempt.stopped = True
            return attempt
        proc = subprocess.Popen(
            argv,
            cwd=job["cwd"],
            env=env,
            stdin=subprocess.PIPE if spec["stdin"] is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            # Builds and tests started by a delegate take this over, so they give way to the owner's own programs.
            # CREATE_NO_WINDOW keeps Windows cmd.exe wrappers (codex.cmd) from clobbering Tern's pane title.
            creationflags=(
                getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            ),
        )

        def feed() -> None:
            try:
                proc.stdin.write(spec["stdin"].encode("utf-8"))
                proc.stdin.close()
            except OSError:
                pass  # it exited before reading; its output says why

        handle = _kill_on_close_job(proc)
        child_file = turn / "child.json"
        try:
            write_json(child_file, {"pid": proc.pid, "birth": _process_birth(proc.pid)})
            pumps = [
                threading.Thread(target=pump_stdout, args=(proc.stdout, attempt), daemon=True),
                threading.Thread(target=pump_stderr, args=(proc.stderr, attempt), daemon=True),
            ]
            for thread in pumps:
                thread.start()
            if spec["stdin"] is not None:
                threading.Thread(target=feed, daemon=True).start()

            while proc.poll() is None:
                try:
                    if (turn / "stop").exists():
                        attempt.stopped = True
                        break
                    if reason := silence(attempt) or overdue():
                        attempt.hung = reason
                        break
                    if screen is not None:
                        screen.clock(time.time() - started)
                    time.sleep(0.5)
                except KeyboardInterrupt:  # Ctrl+C in the tab
                    (turn / "stop").touch()
        finally:
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
            elif proc.poll() is None:
                kill_tree(proc)
            proc.wait(10)
            child_file.unlink(missing_ok=True)
        for thread in pumps:
            thread.join(PIPE_WAIT_S)
        attempt.code, attempt.over = proc.returncode, True
        return attempt

    def read(name: str) -> str:
        log = turn / name  # missing when it was stopped before the launch
        return log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""

    def rescue(parsed: dict[str, Any], attempt: Attempt) -> tuple[str, list[str]] | None:
        """agy only, once per turn: what to say in the tab, and the command that tries again."""
        if provider != "agy" or not isinstance(spec.get("exe"), int) or overdue():
            return None
        if attempt.hung:
            # Nothing happened yet, so starting over is safe. A run that went quiet later may have
            # edited files: leave that one to the lead.
            if attempt.spoke:
                return None
            return attempt.hung + "; starting it once more", spec["argv"]
        if not (parsed["denied"] and parsed["session_id"] and not parsed["text"].strip()):
            return None
        argv, _ = providers.build_command(
            provider,
            spec["argv"][: spec["exe"]],
            providers.AGY_RESCUE_PROMPT,
            job["cwd"],
            model=job["model"],
            effort=job["effort"],
            access=job["access"],
            resume=parsed["session_id"],
            in_git=job["git"] is not None,
        )
        return "a blocked command ended the run; resuming it once", argv

    attempt = launch(spec["argv"])
    parsed = providers.parse_output(provider, read("stdout.log"), attempt.code or 0)
    errors, rescued = read("stderr.log"), None
    if not attempt.stopped and (again := rescue(parsed, attempt)):
        why, argv = again
        first, first_code = parsed, attempt.code
        if screen is not None:
            screen.line(why, DIM)
        attempt = launch(argv, "-2")
        if attempt.code is None:  # stopped before it was launched
            attempt.code = first_code
        else:
            rescued = why
            parsed = providers.parse_output(provider, read("stdout-2.log"), attempt.code)
            parsed["denied"] = list(dict.fromkeys([*first["denied"], *parsed["denied"]]))
            parsed["session_id"] = parsed["session_id"] or first["session_id"]
            parsed["usage"] = _add(first["usage"], parsed["usage"])
            errors += "\n" + read("stderr-2.log")
    stderr = "\n".join(
        line for line in errors.splitlines() if "Reading prompt from stdin" not in line
    ).strip()
    ok = parsed.pop("ok") and not attempt.hung
    thread_usage = parsed["usage"] if provider == "codex" else None
    if thread_usage:  # Codex counts from the start of the thread, the others per turn
        parsed["usage"] = _since(thread_usage, _codex_usage_before(turn))
    if attempt.stopped:
        parsed["error"] = "stopped on request"
    elif attempt.hung:
        parsed["error"] = attempt.hung
    return {
        "status": "stopped" if attempt.stopped else "completed" if ok else "failed",
        "exit_code": attempt.code,
        **parsed,
        **({"rescued": rescued} if rescued else {}),
        **({"thread_usage": thread_usage} if thread_usage else {}),
        "session_id": parsed["session_id"] or spec["session_id"],
        "stderr": stderr[-1000:],
        "changes": gitinfo.changes(job["git"]),
        "seconds": round(time.time() - started, 1),
    }


def _codex_usage_before(turn: Path) -> dict[str, int]:
    """What the thread had used when this turn began, from the last turn that says."""
    for number in range(int(turn.name.removeprefix("turn-")) - 1, 0, -1):
        result = read_record(turn.parent / f"turn-{number}" / "result.json")
        if used := result.get("thread_usage") or result.get("usage"):  # older results kept the total
            return used
    return {}


def _since(total: dict[str, int], before: dict[str, int]) -> dict[str, int]:
    used = {key: value - (before.get(key) or 0) for key, value in total.items()}
    return total if any(value < 0 for value in used.values()) else used


def _add(a: dict[str, int] | None, b: dict[str, int] | None) -> dict[str, int] | None:
    """The tokens of both attempts."""
    if not a or not b:
        return a or b
    return {key: a.get(key, 0) + b.get(key, 0) for key in {**a, **b}}


def _owns_worker(job_dir: Path, worker_gen: str) -> bool:
    owner = read_json(job_dir / "worker.json")
    return isinstance(owner, dict) and owner.get("worker_gen") == worker_gen


def _claim_turn(turn: Path, worker_gen: str, *, initial: bool) -> bool:
    """A claim is permanent, even if the winner dies before launching the provider."""
    job_dir = turn.parent
    with _state_lock():
        if (
            not (turn / "spec.json").is_file()
            or (turn / "result.json").exists()
            or (job_dir / "shutdown").exists()
            or _turns(job_dir)[-1] != turn
            or (not initial and not _owns_worker(job_dir, worker_gen))
        ):
            return False
        owner = {"pid": os.getpid(), "worker_gen": worker_gen}
        try:
            with (turn / "claim.json").open("x", encoding="utf-8") as claim:
                json.dump(owner, claim)
        except FileExistsError:
            return False
        if initial:
            owner["pane"] = _pane_id(read_json(job_dir / "job.json"))
            write_json(job_dir / "worker.json", owner)
        (job_dir / "worker.heartbeat").touch()
        (turn / "heartbeat").touch()
        return True


def _heartbeat_loop(
    job_dir: Path, active_turn: list[Path | None], stop_ev: threading.Event, worker_gen: str
) -> None:
    worker_hb = job_dir / "worker.heartbeat"
    while not stop_ev.is_set():
        try:
            if not _owns_worker(job_dir, worker_gen):
                return
            worker_hb.touch()
        except OSError:
            pass
        cur = active_turn[0]
        if cur is not None:
            try:
                (cur / "heartbeat").touch()
            except OSError:
                pass
        stop_ev.wait(1.0)


def _update_pane(
    job: dict[str, Any], pane: int | None, status: str, turn_num: int, worker_gen: str
) -> None:
    if pane is None:
        return
    try:
        write_pane_record(
            job, pane, status=status, turn=turn_num, worker_pid=os.getpid(), worker_gen=worker_gen
        )
    except OSError:
        pass


def _replay_prior_turns(job_dir: Path, before_turn: int, surf: surface.SurfaceScreen) -> None:
    for n in range(1, before_turn):
        prev = job_dir / f"turn-{n}"
        prompt_file = prev / "prompt.md"
        result = read_json(prev / "result.json")
        if prompt_file.is_file() and isinstance(result, dict):
            prompt = prompt_file.read_text(encoding="utf-8", errors="replace")
            surf.replay_turn(n, prompt, result)


def _run_one_turn(
    job_dir: Path,
    turn_num: int,
    pane: int | None,
    screen: Screen | None,
    surf: surface.SurfaceScreen | None,
    active_turn: list[Path | None],
    worker_gen: str,
) -> dict[str, Any]:
    turn = job_dir / f"turn-{turn_num}"
    job = read_json(job_dir / "job.json")
    pane = _pane_id(job) or pane
    prompt = (turn / "prompt.md").read_text(encoding="utf-8").strip()
    name = f"{job['id']} · {job['label']}"
    if job.get("compact"):
        name = f"{job['provider']} · {tab_label(job)}"
    prefix = "↳ " if job.get("parent_pane") else ""

    active_turn[0] = turn
    try:
        (turn / "heartbeat").touch()
    except OSError:
        pass
    _update_pane(job, pane, "running", turn_num, worker_gen)
    name_tab(f"{prefix}● {name}", job.get("parent_pane"))

    if surf is not None:
        surf.start_turn(turn_num, prompt)
    elif screen is not None:
        options = " · ".join(filter(None, (job["model"], job["effort"], job["access"], turn.name)))
        screen.line(f"{job['id']} {options}", BOLD)
        screen.line(job["cwd"] + "\n", DIM)
        screen.line(prompt + "\n")

    try:
        result = run(turn, turn_num, screen, surf)
    except Exception as e:  # noqa: BLE001 - report the failure to the caller via result.json
        result = {"status": "failed", "error": f"worker: {type(e).__name__}: {e}"}

    state = result["status"]
    with _state_lock():
        if _owns_worker(job_dir, worker_gen):
            job = read_json(job_dir / "job.json") or job
            pane = _pane_id(job) or pane
            _update_pane(job, pane, state, turn_num, worker_gen)
        write_json(turn / "result.json", result)
    active_turn[0] = None

    if surf is not None:
        surf.finish_turn(turn_num, result)
    elif screen is not None:
        if job["provider"] != "codex" and result.get("text"):  # Codex already streamed its answer
            screen.line(result["text"].strip())
        color = GREEN if state == "completed" else RED
        screen.line(f"\n{MARK[state]} {state} {result.get('seconds', 0)}s", color)
        if result.get("error"):
            screen.line(result["error"], RED)
        diff = result.get("changes") or {}
        if diff.get("diff_stat"):
            screen.line(diff["diff_stat"])
        for new in diff.get("new_files", []):
            screen.line(f" {new} (new)")
        for modified in diff.get("modified_untracked", []):
            screen.line(f" {modified} (modified untracked)")
    name_tab(f"{prefix}{MARK[state]} {name}", job.get("parent_pane"))
    return result


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    turn = Path(sys.argv[1])
    job_dir = turn.parent
    turn_num = int(turn.name.removeprefix("turn-"))
    worker_gen = uuid.uuid4().hex
    if not _claim_turn(turn, worker_gen, initial=True):
        return 0
    job = read_json(job_dir / "job.json")
    pane = _pane_id(job)

    active_turn: list[Path | None] = [turn]
    stop_hb = threading.Event()
    threading.Thread(
        target=_heartbeat_loop, args=(job_dir, active_turn, stop_hb, worker_gen), daemon=True
    ).start()

    use_surface = surface.is_tern_tty()
    surf = surface.SurfaceScreen(job) if use_surface else None
    screen = None if use_surface else Screen()

    if surf is not None:
        surf.open()
        if turn_num > 1:
            _replay_prior_turns(job_dir, turn_num, surf)

    last_result: dict[str, Any] = {"status": "completed"}
    try:
        last_result = _run_one_turn(job_dir, turn_num, pane, screen, surf, active_turn, worker_gen)
        # Stay alive while idle so follow-up turns (`delegate_send`) reuse this tab and surface.
        while True:
            if (job_dir / "shutdown").exists():
                break
            if not _owns_worker(job_dir, worker_gen):
                break
            next_turn = turn_num + 1
            turn = job_dir / f"turn-{next_turn}"
            if (turn / "spec.json").is_file():
                if not _claim_turn(turn, worker_gen, initial=False):
                    break
                turn_num = next_turn
                last_result = _run_one_turn(
                    job_dir, turn_num, pane, screen, surf, active_turn, worker_gen
                )
                continue
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        stop_hb.set()
        if surf is not None:
            surf.close(keep=True)

    return 0 if last_result.get("status") == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
