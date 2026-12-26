import asyncio
import json
import os
import subprocess
import sys

import pytest
from mcp import Client, StdioServerParameters, stdio_client

from tern_orchestrator import jobs, panel, providers
from tern_orchestrator.server import (
    _ask,
    _claude_facts,
    _codex_quota,
    _describe,
    _parse_agy_quota,
    orchestrator_capabilities,
    server,
)

TOOLS = {
    "orchestrator_capabilities",
    "delegate_spawn",
    "delegate_status",
    "delegate_wait",
    "delegate_send",
    "delegate_stop",
    "chat_handoff",
}


def call(*calls):
    """Run tool calls through a real MCP client; returns [(is_error, payload or message)]."""

    async def go():
        async with Client(server) as client:
            out = []
            for name, args in calls:
                r = await client.call_tool(name, args(out) if callable(args) else args)
                text = r.content[0].text
                out.append((bool(r.is_error), text if r.is_error else json.loads(text)))
            return out

    return asyncio.run(go())


def test_spawn_wait_send_stop_round_trip(fake, repo):
    results = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "EDIT", "cwd": str(repo)}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "timeout_s": 40}),
        ("delegate_send", lambda o: {"delegate_id": o[0][1]["delegate_id"], "prompt": "more"}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "timeout_s": 40}),
        ("delegate_status", {}),
        ("delegate_stop", lambda o: {"delegate_id": o[0][1]["delegate_id"]}),
    )
    assert not any(is_error for is_error, _ in results), results
    spawned, first, _, second, listed, stopped = (payload for _, payload in results)
    assert spawned["status"] in jobs.ACTIVE
    assert first["done"] and first["delegates"][0]["changes"]["new_files"] == ["brand_new.txt"]
    assert second["delegates"][0]["turn"] == 2
    assert [d["delegate_id"] for d in listed["delegates"]] == [spawned["delegate_id"]]
    assert stopped["status"] == "completed"  # stopping a finished one changes nothing


def test_wait_times_out_without_stopping_anything(fake, repo):
    results = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "SLEEP", "cwd": str(repo)}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "timeout_s": 1}),
        ("delegate_stop", lambda o: {"delegate_id": o[0][1]["delegate_id"]}),
    )
    assert results[1][1]["done"] is False
    assert results[2][1]["status"] == "stopped"


def test_wait_for_any_returns_when_the_first_finishes(fake, repo):
    results = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "SLEEP", "cwd": str(repo)}),
        ("delegate_spawn", {"provider": "claude", "prompt": "quick", "cwd": str(repo)}),
        (
            "delegate_wait",
            lambda o: {
                "delegate_ids": [o[0][1]["delegate_id"], o[1][1]["delegate_id"]],
                "timeout_s": 40,
                "wait_for": "any",
            },
        ),
        ("delegate_stop", lambda o: {"delegate_id": o[0][1]["delegate_id"]}),
    )
    assert results[2][1]["done"] is True
    assert [d["status"] for d in results[2][1]["delegates"]] == ["running", "completed"]


def test_the_caller_sees_why_it_failed(fake, repo):
    (is_error, message), = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "hi", "cwd": "C:/nope"})
    )
    assert is_error and "existing absolute folder" in message


def test_wait_names_an_unknown_delegate(fake):
    (is_error, message), = call(("delegate_wait", {"delegate_ids": ["codex-000000"]}))
    assert is_error and "no delegate called 'codex-000000'" in message


def test_delegates_can_not_spawn_delegates(fake, repo, monkeypatch):
    monkeypatch.setenv(jobs.WORKER_FLAG, "1")
    (is_error, message), = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "hi", "cwd": str(repo)})
    )
    assert is_error and "itself a delegate" in message


