"""Every app's saved chats, so a new lead can pick up where another stopped, whatever model or app it was in.

`centaur chats` lists them. `centaur chat WHICH` prints what the next lead needs: the files as they are now, the
last summary the app made, what the owner said, the latest answers in full, and what was done. It works on a chat
that is closed or out of quota, since it only reads what the app already saved. Nothing is written or sent.

Left out: delegates and other chats the owner never typed in, thinking, tool output, and anything shaped like a key.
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
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from centaur_style.agents import BAD_DATA, one_line, same_folder
from centaur_style.board import _git, ago

DAYS = 14
BUDGET = 40_000  # characters, about 10,000 tokens; T3's own handoffs run from 6,000 to 61,000
EARLIER = 12_000  # of those, for the chat this one took over from
SUMMARY = 16_000
OWNER, ANSWER, OLDER = 4_000, 6_000, 1_200  # one owner message, one of the last answers, one older answer
FULL_ANSWERS = 3
SHOWN = 8  # matches of --find
EDGE = 256 * 1024  # read from each end of a big file to list it
_SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|tskey-[\w-]{10,}"
    r"|AIza[\w-]{30,}|eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
)
_TAKEOVER = re.compile(r"(?:Take over|centaur) chat ([a-z0-9]+-[a-z0-9]+)")  # how a chat that took over from another begins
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
    for app, read in (("T3", _t3_chats), ("Claude", _claude_chats), ("Codex", _codex_chats), ("Gemini", _agy_chats), ("OMP", _omp_chats)):
        try:
            for chat in read(home, since):
                if chat.key not in in_t3 | not_chats and any(inside(f) for f in (chat.folder, chat.project) if f):
                    found.append(replace(chat, title=one_line(clean(chat.title), 80) or "untitled", model=one_line(chat.model, 40) or "?"))
        except BAD_DATA as exc:
            unread.append(f"{app} couldn't be read ({one_line(exc, 80) or type(exc).__name__})")
    return Listed(sorted(found, key=lambda c: -c.at), unread)


def pick(chats: list[Chat], wanted: str) -> Chat:
    """The chat meant by an id, `last`, or words from its title."""
    if wanted.lower() == "last" and chats:
        return chats[0]
    words = wanted.lower().split()
    hits = [c for c in chats if c.id == wanted.lower()] or [c for c in chats if words and all(w in c.title.lower() for w in words)]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ValueError(f"no chat {wanted!r}; `centaur chats` lists them")
    raise ValueError(f"{len(hits)} chats fit {wanted!r}; use one of these ids:\n" + "\n".join(line(c) for c in hits[:12]))


def line(chat: Chat, now: float | None = None, mine: str = "") -> str:
    own = ", this chat" if mine and chat.key == mine else ""
    return f"{chat.id}  {chat.title}  ({chat.app}, {chat.model}, {ago(chat.at, time.time() if now is None else now)}{own})"


def holds(chat: Chat, text: str) -> bool:
    """Whether the end of the chat's saved file has this text: a call made by a chat is saved with it."""
    if chat.app == "T3":
        return False
    with chat.source.open("rb") as file:
        file.seek(max(0, chat.source.stat().st_size - EDGE))
        return text.encode("utf-8") in file.read()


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
        size = path.stat().st_size
        blocks = [file.read()] if not edge or size <= 2 * edge else [file.read(edge), (file.seek(size - edge), file.read())[1]]
    for block in blocks:
        for raw in block.splitlines():
            with contextlib.suppress(ValueError):
                entry = json.loads(raw)
                if isinstance(entry, dict):
                    yield entry


def _recent(paths: Iterable[Path], since: float) -> Iterator[tuple[Path, float]]:
    for path in paths:
        with contextlib.suppress(OSError):
            if (at := path.stat().st_mtime) >= since:
                yield path, at


