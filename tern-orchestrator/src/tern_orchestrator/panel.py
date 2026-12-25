"""The model panel, read from centaur_style/core/routes.toml so model IDs live in one place.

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


def workspace_root(project_root: Path) -> Path:
    """Folder beside the repo for `.tern_worktrees` and `.tern_handoffs`.

    When nested inside `open_centaur/tern-orchestrator/`, step above the outer repo
    so neither folder lands inside git; standalone checkouts use `project_root.parent`.
    """
    parent = project_root.parent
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
    # Nested in open_centaur (`<repo>/core/routes.toml`), or beside a sibling `centaur_style/` checkout.
    for folder in (*here.parents, *extra):
        for rel in (("core", "routes.toml"), ("centaur_style", "core", "routes.toml")):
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


SLOTS = load_slots()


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
