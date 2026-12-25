"""Delegates on disk. The MCP server and the worker in the tab share only these files.

    .state/jobs/<delegate id>/
        job.json              fixed at spawn: provider, options, folders, git baseline
        turn-1/               one folder per prompt
            prompt.md (with team notes)  spec.json  stdout.log  stderr.log  (stdout-2.log for a second attempt)
            heartbeat         touched every second while the worker lives
            stop              created to ask the worker to stop
            result.json       written once, when the turn ends

Files rather than memory, so a delegate outlives the chat that started it and any chat
can pick it up.
"""

from __future__ import annotations

import ctypes
import functools
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from typing import Any

from . import DelegateError, gitinfo, panel, providers, recall, teamnotes, tern

_PROJECT = Path(__file__).resolve().parents[2]
_ID = re.compile(r"[a-z]+-[0-9a-f]{6}")

STARTING_FOR = 60.0  # a tab opens PowerShell and its profile before the worker
STALE_AFTER = 15.0
MAX_TEXT = 12_000
WORKER_FLAG = "TERN_ORCH_WORKER"
ACTIVE = ("starting", "running")


def state_home() -> Path:
    return Path(os.environ.get("TERN_ORCH_HOME") or _PROJECT / ".state")


@functools.lru_cache(maxsize=32)
def _restrict_acl(path: Path) -> None:
    """Replace inherited AND explicit grants with a protected, inheritable DACL."""
    if os.name != "nt":
        return
    kernel, security = ctypes.windll.kernel32, ctypes.windll.advapi32
    token, sid, descriptor = ctypes.c_void_p(), ctypes.c_wchar_p(), ctypes.c_void_p()
    try:
        if not security.OpenProcessToken(ctypes.c_void_p(-1), 8, ctypes.byref(token)):
            return
        # A restricted token also needs a sandbox capability ACE. Removing it locks
        # the harness out of its own temp directory. Only the host should set the ACL.
        if security.IsTokenRestricted(token):
            return
        size = ctypes.c_ulong()
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        user = ctypes.create_string_buffer(size.value)
        if not security.GetTokenInformation(token, 1, user, size, ctypes.byref(size)):
            return
        if not security.ConvertSidToStringSidW(
            ctypes.c_void_p.from_buffer(user), ctypes.byref(sid)
        ):
            return
        sddl = f"D:P(A;OICI;FA;;;{sid.value})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
        if security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None
        ):
            # DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION
            security.SetFileSecurityW(str(path), 0x80000004, descriptor)
    finally:
        if descriptor:
            kernel.LocalFree(descriptor)
        if sid:
            kernel.LocalFree(sid)
        if token:
            kernel.CloseHandle(token)


def _state_dir(name: str) -> Path:
    home = state_home()
    for folder in (home, home / name):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if folder.is_symlink() or folder.is_junction():
            raise DelegateError(f"refusing redirected state directory: {folder}")
        _restrict_acl(folder)
    return home / name


