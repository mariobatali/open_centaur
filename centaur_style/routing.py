"""Executable routing policy and Markdown renderer backed by `core/routes.toml`."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from centaur_style import quota as quota_mod
from centaur_style.paths import get_repo_root

ROUTES_BEGIN = "<!-- ROUTES:BEGIN generated from core/routes.toml -->"
ROUTES_END = "<!-- ROUTES:END -->"
ROUTES_PATTERN = re.compile(
    r"<!--\s*ROUTES:BEGIN\b[^\r\n]*?-->.*?<!--\s*ROUTES:END\s*-->",
    re.DOTALL,
)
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


def _slot_supports_effort(
    sid: str,
    spec: dict[str, Any],
    effort: str,
    available_efforts: dict[str, set[str] | list[str] | tuple[str, ...]] | None,
) -> bool:
    if available_efforts is not None and sid in available_efforts:
        return effort in set(available_efforts[sid])
    return effort in set(spec.get("efforts") or ())


def _slot_binding(sid: str, spec: dict[str, Any], runtime: str) -> tuple[str, str, dict[str, Any]]:
    if runtime == "t3":
        t3 = spec.get("t3")
        if not isinstance(t3, dict):
            raise ValueError(f"Slot {sid!r} missing [slots.{sid}.t3] protocol binding")
        return str(t3["provider"]), str(t3["model"]), t3
    return str(spec["provider"]), str(spec["model"]), {}


def _build_dispatch(
    sid: str,
    spec: dict[str, Any],
    effort: str,
    tspec: dict[str, Any],
    *,
    runtime: str = "tern",
) -> dict[str, Any]:
    if runtime == "t3":
        provider, model, t3 = _slot_binding(sid, spec, "t3")
        options: dict[str, Any] = {str(t3["effort_key"]): effort}
        if spec.get("service_tier"):
            tier_key = str(t3.get("service_tier_key") or "serviceTier")
            options[tier_key] = spec["service_tier"]
        out: dict[str, Any] = {
            "runtime": "t3",
            "slot": sid,
            "provider": provider,
            "family": spec["family"],
            "model": model,
            "effort": effort,
            # T3 has no read-only mode: "read" is an instruction for the brief, not a sandbox.
            "access": tspec.get("access", "read"),
            "isolation": "worktree" if tspec.get("worktree") else "shared",
            "target": {
                "providerInstanceId": provider,
                "model": model,
                "options": options,
            },
        }
        if tspec.get("t3_role"):
            out["role"] = tspec["t3_role"]
        return out

    out = {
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


def _build_confirm(
    task: str,
    sid: str,
    spec: dict[str, Any],
    effort: str,
    runtime: str,
    reason_suffix: str,
    *,
    include_provider: bool = True,
) -> dict[str, Any]:
    provider, model, _ = _slot_binding(sid, spec, runtime)
    out: dict[str, Any] = {
        "status": "confirm",
        "task": task,
        "slot": sid,
        "model": model,
        "effort": effort,
        "reason": f"{provider}/{model} effort={effort!r} {reason_suffix}",
    }
    if include_provider:
        out["provider"] = provider
    if runtime == "t3":
        out["runtime"] = "t3"
    return out


def _resolve(
    task: str,
    *,
    author_family: str | None = None,
    unavailable: tuple[str, ...] | list[str] | set[str] = (),
    available_efforts: dict[str, set[str] | list[str] | tuple[str, ...]] | None = None,
    requested_effort: str | None = None,
    dense: bool = False,
    allow_same_family_isolated: bool = False,
    runtime: str = "tern",
    routes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically resolve a task to validated dispatch arguments, CONFIRM, or BLOCKED."""
    rt = runtime.strip().lower()
    if rt not in SUPPORTED_RUNTIMES:
        raise ValueError(f"Unsupported runtime {runtime!r}; expected one of {SUPPORTED_RUNTIMES}")

    data = routes if routes is not None else load_routes()
    validate_routes(data)
    slots: dict[str, dict[str, Any]] = data["slots"]
    tasks: dict[str, dict[str, Any]] = data["tasks"]

    if task not in tasks:
        out = {"status": "blocked", "task": task, "reason": f"unknown task {task!r}; default to 'plan'"}
        if rt == "t3":
            out["runtime"] = "t3"
        return out

    tspec = tasks[task]
    if tspec.get("direct"):
        out = {"status": "direct", "task": task, "reason": "handle directly without spawning delegates"}
        if rt == "t3":
            out["runtime"] = "t3"
        return out

    unavail = {u.strip().lower() for u in unavailable if u and u.strip()}
    author_fam = author_family.strip().lower() if author_family else None

    def _is_unavail(sid: str, spec: dict[str, Any]) -> bool:
        keys = {
            sid.lower(),
            spec["provider"].lower(),
            spec["family"].lower(),
            spec["model"].lower(),
        }
        if rt == "t3":
            t3 = spec.get("t3")
            if isinstance(t3, dict):
                if t3.get("provider"):
                    keys.add(str(t3["provider"]).lower())
                if t3.get("model"):
                    keys.add(str(t3["model"]).lower())
        return bool(keys & unavail)

    # Parallel multi-explorer task (e.g. ams-debate)
    if tspec.get("parallel"):
        delegates = []
        for ref in tspec["parallel"]:
            sid, eff = parse_ref(ref)
            spec = slots[sid]
            eff = requested_effort or eff
            if _is_unavail(sid, spec):
                continue
            if eff in set(spec.get("confirm_efforts") or ()):
                return _build_confirm(
                    task,
                    sid,
                    spec,
                    eff,
                    rt,
                    "requires owner headroom confirmation",
                    include_provider=(rt == "t3"),
                )
            if not _slot_supports_effort(sid, spec, eff, available_efforts):
                continue
            delegates.append(_build_dispatch(sid, spec, eff, tspec, runtime=rt))
        if not delegates:
            out = {"status": "blocked", "task": task, "reason": "no eligible explorers available"}
            if rt == "t3":
                out["runtime"] = "t3"
            return out
        synth_ref = tspec.get("synthesizer")
        synth = None
        if synth_ref:
            s_id, s_eff = parse_ref(synth_ref)
            s_spec = slots[s_id]
            if not _is_unavail(s_id, s_spec) and _slot_supports_effort(s_id, s_spec, s_eff, available_efforts):
                synth = _build_dispatch(s_id, s_spec, s_eff, tspec, runtime=rt)
        res: dict[str, Any] = {"status": "ok", "task": task, "delegates": delegates, "synthesizer": synth}
        if rt == "t3":
            res["runtime"] = "t3"
        return res

    # Ordered primary -> fallback chain
    cross_family = bool(tspec.get("cross_family", False))
    chain = list(tspec.get("chain") or ())

    # Hard confirmation gate if an explicit high-cost effort was requested
    if requested_effort:
        for ref in chain:
            sid, _ = parse_ref(ref)
            spec = slots[sid]
            if _is_unavail(sid, spec):
                continue
            if requested_effort in set(spec.get("confirm_efforts") or ()):
                return _build_confirm(task, sid, spec, requested_effort, rt, "requires owner confirmation first")
            break

    same_family_candidates: list[tuple[int, str, dict[str, Any], str]] = []
    for idx, ref in enumerate(chain):
        sid, base_eff = parse_ref(ref)
        spec = slots[sid]
        eff = requested_effort or (tspec.get("dense_effort") if dense and tspec.get("dense_effort") else base_eff)
        if _is_unavail(sid, spec):
            continue
        if not _slot_supports_effort(sid, spec, eff, available_efforts):
            continue
        if cross_family and author_fam and spec["family"].lower() == author_fam:
            same_family_candidates.append((idx, sid, spec, eff))
            continue
        res = _build_dispatch(sid, spec, eff, tspec, runtime=rt)
        res.update({"status": "ok", "task": task, "fallback_used": idx > 0})
        return res

    if cross_family and allow_same_family_isolated and same_family_candidates:
        idx, sid, spec, eff = same_family_candidates[0]
        res = _build_dispatch(sid, spec, eff, tspec, runtime=rt)
        res.update({"status": "ok", "task": task, "fallback_used": True, "same_family_isolated": True})
        return res

    out = {"status": "blocked", "task": task, "reason": f"no eligible slot with supported effort for task {task!r}"}
    if rt == "t3":
        out["runtime"] = "t3"
    return out


