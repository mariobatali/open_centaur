"""The model panel, read from open_centaur/core/routes.toml so model IDs live in one place.

If that file is missing or broken, delegates still start: Claude falls back to the CLI's own
`opus` alias, and Codex and agy to whatever model their CLI defaults to.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

# The slot each provider uses when a delegate names no model.
DEFAULT_SLOTS = {"claude": "opus", "codex": "astra", "agy": "helium"}
FALLBACK_MODELS = {"claude": "opus"}
FALLBACK_CONFIRM_EFFORTS = {"claude": ("xhigh", "max"), "codex": ("xhigh", "max", "ultra")}


def main_checkout(root: Path) -> tuple[Path, ...]:
    """The folders above the main checkout, when `root` is a linked worktree of it."""
    try:
        text = (root / ".git").read_text(encoding="utf-8")
    except OSError:  # a folder (this is the main checkout) or no git at all
        return ()
    if not text.startswith("gitdir:"):
        return ()
    # <main>/.git/worktrees/<name>, which git may write relative to the worktree.
    git_dir = (root / text.removeprefix("gitdir:").strip()).resolve()
    return tuple(git_dir.parents)


def _main_repo(root: Path) -> Path | None:
    """The main checkout `root` is a linked worktree of. None for a submodule, whose `.git` is a file too."""
    parents = main_checkout(root)
    if len(parents) >= 3 and parents[0].name == "worktrees" and parents[1].name == ".git":
        return parents[2]
    return None


def workspace_root(project_root: Path) -> Path:
    """Folder beside the repo for `.tern_worktrees` and `.tern_handoffs`.

    When nested inside `open_centaur/tern-orchestrator/`, step above the outer repo
    so neither folder lands inside git; standalone checkouts use `project_root.parent`.
    A linked worktree counts as its main checkout, or its delegates would nest
    `.tern_worktrees` inside `.tern_worktrees`.
    """
    parent = (_main_repo(project_root) or project_root).parent
    if outer := _main_repo(parent):
        return outer.parent
    if (parent / "core" / "routes.toml").is_file():
        return parent.parent
    return parent


def routes_path() -> Path | None:
    override = os.environ.get("CENTAUR_ROUTES")
    if override:
        return Path(override)
    here = Path(__file__).resolve()
    extra: list[Path] = []
    for idx in (2, 3):
        if len(here.parents) > idx:
            extra.extend(main_checkout(here.parents[idx]))
    # Nested in open_centaur (`<repo>/core/routes.toml`), or beside a sibling `open_centaur/` checkout.
    for folder in (*here.parents, *extra):
        for rel in (("core", "routes.toml"), ("open_centaur", "core", "routes.toml")):
            candidate = folder.joinpath(*rel)
            if candidate.is_file():
                return candidate
    return None


def load_slots(path: Path | None = None) -> dict[str, dict[str, str]]:
    """{slot: {"provider", "model"}}, or {} when the registry can't be read."""
    path = path or routes_path()
    if path is None:
        return {}
    try:
        slots = tomllib.loads(path.read_text(encoding="utf-8"))["slots"]
        return {
            str(name): {"provider": str(s["provider"]), "model": str(s["model"])}
            for name, s in slots.items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def load_confirm_efforts(path: Path | None = None) -> dict[str, tuple[str, ...]]:
    """{provider: efforts the owner must approve first}, or the fallback when the registry can't be read."""
    path = path or routes_path()
    if path is None:
        return dict(FALLBACK_CONFIRM_EFFORTS)
    found: dict[str, tuple[str, ...]] = {}
    try:
        for slot in tomllib.loads(path.read_text(encoding="utf-8"))["slots"].values():
            efforts = slot.get("confirm_efforts", [])
            if not isinstance(efforts, list):
                raise TypeError("confirm_efforts must be a list")
            name = str(slot["provider"])
            found[name] = tuple(dict.fromkeys([*found.get(name, ()), *map(str, efforts)]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return dict(FALLBACK_CONFIRM_EFFORTS)
    return {name: efforts for name, efforts in found.items() if efforts}


SLOTS = load_slots()
CONFIRM_EFFORTS = load_confirm_efforts()


def default_model(provider: str, slots: dict[str, dict[str, str]] | None = None) -> str | None:
    slot = (SLOTS if slots is None else slots).get(DEFAULT_SLOTS[provider])
    if slot is not None and slot["provider"] == provider:
        return slot["model"]
    return FALLBACK_MODELS.get(provider)


def models(provider: str, slots: dict[str, dict[str, str]] | None = None) -> tuple[str, ...]:
    found = [s["model"] for s in (SLOTS if slots is None else slots).values() if s["provider"] == provider]
    fallback = FALLBACK_MODELS.get(provider)
    return tuple(found) or ((fallback,) if fallback else ())


def describe() -> str:
    """`neon (agy/gemini-4-neon), helium (agy/gemini-helium), ...` for the server instructions."""
    if not SLOTS:
        return "the models orchestrator_capabilities recommends"
    return ", ".join(f"{name} ({s['provider']}/{s['model']})" for name, s in SLOTS.items())
