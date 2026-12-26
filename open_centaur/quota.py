"""Live provider quota for routing, read from the probe a profile names in machine.json.

The probe prints one JSON object keyed by the provider names in core/routes.toml:
    {"claude": {"available": true, "session_used": 48.0, "week_used": 4.0, "problem": null}, ...}
`session_used` / `week_used` are percentages of the short and weekly windows, or null when unknown.
An optional `reason` says why a provider is out: "ok", "exhausted", "no_login" or "probe_failed".
A missing, slow or broken probe never blocks routing: callers get None and route without quota.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

CACHE_SECONDS = 120
TIMEOUT_SECONDS = 45


def _cache_path(command: list[str]) -> Path:
    digest = hashlib.sha256("\0".join(command).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"centaur-quota-{digest}.json"


def _percent(value: Any) -> float | None:
    """A usable percentage, or None. A probe that says 110% or infinity is broken, not exhausted."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and 0 <= number <= 100 else None


def run_probe(command: list[str], cwd: Path, timeout: float) -> str | None:
    """The probe's stdout, or None if it fails. The timeout covers everything the probe started.

    Output goes to a file, not a pipe: a grandchild that inherits a pipe can hold it open long
    after the probe itself is gone. A program may be given by its path from `cwd`.
    """
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    program = cwd / command[0]
    with tempfile.TemporaryFile() as out:
        probe = subprocess.Popen(
            [str(program) if program.is_file() else command[0], *command[1:]], cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL, **group
        )
        try:
            code = probe.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(probe.pid), "/T", "/F"], capture_output=True)
            else:
                os.killpg(probe.pid, signal.SIGKILL)
            probe.kill()
            probe.wait()
            return None
        out.seek(0)
        return out.read().decode("utf-8", errors="replace") if code == 0 else None


def _clean(data: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(data, dict):
        return None
    out: dict[str, dict[str, Any]] = {}
    for provider, reading in data.items():
        if not isinstance(reading, dict):
            continue
        used = {key: _percent(reading.get(key)) for key in ("session_used", "week_used")}
        out[str(provider)] = {
            "available": reading.get("available") is not False,
            "problem": str(reading["problem"]) if reading.get("problem") else None,
            **used,
        }
        if isinstance(reading.get("reason"), str):
            out[str(provider)]["reason"] = reading["reason"]
    return out or None


def _worth_keeping(data: dict[str, dict[str, Any]]) -> bool:
    """Whether a reading describes the account, not the shell that asked.

    A sandboxed shell sees no logins. Cached, that would shut every provider out for the next caller too.
    """
    readings = data.values()
    if any("reason" in r for r in readings):
        return all(
            r.get("reason") == "exhausted" or (r["available"] and r.get("reason") not in ("no_login", "probe_failed"))
            for r in readings
        )
    # A probe that gives no reasons: some sign that it reached at least one account.
    return any(r["available"] or r["session_used"] is not None or r["week_used"] is not None for r in readings)


def read_quota(command: list[str] | None, cwd: Path, *, now: float | None = None) -> dict[str, dict[str, Any]] | None:
    """Run the probe (or reuse a reading under two minutes old). None means quota is unknown."""
    if not command:
        return None
    at = time.time() if now is None else now
    cache = _cache_path(command)
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if 0 <= at - float(saved["at"]) < CACHE_SECONDS:
            return _clean(saved["data"])
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass
    try:
        printed = run_probe(command, cwd, TIMEOUT_SECONDS)
        data = _clean(json.loads(printed)) if printed is not None else None
    except (OSError, ValueError, RecursionError):
        return None
    if data is not None and _worth_keeping(data):
        try:
            cache.write_text(json.dumps({"at": at, "data": data}), encoding="utf-8")
        except OSError:
            pass
    return data


def over_limit(reading: dict[str, Any], limits: dict[str, float]) -> str | None:
    """Why this provider should be skipped under these limits, or None when it has room."""
    if not reading["available"]:
        return reading["problem"] or "unavailable"
    for key, label in (("session", "5h"), ("week", "7d")):
        used, limit = reading.get(f"{key}_used"), limits.get(f"{key}_max")
        if used is not None and limit is not None and used >= limit:
            return f"{label} {used:g}% used (limit {limit:g}%)"
    return None


def describe(quota: dict[str, dict[str, Any]]) -> str:
    """One line: `claude 5h 48% 7d 4% | codex 5h 0% 7d 62%`."""
    def pct(value: float | None) -> str:
        return "?" if value is None else f"{value:g}%"

    return " | ".join(
        f"{name} 5h {pct(r['session_used'])} 7d {pct(r['week_used'])}" if r["available"]
        else f"{name} out ({r['problem'] or 'unavailable'})"
        for name, r in quota.items()
    )
