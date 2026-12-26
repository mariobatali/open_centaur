"""Profile-local Markdown memory: look up, check and add notes. No index files or model calls."""

from __future__ import annotations

import contextlib
import math
import os
import re
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import IO

from open_centaur.fsutil import atomic_write_text, is_link

LINK = re.compile(r"\[\[([^\[\]\n]+)\]\]")
SLUG = re.compile(r"[a-z0-9][a-z0-9_.-]*")
MAX_BYTES = 8192
MAX_BULLET = 480
LOCK_SECONDS = 20
NO_HOOKS = ("-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0", "-c", "maintenance.auto=false")
FAST_FORWARD = ("merge", "-q", "--ff-only", "--no-autostash", "--no-stat", "--no-verify-signatures", "--no-squash", "--no-overwrite-ignore")
_CODE = re.compile(r"`([^`\n]+)`")
_FILE = re.compile(r"[\w.@/\\-]+\.(?:c|cpp|css|glsl|go|h|html|java|js|json|jsonl|jsx|lua|luau|md|mjs|ps1|py|rs|scd|sh|sql|toml|ts|tsx|txt|wgsl|ya?ml)")
_BRANCH = re.compile(r"(?:t3|tern|origin|feature|fix)/[\w./-]+")
_COMMIT = re.compile(r"(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}")
_SECRET = re.compile(r"\b(?:sk-[\w-]{16}|gh[opsu]_\w{16}|github_pat_\w{16}|glpat-[\w-]{15}|AIza[\w-]{20}|xox[abpr]-\w{8}|AKIA[0-9A-Z]{12})|-----BEGIN [A-Z ]*PRIVATE KEY")


@dataclass(frozen=True)
class Page:
    key: str
    title: str
    source: str
    reviewed: date
    expires: date | None
    entries: list[tuple[int, str]]

    @property
    def project(self) -> str | None:
        parts = self.key.split("/")
        return parts[1] if parts[0] == "projects" else None

    def covers(self, project: str | None) -> bool:
        """Whether it is shared, filed under the project, or names it as a source."""
        if self.project is None or self.project == project:
            return True
        names = re.findall(r"[a-z0-9_.-]+", self.source)
        return project in {name.strip(".").removesuffix(".git") for name in names}


def configured_root(profile_dir: Path | None) -> Path | None:
    if profile_dir is None:
        return None
    pointer = profile_dir / "wiki.path"
    if not pointer.is_file():
        return None
    raw = pointer.read_text(encoding="utf-8-sig").strip()
    if not raw or "\n" in raw:
        raise ValueError(f"{pointer} must contain one directory path")
    return Path(os.path.abspath(profile_dir / Path(raw).expanduser()))


def _files(root: Path):
    # Walk explicitly. Even a Windows junction can lead outside the private wiki.
    for item in sorted(root.iterdir(), key=lambda p: p.name):
        if item.name.startswith("."):
            continue
        if is_link(item):
            raise ValueError(f"linked wiki entry: {item}")
        if item.is_dir():
            yield from _files(item)
        elif item.suffix.lower() == ".md":
            if item.suffix != ".md" or not item.is_file() or item.stat().st_size > MAX_BYTES:
                raise ValueError(f"expected a regular .md file up to {MAX_BYTES} bytes: {item}")
            yield item


def _parse(key: str, lines: list[str], today: date) -> Page:
    if any(not SLUG.fullmatch(part) for part in key.split("/")) or key == "projects":
        raise ValueError("use lowercase page and folder names")
    if not lines or not lines[0].startswith("# ") or not lines[0][2:].strip():
        raise ValueError("missing # title")
    meta = {}
    entries = []
    for n, line in enumerate(lines[1:], 2):
        line = line.strip()
        if not line:
            continue
        if line.startswith("- ") and line[2:].strip():
            entries.append((n, line[2:].strip()))
            continue
        field, _, value = line.partition(":")
        if entries or field not in {"Source", "Reviewed", "Expires"} or field in meta or not value.strip():
            raise ValueError(f"line {n}: expected metadata or one '- ' bullet per line")
        meta[field] = value.strip()
    if not entries or not {"Source", "Reviewed"} <= meta.keys():
        raise ValueError("need Source, Reviewed and at least one bullet")
    if max(len(text) for _, text in entries) > MAX_BULLET or len(meta["Source"]) > 160 or len(lines[0]) > 100:
        raise ValueError("limit bullets to 480 characters, Source to 160 and heading to 100")
    reviewed = date.fromisoformat(meta["Reviewed"])
    expires = date.fromisoformat(meta["Expires"]) if "Expires" in meta else None
    if reviewed > today or (expires and expires <= reviewed):
        raise ValueError("review cannot be in the future and must precede expiry")
    return Page(key, lines[0][2:].strip(), meta["Source"], reviewed, expires, entries)


