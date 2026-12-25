"""Stands in for an agent CLI. The prompt says what to do; output has Claude's JSON shape,
or agy's event stream when it is asked for."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path



def agy(args: list[str]) -> None:
    """Events trimmed from what agy 1.6.1 printed on 2026-12-23."""
    prompt = next(a for a in args if a.startswith("-p=")).removeprefix("-p=")
    resumed = args[args.index("--conversation") + 1] if "--conversation" in args else None
    runs = Path("runs.jsonl")
    with runs.open("a", encoding="utf-8") as log:
        log.write(json.dumps({"resumed": resumed, "prompt": prompt}) + "\n")
    first = len(runs.read_text(encoding="utf-8").splitlines()) == 1
    if "NEVER_STARTS" in prompt or ("STARTS_LATE" in prompt and first) or (
        resumed and Path("resume-hangs").exists()
    ):
        time.sleep(120)

    def say(event: str, **body) -> None:
        print(json.dumps({"event": event, event: body}), flush=True)

    def tool(state: str, **more) -> None:
        info = {"name": "run_command", "parameters": {"CommandLine": "python --version"}}
        say(
            "step_update",
            step_index=2,
            state=state,
            step_type="tool",
            tool_name="run_command",
            tool_info={**info, **more},
        )

    def result(text: str, **more) -> None:
        usage = {"input_tokens": 10, "output_tokens": 1}
        say("result", conversation_id="c-1", status="SUCCESS", response=text, usage=usage, **more)

    if "stream-json" not in args:  # plain json: nothing until the end
        blocked = [{"action": "command", "display_name": "Bash"}] if "PLAIN_BLOCK" in prompt else []
        time.sleep(0 if blocked else 3)
        text = "" if blocked else "plain"
        done = {"conversation_id": "c-1", "status": "SUCCESS", "response": text}
        print(json.dumps({**done, "denied_actions": blocked}))
        return
    print(json.dumps({"event": "init", "conversation_id": "c-1", "init": {}}), flush=True)
    if "GOES_QUIET" in prompt:
        time.sleep(120)
    if "NOISY" in prompt:  # working, but it only says so on stderr
        for _ in range(8):
            time.sleep(0.5)
            print("still indexing", file=sys.stderr, flush=True)
    tool("ACTIVE")
    if first and "LEAVE_READER" in prompt:  # a process that prints into this run's pipe later on
        step = {"step_index": 2, "state": "DONE", "step_type": "tool", "tool_name": "run_command"}
        late = json.dumps({"event": "step_update", "step_update": step})
        code = f"import time; time.sleep(2.5); print({late!r}, flush=True)"
        subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.DEVNULL)
    if "SLOW_TOOL" in prompt or (resumed and Path("slow-tool").exists()):
        time.sleep(4)
    if Path("block-again").exists() or ("BLOCKED" in prompt and not resumed):
        tool("ERROR", error={"type": "TOOL_ERROR", "message": "permission check failed"})
        result("", denied_actions=[{"action": "command", "display_name": "Bash"}])
    else:
        tool("DONE", output="Python 3.12")
        result(f"answered after {len(runs.read_text(encoding='utf-8').splitlines())} run(s)")


args = sys.argv[1:]
if any(a.startswith("-p=") for a in args):
    agy(args)
    sys.exit(0)
prompt = sys.stdin.buffer.read().decode("utf-8")
session = next((args[args.index(f) + 1] for f in ("--resume", "--session-id") if f in args), None)

if "EDIT" in prompt:
    Path("tracked.txt").write_text("changed by delegate\n")
    Path("brand_new.txt").write_text("hi\n")
if "SLEEP" in prompt:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    Path("pids.json").write_text(json.dumps([os.getpid(), child.pid]))
    time.sleep(120)
if "LEAVE_SERVER" in prompt:  # a background process that keeps our stdout open
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"])
    Path("pids.json").write_text(json.dumps([child.pid]))
if "CRASH" in prompt:
    print("boom: no login", file=sys.stderr)
    sys.exit(3)

keys = [k for k in os.environ if k.endswith("_API_KEY")]
print(
    json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": f"echo:{prompt}|resumed:{'--resume' in args}|keys:{keys}",
            "session_id": session,
            "permission_denials": [],
            "usage": {"output_tokens": 1},
        }
    )
)
