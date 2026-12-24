"""The live board behind `centaur status`: open branches, who is on each, loose files and the round's notes.

Everything is worked out on each call from git, the round's checklist and `agents.py`, so there is nothing to
keep up to date. Finished work is only counted. It runs beside agents that are working, so git is asked
not to take locks, and nothing is fetched: "pushed" means as of the last fetch or push.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from centaur_style import playtest
from centaur_style.agents import Agent, Found, one_line, same_folder
from centaur_style.paths import join_rel

RECENT_S = 14 * 86400  # an unfinished branch older than this is only counted
LEFT_S = 86400  # loose files on a finished branch, untouched for this long, are leftovers and not work
MAX_SHOWN = 12
HEADS = "refs/heads/"  # a tag may have the same name as a branch
REMOTES = "refs/remotes/"
PRESENT = ("working", "waiting", "open")
ENDED = ("done", "stopped", "failed")
ROUNDS = "docs/playtests"  # where the playtest-round skill keeps its lists


@dataclass
class Tree:
    folder: str
    branch: str | None
    head: str
    loose: int = 0  # uncommitted files, a new folder counting once
    touched: float = 0.0  # when HEAD or a loose file last changed
    since: float = 0.0  # when it was made or last switched branches


@dataclass
class Branch:
    name: str
    commit: str
    subject: str
    at: float
    detached: bool = False  # a checkout on no branch
    ahead: int = 0  # commits the active branch doesn't have
    landed_in: str | None = None  # another open branch that has all of it
    remote: str = ""  # "level", "2 to push", ... or "" when it is only on this machine
    tree: Tree | None = None
    agents: list[Agent] = field(default_factory=list)


@dataclass
class Board:
    repo: str
    folder: str
    active: Branch
    open: list[Branch]
    round: dict[str, Any] | None
    finished: int  # branches the active one, or an open one, has all of
    older: int  # unfinished branches nobody touched for a while
    closed: int  # work folders put away by the profile's close-round
    unread: list[str]


@dataclass(frozen=True)
class Repo:
    name: str
    main: Path  # the main checkout
    active: str
    trees: tuple[Tree, ...]
    closed: int
    put_away: str = ""  # the folder close-round moves finished checkouts to

    def tree_of(self, folder: str) -> Tree | None:
        """The checkout this folder is in: the innermost one, as worktrees and other repos can sit inside a checkout."""
        path, homes = same_folder(folder), {same_folder(t.folder): t for t in self.trees}
        if not os.path.isdir(path):
            return None  # it was moved or deleted, and may have been a checkout of its own
        while path not in homes:
            if os.path.exists(os.path.join(path, ".git")) or path == os.path.dirname(path):
                return None  # another repo's folder, or the top of the drive
            path = os.path.dirname(path)
        return homes[path]


def _git(folder: Path | str, *args: str) -> str:
    done = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(folder), "-c", "core.quotePath=false", *args],
        capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
    )
    if done.returncode:
        raise ValueError(one_line(done.stderr, 200) or f"git {args[0]} failed in {folder}")
    return done.stdout


def _has(folder: Path, ref: str) -> bool:
    try:
        return bool(_git(folder, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"))
    except ValueError:
        return False


def listed(machine: dict[str, Any] | None, root: Path) -> dict[str, tuple[Path, str]]:
    """{name: (folder, active branch)} for the profile's repos that are on this machine."""
    rows = {r["name"]: (join_rel(root, r["path"]), r["branch"]) for r in (machine or {}).get("repos") or ()}
    return {name: row for name, row in rows.items() if (row[0] / ".git").exists()}


def folders(machine: dict[str, Any] | None, root: Path) -> dict[str, Path]:
    return {name: folder for name, (folder, _) in listed(machine, root).items()}


def locate(wanted: str | None, machine: dict[str, Any] | None, root: Path, cwd: Path) -> Repo | None:
    """The repo by its name in machine.json, by folder, or the current one. None: not in a repo, none named."""
    known = listed(machine, root)
    folder = known[wanted][0] if wanted in known else Path(wanted) if wanted else cwd
    if wanted and not folder.is_dir():
        raise ValueError(f"no repo {wanted!r}; use a folder or one of: {', '.join(known) or 'none listed'}")
    put_away = (machine or {}).get("closed_worktrees")
    away = str(join_rel(root, put_away)) if put_away else ""
    try:
        main, trees, closed = _checkouts(folder, away)
    except ValueError:
        if wanted:
            raise
        return None
    name, active = next(
        ((n, b) for n, (p, b) in known.items() if same_folder(str(p)) == same_folder(str(main))), (main.name, None)
    )
    if not active or not _has(main, f"refs/heads/{active}"):
        active = _default_branch(main, trees)
    return Repo(name, main, active, tuple(trees), closed, away)


