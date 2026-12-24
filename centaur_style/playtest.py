"""The owner's playtest notes as a checked list: every note ends as done, the owner's call, or left.

`new` starts the Markdown file, `check` tests what it claims against git, the files and the tests.
It can't see whether a clip shows the right thing or a commit does what the note asked.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path

from centaur_style.fsutil import atomic_write_text
from centaur_style.report import status

STATUSES = ("done", "your call", "in progress", "not started", "skipped")
COLUMNS = ["#", "Lines", "Note (owner's words, trimmed)", "Status", "Commit", "See or hear"]
TABLE, NOTES = "## Status of every note", "## The notes, word for word"
EVIDENCE = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov", ".mkv",
            ".wav", ".ogg", ".mp3", ".flac", ".m4a", ".pdf", ".html"}
TEST_TIMEOUT_S = 60 * 60
_HASH = re.compile(r"\b[0-9a-f]{7,40}\b")
_NONE = re.compile(r"none\s*:\s*(\S.*)", re.IGNORECASE)
_FIELD = re.compile(r"^- (Base|Started|Test|Keep out|Not notes|Lines|Already uncommitted):[ \t]*(.*)$", re.MULTILINE)
_REVERTS = re.compile(r"This reverts commit ([0-9a-f]{40})")


@dataclass
class Item:
    number: str
    lines: str
    note: str
    state: str
    detail: str
    commits: list[str]
    look: str
    problems: list[str] = field(default_factory=list)
    doubts: list[str] = field(default_factory=list)


@dataclass
class Round:
    repo: Path
    base: str
    started: float
    dirty: dict[str, bool]  # files and folders already uncommitted when it started: still there then?
    list_file: str  # as git names it
    changed: set[str]  # files whose committed content differs from the base
    reverted: set[str]


def _git(repo: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args],
                          capture_output=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout.strip()


def repo_root(folder: Path) -> Path:
    code, top = _git(folder, "rev-parse", "--show-toplevel")
    if code:
        raise ValueError(f"{folder} is not in a git repo")
    return Path(top)


def _plain(cell: str) -> str:
    return cell.replace("**", "").replace("`", "").replace("\\|", "|").strip()


def _status(repo: Path, *args: str) -> list[tuple[str, str]]:
    """(state, path) of everything uncommitted. Not through _git: it would strip the first state."""
    out = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "-z", "--no-renames", *args],
                         capture_output=True, encoding="utf-8", errors="replace").stdout
    return [(entry[:2], entry[3:]) for entry in out.split("\0") if entry]


def _some(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def new(path: Path, repo: Path, notes: str, *, title: str, test: str = "", keep_out: list[str] | None = None) -> None:
    """Write the notes word for word with numbered lines, and an empty table for the lead to fill."""
    if path.exists():
        raise ValueError(f"{path} already exists")
    if not notes.strip():
        raise ValueError("the notes are empty")
    code, base = _git(repo, "rev-parse", "--short=10", "HEAD")
    if code:
        raise ValueError(f"{repo} has no commit to start from")
    quoted, number = [], 0
    for line in notes.strip("\r\n").splitlines():
        number += bool(line.strip())
        quoted.append(f"> [{number}] {line.rstrip()}" if line.strip() else ">")
    loose = _status(repo, "-uall")
    if len(loose) > 50:  # e.g. a build folder that isn't ignored: name the folder, not each file
        loose = _status(repo)
    dirty = [f"`{name}`" + ("" if (repo / name).exists() else " (deleted)") for _, name in loose]
    now = datetime.now().astimezone()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, "\n".join([
        f"# {title} ({now:%d %b %Y})",
        "",
        f"- Base: {base}",
        f"- Started: {now.isoformat(timespec='seconds')}",
        f"- Test: {test}",
        f"- Keep out: {', '.join(keep_out or [])}",
        f"- Already uncommitted: {', '.join(dirty)}",
        f"- Lines: {number}",
        "- Not notes: ",
        "",
        TABLE,
        "",
        f"| {' | '.join(COLUMNS)} |",
        "|---" * len(COLUMNS) + "|",
        "",
        NOTES,
        "",
        *quoted,
        "",
    ]))


def _section(text: str, heading: str) -> list[str]:
    lines = text.splitlines()
    if lines.count(heading) != 1:
        raise ValueError(f"the list needs its '{heading}' heading exactly once")
    start = lines.index(heading) + 1
    return lines[start:next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))]


def _rows(lines: list[str]) -> tuple[list[Item], list[str]]:
    """The table's items, and the rows that can't be read. Those are never skipped quietly."""
    items, unreadable = [], []
    for line in lines:
        parts = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())]  # a note may contain \|
        if len(parts) == 1:
            continue
        first, *cells, last = parts
        if cells == COLUMNS or (cells and all(re.fullmatch(r":?-+:?", c) for c in cells)):
            continue
        if first or last or len(cells) != len(COLUMNS) or not re.fullmatch(r"\d+[a-z]?", _plain(cells[0])):
            unreadable.append(line.strip())
            continue
        number, covers, note, said, commits, look = (_plain(c) for c in cells)
        state = next((s for s in STATUSES if re.match(rf"{s}\b", said, re.IGNORECASE)), "")
        detail = said[len(state):].lstrip(" :.,-") if state else said
        items.append(Item(number, covers, note, state, detail, _HASH.findall(commits), look))
    return items, unreadable


def started(text: str) -> float:
    """When the round began. ValueError when this isn't one of our lists."""
    _section(text, TABLE)
    return datetime.fromisoformat(dict(_FIELD.findall(text)).get("Started", "").strip()).timestamp()