@contextmanager
def _state_lock(name: str = "jobs"):
    """Short interprocess lock for publishing state vs pruning. OS releases on crash.

    Keep lock files outside prunable folders. Only nest in jobs -> panes order.
    """
    _state_dir(name)
    with (state_home() / f".{name}.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # closing the file drops the lock


def worktree_home() -> Path:
    # Beside the projects, not inside this one: uv, cargo and agents all read config from
    # parent folders, and a worktree under here would pick up ours.
    return Path(os.environ.get("TERN_ORCH_WORKTREES") or panel.workspace_root(_PROJECT) / ".tern_worktrees")


def write_json(path: Path, value: Any) -> None:
    """Whole or not at all, so a reader never sees half a file."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: someone has it open right now
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def read_json(path: Path) -> Any | None:
    for attempt in range(20):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def read_record(path: Path) -> dict[str, Any]:
    """For what is nice to know but must not stop the work: a file that can't be read is empty."""
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _job_dir(delegate_id: str) -> Path:
    path = state_home() / "jobs" / delegate_id
    if not _ID.fullmatch(delegate_id) or not (path / "job.json").is_file():
        raise DelegateError(f"no delegate called {delegate_id!r}")
    return path


def _turns(job_dir: Path) -> list[Path]:
    return sorted(job_dir.glob("turn-*"), key=lambda p: int(p.name.removeprefix("turn-")))


def all_ids() -> list[str]:
    """Newest first."""
    dirs = [p.parent for p in (state_home() / "jobs").glob("*/job.json")]
    return [p.name for p in sorted(dirs, key=lambda p: p.stat().st_ctime, reverse=True)]


def _job_activity_time(job_dir: Path) -> float:
    """Most recent modification time across a job directory and its turns."""
    latest = 0.0
    for candidate in (job_dir, job_dir / "job.json", job_dir / "worker.heartbeat"):
        try:
            latest = max(latest, candidate.stat().st_mtime)
        except OSError:
            pass
    for turn in _turns(job_dir):
        for name in ("result.json", "heartbeat", "spec.json"):
            try:
                latest = max(latest, (turn / name).stat().st_mtime)
            except OSError:
                pass
        try:
            latest = max(latest, turn.stat().st_mtime)
        except OSError:
            pass
    return latest


def _active_job(job_dir: Path, turns: list[Path]) -> bool:
    if _worker_process_alive(job_dir):
        return True
    if turns and _turn_status(turns[-1])[0] in ACTIVE:
        return True
    return any(_live_child(turn) is not None for turn in turns)


def prune_old_state(max_age_days: int = 14, *, dry_run: bool = False) -> dict[str, Any]:
    """Remove expired inactive job directories and stale pane records under `.state/`.

    Never deletes jobs that are currently starting/running or have a live worker process.
    """
    if max_age_days < 0:
        raise ValueError("max_age_days must be >= 0")

    cutoff = time.time() - max_age_days * 86400.0
    removed_jobs: list[str] = []
    skipped_active: list[str] = []
    removed_panes: list[int] = []
    errors: list[str] = []

    jobs_root = state_home() / "jobs"
    old_panes: set[int] = set()
    if jobs_root.is_dir():
        for job_dir in sorted(jobs_root.iterdir()):
            if (
                not job_dir.is_dir()
                or not _ID.fullmatch(job_dir.name)
                or job_dir.is_symlink()
                or job_dir.is_junction()
            ):
                continue
            delegate_id = job_dir.name
            try:
                turns = _turns(job_dir)
                if _active_job(job_dir, turns):
                    skipped_active.append(delegate_id)
                    continue
                if _job_activity_time(job_dir) > cutoff:
                    continue
                with nullcontext() if dry_run else _state_lock():
                    if not job_dir.is_dir():
                        continue
                    job_meta = read_json(job_dir / "job.json") or {}
                    current = _turns(job_dir)
                    if current != turns or _active_job(job_dir, current):
                        skipped_active.append(delegate_id)
                        continue
                    if _job_activity_time(job_dir) > cutoff:
                        continue
                    if not dry_run:
                        shutil.rmtree(job_dir)
                    removed_jobs.append(delegate_id)
                    if isinstance(job_meta.get("pane"), int):
                        old_panes.add(job_meta["pane"])
            except (OSError, ValueError) as exc:
                errors.append(f"jobs/{delegate_id}: {exc}")

    panes_root = state_home() / "panes"
    if panes_root.is_dir():
        for pane_file in sorted(panes_root.glob("*.json")):
            if not pane_file.stem.isdigit():
                continue
            pane_num = int(pane_file.stem)
            try:
                with nullcontext() if dry_run else _state_lock("panes"):
                    rec = read_json(pane_file)
                    rec_id = rec.get("delegate_id") if isinstance(rec, dict) else None
                    if not isinstance(rec_id, str) or not _ID.fullmatch(rec_id):
                        continue
                    if rec_id not in removed_jobs:
                        if pane_num in old_panes or (jobs_root / rec_id).exists():
                            continue  # reused pane or a job that survived the sweep
                        if pane_file.stat().st_mtime > cutoff:
                            continue
                    if not dry_run:
                        pane_file.unlink()
                    removed_panes.append(pane_num)
            except (OSError, ValueError) as exc:
                errors.append(f"panes/{pane_file.name}: {exc}")

    return {
        "max_age_days": max_age_days,
        "dry_run": dry_run,
        "removed_jobs": removed_jobs,
        "removed_panes": removed_panes,
        "skipped_active": skipped_active,
        "errors": errors,
    }


def _one_line(text: str) -> str:
    """Safe inside a terminal title: no newlines, no escape codes."""
    return "".join(c for c in " ".join(text.split()) if c.isprintable())[:60]


def tab_label(job: dict[str, Any]) -> str:
    label = job["label"]
    if not job.get("compact"):
        return label
    # The existing Luau plugin cuts titles at 34 bytes. Stay inside that
    # boundary even for multibyte labels, without splitting a UTF-8 character.
    if len(label) <= 24 and len(label.encode()) <= 34:
        return label
    return label[:23].encode()[:31].decode(errors="ignore").rstrip() + "\u2026"


def _origin_pane() -> int | None:
    raw = os.environ.get("TERN_PANE")
    if raw and raw.strip().isdigit():
        return int(raw.strip())
    return None


def lead_pane() -> int | None:
    """The pane of the chat that is calling. All OMP chats share one MCP server, whose TERN_PANE is the first
    one's, so for OMP it is the chat that wrote to its file last: the one that just saved this very call."""
    pane = _origin_pane()
    if pane is None:
        return None
    try:
        chats = tern.omp_chats()
    except DelegateError:
        return pane
    if pane not in chats:
        return pane

    def written(at: int) -> float:
        try:
            return chats[at].stat().st_mtime
        except OSError:
            return 0.0

    return max(chats, key=lambda at: (written(at), at == pane))


_CHAT = uuid.uuid4().hex  # each chat runs its own MCP server


def _team(pane: int | None) -> str:
    """The lead chat. Its pane outlives a restarted MCP server, so that comes first."""
    return f"{_origin_window() or ''}/{pane}" if pane is not None else _CHAT


def _team_notes(job: dict[str, Any], since: float = 0.0) -> list[teamnotes.Note]:
    """What this job's other delegates left behind after `since`. Never a reason not to start."""
    found: list[teamnotes.Note] = []
    oldest = max(since, time.time() - teamnotes.MAX_AGE_S)
    for job_dir in (state_home() / "jobs").glob("*-*"):
        try:
            other = read_record(job_dir / "job.json")
            if (
                other.get("id") in (None, job["id"])
                or other.get("notes") not in ("share", "blind")
                or (other.get("team"), other.get("repo")) != (job["team"], job["repo"])
            ):
                continue
            found += _notes_left(job_dir, other["id"], oldest)
        except (OSError, ValueError):
            continue
    return found


def _notes_left(job_dir: Path, author: str, oldest: float) -> list[teamnotes.Note]:
    found: list[teamnotes.Note] = []
    for turn in _turns(job_dir):
        result = turn / "result.json"
        if result.is_file() and (at := result.stat().st_mtime) > oldest:
            text = read_record(result).get("text")
            found += teamnotes.parse(text if isinstance(text, str) else "", author, at)
    return found


def board() -> dict[str, list[Any]]:
    """Who works where, and what they noted, for `centaur status` and `centaur brief`."""
    agents, notes, oldest = [], [], time.time() - teamnotes.MAX_AGE_S
    for job_dir in (state_home() / "jobs").glob("*-*"):
        try:
            job, turns = read_record(job_dir / "job.json"), _turns(job_dir)
            if not (job.get("id") and turns):
                continue
            state, _ = _turn_status(turns[-1])
            signs = [p for p in (turns[-1], turns[-1] / "heartbeat", turns[-1] / "result.json") if p.exists()]
            at = max(p.stat().st_mtime for p in signs)
            if state not in ACTIVE and at < oldest:
                continue
            agents.append({
                "app": "Tern",
                "name": job["label"],
                "model": f"{job['model']} {job['effort']}",
                "folder": job["cwd"],
                "state": "working" if state in ACTIVE else {"completed": "done", "stopped": "stopped"}.get(state, "failed"),
                "at": at,
            })
            if job.get("notes") in ("share", "blind"):
                notes += [
                    {"app": "Tern", "author": n.author, "kind": n.kind, "text": n.text, "folder": job["cwd"], "at": n.at}
                    for n in _notes_left(job_dir, job["id"], oldest)
                ]
        except (OSError, ValueError, LookupError, TypeError, AttributeError):  # one damaged record
            continue
    return {"agents": agents, "notes": notes, "sessions": _sessions()}


def _sessions() -> list[str]:
    """The apps' own ids of delegates' chats, so `centaur chats` can leave them out."""
    found = set()
    for path in (state_home() / "jobs").glob("*-*/turn-*/*.json"):
        if path.name in ("spec.json", "result.json") and (session := read_record(path).get("session_id")):
            found.add(str(session))
    for path in (state_home() / "jobs").glob("agy-*/turn-*/stdout.log"):  # agy names its chat itself, in its first line
        if not (path.parent / "result.json").exists():
            with suppress(OSError), path.open(encoding="utf-8", errors="replace") as file:
                found.update(re.findall(r'"conversation_id":\s*"([^"]+)"', file.readline(4096)))
    return sorted(found)


def _origin_window() -> str | None:
    if "TERN_WINDOW_KEY" in os.environ:
        return os.environ["TERN_WINDOW_KEY"]
    return None


def pane_record_path(pane: int) -> Path:
    return state_home() / "panes" / f"{pane}.json"


def write_pane_record(
    job: dict[str, Any],
    pane: int,
    *,
    status: str,
    turn: int,
    worker_pid: int | None = None,
    worker_gen: str | None = None,
) -> None:
    """Small per-pane index read by the Tern window plugin to attach & label delegate tabs."""
    path = pane_record_path(pane)
    with _state_lock("panes"):
        previous = read_json(path)
        if isinstance(previous, dict) and previous.get("delegate_id") == job["id"]:
            old_turn = previous.get("turn", 0)
            if old_turn > turn or (
                old_turn == turn and (status == "starting" or previous.get("status") not in ACTIVE)
            ):
                return
        write_json(
            path,
            {
                "delegate_id": job["id"],
                "pane": pane,
                "parent_pane": job.get("parent_pane"),
                "parent_window": job.get("parent_window"),
                "provider": job["provider"],
                "model": job.get("model"),
                "effort": job.get("effort"),
                "label": tab_label(job),
                "status": status,
                "turn": turn,
                "worker_pid": worker_pid,
                "worker_gen": worker_gen,
                "created_at": job.get("created_at", time.time()),
            },
        )


def remove_pane_record(pane: int, delegate_id: str | None = None) -> None:
    try:
        with _state_lock("panes"):
            path = pane_record_path(pane)
            rec = read_json(path)
            if delegate_id is None or (
                isinstance(rec, dict) and rec.get("delegate_id") == delegate_id
            ):
                path.unlink(missing_ok=True)
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        open_process = ctypes.windll.kernel32.OpenProcess
        open_process.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _process_birth(pid: int) -> int | None:
    """Pair PIDs with creation times so a stale child record cannot kill a reused PID."""
    if os.name != "nt":
        try:
            return Path(f"/proc/{pid}").stat().st_ctime_ns
        except OSError:
            return None
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x1000, False, pid))
    if not handle:
        return None
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return times[0].value
        return None
    finally:
        kernel.CloseHandle(handle)


