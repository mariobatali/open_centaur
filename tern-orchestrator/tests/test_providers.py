import json

import pytest

from tern_orchestrator import DelegateError, panel, providers

# Trimmed from what the CLIs printed on 2026-12-12 (claude 2.1.346, codex 0.177.3, agy 1.5.30).
CLAUDE_OK = (
    '{"session_id":"46322609-47a3-4049-bec9-64376e813eec","usage":{"output_tokens":5},'
    '"permission_denials":[],"is_error":false,"subtype":"success","result":"PONG","type":"result"}'
)
CODEX_LIMIT = """\
{"type":"thread.started","thread_id":"01a26bbc-cbf3-7c31-a7a4-e24c987277a5"}
{"type":"turn.started"}
{"type":"error","message":"You've hit your usage limit. Try again at 1:06 PM."}
{"type":"turn.failed","error":{"message":"You've hit your usage limit. Try again at 1:06 PM."}}
"""
AGY_OK = (
    '{"conversation_id":"3e9b96ed-d62b-4022-963d-6a62eeea6060","status":"SUCCESS",'
    '"response":"PONG\\n","num_turns":1,"usage":{"total_tokens":19590}}'
)
AGY_DENIED = (
    '{"conversation_id":"d2ff4c10-f92a-4c11-bcef-a8bb6aa2a90d","status":"SUCCESS","response":"",'
    '"denied_actions":[{"action":"command","display_name":"Bash"}]}'
)
AGY_BAD_MODEL = '{"conversation_id":"","status":"ERROR","response":"","error":"invalid model"}'


def build(provider, prompt="do it", **kw):
    return providers.build_command(provider, [provider], prompt, r"C:\it's here", **kw)


def test_claude_command():
    argv, stdin = build("claude", model="opus", effort="high", new_session_id="abc")
    assert argv[:4] == ["claude", "-p", "--output-format", "json"]
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--permission-mode") + 1] == "auto"
    assert argv[argv.index("--model") + 1] == "opus"
    assert argv[argv.index("--session-id") + 1] == "abc"
    assert stdin == "do it"  # never on the command line


def test_claude_resume_replaces_the_new_session():
    argv, _ = build("claude", resume="abc", new_session_id="abc")
    assert argv[argv.index("--resume") + 1] == "abc"
    assert "--session-id" not in argv


def test_claude_delegates_can_not_start_subagents():
    assert "--disallowedTools=Agent" in build("claude")[0]
    assert "Agent" not in build("claude", access="read")[0][build("claude", access="read")[0].index("--tools") + 1]


def test_codex_command():
    argv, stdin = build("codex", model="gpt-6.3-astra", effort="medium")
    assert argv[:5] == ["codex", "exec", "--json", "--sandbox", "workspace-write"]
    assert "model_reasoning_effort=medium" in argv
    assert "approval_policy=never" in argv
    assert "mcp_servers.tern-orchestrator={command='tern-orch',enabled=false}" in argv
    assert "--skip-git-repo-check" not in argv
    assert argv.index("--no-subagents") < argv.index("-c")
    assert argv[-1] == "-" and stdin.endswith("do it")
    assert r"Set-Location -LiteralPath 'C:\it''s here';" in stdin


def test_codex_resume_puts_options_before_the_subcommand():
    argv, _ = build("codex", resume="id-1", effort="low", in_git=False)
    assert argv[-3:] == ["resume", "id-1", "-"]
    assert "--no-subagents" not in argv  # Codex 0.180+ rejects --no-subagents on resume; retained from turn 1
    assert argv.index("--sandbox") < argv.index("resume")
    assert argv.index("--skip-git-repo-check") < argv.index("resume")


def test_agy_command_attaches_the_prompt_and_uses_the_subscription():
    argv, stdin = build("agy", prompt="--say hi", resume="c-1")
    assert argv[-1] == "-p=--say hi"
    assert json.loads(argv[argv.index("--settings") + 1]) == {"modelProvider": ""}
    assert argv[argv.index("--conversation") + 1] == "c-1"
    assert stdin is None


def test_agy_prompt_too_long_for_windows():
    with pytest.raises(DelegateError, match="too long"):
        build("agy", prompt="x" * 33_000)