def _quota_blocks(
    data: dict[str, Any], task: str, quota: dict[str, dict[str, Any]] | None
) -> tuple[dict[str, str], dict[str, str]]:
    """Providers to skip, as {provider: reason}: with this task's headroom, and only when truly near empty."""
    base = {k: float(v) for k, v in (data.get("quota") or {}).items()}
    own = data["tasks"].get(task, {})
    wanted = {**base, **{k: float(own[k]) for k in ("session_max", "week_max") if k in own}}

    def blocked(limits: dict[str, float]) -> dict[str, str]:
        found = {name: quota_mod.over_limit(reading, limits) for name, reading in (quota or {}).items()}
        return {name: why for name, why in found.items() if why}

    return blocked(wanted), blocked(base)


def resolve_route(
    task: str,
    *,
    unavailable: tuple[str, ...] | list[str] | set[str] = (),
    quota: dict[str, dict[str, Any]] | None = None,
    slices: int = 1,
    routes: dict[str, Any] | None = None,
    **options: Any,
) -> dict[str, Any]:
    """Resolve a task, skipping providers whose live quota is too low to finish it.

    `slices` > 1 asks for that many parallel delegates, each on a different provider, so one
    empty quota can't kill the whole batch.
    """
    if slices < 1:
        raise ValueError("slices must be at least 1")
    data = routes if routes is not None else load_routes()
    roomy, near_empty = _quota_blocks(data, task, quota)

    def attempt(used: list[str]) -> dict[str, Any]:
        res = _resolve(task, unavailable=[*unavailable, *used, *roomy], routes=data, **options)
        if res["status"] == "blocked" and len(near_empty) < len(roomy):
            # Nobody has comfortable headroom: take whoever can still run, and say so.
            res = _resolve(task, unavailable=[*unavailable, *used, *near_empty], routes=data, **options)
            if res["status"] == "ok":
                res["low_headroom"] = True
        return res

    out = attempt([])
    if slices > 1 and out["status"] == "ok" and "delegates" not in out:
        placed, used = [], []
        res = out
        while res["status"] == "ok" and len(placed) < slices:
            placed.append(res)
            used.append(str(data["slots"][res["slot"]]["provider"]))
            res = attempt(used)
        out = {"status": "ok", "task": task, "slices": placed, "unplaced": slices - len(placed)}
        if "runtime" in placed[0]:
            out["runtime"] = placed[0]["runtime"]
    if quota is not None:
        out["quota"] = quota
        out["skipped"] = roomy
    return out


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


