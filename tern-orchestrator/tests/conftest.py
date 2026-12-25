import subprocess
import sys
import time
from pathlib import Path

import pytest

from tern_orchestrator import jobs, providers, recall, tern


def git(cwd, *args):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.name", "t")
    git(path, "config", "user.email", "t@example.com")
    (path / "tracked.txt").write_text("one\n")
    (path / "other.txt").write_text("one\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return path


@pytest.fixture(autouse=True)
def no_recall(monkeypatch):
    """The real `centaur` on this machine would add real notes to made-up briefs."""
    real = recall.lines
    monkeypatch.setattr(recall, "lines", lambda *_: "")
    return real


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """Real jobs and real worker processes; only Tern and the agent CLI are stand-ins."""
    monkeypatch.setenv("TERN_ORCH_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("TERN_ORCH_WORKTREES", str(tmp_path / "trees"))
    monkeypatch.delenv(jobs.WORKER_FLAG, raising=False)
    monkeypatch.delenv("TERN_PANE", raising=False)  # or workers rename the tab running the tests
    script = str(Path(__file__).with_name("fake_cli.py"))
    monkeypatch.setattr(providers, "find_exe", lambda p: [sys.executable, script])
    workers = []

    def new_tab(cwd, argv):
        out = (tmp_path / f"tab{len(workers)}.txt").open("wb")
        workers.append(
            subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        )
        return len(workers)

    monkeypatch.setattr(tern, "new_tab", new_tab)
    yield workers
    # Ask first: a sandbox can refuse taskkill, and an idle worker would then live forever.
    for job in (tmp_path / "state" / "jobs").glob("*"):
        (job / "shutdown").touch()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(w.poll() is None for w in workers):
        time.sleep(0.05)
    for worker in workers:
        if worker.poll() is None:
            subprocess.run(["taskkill", "/PID", str(worker.pid), "/T", "/F"], capture_output=True)