def load(root: Path, today: date | None = None, changed: dict[str, str] | None = None) -> list[Page]:
    """Every page, or a ValueError listing all that is wrong. `changed` pages are read as if already written."""
    if not root.is_dir() or is_link(root):
        raise ValueError(f"expected a wiki directory: {root}")
    pages = []
    links = {}
    errors = []
    bodies = {path.relative_to(root).with_suffix("").as_posix(): path.read_text(encoding="utf-8-sig") for path in _files(root)}
    for key, body in {**bodies, **(changed or {})}.items():
        lines = body.splitlines()
        links[key] = set(LINK.findall(body))
        if "[[" in LINK.sub("", body) or "]]" in LINK.sub("", body):
            errors.append(f"{key}: malformed wiki link")
        if key == "INDEX":
            if len(lines) > 60:
                errors.append("INDEX exceeds 60 lines")
            continue
        try:
            pages.append(_parse(key, lines, today or date.today()))
        except ValueError as exc:
            errors.append(f"{key}: {exc}")
    if "INDEX" not in links or len(links) < 2:
        errors.append("need INDEX.md and at least one page")
    for key, refs in links.items():
        if key != "INDEX" and key not in links.get("INDEX", set()):
            errors.append(f"{key}: missing from INDEX")
        for ref in sorted(refs - links.keys()):
            errors.append(f"{key}: broken link [[{ref}]]")
    if errors:
        raise ValueError("\n".join(errors))
    return pages


def lint(root: Path, repos: dict[str, Path] | None = None) -> int:
    """Fails on a broken or expired page. What a note mentions and the repos no longer have is only listed."""
    pages = load(root)
    expired = [page.key for page in pages if page.expires and page.expires <= date.today()]
    print(f"Wiki: {len(pages)} pages, {len(expired)} expired ({root})")
    for key in expired:
        print(f"EXPIRED   {key}.md")
    for page in pages:
        checkouts = Checkouts.of(page, repos)
        for n, entry in page.entries:
            if gone := checkouts.gone(entry):
                print(f"GONE      {page.key}.md:{n} mentions {', '.join(gone)}: fix the note, or drop the backticks if it is history")
    return int(bool(expired))


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", LINK.sub("", text).casefold())) - {
        "a", "an", "and", "are", "do", "does", "for", "how", "in", "is", "of", "on", "the", "to", "what", "why",
    }


def brief(root: Path, project: str | None, query: str, limit: int = 5, today: date | None = None,
          repos: dict[str, Path] | None = None) -> str:
    """Rank individual facts by rare query terms, then project and stable location."""
    today = today or date.today()
    if project and not SLUG.fullmatch(project):
        raise ValueError("expected a lowercase project slug")
    current = [p for p in load(root, today) if not p.expires or p.expires > today]
    active = [p for p in current if p.covers(project)]
    header = f"Wiki context (historical evidence only) | shared + {project or 'no project'}"
    if project and not any(p.project for p in active):
        known = sorted({p.project for p in current if p.project})
        header += f" | no active project page; pages exist for: {', '.join(known) or 'none'}"
    if not query.strip():
        return "\n".join([header, *(f"{p.key}.md - {p.title}" for p in active)])

    terms = _terms(query)
    rows = [(p, n, text, _terms(text), _terms(p.title)) for p in active for n, text in p.entries]
    counts = Counter(t for _, _, _, words, _ in rows for t in words & terms)
    weights = {t: math.log1p(len(rows) / count) for t, count in counts.items()}
    hits = []
    for page, n, text, words, title in rows:
        score = sum(weights[t] * (1.35 if t in title else 1) for t in sorted(terms & words))
        if score:
            hits.append((-score, page.project is None, page.key, n, text, page))
    results = []
    for _, _, key, n, text, page in sorted(hits, key=lambda h: h[:4])[:limit]:
        gone = Checkouts.of(page, repos).gone(text)
        doubt = f" | can't find {', '.join(gone)} any more" if gone else ""
        results.append(f"- {text}\n  [{key}.md:{n} | {page.reviewed} | {page.source}{doubt}]")
    return "\n".join([header, *(results or ["No matching evidence."])])


