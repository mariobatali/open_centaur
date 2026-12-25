import base64
import io
import json
import re

from tern_orchestrator import providers, surface

_APC_RE = re.compile(r"\x1b_tsp;([a-z]);(?:([^;]*=[^;]*;)*)(.*?)\x1b\\", re.S)
_OSC7501_RE = re.compile(r"\x1b\]7501;([^\x1b]+)\x1b\\")
_OSC94_RE = re.compile(r"\x1b\]9;4;([^\x1b]+)\x1b\\")


def _parse_tsp(raw: str) -> list[tuple[str, dict]]:
    """Reassemble chunked and single TSP APC messages into (verb, payload) pairs."""
    out: list[tuple[str, dict]] = []
    chunks: dict[str, tuple[str, list[str]]] = {}
    for m in re.finditer(r"\x1b_tsp;([a-z]);(.*?)\x1b\\", raw, re.S):
        verb, rest = m.group(1), m.group(2)
        params: dict[str, str] = {}
        while True:
            pm = re.match(r"^([A-Za-z0-9_-]+)=([^; ]+);(.*)$", rest, re.S)
            if not pm:
                break
            params[pm.group(1)] = pm.group(2)
            rest = pm.group(3)
        if "c" in params:
            cid = params["c"]
            _, parts = chunks.setdefault(cid, (verb, []))
            parts.append(rest)
            if params.get("m") != "1":
                v, all_parts = chunks.pop(cid)
                out.append((v, json.loads("".join(all_parts))))
        else:
            out.append((verb, json.loads(rest)))
    return out


def _job(provider: str = "codex") -> dict:
    return {
        "id": f"{provider}-1a2b3c",
        "provider": provider,
        "label": "fix auth bug",
        "model": "gpt-6.3-astra",
        "effort": "medium",
        "access": "write",
        "cwd": r"C:\work\app",
        "worktree": {"branch": "tern/codex-1a2b3c", "path": r"C:\work\.wt"},
        "parent_pane": 42,
    }


def test_osc_status_encodes_base64_and_clamps_progress():
    seq = surface.osc_status("working", "gemini", title="Review diff", msg="Reading files", progress=150)
    m = _OSC7501_RE.fullmatch(seq)
    assert m
    fields = dict(part.split("=", 1) for part in m.group(1).split(":"))
    assert fields["state"] == "working"
    assert fields["app"] == "gemini"
    assert base64.b64decode(fields["title"]).decode() == "Review diff"
    assert base64.b64decode(fields["msg"]).decode() == "Reading files"
    assert fields["progress"] == "100"


def test_surface_lifecycle_emits_chat_surface_tools_and_status():
    buf = io.StringIO()
    sf = surface.SurfaceScreen(_job("codex"), stream=buf)
    sf.open()
    sf.start_turn(1, "Run tests")

    start_ev = providers.parse_stream_event(
        "codex",
        json.dumps(
            {
                "type": "item.started",
                "item": {"id": "cmd1", "type": "command_execution", "command": "pytest"},
            }
        ),
    )
    end_ev = providers.parse_stream_event(
        "codex",
        json.dumps(
            {
                "type": "item.completed",
                "item": {"id": "cmd1", "type": "command_execution", "command": "pytest", "exit_code": 0},
            }
        ),
    )
    assert start_ev and end_ev
    sf.handle_event(1, start_ev)
    sf.handle_event(1, end_ev)
    sf.finish_turn(
        1,
        {
            "status": "completed",
            "text": "All tests pass.",
            "seconds": 3.4,
            "changes": {"diff_stat": " app.py | 2 +-", "new_files": ["x.py"]},
        },
    )
    sf.close()
    raw = buf.getvalue()
    assert raw.count("\x1b]2;fix auth bug · codex-1a2b3c\x07") == 3  # open, start_turn, finish_turn

    raw = buf.getvalue()
    msgs = _parse_tsp(raw)
    assert msgs[0][0] == "o"
    assert msgs[0][1]["chat"] is True
    assert msgs[0][1]["mode"] == "inline"
    assert msgs[0][1]["font"] == "sans"
    assert msgs[0][1]["listen"] is False

    frames = [p for v, p in msgs if v == "f"]
    all_ops = [op for f in frames for op in f["ops"]]
    # Prompt, tool start/end, reply, working spinner added and then deleted.
    assert any(op[0] == "add" and op[1] == "t1.p" for op in all_ops)
    assert any(op[0] == "add" and op[1] == "t1.tl.cmd1" for op in all_ops)
    assert any(op[0] == "set" and op[1] == "t1.tl.cmd1" and op[2]["status"] == "done" for op in all_ops)
    assert any(op[0] == "add" and op[1] == "t1.r" for op in all_ops)
    assert any(op[0] == "add" and op[1] == "work" for op in all_ops)
    assert any(op[0] == "del" and op[1] == "work" for op in all_ops)
    assert msgs[-1] == ("x", {"id": "orch", "keep": True})

    # OSC 7501 working -> done -> idle and OSC 9;4 indeterminate -> clear.
    osc_states = [
        dict(p.split("=", 1) for p in m.group(1).split(":"))["state"]
        for m in _OSC7501_RE.finditer(raw)
    ]
    assert "working" in osc_states and "done" in osc_states and osc_states[-1] == "idle"
    prog = [m.group(1) for m in _OSC94_RE.finditer(raw)]
    assert "3;0" in prog and prog[-1] == "0;0"


