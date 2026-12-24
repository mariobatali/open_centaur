"""`core/routes.toml`: the model panel and the task table, checked before anyone uses them."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from centaur_style.paths import get_repo_root

SUPPORTED_RUNTIMES = ("tern", "t3")
T3_ROLES = frozenset({"implementation", "research", "review", "design", "test", "general"})


def load_routes(repo_root: Path | None = None) -> dict[str, Any]:
    """Load and validate `core/routes.toml`."""
    r_root = (repo_root or get_repo_root()).resolve()
    path = r_root / "core" / "routes.toml"
    if not path.is_file():
        raise FileNotFoundError(f"Missing routing registry: {path}")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    validate_routes(data)
    return data


def parse_ref(ref: str) -> tuple[str, str]:
    if ":" not in ref:
        raise ValueError(f"Invalid route entry {ref!r}; expected SLOT:effort")
    slot, effort = ref.split(":", 1)
    return slot.strip(), effort.strip()


def validate_routes(data: dict[str, Any]) -> None:
    """Ensure slots, efforts, tasks, runtime bindings, and retired-model bans are consistent."""
    slots = data.get("slots") or {}
    tasks = data.get("tasks") or {}
    retired = {str(m).lower() for m in data.get("retired") or ()}
    if not slots or not tasks:
        raise ValueError("routes.toml must define non-empty [slots] and [tasks]")

    for scope, limits in (("[quota]", data.get("quota") or {}), *((f"Task {t!r}", s) for t, s in tasks.items())):
        for key in ("session_max", "week_max"):
            if key in limits and not (isinstance(limits[key], (int, float)) and 0 < limits[key] <= 100):
                raise ValueError(f"{scope} {key} must be a percentage from 1 to 100")

    t3_slots: list[str] = []
    for sid, spec in slots.items():
        model = str(spec.get("model", "")).strip()
        if not model:
            raise ValueError(f"Slot {sid!r} missing model")
        if model.lower() in retired:
            raise ValueError(f"Slot {sid!r} references retired model {model!r}")
        efforts = list(spec.get("efforts") or ())
        if not efforts:
            raise ValueError(f"Slot {sid!r} missing efforts list")
        default_eff = spec.get("default_effort")
        if default_eff and default_eff not in efforts:
            raise ValueError(f"Slot {sid!r} default_effort {default_eff!r} not in {efforts}")
        t3_spec = spec.get("t3")
        if t3_spec is not None:
            t3_slots.append(sid)
            if not isinstance(t3_spec, dict):
                raise ValueError(f"Slot {sid!r} t3 binding must be a table")
            for field in ("provider", "model", "effort_key"):
                if not str(t3_spec.get(field, "")).strip():
                    raise ValueError(f"Slot {sid!r} t3 binding missing {field}")
            if "service_tier_key" in t3_spec and not str(t3_spec["service_tier_key"]).strip():
                raise ValueError(f"Slot {sid!r} t3 binding has empty service_tier_key")
            t3_model = str(t3_spec["model"]).strip()
            if t3_model.lower() in retired:
                raise ValueError(f"Slot {sid!r} t3 binding references retired model {t3_model!r}")

    if t3_slots and len(t3_slots) != len(slots):
        missing = [sid for sid in slots if sid not in t3_slots]
        raise ValueError(f"Incomplete t3 protocol bindings; missing [slots.<id>.t3] for: {', '.join(missing)}")

    for tid, tspec in tasks.items():
        t3_role = tspec.get("t3_role")
        if t3_role is not None and t3_role not in T3_ROLES:
            raise ValueError(f"Task {tid!r} has invalid t3_role {t3_role!r}; expected one of {sorted(T3_ROLES)}")
        if tspec.get("direct"):
            continue
        refs = list(tspec.get("chain") or ()) + list(tspec.get("parallel") or ())
        if tspec.get("synthesizer"):
            refs.append(tspec["synthesizer"])
        if not refs:
            raise ValueError(f"Task {tid!r} must define chain, parallel, or direct=true")
        for ref in refs:
            sid, effort = parse_ref(ref)
            if sid not in slots:
                raise ValueError(f"Task {tid!r} references unknown slot {sid!r}")
            allowed = set(slots[sid].get("efforts") or ())
            if effort not in allowed:
                raise ValueError(f"Task {tid!r} uses unsupported effort {effort!r} for slot {sid!r} ({sorted(allowed)})")


def panel(data: dict[str, Any]) -> dict[str, Any]:
    """The Tern-side panel as plain JSON, for tools that can't parse TOML."""
    models: dict[str, list[str]] = {}
    for spec in data["slots"].values():
        models.setdefault(str(spec["provider"]), []).append(str(spec["model"]))
    return {
        "models": models,
        "slots": {sid: f"{s['provider']}/{s['model']}" for sid, s in data["slots"].items()},
        "routes": {tid: list(t["chain"]) for tid, t in data["tasks"].items() if t.get("chain")},
    }