def render_flow_section(data: dict[str, Any]) -> str:
    """Render the compact Models + Deterministic Delegation Playbook block for core/FLOW.md."""
    slots: dict[str, dict[str, Any]] = data["slots"]
    tasks: dict[str, dict[str, Any]] = data["tasks"]

    def fmt_ref(ref: str) -> str:
        sid, eff = parse_ref(ref)
        return f"`{sid}` {eff}"

    bindings = " · ".join(
        f"**`{sid}`**=`{s['provider']}/{s['model']}`" for sid, s in slots.items()
    )
    lines = [
        ROUTES_BEGIN,
        f"Tern (`centaur route <task>`): {bindings}",
    ]
    if all(isinstance(s.get("t3"), dict) for s in slots.values()):
        t3_bindings = " · ".join(
            f"**`{sid}`**=`{s['t3']['provider']}/{s['t3']['model']}` (`{s['t3']['effort_key']}`)"
            for sid, s in slots.items()
        )
        lines.append(f"T3 Code (`centaur route <task> --runtime t3`): {t3_bindings}")
    lines.extend([
        "",
        "| Task | Primary → fallback | Access / WT |",
        "|---|---|---|",
    ])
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


def _format_t3_dispatch(d: dict[str, Any]) -> str:
    opts = ", ".join(f"{k}={v}" for k, v in d["target"]["options"].items())
    role = f", role={d['role']}" if d.get("role") else ""
    return f"{d['provider']}/{d['model']} ({opts}, access={d['access']}, isolation={d['isolation']}{role})"


def format_cli_route(res: dict[str, Any], *, as_json: bool = False) -> str:
    if as_json:
        return json.dumps(res, indent=2)
    lines = [_format_route(res)]
    if res.get("quota"):
        lines.append(f"quota: {quota_mod.describe(res['quota'])}")
    if res.get("skipped"):
        lines.append("skipped: " + "; ".join(f"{name}: {why}" for name, why in res["skipped"].items()))
    return "\n".join(lines)


def _format_route(res: dict[str, Any]) -> str:
    st = res["status"]
    rt_tag = " [t3]" if res.get("runtime") == "t3" else ""
    if st == "direct":
        return f"DIRECT ({res['task']}){rt_tag}: {res['reason']}"
    if st in {"confirm", "blocked"}:
        return f"{st.upper()} ({res['task']}){rt_tag}: {res['reason']}"
    if "slices" in res:
        rows = [f"  slice {i}: {_format_route(s)}" for i, s in enumerate(res["slices"], 1)]
        if res["unplaced"]:
            rows.append(f"  {res['unplaced']} more: run after one of these finishes (no other provider has room)")
        return "\n".join([f"OK ({res['task']}){rt_tag}: {len(res['slices'])} parallel slice(s), one per provider", *rows])
    if "delegates" in res:
        if res.get("runtime") == "t3":
            parts = [_format_t3_dispatch(d) for d in res["delegates"]]
            syn = res.get("synthesizer")
            syn_s = f" -> synth {_format_t3_dispatch(syn)}" if syn else ""
            return f"OK ({res['task']}){rt_tag}: " + " + ".join(parts) + syn_s
        parts = [f"{d['provider']}/{d['model']} ({d['effort']}, {d['access']}, wt={d['worktree']})" for d in res["delegates"]]
        syn = res.get("synthesizer")
        syn_s = f" -> synth {syn['provider']}/{syn['model']} ({syn['effort']})" if syn else ""
        return f"OK ({res['task']}): " + " + ".join(parts) + syn_s
    fb = " [fallback]" if res.get("fallback_used") else ""
    fb += " [low headroom: keep it short, commit often]" if res.get("low_headroom") else ""
    if res.get("runtime") == "t3":
        return f"OK ({res['task']}){rt_tag}{fb}: {_format_t3_dispatch(res)}"
    tier = f", tier={res['service_tier']}" if res.get("service_tier") else ""
    return f"OK ({res['task']}){fb}: {res['provider']}/{res['model']} (effort={res['effort']}, access={res['access']}, worktree={res['worktree']}{tier})"
