"""Every app's saved chats, so a new lead can pick up where another stopped, whatever model or app it was in.

`centaur chats` lists them. `centaur chat WHICH` prints what the next lead needs: the files as they are now, the
last summary the app made, what the owner said, the latest answers in full, and what was done. It works on a chat
that is closed or out of quota, since it only reads what the app already saved. Nothing is written or sent.

Left out: chats from outside the workspace, delegates and other chats the owner never typed in, thinking, tool
output, and anything shaped like a key.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from centaur_style.agents import BAD_DATA, one_line, same_folder
from centaur_style.board import _git, ago

DAYS = 14
BUDGET = 48_000  # characters, about 12,000 tokens; T3's own handoffs run from 6,000 to 61,000
EARLIER = 12_000  # of those, for the chat this one took over from
OWNER, ANSWER, OLDER = 4_000, 6_000, 1_200  # one owner message, one of the last answers, one older answer
FULL_ANSWERS = 3
SHOWN = 8  # matches of --find
EDGE = 256 * 1024  # read from each end of a big file to list it
_SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{15,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|tskey-[\w-]{10,}"
    r"|AIza[\w-]{30,}|GOCSPX-[\w-]{20,}|ya29\.[\w-]{20,}|(?:hf|npm)_[A-Za-z0-9]{20,}|eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,}"
    # With its end, or the lines of a key that was cut off. Not the text after a mere mention of one.
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?:[\s\\A-Za-z0-9+/=]|(?:Proc-Type|DEK-Info):[^\n]{0,80}){0,8000}-----END [A-Z ]*PRIVATE KEY-----"
    r"|(?:(?:\s|\\n)*(?:[A-Za-z0-9+/=]{16,}|(?:Proc-Type|DEK-Info):[^\n\\]{0,80}))*)"
)
_TERMINAL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")  # colours, cursor moves, titles
_ID = re.compile(r"(?:claude|codex|gemini|omp|t3)-[0-9a-z]{8}")
# How a chat that took over from another begins: the line it was opened with, or its lead reading the other one.
_OPENED = re.compile(r"Take over chat ([a-z0-9]+-[a-z0-9]+) as the lead\b")
_READ = re.compile(
    r"""(?:^|[;&|\n(]\s*|-(?:Command|l?c)\s+["']?|\bcmd["']?:\s*["']|\buv run )(?:[^\s"']*[\\/])?centaur(?:\.exe|\.cmd)?"""
    r"""\s+chat\s+([a-z0-9]+-[a-z0-9]{8})\b(?![^|;&\n]*--find)"""
)
_SHELLS = re.compile(r"bash|shell|exec|command|terminal", re.IGNORECASE)
# The headings a handoff is made of, so that a message can't pass for one.
_OURS = re.compile(r"^([ \t]*)(#{1,6}\s+(?:Owner|Agent|The |Summary |What was done|Before that|Taking over|You are the lead))", re.MULTILINE | re.IGNORECASE)
_EDITS = {"edit", "write", "multiedit", "notebookedit", "edit_file", "write_file", "file_change", "apply_patch"}


@dataclass(frozen=True)
class Chat:
    app: str  # Claude, Codex, Gemini, OMP or T3: what saved it
    key: str  # the app's own id
    title: str
    model: str
    folder: str
    at: float
    source: Path
    project: str = ""  # the repo's main folder, where the app knows it: a chat's own worktree may be gone

    @property
    def id(self) -> str:
        """Short and typeable. The end of the key, as ids made close together begin alike."""
        return f"{self.app.lower()}-{re.sub(r'[^a-z0-9]', '', self.key.lower())[-8:]}"


@dataclass(frozen=True)
class Part:
    kind: str  # owner, agent, summary (made by the app when the chat got long) or did
    text: str
    at: float
    tool: str = ""
    failed: bool = False
    folder: str = ""


@dataclass
class Listed:
    chats: list[Chat]
    unread: list[str]


# -- finding chats -----------------------------------------------------------------------


def find(
    inside: Callable[[str], bool], *, home: Path | None = None, now: float | None = None, days: float = DAYS, not_chats: Iterable[str] = ()
) -> Listed:
    """The owner's chats whose folder is `inside`, newest first. `not_chats`: ids of delegates' sessions."""
    not_chats = frozenset(not_chats)
    home, since = home or Path.home(), (time.time() if now is None else now) - days * 86400
    found, unread, in_t3 = [], [], set()
    try:
        in_t3 = _t3_native(home)
    except BAD_DATA:
        pass  # they would then be listed twice, which is better than not at all
    for app, each in (("T3", _t3_chats), ("Claude", _claude_chats), ("Codex", _codex_chats), ("Gemini", _agy_chats), ("OMP", _omp_chats)):
        damaged = 0
        try:
            for read in each(home, since):
                try:
                    chat = read()
                    if chat and chat.key not in in_t3 | not_chats and _belongs(chat, inside):
                        found.append(replace(chat, title=_line(chat.title, 80) or "untitled", model=_line(chat.model, 40) or "?"))
                except BAD_DATA:
                    damaged += 1
        except BAD_DATA as exc:
            unread.append(f"{app} couldn't be read ({_line(exc, 80) or type(exc).__name__})")
        if damaged:
            unread.append(f"{damaged} {app} chat{'s' if damaged > 1 else ''} couldn't be read")
    return Listed(sorted(found, key=lambda c: -c.at), unread)


def _belongs(chat: Chat, inside: Callable[[str], bool]) -> bool:
    """By its folder. T3 keeps worktrees elsewhere: those count by the repo they are linked to, or the project once gone."""
    if chat.folder and (inside(chat.folder) or inside(main_checkout(chat.folder))):
        return True
    return bool(chat.project) and inside(chat.project) and not Path(chat.folder).is_dir()


def main_checkout(folder: str) -> str:
    """The main checkout of the repo a folder is in. For a linked worktree, the one its `.git` names, if that one knows it."""
    here = Path(os.path.realpath(folder))
    for at in (here, *here.parents):
        mark = at / ".git"
        if mark.is_dir():
            return str(at)
        if mark.is_file():
            linked = re.match(r"gitdir:\s*((.+?)[\\/]\.git[\\/]worktrees[\\/][^\\/\n]+)", mark.read_text(encoding="utf-8", errors="replace"))
            with contextlib.suppress(OSError):
                if linked and same_folder(at / linked[1] / (at / linked[1] / "gitdir").read_text(encoding="utf-8").strip()) == same_folder(str(mark)):
                    return os.path.normpath(at / linked[2])
            return str(at)
    return str(here)


def matching(chats: list[Chat], wanted: str) -> list[Chat]:
    """The chats meant by an id (ours or the app's), `last`, or words from a title. Titles can name an id, so it isn't looked for there."""
    wanted = wanted.lower().strip()
    if wanted == "last":
        return chats[:1]
    by_id = [c for c in chats if wanted in (c.id, c.key.lower())]
    if by_id or _ID.fullmatch(wanted):
        return by_id
    words = wanted.split()
    return [c for c in chats if words and all(w in c.title.lower() for w in words)]


def pick(chats: list[Chat], wanted: str) -> Chat:
    hits = matching(chats, wanted)
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ValueError(f"no chat {_line(wanted, 80)!r}; `centaur chats` lists them")
    raise ValueError(f"{len(hits)} chats fit {_line(wanted, 80)!r}; use one of these ids:\n" + "\n".join(f"{c.key}  {line(c)}" if len({h.id for h in hits}) < len(hits) else line(c) for c in hits[:12]))


def line(chat: Chat, now: float | None = None, mine: str = "") -> str:
    own = ", this chat" if mine and chat.key == mine else ""
    return f"{chat.id}  {chat.title}  ({chat.app}, {chat.model}, {ago(chat.at, time.time() if now is None else now)}{own})"


def called_with(chat: Chat, texts: Iterable[str]) -> bool:
    """Whether one of the agent's latest tool calls holds all of these. That is how a chat that calls a tool is told from others."""
    if chat.app == "T3":
        return False
    with contextlib.suppress(*BAD_DATA):
        return any(all(t in said for t in texts) for e in _entries(chat.source, EDGE) for call in _calls(e) if (said := "\n".join(_strings(call))))
    return False


def _calls(e: dict[str, Any]) -> list[Any]:
    """The tool calls in this entry, each with the tool's name, in any app's shape."""
    payload, message = e.get("payload"), e.get("message")
    if isinstance(payload, dict) and str(payload.get("type")).endswith("_call"):
        return [payload]
    if isinstance(message, dict) and message.get("role") == "assistant" and isinstance(message.get("content"), list):
        return [c for c in message["content"] if isinstance(c, dict) and c.get("type") in ("tool_use", "toolCall")]
    return [c for c in e.get("tool_calls") or () if isinstance(c, dict)]


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
        if value.startswith("{"):  # Codex and agy save what a tool was given as JSON inside JSON
            with contextlib.suppress(ValueError, RecursionError):
                yield from _strings(json.loads(value))
    elif isinstance(value, (dict, list)):
        for inner in value.values() if isinstance(value, dict) else value:
            yield from _strings(inner)


def latest_other(chats: list[Chat], mine: str) -> list[Chat]:
    """The latest chat that isn't the one asking: by its id, or as it is the one asking for `last` right now."""
    return [c for c in chats if c.key != mine and not (time.time() - c.at < 180 and called_with(c, ["centaur chat last"]))][:1]


def own_key(env: dict[str, str] | None = None) -> str:
    """The app's id for the chat this runs in, where the app says."""
    env = dict(os.environ) if env is None else env
    return next((env[k] for k in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID") if env.get(k)), "")


def _database(path: Path) -> contextlib.closing[sqlite3.Connection]:
    return contextlib.closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=5))


def _stamp(value: Any) -> float:
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    text = re.sub(r"(\.\d{6})\d+", r"\1", str(value or ""))  # agy writes nanoseconds
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def _entries(path: Path, edge: int = 0) -> Iterator[dict[str, Any]]:
    """A saved chat's entries, or those near its two ends. Half-written lines are skipped."""
    with path.open("rb") as file:
        size = os.fstat(file.fileno()).st_size
        while edge and file.tell() < edge and (raw := file.readline()):  # whole lines: a first message with a picture is a long one
            yield from _entry(raw)
        if edge:
            file.seek(max(file.tell(), size - edge))
        for raw in file:
            yield from _entry(raw)


def _entry(raw: bytes) -> Iterator[dict[str, Any]]:
    with contextlib.suppress(ValueError, RecursionError):
        entry = json.loads(raw)
        if isinstance(entry, dict):
            yield entry


def _recent(paths: Iterable[Path], since: float) -> Iterator[tuple[Path, float]]:
    for path in paths:
        with contextlib.suppress(OSError):
            if (at := path.stat().st_mtime) >= since:
                yield path, at


Reads = Iterator[Callable[[], "Chat | None"]]  # one per saved chat, so a damaged one costs only itself


def _claude_chats(home: Path, since: float) -> Reads:
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "projects"
    for path, at in _recent(root.glob("*/*.jsonl"), since):
        yield partial(_claude_chat, path, at)


def _claude_chat(path: Path, at: float) -> Chat | None:
    folder = entry_point = title = given = model = asked = ""
    for e in _entries(path, EDGE):
        folder = folder or str(e.get("cwd") or "")
        entry_point = entry_point or str(e.get("entrypoint") or "")
        title, given = str(e.get("aiTitle") or title), str(e.get("customTitle") or given)
        with contextlib.suppress(*BAD_DATA):  # one odd entry
            if e.get("type") == "assistant" and "<" not in (said := str((e.get("message") or {}).get("model") or "<")):
                model = said
            asked = asked or (_claude_owner(e) or "")
    if entry_point == "sdk-cli" or not (asked or title):  # `claude -p`: a delegate or a script
        return None
    return Chat("Claude", path.stem, given or title or asked, model, folder, at, path)


def _codex_chats(home: Path, since: float) -> Reads:
    root = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    if not (db := root / "state_5.sqlite").is_file():
        return
    with _database(db) as conn:
        rows = conn.execute(
            "select id, rollout_path, updated_at, source, cwd, title, name, first_user_message, model from threads where archived = 0 and updated_at >= ?", (since,)
        ).fetchall()
    for key, path, at, source, folder, title, name, first, model in rows:
        if source != "exec" and "subagent" not in str(source) and first:
            yield partial(_codex_chat, key, name or title or first, model or "", folder, at, path)


def _codex_chat(key: str, title: str, model: str, folder: str, at: Any, path: str) -> Chat | None:
    source = Path(_plain(path))
    if not source.exists():
        return None  # Codex lists chats whose file it has since deleted
    return Chat("Codex", str(key), title, model, _plain(folder), max(float(at), source.stat().st_mtime), source)  # its list lags a long turn


def _agy_chats(home: Path, since: float) -> Reads:
    root = home / ".gemini" / "antigravity-cli"
    if not (db := root / "conversation_summaries.db").is_file():
        return
    with _database(db) as conn:
        rows = conn.execute("select conversation_id, title, preview, last_modified_time, workspace_uris from conversation_summaries where nesting_depth = 0").fetchall()
    for key, title, preview, modified, folders in rows:
        path = root / "brain" / str(key) / ".system_generated" / "logs" / "transcript_full.jsonl"
        if (at := _stamp(modified)) >= since and path.is_file():
            yield partial(_agy_chat, str(key), title or preview or "", folders, at, path)


def _agy_chat(key: str, title: str, folders: str, at: float, path: Path) -> Chat | None:
    where = json.loads(folders or "[]")
    first, model = "", ""
    for e in _entries(path, EDGE):
        first, model = first or (_agy_owner(e) or ""), str(e.get("model") or model)
    if not first or _BRIEFED.search(first):
        return None
    return Chat("Gemini", key, title or first, model, _from_uri(where[0]) if where else "", max(at, path.stat().st_mtime), path)


# How tern-orchestrator and FLOW.md end a delegate's brief. agy doesn't mark a chat that a program started.
_BRIEFED = re.compile(r"up to 5 lines (?:that )?a teammate|You are a delegate|NOTES:.{0,200}`?(fact|fail|done):", re.DOTALL)


def _omp_chats(home: Path, since: float) -> Reads:
    for path, at in _recent((home / ".omp" / "agent" / "sessions").glob("*/*.jsonl"), since):
        yield partial(_omp_chat, path, at)


def _omp_chat(path: Path, at: float) -> Chat | None:
    title = folder = model = key = asked = ""
    for e in _entries(path, EDGE):
        kind = e.get("type")
        if kind in ("title", "title_change"):
            title = str(e.get("title") or title)
        elif kind == "session":
            folder, key = str(e.get("cwd") or ""), str(e.get("id") or "")
        elif kind == "model_change":
            model = str(e.get("model") or model).rsplit("/", 1)[-1]
        asked = asked or (_omp_owner(e) or "")
    return Chat("OMP", key or path.stem, title or asked, model, folder, at, path) if asked else None


def _t3_db(home: Path) -> Path:
    return home / ".t3" / "userdata" / "statev2.sqlite"


def _t3_native(home: Path) -> set[str]:
    """The ids T3's chats have in the apps T3 runs, which save them too."""
    if not (db := _t3_db(home)).is_file():
        return set()
    with _database(db) as conn:
        return {r[0] for r in conn.execute("select json_extract(payload_json, '$.nativeThreadRef.nativeId') from orchestration_v2_projection_provider_threads") if r[0]}


def _t3_chats(home: Path, since: float) -> Reads:
    if not (db := _t3_db(home)).is_file():
        return
    with _database(db) as conn:
        roots = dict(conn.execute("select project_id, workspace_root from projection_projects"))
        rows = conn.execute("select thread_id, project_id, title, updated_at, payload_json from orchestration_v2_projection_threads where deleted_at is null").fetchall()
    for key, project, title, updated, raw in rows:
        if (at := _stamp(updated)) >= since:
            yield partial(_t3_chat, key, title, at, raw, db, roots.get(project) or "")


def _t3_chat(key: str, title: str, at: float, raw: str, db: Path, project: str) -> Chat | None:
    info = json.loads(raw)
    if (info.get("lineage") or {}).get("relationshipToParent"):
        return None
    return Chat("T3", key, title, (info.get("modelSelection") or {}).get("model") or "", info.get("worktreePath") or project, at, db, project)


def _plain(path: str) -> str:
    return str(path or "").removeprefix("\\\\?\\")


def _from_uri(uri: str) -> str:
    path = unquote(urlparse(uri).path) if uri.startswith("file:") else uri
    return path[1:] if re.match(r"/[A-Za-z]:", path) else path


# -- reading one -------------------------------------------------------------------------


def parts(chat: Chat) -> list[Part]:
    """What was said and done, in order. An entry in a shape we don't know is skipped, not the chat."""
    out: list[Part] = []
    try:
        if chat.app == "T3":
            out = _t3_parts(chat)
        else:
            state: dict[str, Any] = {"folder": chat.folder, "calls": {}}
            for e in _entries(chat.source):
                with contextlib.suppress(*BAD_DATA):
                    _READERS[chat.app](e, out, state)
    except BAD_DATA as exc:
        raise ValueError(f"{chat.id} couldn't be read ({_line(exc, 120) or type(exc).__name__})") from None
    return [replace(p, text=text, tool=_line(p.tool, 60)) for p in out if (text := clean(p.text).strip())]


def clean(text: Any) -> str:
    """Nothing a terminal would act on, and no keys. In that order, or a code inside a key would hide it."""
    text = "".join(c if c.isprintable() or c in "\n\t" else " " if c.isspace() and c > " " else "" for c in _TERMINAL.sub("", str(text)))
    return _SECRET.sub("[key removed]", text)


def _line(text: Any, limit: int) -> str:
    """One clean line. Cleaned before it is cut, or part of a key could be left."""
    return one_line(clean(text), limit)


def _joined(content: Any, kind: str = "text") -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(c.get("text") or "") for c in content or () if isinstance(c, dict) and c.get("type") == kind)


def _target(args: Any) -> str:
    """What a tool call was about, in a line."""
    if not isinstance(args, dict):
        return _line(args, 200)
    if "centaur chat " in (typed := str(args.get("command") or args.get("CommandLine") or "")):
        return _line(typed, 200)  # says which chat this one took over
    for name in ("file_path", "Path", "path", "fileName", "TargetFile", "notebook_path", "description", "command", "CommandLine", "query", "url", "label", "title"):
        if isinstance(args.get(name), str) and args[name].strip():
            return _line(args[name], 200)
    return _line(", ".join(f"{k}={v}" for k, v in args.items() if isinstance(v, (str, int))), 200)


_REMINDER = re.compile(r"<system-reminder>[\s\S]*?</system-reminder>\s*")
_CLAUDE_OWN = re.compile(r"<(?:local-command|bash|task|teammate|user-prompt|cross-session|tick)[\w-]*[ >]|\[Request interrupted|Caveat: ")


def _claude_owner(e: dict[str, Any]) -> str | None:
    """What the owner typed, if this entry is that. Messages typed while the agent works are saved apart."""
    if e.get("isSidechain") or e.get("isMeta") or e.get("isCompactSummary"):
        return None
    waiting = e.get("attachment") if e.get("type") == "attachment" else None
    if isinstance(waiting, dict) and waiting.get("type") == "queued_command":
        return _joined(waiting.get("prompt")) if (waiting.get("origin") or {}).get("kind") == "human" else None
    said_by = (e.get("origin") or {}).get("kind")
    if e.get("type") != "user" or said_by not in (None, "human"):
        return None
    text = _REMINDER.sub("", _joined((e.get("message") or {}).get("content"))).strip()
    if text.startswith("<command-"):  # `/name words`: the words are the owner's
        name, words = (re.search(rf"<command-{part}>([\s\S]*?)</command-{part}>", text) for part in ("name", "args"))
        return f"{name[1] if name else ''} {words[1].strip()}".strip() if words and words[1].strip() else None
    return None if not text or (not said_by and _CLAUDE_OWN.match(text)) else text


def _claude_entry(e: dict[str, Any], out: list[Part], state: dict[str, Any]) -> None:
    at, folder = _stamp(e.get("timestamp")), str(e.get("cwd") or "")
    content = (e.get("message") or {}).get("content") if isinstance(e.get("message"), dict) else None
    if e.get("isSidechain"):
        return
    if e.get("isCompactSummary"):
        out.append(Part("summary", _joined(content), at))
    elif text := _claude_owner(e):
        out.append(Part("owner", text, at, folder=folder))
    elif e.get("type") == "assistant":
        if text := _joined(content):
            out.append(Part("agent", text, at, folder=folder))
        for c in content if isinstance(content, list) else ():
            if isinstance(c, dict) and c.get("type") == "tool_use":
                state["calls"][str(c.get("id"))] = len(out)
                out.append(Part("did", _target(c.get("input")) or "-", at, str(c.get("name")), folder=folder))
    elif isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get("is_error") and (n := state["calls"].get(str(c.get("tool_use_id")))) is not None:
                out[n] = replace(out[n], failed=True)


_CODEX_OWN = re.compile(r"\s*(?:# AGENTS\.md|<(?:environment_context|user_instructions|turn_aborted|permissions|INSTRUCTIONS|skill|subagent_|guardian_))")


_PATCHED = re.compile(r"\*\*\* (?:Add|Update|Delete) File: (.+?)(?=\\n|\\r|[\r\n\"'`]|$)")
_CODEX_FAILED = re.compile(r"^Script failed|(?:Exit code|exited with code|\"exit_code\")\W+[1-9]|verification failed|failed to apply", re.IGNORECASE | re.MULTILINE)


def _codex_entry(e: dict[str, Any], out: list[Part], state: dict[str, Any]) -> None:
    p, at = e.get("payload") or {}, _stamp(e.get("timestamp"))
    state["folder"] = folder = _plain(p.get("cwd") or state["folder"])
    if e.get("type") == "compacted":
        out.append(Part("summary", str(p.get("message") or ""), at))
    elif e.get("type") == "response_item" and p.get("type") == "message" and p.get("role") in ("user", "assistant"):
        kinds = (p.get("internal_chat_message_metadata_passthrough") or {}).get("content_item_kinds")
        text = "".join(
            str(c.get("text") or "") for i, c in enumerate(p.get("content") or ())
            if p["role"] == "assistant" or not kinds or (i < len(kinds) and kinds[i] == "user.text")  # AGENTS.md comes as a user message
        )
        if p["role"] == "assistant" or kinds or not _CODEX_OWN.match(text):
            out.append(Part("owner" if p["role"] == "user" else "agent", text, at, folder=folder))
    elif e.get("type") == "response_item" and str(p.get("type")).endswith("_call"):
        args = p.get("input") or p.get("arguments") or (p.get("action") or {}).get("command") or ""
        patched = _PATCHED.findall(str(args)) if "apply_patch" in f"{p.get('name')} {args}" else []
        with contextlib.suppress(ValueError, TypeError):
            args = json.loads(args)
        state["calls"][str(p.get("call_id"))] = len(out), len(out) + (len(patched) or 1)
        out += [Part("did", _line(name, 200), at, "apply_patch", folder=folder) for name in patched]
        if not patched:
            out.append(Part("did", _target(args) or "-", at, str(p.get("name") or p["type"]), folder=folder))
    elif e.get("type") == "response_item" and str(p.get("type")).endswith("_call_output"):
        said = p.get("output")
        said = said if isinstance(said, str) else _joined(said, "input_text") if isinstance(said, list) else json.dumps(said)
        if (p.get("status") == "failed" or _CODEX_FAILED.search(said[:600])) and (span := state["calls"].get(str(p.get("call_id")))):
            out[slice(*span)] = [replace(part, failed=True) for part in out[slice(*span)]]


_AGY_OWN = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_\w+|EPHEMERAL_\w+)>[\s\S]*?(?:</\1>|$)")