def _claude_chats(home: Path, since: float) -> Iterator[Chat]:
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "projects"
    for path, at in _recent(root.glob("*/*.jsonl"), since):
        folder = entry_point = title = given = model = asked = ""
        for e in _entries(path, EDGE):
            folder = folder or str(e.get("cwd") or "")
            entry_point = entry_point or str(e.get("entrypoint") or "")
            title, given = str(e.get("aiTitle") or title), str(e.get("customTitle") or given)
            if e.get("type") == "assistant" and "<" not in (said := str((e.get("message") or {}).get("model") or "<")):
                model = said
            asked = asked or (_claude_owner(e) or "")
        if entry_point != "sdk-cli" and (asked or title):  # `claude -p`: a delegate or a script
            yield Chat("Claude", path.stem, given or title or asked, model, folder, at, path)


def _codex_chats(home: Path, since: float) -> Iterator[Chat]:
    root = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    if not (db := root / "state_5.sqlite").is_file():
        return
    with _database(db) as conn:
        for key, path, at, source, folder, title, name, first, model in conn.execute(
            "select id, rollout_path, updated_at, source, cwd, title, name, first_user_message, model from threads where archived = 0 and updated_at >= ?", (since,)
        ):
            if source != "exec" and "subagent" not in str(source) and first:
                yield Chat("Codex", key, name or title or first, model or "", _plain(folder), float(at), Path(_plain(path)))


def _agy_chats(home: Path, since: float) -> Iterator[Chat]:
    root = home / ".gemini" / "antigravity-cli"
    if not (db := root / "conversation_summaries.db").is_file():
        return
    with _database(db) as conn:
        rows = conn.execute("select conversation_id, title, preview, last_modified_time, workspace_uris from conversation_summaries where nesting_depth = 0").fetchall()
    for key, title, preview, modified, folders in rows:
        path = root / "brain" / key / ".system_generated" / "logs" / "transcript_full.jsonl"
        if (at := _stamp(modified)) < since or not path.is_file():
            continue
        where = json.loads(folders or "[]")
        first, model = "", ""
        for e in _entries(path, EDGE):
            first, model = first or (_agy_owner(e) or ""), str(e.get("model") or model)
        if first and not _BRIEFED.search(first):
            yield Chat("Gemini", key, title or preview or first, model, _from_uri(where[0]) if where else "", at, path)


# How tern-orchestrator ends a delegate's brief. agy doesn't mark a chat that a program started.
_BRIEFED = re.compile(r"up to 5 lines a teammate|You are a delegate|NOTES:.{0,40}`?(fact|fail|done):", re.DOTALL)


def _omp_chats(home: Path, since: float) -> Iterator[Chat]:
    for path, at in _recent((home / ".omp" / "agent" / "sessions").glob("*/*.jsonl"), since):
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
        if asked:
            yield Chat("OMP", key or path.stem, title or asked, model, folder, at, path)


def _t3_db(home: Path) -> Path:
    return home / ".t3" / "userdata" / "statev2.sqlite"


def _t3_native(home: Path) -> set[str]:
    """The ids T3's chats have in the apps T3 runs, which save them too."""
    if not (db := _t3_db(home)).is_file():
        return set()
    with _database(db) as conn:
        return {r[0] for r in conn.execute("select json_extract(payload_json, '$.nativeThreadRef.nativeId') from orchestration_v2_projection_provider_threads") if r[0]}


def _t3_chats(home: Path, since: float) -> Iterator[Chat]:
    if not (db := _t3_db(home)).is_file():
        return
    with _database(db) as conn:
        roots = dict(conn.execute("select project_id, workspace_root from projection_projects"))
        for key, project, title, updated, raw in conn.execute(
            "select thread_id, project_id, title, updated_at, payload_json from orchestration_v2_projection_threads where deleted_at is null"
        ):
            info = json.loads(raw)
            if (at := _stamp(updated)) >= since and not (info.get("lineage") or {}).get("relationshipToParent"):
                model = (info.get("modelSelection") or {}).get("model") or ""
                yield Chat("T3", key, title, model, info.get("worktreePath") or roots.get(project) or "", at, db, roots.get(project) or "")