def test_large_reply_chunks_cleanly_and_reconstructs():
    buf = io.StringIO()
    sf = surface.SurfaceScreen(_job("claude"), stream=buf)
    sf.open()
    # Include a param-like token inside a >60KB reply to verify chunk splitting safety.
    big = ("hello a=b; world " * 4500).strip()
    sf.start_turn(1, "go")
    sf.finish_turn(1, {"status": "completed", "text": big, "seconds": 1.0})

    msgs = _parse_tsp(buf.getvalue())
    frames = [p for v, p in msgs if v == "f"]
    reply_ops = [op for f in frames for op in f["ops"] if op[0] == "add" and op[1] == "t1.r"]
    assert len(reply_ops) == 1
    assert reply_ops[0][4]["c"][0]["p"]["text"] == big


def test_replay_then_follow_up_turn_keeps_distinct_ids():
    buf = io.StringIO()
    sf = surface.SurfaceScreen(_job("agy"), stream=buf)
    sf.open()
    sf.replay_turn(1, "first question", {"status": "completed", "text": "first answer", "seconds": 2.0})
    sf.start_turn(2, "follow up")
    sf.finish_turn(2, {"status": "failed", "error": "boom", "seconds": 0.5})

    msgs = _parse_tsp(buf.getvalue())
    ops = [op for v, p in msgs if v == "f" for op in p["ops"]]
    added = {op[1] for op in ops if op[0] == "add"}
    assert {"t1.p", "t1.r", "t2.p", "t2.r"}.issubset(added)
    osc_states = [
        dict(p.split("=", 1) for p in m.group(1).split(":"))["state"]
        for m in _OSC7501_RE.finditer(buf.getvalue())
    ]
    assert "error" in osc_states


def test_compact_cards_preserve_content_on_replay_and_live_failure():
    buf = io.StringIO()
    sf = surface.SurfaceScreen(dict(_job(), compact=True), stream=buf)
    sf.open()
    prompt = "long task " * 20
    stat = "a | 1 +\nb | 2 ++\n2 files changed"
    result = dict(status="failed", text="Review needed", error="Failed check",
                  changes={"diff_stat": stat})
    sf.replay_turn(1, prompt, result)
    sf.start_turn(2, prompt)
    sf.handle_event(2, {"kind": "message", "text": "Partial"})
    sf.finish_turn(2, result)
    sf.start_turn(3, "short")
    ops = [op for v, frame in _parse_tsp(buf.getvalue()) if v == "f" for op in frame["ops"]]
    assert _parse_tsp(buf.getvalue())[0][1]["title"] == "fix auth bug"
    nodes = {op[1]: op[4] for op in ops if op[0] == "add"}
    for turn in ("t1", "t2"):
        assert "chatPart" not in nodes[turn + ".p"]["p"]  # let the card receive taps
        card = nodes[turn + ".p"]["c"][0]
        assert card["k"] == "card" and card["p"]["collapsed"]
        assert card["c"][0]["p"]["text"] == prompt.strip()
    assert nodes["t3.p"]["p"]["chatPart"] == "prompt"
    assert nodes["t3.p"]["c"][0]["k"] == "md"
    assert nodes["t2.r.diff.card"]["c"][0]["p"]["text"] == stat
    assert nodes["t2.r.err"]["p"]["tone"] == "error"
    assert ["text", "t2.r.md", "replace", "Review needed"] in ops
    assert len(sf._activity("a" * 60)) == 34
    assert surface.SurfaceScreen(_job())._prompt_op(1, prompt)[4]["c"][0]["k"] == "md"


# -- _split_chunks adversarial cases ---------------------------------------------------------

import pytest  # noqa: E402

_RECEIVER_PARAM = re.compile(r"^([A-Za-z0-9_-]+)=([^; ]+);")


def _check_chunks(body: str, limit: int) -> list[str]:
    chunks = surface._split_chunks(body, limit)
    assert "".join(chunks) == body
    assert "".join(chunks).encode("utf-8") == body.encode("utf-8")
    for idx, chunk in enumerate(chunks):
        assert chunk, "empty chunk means no forward progress"
        assert len(chunk.encode("utf-8")) <= limit
        if idx > 0:
            assert not _RECEIVER_PARAM.match(chunk), (idx, chunk[:40])
    return chunks


@pytest.mark.parametrize(
    "body",
    [
        "中文字符" * 15_000,  # 60,000 3-byte chars (180 KB)
        "😀🚀" * 11_000,  # 22,000 4-byte chars
        ("ascii é 中 😀 " * 9_000),
        "a" * 56_001,
        "x" + "中" * 56_000,
        "ab" + "😀" * 20_001,
    ],
)
def test_split_chunks_multibyte_round_trips_under_limit(body):
    chunks = _check_chunks(body, surface._APC_CHUNK_LIMIT)
    assert len(chunks) > 1