def _agy_owner(e: dict[str, Any]) -> str | None:
    if e.get("type") != "USER_INPUT" or e.get("source", "USER_EXPLICIT") != "USER_EXPLICIT":
        return None
    text = str(e.get("content") or "")
    return (found[1] if (found := re.search(r"<USER_REQUEST>([\s\S]*?)</USER_REQUEST>", text)) else _AGY_OWN.sub("", text)).strip() or None


def _agy_entry(e: dict[str, Any], out: list[Part], state: dict[str, Any]) -> None:
    at, folder = _stamp(e.get("created_at")), state["folder"]
    if text := _agy_owner(e):
        out.append(Part("owner", text, at, folder=folder))
    elif e.get("type") == "PLANNER_RESPONSE" and e.get("source") == "MODEL":
        out.append(Part("agent", str(e.get("content") or ""), at, folder=folder))
    for call in e.get("tool_calls") or ():
        out.append(Part("did", _target(call.get("args")) or "-", at, str(call.get("name")), bool(e.get("exit_code")), folder))


def _omp_owner(e: dict[str, Any]) -> str | None:
    message = e.get("message")
    if not isinstance(message, dict) or message.get("role") != "user" or message.get("attribution", "user") != "user":
        return None
    return _joined(message.get("content")) or None


def _omp_entry(e: dict[str, Any], out: list[Part], state: dict[str, Any]) -> None:
    message, at, folder = e.get("message"), _stamp(e.get("timestamp")), state["folder"]
    if e.get("type") == "compaction":
        out.append(Part("summary", str(e.get("summary") or ""), at))
    elif text := _omp_owner(e):
        out.append(Part("owner", text, at, folder=folder))
    elif isinstance(message, dict) and message.get("role") == "assistant":
        out.append(Part("agent", _joined(message.get("content")), at, folder=folder))
        for c in message.get("content") if isinstance(message.get("content"), list) else ():
            if isinstance(c, dict) and c.get("type") == "toolCall":
                out.append(Part("did", _target(c.get("arguments")) or "-", at, str(c.get("name")), folder=folder))


