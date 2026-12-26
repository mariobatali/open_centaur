"""Machine facts kept once in the profile's machine.json: repos, probes, generated blocks.

{
  "quota_command": ["my-probe", "--json"],
  "agents_command": ["my-other-probe", "--json"],
  "closed_worktrees": ".closed_worktrees",
  "repos": [{"name": "app", "path": "app", "branch": "main", "push": "auto", "notes": "..."}],
  "generated": {"docs/MACHINE.md": "repos", "tools/conductor.md": "tern-rows"}
}

Paths are relative to the workspace root (the folder that holds this checkout).
`repos` is an explicit allowlist for the workspace-wide `centaur status` overview, generated repo
tables, and `push` policies: "auto" (private, back it up), "ask" (public) or "never". Per-project
delegate `NOTES:` in `tern-orchestrator` and direct `centaur status <dir>` / `centaur brief --repo <dir>`
work automatically on any repo without being listed here.
`agents_command` tells `centaur status` who is at work in apps it can't read itself (format: `agents.py`).
Worktrees under `closed_worktrees` are finished, so the board only counts them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from open_centaur.paths import join_rel
from open_centaur.routes import parse_ref

PUSH_POLICIES = ("auto", "ask", "never")
BLOCK = re.compile(
    r"(?P<begin><!--\s*GENERATED:BEGIN (?P<kind>[a-z-]+)\b[^\r\n]*?-->\n).*?(?P<end><!--\s*GENERATED:END\s*-->)",
    re.DOTALL,
)


def load_machine(profile_dir: Path | None) -> dict[str, Any] | None:
    """Read and validate machine.json, or None when the profile has none."""
    path = profile_dir / "machine.json" if profile_dir is not None else None
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    seen: set[str] = set()
    for repo in data.get("repos") or ():
        for field in ("name", "path", "branch", "push"):
            if not str(repo.get(field, "")).strip():
                raise ValueError(f"{path}: repo {repo.get('name', '?')!r} is missing {field!r}")
        if repo["push"] not in PUSH_POLICIES:
            raise ValueError(f"{path}: repo {repo['name']!r} has push={repo['push']!r}; use one of {PUSH_POLICIES}")
        if repo["name"] in seen:
            raise ValueError(f"{path}: repo {repo['name']!r} is listed twice")
        seen.add(repo["name"])
    for key in ("quota_command", "agents_command"):
        command = data.get(key)
        if command is not None and not (isinstance(command, list) and command and all(isinstance(c, str) for c in command)):
            raise ValueError(f"{path}: {key} must be a non-empty list of strings")
    if not isinstance(data.get("closed_worktrees", ""), str):
        raise ValueError(f"{path}: closed_worktrees must be a folder")
    for target, kind in (data.get("generated") or {}).items():
        if kind not in RENDERERS:
            raise ValueError(f"{path}: {target} asks for unknown block {kind!r}; use one of {sorted(RENDERERS)}")
    return data


def _render_repos(machine: dict[str, Any], routes: dict[str, Any]) -> str:
    push = {"auto": "private, push freely", "ask": "**PUBLIC**, ask before pushing", "never": "never push"}
    lines = ["| Project | Path | Active branch | Remote | Notes |", "|---|---|---|---|---|"]
    for r in machine.get("repos") or ():
        remote = f"`{r['remote']}` ({push[r['push']]})" if r.get("remote") else push[r["push"]]
        lines.append(f"| `{r['name']}` | `{r['path']}` | `{r['branch']}` | {remote} | {r.get('notes', '')} |")
    return "\n".join(lines)


def _render_tern_rows(machine: dict[str, Any], routes: dict[str, Any]) -> str:
    """One `delegate_spawn` argument line per task, for a conductor too small to read a table."""
    lines = []
    for tid, task in routes["tasks"].items():
        if not task.get("chain"):
            continue
        sid, effort = parse_ref(task["chain"][0])
        slot = routes["slots"][sid]
        tree = "--worktree" if task.get("worktree") else "--no-worktree"
        label = task["label"] + (", judge ≠ author" if task.get("cross_family") else "")
        lines.append(
            f"   - `{tid}` ({label}): `--provider {slot['provider']} --model {slot['model']} "
            f"--effort {effort} --access {task['access']} {tree}`"
        )
    return "\n".join(lines)


RENDERERS = {"repos": _render_repos, "tern-rows": _render_tern_rows}


def render_generated(
    machine: dict[str, Any], routes: dict[str, Any], workspace_root: Path
) -> list[tuple[Path, str, str]]:
    """Return (path, current text, wanted text) for every file with a generated block."""
    out = []
    for raw, kind in (machine.get("generated") or {}).items():
        path = join_rel(workspace_root, raw)
        if not path.is_file():
            raise ValueError(f"machine.json: generated file not found: {path}")
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        blocks = [m for m in BLOCK.finditer(text) if m["kind"] == kind]
        if len(blocks) != 1:
            raise ValueError(f"{path}: expected one GENERATED:BEGIN {kind} block, found {len(blocks)}")
        body = RENDERERS[kind](machine, routes)
        m = blocks[0]
        out.append((path, text, text[: m.start()] + m["begin"] + body + "\n" + m["end"] + text[m.end():]))
    return out