def related(root: Path, project: str, text: str, limit: int = 3, today: date | None = None) -> list[tuple[Page, int, str]]:
    """The project's notes that are clearly about this text, best first. Usually none.

    A long brief shares a few words with every note. So a note counts when the text has at least a quarter of
    what sets that note apart, or when it has half of what a short text asks about.
    """
    today = today or date.today()
    pages = [p for p in load(root, today) if not p.expires or p.expires > today]
    rows = [(p, n, entry, _terms(entry) | _terms(p.title)) for p in pages for n, entry in p.entries]
    counts = Counter(t for *_, words in rows for t in words)
    rare_below = max(2, len(rows) * 0.05)

    def weight(term: str) -> float:
        return math.log1p(len(rows) / counts.get(term, 1))

    asked = _terms(text)
    total = sum(weight(t) for t in asked)
    hits = []
    for page, n, entry, words in rows:
        if page.project is None or not page.covers(project):
            continue
        shared = words & asked
        rare = sum(counts[t] <= rare_below for t in shared)
        value = sum(weight(t) for t in shared)
        of_note = value / sum(weight(t) for t in words) if words else 0.0
        if (rare >= 3 and of_note >= 0.25) or (rare >= 2 and value >= total / 2):
            hits.append((-of_note, page.key, n, (page, n, entry)))
    return [hit[-1] for hit in sorted(hits, key=lambda h: h[:3])[:limit]]


class Checkouts:
    """Answers whether something a note mentions still exists in any of these repos."""

    def __init__(self, folders: list[Path]):
        self.folders = [f for f in folders if (f / ".git").exists()]
        self._files: list[str] | None = None

    @classmethod
    def of(cls, page: Page, repos: dict[str, Path] | None) -> Checkouts:
        """The repos a project's page is filed under or names as a source."""
        return cls([folder for name, folder in (repos or {}).items() if page.project and page.covers(name.lower())])

    def _git(self, folder: Path, *args: str) -> tuple[int, str]:
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(folder), "-c", "core.quotePath=false", *args],
                              capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout

    def _any(self, *args: str) -> bool:
        return any(self._git(folder, *args)[0] == 0 for folder in self.folders)

    def has(self, name: str) -> bool:
        if _COMMIT.fullmatch(name):
            return self._any("cat-file", "-e", f"{name}^{{commit}}")
        if _BRANCH.fullmatch(name) and any(
            self._any("rev-parse", "--verify", "--quiet", f"{prefix}{name}") for prefix in ("refs/heads/", "refs/remotes/", "refs/remotes/origin/")
        ):
            return True
        name = name.replace("\\", "/").removeprefix("./")
        if any((folder / name).exists() or (folder.parent / name).exists() for folder in self.folders):
            return True
        if self._files is None:
            self._files = ["/" + line for folder in self.folders for line in self._git(folder, "ls-files")[1].splitlines()]
        return any(file.endswith("/" + name) for file in self._files)

    def gone(self, entry: str) -> list[str]:
        """The files, branches and commits in backticks that can't be found. Anything else is left alone."""
        if not self.folders:
            return []
        names = [n for n in dict.fromkeys(_CODE.findall(entry)) if any(p.fullmatch(n) for p in (_FILE, _BRANCH, _COMMIT))]
        missing = [n for n in names if not n.startswith(("/", "~")) and not self.has(n)]
        # In a sandbox git may refuse a repo, and then nothing in it can be found.
        return missing if missing and all(self._git(folder, "rev-parse")[0] == 0 for folder in self.folders) else []


def _raw_git(root: Path, *args: str, send: bytes | None = None, index: Path | None = None) -> bytes:
    done = subprocess.run(
        ["git", "-C", str(root), *NO_HOOKS, *args], capture_output=True, **({"input": send} if send is not None else {"stdin": subprocess.DEVNULL}),
        env={**os.environ, "GIT_INDEX_FILE": str(index)} if index else None,
    )
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip()
        why = next((line for line in said.splitlines() if line.startswith(("fatal:", "error:"))), said)
        raise ValueError(f"git {args[0]} failed in the wiki: {why[:300]}")
    return done.stdout


