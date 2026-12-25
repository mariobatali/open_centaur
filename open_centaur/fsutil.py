"""Filesystem primitives shared by every installer: links, junctions, atomic writes."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from pathlib import Path


def is_link(path: Path) -> bool:
    """True for a symlink, a Windows directory junction, or any other reparse point."""
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction and isjunction(path):
        return True
    if os.name == "nt":
        try:
            attributes = os.lstat(path).st_file_attributes
        except FileNotFoundError:
            return False
        return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return False


def norm_path(p: Path | str) -> str:
    """Resolved, case-normalized path string, without the Windows \\\\?\\ prefix."""
    s = str(Path(p).resolve())
    if s.startswith("\\\\?\\"):
        s = s[4:]
    return os.path.normcase(s.rstrip("\\/"))


def read_link_target(path: Path) -> str | None:
    """Normalized target of a link; relative targets resolve against the link's parent."""
    try:
        raw = os.readlink(path)
    except OSError:
        return None
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return norm_path(path.parent / raw)


def create_dir_link(link_path: Path, target: Path) -> None:
    """Directory junction on Windows (no admin needed), symlink elsewhere."""
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"mklink /J failed for {link_path}: {res.stderr.strip() or res.stdout.strip()}")
    else:
        os.symlink(target, link_path, target_is_directory=True)


def unlink_non_recursive(path: Path) -> None:
    """Remove a symlink or Windows directory junction without touching its target."""
    if os.path.islink(path):
        path.unlink()
    elif is_link(path):
        os.rmdir(path)
    else:
        raise RuntimeError(
            f"Refusing to overwrite non-junction/non-symlink directory at {path}. Remove or move it manually first."
        )


def atomic_write_text(target: Path, text: str) -> None:
    """Write LF text via a sibling temp file and an atomic replace, keeping the old mode."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        staged.write_text(text, encoding="utf-8", newline="\n")
        if target.exists():
            os.chmod(staged, stat.S_IMODE(target.stat().st_mode))
        staged.replace(target)
    finally:
        if staged.exists():
            os.chmod(staged, 0o600)  # Windows won't delete a read-only file
            staged.unlink()