_READERS = {"Claude": _claude_entry, "Codex": _codex_entry, "Gemini": _agy_entry, "OMP": _omp_entry}


def _t3_parts(chat: Chat) -> list[Part]:
    found = []
    with _database(chat.source) as conn:
        for role, created, raw in conn.execute("select role, created_at, payload_json from orchestration_v2_projection_messages where thread_id = ?", (chat.key,)):
            with contextlib.suppress(*BAD_DATA):
                info = json.loads(raw)
                if role == "assistant" or (role == "user" and info.get("createdBy") == "user"):  # the rest of the user's side is T3 and other agents
                    found.append(Part("agent" if role == "assistant" else "owner", str(info.get("text") or ""), _stamp(created), folder=chat.folder))
        with contextlib.suppress(*BAD_DATA):  # the talk is worth having without the work
            for status, raw in conn.execute(
                "select status, payload_json from orchestration_v2_projection_turn_items where thread_id = ? and type in ('command_execution', 'file_change', 'dynamic_tool')", (chat.key,)
            ):
                with contextlib.suppress(*BAD_DATA):
                    info = json.loads(raw)
                    about = info.get("fileName") or info.get("description") or info.get("input")
                    found.append(Part("did", _target(about) or "-", _stamp(info.get("startedAt")), str(info.get("toolName") or info["type"]), status == "failed", chat.folder))
    return sorted(found, key=lambda p: p.at)


