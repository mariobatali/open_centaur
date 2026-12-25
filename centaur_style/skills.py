"""Install, update, or verify the skills listed in core/skills.json."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path, PureWindowsPath

from centaur_style.fsutil import create_dir_link, is_link, norm_path, read_link_target, unlink_non_recursive
from centaur_style.paths import (
    check_not_linked_worktree,
    expand_home_path,
    get_home,
    get_repo_root,
    get_toolchains_root,
    join_rel,
    omp_installed,
)
from centaur_style.report import Audit, status

SCHEMA_VERSION = 4
DEFAULT_OMP_TARGET = "~/.omp/agent/skills"
FRONTMATTER_NAME_RE = re.compile(r'^name:\s*"?([^"\r\n]+)"?\s*$', re.MULTILINE)


def _unsafe_relative(raw: object) -> bool:
    return (not isinstance(raw, str) or ":" in raw or bool(PureWindowsPath(raw).anchor)
            or ".." in PureWindowsPath(raw).parts)


def _validate_manifest(manifest: dict) -> None:
    """Reject an empty or ambiguous install plan before touching any links."""
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(f"Expected skill manifest schemaVersion {SCHEMA_VERSION}")
    targets = manifest.get("targets")
    entries = manifest.get("skills")
    if not isinstance(targets, list) or not targets or not isinstance(entries, list) or not entries:
        raise ValueError("Manifest needs nonempty targets and skills lists")
    for target in [*targets, manifest.get("ompTarget") or DEFAULT_OMP_TARGET]:
        if (not isinstance(target, str) or not target.startswith("~/") or ":" in target
                or len(PureWindowsPath(target).parts) < 2 or ".." in PureWindowsPath(target).parts):
            raise ValueError(f"Invalid skill target: {target!r}")
    seen = set()
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name) or name in seen:
            raise ValueError(f"Invalid or duplicate skill: {name!r}")
        seen.add(name)
        kind = entry.get("type", "git")
        if kind not in ("local", "git"):
            raise ValueError(f"Invalid skill type for {name}")
        for field in ("localPath",) if kind == "local" else ("repo", "branch", "repoDir"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise ValueError(f"Missing {field} for {name}")
        for field in ("localPath", "repoDir", "subpath"):
            if _unsafe_relative(entry.get(field, ".")):
                raise ValueError(f"Invalid {field} for {name}")


def read_manifest(repo_root: Path) -> dict:
    manifest = json.loads((repo_root / "core" / "skills.json").read_text(encoding="utf-8"))
    _validate_manifest(manifest)
    return manifest


def _repos_root(manifest: dict, repo_root: Path) -> Path:
    if os.environ.get("CENTAUR_TOOLCHAINS_ROOT"):
        return (get_toolchains_root(repo_root) / "skills" / "_repos").resolve()
    return join_rel(repo_root, str(manifest.get("reposRoot", "../_toolchains/skills/_repos"))).resolve()


def _target_roots(manifest: dict, home: Path) -> list[Path]:
    roots = [expand_home_path(t, home) for t in manifest["targets"]]
    omp_target = manifest.get("ompTarget", DEFAULT_OMP_TARGET)
    if omp_target and omp_installed(home):
        roots.append(expand_home_path(omp_target, home))
    return roots


def _git(args: list[str], name: str, action: str) -> None:
    res = subprocess.run(["git", *args], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"git {action} failed for {name}: {res.stderr.strip()}")


def _skill_source(skill: dict, repo_root: Path, repos_root: Path, audit: Audit, update: bool) -> Path | None:
    """Locate (cloning or pulling a git skill when installing) the folder that holds SKILL.md."""
    name = skill["name"]
    if skill.get("type", "git") == "local":
        src = join_rel(repo_root, skill["localPath"])
        if not src.is_dir():
            audit.problem("MISSING", f"local skill {name} -> {src}", FileNotFoundError)
            return None
        return src

    repo_path = repos_root / skill["repoDir"]
    if not repo_path.exists():
        if audit.check:
            audit.problem("MISSING", f"repo {name} -> {repo_path}")
            return None
        status("cloning", f"{name} ({skill['repo']})...")
        _git(["clone", "--depth", "1", "--branch", skill["branch"], skill["repo"], str(repo_path)], name, "clone")
    elif update and not audit.check:
        status("updating", f"{name}...")
        _git(["-C", str(repo_path), "pull", "--ff-only"], name, "pull")
    return join_rel(repo_path, skill.get("subpath", "."))


def _declares_name(src: Path, name: str, audit: Audit) -> bool:
    """SKILL.md must exist and its frontmatter name must match the manifest."""
    skill_md = src / "SKILL.md"
    if not skill_md.is_file():
        audit.problem("INVALID", f"missing SKILL.md at {src}", FileNotFoundError)
        return False
    head = "\n".join(skill_md.read_text(encoding="utf-8").splitlines()[:20])
    match = FRONTMATTER_NAME_RE.search(head)
    if not match:
        audit.problem("INVALID", f"missing skill name in {skill_md}")
        return False
    declared = match.group(1).strip()
    if declared != name:
        audit.problem("MISMATCH", f"{skill_md} declares name '{declared}', manifest expects '{name}'")
        return False
    return True


def _link(link_path: Path, src: Path, audit: Audit) -> None:
    """Point link_path at src, replacing only an existing link (never a real folder)."""
    expected = norm_path(src)
    if link_path.exists() or is_link(link_path):
        current = read_link_target(link_path) if is_link(link_path) else ""
        if current == expected:
            status("current", str(link_path))
            return
        if audit.check:
            audit.problem("DRIFT", f"{link_path} (points to '{current}', expected '{expected}')")
            return
        unlink_non_recursive(link_path)
    elif audit.check:
        audit.problem("MISSING", str(link_path))
        return
    link_path.parent.mkdir(parents=True, exist_ok=True)
    create_dir_link(link_path, src.resolve())
    status("linked", f"{link_path} -> {src.resolve()}")


def _unlink_retired(root: Path, names: set[str], local_root: Path, audit: Audit) -> None:
    """Remove links into this repo's skills folder for skills the manifest no longer has. Anything else is left alone."""
    if not root.is_dir():
        return
    for link in sorted(root.iterdir()):
        if link.name in names or not is_link(link):
            continue
        target = read_link_target(link)
        if not target or norm_path(Path(target).parent) != norm_path(local_root):
            continue
        if audit.check:
            audit.problem("RETIRED", f"{link} (no longer in core/skills.json)")
            continue
        unlink_non_recursive(link)
        status("unlinked", f"{link} (no longer in core/skills.json)")


def sync_skills(
    check: bool = False,
    update: bool = False,
    repo_root: Path | None = None,
    home: Path | None = None,
    guard_worktree: bool = True,
) -> int:
    """Install, update, or verify all skills. Returns 1 only when check=True finds drift."""
    r_root = (repo_root or get_repo_root()).resolve()
    home_dir = home or get_home()
    audit = Audit(check)

    if guard_worktree:
        try:
            check_not_linked_worktree(r_root)
        except FileNotFoundError:
            if not check:
                raise
            audit.problem("MISSING", "git not found on PATH (cannot verify skill checkout)")

    manifest = read_manifest(r_root)
    repos_root = _repos_root(manifest, r_root)
    target_roots = _target_roots(manifest, home_dir)
    if not check:
        repos_root.mkdir(parents=True, exist_ok=True)

    for skill in manifest["skills"]:
        src = _skill_source(skill, r_root, repos_root, audit, update)
        if src is None or not _declares_name(src, skill["name"], audit):
            continue
        for root in target_roots:
            _link(root / skill["name"], src, audit)
    names = {skill["name"] for skill in manifest["skills"]}
    for root in target_roots:
        _unlink_retired(root, names, r_root / "skills", audit)
    return audit.exit_code()