def tally(text: str) -> dict[str, int]:
    """How many notes the list says are where. Only what it says: `check` tests whether that holds."""
    items, unreadable = _rows(_section(text, TABLE))
    said = [item.state or "without a status" for item in items] + ["unreadable"] * len(unreadable)
    return {state: said.count(state) for state in (*STATUSES, "without a status", "unreadable") if state in said}


def _line_numbers(text: str) -> set[int]:
    """'2', '2-4' and '2, 5' as numbers."""
    found: set[int] = set()
    for part in filter(None, (p.strip() for p in text.replace("\u2013", "-").split(","))):
        match = re.fullmatch(r"(\d{1,4})(?:\s*-\s*(\d{1,4}))?", part)
        if not match:
            raise ValueError(f"can't read the line numbers {text!r}")
        found.update(range(int(match[1]), int(match[2] or match[1]) + 1))
    return found


def _reverted(repo: Path, base: str) -> set[str]:
    """Commits undone by `git revert` since the base. Newest first, so undoing a revert counts too."""
    undone: set[str] = set()
    for entry in _git(repo, "log", "--topo-order", "--format=%H%x1f%B%x1e", f"{base}..HEAD")[1].split("\x1e"):
        commit, _, message = entry.strip().partition("\x1f")
        if commit not in undone:
            undone.update(_REVERTS.findall(message))
    return undone


def _edits(repo: Path, old: str, new: str, files: set[str]) -> set[tuple[str, str, str]]:
    """The changed lines between two commits as (file, + or -, text). Lines that only moved don't count."""
    found, name = set(), ""
    for line in _git(repo, "diff", "-U0", "--no-renames", "--no-prefix", old, new, "--", *sorted(files))[1].splitlines():
        if line.startswith("diff --git "):
            name = line
        elif re.match(r"[+-](?!\+\+ |-- )\s*\S", line):
            found.add((name, line[0], line[1:]))
    return {(file, sign, text) for file, sign, text in found if (file, "-" if sign == "+" else "+", text) not in found}


