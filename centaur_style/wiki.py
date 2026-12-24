"""Read-only, profile-local Markdown memory. No index files or model calls."""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from centaur_style.fsutil import is_link

LINK = re.compile(r"\[\[([^\[\]\n]+)\]\]")
SLUG = re.compile(r"[a-z0-9][a-z0-9_.-]*")
MAX_BYTES = 8192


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
    if max(len(text) for _, text in entries) > 480 or len(meta["Source"]) > 160 or len(lines[0]) > 100:
        raise ValueError("limit bullets to 480 characters, Source to 160 and heading to 100")
    reviewed = date.fromisoformat(meta["Reviewed"])
    expires = date.fromisoformat(meta["Expires"]) if "Expires" in meta else None
    if reviewed > today or (expires and expires <= reviewed):
        raise ValueError("review cannot be in the future and must precede expiry")
    return Page(key, lines[0][2:].strip(), meta["Source"], reviewed, expires, entries)


def load(root: Path, today: date | None = None) -> list[Page]:
    if not root.is_dir() or is_link(root):
        raise ValueError(f"expected a wiki directory: {root}")
    pages = []
    links = {}
    errors = []
    for path in _files(root):
        key = path.relative_to(root).with_suffix("").as_posix()
        body = path.read_text(encoding="utf-8-sig")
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


def lint(root: Path) -> int:
    pages = load(root)
    expired = [page.key for page in pages if page.expires and page.expires <= date.today()]
    print(f"Wiki: {len(pages)} pages, {len(expired)} expired ({root})")
    for key in expired:
        print(f"EXPIRED   {key}.md")
    return int(bool(expired))


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", LINK.sub("", text).casefold())) - {
        "a", "an", "and", "are", "do", "does", "for", "how", "in", "is", "of", "on", "the", "to", "what", "why",
    }


def brief(root: Path, project: str | None, query: str, limit: int = 5, today: date | None = None) -> str:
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
            citation = f"{page.key}.md:{n} | {page.reviewed} | {page.source}"
            hits.append((-score, page.project is None, page.key, n, f"- {text}\n  [{citation}]"))
    results = [row[-1] for row in sorted(hits)[:limit]]
    return "\n".join([header, *(results or ["No matching evidence."])])
