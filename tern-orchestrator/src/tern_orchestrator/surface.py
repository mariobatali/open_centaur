"""Native Tern Surface Protocol (TSP) chat view + OSC 7501 / OSC 9;4 status reporting.

When the worker runs inside a Tern terminal (TERM_PROGRAM=tern, TTY stdout, TERN_TSP!=0),
it opens an inline `chat: true` surface so Tern:
  - renders the delegate in the user's native chat style (Reader / Spine / Console),
  - registers the pane as an Agent (Agent chip, Agents widget, Notification Center, cx.agents),
  - folds tool calls under Tern's native "Working / Worked for Xs" work-fold,
  - shows the real provider icon (claude / codex / gemini) and triggers finish/error
    notifications via OSC 7501 + OSC 9;4.

Outside Tern (or when stdout is redirected, e.g. tests), worker.py falls back to plain ANSI.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import time
from typing import Any, TextIO

from .jobs import tab_label

PROVIDER_APP = {
    "claude": "claude",
    "codex": "codex",
    "agy": "gemini",
}

MARK = {"completed": "✓", "failed": "✗", "stopped": "■"}
STATE_TONE = {"completed": "success", "failed": "error", "stopped": "warning"}

_APC_CHUNK_LIMIT = 56_000
_PARAM_LIKE = re.compile(r"^[A-Za-z0-9_-]+=[^; ]+;")


def is_tern_tty(stream: TextIO | None = None) -> bool:
    out = stream or sys.stdout
    return (
        bool(getattr(out, "isatty", lambda: False)())
        and os.environ.get("TERM_PROGRAM") == "tern"
        and os.environ.get("TERN_TSP") != "0"
    )


def _b64(text: Any) -> str:
    clean = " ".join(_as_text(text).split())
    return base64.b64encode(clean.encode("utf-8")).decode("ascii")


def osc_status(
    state: str,
    app: str,
    *,
    title: str | None = None,
    msg: str | None = None,
    progress: int | None = None,
) -> str:
    """Program Status Protocol (OSC 7501) sequence, ST-terminated."""
    parts = [f"state={state}", f"app={app}"]
    if title:
        parts.append(f"title={_b64(_as_text(title)[:120])}")
    if msg:
        parts.append(f"msg={_b64(_as_text(msg)[:240])}")
    if progress is not None:
        parts.append(f"progress={max(0, min(100, int(progress)))}")
    return f"\x1b]7501;{':'.join(parts)}\x1b\\"


def osc_progress(state: str) -> str:
    """OSC 9;4 progress bar sequence so cx.agents tracks working vs idle."""
    if state == "working":
        return "\x1b]9;4;3;0\x1b\\"
    if state == "error":
        return "\x1b]9;4;2;100\x1b\\"
    return "\x1b]9;4;0;0\x1b\\"


def _as_text(value: Any) -> str:
    """Any result field as display text; structured errors from a provider never crash rendering."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


_PARAM_LIKE_BYTES = re.compile(rb"[A-Za-z0-9_-]+=[^; ]+;")


def _is_cont(byte: int) -> bool:
    return 0x80 <= byte <= 0xBF


def _split_chunks(body: str, limit: int = _APC_CHUNK_LIMIT) -> list[str]:
    """Split body into UTF-8 chunks <= limit bytes without starting a chunk with key=val;.

    Works on the encoded bytes: each chunk ends on a character boundary (backing off at most
    3 continuation bytes), and a chunk is never started where the receiver would read its
    first bytes as a TSP parameter. Every iteration strictly advances.
    """
    encoded = body.encode("utf-8")
    n = len(encoded)
    if n <= limit:
        return [body]
    limit = max(1, limit)
    chunks: list[str] = []
    pos = 0
    while pos < n:
        end = min(n, pos + limit)
        if end < n:
            back = 0
            while back < 3 and end - back > pos and _is_cont(encoded[end - back]):
                back += 1
            end -= back
            if end <= pos:
                # limit smaller than one character: take the whole character anyway.
                end = pos + 1
                while end < n and _is_cont(encoded[end]):
                    end += 1
        if end < n and _PARAM_LIKE_BYTES.match(encoded, end):
            # Back off whole characters until the next chunk can't be read as a parameter.
            cut = end
            while cut > pos:
                cut -= 1
                while cut > pos and _is_cont(encoded[cut]):
                    cut -= 1
                if cut > pos and not _PARAM_LIKE_BYTES.match(encoded, cut):
                    break
            if cut > pos and not _PARAM_LIKE_BYTES.match(encoded, cut):
                end = cut
            # else: no safe boundary inside this chunk; keep end (still strictly forward).
        chunks.append(encoded[pos:end].decode("utf-8"))
        pos = end
    return chunks