def _checkouts(folder: Path, put_away: str) -> tuple[Path, list[Tree], int]:
    """The main checkout's folder, the checkouts in use, and how many are put away."""
    blocks = _git(folder, "worktree", "list", "--porcelain").split("\n\n")
    trees, closed = [], 0
    for block in filter(str.strip, blocks):
        info = dict(line.partition(" ")[::2] for line in block.splitlines())
        if "bare" in info or "prunable" in info or not Path(info["worktree"]).is_dir():
            continue
        if put_away and same_folder(info["worktree"]).startswith(same_folder(put_away) + os.sep):
            closed += 1
            continue
        trees.append(Tree(info["worktree"], info.get("branch", "").removeprefix(HEADS) or None, info["HEAD"][:7]))
    return Path(blocks[0].splitlines()[0].partition(" ")[2]), trees, closed


def _default_branch(main: Path, trees: list[Tree]) -> str:
    try:
        guesses = [_git(main, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").strip().partition("/")[2]]
    except ValueError:
        guesses = []
    guesses += ["main", "master", *(t.branch for t in trees[:1] if t.branch)]
    for name in guesses:
        if _has(main, f"refs/heads/{name}"):
            return name
    raise ValueError(f"{main} has no branch with a commit yet")


def _look(tree: Tree) -> str | None:
    """Fill in a checkout's uncommitted files and when it last changed, or say why that can't be told."""
    try:
        # Its repo listed it, so it is as trusted as that. In a sandbox git only trusts the folder it starts in.
        trust = ("-c", f"safe.directory={tree.folder}")
        head = Path(_git(tree.folder, *trust, "rev-parse", "--path-format=absolute", "--git-path", "logs/HEAD").strip())
        tree.since = _since(head)
        out = _git(tree.folder, *trust, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=normal")
    except (OSError, ValueError) as exc:
        return f"uncommitted files in {tree.folder} ({one_line(exc, 80)})"
    names = [entry[3:] for entry in out.split("\0") if entry]
    times = []
    for path in [head, *(Path(tree.folder) / name for name in names[:200])]:
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            continue  # deleted, or it never had a log
    tree.loose, tree.touched = len(names), max(times, default=0.0)
    return None


def _since(log: Path) -> float:
    """From HEAD's log: the last switch to another branch, or else its first entry."""
    since = 0.0
    if log.is_file():
        for line in log.read_bytes().splitlines():
            who, _, what = line.partition(b"\t")
            if not since or what.startswith(b"checkout: moving"):
                since = float(who.split()[-2])
    return since + 1  # saved in whole seconds


def _pushed(repo: Repo, name: str, theirs: str) -> str:
    """How a branch compares to the remote branch it was pushed to, as of the last fetch or push."""
    if not theirs.startswith(REMOTES):
        return ""
    ahead, behind = _git(repo.main, "rev-list", "--left-right", "--count", f"{HEADS}{name}...{theirs}").split()
    parts = [f"{ahead} to push" if ahead != "0" else "", f"{behind} to pull" if behind != "0" else ""]
    return ", ".join(filter(None, parts)) or "level"


def read(repo: Repo, found: Found, now: float | None = None) -> Board:
    now = time.time() if now is None else now
    problem: Exception = ValueError("its branches keep changing; try again in a moment")
    for _ in range(3):  # agents switch, add and delete branches meanwhile: then git's answers don't fit together
        try:
            _, trees, closed = _checkouts(repo.main, repo.put_away)
            on = [(t.folder, t.branch) for t in trees]
            board = _read(replace(repo, trees=tuple(trees), closed=closed), found, now)
            if on == [(t.folder, t.branch) for t in _checkouts(repo.main, repo.put_away)[1]]:
                return board
        except (LookupError, ValueError) as exc:
            problem = exc
    raise ValueError(f"can't read {repo.name}: {one_line(problem, 200)}")


def _read(repo: Repo, found: Found, now: float) -> Board:
    fields = ("refname:lstrip=2", "objectname:short", "committerdate:unix", "upstream", "upstream:track", "contents:subject")
    refs = _git(repo.main, "for-each-ref", "refs/heads", "--sort=-committerdate", "--format=" + "%00".join(f"%({f})" for f in fields))
    branches: dict[str, Branch] = {}
    pushed_to = {}
    for line in filter(None, refs.split("\n")):
        name, commit, at, upstream, track, subject = line.split("\0")
        branches[name] = Branch(name, commit, one_line(subject, 80), float(at))
        pushed_to[name] = "" if track == "[gone]" else upstream
    unmerged = _names(repo, f"--no-merged={HEADS}{repo.active}", "--sort=-committerdate")
    with ThreadPoolExecutor(8) as pool:
        unread = [*found.unread, *filter(None, pool.map(_look, repo.trees))]

    loose_heads = []
    for tree in repo.trees:
        branch = branches.get(tree.branch or "")
        if branch is None:  # no branch checked out, or one without a commit
            branch = Branch(tree.branch or f"(no branch, at {tree.head})", tree.head, "", 0.0, detached=not tree.branch)
            if branch.detached:  # commits that only this folder holds
                branch.at = float(_git(repo.main, "log", "-1", "--format=%ct", tree.head))
                branch.ahead = int(_git(repo.main, "rev-list", "--count", tree.head, "--not", "--branches", "--remotes"))
            loose_heads.append(branch)
        branch.tree = tree
        # Whoever finished before the checkout switched to this branch wasn't working on it.
        branch.agents = [a for a in found.agents if repo.tree_of(a.folder) is tree and (a.state not in ENDED or a.at >= tree.since)]

    # Slices land in a round branch before the round lands in main: the newest branch that has it all stands for them.
    for name in unmerged:
        if branches[name].landed_in is None and now - branches[name].at < RECENT_S:
            for inner in _names(repo, f"--merged={HEADS}{name}"):
                if inner != name and inner in unmerged and branches[inner].landed_in is None:
                    branches[inner].landed_in = name

    active = branches[repo.active]
    shown, finished, older = [], 0, 0
    for branch in [*branches.values(), *loose_heads]:
        if branch is active:
            continue
        unfinished = branch.name in unmerged and branch.landed_in is None
        if any(a.state in PRESENT for a in branch.agents) or branch.ahead or (branch.tree and branch.tree.loose) or (unfinished and now - branch.at < RECENT_S):
            if branch.name in unmerged:
                branch.ahead = int(_git(repo.main, "rev-list", "--count", f"{HEADS}{repo.active}..{HEADS}{branch.name}"))
            shown.append(branch)
        elif unfinished:
            older += 1
        else:
            finished += 1
    namesakes: dict[str, str] = {}
    for ref in _git(repo.main, "for-each-ref", REMOTES, "--format=%(refname)").split():
        name = ref.split("/", 3)[-1]
        if name not in namesakes or ref.startswith(REMOTES + "origin/"):
            namesakes[name] = ref
    for branch in [active, *(b for b in shown if b.name in branches)]:
        theirs = pushed_to[branch.name]
        if theirs.split("/", 3)[-1] != branch.name:  # a branch made from origin/main tracks that, wherever it was pushed
            theirs = namesakes.get(branch.name, theirs)
        branch.remote = _pushed(repo, branch.name, theirs)
    shown.sort(key=lambda b: (not b.agents, -max(b.at, b.tree.touched if b.tree else 0.0)))
    return Board(repo.name, str(repo.main), active, shown, _round(repo, now), finished, older, repo.closed, unread)


def _names(repo: Repo, *which: str) -> list[str]:
    return _git(repo.main, "for-each-ref", "refs/heads", *which, "--format=%(refname:lstrip=2)").split("\n")[:-1]


def _round(repo: Repo, now: float) -> dict[str, Any] | None:
    """The newest playtest list in any open checkout, and how many of its notes are where."""
    lists = [(path, tree) for tree in repo.trees for path in Path(tree.folder, ROUNDS).glob("*.md")]
    newest = None
    for path, tree in lists:
        try:
            text = path.read_text(encoding="utf-8-sig")
            started = playtest.started(text)
            row = {"file": path.relative_to(tree.folder).as_posix(), "branch": tree.branch, "started": started,
                   "edited": path.stat().st_mtime, "counts": playtest.tally(text)}
        except (OSError, ValueError):
            continue  # another Markdown file, or a list someone is halfway through writing
        if newest is None or (row["started"], row["edited"]) > (newest["started"], newest["edited"]):
            newest = row
    if newest and now - newest["edited"] > RECENT_S and set(newest["counts"]) <= {"done", "skipped"}:
        return None
    return newest


def ago(at: float, now: float) -> str:
    seconds = max(0.0, now - at)
    for size, unit in ((604800, "week"), (86400, "day"), (3600, "h"), (60, "min")):
        if seconds >= (2 * size if unit in ("week", "day") else size):
            count = int(seconds // size)
            return f"{count} {unit}{'s' if unit in ('week', 'day') else ''} ago"
    return "just now"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's' if noun[-1] != 'h' else 'es'}"


def _agent(agent: Agent, now: float) -> str:
    said = {"working": "working, last sign", "waiting": "WAITING FOR YOU since", "open": "open, last active",
            "done": "finished", "stopped": "stopped", "failed": "failed"}[agent.state]
    return f"{agent.app}: {agent.name} ({agent.model}), {said} {ago(agent.at, now)}"


def _branch(branch: Branch, board: Board, now: float) -> str:
    facts = []
    if branch.ahead and branch.detached:
        facts.append(f"{_count(branch.ahead, 'commit')} on no branch")
    elif branch.ahead:
        facts.append(f"{_count(branch.ahead, 'commit')} not in {board.active.name}")
        if branch.landed_in:
            facts.append(f"all of it in {branch.landed_in}")
    elif branch.detached:
        facts.append("no commits of its own")
    elif branch is not board.active:
        facts.append(f"nothing new over {board.active.name}")
    facts.append(f"last commit {ago(branch.at, now)}" if branch.at else "no commit yet")
    if branch.tree and branch.tree.loose:
        facts.append(f"{branch.tree.loose} uncommitted, touched {ago(branch.tree.touched, now)}")
    if branch.ahead or branch is board.active:
        facts.append(branch.remote.replace("level", "pushed") if branch.remote else "only on this machine")
    return f"{branch.name}: {'; '.join(facts)}"


def text(board: Board, now: float | None = None) -> str:
    """Short enough for a phone: a line per open branch, its agents under it, and the rest as counts."""
    now = time.time() if now is None else now
    lines = [f"{board.repo}, {datetime.fromtimestamp(now):%d %b %H:%M}", ""]
    left = [b for b in board.open if b.tree and not (b.agents or b.ahead or b.detached) and now - b.tree.touched > LEFT_S]
    live = [b for b in board.open if b not in left]
    for branch in [board.active, *live[:MAX_SHOWN]]:
        lines.append(_branch(branch, board, now))
        lines += [f"  {_agent(a, now)}" for a in branch.agents]
    if len(live) > MAX_SHOWN:
        lines.append(f"and {_count(len(live) - MAX_SHOWN, 'more open branch')}")
    if left:
        lines += ["", f"In {board.active.name} already, but with files left uncommitted: "
                  + ", ".join(f"{b.name} ({b.tree.loose})" for b in left)]
    if board.round:
        counts = ", ".join(f"{n} {state}" for state, n in board.round["counts"].items()) or "nothing sorted yet"
        lines += ["", f"Round list {board.round['file']} on {board.round['branch']}: {counts}"]
    rest = [f"{_count(board.finished, 'finished branch')}" if board.finished else "",
            f"{_count(board.older, 'older branch')} with work not in {board.active.name}" if board.older else "",
            f"{_count(board.closed, 'closed work folder')}" if board.closed else ""]
    if any(rest):
        lines += ["", f"Not listed: {', '.join(filter(None, rest))}."]
    lines += [f"Missing: {line}" for line in board.unread]
    return "\n".join(lines)


def _present(agents: Iterable[Agent], now: float) -> list[str]:
    here = [f"  {_agent(a, now)}" for a in agents if a.state in PRESENT]
    return here[:4] + ([f"  and {len(here) - 4} more"] if len(here) > 4 else [])


def overview(boards: Iterable[Board], elsewhere: Iterable[Agent] = (), broken: Iterable[str] = (), now: float | None = None) -> str:
    """One line for each repo with something open, the agents outside any repo, and the names of the quiet ones."""
    now, lines, quiet, unread = time.time() if now is None else now, [], [], dict.fromkeys(broken)
    for board in boards:
        unread.update(dict.fromkeys(board.unread))
        every = [board.active, *board.open]
        ahead = sum(1 for b in board.open if b.ahead and not b.landed_in)
        loose = sum(b.tree.loose for b in every if b.tree)
        facts = [f"{_count(ahead, 'open branch')}" if ahead else "", f"{loose} uncommitted" if loose else "",
                 board.active.remote if "to p" in board.active.remote else ""]
        agents = [a for b in every for a in b.agents]
        if any(facts) or any(a.state in PRESENT for a in agents):
            lines += [f"{board.repo}: {', '.join(filter(None, facts)) or 'nothing uncommitted'}", *_present(agents, now)]
        else:
            quiet.append(board.repo)
    if outside := _present(elsewhere, now):
        lines += ["In the workspace folder, not in one repo:", *outside]
    if quiet:
        lines.append(f"Quiet: {', '.join(quiet)}.")
    return "\n".join([*lines, *(f"Missing: {line}" for line in unread)])