def _live_child(turn: Path) -> int | None:
    record = read_json(turn / "child.json")
    if not isinstance(record, dict):
        return None
    pid = record.get("pid")
    if type(pid) is not int or pid <= 1 or pid == os.getpid() or not _pid_alive(pid):
        return None
    if record.get("birth") is not None and record["birth"] == _process_birth(pid):
        return pid
    return None


def _stop_orphan(turn: Path) -> None:
    if (pid := _live_child(turn)) is not None:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    check=False,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            if _live_child(turn) == pid:
                # taskkill needs WMI in environments where TerminateProcess still works.
                os.kill(pid, signal.SIGTERM)
                for _ in range(20):
                    if not _pid_alive(pid):
                        break
                    time.sleep(0.05)
        else:
            os.kill(pid, signal.SIGKILL)
        if _live_child(turn) is not None:
            raise DelegateError(f"could not stop surviving provider process {pid}")
    (turn / "child.json").unlink(missing_ok=True)


def _worker_alive(job_dir: Path) -> bool:
    return not (job_dir / "shutdown").exists() and _worker_process_alive(job_dir)


def _worker_process_alive(job_dir: Path) -> bool:
    info = read_json(job_dir / "worker.json")
    if not isinstance(info, dict) or not isinstance(info.get("pid"), int):
        return False
    if not _pid_alive(info["pid"]):
        return False
    try:
        age = time.time() - (job_dir / "worker.heartbeat").stat().st_mtime
    except FileNotFoundError:
        return False
    return age <= STALE_AFTER


