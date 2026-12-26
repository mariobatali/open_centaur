"""The MCP server: seven tools over stdio."""

from __future__ import annotations

import functools
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import DelegateError, handover, jobs, panel, providers, tern

server = MCPServer(
    "tern-orchestrator",
    instructions=(
        "Hand work to claude, codex, or agy; each delegate runs in the background in Tern and returns "
        "a structured result with git diff --stat. Call orchestrator_capabilities once BEFORE printing "
        "a dispatch plan or spawning: it says who is available, what quota is left, and the lane_rules "
        "to follow. Pick models and efforts as core/routes.toml has them (`centaur route <task>`), from "
        f"this panel only: {panel.describe()}. Prompts must stand alone: the delegate sees nothing else. "
        "Keep labels <=30 chars."
    ),
)


_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_MUTATING = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    open_world_hint=False,
)
_IDEMPOTENT_MUTATING = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def tool(fn=None, *, annotations: ToolAnnotations | None = None):
    """Register a tool whose DelegateErrors reach the caller; the SDK hides other exceptions."""

    def decorator(target):
        if inspect.iscoroutinefunction(target):

            @functools.wraps(target)
            async def wrapped(*args, **kwargs):
                try:
                    return await target(*args, **kwargs)
                except DelegateError as e:
                    raise ToolError(str(e)) from e

        else:  # the SDK runs these on a worker thread, so they may block

            @functools.wraps(target)
            def wrapped(*args, **kwargs):
                try:
                    return target(*args, **kwargs)
                except DelegateError as e:
                    raise ToolError(str(e)) from e

        return server.tool(annotations=annotations)(wrapped)

    return decorator(fn) if fn is not None else decorator


# -- capabilities ------------------------------------------------------------------------


_asked = threading.local()  # .failure: why this thread's last _ask got no answer at all, or None


