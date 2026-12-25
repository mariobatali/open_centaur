import subprocess

import pytest
from conftest import git

from tern_orchestrator import DelegateError, gitinfo


def test_only_the_delegates_changes_are_reported(repo):
    (repo / "other.txt").write_text("my own uncommitted edit\n")
    (repo / "mine.txt").write_text("my own new file\n")
    before = git(repo, "status", "--porcelain")
    snap = gitinfo.snapshot(repo)
    assert git(repo, "status", "--porcelain") == before  # nothing was disturbed
    assert git(repo, "stash", "list") == ""

    (repo / "tracked.txt").write_text("two\n")
    (repo / "new é.txt").write_text("x\n")
    out = gitinfo.changes(snap)
    assert "tracked.txt" in out["diff_stat"] and "1 file changed" in out["diff_stat"]
    assert "other.txt" not in out["diff_stat"]
    assert out["new_files"] == ["new é.txt"]


def test_commits_made_by_the_delegate_still_count(repo):
    snap = gitinfo.snapshot(repo)
    (repo / "tracked.txt").write_text("two\n")
    git(repo, "commit", "-qam", "work")
    assert "tracked.txt" in gitinfo.changes(snap)["diff_stat"]


def test_outside_a_repo(tmp_path):
    assert gitinfo.snapshot(tmp_path) is None
    assert gitinfo.changes(None) is None
    with pytest.raises(DelegateError, match="git repository"):
        gitinfo.add_worktree(tmp_path, tmp_path / "trees", "codex-000000")


def test_repo_without_commits(tmp_path):
    git(tmp_path, "init", "-q")
    snap = gitinfo.snapshot(tmp_path)
    (tmp_path / "a.txt").write_text("x\n")
    git(tmp_path, "add", "-A")
    assert "a.txt" in gitinfo.changes(snap)["diff_stat"]


def test_worktree_keeps_the_subfolder_and_flags_uncommitted_work(repo, tmp_path):
    (repo / "sub").mkdir()
    (repo / "sub" / "f.txt").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "sub")
    (repo / "tracked.txt").write_text("uncommitted\n")
    tree = gitinfo.add_worktree(repo / "sub", tmp_path / "trees", "agy-0a0b0c")
    assert tree["branch"] == "tern/agy-0a0b0c"
    assert tree["cwd"].endswith("sub")
    assert tree["uncommitted_left_behind"]
    gitinfo.drop_unused_worktree(tree)
    assert "agy-0a0b0c" not in git(repo, "worktree", "list") + git(repo, "branch")


def test_read_only_snapshot_skips_git_stash_create(repo, monkeypatch):
    seen_args = []
    real_git = gitinfo._git

    def spy_git(cwd, *args, **kwargs):
        seen_args.append(args)
        return real_git(cwd, *args, **kwargs)

    monkeypatch.setattr(gitinfo, "_git", spy_git)
    (repo / "other.txt").write_text("pre-existing dirty edit\n")
    snap = gitinfo.snapshot(repo, read_only=True)
    assert snap is not None
    assert snap["base"] == git(repo, "rev-parse", "HEAD").strip()
    assert not any(a[:2] == ("stash", "create") for a in seen_args)
    # Pre-existing uncommitted edits are NOT misattributed to a read-only delegate.
    assert gitinfo.changes(snap) == {"diff_stat": "", "new_files": []}
    # A real edit to a DIFFERENT file during the run reports ONLY that file, not other.txt.
    (repo / "tracked.txt").write_text("changed during run\n")
    diff_stat = gitinfo.changes(snap)["diff_stat"]
    assert "tracked.txt" in diff_stat
    assert "other.txt" not in diff_stat


def test_worktree_rejects_untracked_subfolder_and_cleans_up(repo, tmp_path):
    untracked_sub = repo / "new_uncommitted_dir"
    untracked_sub.mkdir()
    (untracked_sub / "a.txt").write_text("hi\n")

    with pytest.raises(DelegateError, match="does not exist in HEAD"):
        gitinfo.add_worktree(untracked_sub, tmp_path / "trees", "codex-dead00")

    assert "codex-dead00" not in git(repo, "worktree", "list") + git(repo, "branch")
    assert not (tmp_path / "trees" / f"{repo.name}-codex-dead00").exists()


@pytest.mark.parametrize("read_only", [True, False])
def test_modified_untracked_files_are_separate_from_new_files(repo, read_only):
    existing = repo / "existing.bin"
    existing.write_bytes(b"first")
    (repo / "unchanged").write_text("stay")
    snap = gitinfo.snapshot(repo, read_only=read_only)
    existing.write_bytes(b"other")
    (repo / "new").write_text("later")
    out = gitinfo.changes(snap)
    assert out["modified_untracked"] == ["existing.bin"]
    assert out["new_files"] == ["new"]


def test_stash_failure_preserves_dirty_baseline(repo, monkeypatch):
    original = gitinfo._git

    def failed_stash(cwd, *args, **kwargs):
        if args == ("stash", "create"):
            return None
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(gitinfo, "_git", failed_stash)
    (repo / "other.txt").write_text("before")
    snap = gitinfo.snapshot(repo)
    assert gitinfo.changes(snap) == {"diff_stat": "", "new_files": []}
    (repo / "tracked.txt").write_text("after")
    stat = gitinfo.changes(snap)["diff_stat"]
    assert "tracked.txt" in stat and "other.txt" not in stat


@pytest.mark.parametrize("error", ["dubious ownership", "Permission denied", "bad gitfile format"])
def test_repo_errors_are_not_silenced(tmp_path, monkeypatch, error):
    def fail(cmd, **kwargs):
        assert kwargs["timeout"] == 30
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        return subprocess.CompletedProcess(cmd, 128, "", f"fatal: {error}")

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(DelegateError, match=error):
        gitinfo.snapshot(tmp_path)


def test_git_timeout_names_the_command(tmp_path, monkeypatch):
    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(DelegateError, match="rev-parse timed out"):
        gitinfo.repo_root(tmp_path)
