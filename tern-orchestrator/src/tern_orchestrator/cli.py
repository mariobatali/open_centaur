"""CLI bootstrap and diagnostics for tern-orchestrator (`tern-orch`)."""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import DelegateError, jobs

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MCP_NAME = "tern-orchestrator"
_MIN_NODE = (22, 15, 0)
_NODE_VER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def resolve_tern_settings(explicit: str | Path | None = None) -> Path:
    """Locate Tern's settings.json from CLI flag, TERN_CONFIG_DIR, or OS default."""
    if explicit:
        return Path(explicit).expanduser()
    if cfg_dir := os.environ.get("TERN_CONFIG_DIR"):
        return Path(cfg_dir).expanduser() / "settings.json"
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return base / "Tern" / "settings.json"
    return Path.home() / ".config" / "tern" / "settings.json"


def resolve_agy_settings(explicit: str | Path | None = None) -> Path:
    """Locate agy's settings.json from CLI flag or ~/.gemini/antigravity-cli/settings.json."""
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def _read_json_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read {path}: {exc}"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"malformed JSON ({exc.msg} at line {exc.lineno}, col {exc.colno})"
    if not isinstance(data, dict):
        return None, f"expected a JSON object, got {type(data).__name__}"
    return data, None


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError as exc:
                _print_line("WARN", "cleanup", f"could not remove temp file {tmp}: {exc}", err=True)


def _find_tern() -> str | None:
    return shutil.which("tern") or os.environ.get("TERN_EXE")


