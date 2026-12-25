"""Git worktrees for isolation, and what a delegate changed since it started."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from . import DelegateError

_MAX_STAT = 4000
_MAX_FILES = 50


def _git(cwd: Path, *args: str, check: bool = True) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            check=False,
            cwd=cwd,
            stdin=subprocess.DEVNULL,  # never the MCP server's own stdin
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise DelegateError(f"git {args[0]} timed out after 30 seconds") from exc
    except OSError as exc:
        raise DelegateError(f"could not run git {args[0]}: {exc}") from exc
    if done.returncode == 0:
        return done.stdout
    if check:
        if args == ("rev-parse", "--show-toplevel") and done.stderr.lower().startswith(
            (
                "fatal: not a git repository (or any of the parent directories)",
                "fatal: not a git repository (or any parent up to mount point",
            )
        ):
            return None
        raise DelegateError(f"git {args[0]} failed: {done.stderr.strip()}")
    return None


def repo_root(cwd: Path) -> Path | None:
    out = _git(cwd, "rev-parse", "--show-toplevel")
    return Path(out.strip()) if out is not None else None


def repo_key(cwd: Path) -> str:
    """The same for a repo and all its worktrees. Outside git, or if git won't say, the folder itself."""
    try:
        out = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    except DelegateError:
        out = None
    return os.path.normcase(os.path.realpath(out.strip() if out else cwd))


def _untracked(root: Path) -> list[str]:
    out = _git(root, "ls-files", "--others", "--exclude-standard", "-z") or ""
    return [name for name in out.split("\0") if name]


def _fingerprint(path: Path) -> str:
    """Bound reads of large media and never follow untracked symlinks or open pipes."""
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return f"link:{os.readlink(path)}"
        metadata = f"{info.st_mode}:{info.st_size}:{info.st_mtime_ns}"
        if not stat.S_ISREG(info.st_mode):
            return metadata
        with path.open("rb") as stream:
            if info.st_size <= 8 * 1024 * 1024:
                return hashlib.file_digest(stream, "sha256").hexdigest()
            digest = hashlib.sha256(stream.read(65536))
            stream.seek(-65536, os.SEEK_END)
            digest.update(stream.read(65536))
            return f"{metadata}:{digest.hexdigest()}"
    except FileNotFoundError:
        return "missing"
    except OSError as exc:
        raise DelegateError(f"could not fingerprint {path}: {exc}") from exc


def _dirty_fingerprints(root: Path, base: str) -> dict[str, str]:
    raw_names = _git(root, "diff", "--name-only", "-z", base) or ""
    paths = [name for name in raw_names.split("\0") if name]
    fingerprints: dict[str, str] = {}
    for path in paths:
        diff = _git(root, "diff", base, "--", path) or ""
        fingerprints[path] = hashlib.sha256(diff.encode("utf-8", "replace")).hexdigest()
    return fingerprints


def snapshot(cwd: Path, *, read_only: bool = False) -> dict[str, Any] | None:
    """The state to compare against later; None outside a repo.

    Uncommitted work is captured with `git stash create`, which makes a commit object
    without touching the working tree, the index or the stash list. The later diff then
    shows the delegate's edits and not yours. When `read_only=True`, skip `git stash create`
    so read-only runs create zero git objects while recording per-file diff fingerprints so
    pre-existing uncommitted edits are never misattributed to the delegate.
    """
    root = repo_root(cwd)
    if root is None:
        return None
    base = None if read_only else _git(root, "stash", "create", check=False)
    # A clean tree produces empty stdout. A failed stash (None) needs a dirty baseline.
    fingerprint_dirty = base is None
    if not base:
        base = _git(root, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
    if not base:  # no commits yet: compare against the empty tree
        base = _git(root, "hash-object", "-t", "tree", "--stdin")
    base = base.strip()
    snap: dict[str, Any] = {"root": str(root), "base": base, "untracked": _untracked(root)}
    snap["untracked_hashes"] = {name: _fingerprint(root / name) for name in snap["untracked"]}
    if read_only:
        snap["read_only"] = True
    if fingerprint_dirty:
        snap["base_files"] = _dirty_fingerprints(root, base)
    return snap


def changes(snap: dict[str, Any] | None) -> dict[str, Any] | None:
    """`git diff --stat` since the snapshot, plus files created but not added."""
    if snap is None:
        return None
    root = Path(snap["root"])
    try:
        if "base_files" in snap or snap.get("read_only"):
            before_files: dict[str, str] = snap.get("base_files") or {}
            now_files = _dirty_fingerprints(root, snap["base"])
            changed = sorted(
                p
                for p in (set(before_files) | set(now_files))
                if now_files.get(p) != before_files.get(p)
            )
            if changed:
                stat = (
                    _git(root, "diff", "--stat=100", snap["base"], "--", *changed) or ""
                ).rstrip()
            else:
                stat = ""
        else:
            stat = (_git(root, "diff", "--stat=100", snap["base"]) or "").rstrip()
        before = set(snap["untracked"])
        hashes = snap.get("untracked_hashes", {})
        untracked = _untracked(root)
        new = [name for name in untracked if name not in before]
        modified = [
            name
            for name in untracked
            if name in hashes and _fingerprint(root / name) != hashes[name]
        ]
    except DelegateError as e:
        return {"diff_stat": "", "new_files": [], "error": str(e)}
    if len(stat) > _MAX_STAT:
        stat = stat[:_MAX_STAT] + "\n…\n" + stat.splitlines()[-1]
    out: dict[str, Any] = {"diff_stat": stat, "new_files": new[:_MAX_FILES]}
    if modified:
        out["modified_untracked"] = modified[:_MAX_FILES]
        if len(modified) > _MAX_FILES:
            out["more_modified_untracked"] = len(modified) - _MAX_FILES
    if len(new) > _MAX_FILES:
        out["more_new_files"] = len(new) - _MAX_FILES
    return out


def add_worktree(cwd: Path, home: Path, delegate_id: str) -> dict[str, Any]:
    """A worktree on a new branch at HEAD, and the folder in it matching `cwd`."""
    root = repo_root(cwd)
    if root is None:
        raise DelegateError(f"worktree isolation needs a git repository; {cwd} is not in one")
    if _git(root, "rev-parse", "--verify", "--quiet", "HEAD", check=False) is None:
        raise DelegateError("worktree isolation needs at least one commit")
    path = home / f"{root.name}-{delegate_id}"
    branch = f"tern/{delegate_id}"
    home.mkdir(parents=True, exist_ok=True)
    _git(root, "worktree", "add", "-b", branch, str(path), "HEAD")
    rel = cwd.resolve().relative_to(root.resolve())
    inside = path / rel
    worktree = {
        "path": str(path),
        "branch": branch,
        "repo": str(root),
        "cwd": str(inside),
        "uncommitted_left_behind": bool((_git(root, "status", "--porcelain") or "").strip()),
    }
    if not inside.is_dir():
        drop_unused_worktree(worktree)
        raise DelegateError(
            f"worktree subfolder {rel} does not exist in HEAD; commit it first or spawn from the repo root"
        )
    return worktree


def drop_unused_worktree(worktree: dict[str, Any]) -> None:
    """Undo add_worktree when the launch failed. No --force: git refuses if anything is in use."""
    repo = Path(worktree["repo"])
    if _git(repo, "worktree", "remove", worktree["path"], check=False) is not None:
        _git(repo, "branch", "-D", worktree["branch"], check=False)