def test_read_access_blocks_edits_everywhere():
    claude = build("claude", access="read")[0]
    assert "--disallowedTools=Bash,Edit,Write,NotebookEdit" in claude
    assert "--strict-mcp-config" in claude and "--restricted" in claude
    assert claude[claude.index("--tools") + 1] == "Read,Grep,Glob"
    assert "read-only" in build("codex", access="read")[0]
    argv = build("agy", access="read")[0]
    assert argv[argv.index("--mode") + 1] == "plan"
    assert argv[-1] == f"-p={providers.AGY_READ_NOTE}do it"
    assert providers.AGY_READ_NOTE not in build("agy")[0][-1]


def test_agy_read_note_names_what_ends_the_session_and_a_folder_without_git():
    assert "git -C" in providers.AGY_READ_NOTE and "outside this workspace" in providers.AGY_READ_NOTE
    bare = build("agy", access="read", in_git=False)[0][-1]
    assert bare == f"-p={providers.AGY_READ_NOTE}{providers.AGY_NO_GIT_NOTE}do it"
    assert "not inside a git repository" in bare
    assert build("agy", access="write", in_git=False)[0][-1] == "-p=do it"


@pytest.mark.parametrize(
    "command, allowed",
    [
        ("git diff", True),
        ("git diff --stat", True),
        ("git log --oneline -5", True),
        ("git show HEAD:README.md", True),
        ("git status -s", True),
        ("git blame -L 1,5 src/foo-o.py", True),
        ("git diff HEAD~1..HEAD -- src/foo.py", True),
        ("git diff --no-ext-diff", True),
        ("git diff -C", True),
        ("git show -c", False),
        ("git show -ccore.pager=other", False),
        ("git log --config-env core.pager=other", False),
        ("git status --work-tree=elsewhere", False),
        ("git show --upload-pack other", False),
        ("git diff -oout.txt", False),
        ("git push", False),
        ("git diff; rm -rf .", False),
        ("git diff > out.txt", False),
        ("git diff && git commit", False),
        ("git log --oneline; Get-Content calc.py", False),
        ("git diff --output=review.txt", False),
        ("git diff --output review.txt", False),
        ("git diff -o x", False),
        ("git diff --ext-diff", False),
        ("git diff --textconv", False),
        ("git diff --exec-path=/tmp", False),
        ("git diff --git-dir=/tmp", False),
        ("git -c core.pager=calc diff", False),
        ('git diff "--output=evil.txt"', False),
        ("git diff '--output=evil.txt'", False),
        ('git diff --output"=evil.txt"', False),
        ("git diff (New-Item evil.txt)", False),
        (r"git diff \--output=evil.txt", False),
        ("git diff \u201c--output=evil.txt\u201d", False),
        ("git diff --out^put=evil.txt", False),
    ],
)
def test_agy_read_rule(command, allowed):
    import re

    allow_pat = providers.AGY_READ_RULE.removeprefix("command(regex:").removesuffix(")")
    deny_pat = providers.AGY_READ_DENY_RULE.removeprefix("command(regex:").removesuffix(")")
    # agy is Go (RE2), which rejects Perl lookahead/lookbehind syntax.
    assert "(?" not in allow_pat and "(?" not in deny_pat
    effective = bool(re.fullmatch(allow_pat, command)) and not bool(re.fullmatch(deny_pat, command))
    assert effective is allowed


def test_agy_read_permissions_include_allow_and_deny():
    argv, _ = build("agy", access="read")
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["permissions"] == {
        "allow": [providers.AGY_READ_RULE],
        "deny": [providers.AGY_READ_DENY_RULE],
    }


def test_claude_defaults_and_explicit_overrides():
    claude = providers.get("claude")
    assert claude.default_model == panel.SLOTS["opus"]["model"]
    assert claude.default_effort == "medium"
    codex = providers.get("codex")
    assert codex.default_model == panel.SLOTS["astra"]["model"]
    assert codex.default_effort == "medium"
    agy = providers.get("agy")
    assert agy.default_model == panel.SLOTS["helium"]["model"]
    assert agy.default_effort == "medium"
    for model in ("fable", "opus", "sonnet", "haiku"):
        providers.check_options(claude, model, "high", "write")
    argv, _ = build("claude", model="opus", effort="high")
    assert argv[argv.index("--model") + 1] == "opus"
    assert argv[argv.index("--effort") + 1] == "high"


