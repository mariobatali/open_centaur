"""Executable routing policy and Markdown renderer backed by `core/routes.toml`."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from centaur_style.paths import get_repo_root

ROUTES_BEGIN = "<!-- ROUTES:BEGIN generated from core/routes.toml -->"
ROUTES_END = "<!-- ROUTES:END -->"
ROUTES_PATTERN = re.compile(
    r"<!--\s*ROUTES:BEGIN\b[^\r\n]*?-->.*?<!--\s*ROUTES:END\s*-->",
    re.DOTALL,
)


def load_routes(repo_root: Path | None = None) -> dict[str, Any]:
    """Load and validate `core/routes.toml`."""
    r_root = (repo_root or get_repo_root()).resolve()
    path = r_root / "core" / "routes.toml"
    if not path.is_file():
        raise FileNotFoundError(f"Missing routing registry: {path}")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    validate_routes(data)
    return data


def _parse_ref(ref: str) -> tuple[str, str]:
    if ":" not in ref:
        raise ValueError(f"Invalid route entry {ref!r}; expected SLOT:effort")
    slot, effort = ref.split(":", 1)
    return slot.strip(), effort.strip()


def validate_routes(data: dict[str, Any]) -> None:
    """Ensure slots, efforts, tasks, and retired-model bans are consistent."""
    slots = data.get("slots") or {}
    tasks = data.get("tasks") or {}
    retired = {str(m).lower() for m in data.get("retired") or ()}
    if not slots or not tasks:
        raise ValueError("routes.toml must define non-empty [slots] and [tasks]")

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

    for tid, tspec in tasks.items():
        if tspec.get("direct"):
            continue
        refs = list(tspec.get("chain") or ()) + list(tspec.get("parallel") or ())
        if tspec.get("synthesizer"):
            refs.append(tspec["synthesizer"])
        if not refs:
            raise ValueError(f"Task {tid!r} must define chain, parallel, or direct=true")
        for ref in refs:
            sid, effort = _parse_ref(ref)
            if sid not in slots:
                raise ValueError(f"Task {tid!r} references unknown slot {sid!r}")
            allowed = set(slots[sid].get("efforts") or ())
            if effort not in allowed:
                raise ValueError(f"Task {tid!r} uses unsupported effort {effort!r} for slot {sid!r} ({sorted(allowed)})")


def _slot_supports_effort(
    sid: str,
    spec: dict[str, Any],
    effort: str,
    available_efforts: dict[str, set[str] | list[str] | tuple[str, ...]] | None,
) -> bool:
    if available_efforts is not None and sid in available_efforts:
        return effort in set(available_efforts[sid])
    return effort in set(spec.get("efforts") or ())


def _build_dispatch(sid: str, spec: dict[str, Any], effort: str, tspec: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "slot": sid,
        "provider": spec["provider"],
        "family": spec["family"],
        "model": spec["model"],
        "effort": effort,
        "access": tspec.get("access", "read"),
        "worktree": bool(tspec.get("worktree", False)),
    }
    if spec.get("service_tier"):
        out["service_tier"] = spec["service_tier"]
    return out


def resolve_route(
    task: str,
    *,
    author_family: str | None = None,
    unavailable: tuple[str, ...] | list[str] | set[str] = (),
    available_efforts: dict[str, set[str] | list[str] | tuple[str, ...]] | None = None,
    requested_effort: str | None = None,
    dense: bool = False,
    allow_same_family_isolated: bool = False,
    routes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically resolve a task to validated dispatch arguments, CONFIRM, or BLOCKED."""
    data = routes if routes is not None else load_routes()
    validate_routes(data)
    slots: dict[str, dict[str, Any]] = data["slots"]
    tasks: dict[str, dict[str, Any]] = data["tasks"]

    if task not in tasks:
        return {"status": "blocked", "task": task, "reason": f"unknown task {task!r}; default to 'plan'"}

    tspec = tasks[task]
    if tspec.get("direct"):
        return {"status": "direct", "task": task, "reason": "handle directly without spawning delegates"}

    unavail = {u.strip().lower() for u in unavailable if u and u.strip()}
    author_fam = author_family.strip().lower() if author_family else None

    def _is_unavail(sid: str, spec: dict[str, Any]) -> bool:
        return (
            sid.lower() in unavail
            or spec["provider"].lower() in unavail
            or spec["family"].lower() in unavail
        )

    # Parallel multi-explorer task (e.g. ams-debate)
    if tspec.get("parallel"):
        delegates = []
        for ref in tspec["parallel"]:
            sid, eff = _parse_ref(ref)
            spec = slots[sid]
            eff = requested_effort or eff
            if eff in set(spec.get("confirm_efforts") or ()):
                return {
                    "status": "confirm",
                    "task": task,
                    "slot": sid,
                    "model": spec["model"],
                    "effort": eff,
                    "reason": f"{spec['provider']}/{spec['model']} effort={eff!r} requires owner headroom confirmation",
                }
            if _is_unavail(sid, spec):
                continue
            if not _slot_supports_effort(sid, spec, eff, available_efforts):
                continue
            delegates.append(_build_dispatch(sid, spec, eff, tspec))
        if not delegates:
            return {"status": "blocked", "task": task, "reason": "no eligible explorers available"}
        synth_ref = tspec.get("synthesizer")
        synth = None
        if synth_ref:
            s_id, s_eff = _parse_ref(synth_ref)
            s_spec = slots[s_id]
            if not _is_unavail(s_id, s_spec) and _slot_supports_effort(s_id, s_spec, s_eff, available_efforts):
                synth = _build_dispatch(s_id, s_spec, s_eff, tspec)
        return {"status": "ok", "task": task, "delegates": delegates, "synthesizer": synth}

    # Ordered primary -> fallback chain
    cross_family = bool(tspec.get("cross_family", False))
    chain = list(tspec.get("chain") or ())

    # Hard confirmation gate if an explicit high-cost effort was requested
    if requested_effort:
        for ref in chain:
            sid, _ = _parse_ref(ref)
            spec = slots[sid]
            if _is_unavail(sid, spec):
                continue
            if requested_effort in set(spec.get("confirm_efforts") or ()):
                return {
                    "status": "confirm",
                    "task": task,
                    "slot": sid,
                    "provider": spec["provider"],
                    "model": spec["model"],
                    "effort": requested_effort,
                    "reason": f"{spec['provider']}/{spec['model']} effort={requested_effort!r} requires owner confirmation first",
                }
            break

    same_family_candidates: list[tuple[int, str, dict[str, Any], str]] = []
    for idx, ref in enumerate(chain):
        sid, base_eff = _parse_ref(ref)
        spec = slots[sid]
        eff = requested_effort or (tspec.get("dense_effort") if dense and tspec.get("dense_effort") else base_eff)
        if sid in unavail or spec["provider"] in unavail or spec["family"] in unavail:
            continue
        if not _slot_supports_effort(sid, spec, eff, available_efforts):
            continue
        if cross_family and author_fam and spec["family"].lower() == author_fam:
            same_family_candidates.append((idx, sid, spec, eff))
            continue
        res = _build_dispatch(sid, spec, eff, tspec)
        res.update({"status": "ok", "task": task, "fallback_used": idx > 0})
        return res

    if cross_family and allow_same_family_isolated and same_family_candidates:
        idx, sid, spec, eff = same_family_candidates[0]
        res = _build_dispatch(sid, spec, eff, tspec)
        res.update({"status": "ok", "task": task, "fallback_used": True, "same_family_isolated": True})
        return res

    return {"status": "blocked", "task": task, "reason": f"no eligible slot with supported effort for task {task!r}"}


