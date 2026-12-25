"""OS-agnostic path, toolchain, and profile resolution."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def check_not_linked_worktree(repo_root: Path) -> None:
    """Block all machine-wide writes from a temporary checkout."""
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
        capture_output=True, text=True,
    )
    if result.returncode and not (repo_root / ".git").exists():
        return  # source archive without git metadata
    dirs = result.stdout.splitlines()
    if result.returncode or len(dirs) != 2:
        raise RuntimeError(f"Cannot verify primary checkout: {repo_root}")
    if Path(dirs[0]).resolve() != Path(dirs[1]).resolve():
        raise RuntimeError(f"Refusing global sync from a linked worktree ({repo_root}). Use the primary checkout.")


def get_repo_root() -> Path:
    """Return the root directory of this repository checkout."""
    return Path(__file__).resolve().parent.parent


def get_workspace_root(repo_root: Path | None = None) -> Path:
    """Return the parent workspace directory containing this checkout."""
    root = repo_root or get_repo_root()
    return root.resolve().parent


def get_toolchains_root(repo_root: Path | None = None) -> Path:
    """Resolve the toolchains directory from env override or ../_toolchains."""
    env_val = os.environ.get("CENTAUR_TOOLCHAINS_ROOT")
    if env_val:
        return Path(env_val).expanduser().resolve()
    return (get_workspace_root(repo_root) / "_toolchains").resolve()


def get_home() -> Path:
    """Return the current user's home directory."""
    return Path.home()


def detect_profile(
    explicit: str | None = None,
    repo_root: Path | None = None,
    home: Path | None = None,
) -> str:
    """Auto-detect the active machine profile.

    Precedence:
      1. explicit argument
      2. CENTAUR_PROFILE environment variable
      3. ~/.centaur_profile file (legacy ~/.centaur_t3_profile still read)
      4. Auto-detect: 'linux-server' on Linux if present,
         'example-windows' on Windows if present, else 'core'
    """
    if explicit and explicit.strip():
        return explicit.strip()

    env_profile = os.environ.get("CENTAUR_PROFILE", "").strip()
    if env_profile:
        return env_profile

    home_dir = home or get_home()
    for name in (".centaur_profile", ".centaur_t3_profile"):
        saved_file = home_dir / name
        if saved_file.is_file():
            saved = saved_file.read_text(encoding="utf-8").strip()
            if saved:
                return saved

    r_root = repo_root or get_repo_root()
    if sys.platform.startswith("linux"):
        if _find_profile("linux-server", repo_root=r_root) is not None:
            return "linux-server"
    if os.name == "nt" or sys.platform.startswith("win"):
        if _find_profile("example-windows", repo_root=r_root) is not None:
            return "example-windows"
    return "core"


def get_profile_dir(profile: str, repo_root: Path | None = None) -> Path | None:
    """Only the explicit core profile can omit its directory."""
    if profile == "core":
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", profile):
        raise ValueError(f"Invalid profile name: {profile!r}")
    found = _find_profile(profile, repo_root)
    if found is None:
        raise ValueError(f"Unknown profile {profile!r}. Use --profile core for portable rules only.")
    return found


def _find_profile(profile: str, repo_root: Path | None = None) -> Path | None:
    """Return the profile directory if it exists and is not 'core'.

    Lookup order:
      1. $CENTAUR_PROFILES_DIR/<profile> (if env var set)
      2. <repo_root>/profiles.local/<profile> (gitignored local overrides)
      3. <repo_root>/profiles/<profile> (built-in templates)
    """
    ext_dir = os.environ.get("CENTAUR_PROFILES_DIR", "").strip()
    if ext_dir:
        p_ext = Path(ext_dir).expanduser() / profile
        if p_ext.is_dir():
            return p_ext.resolve()
    r_root = repo_root or get_repo_root()
    p_local = r_root / "profiles.local" / profile
    if p_local.is_dir():
        return p_local
    p_dir = r_root / "profiles" / profile
    return p_dir if p_dir.is_dir() else None


def omp_installed(home: Path | None = None) -> bool:
    """Return True if oh-my-pi (~/.omp or `omp` binary) is present."""
    home_dir = home or get_home()
    if (home_dir / ".omp").exists():
        return True
    return shutil.which("omp") is not None


def join_rel(base: Path, raw: str) -> Path:
    """Join a manifest path written with / or \\ onto base; absolute paths pass through."""
    rel = raw.replace("\\", "/")
    if Path(rel).is_absolute():
        return Path(rel)
    return base.joinpath(*[part for part in rel.split("/") if part and part != "."])


def expand_home_path(raw: str, home: Path | None = None) -> Path:
    """Expand a leading ~/ or ~\\ against the given home directory."""
    if raw.startswith("~/") or raw.startswith("~\\"):
        return join_rel(home or get_home(), raw[2:])
    return Path(raw).expanduser()