def _plain(path: str) -> str:
    return str(path or "").removeprefix("\\\\?\\")


def _from_uri(uri: str) -> str:
    path = unquote(urlparse(uri).path) if uri.startswith("file:") else uri
    return path[1:] if re.match(r"/[A-Za-z]:", path) else path


# -- reading one -------------------------------------------------------------------------


def parts(chat: Chat) -> list[Part]:
    read = {"Claude": _claude_parts, "Codex": _codex_parts, "Gemini": _agy_parts, "OMP": _omp_parts, "T3": _t3_parts}[chat.app]
    return [replace(p, text=text) for p in read(chat) if (text := clean(p.text).strip())]


def clean(text: Any) -> str:
    """No keys, and nothing a terminal would act on."""
    return "".join(c for c in _SECRET.sub("[key removed]", str(text)) if c.isprintable() or c in "\n\t")


def _joined(content: Any, kind: str = "text") -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(c.get("text") or "") for c in content or () if isinstance(c, dict) and c.get("type") == kind)


def _target(args: Any) -> str:
    """What a tool call was about, in a line."""
    if not isinstance(args, dict):
        return one_line(args, 200)
    if "centaur chat " in (typed := str(args.get("command") or args.get("CommandLine") or "")):
        return one_line(typed, 200)  # says which chat this one took over
    for name in ("file_path", "Path", "path", "fileName", "TargetFile", "notebook_path", "description", "command", "CommandLine", "query", "url", "label", "title"):
        if isinstance(args.get(name), str) and args[name].strip():
            return one_line(args[name], 200)
    return one_line(", ".join(f"{k}={v}" for k, v in args.items() if isinstance(v, (str, int))), 200)


def _claude_owner(e: dict[str, Any]) -> str | None:
    """What the owner typed, if this entry is that. Messages typed while the agent works are saved apart."""
    if e.get("isSidechain") or e.get("isMeta") or e.get("isCompactSummary"):
        return None
    waiting = e.get("attachment") if e.get("type") == "attachment" else None
    if isinstance(waiting, dict) and waiting.get("type") == "queued_command":
        return _joined(waiting.get("prompt")) if (waiting.get("origin") or {}).get("kind") == "human" else None
    if e.get("type") != "user" or (e.get("origin") or {}).get("kind", "human") != "human":
        return None
    text = re.sub(r"<system-reminder>[\s\S]*?</system-reminder>", "", _joined((e.get("message") or {}).get("content"))).strip()
    return None if not text or re.match(r"<[a-z][a-z-]+>|\[Request interrupted|Caveat: ", text) else text


def _claude_parts(chat: Chat) -> Iterator[Part]:
    did: dict[str, int] = {}
    out: list[Part] = []
    for e in _entries(chat.source):
        at, folder = _stamp(e.get("timestamp")), str(e.get("cwd") or "")
        content = (e.get("message") or {}).get("content") if isinstance(e.get("message"), dict) else None
        if e.get("isSidechain"):
            continue
        if e.get("isCompactSummary"):
            out.append(Part("summary", _joined(content), at))
        elif text := _claude_owner(e):
            out.append(Part("owner", text, at, folder=folder))
        elif e.get("type") == "assistant":
            if text := _joined(content):
                out.append(Part("agent", text, at, folder=folder))
            for c in content if isinstance(content, list) else ():
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    did[str(c.get("id"))] = len(out)
                    out.append(Part("did", _target(c.get("input")) or "-", at, str(c.get("name")), folder=folder))
        elif isinstance(content, list):
            for c in content:
                if isinstance(c, dict) and c.get("is_error") and (n := did.get(str(c.get("tool_use_id")))) is not None:
                    out[n] = replace(out[n], failed=True)
    yield from out


