"""What earlier work already learned about a delegate's task: the wiki's notes on it, and what agents in T3
and OMP just noted on the same repo. `centaur brief --delegate` finds them; this only asks.

Nice to have, never a reason not to start: without `centaur`, or when it is slow or fails, there is nothing.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

TIMEOUT_S = 8
MAX_CHARS = 6000


def lines(prompt: str, cwd: Path) -> str:
    exe = shutil.which("centaur")
    try:
        return _ask(exe, prompt, cwd) if exe else ""
    except OSError:  # no room for a temporary file, say
        return ""


def _ask(exe: str, prompt: str, cwd: Path) -> str:
    # Files, not pipes: a helper that outlives `centaur` would hold a pipe open and the spawn with it.
    with tempfile.TemporaryFile() as ask, tempfile.TemporaryFile() as answer:
        ask.write(prompt.encode("utf-8", "replace"))
        ask.seek(0)
        run = subprocess.Popen(
            [exe, "brief", "--delegate", "--skip", "Tern", "-"],
            cwd=cwd, stdin=ask, stdout=answer, stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
        )
        try:
            code = run.wait(TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _end(run)
            return ""
        answer.seek(0)
        found = answer.read().decode("utf-8", "replace")
    # It ends up on a command line for agy, and a stray control character there would stop the delegate.
    found = "\n".join("".join(c if c.isprintable() else " " for c in line).rstrip() for line in found.splitlines()).strip()
    return found if code == 0 and len(found) <= MAX_CHARS else ""


def _end(run: subprocess.Popen[bytes]) -> None:
    """Stop it and everything it started."""
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        if os.name == "nt":
            tree = ["taskkill", "/PID", str(run.pid), "/T", "/F"]
            subprocess.run(tree, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        else:
            os.killpg(run.pid, signal.SIGKILL)
    run.kill()
    run.wait()
