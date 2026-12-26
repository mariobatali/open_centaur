"""How each official CLI is launched headlessly and how its JSON is read back.

Only the stock binaries are run, under whatever login they already have. Nothing here
reads, copies or forwards credentials.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from . import DelegateError, panel

ACCESS = ("write", "read")

# Removed from workers so a stray key can't switch a CLI from subscription to API billing.
API_KEY_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENCODE_API_KEY",
)


@dataclass(frozen=True)
class Provider:
    name: str
    exe: str
    efforts: tuple[str, ...]
    default_model: str | None
    default_effort: str | None
    recommended_models: tuple[str, ...] = ()


PROVIDERS = {
    p.name: p
    for p in (
        Provider(
            "claude",
            "claude",
            ("low", "medium", "high", "xhigh", "max"),
            panel.default_model("claude"),
            "medium",
            panel.models("claude"),
        ),
        # Effort is always explicit: Codex otherwise takes whatever config.toml says.
        Provider(
            "codex",
            "codex",
            ("low", "medium", "high", "xhigh", "max", "ultra"),
            panel.default_model("codex"),
            "medium",
            panel.models("codex"),
        ),
        Provider(
            "agy",
            "agy",
            ("none", "low", "medium", "high", "xhigh", "max"),
            panel.default_model("agy"),
            "medium",
            panel.models("agy"),
        ),
    )
}

# An empty modelProvider selects agy's default backend, the signed-in Google subscription.
# --settings lasts for one run and is never saved.
AGY_SETTINGS: dict[str, Any] = {"modelProvider": ""}
# Plan mode denies every command, git diff included, unless a rule allows it. On Windows a
# rule must match the whole command line, and agy is Go (RE2: no negative lookahead).
# Use a strict character allowlist (blocking quotes, backslashes, carets, parentheses, braces,
# wildcards, %, and shell metacharacters) paired with an explicit deny rule (Deny > Ask > Allow).
AGY_READ_RULE = r"command(regex:git (diff|log|show|status|blame)( [A-Za-z0-9 ._/:,=~@+-]*)?)"
AGY_READ_DENY_RULE = (
    r"command(regex:.*\s(-[oc]|(--output|--ext-d|--textc|--exec-p|--git-d"
    r"|--config-e|--work-t|--upload-p|--no-in)[A-Za-z0-9-]*(\s|=|$)).*)"
)
# agy ends the whole run at the first denied command, so it has to know the rule beforehand.
AGY_READ_NOTE = (
    "[Read-only session. Shell commands are limited to a single plain git diff, git log, "
    "git show, git status or git blame per call: no chaining, pipes, redirection, quotes, "
    "backslashes, carets, parentheses, braces, % or * wildcards, or write/exec flags like "
    "--output, -o, -c, --ext-diff, --textconv, --exec-path, --config-env, --work-tree, "
    "--git-dir or --upload-pack (use forward slashes and HEAD~1), and any other command ends the "
    "session. So do git -C and reading a file outside this workspace: stay in this folder, and say "
    "what you couldn't check. Open files with your file-reading tool, not the shell. Give your answer as the "
    "reply itself, not as a plan to approve.]\n\n"
)

AGY_NO_GIT_NOTE = (
    "[This folder is not inside a git repository, so plain git commands fail here too. Work from the "
    "files and the brief.]\n\n"
)

# Sent once, in the same conversation, when a blocked command ended the run without an answer.
AGY_RESCUE_PROMPT = (
    "A command you tried was blocked by this session's permissions, and that ended the run before "
    "you answered. Don't retry it or a variant of it. Continue the task from where you stopped, "
    "using only what is allowed, and say in your answer what you couldn't check because of it."
)

# openai/codex#21606: the Windows sandbox starts PowerShell in C:\\ whatever the folder.
CODEX_WINDOWS_NOTE = (
    "[Your shell may start in C:\\ instead of the project. Begin every shell command with: "
    "Set-Location -LiteralPath '{cwd}'; ]\n\n"
)

# Values also pass through codex.cmd, where cmd.exe would interpret & | % and friends.
_SAFE_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]*")
_MAX_COMMAND_LINE = 32_000  # Windows allows 32,767 UTF-16 units; an emoji is two


def get(name: str) -> Provider:
    try:
        return PROVIDERS[name]
    except KeyError:
        raise DelegateError(
            f"unknown provider {name!r}; use one of: {', '.join(PROVIDERS)}"
        ) from None


def check_options(provider: Provider, model: str | None, effort: str | None, access: str) -> None:
    if model is not None and not _SAFE_VALUE.fullmatch(model):
        raise DelegateError(f"not a model id: {model!r}")
    if effort is not None and effort not in provider.efforts:
        raise DelegateError(
            f"{provider.name} has no effort {effort!r}; use one of: {', '.join(provider.efforts)}"
        )
    if access not in ACCESS:
        raise DelegateError(f"access must be one of: {', '.join(ACCESS)}")


def find_exe(provider: Provider) -> list[str]:
    path = shutil.which(provider.exe)
    if path is None:
        raise DelegateError(f"the {provider.exe} CLI is not on PATH")
    return [path]


def build_command(
    provider: str,
    exe: list[str],
    prompt: str,
    cwd: str,
    *,
    model: str | None = None,
    effort: str | None = None,
    access: str = "write",
    resume: str | None = None,
    new_session_id: str | None = None,
    in_git: bool = True,
) -> tuple[list[str], str | None]:
    """The command line for one turn, and the text to write to its stdin (None: no stdin)."""
    if resume is not None and not _SAFE_VALUE.fullmatch(resume):
        raise DelegateError(f"not a session id: {resume!r}")
    read_only = access == "read"
    argv = list(exe)

    if provider == "claude":
        argv += ["-p", "--output-format", "json", "--strict-mcp-config"]
        if read_only:
            argv += [
                "--restricted",
                "--tools",
                "Read,Grep,Glob",
                "--permission-mode",
                "dontAsk",
                "--disallowedTools=Bash,Edit,Write,NotebookEdit",
            ]
        else:
            argv += ["--permission-mode", "auto", "--permission-prompts", "none"]
            argv += ["--disallowedTools=Agent"]  # delegates don't delegate; also ~1,900 tokens
        if model:
            argv += ["--model", model]
        if effort:
            argv += ["--effort", effort]
        if resume:
            argv += ["--resume", resume]
        elif new_session_id:
            argv += ["--session-id", new_session_id]
        return argv, prompt

    if provider == "codex":
        # `exec resume` has no --sandbox of its own, so every option goes before it.
        argv += ["exec", "--json", "--sandbox", "read-only" if read_only else "workspace-write"]
        if not resume:
            argv += ["--no-subagents"]  # delegates don't delegate; retained on resume (~1,300 tokens)
        # Nobody can answer an approval here: a blocked command goes back to the model instead.
        argv += ["-c", "approval_policy=never"]
        # An enabled=false key alone is an invalid transport on hosts without this server.
        argv += ["-c", "mcp_servers.tern-orchestrator={command='tern-orch',enabled=false}"]
        if effort:
            argv += ["-c", f"model_reasoning_effort={effort}"]
        if model:
            argv += ["--model", model]
        if not in_git:
            argv += ["--skip-git-repo-check"]
        argv += ["resume", resume, "-"] if resume else ["-"]
        if os.name == "nt":
            prompt = CODEX_WINDOWS_NOTE.format(cwd=cwd.replace("'", "''")) + prompt
        return argv, prompt

    if provider == "agy":
        settings = dict(AGY_SETTINGS)
        if read_only:
            settings["permissions"] = {"allow": [AGY_READ_RULE], "deny": [AGY_READ_DENY_RULE]}
            prompt = AGY_READ_NOTE + ("" if in_git else AGY_NO_GIT_NOTE) + prompt
        argv += ["--settings", json.dumps(settings), "--output-format", "stream-json"]
        argv += ["--mode", "plan" if read_only else "auto"]
        if model:
            argv += ["--model", model]
        if effort:
            argv += ["--effort", effort]
        if resume:
            argv += ["--conversation", resume]
        argv += [f"-p={prompt}"]  # a bare -p takes the next flag as its prompt
        if len(subprocess.list2cmdline(argv).encode("utf-16-le", "replace")) // 2 > _MAX_COMMAND_LINE:
            raise DelegateError(
                "agy takes its prompt on the command line and this one is too long; "
                "write the brief to a file and send a prompt that points to it"
            )
        return argv, None

    raise DelegateError(f"unknown provider {provider!r}")


# -- reading results ---------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _records(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def parse_output(provider: str, stdout: str, exit_code: int) -> dict[str, Any]:
    """One shape for all three: ok, session_id, text, error, usage, denied."""
    parse = {"claude": _parse_claude, "codex": _parse_codex, "agy": _parse_agy}[provider]
    out = {"ok": False, "session_id": None, "text": "", "error": None, "usage": None, "denied": []}
    out.update(parse(stdout))
    out["text"] = _text(out["text"])
    out["error"] = _text(out["error"]) or None
    if not isinstance(out["session_id"], str):
        out["session_id"] = None
    if isinstance(out["usage"], dict):  # Claude nests a page of detail under the totals
        out["usage"] = {k: v for k, v in out["usage"].items() if isinstance(v, int)}
    else:
        out["usage"] = None
    if out["ok"] and exit_code != 0:
        out.update(ok=False, error=f"exited with code {exit_code}")
    elif out["ok"] and not out["text"].strip():
        # agy reports SUCCESS with an empty response when headless mode denied what it needed.
        why = f" after these were denied: {', '.join(out['denied'])}" if out["denied"] else ""
        out.update(ok=False, error=f"finished without an answer{why}")
    elif not out["ok"] and not out["error"]:
        out["error"] = f"no result in the output (exit code {exit_code})"
    return out


def _json_objects(stdout: str) -> list[dict[str, Any]]:
    try:
        whole = json.loads(stdout)
        return [whole] if isinstance(whole, dict) else []
    except (ValueError, RecursionError):
        pass
    found = []
    for line in stdout.splitlines():
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


def _parse_claude(stdout: str) -> dict[str, Any]:
    results = [o for o in _json_objects(stdout) if o.get("type") == "result"]
    if not results:
        return {}
    r = results[-1]
    text = r.get("result") or ""
    ok = not r.get("is_error") and r.get("subtype") == "success"
    errors = r.get("errors")
    errors = "; ".join(map(_text, errors)) if isinstance(errors, list) else _text(errors)
    return {
        "ok": ok,
        "session_id": r.get("session_id"),
        "text": text,
        "error": None if ok else (errors or text or r.get("subtype")),
        "usage": r.get("usage"),
        "denied": [_text(d.get("tool_name")) or "?" for d in _records(r.get("permission_denials"))],
    }


def _parse_codex(stdout: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for event in _json_objects(stdout):
        kind = event.get("type")
        if kind == "thread.started":
            out["session_id"] = event.get("thread_id")
        elif kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                out["text"] = item.get("text")  # the last message is the answer
        elif kind == "turn.completed":
            out.update(ok=True, error=None, usage=event.get("usage"))
        elif kind == "turn.failed":
            error = event.get("error")
            if isinstance(error, dict):
                error = error.get("message") or error
            out.update(ok=False, error=error or "turn failed")
        elif kind == "error":
            out.setdefault("error", event.get("message"))
    return out


def _parse_agy(stdout: str) -> dict[str, Any]:
    objects = _json_objects(stdout)
    results = [o["result"] if isinstance(o.get("result"), dict) else o for o in objects]
    results = [r for r in results if "status" in r]
    if not results:
        # Stopped or hung: the first event already named the conversation, so it can be resumed.
        started = [o.get("conversation_id") for o in objects if o.get("event") == "init"]
        return {"session_id": started[-1]} if started else {}
    r = results[-1]
    ok = r["status"] == "SUCCESS"
    return {
        "ok": ok,
        "session_id": r.get("conversation_id") or None,
        "text": r.get("response") or "",
        "error": None if ok else (r.get("error") or f"ended as {r['status']}"),
        "usage": r.get("usage"),
        "denied": [
            _text(d.get("display_name") or d.get("action") or "?")
            for d in _records(r.get("denied_actions"))
        ],
    }


def _plain_command(command: str) -> str:
    """What was run, without the PowerShell wrapper and the Set-Location we asked for."""
    command = re.sub(
        r"^.*?(?:pwsh|powershell)\.exe\"? -Command ", "", command, flags=re.IGNORECASE | re.DOTALL
    )
    command = re.sub(r"Set-Location -LiteralPath '(?:[^']|'')*'\s*;\s*", "", command)
    return command.strip("\"' ")[:300]


# agy tool -> the tool, title, target kind and access that Tern's chat view knows.
_AGY_TOOLS = {
    "run_command": ("bash", "Run", "command", "execute"),
    "read_file": ("read", "Read", "path", "read"),
}


def _agy_tool_event(line: str) -> dict[str, Any] | None:
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    step = event.get("step_update") if isinstance(event, dict) else None
    if not isinstance(step, dict) or step.get("step_type") != "tool":
        return None
    name = _text(step.get("tool_name")) or "tool"
    info = step.get("tool_info")
    params = info.get("parameters") if isinstance(info, dict) else None
    # The first parameter that is text: CommandLine, Path, Query, ...
    values = params.values() if isinstance(params, dict) else ()
    target = next((v for v in values if isinstance(v, str) and v.strip()), "")
    tool, title, target_kind, access = _AGY_TOOLS.get(name, ("tool", name, "text", None))
    out: dict[str, Any] = {
        # A rescue goes on in the same conversation, whose step numbers keep counting.
        "id": f"a{step.get('step_index')}",
        "tool": tool,
        "title": title,
        "target": target.strip()[:300],
        "target_kind": target_kind,
    }
    if access:
        out["access"] = access
    state = step.get("state")
    if state == "ACTIVE":
        return {"kind": "tool_start", **out}
    if state in ("DONE", "ERROR", "CANCELED", "CANCELLED"):
        return {"kind": "tool_end", **out, "exit_code": 0 if state == "DONE" else 1}
    return None  # a state we haven't seen: it doesn't say the tool is finished


def _stream_item(provider: str, line: str) -> tuple[str, dict[str, Any]] | None:
    if provider != "codex":
        return None
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict) or not isinstance(event.get("item"), dict):
        return None
    item = event["item"]
    if item.get("type") == "command_execution" and not isinstance(item.get("command", ""), str):
        return None
    if item.get("type") == "agent_message" and not isinstance(item.get("text"), str):
        return None
    if item.get("type") == "file_change":
        item["changes"] = [
            c for c in _records(item.get("changes")) if isinstance(c.get("path"), str)
        ]
    return event.get("type", ""), item


def parse_stream_event(provider: str, line: str) -> dict[str, Any] | None:
    """Structured event for Tern's native TSP chat surface; None when nothing to render."""
    if provider == "agy":
        return _agy_tool_event(line)
    if not (pair := _stream_item(provider, line)):
        return None
    kind, item = pair
    what = item.get("type")
    item_id = item.get("id") if isinstance(item.get("id"), str) else None
    if kind == "item.started" and what == "command_execution":
        return {
            "kind": "tool_start",
            "id": item_id,
            "tool": "bash",
            "title": "Run",
            "target": _plain_command(item.get("command") or ""),
            "target_kind": "command",
            "access": "execute",
        }
    if kind == "item.completed":
        if what == "command_execution":
            return {
                "kind": "tool_end",
                "id": item_id,
                "tool": "bash",
                "title": "Run",
                "target": _plain_command(item.get("command") or ""),
                "target_kind": "command",
                "access": "execute",
                "exit_code": item["exit_code"] if isinstance(item.get("exit_code"), int) else 0,
            }
        if what == "file_change":
            changes = item.get("changes") or []
            paths = ", ".join(c.get("path", "") for c in changes if c.get("path"))
            return {
                "kind": "tool_end",
                "id": item_id,
                "tool": "edit",
                "title": "Edit",
                "target": paths or f"{len(changes)} file(s)",
                "target_kind": "path",
                "access": "write",
            }
        if what == "agent_message":
            text = item.get("text") or ""
            return {"kind": "message", "text": text} if text else None
        if what == "mcp_tool_call":
            return {
                "kind": "tool_end",
                "id": item_id,
                "tool": "mcp",
                "title": str(item.get("tool") or "mcp"),
                "target": str(item.get("server") or ""),
                "target_kind": "text",
            }
        if what == "web_search":
            return {
                "kind": "tool_end",
                "id": item_id,
                "tool": "web",
                "title": "Search",
                "target": str(item.get("query") or ""),
                "target_kind": "query",
            }
    return None


def describe_event(provider: str, line: str) -> str | None:
    """A line for the tab, for CLIs that stream events; None when there is nothing to say."""
    if provider == "agy":
        tool = _agy_tool_event(line)
        if tool is None:
            return None
        if tool["kind"] == "tool_start":
            return f"$ {tool['target']}" if tool["tool"] == "bash" else f"· {tool['title']} {tool['target']}"
        return "  blocked or failed" if tool["exit_code"] else None
    if not (pair := _stream_item(provider, line)):
        return None
    kind, item = pair
    what = item.get("type")
    if kind == "item.started" and what == "command_execution":
        return f"$ {_plain_command(item.get('command') or '')}"
    if kind == "item.completed":
        if what == "command_execution" and item.get("exit_code"):
            return f"  exit {item['exit_code']}"
        if what == "file_change":
            changes = item.get("changes") or []
            return "\n".join(f"± {c.get('kind', 'change')} {c.get('path', '')}" for c in changes)
        if what == "agent_message":
            return item.get("text")
        if what in ("mcp_tool_call", "web_search"):
            return f"· {what} {item.get('tool') or item.get('query') or ''}"
    return None