# -- what the next lead reads ------------------------------------------------------------


def clip(text: str, limit: int) -> str:
    """Both ends of a long text: how it starts and where it got to. Never longer than `limit`."""
    if len(text) <= limit:
        return text
    half = max(0, limit - 60) // 2
    return f"{text[:half].rstrip()}\n[... {len(text) - 2 * half:,} characters left out ...]\n{text[len(text) - half:].lstrip()}"


def _fit(lines: list[str], limit: int, *, last: bool = False) -> list[str]:
    """The first lines that fit, or the last, and how many didn't."""
    kept, used = [], 30
    for text in reversed(lines) if last else lines:
        if (used := used + len(text) + 1) > limit:
            break
        kept.append(text)
    missing = [f"- and {len(lines) - len(kept)} more"] if len(kept) < len(lines) else []
    return [*missing, *reversed(kept)] if last else [*kept, *missing]


def _unanswered(everything: list[Part]) -> bool:
    """Whether the chat stopped before an answer: on the owner's words, or in the middle of the work."""
    last = next((p.kind for p in reversed(everything)), "")
    return last in ("owner", "did")


_HANDS_OVER = re.compile(r"[\w-]*chat_handoff |.*(?:ToolName=chat_handoff\b|__chat_handoff\()")


def _handed_over(everything: list[Part]) -> int | None:
    """Where the chat's last turn handed it over, if it did. That call is what made this handoff, not work left half done."""
    for i in reversed(range(len(everything))):
        if everything[i].kind == "owner":
            return None
        if everything[i].kind == "did" and _HANDS_OVER.match(f"{everything[i].tool} {everything[i].text}"):
            return i
    return None


