"""The owner's playtest notes as a checked list: every note ends as done, the owner's call, or left.

`new` starts the Markdown file, `check` proves what it claims. The checks belong to the lead: a
script looks at git, the files and the tests, so "done" never rests on an agent's word.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import date
from fnmatch import fnmatchcase
from pathlib import Path

from centaur_style.fsutil import atomic_write_text
from centaur_style.report import status

STATUSES = ("done", "your call", "in progress", "not started", "skipped")
HEADER = "| # | Note (owner's words, trimmed) | Status | Commit | See or hear |"
TEST_TIMEOUT_S = 60 * 60
_HASH = re.compile(r"\b[0-9a-f]{7,40}\b")
_FIELD = re.compile(r"^- (Base|Test|Keep out):[ \t]*(.*)$", re.MULTILINE)
_LIST_LINE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+\S", re.MULTILINE)


@dataclass
class Item:
    number: str
    note: str
    state: str
    detail: str
    commits: list[str]
    look: str
    problems: list[str] = field(default_factory=list)


def _git(repo: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout.strip()


def repo_root(folder: Path) -> Path:
    code, top = _git(folder, "rev-parse", "--show-toplevel")
    if code:
        raise ValueError(f"{folder} is not in a git repo")
    return Path(top)


def _plain(cell: str) -> str:
    return cell.replace("**", "").replace("`", "").strip()


def new(path: Path, repo: Path, notes: str, *, title: str, test: str = "", keep_out: list[str] | None = None) -> None:
    """Write the notes word for word, with an empty table above them for the lead to fill."""
    if path.exists():
        raise ValueError(f"{path} already exists")
    if not notes.strip():
        raise ValueError("the notes are empty")
    code, base = _git(repo, "rev-parse", "--short=10", "HEAD")
    if code:
        raise ValueError(f"{repo} has no commit to start from")
    quoted = "\n".join(f"> {line}".rstrip() for line in notes.strip().splitlines())
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, f"""# {title} ({date.today():%d %b %Y})

- Base: {base}
- Test: {test}
- Keep out: {', '.join(keep_out or [])}

## Status of every note

{HEADER}
|---|---|---|---|---|

## The notes, word for word