def test_stdio_server_lists_exactly_six_tools():
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "tern_orchestrator"], env=dict(os.environ)
    )

    async def go():
        async with Client(stdio_client(params)) as client:
            return await client.list_tools()

    tools = asyncio.run(go()).tools
    assert {t.name for t in tools} == TOOLS
    assert all(t.description for t in tools)
    by_name = {t.name: t.annotations for t in tools}
    for name in ("orchestrator_capabilities", "delegate_status", "delegate_wait"):
        assert by_name[name] and by_name[name].read_only_hint is True
        assert by_name[name].destructive_hint is False
        assert by_name[name].open_world_hint is False
    for name in ("delegate_spawn", "delegate_send", "delegate_stop"):
        assert by_name[name] and by_name[name].read_only_hint is False
        assert by_name[name].destructive_hint is False
        assert by_name[name].open_world_hint is False


@pytest.mark.parametrize("field", ["provider", "prompt", "cwd"])
def test_required_arguments(fake, repo, field):
    args = {"provider": "claude", "prompt": "hi", "cwd": str(repo)}
    del args[field]
    (is_error, message), = call(("delegate_spawn", args))
    assert is_error and field in message


def test_delegate_stop_blocked_inside_worker(fake, monkeypatch):
    monkeypatch.setenv(jobs.WORKER_FLAG, "1")
    (is_error, message), = call(("delegate_stop", {"delegate_id": "claude-000000"}))
    assert is_error and "itself a delegate" in message


def test_ask_strips_api_key_vars(monkeypatch):
    for var in providers.API_KEY_VARS:
        monkeypatch.setenv(var, "secret-key")
    out = _ask(
        [
            sys.executable,
            "-c",
            "import os, json; print(json.dumps([k for k in os.environ if k in "
            + repr(list(providers.API_KEY_VARS))
            + "]))",
        ]
    )
    assert json.loads(out) == []
    assert (
        _ask(
            [
                sys.executable,
                "-c",
                "import os; print(os.environ.get('AGY_CLI_DISABLE_AUTO_UPDATE', ''))",
            ]
        )
        == "true"
    )


def test_server_instructions_include_operating_contract():
    inst = server.instructions or ""
    for token in (
        "orchestrator_capabilities",
        *(f"{s['provider']}/{s['model']}" for s in panel.SLOTS.values()),
        "30",
        "lane_rules",
        "routes.toml",
        "stand alone",
    ):
        assert token in inst


@pytest.mark.parametrize("provider, effort", [("codex", "xhigh"), ("codex", "ultra"), ("claude", "max")])
def test_a_costly_effort_needs_the_owner_first(monkeypatch, provider, effort):
    started = []
    monkeypatch.delenv(jobs.WORKER_FLAG, raising=False)
    monkeypatch.setattr(jobs, "spawn", lambda *a: started.append(a) or "id")
    monkeypatch.setattr("tern_orchestrator.server._started", lambda *a: {})
    monkeypatch.setattr("tern_orchestrator.server._describe", lambda p: {"available": True})
    args = {"provider": provider, "prompt": "hi", "cwd": "C:/x", "effort": effort}
    (refused, message), = call(("delegate_spawn", args))
    assert refused and "owner" in message and "confirm_effort=true" in message and not started
    results = call(("delegate_spawn", {**args, "confirm_effort": True}), ("delegate_spawn", {**args, "effort": "high"}))
    assert not any(e for e, _ in results), results
    assert [a[4] for a in started] == [effort, "high"]


def test_spawn_refuses_a_spent_provider_but_not_an_unseen_login(monkeypatch):
    started = []
    monkeypatch.delenv(jobs.WORKER_FLAG, raising=False)
    monkeypatch.setattr(jobs, "spawn", lambda *a: started.append(a) or "id")
    monkeypatch.setattr("tern_orchestrator.server._started", lambda *a: {})
    state = {"available": False, "quota_exhausted": True, "problem": "quota exhausted: 5h 100% used"}
    monkeypatch.setattr("tern_orchestrator.server._describe", lambda p: state)
    args = {"provider": "claude", "prompt": "hi", "cwd": "C:/x"}
    (refused, message), = call(("delegate_spawn", args))
    assert refused and "5h 100% used" in message and "centaur route" in message and not started
    state = {"available": False, "quota_exhausted": False, "problem": "no login visible"}
    (refused, _), = call(("delegate_spawn", args))
    assert not refused and len(started) == 1


