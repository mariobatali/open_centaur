"""Who is working where, and what they noted, read from what each app already saves. Writes nothing.

T3 Code and OMP are read directly. Tern, or any other app, is asked through `agents_command` in the
profile's machine.json. It prints one JSON object, times in Unix seconds:
    {"agents": [{"app": "Tern", "name": "fix the board", "model": "opus", "folder": "C:/x", "state": "working", "at": 1}],
     "notes": [{"app": "Tern", "author": "codex-1a2b3c", "kind": "fact", "text": "...", "folder": "C:/x", "at": 1}],
     "sessions": ["0b1c..."]}  # optional: the apps' own ids of delegates' chats, which `centaur chats` leaves out
An app that can't be read costs one line in `unread`, never the command.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from centaur_style.quota import run_probe

STATES = ("working", "waiting", "open", "done", "stopped", "failed")  # waiting: for the owner. open: idle, not closed
RECENT_S = 12 * 3600  # how far back finished work and notes count
PROBE_SECONDS = 20
MAX_NOTES = 5  # taken from one answer
MAX_CHARS = 240
HEAD_LINES = 20  # an OMP session says within these which folder it works in
BAD_DATA = (sqlite3.Error, OSError, ValueError, LookupError, TypeError, AttributeError, ArithmeticError, RecursionError)
_T3_RUNNING = {"preparing", "queued", "starting", "running", "waiting"}  # its other run states are all over

_HEADING = re.compile(r"^[\s#>*_`-]*notes[*_`]*\s*:", re.IGNORECASE | re.MULTILINE)
_LINE = re.compile(r"^[\s>*_`-]*(?:\d+[.)]\s*)?[*_`]*(fact|fail|done)[*_`]*\s*:[*_`]*\s*(\S.*)$", re.IGNORECASE)
_FILE_LINK = re.compile(r"\[([^\]]+)\]\(file://[^)]+\)")
_NONE = re.compile(r"^(?:none|n/a|nothing|-)\.?$", re.IGNORECASE)


@dataclass(frozen=True)
class Agent:
    app: str
    name: str
    model: str
    folder: str
    state: str
    at: float  # last sign of life


@dataclass(frozen=True)
class Note:
    app: str
    author: str
    kind: str
    text: str
    folder: str
    at: float


@dataclass
class Found:
    agents: list[Agent] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)


def one_line(text: Any, limit: int = MAX_CHARS) -> str:
    """Printable text on one line. Titles and notes come from other agents, so nothing else gets through."""
    line = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def parse_notes(answer: str) -> list[tuple[str, str]]:
    """(kind, text) of the typed lines under an answer's last `NOTES:` heading."""
    headings = list(_HEADING.finditer(answer))
    if not headings:
        return []
    found: list[tuple[str, str]] = []
    for line in answer[headings[-1].end():].splitlines():
        if match := _LINE.match(line):
            cleaned = one_line(_FILE_LINK.sub(r"\1", match[2]))
            if cleaned and not _NONE.match(cleaned):
                found.append((match[1].lower(), cleaned))
    return found[:MAX_NOTES]


def find(
    inside: Callable[[str], bool], *, now: float | None = None, home: Path | None = None,
    command: list[str] | None = None, cwd: Path | None = None, skip: Iterable[str] = (),
) -> Found:
    """Agents and notes whose folder is `inside`. Folders that aren't stay unread as far as possible."""
    now, home, found = time.time() if now is None else now, home or Path.home(), Found()
    readers = {
        "T3": lambda: _t3(home / ".t3" / "userdata" / "statev2.sqlite", inside, now),
        "OMP": lambda: _omp(home / ".omp" / "agent" / "sessions", inside, now),
        "Tern": lambda: _probe(command, cwd or Path.cwd(), inside, now),
    }
    skipped = {name.casefold() for name in skip}
    for app, read in readers.items():
        if app.casefold() in skipped:
            continue
        try:
            for item in read():
                (found.agents if isinstance(item, Agent) else found.notes).append(item)
        except BAD_DATA as exc:
            found.unread.append(f"{app} couldn't be read ({one_line(exc, 80) or type(exc).__name__})")
    found.agents.sort(key=lambda a: (STATES.index(a.state), -a.at))
    found.notes.sort(key=lambda n: -n.at)
    return found