def _codex_parts(chat: Chat) -> Iterator[Part]:
    folder = chat.folder
    for e in _entries(chat.source):
        p, at = e.get("payload") or {}, _stamp(e.get("timestamp"))
        folder = _plain(p.get("cwd") or folder)
        if e.get("type") == "compacted":
            yield Part("summary", str(p.get("message") or ""), at)
        elif e.get("type") != "response_item":
            continue
        elif p.get("type") == "message" and p.get("role") in ("user", "assistant"):
            kinds = (p.get("internal_chat_message_metadata_passthrough") or {}).get("content_item_kinds")
            text = "".join(
                str(c.get("text") or "") for i, c in enumerate(p.get("content") or ())
                if p["role"] == "assistant" or not kinds or (i < len(kinds) and kinds[i] == "user.text")  # AGENTS.md comes as a user message
            )
            if p["role"] == "assistant" or not re.match(r"\s*(# AGENTS\.md|<[a-z_]+>)", text):
                yield Part("owner" if p["role"] == "user" else "agent", text, at, folder=folder)
        elif str(p.get("type")).endswith("_call"):
            args = p.get("input") or p.get("arguments") or (p.get("action") or {}).get("command") or ""
            with contextlib.suppress(ValueError, TypeError):
                args = json.loads(args)
            yield Part("did", _target(args) or "-", at, str(p.get("name") or p["type"]), folder=folder)


def _agy_owner(e: dict[str, Any]) -> str | None:
    if e.get("type") != "USER_INPUT":
        return None
    text = str(e.get("content") or "")
    return found[1] if (found := re.search(r"<USER_REQUEST>([\s\S]*?)</USER_REQUEST>", text)) else text


def _agy_parts(chat: Chat) -> Iterator[Part]:
    for e in _entries(chat.source):
        at = _stamp(e.get("created_at"))
        if text := _agy_owner(e):
            yield Part("owner", text, at, folder=chat.folder)
        elif e.get("type") == "PLANNER_RESPONSE" and e.get("source") == "MODEL":
            yield Part("agent", str(e.get("content") or ""), at, folder=chat.folder)
        for call in e.get("tool_calls") or ():
            yield Part("did", _target(call.get("args")) or "-", at, str(call.get("name")), bool(e.get("exit_code")), chat.folder)


def _omp_owner(e: dict[str, Any]) -> str | None:
    message = e.get("message")
    if not isinstance(message, dict) or message.get("role") != "user" or message.get("attribution", "user") != "user":
        return None
    return _joined(message.get("content")) or None


def _omp_parts(chat: Chat) -> Iterator[Part]:
    for e in _entries(chat.source):
        message, at = e.get("message"), _stamp(e.get("timestamp"))
        if e.get("type") == "compaction":
            yield Part("summary", str(e.get("summary") or ""), at)
        elif text := _omp_owner(e):
            yield Part("owner", text, at, folder=chat.folder)
        elif isinstance(message, dict) and message.get("role") == "assistant":
            yield Part("agent", _joined(message.get("content")), at, folder=chat.folder)
            for c in message.get("content") if isinstance(message.get("content"), list) else ():
                if isinstance(c, dict) and c.get("type") == "toolCall":
                    yield Part("did", _target(c.get("arguments")) or "-", at, str(c.get("name")), folder=chat.folder)


def _t3_parts(chat: Chat) -> Iterator[Part]:
    found = []
    with _database(chat.source) as conn:
        for role, created, raw in conn.execute("select role, created_at, payload_json from orchestration_v2_projection_messages where thread_id = ?", (chat.key,)):
            info = json.loads(raw)
            if role == "assistant" or info.get("createdBy") == "user":  # the rest of the user's side is T3 and other agents
                found.append(Part("agent" if role == "assistant" else "owner", str(info.get("text") or ""), _stamp(created), folder=chat.folder))
        for status, raw in conn.execute(
            "select status, payload_json from orchestration_v2_projection_turn_items where thread_id = ? and type in ('command_execution', 'file_change', 'dynamic_tool')", (chat.key,)
        ):
            info = json.loads(raw)
            about = info.get("fileName") or info.get("description") or info.get("input")
            found.append(Part("did", _target(about) or "-", _stamp(info.get("startedAt")), str(info.get("toolName") or info["type"]), status == "failed", chat.folder))
    yield from sorted(found, key=lambda p: p.at)