@pytest.mark.parametrize("model", ["a b", "x&calc", "%PATH%", '"', "-c", ""])
def test_odd_model_ids_never_reach_a_shell(model):
    with pytest.raises(DelegateError):
        providers.check_options(providers.get("codex"), model, None, "write")


def test_unknown_options_are_named():
    with pytest.raises(DelegateError, match="ultra"):
        providers.check_options(providers.get("claude"), None, "ultra", "write")
    with pytest.raises(DelegateError, match="claude, codex, agy"):
        providers.get("gemini")


def test_parse_claude():
    out = providers.parse_output("claude", CLAUDE_OK, 0)
    assert (out["ok"], out["text"]) == (True, "PONG")
    assert out["session_id"] == "46322609-47a3-4049-bec9-64376e813eec"


def test_parse_codex_success_takes_the_last_message():
    events = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "looking"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
        {"type": "turn.completed", "usage": {"output_tokens": 2}},
    ]
    out = providers.parse_output("codex", "\n".join(map(json.dumps, events)), 0)
    assert (out["ok"], out["text"], out["session_id"]) == (True, "done", "t")


def test_parse_codex_usage_limit_keeps_the_session_for_a_retry():
    out = providers.parse_output("codex", CODEX_LIMIT, 1)
    assert not out["ok"]
    assert "usage limit" in out["error"]
    assert out["session_id"] == "01a26bbc-cbf3-7c31-a7a4-e24c987277a5"


def test_parse_agy():
    assert providers.parse_output("agy", AGY_OK, 0)["text"] == "PONG\n"
    bad = providers.parse_output("agy", AGY_BAD_MODEL, 1)
    assert (bad["ok"], bad["error"], bad["session_id"]) == (False, "invalid model", None)


def agy_step(state, name="run_command", **params):
    info = {"name": name, "parameters": params}
    step = {"step_index": 2, "state": state, "step_type": "tool", "tool_name": name, "tool_info": info}
    return json.dumps({"event": "step_update", "step_update": step})


def test_parse_agy_event_stream():
    # Trimmed from agy 1.6.1 with --output-format stream-json, 2026-12-23.
    init = '{"event":"init","conversation_id":"c-1","init":{"model":"gemini-helium"}}'
    done = json.dumps({"event": "result", "result": json.loads(AGY_OK)})
    denied = json.dumps({"event": "result", "result": json.loads(AGY_DENIED)})
    out = providers.parse_output("agy", "\n".join([init, agy_step("DONE"), done]), 0)
    assert (out["ok"], out["text"], out["usage"]) == (True, "PONG\n", {"total_tokens": 19590})
    assert out["session_id"] == "3e9b96ed-d62b-4022-963d-6a62eeea6060"
    out = providers.parse_output("agy", f"{init}\n{denied}", 0)
    assert not out["ok"] and out["denied"] == ["Bash"]
    # Killed before a result: still resumable.
    out = providers.parse_output("agy", init, 1)
    assert not out["ok"] and out["session_id"] == "c-1"


def test_agy_tools_show_while_they_run():
    start = providers.parse_stream_event("agy", agy_step("ACTIVE", CommandLine="git status"))
    assert (start["kind"], start["tool"], start["target"]) == ("tool_start", "bash", "git status")
    end = providers.parse_stream_event("agy", agy_step("ERROR", CommandLine="python -V"))
    assert (end["kind"], end["id"], end["exit_code"]) == ("tool_end", start["id"], 1)
    assert providers.parse_stream_event("agy", agy_step("CANCELED"))["exit_code"] == 1
    assert providers.parse_stream_event("agy", agy_step("WAITING")) is None, "not finished"
    read = providers.parse_stream_event("agy", agy_step("DONE", "read_file", Path="C:/a.txt"))
    assert (read["tool"], read["target"], read["exit_code"]) == ("read", "C:/a.txt", 0)
    assert providers.describe_event("agy", agy_step("ACTIVE", CommandLine="git status")) == "$ git status"
    for junk in ("", "[1]", '{"step_update":3}', '{"step_update":{"step_type":"tool","tool_info":[]}}'):
        providers.parse_stream_event("agy", junk)
        providers.describe_event("agy", junk)


