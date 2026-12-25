"""Copy a profile's T3 Code theme files into ~/.t3/userdata/themes."""

from __future__ import annotations

import filecmp
import shutil
from pathlib import Path

from open_centaur.fsutil import is_link
from open_centaur.report import Audit, status


def theme_dirs(profile_dir: Path | None, home: Path) -> tuple[Path, Path] | None:
    """(source, destination) when the profile ships a theme/ and T3 Code is installed."""
    userdata = home / ".t3" / "userdata"
    if profile_dir is None or not (profile_dir / "theme").is_dir() or not userdata.is_dir():
        return None
    return profile_dir / "theme", userdata / "themes"


def sync_theme(src_dir: Path, dst_dir: Path, check: bool = False) -> list[str]:
    """Install or audit each theme file. Returns the names of files that drifted (check mode)."""
    drifted = []
    for src in sorted(p for p in src_dir.iterdir() if p.is_file()):
        audit = Audit(check)
        dst = dst_dir / src.name
        if is_link(dst_dir) or is_link(dst):
            audit.problem("INVALID", f"Refusing linked theme destination: {dst}")
        elif check:
            if dst.is_file() and filecmp.cmp(src, dst, shallow=False):
                status("current", str(dst))
            else:
                audit.problem("OUTDATED", str(dst))
        else:
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            status("synced", str(dst))
        if audit.drifted:
            drifted.append(src.name)
    return drifted