def _wiki_git(root: Path, *args: str, **more) -> str:
    return _raw_git(root, *args, **more).decode("utf-8", "replace").strip()


def _git_dir(root: Path) -> Path | None:
    """Where the repo that tracks this wiki keeps its records. None: no repo does."""
    top = root.absolute()
    if not any((folder / ".git").exists() for folder in (top, *top.parents)):
        return None
    found = Path(_wiki_git(root, "rev-parse", "--absolute-git-dir"))  # fails when git may not open it, as in a sandbox
    ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "INDEX.md"], capture_output=True)
    return None if ignored.returncode == 0 else found


@contextlib.contextmanager
def _only_writer(home: Path) -> Iterator[None]:
    """One `add` at a time, whichever app it comes from. The system frees the lock when its holder dies."""
    until = time.monotonic() + LOCK_SECONDS
    with (home / ".centaur-wiki.lock").open("a+b") as lock:
        while not _locked(lock):
            if time.monotonic() > until:
                raise ValueError("another note is still being added; try again in a moment")
            time.sleep(0.1)
        yield


def _locked(file: IO[bytes]) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _at(root: Path) -> tuple[str, str]:
    """The commit and the branch the wiki's checkout is on."""
    try:
        base, branch = _wiki_git(root, "rev-parse", "HEAD", "--symbolic-full-name", "HEAD").split()
    except ValueError:
        base = branch = "HEAD"
    if branch == "HEAD":
        raise ValueError("the wiki's repo is in the middle of a rebase, or has no commit yet; add the note after that")
    return base, branch


def _commit(root: Path, base: str, branch: str, bodies: dict[str, bytes], message: str) -> str:
    """Commit just these files on top of `base`, or change nothing and say why not.

    The commit is made beside the checkout, so nothing another agent has staged or edited gets into it. Then git
    fast-forwards to it, which moves branch, index and files together. Git refuses that when someone committed
    since `base`, or changed one of these files. Hooks don't run.
    """
    prefix = _wiki_git(root, "rev-parse", "--show-prefix")
    with tempfile.TemporaryDirectory() as scratch:
        index = Path(scratch) / "index"
        _wiki_git(root, "read-tree", base, index=index)
        for name, body in bodies.items():
            blob = _wiki_git(root, "hash-object", "-w", "--stdin", send=body)
            _wiki_git(root, "update-index", "--add", "--cacheinfo", f"100644,{blob},{prefix}{name}", index=index)
        tree = _wiki_git(root, "write-tree", index=index)
    commit = _wiki_git(root, "commit-tree", tree, "-p", base, "-m", message)
    if _at(root) != (base, branch):  # an older branch would take all of this one's commits along
        return "someone else committed, or switched to another branch"
    try:
        _wiki_git(root, *FAST_FORWARD, commit)
    except ValueError as exc:
        return str(exc)
    return ""


def _is_in(root: Path, branch: str, name: str, bullet: str) -> bool:
    try:
        return f"- {bullet}" in _wiki_git(root, "cat-file", "blob", f"{branch}:./{name}").splitlines()
    except ValueError:
        return False


def _page_for(pages: list[Page], project: str, page: str | None, words: set[str], today: date) -> str:
    own = [p for p in pages if p.project == project and not (p.expires and p.expires <= today)]
    if page:
        page = page.removesuffix(".md")
        key = page if "/" in page or any(p.key == page for p in pages) else f"projects/{project}/{page}"
    elif own:
        key = max(own, key=lambda p: len(words & set().union(_terms(p.title), *(_terms(e) for _, e in p.entries)))).key
    else:
        key = f"projects/{project}/notes"
    if key == "INDEX" or any(not SLUG.fullmatch(part) for part in key.split("/")):
        raise ValueError(f"use a lowercase page name, not {page!r}")
    if any(p.key == key and p.expires and p.expires <= today for p in pages):
        raise ValueError(f"{key}.md has expired, so nobody would see the note; renew it or name another --page")
    return key