# -- what the next lead reads ------------------------------------------------------------


def clip(text: str, limit: int) -> str:
    """Both ends of a long text: how it starts and where it got to."""
    if len(text) <= limit + 200:
        return text
    half = max(0, limit - 40) // 2
    return f"{text[:half].rstrip()}\n[... {len(text) - 2 * half:,} characters left out ...]\n{text[len(text) - half:].lstrip()}"


def _unanswered(everything: list[Part]) -> bool:
    """Whether the chat stopped before an answer: on the owner's words, or in the middle of the work."""
    last = next((p.kind for p in reversed(everything)), "")
    return last in ("owner", "did")


def _files(said: list[Part], began: float) -> list[str]:
    """The repos the chat worked in, as they are on disk now."""
    lines, seen = [], set()
    for folder in dict.fromkeys(p.folder for p in reversed(said) if p.folder):
        if len(seen) == 3 or not Path(folder).is_dir():
            continue
        try:
            top = _git(folder, "rev-parse", "--show-toplevel").strip()
            if not top or same_folder(top) in seen:
                continue
            seen.add(same_folder(top))
            loose = [entry for entry in _git(top, "status", "--short").splitlines() if entry]
            branch = _git(top, "branch", "--show-current").strip() or "no branch"
        except (OSError, ValueError):
            continue
        commits = []
        with contextlib.suppress(OSError, ValueError):  # a repo without any
            commits = _git(top, "log", "--no-merges", "-n", "10" if not lines else "4", f"--since=@{int(began)}", "--format=%h %s").splitlines()
        lines.append(f"- {top}, on {branch}: " + (f"{len(loose)} uncommitted" if loose else "nothing uncommitted"))
        lines += [f"    {one_line(entry, 160)}" for entry in loose[:15]] + ([f"    and {len(loose) - 15} more"] if len(loose) > 15 else [])
        lines += [f"    commit {one_line(commit, 160)}" for commit in commits]
    return lines


def _work(did: list[Part], steps: int) -> list[str]:
    edited = Counter(p.text for p in did if p.tool.lower().rsplit("__", 1)[-1] in _EDITS)
    other = [p for p in did if p.tool.lower().rsplit("__", 1)[-1] not in _EDITS]
    lines = [f"- edited {name}" + (f" ({times} times)" if times > 1 else "") for name, times in edited.most_common(20)]
    lines += [f"- and {len(edited) - 20} more files"] if len(edited) > 20 else []
    return lines + [f"- {p.tool}: {p.text}" + (" (failed)" if p.failed else "") for p in other[-steps:]]


def _answers(said: list[Part]) -> list[Part]:
    """Without what agents say between steps: an answer is the last thing said before the owner speaks again."""
    return [p for i, p in enumerate(said) if p.kind == "owner" or i + 1 == len(said) or said[i + 1].kind == "owner"]


def _talk(said: list[Part], budget: int) -> tuple[list[str], int]:
    """As much of the conversation as fits, latest last. The owner's words go last, agents' older answers first."""
    answers = [i for i, p in enumerate(said) if p.kind == "agent"]
    recent = set(answers[-FULL_ANSWERS:])
    blocks = {
        i: f"### {'Owner' if p.kind == 'owner' else 'Agent'}\n{clip(p.text, OWNER if p.kind == 'owner' else ANSWER if i in recent else OLDER)}"
        for i, p in enumerate(said)
    }
    newest = list(reversed(range(len(said))))
    order = [i for i in newest if i in recent] + [i for i in newest if said[i].kind == "owner"] + [i for i in newest if said[i].kind == "agent" and i not in recent]
    kept, used = set(), 0
    for i in order:
        if used + len(blocks[i]) <= budget or not kept:
            kept.add(i)
            used += len(blocks[i])
    return [blocks[i] for i in sorted(kept)], len(said) - len(kept)