@pytest.mark.parametrize("limit", [5, 7, 8, 9, 10, 11, 13, 64])
def test_split_chunks_param_like_boundaries(limit):
    for body in (
        "xa=b;" * 50,
        "{" + "xa=b;" * 40 + "}",
        '{"t":"' + "xa=b;yy=zz;" * 20 + '"}',
        '{"t":"' + "q" * max(0, limit - 7) + "xa=b;" * 20 + '"}',
        "中a=b;😀c=d;" * 30,
        "-_9=Z;" * 40,
    ):
        _check_chunks(body, limit)


def test_split_chunks_tiny_limit_still_progresses():
    body = "😀a中" * 50
    chunks = surface._split_chunks(body, 2)  # smaller than one emoji
    assert "".join(chunks) == body


def test_split_chunks_all_param_text_keeps_progress():
    # No safe boundary exists: must still terminate and reconstruct.
    body = "a" * 20 + "=b;" + "c" * 30
    assert "".join(surface._split_chunks(body, 8)) == body


def test_large_cjk_reply_reassembles_via_tsp():
    buf = io.StringIO()
    sf = surface.SurfaceScreen(_job("claude"), stream=buf)
    sf.open()
    big = "中文 a=b; 😀" * 9_000
    sf.start_turn(1, "go")
    sf.finish_turn(1, {"status": "completed", "text": big, "seconds": 1.0})
    msgs = _parse_tsp(buf.getvalue())
    ops = [op for v, p in msgs if v == "f" for op in p["ops"]]
    reply = [op for op in ops if op[0] == "add" and op[1] == "t1.r"]
    assert reply[0][4]["c"][0]["p"]["text"] == big.strip()


# -- finish_turn diagnostics -----------------------------------------------------------------


def _ops(buf):
    return [op for v, p in _parse_tsp(buf.getvalue()) if v == "f" for op in p["ops"]]


@pytest.mark.parametrize(
    ("status", "expected"), [("failed", "error"), ("stopped", "cancelled"), ("completed", "done")]
)
def test_dangling_tools_follow_turn_status(status, expected):
    buf = io.StringIO()
    sf = surface.SurfaceScreen(_job(), stream=buf)
    sf.open()
    sf.start_turn(1, "go")
    sf.handle_event(1, {"kind": "tool_start", "id": "k1", "tool": "bash", "title": "Run"})
    sf.finish_turn(1, {"status": status, "error": "boom" if status != "completed" else None})
    sets = [op for op in _ops(buf) if op[0] == "set" and op[1] == "t1.tl.k1"]
    assert sets and sets[-1][2]["status"] == expected


def test_denied_changes_error_and_more_files_are_visible():
    buf = io.StringIO()
    sf = surface.SurfaceScreen(_job(), stream=buf)
    sf.open()
    result = {
        "status": "failed",
        "error": {"code": 401, "message": "not logged in"},
        "denied": ["Bash", "Write"],
        "changes": {
            "diff_stat": "",
            "new_files": ["a.py"],
            "more_new_files": 7,
            "modified_untracked": ["scratch.txt"],
            "more_modified_untracked": 2,
            "error": "git died",
        },
        "seconds": 2,
    }
    sf.replay_turn(1, "first", result)
    sf.start_turn(2, "again")
    sf.finish_turn(2, result)
    nodes = {op[1]: op[4] for op in _ops(buf) if op[0] == "add"}
    for t in ("t1", "t2"):
        reply = nodes[f"{t}.r"]
        kids = {c["id"]: c for c in reply["c"]}
        assert "Bash, Write" in kids[f"{t}.r.denied"]["p"]["text"]
        assert "git died" in kids[f"{t}.r.chgerr"]["p"]["text"]
        assert "7 more new files" in kids[f"{t}.r.diff"]["p"]["text"]
        assert "scratch.txt (modified untracked)" in kids[f"{t}.r.diff"]["p"]["text"]
        assert "2 more modified untracked files" in kids[f"{t}.r.diff"]["p"]["text"]
        assert "not logged in" in kids[f"{t}.r.err"]["p"]["text"]
    raw = buf.getvalue()
    msgs = [
        base64.b64decode(dict(p.split("=", 1) for p in m.group(1).split(":")).get("msg", "")).decode()
        for m in _OSC7501_RE.finditer(raw)
    ]
    assert any("not logged in" in m and "2 denied" in m for m in msgs)


def test_structured_text_and_error_do_not_crash():
    buf = io.StringIO()
    sf = surface.SurfaceScreen(_job(), stream=buf)
    sf.open()
    sf.start_turn(1, "go")
    sf.finish_turn(1, {"status": "completed", "text": ["a", "b"], "seconds": 1})
    sf.start_turn(2, "go")
    sf.finish_turn(2, {"status": "failed", "error": ["x", {"y": 1}], "seconds": 1})
    sf.close()
    assert _ops(buf)