def test_agy_empty_success_is_a_failure():
    out = providers.parse_output("agy", AGY_DENIED, 0)
    assert not out["ok"]
    assert "Bash" in out["error"]


@pytest.mark.parametrize("provider", list(providers.PROVIDERS))
@pytest.mark.parametrize("stdout", ["", "not json", "[1]", '{"half":'])
def test_garbage_is_a_failure_with_a_reason(provider, stdout):
    out = providers.parse_output(provider, stdout, 1)
    assert not out["ok"] and out["error"]


def test_codex_commands_read_plainly_in_the_tab():
    # As codex 0.177.3 printed it, with the folder note in effect.
    command = "\"C:\\\\Users\\\\me\\\\pwsh.exe\" -Command \"Set-Location -LiteralPath 'C:\\\\it''s'; git status\""
    event = {"type": "item.started", "item": {"type": "command_execution", "command": command}}
    assert providers.describe_event("codex", json.dumps(event)) == "$ git status"
    assert providers.describe_event("codex", "not json") is None
    assert providers.describe_event("claude", json.dumps(event)) is None


def test_usage_is_only_totals():
    out = providers.parse_output(
        "claude",
        '{"type":"result","subtype":"success","result":"x","usage":{"output_tokens":5,"cache":{"a":1}}}',
        0,
    )
    assert out["usage"] == {"output_tokens": 5}


def test_success_with_a_bad_exit_code_is_a_failure():
    assert not providers.parse_output("claude", CLAUDE_OK, 1)["ok"]


@pytest.mark.parametrize(
    "provider, events",
    [
        (
            "claude",
            [
                {
                    "type": "result",
                    "result": {"a": 1},
                    "errors": {"problem": 1},
                    "permission_denials": [None],
                    "usage": "invalid",
                }
            ],
        ),
        (
            "agy",
            [
                {
                    "status": "ERROR",
                    "response": ["a"],
                    "denied_actions": [None],
                    "error": {"problem": 1},
                }
            ],
        ),
        (
            "codex",
            [
                {"type": "item.completed", "item": 3},
                {"type": "item.completed", "item": {"type": "agent_message", "text": ["a"]}},
                {"type": "turn.failed", "error": {"message": {"problem": 1}}},
            ],
        ),
    ],
)
def test_structured_results_and_errors_are_strings(provider, events):
    parsed = providers.parse_output(provider, "\n".join(map(json.dumps, events)), 1)
    assert not parsed["ok"] and parsed["usage"] is None
    assert "a" in parsed["text"].strip()
    assert "problem" in parsed["error"].strip()


@pytest.mark.parametrize(
    "item",
    [
        None,
        42,
        ["broken"],
        {"type": "command_execution", "command": {}},
        {"type": "agent_message", "text": [1]},
    ],
)
def test_malformed_stream_items_are_ignored(item):
    for kind in ("item.started", "item.completed"):
        line = json.dumps({"type": kind, "item": item})
        assert providers.parse_stream_event("codex", line) is None
        assert providers.describe_event("codex", line) is None


def test_malformed_changes_do_not_hide_valid_paths():
    changes = [None, "bad", {"path": {}}, {"path": "good.py"}]
    line = json.dumps(
        {"type": "item.completed", "item": {"type": "file_change", "changes": changes}}
    )
    assert providers.parse_stream_event("codex", line)["target"] == "good.py"
    assert providers.describe_event("codex", line) == "± change good.py"


def test_agy_read_deny_blocks_abbreviated_git_flags_and_no_index():
    import re

    deny = re.compile(providers.AGY_READ_DENY_RULE.removeprefix("command(regex:").removesuffix(")"))
    for bad in (
        "git diff --ext-dif",
        "git diff --textcon",
        "git diff --no-index /etc/hosts /dev/null",
        "git status --work-t=/tmp",
    ):
        assert deny.fullmatch(bad), f"expected deny for {bad}"
    for good in (
        "git log --oneline -n 5",
        "git diff --stat --no-ext-diff HEAD~1",
    ):
        assert not deny.fullmatch(good), f"unexpected deny for {good}"
