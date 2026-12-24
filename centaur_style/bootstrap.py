"""One-command install and read-only audit across rules, skills, theme and wiki."""

from __future__ import annotations

import shutil
from pathlib import Path

from centaur_style import board, machine, rules, skills, theme, wiki
from centaur_style.paths import detect_profile, get_home, get_profile_dir, get_repo_root, get_workspace_root
from centaur_style.sys1 import ollama_available


def _step(title: str) -> None:
    print(f"\n==> {title}")


def run_bootstrap(
    check: bool = False,
    profile: str | None = None,
    repo_root: Path | None = None,
    home: Path | None = None,
) -> int:
    """Install (check=False) or audit (check=True) the whole setup. Returns 1 on any issue."""
    r_root = (repo_root or get_repo_root()).resolve()
    home_dir = home or get_home()
    prof = detect_profile(profile, repo_root=r_root, home=home_dir)
    prof_dir = get_profile_dir(prof, repo_root=r_root)
    issues: list[str] = []

    _step(f"Checking prerequisites (profile: {prof})")
    has_git, has_uv = (shutil.which(tool) is not None for tool in ("git", "uv"))
    print(f"  git: {'OK' if has_git else 'missing'} | uv: {'OK' if has_uv else 'missing'}")
    if not has_git:
        if not check:
            raise RuntimeError("Required tool 'git' not found on PATH.")
        issues.append("git missing")
    if not has_uv:
        issues.append("uv missing")

    # Validate inputs before the first global write. Audits continue across failures.
    if not check:
        skills.read_manifest(r_root)
    try:
        wiki_root = wiki.configured_root(prof_dir)
        if wiki_root is not None:
            _step("Private Markdown wiki")
            if wiki.lint(wiki_root, board.folders(machine.load_machine(prof_dir), get_workspace_root(r_root))):
                issues.append("wiki needs review")
    except (OSError, ValueError) as exc:
        print(f"INVALID   {exc}")
        issues.append("invalid wiki")
    if issues and not check:
        print(f"Bootstrap stopped before sync: {', '.join(issues)}")
        return 1

    def run_step(label: str, operation, **kwargs) -> None:
        try:
            if operation(check=check, **kwargs):
                issues.append(label)
        except (ValueError, RuntimeError, OSError) as exc:
            if not check:
                raise
            print(f"INVALID   {exc}")
            issues.append(label)

    _step("Global rules (Gemini / Claude / Codex / OMP)")
    run_step("global rules drift", rules.sync_rules, profile=prof, repo_root=r_root, home=home_dir)

    _step("Global skills (all installed providers)")
    run_step("skills drift", skills.sync_skills, repo_root=r_root, home=home_dir)

    dirs = theme.theme_dirs(prof_dir, home_dir)
    if dirs is None:
        _step("T3 Code theme assets (skipped: no profile theme or ~/.t3/userdata)")
    else:
        _step(f"T3 Code theme assets ({dirs[1]})")
        issues.extend(f"theme asset {name}" for name in theme.sync_theme(*dirs, check=check))

    print(f"\nOllama (optional for sys1): {'available' if ollama_available() else 'unavailable'}")

    print()
    if issues:
        print(f"Bootstrap check found issues: {', '.join(issues)}")
        return 1
    print("==> All checks passed. Instance is fully synced." if check else "==> Bootstrap complete!")
    return 0