# -- starting ----------------------------------------------------------------------------


def spawn(
    provider: str,
    prompt: str,
    cwd: str,
    model: str | None = None,
    effort: str | None = None,
    access: str = "write",
    worktree: bool = False,
    label: str | None = None,
    compact: bool = False,
    notes: str = "off",
) -> str:
    p = providers.get(provider)
    if notes not in teamnotes.MODES:
        raise DelegateError(f"notes must be one of {', '.join(teamnotes.MODES)}")
    model, effort = model or p.default_model, effort or p.default_effort
    providers.check_options(p, model, effort, access)
    if worktree and access == "read":
        raise DelegateError(
            "worktree=True requires write access; read delegates cannot create worktrees"
        )
    folder = Path(cwd)
    if not folder.is_absolute() or not folder.is_dir():
        raise DelegateError(f"cwd must be an existing absolute folder: {cwd}")
    folder = folder.resolve()
    exe = providers.find_exe(p)
    lead = lead_pane()

    delegate_id = f"{provider}-{secrets.token_hex(3)}"
    tree = gitinfo.add_worktree(folder, worktree_home(), delegate_id) if worktree else None
    try:
        run_in = Path(tree["cwd"]) if tree else folder
        job = {
            "id": delegate_id,
            "provider": provider,
            "label": _one_line(label or prompt),
            "compact": compact,
            "model": model,
            "effort": effort,
            "access": access,
            "cwd": str(run_in),
            "worktree": tree,
            "git": gitinfo.snapshot(run_in, read_only=access == "read"),
            "parent_pane": lead,
            "parent_window": _origin_window(),
            "notes": notes,
            "team": _team(lead),
            "repo": gitinfo.repo_key(folder),
            "pane": None,
            "created_at": time.time(),
        }
        known = recall.lines(prompt, folder) if notes == "share" else ""  # may take seconds: not under the lock
        with _state_lock():
            turn = _start_turn(job, exe, prompt, number=1, resume=None, known=known)
    except Exception:
        if tree:
            gitinfo.drop_unused_worktree(tree)
        raise
    # After new_tab is invoked even an exception may mean the worker is using the tree.
    _launch_worker(job, turn)
    return delegate_id