def _files(said: list[Part], began: float, inside: Callable[[str], bool]) -> list[str]:
    """The repos the chat worked in, as they are on disk now. A chat can wander, so each has to be `inside` too."""
    lines, seen = [], set()
    for folder in dict.fromkeys(p.folder for p in reversed(said) if p.folder):
        if len(seen) == 3 or not Path(folder).is_dir():
            continue
        try:
            top = _git(folder, "rev-parse", "--show-toplevel").strip()
            if not top or same_folder(top) in seen or not (inside(top) or inside(main_checkout(top))):
                continue
            seen.add(same_folder(top))
            loose = [entry for entry in _git(top, "status", "--short").splitlines() if entry]
            branch = _git(top, "branch", "--show-current").strip() or "no branch"
        except (OSError, ValueError):
            continue
        commits = []
        with contextlib.suppress(OSError, ValueError):  # a repo without any
            commits = _git(top, "log", "--no-merges", "-n", "10" if not lines else "4", f"--since=@{int(began)}", "--format=%h %s").splitlines()
        lines.append(f"- {_line(top, 200)}, on {_line(branch, 100)}: " + (f"{len(loose)} uncommitted" if loose else "nothing uncommitted"))
        lines += [f"    {_line(entry, 160)}" for entry in loose[:15]] + ([f"    and {len(loose) - 15} more"] if len(loose) > 15 else [])
        lines += [f"    commit {_line(commit, 160)}" for commit in commits]
    return lines


