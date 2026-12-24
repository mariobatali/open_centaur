"""Compose core/FLOW.md + a profile overlay and install it into every provider's rules file."""

from __future__ import annotations

import json
import re
from pathlib import Path

from centaur_style import machine as machine_mod
from centaur_style.fsutil import atomic_write_text, is_link
from centaur_style.paths import (
    check_not_linked_worktree,
    detect_profile,
    get_home,
    get_profile_dir,
    get_repo_root,
    get_toolchains_root,
    get_workspace_root,
    omp_installed,
)
from centaur_style.report import Audit, status
from centaur_style.route_text import sync_flow_routes
from centaur_style.routes import load_routes, panel

MARKER = "CENTAUR"
# Older installs wrote these names; they are still recognized and replaced in place.
LEGACY_MARKERS = ("T3_FLOW", "CENTAUR_T3")
_NAMES = "|".join((*LEGACY_MARKERS, MARKER))
MARKER_PATTERN = re.compile(
    rf"<!--\s*({_NAMES}):BEGIN\b[^\r\n]*?-->.*?<!--\s*\1:END\s*-->",
    re.DOTALL,
)
MARKER_TOKEN = re.compile(rf"<!--\s*(?:{_NAMES}):(?:BEGIN|END)")


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def compose_rules(
    profile: str | None = None,
    repo_root: Path | None = None,
    home: Path | None = None,
    harness: str | None = None,
) -> tuple[str, str]:
    """Return (resolved_profile_name, full marker block) for core/FLOW.md + overlay.

    `overlay.<harness>.md` is added only for that harness, so rules for one tool
    don't cost every other tool's sessions.
    """
    r_root = (repo_root or get_repo_root()).resolve()
    prof = detect_profile(profile, repo_root=r_root, home=home or get_home())

    flow_path = r_root / "core" / "FLOW.md"
    if not flow_path.is_file():
        raise FileNotFoundError(f"Missing core rules file: {flow_path}")
    parts = [_read_lf(flow_path).rstrip()]
    prof_dir = get_profile_dir(prof, repo_root=r_root)
    for name in ("overlay.md", f"overlay.{harness}.md" if harness else None):
        if prof_dir is not None and name and (prof_dir / name).is_file():
            parts.append(_read_lf(prof_dir / name).rstrip())

    body = "\n\n".join(parts)
    if MARKER_TOKEN.search(body):
        raise ValueError("Unexpected rule markers inside core or overlay")
    variables = {
        "{{WORKSPACE_ROOT}}": str(get_workspace_root(r_root)),
        "{{TOOLCHAINS_ROOT}}": str(get_toolchains_root(r_root)),
        "{{PROFILE_DIR}}": str(prof_dir if prof_dir is not None else r_root / "core"),
    }
    for name, value in variables.items():
        body = body.replace(name, value)

    overlay_path = prof_dir / "overlay.md" if prof_dir is not None else None
    if overlay_path is not None and overlay_path.is_file():
        resolved_overlay = overlay_path.resolve()
        try:
            overlay_hint = resolved_overlay.relative_to(r_root).as_posix()
        except ValueError:
            overlay_hint = str(resolved_overlay)
        edit_hint = f"edit core/FLOW.md or {overlay_hint}"
    else:
        edit_hint = "edit core/FLOW.md"

    begin = (
        f"<!-- {MARKER}:BEGIN generated from centaur_style (profile: {prof}); "
        f"{edit_hint}, then run uv run centaur sync-rules -->"
    )
    return prof, f"{begin}\n{body}\n<!-- {MARKER}:END -->"


def get_rule_targets(home: Path | None = None) -> list[Path]:
    """Return the user-level rule files, including OMP when installed."""
    home_dir = home or get_home()
    targets = [
        home_dir / ".claude" / "CLAUDE.md",
        home_dir / ".gemini" / "GEMINI.md",
        home_dir / ".codex" / "AGENTS.md",
    ]
    if omp_installed(home_dir):
        targets.append(home_dir / ".omp" / "agent" / "AGENTS.md")
    return targets