def send(delegate_id: str, prompt: str) -> None:
    with _state_lock():
        job_dir = _job_dir(delegate_id)
        job = read_json(job_dir / "job.json")
        state = status(delegate_id)
        if state["status"] in ACTIVE:
            raise DelegateError(
                f"{delegate_id} is still {state['status']}; wait for it or stop it first"
            )
        if not state["session_id"]:
            raise DelegateError(
                f"{delegate_id} never got a session to resume; spawn a new delegate"
            )
        exe = providers.find_exe(providers.get(job["provider"]))
        # Unknown means now: better to miss a note than to repeat them all.
        last = read_record(_turns(job_dir)[-1] / "spec.json").get("started_at", time.time())
        turn = _start_turn(
            job, exe, prompt, number=state["turn"] + 1, resume=state["session_id"], since=last
        )
    if turn is not None:
        _launch_worker(job, turn)


def _start_turn(
    job: dict[str, Any],
    exe: list[str],
    prompt: str,
    number: int,
    resume: str | None,
    since: float = 0.0,
    known: str = "",
) -> Path | None:
    """Publish a turn under the state lock. Return its path if a new tab is needed."""
    if not prompt.strip():
        raise DelegateError("the prompt is empty")
    session = resume
    if session is None and job["provider"] == "claude":
        # Chosen up front so a Claude turn that is stopped halfway can still be resumed.
        session = str(uuid.uuid4())
    build = functools.partial(
        providers.build_command,
        job["provider"],
        exe,
        cwd=job["cwd"],
        model=job["model"],
        effort=job["effort"],
        access=job["access"],
        resume=resume,
        new_session_id=session,
        in_git=job["git"] is not None,
    )
    mode = job.get("notes", "off")  # jobs from before there were notes
    notes = _team_notes(job, since) if mode == "share" else []
    full, shared = teamnotes.brief(prompt, notes, mode, known)
    try:
        argv, stdin = build(prompt=full)
        prompt = full
    except DelegateError:  # agy's brief has to fit on a command line: the lead's own words come first
        argv, stdin = build(prompt=prompt)
        shared, known = 0, ""
    job_dir = state_home() / "jobs" / job["id"]
    if number == 1:
        job_dir.mkdir()
    turn = job_dir / f"turn-{number}"
    try:
        turn.mkdir()  # also the lock: two chats can't start the same turn
    except FileExistsError:
        raise DelegateError(f"another chat just sent {job['id']} a prompt") from None
    (turn / "prompt.md").write_text(prompt, encoding="utf-8", newline="")
    reuse = number > 1 and _worker_alive(job_dir)
    if not reuse:
        # Revoke the old generation before making the spec visible.
        (job_dir / "worker.json").unlink(missing_ok=True)
        (job_dir / "shutdown").unlink(missing_ok=True)
        job["pane"] = None
        write_json(job_dir / "job.json", job)
    # spec.json is written atomically last: a live worker polls for this file to start turn N.
    write_json(
        turn / "spec.json",
        {
            "argv": argv,
            "exe": len(exe),
            "stdin": stdin,
            "session_id": session,
            "started_at": time.time(),
            "team_notes": shared,
            "earlier_notes": known.count("\n- "),
        },
    )
    if reuse:
        if isinstance(job.get("pane"), int):
            owner = read_json(job_dir / "worker.json") or {}
            write_pane_record(
                job,
                job["pane"],
                status="starting",
                turn=number,
                worker_pid=owner.get("pid"),
                worker_gen=owner.get("worker_gen"),
            )
        return None
    return turn


