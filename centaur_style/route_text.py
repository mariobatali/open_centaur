"""Routes as text: the table inside `core/FLOW.md` and what `centaur route` prints."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from centaur_style import quota as quota_mod
from centaur_style.paths import get_repo_root
from centaur_style.routes import load_routes, parse_ref

ROUTES_BEGIN = "<!-- ROUTES:BEGIN generated from core/routes.toml -->"
ROUTES_END = "<!-- ROUTES:END -->"
ROUTES_PATTERN = re.compile(
    r"<!--\s*ROUTES:BEGIN\b[^\r\n]*?-->.*?<!--\s*ROUTES:END\s*-->",
    re.DOTALL,
)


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
