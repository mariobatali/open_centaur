"""`centaur updates`: which agent apps are behind, and updating the ones that can be updated safely.

An app that updates itself (Tern, T3 Code, an OMP that Tern installed) is only reported: it installs
when the owner restarts it. A phone can't be reached from here, so it gets the download's address.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

BUILDS = "https://build.stencil.so"
NPM = "https://registry.npmjs.org/{}/latest"
T3 = "https://api.github.com/repos/pingdotgg/t3code/releases/latest"


@dataclass
class App:
    id: str
    name: str
    have: str = ""
    latest: str = ""
    behind: bool | None = None  # None: can't tell
    note: str = ""
    link: str = ""  # opened on the phone, it downloads the update
    can_update: bool = False


@dataclass(frozen=True)
class Tool:
    """A command line agent that has its own `update` command."""

    id: str
    name: str
    package: str = ""  # on npm, only asked for the newest version
    in_place: bool = True  # its running programs are overwritten, so it has to be idle


TOOLS = (
    Tool("claude", "Claude Code", "@anthropic-ai/claude-code", in_place=False),  # keeps each version in its own file
    Tool("codex", "Codex", "@openai/codex"),
    Tool("agy", "Antigravity"),
)


def fetch(url: str) -> dict:
    # Tern's page refuses Python's own name.
    request = urllib.request.Request(url, headers={"User-Agent": "update-check/1.0"})  # noqa: S310 - fixed https addresses
    with urllib.request.urlopen(request, timeout=15) as reply:  # noqa: S310
        return json.load(reply)


def run(argv: list[str], timeout: float = 30) -> str:
    """What the program printed. Raises OSError if it is missing, fails or takes too long.

    Into files, not pipes: an updater can leave a background program that would hold a pipe open.
    """
    if not (exe := shutil.which(argv[0])):
        raise FileNotFoundError(f"{argv[0]} is not installed")
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        with subprocess.Popen([exe, *argv[1:]], stdin=subprocess.DEVNULL, stdout=out, stderr=err) as program:
            try:
                code = program.wait(timeout)
            except subprocess.TimeoutExpired:
                program.kill()
                raise TimeoutError(f"{argv[0]} took over {timeout:g} s") from None
        texts = []
        for file in (out, err):
            file.seek(0)
            texts.append(file.read().decode("utf-8", errors="replace"))
    if code:
        said = (texts[1].strip() or texts[0].strip()).splitlines()
        raise OSError(f"{argv[0]} failed: {said[-1][:200] if said else code}")
    return texts[0]


def version(text: str) -> str:
    found = re.search(r"\d+(?:\.\d+)+", text)
    return found.group() if found else ""


def older(have: str, latest: str) -> bool | None:
    if not (have and latest):
        return None
    mine, newest = ([int(n) for n in v.split(".")] for v in (have, latest))
    return mine < newest


def daemon_log() -> Path:
    home = Path.home()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local") / "Tern/Logs/tern-daemon.log"
    if sys.platform == "darwin":
        return home / "Library/Logs/Tern/tern-daemon.log"
    return Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "tern/logs/tern-daemon.log"


def phone_level(log: str) -> int | None:
    """How the device that last connected compares with this Tern: below 0 is older. None: none did.

    Tern doesn't say which version a device runs, only when its protocol level differs from the
    session daemon's. On Windows an update leaves the old daemon running, so the phone is compared
    with the last window or command here, which are the installed build.
    """
    differs: dict[str, int] = {}
    last, here = None, 0
    for line in log.splitlines():
        if found := re.search(r"protocol level differs id=(\d+) version=(\d+) daemon=(\d+)", line):
            differs[found[1]] = int(found[2]) - int(found[3])
        elif found := re.search(r"client attached id=(\d+) kind=(\w+)", line):
            if found[2] == "Remote":
                last = differs.get(found[1], 0)
            elif found[2] != "Tray":  # it runs on from before an update
                here = differs.get(found[1], 0)
        elif "daemon started" in line:
            differs.clear()  # ids start again
            here = 0
    return None if last is None else last - here


def _tail(path: Path, size: int = 4_000_000) -> str:
    try:
        with path.open("rb") as file:
            file.seek(max(0, path.stat().st_size - size))
            return file.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def tern() -> list[App]:
    pc = App("tern", "Tern on this computer", version(run(["tern", "--version"])))
    phone = App("phone", "Tern on your phone")
    try:
        build = next(b for b in fetch(f"{BUILDS}/api/products")["products"] if b["id"] == "tern")["latest"]
        pc.latest = phone.latest = build["version"]
        phone.link = f"{BUILDS}/d/tern/{build['id']}/Tern-{build['version']}-android-arm64.apk"
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        pc.note = phone.note = "couldn't reach Tern's download page"
    pc.behind = older(pc.have, pc.latest)
    if pc.behind:
        pc.note = "Restart to update, in Tern's sidebar, when no agent is working"
    level = phone_level(_tail(daemon_log()))
    if level is None:
        return [pc]
    if phone.link:
        phone.behind = True if level < 0 else pc.behind if level == 0 else None
        phone.note = (
            "older than this computer's" if level < 0 else "as new as this computer's" if level == 0 else "newer than this computer's"
        )
    return [pc, phone]


def omp() -> list[App]:
    app = App("omp", "OMP", version(run(["omp", "--version"])))
    if "tern" in (part.lower() for part in Path(shutil.which("omp") or "").parts):
        app.behind, app.note = False, "Tern keeps it up to date"
    else:
        app.note = "run `omp update`"
    return [app]


def t3() -> list[App]:
    if os.name != "nt":
        return []
    import winreg

    app = App("t3", "T3 Code")
    where = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, where) as root:
        for index in range(winreg.QueryInfoKey(root)[0]):
            with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                try:
                    if str(winreg.QueryValueEx(key, "DisplayName")[0]).startswith("T3 Code"):
                        app.have = str(winreg.QueryValueEx(key, "DisplayVersion")[0])
                except OSError:
                    continue
    if not app.have:
        return []
    app.latest = version(fetch(T3)["tag_name"])
    app.behind = older(app.have, app.latest)
    app.note = "it installs its update when you quit and reopen it" if app.behind else ""
    return [app]


def tool(spec: Tool) -> list[App]:
    app = App(spec.id, spec.name, version(run([spec.id, "--version"])), can_update=True)
    if spec.package:
        app.latest = version(fetch(NPM.format(spec.package))["version"])
        app.behind = older(app.have, app.latest)
    else:
        app.note = "its newest version isn't published, so updating is the way to check"
    return [app]


def look() -> list[App]:
    """Every app found here. One that isn't installed is left out, and one that can't be read says so."""
    probes: list[tuple[str, str, Callable[[], list[App]]]] = [("tern", "Tern on this computer", tern)]
    probes += [(t.id, t.name, lambda t=t: tool(t)) for t in TOOLS]
    probes += [("omp", "OMP", omp), ("t3", "T3 Code", t3)]

    def one(probe: tuple[str, str, Callable[[], list[App]]]) -> list[App]:
        try:
            return probe[2]()
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as e:
            return [App(probe[0], probe[1], note=f"couldn't check: {e}"[:200])]

    with ThreadPoolExecutor(len(probes)) as pool:
        return [app for found in pool.map(one, probes) for app in found]


def running() -> set[str]:
    """Names of the programs running now, without `.exe`."""
    if os.name == "nt":
        rows = csv.reader(run(["tasklist", "/FO", "CSV", "/NH"]).splitlines())
        return {row[0].lower().removesuffix(".exe") for row in rows if row}
    return {Path(line.strip()).name for line in run(["ps", "-A", "-o", "comm="]).splitlines()}


def apply(wanted: list[str]) -> list[str]:
    """Update these tools, or with none named every one that isn't known to be current. One line each."""
    if unknown := set(wanted) - {t.id for t in TOOLS}:
        raise ValueError(f"can't update {', '.join(sorted(unknown))} from here, only {', '.join(t.id for t in TOOLS)}")
    found = {app.id: app for app in look()}
    busy, lines = running(), []
    for spec in TOOLS:
        app = found.get(spec.id)
        if not app or (wanted and spec.id not in wanted) or (not wanted and app.behind is False):
            continue
        if spec.in_place and spec.id in busy:
            lines.append(f"{spec.name}: in use, so left at {app.have}")
            continue
        try:
            run([spec.id, "update"], timeout=600)
            now = version(run([spec.id, "--version"]))
        except OSError as e:
            lines.append(f"{spec.name}: not updated ({e})")
            continue
        lines.append(f"{spec.name}: {app.have} to {now}" if now != app.have else f"{spec.name}: no change, still {now}")
    return lines or ["nothing to update"]


def as_json(apps: list[App]) -> str:
    return json.dumps([asdict(app) for app in apps])


def as_text(apps: list[App]) -> str:
    out = []
    for app in apps:
        state = {True: "behind", False: "current", None: "?"}[app.behind]
        versions = f"{app.have} -> {app.latest}" if app.behind and app.have else app.have or app.latest
        out.append("  ".join(filter(None, (f"{state:<7}", f"{app.name:<22}", versions, app.note))))
        if app.link and app.behind:
            out.append(f"{'':<9}on the phone, open {app.link}")
        elif app.behind and app.can_update:
            out.append(f"{'':<9}centaur updates --apply {app.id}")
    return "\n".join(out)