def _ask(exe: list[str], *args: str) -> str | None:
    _asked.failure = None
    env = {k: v for k, v in os.environ.items() if k.upper() not in providers.API_KEY_VARS}
    # agy spawns a detached --bg-updater every ~15m that flashes Windows Terminal unless exact "true".
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    try:
        done = subprocess.run(
            [*exe, *args],
            env=env,
            stdin=subprocess.DEVNULL,  # never our own stdin, which carries MCP
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
    except subprocess.TimeoutExpired:
        _asked.failure = "it did not answer in time"
        return None
    except OSError as e:
        _asked.failure = f"it could not be started: {e}"
        return None
    return (done.stdout.strip() or done.stderr.strip()) if done.returncode == 0 else None


def _ask_login(exe: list[str], *args: str) -> tuple[str | None, str | None]:
    """The CLI's answer about its login, and why it gave none when it didn't even run."""
    _asked.failure = None
    said = _ask(exe, *args)
    return said, _asked.failure


_CLAUDE_USAGE_LINE = re.compile(r"^Current (.+?):\s*([0-9]+(?:\.[0-9]+)?)%\s*used(.*)$")
_CLAUDE_WEEK_MODEL = re.compile(r"^week \((.+)\)$")
_CODEX_MAX_LOG_AGE_S = 8 * 24 * 3600
_CODEX_SCAN_CHUNK = 1 << 20


def _fmt_pct(value: float) -> str:
    rounded = round(value, 1)
    return f"{int(rounded)}%" if rounded == int(rounded) else f"{rounded:.1f}%"


def _summarize_quota(windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not windows:
        return None
    parts: list[str] = []
    exhausted_reasons: list[str] = []
    for w in windows:
        if w.get("expired"):
            parts.append(f"{w['label']} reset")
            continue
        piece = f"{w['label']} {_fmt_pct(w['used_percent'])} used"
        if w.get("exhausted") and w.get("resets"):
            piece += f" (resets {w['resets']})"
        parts.append(piece)
        if w.get("exhausted") and w.get("blocks_provider", True):
            exhausted_reasons.append(piece)
    exhausted = bool(exhausted_reasons)
    return {
        "exhausted": exhausted,
        "summary": ", ".join(parts),
        "exhausted_reason": "; ".join(exhausted_reasons) if exhausted_reasons else None,
        "windows": [
            {k: v for k, v in w.items() if k != "blocks_provider"}
            for w in windows
        ],
    }


def _parse_iso_epoch(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _claude_quota(exe: list[str]) -> dict[str, Any] | None:
    raw = _ask(
        exe,
        "-p",
        "/usage",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--safe-mode",
        "--tools",
        "",
        "--max-budget-usd",
        "0.01",
    )
    if not raw:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    # Safety check: only accept local /usage (0 turns, 0 tokens).
    if not isinstance(doc, dict) or doc.get("local_command") != "usage":
        return None
    windows: list[dict[str, Any]] = []
    for line in str(doc.get("result") or "").splitlines():
        m = _CLAUDE_USAGE_LINE.match(line.strip())
        if not m:
            continue
        what, pct_s, tail = m.group(1).strip(), m.group(2), m.group(3)
        used = max(0.0, min(100.0, float(pct_s)))
        wm = _CLAUDE_WEEK_MODEL.match(what)
        if what == "session":
            label, blocks = "5h", True
        elif what == "week" or (wm and wm.group(1).lower() == "all models"):
            label, blocks = "7d", True
        elif wm:
            model_name = wm.group(1).strip()
            label = f"7d {model_name}"
            blocks = model_name.lower() in {"all models", "opus"}
        else:
            label, blocks = what, True
        rm = re.search(r"resets\s+(.+)$", tail)
        resets = rm.group(1).strip() if rm else None
        windows.append(
            {
                "label": label,
                "used_percent": round(used, 1),
                "remaining_percent": round(max(0.0, 100.0 - used), 1),
                "resets": resets,
                "exhausted": used >= 100.0,
                "blocks_provider": blocks,
            }
        )
    return _summarize_quota(windows)


def _parse_codex_rollout_line(line: str) -> dict[str, Any] | None:
    if '"rate_limits"' not in line:
        return None
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    if not isinstance(ev, dict) or ev.get("type") != "event_msg":
        return None
    payload = ev.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "token_count":
        return None
    rl = payload.get("rate_limits")
    if not isinstance(rl, dict) or (rl.get("limit_id") or "codex") != "codex":
        return None
    windows = [
        w
        for w in (rl.get("primary"), rl.get("secondary"))
        if isinstance(w, dict) and isinstance(w.get("used_percent"), (int, float))
    ]
    if not windows:
        return None
    at = _parse_iso_epoch(ev.get("timestamp"))
    if at is None:
        return None
    return {"at": at, "windows": windows}


def _last_codex_reading(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            end = f.tell()
            carry = b""
            while end > 0:
                start = max(0, end - _CODEX_SCAN_CHUNK)
                f.seek(start)
                buf = f.read(end - start) + carry
                cut = -1 if start == 0 else buf.find(b"\n")
                if start > 0 and cut < 0:
                    carry = buf
                else:
                    chunk = buf[cut + 1 :].decode("utf-8", errors="replace")
                    for line in reversed(chunk.splitlines()):
                        reading = _parse_codex_rollout_line(line)
                        if reading is not None:
                            return reading
                    carry = buf[: cut + 1]
                end = start
    except OSError:
        return None
    return None


def _codex_quota(
    codex_home: Path | None = None, *, now: float | None = None
) -> dict[str, Any] | None:
    home = codex_home or Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    now_ts = time.time() if now is None else now
    candidates: list[tuple[float, Path]] = []
    for sub in ("sessions", "archived_sessions"):
        root = home / sub
        if not root.is_dir():
            continue
        try:
            for path in root.rglob("rollout-*.jsonl"):
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if now_ts - mtime <= _CODEX_MAX_LOG_AGE_S:
                    candidates.append((mtime, path))
        except OSError:
            continue
    candidates.sort(key=lambda item: item[0], reverse=True)

    best: dict[str, Any] | None = None
    for mtime, path in candidates:
        if best is not None and mtime + 60 < best["at"]:
            break
        reading = _last_codex_reading(path)
        if reading is not None and (best is None or reading["at"] > best["at"]):
            best = reading
    if best is None:
        return None

    windows: list[dict[str, Any]] = []
    for w in best["windows"]:
        mins = int(w.get("window_minutes") or 0)
        label = f"{mins // 1440}d" if mins >= 1440 else f"{max(1, mins // 60)}h"
        used = max(0.0, min(100.0, float(w["used_percent"])))
        resets_at = w.get("resets_at")
        expired = isinstance(resets_at, (int, float)) and now_ts >= float(resets_at)
        resets_str = (
            datetime.fromtimestamp(float(resets_at), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if isinstance(resets_at, (int, float))
            else None
        )
        windows.append(
            {
                "label": label,
                "used_percent": round(used, 1),
                "remaining_percent": round(max(0.0, 100.0 - used), 1),
                "resets": resets_str,
                "expired": expired,
                "exhausted": (not expired) and used >= 100.0,
                "blocks_provider": True,
            }
        )
    return _summarize_quota(windows)


def _parse_agy_quota(raw: str | None, *, now: float | None = None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    groups = ((doc.get("command") or {}).get("data") or {}).get("groups") or []
    now_ts = time.time() if now is None else now
    windows: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        is_gemini = "gemini" in str(group.get("name") or "").lower()
        if not is_gemini:
            continue
        buckets = group.get("buckets") or []
        for key, label in (("5h", "5h"), ("weekly", "7d")):
            for b in buckets:
                if not isinstance(b, dict) or b.get("window") != key:
                    continue
                rem = b.get("remaining_fraction")
                if not isinstance(rem, (int, float)):
                    continue
                rem_clamped = max(0.0, min(1.0, float(rem)))
                used = (1.0 - rem_clamped) * 100.0
                reset_raw = b.get("reset_time") or None
                reset_ts = _parse_iso_epoch(reset_raw)
                expired = reset_ts is not None and now_ts >= reset_ts
                windows.append(
                    {
                        "label": label,
                        "used_percent": round(used, 1),
                        "remaining_percent": round(rem_clamped * 100.0, 1),
                        "resets": reset_raw,
                        "expired": expired,
                        "exhausted": (not expired) and rem_clamped <= 0.0,
                        "blocks_provider": True,
                    }
                )
    return _summarize_quota(windows)


def _claude_facts(exe: list[str]) -> dict[str, Any]:
    said, failure = _ask_login(exe, "auth", "status")
    try:
        auth = json.loads(said or "")
        login = f"{auth['authMethod']} ({auth.get('subscriptionType')})" if auth["loggedIn"] else None
    except (ValueError, KeyError, TypeError):
        login = None
    quota = _claude_quota(exe) if login is not None else None
    return {
        "login": login,
        "login_failure": failure,
        "models": list(providers.PROVIDERS["claude"].recommended_models),
        "quota": quota,
    }


def _codex_facts(exe: list[str]) -> dict[str, Any]:
    try:
        listed = json.loads(_ask(exe, "debug", "models") or "")["models"]
        models = [m["slug"] for m in listed if m.get("visibility") == "list"]
    except (ValueError, KeyError, TypeError):
        models = []
    login, failure = _ask_login(exe, "login", "status")
    quota = _codex_quota() if login is not None else None
    return {"login": login, "login_failure": failure, "models": models, "quota": quota}


def _agy_facts(exe: list[str]) -> dict[str, Any]:
    settings = ["--settings", json.dumps(providers.AGY_SETTINGS)]
    listed, failure = _ask_login(exe, *settings, "models")
    quota_raw = _ask(exe, *settings, "usage", "--json")
    ids = [line.split("\t")[0] for line in (listed or "").splitlines() if "\t" in line]
    # Listed once per effort ("gemini-4-neon-high"); the suffix is what `effort` sets.
    efforts = "|".join(providers.PROVIDERS["agy"].efforts)
    models = [re.sub(rf"-({efforts})$", "", i) for i in ids]
    return {
        "login": "signed in" if ids else None,
        "login_failure": failure,
        "models": list(dict.fromkeys(models)),
        "quota": _parse_agy_quota(quota_raw),
    }


_FACTS = {"claude": _claude_facts, "codex": _codex_facts, "agy": _agy_facts}


def _describe(p: providers.Provider) -> dict[str, Any]:
    try:
        exe = providers.find_exe(p)
    except DelegateError as e:
        return {
            "available": False,
            "logged_in": False,
            "quota_exhausted": False,
            "problem": str(e),
            "reason": "probe_failed",
        }
    facts = _FACTS[p.name](exe)
    failure = facts.pop("login_failure", None)
    logged_in = facts["login"] is not None
    quota = facts.get("quota")
    quota_exhausted = bool(isinstance(quota, dict) and quota.get("exhausted"))
    out = {
        "available": logged_in and not quota_exhausted,
        "logged_in": logged_in,
        "quota_exhausted": quota_exhausted,
        "version": _ask(exe, "--version"),
        **facts,
        "recommended_models": list(p.recommended_models),
        "efforts": list(p.efforts),
        "default_model": p.default_model or "the CLI's own default",
        "default_effort": p.default_effort or "the CLI's own default",
    }
    out["reason"] = "ok"
    if not logged_in and failure:
        out["reason"], out["problem"] = "probe_failed", f"{p.exe} could not be checked: {failure}"
    elif not logged_in:
        out["reason"], out["problem"] = "no_login", "no login visible (signed out, or this shell is sandboxed)"
    elif quota_exhausted:
        out["reason"] = "exhausted"
        reason = quota.get("exhausted_reason") or quota.get("summary") or "usage limit reached"
        out["problem"] = f"quota exhausted: {reason}"
    return out


def quota_report() -> dict[str, dict[str, Any]]:
    """Per provider: can it run, how much of the 5-hour and 7-day windows is used, and `reason`: ok,
    exhausted, no_login or probe_failed. The last two may only be true of the shell that asked."""

    def used(info: dict[str, Any], label: str) -> float | None:
        for w in (info.get("quota") or {}).get("windows") or ():
            if w["label"] == label:
                return 0.0 if w.get("expired") else w["used_percent"]
        return None

    with ThreadPoolExecutor() as pool:
        found = dict(zip(providers.PROVIDERS, pool.map(_describe, providers.PROVIDERS.values())))
    return {
        name: {
            "available": bool(info.get("available")),
            "session_used": used(info, "5h"),
            "week_used": used(info, "7d"),
            "problem": info.get("problem"),
            **({"reason": info["reason"]} if info.get("reason") else {}),
        }
        for name, info in found.items()
    }


# Rules only a Tern lead needs. They travel with the call every lead makes first, so sessions
# outside Tern don't carry them.
LANE_RULES = [
    "Worktree delegates work on tern/<id> branches; you commit the merged result as `round N:`.",
    "Keep labels and final replies concise: the owner often reads them on a phone.",
    "Phone mode (the owner says they are on a phone, until they switch back): pass compact=true on "
    "spawn, wait, status and send; give each delegate a distinct verb-first label of 24 characters "
    "or fewer; wait for related jobs together; report one outcome, blockers first, then changes and "
    "verification, without repeated progress or raw output.",
    "Waiting, for Claude and Gemini leads in a chat: spawn and send return a `wait_command`. Run it as "
    "a background shell command, with every running delegate's id on the one line, tell the owner in "
    "one line what is running, and end your turn. You are woken when all have finished or one goes "
    "wrong, and the owner can talk to you until then. Don't poll or call delegate_wait as well; if your "
    "CLI cuts the command off first, run it again. Codex leads, non-interactive runs, or no "
    "`wait_command`: use delegate_wait.",
    "Delegates end their answer with NOTES, and spawn and send add the ones from this chat and repo to "
    "the next brief (`team_notes` says how many). Spawn adds what the wiki and agents in T3 and OMP "
    "know about the task too (`earlier_notes`). Spawn every judge and every isolated explorer with "
    "notes=\"blind\", and don't retell them the notes yourself.",
    "Read the full status before you act on a partial result, and leave failed delegates open.",
    "Delegates open as cards in Tern's Parked panes, not as tabs, and your tab's title counts them. If the "
    "owner asks where they are: Ctrl+Shift+Up on the PC, `Parked for later` on a phone. A chat you moved with chat_handoff ends up there too, under the new tab.",
    "An agy delegate that hit a blocked command or never started was already retried once: `rescued` "
    "says so. Don't send the same brief to agy a third time.",
    "Changing leads. The owner says something like `continue this in gpt`: call chat_handoff, then stop working "
    "on that chat here. They ask you to pick up another chat, from any app and even one that ran out of quota: "
    "find it with `centaur chats`, read `centaur chat <id>` in full, and carry on.",
    "The owner often asks whether to restart. Say it with every change to Tern itself: a plugin's own "
    "files reload by themselves within seconds, while changes to tern_orchestrator or the shared rules "
    "need a new chat. Restarting Tern is needed only after Tern updates.",
]


@tool(annotations=_READ_ONLY)
def orchestrator_capabilities() -> dict[str, Any]:
    """What can be delegated to: each CLI's login, remaining quota / exhaustion, models, effort
    levels and defaults, and whether Tern is reachable. Call once BEFORE printing a dispatch plan
    or spawning so exhausted providers are skipped. Uses zero model quota."""
    with ThreadPoolExecutor() as pool:
        found = dict(zip(providers.PROVIDERS, pool.map(_describe, providers.PROVIDERS.values())))
    try:
        tern.find_blocks("")  # talks to the running session, unlike --version
        tern_state = tern.version()
    except DelegateError as e:
        tern_state = f"unavailable: {e}"
    return {
        "providers": found,
        "unavailable_providers": [name for name, info in found.items() if not info.get("available")],
        "access": {
            "write": "edits files and runs commands, under each CLI's own auto-approval or sandbox",
            "read": "inspection only (no edits or test suites); for static/diff review",
        },
        "tern": tern_state,
        "can_spawn": jobs.WORKER_FLAG not in os.environ,
        "lane_rules": LANE_RULES,
    }


# -- delegates ---------------------------------------------------------------------------

DelegateId = Annotated[str, Field(description="As returned by delegate_spawn, e.g. codex-1a2b3c")]


@tool(annotations=_MUTATING)
def delegate_spawn(
    provider: Literal["claude", "codex", "agy"],
    prompt: Annotated[str, Field(description="A brief that stands alone; the delegate sees nothing else")],
    cwd: Annotated[str, Field(description="Absolute folder to work in")],
    model: Annotated[str | None, Field(description="Omit for the provider's default")] = None,
    effort: Annotated[
        str | None,
        Field(description="Omit for the default. The ones above high need the owner's say-so: see confirm_effort"),
    ] = None,
    access: Annotated[
        Literal["write", "read"], Field(description="read: review only, no edits")
    ] = "write",
    worktree: Annotated[
        bool,
        Field(description="Work on a new branch in its own git worktree, from HEAD. Use for parallel edits"),
    ] = False,
    label: Annotated[str | None, Field(description="Short name for the tab")] = None,
    compact: Annotated[bool, Field(description="Compact tab and chat for this job")] = False,
    notes: Annotated[
        Literal["share", "blind", "off"],
        Field(
            description="share: gets the notes earlier delegates of this chat left on this repo and what "
            "the wiki has on the task, and leaves its own. blind: gets none, for a judge or an isolated explorer. off: neither"
        ),
    ] = "share",
    confirm_effort: Annotated[
        bool, Field(description="True only once the owner has approved this costly effort for this job")
    ] = False,
) -> dict[str, Any]:
    """Start a delegate in the background in Tern and return at once with its delegate_id.
    Follow with its wait_command in the background, or delegate_wait. It can't ask questions, and
    sandboxed ones can't commit, so review its changes and commit them yourself."""
    if jobs.WORKER_FLAG in os.environ:
        raise DelegateError("this agent is itself a delegate, and delegates can't spawn more")
    if effort in panel.CONFIRM_EFFORTS.get(provider, ()) and not confirm_effort:
        raise DelegateError(
            f"{provider} effort {effort!r} needs the owner's approval: ask them first, then spawn again "
            "with confirm_effort=true, or use high"
        )
    # Only quota stops it here. A login this shell can't see may still be there in the delegate's own tab.
    state = _describe(providers.get(provider))
    if state.get("quota_exhausted"):
        quota_info = state.get("quota") if isinstance(state.get("quota"), dict) else {}
        reason = quota_info.get("exhausted_reason") or quota_info.get("summary")
        problem = (
            state.get("problem")
            if state.get("reason") not in ("no_login", "probe_failed") and state.get("problem")
            else (f"quota exhausted: {reason}" if reason else "quota exhausted")
        )
        raise DelegateError(
            f"{provider} can't take this now: {problem}. "
            "Use the next model `centaur route <task>` gives"
        )
    job_id = jobs.spawn(provider, prompt, cwd, model, effort, access, worktree, label, compact, notes)
    return _started(job_id, compact)


def _as_text(value: Any) -> str:
    """A result field as text; providers sometimes report errors as objects."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def clip(value: Any, limit: int = 240) -> str:
    text = " ".join(_as_text(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _view(state: dict[str, Any], compact: bool) -> dict[str, Any]:
    """Bound previews without modifying the stored result or default response."""
    if not compact:
        return state
    keys = ("delegate_id", "provider", "label", "status", "turn", "seconds", "access")
    out = {k: state[k] for k in keys if k in state}
    for field in ("error", "rescued", "text"):
        if value := clip(state.get(field)):
            out[field] = value
    if state.get("status") in ("failed", "lost") and (hint := clip(state.get("stderr"))):
        out["stderr_hint"] = hint
    if denied := state.get("denied"):
        out["denied_count"] = len(denied) if isinstance(denied, (list, tuple)) else 1
    if isinstance(tree := state.get("worktree"), dict):
        if tree.get("branch"):
            out["branch"] = tree["branch"]
        if tree.get("path"):
            out["worktree_path"] = tree["path"]
        if tree.get("note"):
            out["note"] = tree["note"]
    if isinstance(changes := state.get("changes"), dict):
        if stat := _as_text(changes.get("diff_stat")).strip():
            out["diff_summary"] = stat.splitlines()[-1].strip()[:140]
        more = changes.get("more_new_files")
        more = more if isinstance(more, int) and not isinstance(more, bool) else 0
        new = len(changes.get("new_files") or []) + more
        if new:
            out["new_file_count"] = new
        more_mod = changes.get("more_modified_untracked")
        more_mod = more_mod if isinstance(more_mod, int) and not isinstance(more_mod, bool) else 0
        mod_untracked = len(changes.get("modified_untracked") or []) + more_mod
        if mod_untracked:
            out["modified_untracked_count"] = mod_untracked
        if changes.get("error"):
            out["changes_error"] = clip(changes["error"])
    return out


def wait_command(*delegate_ids: str) -> str | None:
    """A shell line that ends when these delegates do, for a lead to run in the background. None
    when Python's path would need quoting, which bash and PowerShell do differently."""
    python = Path(sys.executable).as_posix()
    if not re.fullmatch(r"[\w./:-]+", python, re.ASCII):
        return None
    # -I: never import from the folder the lead happens to be in, or from its PYTHONPATH.
    return " ".join((python, "-I -m tern_orchestrator.cli wait", *delegate_ids))


def _started(delegate_id: str, compact: bool) -> dict[str, Any]:
    out = dict(_view(jobs.status(delegate_id), compact))
    if out["status"] in jobs.ACTIVE and (command := wait_command(f"{delegate_id}:{out['turn']}")):
        out["wait_command"] = command
    for kind in ("team_notes", "earlier_notes"):
        if notes := jobs.shared_notes(delegate_id, out["turn"], kind):
            out[kind] = notes
    return out


Compact = Annotated[bool, Field(description="Short preview. Omit on delegate_status for details.")]


@tool(annotations=_READ_ONLY)
def delegate_status(
    delegate_id: Annotated[str | None, Field(description="Omit to list recent delegates")] = None,
    compact: Compact = False,
) -> dict[str, Any]:
    """One delegate's state and, once its turn has ended, its answer and changes. Status is
    starting, running, completed, failed, stopped or lost (its tab was closed)."""
    if delegate_id:
        return _view(jobs.status(delegate_id), compact)
    recent = jobs.all_ids()[:20]
    return {"delegates": [_view(jobs.status(i, full=False), compact) for i in recent]}


@tool(annotations=_READ_ONLY)
async def delegate_wait(
    delegate_ids: Annotated[list[str], Field(min_length=1)],
    timeout_s: Annotated[
        float,
        Field(ge=0, le=600, description="Keep under your own tool-call limit, 60s in some clients"),
    ] = 50,
    wait_for: Literal["all", "any"] = "all",
    compact: Compact = False,
) -> dict[str, Any]:
    """Wait for delegates to finish their current turn, then return their results. Running out
    of time stops nothing: done is false, so call again."""
    deadline = time.monotonic() + timeout_s
    enough = all if wait_for == "all" else any
    while True:
        states = [await anyio.to_thread.run_sync(jobs.status, i) for i in delegate_ids]
        done = enough(s["status"] not in jobs.ACTIVE for s in states)
        if done or time.monotonic() >= deadline:
            return {"done": done, "delegates": [_view(s, compact) for s in states]}
        await anyio.sleep(1)


@tool(annotations=_MUTATING)
def delegate_send(
    delegate_id: DelegateId,
    prompt: Annotated[str, Field(description="The follow-up; it remembers the conversation so far")],
    compact: Compact = False,
) -> dict[str, Any]:
    """Send a follow-up to a delegate whose turn has ended. Resumes the same session with the
    same model, effort, access and folder, reusing its open tab (or opening a new one if closed)."""
    if jobs.WORKER_FLAG in os.environ:
        raise DelegateError("this agent is itself a delegate, and delegates can't direct others")
    jobs.send(delegate_id, prompt)
    return _started(delegate_id, compact)


@tool(annotations=_IDEMPOTENT_MUTATING)
def delegate_stop(
    delegate_id: DelegateId,
    close_tab: Annotated[bool, Field(description="Also close the delegate's tabs")] = False,
) -> dict[str, Any]:
    """Stop a running delegate and everything it started. Its edits, worktree and branch are
    kept. On a finished one, use close_tab to tidy up."""
    if jobs.WORKER_FLAG in os.environ:
        raise DelegateError("this agent is itself a delegate, and delegates can't stop others")
    return jobs.stop(delegate_id, close_tab)


@tool(annotations=_MUTATING)
def chat_handoff(
    to: Annotated[str, Field(description="Who takes over: neon, helium, astra (GPT), opus or sonnet")],
    note: Annotated[
        str,
        Field(description="What only you know, in under 250 words: what was decided and why, what failed, what is half done, the next step"),
    ],
    ctx: Context,
    message: Annotated[
        str, Field(description="The owner's next message for the new lead, word for word. Leave out if they gave none")
    ] = "",
    chat: Annotated[str, Field(description="Another chat's id from `centaur chats`. Leave out for this one")] = "",
    effort: Literal["low", "medium", "high"] = "high",
) -> dict[str, Any]:
    """Move a whole chat to another lead, only when the owner asks. Opens a new Tern tab where that model is
    told to read the conversation, the state of the files and your note, then to carry on with the owner.
    Commit or mention unfinished edits first, and tell the owner the new tab's name. This chat stays open, as a card under the new tab."""
    if jobs.WORKER_FLAG in os.environ:
        raise DelegateError("this agent is itself a delegate, and only the owner's own chat can be moved")
    if slot := panel.SLOTS.get(to):
        state = _describe(providers.PROVIDERS[slot["provider"]])
        if not state["available"]:
            raise DelegateError(f"{to} can't take over now: {state.get('problem') or 'unavailable'}")
    params = getattr(ctx.session, "client_params", None)
    client = getattr(getattr(params, "client_info", None) or getattr(params, "clientInfo", None), "name", "") or ""
    return handover.start(to, message=message, note=note, chat=chat, client=client, effort=effort)


def main() -> None:
    server.run("stdio")