def _seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp).timestamp()


def _t3(db: Path, inside: Callable[[str], bool], now: float) -> Iterator[Agent | Note]:
    """Threads that are open or running, and the notes in recent answers."""
    if not db.is_file():
        return
    with contextlib.closing(sqlite3.connect(f"{db.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
        roots = dict(conn.execute("select project_id, workspace_root from projection_projects"))
        threads = conn.execute(
            "select thread_id, project_id, title, updated_at, payload_json from orchestration_v2_projection_threads"
            " where archived_at is null and deleted_at is null"
        ).fetchall()
        unreadable = 0
        for row in threads:
            try:
                yield from _t3_thread(conn, row, roots, inside, now - RECENT_S)
            except BAD_DATA:
                unreadable += 1
        if unreadable:  # said last, so the other chats still count
            raise ValueError(f"{unreadable} of {len(threads)} chats")


def _t3_thread(
    conn: sqlite3.Connection, row: tuple[Any, ...], roots: dict[str, str], inside: Callable[[str], bool], since: float
) -> Iterator[Agent | Note]:
    thread, project, title, updated, raw = row
    info = json.loads(raw)
    folder = info.get("worktreePath") or roots.get(project)
    if not folder or not inside(folder):
        return
    run = conn.execute(
        "select status, requested_at from orchestration_v2_projection_runs"
        " where thread_id = ? order by ordinal desc limit 1", (thread,)
    ).fetchone()
    running = run is not None and run[0] in _T3_RUNNING
    if running or not info.get("settledAt"):
        asked = running and conn.execute(
            "select 1 from orchestration_v2_projection_runtime_requests where thread_id = ? and status = 'pending'", (thread,)
        ).fetchone()
        model = (info.get("modelSelection") or {}).get("model") or "?"
        state = "waiting" if asked else "working" if running else "open"
        at = max(_seconds(updated), _seconds(run[1]) if running else 0.0)
        yield Agent("T3", one_line(title, 60), one_line(model, 40), folder, state, at)
    if _seconds(updated) < since:
        return
    day_before = datetime.fromtimestamp(since - 86400, timezone.utc).isoformat()  # text, so only good for a first cut
    for created, message in conn.execute(
        "select created_at, payload_json from orchestration_v2_projection_messages"
        " where thread_id = ? and created_at >= ? and role = 'assistant'", (thread, day_before)
    ):
        if _seconds(created) < since:
            continue
        for kind, text in parse_notes(json.loads(message).get("text") or ""):
            yield Note("T3", one_line(title, 40), kind, text, folder, _seconds(created))


def _entries(path: Path) -> Iterator[dict[str, Any]]:
    """The entries of an OMP session that say what it is, or that may hold notes. Skips a half-written line."""
    with path.open(encoding="utf-8", errors="replace") as lines:
        for number, line in enumerate(lines):
            if number < HEAD_LINES or '"model_change"' in line or "notes" in line.casefold():
                with contextlib.suppress(ValueError):
                    entry = json.loads(line)
                    if isinstance(entry, dict):
                        yield entry


def _omp(sessions: Path, inside: Callable[[str], bool], now: float) -> Iterator[Agent | Note]:
    """Sessions written to in the last hours, and the notes in them and their subagents."""
    paths = list(sessions.glob("*/*.jsonl")) if sessions.is_dir() else []
    unreadable = 0
    for path in paths:
        try:
            yield from _omp_session(path, inside, now - RECENT_S)
        except BAD_DATA:
            unreadable += 1
    if unreadable:
        raise ValueError(f"{unreadable} of {len(paths)} chats")


def _omp_session(path: Path, inside: Callable[[str], bool], since: float) -> Iterator[Agent | Note]:
    written = {p: p.stat().st_mtime for p in (path, *path.with_suffix("").rglob("*.jsonl"))}
    at = max(written.values())  # a chat may only be waiting for its subagents
    if at < since:
        return
    title, folder, entries = _omp_head(path)
    name, model = one_line(title, 60) or "untitled", "?"
    for source in (p for p in written if p is path or written[p] >= since):
        where = folder
        if source is not path:  # it may work in another repo than the chat that started it; one that doesn't say is left out
            _, where, entries = _omp_head(source)
        if not where or not inside(where):
            continue
        for entry in entries:
            if entry.get("type") == "model_change" and source is path:
                model = str(entry.get("model") or model)
            message = entry.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            parts = message.get("content")
            text = parts if isinstance(parts, str) else "\n".join(
                str(p.get("text") or "") for p in parts or () if isinstance(p, dict) and p.get("type") == "text"
            )
            stamp = entry.get("timestamp")
            when = _seconds(stamp) if isinstance(stamp, str) else written[source]
            if when >= since:
                for kind, noted in parse_notes(text):
                    yield Note("OMP", one_line(name, 40), kind, noted, where, when)
    if folder and inside(folder):
        # OMP saves no "running" mark, so the time of the last write is all there is to go on.
        yield Agent("OMP", name, one_line(model.rsplit("/", 1)[-1], 40), folder, "open", at)


def _omp_head(path: Path) -> tuple[str, str, Iterator[dict[str, Any]]]:
    """A session's title and folder, and its other entries."""
    title, folder, rest = "", "", []
    entries = _entries(path)
    for entry in itertools.islice(entries, HEAD_LINES):
        if entry.get("type") == "title":
            title = str(entry.get("title") or "")
        elif entry.get("type") == "session":
            folder = str(entry.get("cwd") or "")
            break
        else:
            rest.append(entry)
    return title, folder, itertools.chain(rest, entries)


def _probe(command: list[str] | None, cwd: Path, inside: Callable[[str], bool], now: float) -> Iterator[Agent | Note]:
    if not command:
        return
    printed = run_probe(command, cwd, PROBE_SECONDS)
    if printed is None:
        raise ValueError("agents_command failed or took too long")
    data, since, unreadable = json.loads(printed), now - RECENT_S, 0
    for make, rows in ((_probed_agent, data["agents"]), (_probed_note, data["notes"])):
        for row in rows:
            try:
                item = make(row)
                if inside(item.folder) and (item.at >= since or getattr(item, "state", "") in ("working", "waiting")):
                    yield item
            except BAD_DATA:
                unreadable += 1
    if unreadable:
        raise ValueError(f"{unreadable} of its entries")


def delegate_sessions(command: list[str] | None, cwd: Path) -> list[str]:
    """The app's own ids of delegates' chats, or none if the probe can't say."""
    try:
        return [str(s) for s in json.loads(run_probe(command, cwd, PROBE_SECONDS) or "{}").get("sessions") or ()] if command else []
    except BAD_DATA:
        return []


def _probed_agent(row: dict[str, Any]) -> Agent:
    state = row["state"] if row["state"] in STATES else "open"
    return Agent(one_line(row["app"], 12), one_line(row["name"], 60), one_line(row["model"], 40), str(row["folder"]), state, float(row["at"]))


def _probed_note(row: dict[str, Any]) -> Note:
    if row["kind"] not in ("fact", "fail", "done"):
        raise ValueError(row["kind"])
    return Note(one_line(row["app"], 12), one_line(row["author"], 40), row["kind"], one_line(row["text"]), str(row["folder"]), float(row["at"]))


def same_folder(path: str) -> str:
    """A folder's name for comparing, whatever slashes or capitals an app saved it with."""
    return os.path.normcase(os.path.abspath(path))
