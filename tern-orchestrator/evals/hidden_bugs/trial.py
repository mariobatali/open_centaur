"""Which bugs does a reviewer find by reading? Eight are hidden in a real change to this repo.

    uv run python evals/hidden_bugs/trial.py OUT                                  build the copies only
    uv run python evals/hidden_bugs/trial.py OUT codex:gpt-6.3-astra:high ...     and run these reviewers

Each reviewer gets its own copy with a neutral history and the same brief, and isn't told that
anything was planted. Runs cost quota. Score OUT/<n>-<provider>.md by hand against BUGS.
"""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BEFORE, AFTER = "35f3756", "5b08a02"  # the change under review: notes between delegates
SUBJECT = "Delegates on one job leave notes for each other; no nested helpers; Codex usage per turn"
SRC = "src/tern_orchestrator/"
# (file, the correct line, the planted one, what it breaks)
BUGS = [
    ("jobs.py", "oldest = max(since, time.time() - teamnotes.MAX_AGE_S)", "oldest = min(since, time.time() - teamnotes.MAX_AGE_S)",
     "no age limit on a spawn; a follow-up hears old notes again"),
    ("gitinfo.py", '"--git-common-dir"', '"--git-dir"', "worktrees of one repo don't share notes"),
    ("jobs.py", "        argv, stdin = build(prompt=prompt)\n        shared = 0\n", "        argv, stdin = build(prompt=prompt)\n",
     "notes dropped for length are still counted as passed on"),
    ("worker.py", 'result.get("thread_usage") or result.get("usage")', 'result.get("usage") or result.get("thread_usage")',
     "Codex usage is wrong from the third turn on"),
    ("jobs.py", 'last = (read_json(_turns(job_dir)[-1] / "spec.json")', 'last = (read_json(_turns(job_dir)[0] / "spec.json")',
     "the third turn repeats what the second was told"),
    ("server.py", 'jobs.shared_notes(delegate_id, out["turn"])', "jobs.shared_notes(delegate_id, 1)", "a follow-up reports the first turn's count"),
    ("cli.py", 'if state["turn"] != "?" and (folder := jobs.superseded(state["delegate_id"], state["turn"])):',
     'if folder := jobs.superseded(state["delegate_id"], state["turn"]):', "waiting crashes when a turn number was never read"),
    ("jobs.py", 'other["id"], at)\n        except (OSError, ValueError):', 'other["id"], at)\n        except OSError:',
     "one damaged record stops every spawn"),
]


def git(cwd: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, check=True, capture_output=True).stdout


def unpack(commit: str, into: Path, *paths: str) -> None:
    with tarfile.open(fileobj=io.BytesIO(git(REPO, "archive", commit, *paths))) as tar:
        tar.extractall(into, filter="data")


def build(folder: Path) -> None:
    folder.mkdir(parents=True)
    unpack(BEFORE, folder)
    git(folder, "init", "-q")
    for key, value in (("core.autocrlf", "false"), ("user.name", "dev"), ("user.email", "dev@example.invalid")):
        git(folder, "config", key, value)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "previous state")
    unpack(AFTER, folder, "src", "README.md")
    for file, right, wrong, _ in BUGS:
        path = folder / SRC / file
        text = path.read_bytes().decode("utf-8")
        if text.count(right) != 1:
            raise SystemExit(f"{file}: expected this once: {right!r}")
        path.write_bytes(text.replace(right, wrong).encode("utf-8"))
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", SUBJECT)
    (folder / "change.diff").write_bytes(git(folder, "show", "HEAD", "--format="))
    with (folder / ".git/info/exclude").open("a", encoding="utf-8") as exclude:
        exclude.write("change.diff\n")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        raise SystemExit(__doc__)
    out, reviewers = Path(sys.argv[1]).resolve(), [r.split(":") for r in sys.argv[2:]]
    for n in range(1, max(len(reviewers), 1) + 1):
        build(out / f"review-{n}")
    print(f"built in {out}")
    if not reviewers:
        return
    from tern_orchestrator import jobs

    brief = (HERE / "brief.md").read_text(encoding="utf-8")
    running = {
        jobs.spawn(provider, brief, str(out / f"review-{n}"), model, effort, access="read", label=f"review {n}", notes="off"): f"{n}-{provider}"
        for n, (provider, model, effort) in enumerate(reviewers, 1)
    }
    while running:
        time.sleep(2)
        for delegate_id, name in list(running.items()):
            state = jobs.status(delegate_id)
            if state["status"] not in jobs.ACTIVE:
                (out / f"{name}.md").write_text(state.get("text") or str(state.get("error")), encoding="utf-8")
                print(f"{name}: {state['status']} after {state.get('seconds')}s, {state.get('usage')}", flush=True)
                del running[delegate_id]


if __name__ == "__main__":
    main()