class SurfaceScreen:
    """Native Tern chat surface renderer for one delegate tab (supports multiple turns)."""

    def __init__(
        self,
        job: dict[str, Any],
        *,
        stream: TextIO | None = None,
        surface_id: str = "orch",
    ) -> None:
        self._job = job
        self._compact = job.get("compact", False)
        self._label = tab_label(job)
        self._title = self._label if self._compact else f"{job['label']} · {job['id']}"
        self._out = stream or sys.stdout
        self._sf = surface_id
        self._app = PROVIDER_APP.get(job["provider"], "agent")
        self._lock = threading.Lock()
        self._seq = 0
        self._chunk_seq = 0
        self._opened = False
        self._closed = False
        self._working_row_live = False
        self._turn_tools: dict[int, dict[str, float]] = {}
        self._turn_reply_added: set[int] = set()
        self._turn_tool_seq: dict[int, int] = {}

    def _emit_raw(self, data: str) -> None:
        with self._lock:
            self._out.write(data)
            self._out.flush()

    def _tsp(self, verb: str, payload: dict[str, Any]) -> str:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        chunks = _split_chunks(body)
        if len(chunks) == 1:
            return f"\x1b_tsp;{verb};{body}\x1b\\"
        self._chunk_seq += 1
        cid = f"c{self._chunk_seq}"
        out = []
        for idx, chunk in enumerate(chunks):
            more = "m=1;" if idx < len(chunks) - 1 else ""
            out.append(f"\x1b_tsp;{verb};c={cid};{more}{chunk}\x1b\\")
        return "".join(out)

    def _frame(self, ops: list[Any], extra: str = "") -> None:
        if not ops and not extra:
            return
        with self._lock:
            buf = ""
            if ops:
                self._seq += 1
                buf += self._tsp("f", {"sf": self._sf, "s": self._seq, "ops": ops})
            if extra:
                buf += extra
            self._out.write(buf)
            self._out.flush()

    def _hud_nodes(self, status_text: str, status_tone: str = "muted") -> list[dict[str, Any]]:
        job = self._job
        nodes: list[dict[str, Any]] = [
            {
                "id": "hud.prov",
                "k": "badge",
                "p": {"text": job["provider"], "tone": "accent"},
            }
        ]
        if job.get("model") and not self._compact:
            nodes.append({"id": "hud.model", "k": "badge", "p": {"text": str(job["model"])}})
        if job.get("effort") and not self._compact:
            nodes.append({"id": "hud.eff", "k": "effort", "p": {"level": str(job["effort"])}})
        nodes.append(
            {
                "id": "hud.access",
                "k": "badge",
                "p": {
                    "text": job.get("access", "write"),
                    "tone": "info" if job.get("access") == "read" else "neutral",
                },
            }
        )
        if job.get("worktree"):
            branch = (job["worktree"] or {}).get("branch") or "worktree"
            if self._compact:
                branch = "worktree"
            nodes.append({"id": "hud.wt", "k": "badge", "p": {"text": branch, "tone": "muted"}})
        nodes.append(
            {
                "id": "hud.status",
                "k": "badge",
                "p": {"text": status_text, "tone": status_tone},
            }
        )
        return nodes

    def open(self) -> None:
        if self._opened:
            return
        self._opened = True
        job = self._job
        title = self._title
        meta_parts = [job["id"]]
        if job.get("model"):
            meta_parts.append(str(job["model"]))
        if job.get("effort"):
            meta_parts.append(str(job["effort"]))
        meta_parts.append(job.get("access", "write"))
        if job.get("worktree") and job["worktree"].get("branch"):
            meta_parts.append(job["worktree"]["branch"])

        open_msg = self._tsp(
            "o",
            {
                "id": self._sf,
                "mode": "inline",
                "title": title,
                "chat": True,
                "font": "sans",
                "listen": False,
                "closable": True,
            },
        )
        self._seq += 1
        init_frame = self._tsp(
            "f",
            {
                "sf": self._sf,
                "s": self._seq,
                "ops": [
                    [
                        "add",
                        "main",
                        self._sf,
                        None,
                        {
                            "id": "main",
                            "k": "col",
                            "c": [
                                {
                                    "id": "meta",
                                    "k": "col",
                                    "p": {"chatPart": "notice"},
                                    "c": [
                                        {
                                            "id": "meta.h",
                                            "k": "text",
                                            "p": {
                                                "text": " · ".join(meta_parts),
                                                "tone": "muted",
                                            },
                                        },
                                        {
                                            "id": "meta.cwd",
                                            "k": "text",
                                            "p": {"text": str(job["cwd"]), "tone": "muted"},
                                        },
                                    ],
                                }
                            ],
                        },
                    ],
                    [
                        "add",
                        "dock",
                        self._sf,
                        None,
                        {
                            "id": "dock",
                            "k": "col",
                            "c": [
                                {
                                    "id": "hud",
                                    "k": "row",
                                    "p": {"chatPart": "hud", "gap": "sm", "align": "center"},
                                    "c": self._hud_nodes("starting", "accent"),
                                }
                            ],
                        },
                    ],
                ],
            },
        )
        self._emit_raw(f"\x1b]2;{title}\x07" + open_msg + init_frame)

    @staticmethod
    def _card(node: dict[str, Any], head: str) -> dict[str, Any]:
        return {
            "id": node["id"] + ".card",
            "k": "card",
            "p": {"head": head, "collapsible": True, "collapsed": True},
            "c": [node],
        }

    def _prompt_op(self, turn: int, prompt: str) -> list[Any]:
        pid = f"t{turn}.p"
        text = prompt.strip()
        body = {"id": f"{pid}.md", "k": "md", "p": {"text": text}}
        if self._compact and (len(text) > 160 or len(text.splitlines()) > 3):
            body = self._card(body, f"Brief {turn} - {self._label}")
        # A prompt consumes taps on its children in Tern's phone shell.
        props = {} if body["k"] == "card" else {"chatPart": "prompt"}
        node = {"id": pid, "k": "col", "p": props, "c": [body]}
        return ["add", pid, "main", None, node]

    def replay_turn(self, turn_num: int, prompt: str, result: dict[str, Any]) -> None:
        """Render a previously completed turn when reopening a delegate in a fresh tab."""
        ops = [self._prompt_op(turn_num, prompt)]
        ops.extend(self._reply_ops(turn_num, result))
        self._frame(ops)

    def start_turn(self, turn_num: int, prompt: str) -> None:
        self._turn_tools[turn_num] = {}
        self._turn_tool_seq[turn_num] = 0
        ops: list[Any] = [
            self._prompt_op(turn_num, prompt),
            [
                "set",
                "hud.status",
                {"text": f"turn {turn_num} · working", "tone": "accent"},
            ],
        ]
        if not self._working_row_live:
            self._working_row_live = True
            ops.append(
                [
                    "add",
                    "work",
                    "dock",
                    "hud",
                    {
                        "id": "work",
                        "k": "row",
                        "p": {"chatPart": "working", "gap": "sm", "align": "center"},
                        "c": [
                            {"id": "work.spin", "k": "spinner", "p": {"style": "starburst"}},
                            {"id": "work.lbl", "k": "shimmer", "p": {"text": "Working"}},
                            {"id": "work.el", "k": "elapsed", "p": {"age": 0}},
                        ],
                    },
                ]
            )
        else:
            ops.append(["set", "work.lbl", {"text": "Working"}])
            ops.append(["set", "work.el", {"age": 0}])

        extra = (
            f"\x1b]2;{self._title}\x07"
            + osc_status("working", self._app, title=self._label, msg=f"Turn {turn_num}: working")
            + osc_progress("working")
        )
        self._frame(ops, extra=extra)

    def _activity(self, label: str) -> str:
        line = label.splitlines()[0]
        if self._compact and len(line) > 34:
            return line[:13] + "\u2026" + line[-20:]
        return line[:80]

    def handle_event(self, turn_num: int, event: dict[str, Any]) -> None:
        """Apply a structured stream event from providers.parse_stream_event."""
        kind = event.get("kind")
        tools = self._turn_tools.setdefault(turn_num, {})
        ops: list[Any] = []
        status_msg: str | None = None

        if kind == "tool_start":
            key = str(event.get("id") or self._next_tool_key(turn_num))
            node_id = f"t{turn_num}.tl.{key}"
            tools[key] = time.time()
            props: dict[str, Any] = {
                "name": event.get("tool", "bash"),
                "title": event.get("title", "Run"),
                "status": "running",
            }
            if event.get("target"):
                props["target"] = event["target"]
            if event.get("target_kind"):
                props["targetKind"] = event["target_kind"]
            if event.get("access"):
                props["access"] = event["access"]
            ops.append(["add", node_id, "main", None, {"id": node_id, "k": "tool", "p": props}])
            label = event.get("target") or event.get("title") or "Working"
            short = self._activity(str(label))
            if self._working_row_live:
                ops.append(["set", "work.lbl", {"text": short}])
            status_msg = short

        elif kind == "tool_end":
            key = str(event.get("id") or "")
            node_id = f"t{turn_num}.tl.{key}" if key else f"t{turn_num}.tl.{self._next_tool_key(turn_num)}"
            exit_code = event.get("exit_code")
            failed = isinstance(exit_code, int) and exit_code != 0
            status = "error" if failed else "done"
            if key and key in tools:
                took_ms = int((time.time() - tools.pop(key)) * 1000)
                patch: dict[str, Any] = {"status": status, "took": took_ms}
                if failed:
                    patch["exit"] = exit_code
                ops.append(["set", node_id, patch])
            else:
                props = {
                    "name": event.get("tool", "edit"),
                    "title": event.get("title", "Tool"),
                    "status": status,
                }
                if event.get("target"):
                    props["target"] = event["target"]
                if event.get("target_kind"):
                    props["targetKind"] = event["target_kind"]
                if event.get("access"):
                    props["access"] = event["access"]
                if failed:
                    props["exit"] = exit_code
                ops.append(["add", node_id, "main", None, {"id": node_id, "k": "tool", "p": props}])
                if self._working_row_live and event.get("target"):
                    short = self._activity(str(event["target"]))
                    ops.append(["set", "work.lbl", {"text": short}])
                    status_msg = short

        elif kind == "message":
            text = (event.get("text") or "").strip()
            if text:
                rid = f"t{turn_num}.r"
                mid = f"t{turn_num}.r.md"
                if turn_num not in self._turn_reply_added:
                    self._turn_reply_added.add(turn_num)
                    ops.append(
                        [
                            "add",
                            rid,
                            "main",
                            None,
                            {
                                "id": rid,
                                "k": "col",
                                "p": {"chatPart": "reply"},
                                "c": [{"id": mid, "k": "md", "p": {"text": text}}],
                            },
                        ]
                    )
                else:
                    ops.append(["text", mid, "replace", text])

        extra = (
            osc_status("working", self._app, title=self._label, msg=status_msg)
            if status_msg
            else ""
        )
        self._frame(ops, extra=extra)

    def _next_tool_key(self, turn_num: int) -> str:
        n = self._turn_tool_seq.get(turn_num, 0) + 1
        self._turn_tool_seq[turn_num] = n
        return f"n{n}"

    def _reply_ops(self, turn_num: int, result: dict[str, Any]) -> list[Any]:
        state = result.get("status", "completed")
        rid = f"t{turn_num}.r"
        ops: list[Any] = []
        children: list[dict[str, Any]] = []
        text = _as_text(result.get("text")).strip()

        if turn_num not in self._turn_reply_added:
            if text:
                children.append({"id": f"{rid}.md", "k": "md", "p": {"text": text}})
        elif text:
            ops.append(["text", f"{rid}.md", "replace", text])

        if result.get("error"):
            children.append(
                {
                    "id": f"{rid}.err",
                    "k": "text",
                    "p": {
                        "text": f"{MARK.get(state, '✗')} {_as_text(result['error'])}",
                        "tone": "error",
                    },
                }
            )
            if result.get("stderr"):
                children.append(
                    {
                        "id": f"{rid}.stderr",
                        "k": "code",
                        "p": {"lang": "text", "text": str(result["stderr"])[-800:]},
                    }
                )

        denied = result.get("denied") or []
        if denied:
            names = [_as_text(d) for d in (denied if isinstance(denied, list) else [denied])]
            shown = ", ".join(names[:8]) + (f" (+{len(names) - 8} more)" if len(names) > 8 else "")
            children.append(
                {
                    "id": f"{rid}.denied",
                    "k": "text",
                    "p": {"text": f"⚠ Denied ({len(names)}): {shown[:400]}", "tone": "warning"},
                }
            )

        diff = result.get("changes") or {}
        if not isinstance(diff, dict):
            diff = {}
        if diff.get("error"):
            children.append(
                {
                    "id": f"{rid}.chgerr",
                    "k": "text",
                    "p": {
                        "text": f"⚠ Could not read changes: {_as_text(diff['error'])[:400]}",
                        "tone": "warning",
                    },
                }
            )
        diff_lines = []
        if diff.get("diff_stat"):
            diff_lines.append(_as_text(diff["diff_stat"]).rstrip())
        for new_file in diff.get("new_files") or []:
            diff_lines.append(f" {_as_text(new_file)} (new)")
        more = diff.get("more_new_files")
        if isinstance(more, int) and not isinstance(more, bool) and more > 0:
            diff_lines.append(f" … and {more} more new file{'s' if more != 1 else ''}")
        for mod_file in diff.get("modified_untracked") or []:
            diff_lines.append(f" {_as_text(mod_file)} (modified untracked)")
        more_mod = diff.get("more_modified_untracked")
        if isinstance(more_mod, int) and not isinstance(more_mod, bool) and more_mod > 0:
            diff_lines.append(
                f" … and {more_mod} more modified untracked file{'s' if more_mod != 1 else ''}"
            )
        if diff_lines:
            body = "\n".join(diff_lines)
            node = {"id": f"{rid}.diff", "k": "code", "p": {"lang": "diff", "text": body}}
            if self._compact and (body.count("\n") >= 2 or len(body) > 100):
                node = self._card(node, "File changes")
            children.append(node)

        if turn_num not in self._turn_reply_added:
            if not children:
                children.append(
                    {
                        "id": f"{rid}.empty",
                        "k": "text",
                        "p": {
                            "text": f"{MARK.get(state, '•')} {state}",
                            "tone": STATE_TONE.get(state, "muted"),
                        },
                    }
                )
            reply_props: dict[str, Any] = {"chatPart": "reply"}
            if state == "stopped":
                reply_props["interrupted"] = True
            self._turn_reply_added.add(turn_num)
            ops.append(
                [
                    "add",
                    rid,
                    "main",
                    None,
                    {"id": rid, "k": "col", "p": reply_props, "c": children},
                ]
            )
        else:
            for child in children:
                ops.append(["add", child["id"], rid, None, child])
            if state == "stopped":
                ops.append(["set", rid, {"interrupted": True}])
        return ops

    def finish_turn(self, turn_num: int, result: dict[str, Any]) -> None:
        state = result.get("status", "completed")
        secs = result.get("seconds", 0)
        ops = self._reply_ops(turn_num, result)

        # Close dangling running tools so the work-fold settles, without claiming success
        # for a turn that failed or was stopped.
        dangling = "done" if state == "completed" else "cancelled" if state == "stopped" else "error"
        for key, started_at in list(self._turn_tools.get(turn_num, {}).items()):
            took_ms = int((time.time() - started_at) * 1000)
            ops.append(["set", f"t{turn_num}.tl.{key}", {"status": dangling, "took": took_ms}])
        self._turn_tools[turn_num] = {}

        if self._working_row_live:
            self._working_row_live = False
            ops.append(["del", "work"])

        ops.append(
            [
                "set",
                "hud.status",
                {
                    "text": f"{MARK.get(state, '•')} {state} · {secs}s",
                    "tone": STATE_TONE.get(state, "muted"),
                },
            ]
        )

        osc_st = "done" if state == "completed" else "error" if state == "failed" else "idle"
        text = _as_text(result.get("text")).strip()
        error = _as_text(result.get("error")).strip()
        if state == "failed":
            summary = error or f"failed in {secs}s"
        elif text:
            summary = text.splitlines()[0][:140]
        else:
            summary = f"{state} in {secs}s"
        denied = result.get("denied")
        if denied:
            count = len(denied) if isinstance(denied, list) else 1
            summary = f"{summary} · {count} denied"
        extra = (
            f"\x1b]2;{self._title}\x07"
            + osc_status(osc_st, self._app, title=self._label, msg=summary)
            + osc_progress("error" if state == "failed" else "idle")
        )
        self._frame(ops, extra=extra)

    def close(self, keep: bool = True) -> None:
        if not self._opened or self._closed:
            return
        self._closed = True
        self._emit_raw(
            osc_status("idle", self._app, title=self._label)
            + osc_progress("idle")
            + self._tsp("x", {"id": self._sf, "keep": keep})
        )