def _launch_worker(job: dict[str, Any], turn: Path) -> None:
    job_dir = turn.parent
    number = int(turn.name.removeprefix("turn-"))
    try:
        # -I keeps the delegate's folder off sys.path, where its json.py could shadow ours.
        worker = [sys.executable, "-I", "-m", "tern_orchestrator.worker", str(turn)]
        block_id = tern.new_tab(Path(job["cwd"]), worker)
    except Exception as e:
        with _state_lock():
            if turn.is_dir() and not (turn / "claim.json").exists():
                write_json(
                    turn / "result.json",
                    {"status": "failed", "error": f"could not open a tab: {e}"},
                )
        raise
    if isinstance(block_id, int):
        with _state_lock():
            if not turn.is_dir() or _turns(job_dir)[-1] != turn or (job_dir / "shutdown").exists():
                return
            job["pane"] = block_id
            write_json(job_dir / "job.json", job)
            owner = read_json(job_dir / "worker.json") or {}
            state, _ = _turn_status(turn)
            write_pane_record(
                job,
                block_id,
                status=state,
                turn=number,
                worker_pid=owner.get("pid"),
                worker_gen=owner.get("worker_gen"),
            )


# -- watching ----------------------------------------------------------------------------


def _turn_status(turn: Path) -> tuple[str, dict[str, Any]]:
    for _ in range(2):  # a result can land between the two checks, so look again
        result = read_json(turn / "result.json")
        if result is not None:
            return result["status"], result
        try:
            age = time.time() - (turn / "heartbeat").stat().st_mtime
            alive, dead = "running", age > STALE_AFTER
        except FileNotFoundError:
            spec = read_json(turn / "spec.json")
            alive = "starting"
            started = (spec or {}).get("started_at")
            if started is None:
                started = turn.stat().st_mtime
            dead = time.time() - started > STARTING_FOR
        if not dead:
            return alive, {}
    return "lost", {"error": "the worker ended without a result; its tab was probably closed"}


def shared_notes(delegate_id: str, number: int, kind: str = "team_notes") -> int:
    """How many team notes (or `earlier_notes`, from the wiki and other apps) that turn's brief carried."""
    return read_record(_job_dir(delegate_id) / f"turn-{number}" / "spec.json").get(kind) or 0


