"""Live provider quota for routing, read from the probe a profile names in machine.json.

The probe prints one JSON object keyed by the provider names in core/routes.toml:
    {"claude": {"available": true, "session_used": 48.0, "week_used": 4.0, "problem": null}, ...}
`session_used` / `week_used` are percentages of the short and weekly windows, or null when unknown.
A missing, slow or broken probe never blocks routing: callers get None and route without quota.
"""

from __future__ import annotations

import hashlib
import json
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


def _clean(data: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(data, dict):
        return None
    out: dict[str, dict[str, Any]] = {}
    for provider, reading in data.items():
        if not isinstance(reading, dict):
            continue
        used = {}
        for key in ("session_used", "week_used"):
            value = reading.get(key)
            used[key] = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        out[str(provider)] = {
            "available": reading.get("available") is not False,
            "problem": str(reading["problem"]) if reading.get("problem") else None,
            **used,
        }
    return out or None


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
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        done = subprocess.run(
            command, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS,
        )
        data = _clean(json.loads(done.stdout)) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if data is not None:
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