{quoted}
""")


def parse(text: str) -> tuple[dict[str, str], list[Item]]:
    fields = {key: value.strip().strip("`") for key, value in _FIELD.findall(text)}
    items = []
    for line in text.splitlines():
        # Split on bars that aren't escaped, so a note may contain \\|.
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
        if len(cells) != 5 or not re.fullmatch(r"\d+[a-z]?", _plain(cells[0])):
            continue
        said = _plain(cells[2])
        state = next((s for s in STATUSES if re.match(rf"{s}\b", said, re.IGNORECASE)), "")
        detail = said[len(state):].lstrip(" :.,-") if state else said
        items.append(Item(_plain(cells[0]), _plain(cells[1]), state, detail, _HASH.findall(cells[3]), _plain(cells[4])))
    return fields, items


def _check_done(item: Item, repo: Path, base: str, base_time: float) -> None:
    if not item.commits:
        item.problems.append("no commit")
    for commit in item.commits:
        if _git(repo, "cat-file", "-e", f"{commit}^{{commit}}")[0]:
            item.problems.append(f"commit {commit} doesn't exist")
        elif _git(repo, "merge-base", "--is-ancestor", commit, "HEAD")[0]:
            item.problems.append(f"commit {commit} isn't on this branch")
        elif not _git(repo, "merge-base", "--is-ancestor", commit, base)[0]:
            item.problems.append(f"commit {commit} is older than this round")
    if re.match(r"none\b", item.look, re.IGNORECASE):
        if not item.look[4:].strip(" :.,-"):
            item.problems.append("say why there is nothing to see or hear")
        return
    if not item.look:
        item.problems.append("no clip, screenshot or sound to check")
    for name in filter(None, (part.strip() for part in item.look.split(","))):
        file = repo / name.replace("\\", "/")
        if not file.is_file() or not file.stat().st_size:
            item.problems.append(f"{name} is missing or empty")
        elif file.stat().st_mtime < base_time:
            item.problems.append(f"{name} is older than this round")


def _changed(repo: Path, base: str) -> tuple[set[str], bool]:
    """Every path touched since `base`, committed or not, and whether some of it is uncommitted."""
    committed = _git(repo, "-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", base, "HEAD")[1]
    loose = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "-z", "--no-renames", "-uall"],
                           capture_output=True, encoding="utf-8", errors="replace").stdout
    uncommitted = {entry[3:] for entry in loose.split("\0") if entry}
    return set(committed.splitlines()) | uncommitted, bool(uncommitted)


def _is_kept_out(path: str, pattern: str) -> bool:
    pattern = pattern.replace("\\", "/").removeprefix("./").rstrip("/")
    return fnmatchcase(path, pattern) or path.startswith(pattern + "/") or fnmatchcase(path, pattern + "/*")


def _run_test(command: str, repo: Path) -> tuple[int, str, float]:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    argv = [shell, "-NoProfile", "-Command", command] if shell else ["sh", "-c", command]
    started = time.monotonic()
    try:
        done = subprocess.run(argv, cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=TEST_TIMEOUT_S)
        code, output = done.returncode, done.stdout
    except subprocess.TimeoutExpired:
        code, output = 1, f"still running after {TEST_TIMEOUT_S // 60} minutes"
    return code, output, time.monotonic() - started


def check(path: Path, repo: Path, *, run_test: bool = True) -> int:
    """Print one line per note, then the round's own checks. 1 when a claim doesn't hold."""
    text = path.read_text(encoding="utf-8-sig")
    fields, items = parse(text)
    base = fields.get("Base", "")
    if not items:
        raise ValueError(f"{path} has no notes in its table; each row starts with a number")
    code, base_time = _git(repo, "show", "-s", "--format=%ct", f"{base}^{{commit}}") if base else (1, "")
    if code:
        raise ValueError(f"Base must be the commit the round started from, not {base!r}")

    seen: set[str] = set()
    for item in items:
        if item.number in seen:
            item.problems.append("this number is used twice")
        seen.add(item.number)
        if not item.state:
            item.problems.append(f"status must start with one of: {', '.join(STATUSES)}")
        elif item.state == "done":
            _check_done(item, repo, base, float(base_time))
        elif item.state in ("your call", "skipped") and not item.detail:
            item.problems.append("say what the choice is" if item.state == "your call" else "say why")
        if item.problems:
            status("FAIL", f"{item.number}. {item.note}: {'; '.join(item.problems)}")
        elif item.state == "done":
            status("done", f"{item.number}. {item.note} -> {item.look}")
        else:
            status(item.state, f"{item.number}. {item.note}{': ' + item.detail if item.detail else ''}")

    print()
    failed = any(item.problems for item in items)
    listed = len(_LIST_LINE.findall(text.partition("## The notes, word for word")[2].replace("\n> ", "\n")))
    if listed > len(items):
        status("LOOK", f"the notes have {listed} list lines but only {len(items)} are in the table; check none was dropped")
    changed, loose = _changed(repo, base)
    patterns = [p.strip(" `") for p in fields.get("Keep out", "").split(",") if p.strip(" `")]
    touched = sorted(p for p in changed if any(_is_kept_out(p, pattern) for pattern in patterns))
    if touched:
        failed = True
        more = f" and {len(touched) - 5} more" if len(touched) > 5 else ""
        status("FAIL", f"off-limits files changed: {', '.join(touched[:5])}{more}")
    elif patterns:
        status("ok", "no off-limits files changed")
    if loose:
        status("LOOK", "some changes aren't committed yet")
    command = fields.get("Test", "")
    if not command:
        status("LOOK", "no test command set, so nothing was tested")
    elif not run_test:
        status("LOOK", f"tests not run: {command}")
    else:
        code, output, seconds = _run_test(command, repo)
        failed = failed or code != 0
        status("ok" if code == 0 else "FAIL", f"{command} ({seconds:.0f}s)")
        if code:
            print("\n".join(output.strip().splitlines()[-15:]))

    counts = [f"{sum(i.state == s and not i.problems for i in items)} {s}" for s in STATUSES]
    counts = [c for c in counts if not c.startswith("0 ")]
    bad = sum(bool(i.problems) for i in items)
    print(f"\n{len(items)} notes: {', '.join([*counts, *([f'{bad} not proven'] if bad else [])])}")
    return int(failed)