def add(root: Path, project: str, text: str, source: str, *, page: str | None = None, replace: int | None = None,
        title: str | None = None, today: date | None = None) -> str:
    """Save one dated note with its source and commit just that. Checked in full before anything changes."""
    today = today or date.today()
    text, source, title = (" ".join("".join(c if c.isprintable() else " " for c in s or "").split()) for s in (text, source, title))
    if not SLUG.fullmatch(project):
        raise ValueError(f"expected a lowercase project name, not {project!r}")
    if not text or not source:
        raise ValueError("a note needs its text and a source, such as a commit, a file or a test")
    if replace and not page:
        raise ValueError("--replace needs --page: say which page that line is on")
    bullet = f"{text} ({source}, {today})"
    if len(bullet) > MAX_BULLET:
        raise ValueError(f"{len(bullet) - MAX_BULLET} characters too long with its source; keep one lesson per note")
    if _SECRET.search(f"{bullet} {title}"):
        raise ValueError("that looks like a key or token; notes never hold secrets")
    git_dir = _git_dir(root)
    until, replaced, problem = time.monotonic() + LOCK_SECONDS, None, ""
    with _only_writer(git_dir or root):
        while time.monotonic() < until:
            base, branch = _at(root) if git_dir else ("", "")
            pages, words = load(root, today), _terms(text)
            key = _page_for(pages, project, page, words, today)
            old = {p.key: p for p in pages}.get(key)
            if replace and (old is None or replace not in dict(old.entries)):
                raise ValueError(f"{key}.md has no note on line {replace}")
            if replace and replaced not in (None, was := dict(old.entries)[replace]):
                raise ValueError(f"{key}.md was edited just now, and line {replace} is another note: {was}")
            replaced = was if replace else None
            for p in pages:
                for n, entry in p.entries if p.covers(project) else ():
                    known = _terms(entry)
                    if (p.key, n) != (key, replace) and len(words & known) >= 0.7 * min(len(words), len(known)):
                        raise ValueError(f"{p.key}.md:{n} already says much the same: {entry}\n"
                                         f"To update it, add --page {p.key} --replace {n}")
            names = [f"{key}.md"] if old else [f"{key}.md", "INDEX.md"]
            if git_dir and _wiki_git(root, "status", "--porcelain", "--untracked-files=all", "--", *names):
                raise ValueError(f"{' or '.join(names)} has uncommitted edits; commit those first")

            def current(name: str) -> str:  # as committed: line ends and all, and never someone's unsaved edit
                return (_raw_git(root, "cat-file", "blob", f"{base}:./{name}") if git_dir else (root / name).read_bytes()).decode("utf-8")

            if old:
                lines = current(names[0]).splitlines(keepends=True)
                end = "\r\n" if lines[0].endswith("\r\n") else "\n"
                while not lines[-1].strip():
                    lines.pop()
                line = replace or len(lines) + 1
                lines[-1] = lines[-1].rstrip("\r\n") + end
                lines[line - 1:line] = [f"- {bullet}{end}"]
                bodies = {names[0]: "".join(lines)}
            else:
                heading, line = title or key.rsplit("/", 1)[-1].replace("-", " ").replace("_", " ").capitalize(), 6
                bodies = {names[0]: f"# {heading}\n\nReviewed: {today}\nSource: {source}\n\n- {bullet}\n",
                          "INDEX.md": f"{current('INDEX.md').rstrip()}\n- [[{key}]] {heading}\n"}
            for name, body in bodies.items():
                if len(body.encode()) > MAX_BYTES:
                    raise ValueError(f"{name} is full; " + ("shorten it first" if name == "INDEX.md" else "add --page <a new name> to start another page"))
            load(root, today, {name.removesuffix(".md"): body.removeprefix("\ufeff") for name, body in bodies.items()})
            said = f"{key}.md:{line} - {bullet}\n"
            if not git_dir:
                for name, body in bodies.items():
                    atomic_write_text(root / name, body)
                return said + "saved; no git repo tracks this wiki"
            message = f"wiki: {'update' if replace else 'add'} a note in {key}"
            problem = _commit(root, base, branch, {name: body.encode() for name, body in bodies.items()}, message)
            if _is_in(root, _at(root)[1], names[0], bullet):  # even if git refused: someone's `commit -a` may have taken it along
                return said + "committed, not pushed"
            time.sleep(0.1)
    raise ValueError(f"nothing was saved, try again in a moment; {problem}")