@pytest.mark.parametrize("name", list(providers.PROVIDERS))
def test_a_check_that_could_not_run_is_not_a_missing_login(monkeypatch, tmp_path, name):
    p = providers.PROVIDERS[name]
    # Runs, and has no login to show.
    monkeypatch.setattr("tern_orchestrator.providers.find_exe", lambda _: [sys.executable, "-c", "raise SystemExit(1)"])
    info = _describe(p)
    assert (info["reason"], info["available"]) == ("no_login", False)
    assert info["problem"] == "no login visible (signed out, or this shell is sandboxed)"
    # Can't be started at all.
    monkeypatch.setattr("tern_orchestrator.providers.find_exe", lambda _: [str(tmp_path / "gone.exe")])
    info = _describe(p)
    assert (info["reason"], info["logged_in"]) == ("probe_failed", False)
    assert "could not be started" in info["problem"] and "login_failure" not in info

    def too_slow(*args, **kw):
        raise subprocess.TimeoutExpired("x", 25)

    monkeypatch.setattr("tern_orchestrator.server.subprocess.run", too_slow)
    info = _describe(p)
    assert info["reason"] == "probe_failed" and "in time" in info["problem"]


def test_claude_facts_and_capabilities_align_with_model_panel(monkeypatch):
    monkeypatch.setattr(
        "tern_orchestrator.server._ask",
        lambda exe, *args: (
            json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"})
            if args == ("auth", "status")
            else "claude 2.1.346"
        ),
    )
    monkeypatch.setattr("tern_orchestrator.providers.find_exe", lambda p: [p.exe])

    expected = [s["model"] for s in panel.SLOTS.values() if s["provider"] == "claude"]
    assert len(expected) == 2
    claude = _describe(providers.PROVIDERS["claude"])
    assert claude["available"] is True
    assert claude["default_model"] == panel.SLOTS["opus"]["model"]
    assert claude["models"] == expected
    assert claude["recommended_models"] == expected
    assert _claude_facts(["claude"])["models"] == expected


def test_compact_mcp_preserves_full_result(fake, repo):
    results = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "EDIT", "cwd": str(repo),
                            "compact": True, "label": "\U0001f680" * 20}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "compact": True}),
        ("delegate_status", lambda o: {"delegate_id": o[0][1]["delegate_id"], "compact": True}),
        ("delegate_status", lambda o: {"delegate_id": o[0][1]["delegate_id"]}),
        ("delegate_status", {"compact": True}),
    )
    assert not any(error for error, _ in results), results
    spawned, waited, short, full, recent = (body for _, body in results)
    assert waited["done"] and waited["delegates"] == [short]
    assert short["status"] == "completed" and short["new_file_count"] == 1
    assert short["diff_summary"] == full["changes"]["diff_stat"].splitlines()[-1].strip()
    assert full["changes"]["new_files"] == ["brand_new.txt"]
    assert "changes" not in short and "cwd" not in spawned
    assert recent["delegates"][0]["delegate_id"] == short["delegate_id"]
    assert "cwd" not in recent["delegates"][0]
    assert full["label"] == "\U0001f680" * 20