def harness_of(target: Path) -> str | None:
    """`claude`, `gemini`, `codex` or `omp`, from the target's dot-folder in home."""
    known = (".claude", ".gemini", ".codex", ".omp")
    return next((part[1:] for part in reversed(target.parts) if part in known), None)


def apply_marker_block(existing: str, block: str) -> str:
    """Replace the one existing marker block (current or legacy name), or append cleanly."""
    normalized = existing.replace("\r\n", "\n")
    if MARKER_TOKEN.search(normalized):
        if len(MARKER_TOKEN.findall(normalized)) != 2 or not MARKER_PATTERN.search(normalized):
            raise ValueError("Malformed or duplicate rule markers")
        return MARKER_PATTERN.sub(lambda _m: block, normalized)
    if normalized.strip():
        return normalized.rstrip() + "\n\n" + block + "\n"
    return block + "\n"


def _generated_files(prof: str, r_root: Path, home: Path | None) -> list[tuple[Path, str]]:
    """Files other tools read, rendered from core/routes.toml and the profile's machine.json."""
    if not (r_root / "core" / "routes.toml").is_file():
        return []
    routes = load_routes(r_root)
    out = []
    machine = machine_mod.load_machine(get_profile_dir(prof, repo_root=r_root))
    if machine is not None:
        rendered = machine_mod.render_generated(machine, routes, get_workspace_root(r_root))
        out += [(path, wanted) for path, _, wanted in rendered]
    # OMP extensions can't parse TOML, so give them the panel as JSON beside their rules file.
    out += [
        (target.parent / "centaur-panel.json", json.dumps(panel(routes), indent=2) + "\n")
        for target in get_rule_targets(home=home)
        if harness_of(target) == "omp"
    ]
    return out


def sync_rules(
    check: bool = False,
    profile: str | None = None,
    repo_root: Path | None = None,
    home: Path | None = None,
    guard_worktree: bool = True,
) -> int:
    """Install or check composed rules. Returns 1 only when check=True finds drift.

    Every target is validated before the first write, so one corrupt file never
    leaves the others half-updated.
    """
    r_root = (repo_root or get_repo_root()).resolve()
    if guard_worktree and not check:
        check_not_linked_worktree(r_root)
    routes_drifted = sync_flow_routes(r_root, check=check)
    prof, _ = compose_rules(profile=profile, repo_root=r_root, home=home)

    changes = []
    for target, new in _generated_files(prof, r_root, home):
        old = _read_lf(target) if target.is_file() else ""
        if new == old:
            status("current", str(target))
        else:
            changes.append((target, new))
    for target in get_rule_targets(home=home):
        _, block = compose_rules(profile=profile, repo_root=r_root, home=home, harness=harness_of(target))
        if is_link(target) or (target.exists() and not target.is_file()):
            raise ValueError(f"Expected regular rules file: {target}")
        old = _read_lf(target) if target.is_file() else ""
        try:
            new = apply_marker_block(old, block)
        except ValueError as exc:
            raise ValueError(f"{target}: {exc}") from exc
        if new == old:
            status("current", f"{target} (profile: {prof})")
        else:
            changes.append((target, new))

    audit = Audit(check)
    if routes_drifted:
        if check:
            audit.problem("OUTDATED", f"{r_root / 'core' / 'FLOW.md'} (routes table out of sync with core/routes.toml)")
        else:
            status("updated", f"{r_root / 'core' / 'FLOW.md'} (from core/routes.toml)")
    for target, new in changes:
        if check:
            audit.problem("OUTDATED", f"{target} (profile: {prof})")
            continue
        atomic_write_text(target, new)
        status("updated", f"{target} (profile: {prof})")
    return audit.exit_code()