def _run(cmd: list[str], *, timeout: float = 10.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _build_mcp_entry() -> tuple[dict[str, Any], bool]:
    uv_path = shutil.which("uv")
    cmd = Path(uv_path).resolve().as_posix() if uv_path else "uv"
    entry = {
        "name": _MCP_NAME,
        "enabled": True,
        "transport": "stdio",
        "command": cmd,
        "args": [
            "run",
            "--no-sync",
            "--directory",
            _REPO_ROOT.resolve().as_posix(),
            "python",
            "-m",
            "tern_orchestrator",
        ],
    }
    return entry, uv_path is not None


def _build_agent_command(model: str, effort: str, mode: str) -> str:
    parts = ["tern", "acp", "agy"]
    if model:
        parts += ["--model", model]
    if effort:
        parts += ["--effort", effort]
    if mode:
        parts += ["--mode", mode]
    return " ".join(parts)


def _upsert_mcp(mcp_list: list[Any], entry: dict[str, Any]) -> list[Any]:
    out: list[Any] = []
    replaced = False
    for item in mcp_list:
        if isinstance(item, dict) and item.get("name") == _MCP_NAME:
            if not replaced:
                out.append(entry)
                replaced = True
            continue
        out.append(item)
    if not replaced:
        out.append(entry)
    return out


def _plugin_targets() -> list[tuple[str, str, Path]]:
    nested_limits = _REPO_ROOT.parent / "tern-plugins" / "limits"
    sibling_limits = _REPO_ROOT.parent / "open_centaur" / "tern-plugins" / "limits"
    limits_dir = nested_limits if nested_limits.is_dir() else sibling_limits
    return [
        ("orchestrator", "Delegate Tabs", _REPO_ROOT / "plugin"),
        ("quota", "Usage Limits", limits_dir),
    ]


def _linked_plugin_ids(settings_path: Path) -> tuple[set[str] | None, str | None]:
    tern_exe = _find_tern()
    if tern_exe:
        done = _run([tern_exe, "plugin", "list", "--json"])
        if done and done.returncode == 0:
            try:
                payload = json.loads(done.stdout)
                if isinstance(payload, dict) and isinstance(payload.get("plugins"), list):
                    ids: set[str] = set()
                    for item in payload["plugins"]:
                        if isinstance(item, dict):
                            pid = item.get("id") or item.get("name")
                            if pid:
                                ids.add(str(pid))
                        elif isinstance(item, str):
                            ids.add(item)
                    return ids, None
            except json.JSONDecodeError as exc:
                _print_line(
                    "WARN",
                    "tern-plugins",
                    f"ignoring malformed JSON from 'tern plugin list --json': {exc.msg}",
                    err=True,
                )
    plugins_dir = settings_path.parent / "plugins"
    try:
        if plugins_dir.is_dir():
            ids = set()
            for pid, _, _ in _plugin_targets():
                if (plugins_dir / f"{pid}.path").is_file() or (plugins_dir / pid).is_dir():
                    ids.add(pid)
            return ids, "checked plugins directory (tern plugin list unavailable)"
    except OSError:
        return None, "cannot access plugins directory"
    return None, "tern plugin list unavailable"


def _plugin_checks(settings_path: Path) -> list[dict[str, str]]:
    linked_ids, fallback_note = _linked_plugin_ids(settings_path)
    results: list[dict[str, str]] = []
    for pid, label, src_dir in _plugin_targets():
        name = f"plugin:{pid}"
        if not src_dir.is_dir():
            if linked_ids is not None and pid in linked_ids:
                results.append({"name": name, "status": "OK", "detail": f"{label} ({pid}) linked"})
            else:
                results.append(
                    {
                        "name": name,
                        "status": "WARN",
                        "detail": f"{label} ({pid}) source not found at {src_dir}",
                    }
                )
            continue
        if linked_ids is None:
            results.append(
                {
                    "name": name,
                    "status": "WARN",
                    "detail": f"{label} ({pid}) status unknown ({fallback_note}); link with: tern plugin link {src_dir}",
                }
            )
        elif pid in linked_ids:
            results.append({"name": name, "status": "OK", "detail": f"{label} ({pid}) linked"})
        else:
            results.append(
                {
                    "name": name,
                    "status": "WARN",
                    "detail": f"{label} ({pid}) not linked; run: tern plugin link {src_dir}",
                }
            )
    return results


def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


def _print_line(status: str, label: str, detail: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    stream.write(_ascii(f"[{status}] {label}: {detail}\n"))


# -- setup -------------------------------------------------------------------------------


def _path_exists(path: Path) -> tuple[bool, str | None]:
    try:
        return path.exists(), None
    except OSError as exc:
        return False, f"cannot access {path}: {exc}"


def cmd_setup(args: argparse.Namespace) -> int:
    settings_path = resolve_tern_settings(args.settings)
    exists, access_err = _path_exists(settings_path)
    if access_err:
        _print_line("FAIL", "tern-settings", access_err, err=True)
        return 1
    if exists:
        data, err = _read_json_object(settings_path)
        if err or data is None:
            _print_line("FAIL", "tern-settings", f"{settings_path}: {err}", err=True)
            return 1
    else:
        data = {}

    updated = copy.deepcopy(data)
    agents = updated.get("agents")
    if agents is None:
        agents = {}
    elif not isinstance(agents, dict):
        _print_line("FAIL", "tern-settings", "'agents' must be a JSON object", err=True)
        return 1

    mcp = agents.get("mcp")
    if mcp is None:
        mcp = []
    elif not isinstance(mcp, list):
        _print_line("FAIL", "tern-settings", "'agents.mcp' must be a JSON array", err=True)
        return 1

    mcp_entry, uv_found = _build_mcp_entry()
    if not uv_found:
        _print_line("WARN", "uv", "uv not found on PATH; wrote 'uv' as MCP command")

    agents["auto_acp"] = True
    agents["mcp"] = _upsert_mcp(mcp, mcp_entry)
    updated["agents"] = agents

    if not args.no_pin_lead:
        updated["agent_command"] = _build_agent_command(args.model, args.effort, args.mode)

    if args.dry_run:
        _print_line("OK", "dry-run", f"would update {settings_path}")
        _print_line("OK", "agents.auto_acp", "true")
        _print_line("OK", "agents.mcp", json.dumps(mcp_entry))
        if not args.no_pin_lead:
            _print_line("OK", "agent_command", updated["agent_command"])
        else:
            _print_line("OK", "agent_command", "unchanged (--no-pin-lead)")
    else:
        _atomic_write_json(settings_path, updated)
        _print_line("OK", "tern-settings", f"updated {settings_path}")
        if not args.no_pin_lead:
            _print_line("OK", "agent_command", updated["agent_command"])

    for check in _plugin_checks(settings_path):
        _print_line(check["status"], check["name"], check["detail"])
    return 0


# -- doctor ------------------------------------------------------------------------------


def _check_tern_cli() -> dict[str, str]:
    tern_exe = _find_tern()
    if not tern_exe:
        return {"name": "tern-cli", "status": "FAIL", "detail": "tern command not found on PATH"}
    ver_done = _run([tern_exe, "--version"])
    if not ver_done or ver_done.returncode != 0:
        msg = (ver_done.stderr or ver_done.stdout).strip() if ver_done else "no response"
        return {"name": "tern-cli", "status": "FAIL", "detail": f"tern --version failed: {msg}"}
    ver_line = next((ln.strip() for ln in ver_done.stdout.splitlines() if ln.strip()), "tern")
    insp_done = _run([tern_exe, "inspect"])
    if insp_done and insp_done.returncode == 0:
        return {"name": "tern-cli", "status": "OK", "detail": f"{ver_line}; daemon reachable"}
    return {
        "name": "tern-cli",
        "status": "WARN",
        "detail": f"{ver_line}; daemon not reachable (start Tern before spawning)",
    }


def _check_tern_settings(settings_path: Path) -> list[dict[str, str]]:
    exists, access_err = _path_exists(settings_path)
    if access_err:
        return [{"name": "tern-settings", "status": "FAIL", "detail": access_err}]
    if not exists:
        return [
            {
                "name": "tern-settings",
                "status": "FAIL",
                "detail": f"{settings_path} not found; run: tern-orch setup",
            }
        ]
    data, err = _read_json_object(settings_path)
    if err or data is None:
        return [{"name": "tern-settings", "status": "FAIL", "detail": f"{settings_path}: {err}"}]

    checks: list[dict[str, str]] = [
        {"name": "tern-settings", "status": "OK", "detail": f"valid JSON at {settings_path}"}
    ]
    agents = data.get("agents")
    if isinstance(agents, dict) and agents.get("auto_acp") is True:
        checks.append({"name": "tern-auto-acp", "status": "OK", "detail": "agents.auto_acp = true"})
    else:
        checks.append(
            {
                "name": "tern-auto-acp",
                "status": "WARN",
                "detail": "agents.auto_acp is not true; run: tern-orch setup",
            }
        )

    mcp_list = agents.get("mcp") if isinstance(agents, dict) else None
    entry = next(
        (m for m in (mcp_list or []) if isinstance(m, dict) and m.get("name") == _MCP_NAME),
        None,
    )
    if entry is None:
        checks.append(
            {
                "name": "tern-mcp",
                "status": "FAIL",
                "detail": f"{_MCP_NAME} entry missing in agents.mcp; run: tern-orch setup",
            }
        )
    elif entry.get("enabled") is False:
        checks.append(
            {
                "name": "tern-mcp",
                "status": "FAIL",
                "detail": f"{_MCP_NAME} entry is disabled in agents.mcp",
            }
        )
    else:
        cmd = str(entry.get("command") or "")
        cmd_ok = bool(cmd) and (Path(cmd).is_file() or shutil.which(cmd) is not None)
        args_list = [str(a) for a in (entry.get("args") or [])] if isinstance(entry.get("args"), list) else []
        dir_arg = None
        if "--directory" in args_list:
            idx = args_list.index("--directory")
            if idx + 1 < len(args_list):
                dir_arg = args_list[idx + 1]
        dir_ok = bool(dir_arg) and Path(dir_arg).is_dir()
        if not cmd_ok:
            checks.append(
                {"name": "tern-mcp", "status": "FAIL", "detail": f"MCP command not found: {cmd!r}"}
            )
        elif not dir_ok:
            checks.append(
                {
                    "name": "tern-mcp",
                    "status": "FAIL",
                    "detail": f"MCP --directory missing or invalid: {dir_arg!r}",
                }
            )
        else:
            checks.append(
                {"name": "tern-mcp", "status": "OK", "detail": f"enabled ({cmd} -> {dir_arg})"}
            )

    agent_cmd = str(data.get("agent_command") or "").strip()
    if not agent_cmd:
        checks.append(
            {
                "name": "tern-agent-cmd",
                "status": "WARN",
                "detail": "agent_command not set; run: tern-orch setup",
            }
        )
    elif "gemini-4-neon" in agent_cmd and "--effort high" in agent_cmd:
        checks.append(
            {
                "name": "tern-agent-cmd",
                "status": "OK",
                "detail": f"Neon-high pinned ({agent_cmd})",
            }
        )
    else:
        checks.append(
            {
                "name": "tern-agent-cmd",
                "status": "WARN",
                "detail": f"not pinned to Neon-high ({agent_cmd})",
            }
        )
    return checks


def _check_agy_settings(agy_path: Path, *, explicit: bool) -> dict[str, str]:
    exists, access_err = _path_exists(agy_path)
    if access_err:
        return {"name": "agy-settings", "status": "FAIL", "detail": access_err}
    if not exists:
        if explicit:
            return {"name": "agy-settings", "status": "WARN", "detail": f"{agy_path} not found"}
        return {
            "name": "agy-settings",
            "status": "OK",
            "detail": f"{agy_path} not present (uses default Google subscription)",
        }
    data, err = _read_json_object(agy_path)
    if err or data is None:
        return {"name": "agy-settings", "status": "FAIL", "detail": f"{agy_path}: {err}"}
    provider = data.get("modelProvider")
    if provider:
        return {
            "name": "agy-settings",
            "status": "WARN",
            "detail": f'{agy_path}: modelProvider="{provider}" forces API billing; clear it for Google subscription',
        }
    return {
        "name": "agy-settings",
        "status": "OK",
        "detail": f"{agy_path}: valid JSON, Google subscription mode",
    }


def _check_node() -> dict[str, str]:
    node_exe = shutil.which("node")
    if not node_exe:
        return {
            "name": "node",
            "status": "WARN",
            "detail": "node not on PATH (needed for Tern interactive Codex ACP adapter; Codex delegates still work)",
        }
    done = _run([node_exe, "--version"])
    if not done or done.returncode != 0:
        return {"name": "node", "status": "WARN", "detail": "failed to query node --version"}
    raw = done.stdout.strip()
    m = _NODE_VER_RE.search(raw)
    if not m:
        return {"name": "node", "status": "WARN", "detail": f"unrecognized node version: {raw}"}
    ver = tuple(int(x) for x in m.groups())
    if ver < _MIN_NODE:
        return {
            "name": "node",
            "status": "WARN",
            "detail": (
                f"{raw} < v22.15.0 (Tern interactive Codex ACP needs createZstdDecompress; "
                "Codex delegates still work)"
            ),
        }
    return {"name": "node", "status": "OK", "detail": f"{raw} (>= v22.15.0)"}


def _check_providers() -> list[dict[str, str]]:
    from . import server

    caps = server.orchestrator_capabilities()
    provs = caps.get("providers") or {}
    checks: list[dict[str, str]] = []
    any_ok = False
    for name, info in provs.items():
        if info.get("available"):
            any_ok = True
            detail = (
                f"login={info.get('login')}, "
                f"default={info.get('default_model')}/{info.get('default_effort')}"
            )
            quota = info.get("quota")
            if isinstance(quota, dict) and quota.get("summary"):
                detail += f", quota={quota['summary']}"
            checks.append({"name": f"provider:{name}", "status": "OK", "detail": detail})
        else:
            checks.append(
                {
                    "name": f"provider:{name}",
                    "status": "WARN",
                    "detail": str(info.get("problem") or "unavailable"),
                }
            )
    if not any_ok:
        checks.append(
            {
                "name": "providers",
                "status": "FAIL",
                "detail": "no agent CLI providers are available",
            }
        )
    return checks


def cmd_doctor(args: argparse.Namespace) -> int:
    settings_path = resolve_tern_settings(args.settings)
    agy_path = resolve_agy_settings(args.agy_settings)

    checks: list[dict[str, str]] = []
    checks.append(_check_tern_cli())
    checks.extend(_check_tern_settings(settings_path))
    checks.append(_check_agy_settings(agy_path, explicit=bool(args.agy_settings)))
    checks.append(_check_node())
    checks.extend(_check_providers())
    checks.extend(_plugin_checks(settings_path))

    counts = {
        "ok": sum(1 for c in checks if c["status"] == "OK"),
        "warn": sum(1 for c in checks if c["status"] == "WARN"),
        "fail": sum(1 for c in checks if c["status"] == "FAIL"),
    }
    ok = counts["fail"] == 0

    if args.json:
        sys.stdout.write(json.dumps({"ok": ok, "counts": counts, "checks": checks}, indent=2) + "\n")
    else:
        for c in checks:
            tag = f"[{c['status']}]".ljust(7)
            sys.stdout.write(_ascii(f"{tag} {c['name']:<18} {c['detail']}\n"))
        sys.stdout.write(
            f"Summary: {counts['ok']} OK, {counts['warn']} WARN, {counts['fail']} FAIL\n"
        )
    return 0 if ok else 1


# -- prune -------------------------------------------------------------------------------


def cmd_prune(args: argparse.Namespace) -> int:
    if args.max_age_days < 0:
        _print_line("FAIL", "prune", "--max-age-days must be >= 0", err=True)
        return 1
    result = jobs.prune_old_state(max_age_days=args.max_age_days, dry_run=args.dry_run)
    if args.json:
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
    else:
        verb = "Would remove" if args.dry_run else "Removed"
        _print_line(
            "OK",
            "prune",
            (
                f"{verb} {len(result['removed_jobs'])} job(s) and "
                f"{len(result['removed_panes'])} pane record(s) "
                f"(max_age_days={result['max_age_days']}, skipped_active={len(result['skipped_active'])})"
            ),
        )
        for err in result["errors"]:
            _print_line("WARN", "prune", err, err=True)
    return 1 if result["errors"] else 0


def cmd_quota(args: argparse.Namespace) -> int:
    from . import server  # loads the MCP library, about a second: only for commands that need it

    # Always exit 0: `centaur route` takes a failing probe for "quota unknown" and would then pick a
    # provider that has run out.
    report = server.quota_report()
    if args.json:
        print(json.dumps(report))
        return 0
    for name, r in report.items():
        windows = ", ".join(
            f"{label} {r[key]:g}% used"
            for key, label in (("session_used", "5h"), ("week_used", "7d"))
            if r[key] is not None
        )
        print(f"{name:<7} {windows or 'usage unknown'}{'' if r['available'] else '  OUT: ' + str(r['problem'])}")
    return 0


def cmd_agents(args: argparse.Namespace) -> int:
    board = jobs.board()
    if args.json:
        print(json.dumps(board))
        return 0
    for a in sorted(board["agents"], key=lambda a: -a["at"]):
        print(f"{a['state']:<8} {a['name']} ({a['model']}) in {a['folder']}")
    return 0


# -- wait --------------------------------------------------------------------------------

UNREADABLE_FOR = 30  # seconds of failed looks at one delegate before the lead hears about it
LOST_FOR = 10  # after the PC sleeps, a live worker looks lost until its next heartbeat


def _wait_line(state: dict[str, Any]) -> str:
    from . import server

    line = f"{state['delegate_id']} turn {state['turn']} {state['status']}"
    if state["seconds"] is not None:
        line += f" after {state['seconds']}s"
    if state["label"]:
        line += f": {state['label']}"
    if state["status"] != "completed" and (error := server.clip(state.get("error"))):
        line += f" ({error})"
    if state["turn"] != "?" and (folder := jobs.superseded(state["delegate_id"], state["turn"])):
        line += f". A newer turn has started since, so this one's result is only in {folder}"
    return line


def _awaited(text: str) -> tuple[str, int | None]:
    """ID, or ID:TURN as in the lines we hand out, so a rerun can't pick up someone else's turn."""
    delegate_id, colon, turn = text.partition(":")
    if colon and not (turn.isascii() and turn.isdigit() and int(turn) > 0):
        raise argparse.ArgumentTypeError(f"{text!r} is not DELEGATE_ID or DELEGATE_ID:TURN")
    return delegate_id, int(turn) if colon else None


def cmd_wait(args: argparse.Namespace) -> int:
    """Block until the turn each named delegate is on has ended, or the first that goes wrong.

    Made to run as a background command: its exit is what wakes the lead's chat, so it says only
    what the lead needs in order to act. 0: all completed. 1: one did not. 2: no such delegate.
    124: out of time, when a limit was asked for.
    """
    from . import server  # now, not hours later when the files may have changed

    # The turn being waited for; a later follow-up is someone else's.
    turns = {i: turn for i, turn in args.delegate_ids if turn is not None}
    ids = list(dict.fromkeys(i for i, _ in args.delegate_ids))
    ended: dict[str, dict[str, Any]] = {}  # kept, so nothing that happens to it afterwards matters
    unreadable: dict[str, float] = {}
    lost: dict[str, float] = {}
    began = time.monotonic()
    while True:
        for i in ids:
            if i in ended:
                continue
            try:
                if i not in turns:
                    turns[i] = jobs.latest_turn(i)
                state = jobs.turn_outcome(i, turns[i])
            except (DelegateError, OSError, ValueError, IndexError) as exc:
                if i not in turns and i not in unreadable and isinstance(exc, DelegateError):
                    sys.stderr.write(_ascii(f"can't wait: {exc}\n"))
                    return 2
                now = time.monotonic()
                if now - unreadable.setdefault(i, now) >= UNREADABLE_FOR:
                    ended[i] = {"delegate_id": i, "turn": turns.get(i, "?"), "status": "unknown",
                                "seconds": None, "label": "its records can't be read",
                                "error": str(exc)}
                continue
            unreadable.pop(i, None)
            if state["status"] != "lost":
                lost.pop(i, None)
            elif time.monotonic() - lost.setdefault(i, time.monotonic()) < LOST_FOR:
                continue
            if state["status"] not in jobs.ACTIVE:
                ended[i] = state
        running = [i for i in ids if i not in ended]
        bad = any(s["status"] != "completed" for s in ended.values())
        if bad or not running or (args.any and ended):
            code = 1 if bad else 0
            break
        if args.timeout_s is not None and time.monotonic() - began >= args.timeout_s:
            code = 124
            break
        time.sleep(1)
    lines = [_wait_line(ended[i]) for i in ids if i in ended]
    if ended:
        lines.append("Read each one with delegate_status before acting on it.")
    if running:
        lines.append(f"Still running: {', '.join(running)}.")
        if again := server.wait_command(*(f"{i}:{turns[i]}" if i in turns else i for i in running)):
            lines.append(f"To be woken for the rest, run this in the background: {again}")
    sys.stdout.write(_ascii("\n".join(lines) + "\n"))
    return code


# -- entrypoint --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tern-orch",
        description="Bootstrap and verify the pure-Tern orchestrator lane.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="Idempotently configure Tern settings.json")
    p_setup.add_argument("--dry-run", action="store_true", help="Print changes without writing")
    p_setup.add_argument("--settings", help="Path to Tern settings.json")
    p_setup.add_argument("--model", default="gemini-4-neon", help="Lead agy model")
    p_setup.add_argument("--effort", default="high", help="Lead agy effort")
    p_setup.add_argument("--mode", default="auto", help="Lead agy mode (empty to omit)")
    p_setup.add_argument(
        "--no-pin-lead", action="store_true", help="Leave agent_command untouched"
    )
    p_setup.set_defaults(func=cmd_setup)

    p_doc = sub.add_parser("doctor", help="Read-only diagnostic check (uses zero quota)")
    p_doc.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_doc.add_argument("--settings", help="Path to Tern settings.json")
    p_doc.add_argument("--agy-settings", help="Path to agy settings.json")
    p_doc.set_defaults(func=cmd_doctor)

    p_quota = sub.add_parser("quota", help="How much of each provider's quota is used (uses none)")
    p_quota.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_quota.set_defaults(func=cmd_quota)

    p_agents = sub.add_parser("agents", help="Delegates at work or finished in the last 12 hours, and their notes")
    p_agents.add_argument("--json", action="store_true", help="Emit machine-readable JSON (for `centaur status`)")
    p_agents.set_defaults(func=cmd_agents)

    p_wait = sub.add_parser(
        "wait", help="End when delegates have finished, or one goes wrong (run it in the background)"
    )
    p_wait.add_argument("delegate_ids", nargs="+", metavar="DELEGATE_ID[:TURN]", type=_awaited)
    p_wait.add_argument("--any", action="store_true", help="End as soon as one has finished")
    p_wait.add_argument("--timeout-s", type=float, help="Give up after this long (default: never)")
    p_wait.set_defaults(func=cmd_wait)

    p_prune = sub.add_parser("prune", help="Remove old inactive job records under .state/")
    p_prune.add_argument(
        "--max-age-days",
        type=int,
        default=14,
        help="Delete inactive jobs older than this many days (default: 14)",
    )
    p_prune.add_argument("--dry-run", action="store_true", help="Report what would be removed")
    p_prune.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_prune.set_defaults(func=cmd_prune)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