def test_compact_errors_and_boundaries():
    from tern_orchestrator.server import _view

    state = {
        "status": "failed", "error": "denied\n" + "x" * 300, "denied": ["write"],
        "rescued": "a blocked command ended the run; resuming it once", "text": "a" * 240, "stderr": "verbose", "changes": {
            "error": "snapshot failed", "new_files": ["file"], "more_new_files": 4,
        },
        "worktree": {"branch": "tern/test", "note": "dirty base", "path": "C:/wt"},
    }
    short = _view(state, True)
    assert short["error"] == "denied " + "x" * 232 + "\u2026"
    assert short["text"] == state["text"]
    assert short["denied_count"] == 1 and short["new_file_count"] == 5
    assert short["rescued"].startswith("a blocked command")
    assert short["worktree_path"] == "C:/wt"
    assert short["note"] == "dirty base" and short["changes_error"] == "snapshot failed"
    assert "stderr" not in short and _view(state, False)["stderr"] == "verbose"
    assert len(_view(dict(state, text="a" * 241), True)["text"]) == 240
    label = "\U0001f680" * 20
    assert jobs.tab_label({"label": label, "compact": True}) == label[:7] + "\u2026"
    assert jobs.tab_label({"label": label}) == label


def test_grouped_compact_wait_survives_structured_error(monkeypatch):
    states = {
        "claude-aaaaaa": {
            "delegate_id": "claude-aaaaaa", "status": "failed", "turn": 1,
            "error": {"type": "auth", "message": "please run /login"},
            "text": ["partial", {"n": 1}], "stderr": "  Error:\n  not\tlogged in  " + "y" * 400,
        },
        "codex-bbbbbb": {
            "delegate_id": "codex-bbbbbb", "status": "completed", "turn": 1, "text": "fine",
        },
    }
    monkeypatch.setattr(jobs, "status", lambda i, full=True: states[i])
    (is_error, body), (s_err, short) = call(
        ("delegate_wait", {"delegate_ids": list(states), "timeout_s": 0, "compact": True}),
        ("delegate_status", {"delegate_id": "claude-aaaaaa", "compact": True}),
    )
    assert not is_error and not s_err, body
    bad, good = body["delegates"]
    assert good == {"delegate_id": "codex-bbbbbb", "status": "completed", "turn": 1, "text": "fine"}
    assert json.loads(bad["error"]) == states["claude-aaaaaa"]["error"]
    assert bad["text"].startswith('["partial"')
    assert short == bad
    hint = bad["stderr_hint"]
    assert hint.startswith("Error: not logged in yyy") and len(hint) == 240


def test_stderr_hint_only_for_failed_or_lost():
    from tern_orchestrator.server import _view

    base = {"status": "completed", "stderr": "warning: noise"}
    assert "stderr_hint" not in _view(base, True)
    assert _view(dict(base, status="lost"), True)["stderr_hint"] == "warning: noise"
    assert "stderr_hint" not in _view(dict(base, status="failed", stderr="  \n "), True)
    assert "stderr_hint" not in _view(dict(base, status="failed"), False)
    with_mod = _view(
        {
            "status": "completed",
            "changes": {"modified_untracked": ["u.txt"], "more_modified_untracked": 3},
        },
        True,
    )
    assert with_mod["modified_untracked_count"] == 4


def test_delegate_send_compact(fake, repo):
    results = call(
        ("delegate_spawn", {"provider": "claude", "prompt": "EDIT", "cwd": str(repo), "compact": True}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "timeout_s": 40}),
        ("delegate_send", lambda o: {"delegate_id": o[0][1]["delegate_id"], "prompt": "more",
                                     "compact": True}),
        ("delegate_wait", lambda o: {"delegate_ids": [o[0][1]["delegate_id"]], "timeout_s": 40}),
    )
    assert not any(e for e, _ in results), results
    sent = results[2][1]
    assert sent["turn"] == 2 and sent["status"] in (*jobs.ACTIVE, "completed")
    assert "cwd" not in sent and "prompt" not in sent
    assert results[3][1]["done"]