def latest_turn(delegate_id: str) -> int:
    """The number of the turn a delegate is on, or was on last."""
    job_dir = _job_dir(delegate_id)
    return int(_turns(job_dir)[-1].name.removeprefix("turn-"))


def superseded(delegate_id: str, number: int) -> Path | None:
    """That turn's folder, if a newer turn has taken its place in `status`."""
    job_dir = state_home() / "jobs" / delegate_id
    try:  # Python 3.12 raises when it may not look
        newer = (job_dir / f"turn-{number + 1}").exists()
    except OSError:
        return None
    return job_dir / f"turn-{number}" if newer else None


def turn_outcome(delegate_id: str, number: int) -> dict[str, Any]:
    """How one turn stands, whatever came after it. Cheap enough to ask every second: no logs."""
    job_dir = _job_dir(delegate_id)
    turn = job_dir / f"turn-{number}"
    state, result = _turn_status(turn)
    out = {"delegate_id": delegate_id, "turn": number, "status": state, "error": result.get("error"),
           "seconds": result.get("seconds"), "label": read_record(job_dir / "job.json").get("label") or ""}
    return out


def status(delegate_id: str, full: bool = True) -> dict[str, Any]:
    job_dir = _job_dir(delegate_id)
    job = read_json(job_dir / "job.json")
    turns = _turns(job_dir)
    turn = turns[-1]
    state, result = _turn_status(turn)
    spec = read_json(turn / "spec.json") or {}
    out: dict[str, Any] = {
        "delegate_id": delegate_id,
        "status": state,
        "turn": len(turns),
        "label": job["label"],
        "provider": job["provider"],
        "model": job["model"],
        "effort": job["effort"],
        "cwd": job["cwd"],
        "seconds": result.get("seconds")
        or round(time.time() - spec.get("started_at", time.time())),
    }
    if not full:
        return out
    out["access"] = job["access"]
    out["session_id"] = result.get("session_id") or spec.get("session_id")
    if state == "lost" and not out["session_id"]:  # Codex names its session in the first event
        for name in ("stdout-2.log", "stdout.log"):  # a second attempt first
            log = turn / name
            seen = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
            if found := providers.parse_output(job["provider"], seen, 1)["session_id"]:
                out["session_id"] = found
                break
    if job["worktree"]:
        out["worktree"] = {k: job["worktree"][k] for k in ("path", "branch")}
        if job["worktree"]["uncommitted_left_behind"]:
            out["worktree"]["note"] = "started from HEAD; uncommitted work in the repo is not in it"
    if state in ACTIVE:
        return out
    text = result.get("text") or ""
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n… cut at {MAX_TEXT} characters; the rest is in result.json"
    out["text"] = text
    for key in ("error", "rescued", "denied", "changes", "usage", "stderr"):
        if result.get(key):
            out[key] = result[key]
    out["files"] = str(turn)
    return out


def stop(delegate_id: str, close_tab: bool = False, patience: float = 15.0) -> dict[str, Any]:
    job_dir = _job_dir(delegate_id)
    state = status(delegate_id)
    turn = job_dir / f"turn-{state['turn']}"
    if state["status"] in ACTIVE:
        (turn / "stop").touch()
        deadline = time.time() + patience
        while state["status"] in ACTIVE and time.time() < deadline:
            time.sleep(0.3)
            state = status(delegate_id)
    if state["status"] == "lost" or not _worker_process_alive(job_dir):
        _stop_orphan(turn)
    if close_tab:
        with _state_lock("jobs"):
            latest = _turns(job_dir)[-1]
            latest_state, _ = _turn_status(latest)
            if latest != turn or latest_state in ACTIVE:
                state = status(delegate_id)
                state["tabs_closed"] = 0
                state["note"] = "still stopping, so its tab was left open; try again in a moment"
                return state
            (job_dir / "shutdown").touch()
        wait_end = time.time() + 1.0
        while _worker_process_alive(job_dir) and time.time() < wait_end:
            time.sleep(0.1)
        blocks = tern.find_blocks(delegate_id)
        for block in blocks:
            tern.close(block)
            remove_pane_record(block, delegate_id)
        job = read_json(job_dir / "job.json") or {}
        if isinstance(job.get("pane"), int):
            remove_pane_record(job["pane"], delegate_id)
        state["tabs_closed"] = len(blocks)
    return state