def _check_commits(item: Item, rnd: Round) -> None:
    if not item.commits:
        item.problems.append("no commit")
    real = standing = intact = False
    for name in item.commits:
        code, commit = _git(rnd.repo, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        if code:
            item.problems.append(f"commit {name} doesn't exist")
        elif _git(rnd.repo, "merge-base", "--is-ancestor", commit, "HEAD")[0]:
            item.problems.append(f"commit {name} isn't on this branch")
        elif not _git(rnd.repo, "merge-base", "--is-ancestor", commit, rnd.base)[0]:
            item.problems.append(f"commit {name} is older than this round")
        else:
            files = set(_git(rnd.repo, "diff", "--name-only", "--no-renames", f"{commit}^", commit)[1].splitlines())
            files.discard(rnd.list_file)
            if not files:
                item.problems.append(f"commit {name} changes nothing but this list")
                continue
            real = True
            if commit not in rnd.reverted and files & rnd.changed:
                standing = True
                lines = _edits(rnd.repo, f"{commit}^", commit, files)
                intact = intact or not lines or bool(lines & _edits(rnd.repo, rnd.base, "HEAD", files))
    if real and not standing:
        item.problems.append("its changes were undone later")
    elif real and not intact:
        item.doubts.append("later commits replaced every line it changed; check it still holds")


def _check_look(item: Item, rnd: Round) -> None:
    if _NONE.fullmatch(item.look):
        return
    if re.fullmatch(r"none\W*", item.look, re.IGNORECASE):
        item.problems.append("say why there is nothing to see or hear, as `none: <why>`")
        return
    # A file name may contain commas, so try the whole cell first.
    whole = item.look and (rnd.repo / item.look).is_file()
    names = [item.look] if whole else [n for n in (part.strip() for part in item.look.split(",")) if n]
    if not names:
        item.problems.append("no clip, screenshot or sound to check")
    for name in names:
        file = rnd.repo / name.replace("\\", "/")
        if file.suffix.lower() not in EVIDENCE:
            item.problems.append(f"{name} isn't a clip, screenshot, sound, PDF or page")
        elif not file.is_file() or not file.stat().st_size:
            item.problems.append(f"{name} is missing or empty")
        elif file.stat().st_mtime < rnd.started:
            item.problems.append(f"{name} is older than this round")


def _is_kept_out(path: str, pattern: str) -> bool:
    pattern = pattern.replace("\\", "/").removeprefix("./").rstrip("/")
    if os.name == "nt":
        path, pattern = path.lower(), pattern.lower()
    return fnmatchcase(path, pattern) or path.startswith(pattern + "/") or fnmatchcase(path, pattern + "/*")


def _is_in(path: str, entry: str) -> bool:
    """Whether git's `entry` is this file, or a folder it is in."""
    return path == entry or (entry.endswith("/") and path.startswith(entry))


def _uncommitted(rnd: Round) -> tuple[list[str], list[str], list[str], list[str]]:
    """What git sees as edited, as new, as unchanged since before this round, and what of that is lost."""
    edited, added, before, found = [], [], [], set()
    for state, name in _status(rnd.repo, "-uall"):
        file = rnd.repo / name
        if name == rnd.list_file:
            continue
        known = next((d for d in rnd.dirty if _is_in(name, d)), None)
        if known and file.exists() != rnd.dirty[known]:
            continue  # deleted since, or brought back: lost
        found.add(known)
        if known and not (file.exists() and file.stat().st_mtime >= rnd.started):
            before.append(name)
        else:
            (added if state == "??" else edited).append(name)
    lost = [d for d in rnd.dirty if d not in found and not any(_is_in(c, d) for c in {*rnd.changed, rnd.list_file})]
    return edited, added, before, lost


def _run_test(command: str, repo: Path) -> tuple[int, str, float]:
    shell = (shutil.which("pwsh") or shutil.which("powershell")) if os.name == "nt" else None
    argv = [shell, "-NoProfile", "-Command", command] if shell else ["sh", "-c", command]
    started = time.monotonic()
    try:
        done = subprocess.run(argv, cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=TEST_TIMEOUT_S)
        code, output = done.returncode, done.stdout
    except subprocess.TimeoutExpired:
        code, output = 1, f"still running after {TEST_TIMEOUT_S // 60} minutes"
    return code, output, time.monotonic() - started


def _read_round(path: Path, repo: Path, fields: dict[str, str]) -> Round:
    code, base = _git(repo, "rev-parse", "--verify", "--quiet", f"{fields.get('Base') or '-'}^{{commit}}")
    if code or _git(repo, "merge-base", "--is-ancestor", base, "HEAD")[0]:
        raise ValueError(f"Base must be the commit this branch started the round from, not {fields.get('Base', '')!r}")
    try:
        started = datetime.fromisoformat(fields.get("Started", "")).timestamp()
    except ValueError:
        raise ValueError("Started must be the time `centaur playtest new` wrote") from None
    file, top = path.resolve(), repo.resolve()
    return Round(
        repo, base, started,
        dirty={name: not gone for name, gone in
               re.findall(r"`([^`]+)`( \(deleted\))?", fields.get("Already uncommitted", ""))},
        list_file=file.relative_to(top).as_posix() if file.is_relative_to(top) else "",
        changed=set(_git(repo, "diff", "--name-only", "--no-renames", base, "HEAD")[1].splitlines()),
        reverted=_reverted(repo, base),
    )


def check(path: Path, repo: Path, *, run_test: bool = True) -> int:
    """One line per note, then the round's own checks. 1: a claim doesn't hold. 2: tests were skipped."""
    text = path.read_text(encoding="utf-8-sig")
    fields = {key: value.strip() for key, value in _FIELD.findall(text.partition("\n## ")[0])}
    fields = {key: value if key == "Already uncommitted" else value.strip("`") for key, value in fields.items()}
    items, unreadable = _rows(_section(text, TABLE))
    quoted = re.findall(r"^> \[(\d+)\] (.*)$", "\n".join(_section(text, NOTES)), re.MULTILINE)
    words = {int(number): said for number, said in quoted}
    if not items and not unreadable:
        raise ValueError(f"{path} has no notes in its table yet")
    whole = len(quoted) >= int(fields.get("Lines") or 0)  # notes may be added, never dropped
    if not words or not whole or [int(number) for number, _ in quoted] != list(range(1, len(quoted) + 1)):
        raise ValueError(f"the notes under '{NOTES}' must be numbered [1], [2], ... with none missing")
    rnd = _read_round(path, repo, fields)
    failures = 0

    def fail(message: str) -> None:
        nonlocal failures
        failures += 1
        status("FAIL", message)

    seen: set[str] = set()
    covered: set[int] = set()
    for item in items:
        if item.number in seen:
            item.problems.append("this number is used twice")
        seen.add(item.number)
        try:
            numbers = _line_numbers(item.lines)
            covered |= numbers
            if not numbers:
                item.problems.append("say which lines of the notes it comes from")
            elif numbers - words.keys():
                item.problems.append(f"the notes have no line {min(numbers - words.keys())}")
        except ValueError as e:
            item.problems.append(str(e))
        if not item.state:
            item.problems.append(f"status must start with one of: {', '.join(STATUSES)}")
        elif item.state == "done":
            _check_commits(item, rnd)
            _check_look(item, rnd)
        elif item.state in ("your call", "skipped") and not item.detail:
            item.problems.append("say what the choice is" if item.state == "your call" else "say why")
        if item.problems:
            fail(f"{item.number}. {item.note}: {'; '.join(item.problems)}")
        elif item.state == "done":
            status("done", f"{item.number}. {item.note} -> {item.look}")
        else:
            status(item.state, f"{item.number}. {item.note}{': ' + item.detail if item.detail else ''}")
        for doubt in item.doubts:
            status("LOOK", f"{item.number}. {item.note}: {doubt}")
    for row in unreadable:
        fail(f"can't read this row (write a bar inside a note as \\|): {row}")

    print()
    not_notes = _line_numbers(fields.get("Not notes", ""))
    for number in sorted(words.keys() - covered - not_notes):
        fail(f"line {number} isn't in the table: {words[number]}")
    for number in sorted(words.keys() & not_notes - covered):
        status("LOOK", f"line {number} is marked as not a note: {words[number]}")

    command, tested = fields.get("Test", ""), True
    if none := _NONE.fullmatch(command):
        status("LOOK", f"no tests: {none[1]}")
    elif not command or re.fullmatch(r"none\W*", command, re.IGNORECASE):
        fail("Test is empty: give the repo's check command, or `none: <why>`")
    elif not run_test:
        tested = False
        status("NOT FINAL", f"tests not run: {command}")
    else:
        print(f"running: {command}", flush=True)
        code, output, seconds = _run_test(command, repo)
        if code:
            fail(f"{command} ({seconds:.0f}s)")
            print("\n".join(output.strip().splitlines()[-15:]))
        else:
            status("ok", f"{command} ({seconds:.0f}s)")

    edited, added, before, lost = _uncommitted(rnd)
    patterns = [p.strip(" `") for p in fields.get("Keep out", "").split(",") if p.strip(" `")]
    touched = sorted(p for p in rnd.changed.union(edited, added) if any(_is_kept_out(p, k) for k in patterns))
    if touched:
        fail(f"off-limits files changed in git: {_some(touched)}")
    elif patterns:
        status("ok", "no off-limits files changed in git")
    if lost:
        fail(f"edits from before this round are gone; tell the owner: {_some(lost)}")
    if edited:
        fail(f"not committed: {_some(edited)}")
    if added:
        status("LOOK", f"new files that aren't in git: {_some(added)}")
    if before:
        status("LOOK", f"uncommitted since before this round, so not part of it: {_some(before)}")

    counts = [f"{n} {s}" for s in STATUSES if (n := sum(i.state == s and not i.problems for i in items))]
    if bad := sum(bool(i.problems) for i in items) + len(unreadable):
        counts.append(f"{bad} not proven")
    print(f"\n{len(items) + len(unreadable)} notes: {', '.join(counts)}")
    return 1 if failures else 0 if tested else 2