def test_claude_quota_exhaustion_marks_provider_unavailable(monkeypatch):
    usage_payload = json.dumps(
        {
            "local_command": "usage",
            "result": (
                "Current session: 0% used\n"
                "Current week (all models): 100% used · resets Dec 21, 9am (America/Los_Angeles)\n"
            ),
        }
    )

    def fake_ask(exe, *args):
        if args == ("auth", "status"):
            return json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro"})
        if args[:2] == ("-p", "/usage"):
            return usage_payload
        return "claude 2.1.346"

    monkeypatch.setattr("tern_orchestrator.server._ask", fake_ask)
    monkeypatch.setattr("tern_orchestrator.providers.find_exe", lambda p: [p.exe])

    info = _describe(providers.PROVIDERS["claude"])
    assert info["logged_in"] is True
    assert info["quota_exhausted"] is True and info["reason"] == "exhausted"
    assert info["available"] is False
    assert "100% used" in info["problem"]
    assert "Dec 21, 9am" in info["problem"]
    assert info["quota"]["exhausted"] is True


def test_claude_quota_ignores_non_local_usage_response(monkeypatch):
    def fake_ask(exe, *args):
        if args == ("auth", "status"):
            return json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro"})
        if args[:2] == ("-p", "/usage"):
            return json.dumps({"result": "Current week (all models): 100% used"})
        return "claude 2.1.346"

    monkeypatch.setattr("tern_orchestrator.server._ask", fake_ask)
    monkeypatch.setattr("tern_orchestrator.providers.find_exe", lambda p: [p.exe])

    info = _describe(providers.PROVIDERS["claude"])
    assert info["available"] is True
    assert info["quota_exhausted"] is False
    assert info["quota"] is None


def test_codex_quota_reads_rollout_and_handles_expiry(tmp_path):
    sessions = tmp_path / "sessions" / "2026"
    sessions.mkdir(parents=True)
    log = sessions / "rollout-1.jsonl"
    now = 1_800_000_000.0
    event = {
        "timestamp": "2026-12-20T22:00:00Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": 100, "window_minutes": 300, "resets_at": now + 1800},
                "secondary": {"used_percent": 45, "window_minutes": 10080, "resets_at": now + 86400},
            },
        },
    }
    log.write_text(json.dumps(event) + "\n", encoding="utf-8")
    os.utime(log, (now, now))

    active = _codex_quota(tmp_path, now=now)
    assert active is not None and active["exhausted"] is True
    assert "5h 100% used" in active["exhausted_reason"]

    # After the 5h window resets, Codex is no longer exhausted.
    after_reset = _codex_quota(tmp_path, now=now + 3600)
    assert after_reset is not None and after_reset["exhausted"] is False


def test_agy_quota_checks_gemini_group_and_ignores_3p_group():
    raw = json.dumps(
        {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"window": "5h", "remaining_fraction": 0.53, "reset_time": "2026-12-21T09:00:00Z"},
                                {"window": "weekly", "remaining_fraction": 0.39, "reset_time": "2026-12-26T23:00:00Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"window": "5h", "remaining_fraction": 0.0, "reset_time": "2026-12-21T09:00:00Z"},
                            ],
                        },
                    ]
                }
            }
        }
    )
    ok_q = _parse_agy_quota(raw, now=1_797_830_000.0)
    assert ok_q is not None and ok_q["exhausted"] is False
    assert "5h 47% used" in ok_q["summary"]

    exhausted_raw = raw.replace("0.53", "0.0")
    bad_q = _parse_agy_quota(exhausted_raw, now=1_797_830_000.0)
    assert bad_q is not None and bad_q["exhausted"] is True
    assert "5h 100% used" in bad_q["exhausted_reason"]


def test_orchestrator_capabilities_lists_unavailable_providers(monkeypatch):
    def fake_describe(p):
        if p.name == "claude":
            return {"available": False, "logged_in": True, "quota_exhausted": True, "problem": "quota exhausted: 7d 100% used"}
        return {"available": True, "logged_in": True, "quota_exhausted": False}

    monkeypatch.setattr("tern_orchestrator.server._describe", fake_describe)
    monkeypatch.setattr("tern_orchestrator.tern.find_blocks", lambda _: [])
    monkeypatch.setattr("tern_orchestrator.tern.version", lambda: "tern 1.0")

    caps = orchestrator_capabilities()
    assert caps["unavailable_providers"] == ["claude"]
    assert caps["providers"]["claude"]["quota_exhausted"] is True