def render_flow_section(data: dict[str, Any]) -> str:
    """Render the compact Models + Deterministic Delegation Playbook block for core/FLOW.md."""
    slots: dict[str, dict[str, Any]] = data["slots"]
    tasks: dict[str, dict[str, Any]] = data["tasks"]

    def fmt_ref(ref: str) -> str:
        sid, eff = _parse_ref(ref)
        return f"`{sid}` {eff}"

    bindings = " · ".join(
        f"**`{sid}`**=`{s['provider']}/{s['model']}`" for sid, s in slots.items()
    )
    lines = [
        ROUTES_BEGIN,
        f"Registry (`core/routes.toml` · `uv run centaur route <task>`): {bindings}",
        "",
        "| Task | Primary → fallback | Access / WT |",
        "|---|---|---|",
    ]
    for tid, t in tasks.items():
        if t.get("direct"):
            route_str = "Lead directly (no delegate)"
            acc_str = "—"
        elif t.get("parallel"):
            par = " + ".join(fmt_ref(r) for r in t["parallel"])
            syn = f", synth {fmt_ref(t['synthesizer'])}" if t.get("synthesizer") else ""
            route_str = f"Isolated {par}{syn}"
            acc_str = f"`{t['access']}` / `false`"
        else:
            route_str = " → ".join(fmt_ref(r) for r in t["chain"])
            if t.get("cross_family"):
                route_str += " *(≠ author)*"
            if t.get("dense_effort"):
                route_str += f" *(`{t['dense_effort']}` dense)*"
            wt = "true" if t.get("worktree") else "false"
            acc_str = f"`{t['access']}` / `{wt}`"
        lines.append(f"| **{tid}** — {t['label']} | {route_str} | {acc_str} |")

    lines.append(ROUTES_END)
    return "\n".join(lines)


def sync_flow_routes(repo_root: Path | None = None, *, check: bool = False) -> bool:
    """Update or check the rendered ROUTES block inside `core/FLOW.md`. Returns True if changed/outdated."""
    r_root = (repo_root or get_repo_root()).resolve()
    routes_path = r_root / "core" / "routes.toml"
    flow_path = r_root / "core" / "FLOW.md"
    if not routes_path.is_file() or not flow_path.is_file():
        return False
    raw = flow_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if not ROUTES_PATTERN.search(raw):
        return False
    rendered = render_flow_section(load_routes(r_root))
    updated = ROUTES_PATTERN.sub(lambda _m: rendered, raw, count=1)
    if updated == raw:
        return False
    if not check:
        flow_path.write_text(updated, encoding="utf-8", newline="\n")
    return True


def format_cli_route(res: dict[str, Any], *, as_json: bool = False) -> str:
    if as_json:
        return json.dumps(res, indent=2)
    st = res["status"]
    if st == "direct":
        return f"DIRECT ({res['task']}): {res['reason']}"
    if st in {"confirm", "blocked"}:
        return f"{st.upper()} ({res['task']}): {res['reason']}"
    if "delegates" in res:
        parts = [f"{d['provider']}/{d['model']} ({d['effort']}, {d['access']}, wt={d['worktree']})" for d in res["delegates"]]
        syn = res.get("synthesizer")
        syn_s = f" -> synth {syn['provider']}/{syn['model']} ({syn['effort']})" if syn else ""
        return f"OK ({res['task']}): " + " + ".join(parts) + syn_s
    tier = f", tier={res['service_tier']}" if res.get("service_tier") else ""
    fb = " [fallback]" if res.get("fallback_used") else ""
    return f"OK ({res['task']}){fb}: {res['provider']}/{res['model']} (effort={res['effort']}, access={res['access']}, worktree={res['worktree']}{tier})"