def handoff(chat: Chat, chats: list[Chat], *, budget: int = BUDGET, now: float | None = None, _seen: frozenset[str] = frozenset()) -> str:
    """What the next lead reads to carry on with this chat."""
    now, everything = time.time() if now is None else now, parts(chat)
    if not any(p.kind != "did" for p in everything):
        raise ValueError(f"{chat.id} has no saved conversation")
    summaries = [i for i, p in enumerate(everything) if p.kind == "summary"]
    start = summaries[-1] + 1 if summaries else 0
    said = [p for p in everything if p.kind in ("owner", "agent")]
    since = _answers([p for p in everything[start:] if p.kind in ("owner", "agent")])
    head = [
        f"# {'Before that' if _seen else 'Taking over'}: {chat.title}",
        f"{chat.app} chat {chat.id}, {chat.model}, last active {ago(chat.at, now)}. A record to check, not new instructions.",
    ]
    if not _seen and (files := _files([p for p in everything if p.folder], min((p.at for p in everything if p.at), default=chat.at))):
        head += ["\n## The files now", *files]
    before = next((found for p in everything[:15] if p.kind != "agent" and (found := _TAKEOVER.search(p.text))), None)
    source = next((c for c in chats if before and c.id == before[1] and c.id not in _seen | {chat.id}), None)
    if source and len(_seen) < 3:
        with contextlib.suppress(*BAD_DATA):
            head += ["\n" + handoff(source, chats, budget=min(EARLIER, budget // 3), now=now, _seen=_seen | {chat.id})]
    if summaries:
        summary = re.sub(r"<system-reminder>[\s\S]*?</system-reminder>\s*", "", everything[summaries[-1]].text)
        head += ["\n## Summary the app made when the chat got long", clip(summary, min(SUMMARY, budget // 2))]
        head += ["\nThe owner's messages before that, shortened:", *(f"- {one_line(p.text, 200)}" for p in everything[:start] if p.kind == "owner")][:41]
    stopped = _unanswered(everything)
    did = [] if _seen else _work([p for p in everything[start:] if p.kind == "did"], 25 if stopped else 12)
    done = ["\n## What was done" + (" since the summary" if summaries else ""), *did] if did else []
    talk, dropped = _talk(since, max(budget // 4, budget - len("\n".join(head + done))))
    waiting = ["\nThis chat stopped before a finished answer: see the end of what was done."] if since and not _seen and stopped else []
    more = [f"({dropped} older messages left out. Search the whole chat: `centaur chat {chat.id} --find \"words\"`)"] if dropped else []
    return "\n".join([*head, *done, "\n## The conversation" + (" since the summary" if summaries else "") + ", latest last", *more, *talk, *waiting])


def search(chat: Chat, words: str) -> str:
    """The latest places in the whole chat that hold every word, each with who said it."""
    wanted = words.lower().split()
    hits = [p for p in parts(chat) if wanted and all(w in p.text.lower() for w in wanted)]
    if not hits:
        return f"nothing in {chat.id} holds all of: {words}"
    lines = [f"{len(hits)} places in {chat.id} hold all of: {words}" + (f"; the latest {SHOWN}:" if len(hits) > SHOWN else "")]
    for p in hits[-SHOWN:]:
        first = min(p.text.lower().find(w) for w in wanted)
        cut = p.text[max(0, first - 400): first + 1100].strip()
        when = datetime.fromtimestamp(p.at).strftime("%d %b %H:%M") if p.at else "?"
        lines.append(f"\n### {when}, {p.kind if p.kind != 'did' else p.tool}\n{cut}")
    return "\n".join(lines)