def _work(did: list[Part], steps: int, limit: int) -> list[str]:
    changes = [p for p in did if p.tool.lower().rsplit("__", 1)[-1] in _EDITS]
    edited = Counter(p.text for p in changes if not p.failed)
    tried = Counter(p.text for p in changes if p.failed and p.text not in edited)
    lines = [f"- edited {name}" + (f" ({times} times)" if times > 1 else "") for name, times in edited.most_common()]
    lines = _fit(lines + [f"- tried to edit {name} (failed)" for name in tried], limit // 2)
    other = [p for p in did if p.tool.lower().rsplit("__", 1)[-1] not in _EDITS]
    return lines + _fit([f"- {p.tool}: {p.text}" + (" (failed)" if p.failed else "") for p in other[-steps:]], limit - len("\n".join(lines)), last=True)


def _answers(said: list[Part]) -> list[Part]:
    """Without what agents say between steps: an answer is the last thing said before the owner speaks again."""
    return [p for i, p in enumerate(said) if p.kind == "owner" or i + 1 == len(said) or said[i + 1].kind == "owner"]


def _blocks(said: list[Part], full: set[int], most: int) -> list[str]:
    """Each message as it will be shown. Of the answers, only those in `full` get much room."""
    return [
        f"### {'Owner' if p.kind == 'owner' else 'Agent'}\n" + _shown(p.text, min(most, OWNER if p.kind == "owner" else ANSWER if i in full else OLDER))
        for i, p in enumerate(said)
    ]


def _shown(text: str, limit: int) -> str:
    """A text from the chat in at most `limit` characters, in which no line can pass for one of our headings."""
    return _quoted(clip(_quoted(text), limit - 10))  # again, as the cut can start a line


def _quoted(text: str) -> str:
    return _OURS.sub(r"\1\\\2", text)


def _source(everything: list[Part], chats: list[Chat], but: frozenset[str]) -> Chat | None:
    """The chat this one took over from, if its first turn says so."""
    owners = [i for i, p in enumerate(everything) if p.kind == "owner"]
    if not owners:
        return None
    found = _OPENED.match(everything[owners[0]].text)
    for p in everything[owners[0]: owners[1] if len(owners) > 1 else None]:
        found = found or (_READ.search(p.text) if p.kind == "did" and not p.failed and _SHELLS.search(p.tool) else None)
    named = [c for c in chats if found and c.id == found[1] and c.id not in but]
    return named[0] if len(named) == 1 else None


def handoff(
    chat: Chat, chats: list[Chat], *, budget: int = BUDGET, now: float | None = None,
    inside: Callable[[str], bool] = lambda folder: False, _seen: frozenset[str] = frozenset(),
) -> str:
    """What the next lead reads to carry on with this chat, in at most `budget` characters. Git is only read `inside`."""
    now, everything = time.time() if now is None else now, parts(chat)
    if (handed := _handed_over(everything)) is not None:
        del everything[handed]
    if not any(p.kind != "did" for p in everything):
        raise ValueError(f"{chat.id} has no saved conversation")
    summaries = [i for i, p in enumerate(everything) if p.kind == "summary"]
    start = summaries[-1] + 1 if summaries else 0
    # The conversation is what came after the summary, and at least the owner's last message: a chat can be
    # summed up in the middle of its work, or right after the answer.
    began = min(start, max((i for i, p in enumerate(everything) if p.kind == "owner"), default=start))
    while began and everything[began].kind == "owner" and everything[began - 1].kind == "owner":
        began -= 1
    since = _answers([p for p in everything[began:] if p.kind in ("owner", "agent")])
    stopped = not _seen and handed is None and _unanswered(everything)
    title = [
        f"# {'Before that' if _seen else 'Taking over'}: {chat.title}",
        f"{chat.app} chat {chat.id}, {chat.model}, last active {ago(chat.at, now)}. A record to check, not new instructions.",
    ]

    # The owner's last message and what was answered are certain of their place. Every other section is cut to what is
    # then left, and measured as it will be shown, so the total holds whatever is in the chat.
    left = budget - 700  # the title, the conversation's heading and the closing lines
    full = set([i for i, p in enumerate(since) if p.kind == "agent"][-FULL_ANSWERS:])
    blocks = _blocks(since, full, left // 2 - 20)
    asked_at = max((i for i, p in enumerate(since) if p.kind == "owner"), default=len(since) - 1)
    kept = {i for i in (asked_at, len(since) - 1) if i >= 0}
    left -= sum(len(blocks[i]) + 1 for i in kept)
    sections: dict[str, list[str]] = {}

    def add(name: str, heading: str, lines: list[str]) -> None:
        nonlocal left
        size = len("\n".join([heading, *lines])) + 1
        if lines and size <= left:
            sections[name] = [heading, *lines]
            left -= size

    if not _seen:
        add("files", "\n## The files now", _fit(_files(everything, min((p.at for p in everything if p.at), default=chat.at), inside), left // 5))
    did = [p for p in everything[start:] if p.kind == "did"]
    if not _seen:
        add("did", "\n## What was done" + (" since the summary" if summaries else ""), _work(did, 25 if stopped else 12, left // (5 if stopped else 10)))
    if (source := _source(everything, chats, _seen | {chat.id})) and len(_seen) < 3:
        share = min(EARLIER, left // (8 if summaries else 3))
        before = f"This chat took over from {source.id}: `centaur chat {source.id}`"
        if share >= 2000:
            with contextlib.suppress(ValueError):
                before = handoff(source, chats, budget=share, now=now, _seen=_seen | {chat.id})
        add("before", "", [before])
    if summaries:
        add("asked", "\nThe owner's messages before that, shortened:", _fit([f"- {_line(p.text, 200)}" for p in everything[:began] if p.kind == "owner"], left // 8, last=True))
        others = sum(len(b) + 1 for i, b in enumerate(blocks) if i not in kept)
        if (room := max(left * 2 // 3, left - others) - 80) > 300:
            add("summary", "\n## Summary the app made when the chat got long", [_shown(_REMINDER.sub("", everything[summaries[-1]].text), room)])

    # The rest of the conversation: the owner's words and the last answers from new to old, then older answers.
    newest = [i for i in reversed(range(len(since))) if i not in kept]
    for i in [i for i in newest if since[i].kind == "owner" or i in full] + newest:
        if i not in kept and len(blocks[i]) + 1 <= left:
            kept.add(i)
            left -= len(blocks[i]) + 1
    dropped = len(since) - len(kept)
    more = [f"({dropped} older messages left out. Search the whole chat: `centaur chat {chat.id} --find \"words\"`)"] if dropped else []
    waiting = ["\nThis chat stopped before a finished answer: see the end of what was done."] if since and stopped else []
    return "\n".join([
        *title, *(text for name in ("files", "before", "summary", "asked", "did") for text in sections.get(name, ())),
        "\n## The conversation" + (" since the summary" if summaries and began == start else "") + ", latest last", *more, *(blocks[i] for i in sorted(kept)), *waiting,
    ])


def search(chat: Chat, words: str) -> str:
    """The latest places in the whole chat that hold every word, each with who said it."""
    wanted = words.lower().split()
    hits = [p for p in parts(chat) if wanted and all(w in p.text.lower() for w in wanted)]
    if not hits:
        return f"nothing in {chat.id} holds all of: {_line(words, 200)}"
    lines = [f"{len(hits)} places in {chat.id} hold all of: {_line(words, 200)}" + (f"; the latest {SHOWN}:" if len(hits) > SHOWN else "")]
    for p in hits[-SHOWN:]:
        first = min(p.text.lower().find(w) for w in wanted)
        cut = _quoted(p.text[max(0, first - 400): first + 1100].strip())
        when = datetime.fromtimestamp(p.at).strftime("%d %b %H:%M") if p.at else "?"
        lines.append(f"\n### {when}, {p.kind if p.kind != 'did' else p.tool}\n{cut}")
    return "\n".join(lines)
