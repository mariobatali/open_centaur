"""`centaur status`: the board from git, and who is working where from T3, OMP and a Tern-like probe."""

import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from centaur_style import agents, board, cli, paths, playtest

DAY = 86400


def git(folder, *args, at=None):
    env = {**os.environ, **({"GIT_COMMITTER_DATE": f"{int(at)} +0000", "GIT_AUTHOR_DATE": f"{int(at)} +0000"} if at else {})}
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=folder, env=env, check=True, capture_output=True, text=True).stdout.strip()


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Space(unittest.TestCase):
    """A workspace with one repo, `game`, and a home folder where T3 and OMP keep their records."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.game, self.now = self.root / "home", self.root / "game", time.time()
        self.home.mkdir()
        self.game.mkdir()
        git(self.game, "init", "-q", "-b", "main")
        self.commit(self.game, "one", self.now - 40 * DAY)
        self.machine = {"repos": [{"name": "game", "path": "game", "branch": "main", "push": "auto"}]}

    def commit(self, folder, text, at=None):
        (folder / "a.txt").write_text(text, encoding="utf-8")
        git(folder, "add", "-A")
        git(folder, "commit", "-qm", text, at=at or self.now)

    def branch(self, name, *commits, base="main", at=None, keep=True):
        """A worktree on a new branch. Without `keep`, only the branch stays."""
        folder = self.root / "trees" / name.replace("/", "-")
        git(self.game, "worktree", "add", "-q", "-b", name, str(folder), base)
        for text in commits:
            self.commit(folder, text, at)
        if not keep:
            git(self.game, "worktree", "remove", "--force", str(folder))
        return folder

    def read(self, **more):
        repo = board.locate("game", self.machine, self.root, self.root)
        found = agents.find(lambda f: repo.tree_of(f) is not None, now=self.now, home=self.home, **more)
        return board.read(repo, found, self.now), found

    def t3(self, *threads):
        """threads: (title, folder, last run's status, {settled, asking, at, says, archived})"""
        db = self.home / ".t3" / "userdata" / "statev2.sqlite"
        db.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.executescript("""
                create table projection_projects (project_id text, workspace_root text);
                create table orchestration_v2_projection_threads (thread_id text, project_id text, title text, updated_at text,
                    archived_at text, deleted_at text, payload_json text);
                create table orchestration_v2_projection_runs (thread_id text, ordinal int, status text, requested_at text);
                create table orchestration_v2_projection_runtime_requests (thread_id text, status text);
                create table orchestration_v2_projection_messages (thread_id text, role text, created_at text, payload_json text);
            """)
            conn.execute("insert into projection_projects values ('p', ?)", (str(self.game),))
            for title, folder, status, more in threads:
                at = stamp(more.get("at", self.now - 60))
                info = {"worktreePath": folder and str(folder), "settledAt": at if more.get("settled") else None,
                        "modelSelection": {"model": "opus"}}
                conn.execute("insert into orchestration_v2_projection_threads values (?,'p',?,?,?,null,?)",
                             (title, title, at, at if more.get("archived") else None, json.dumps(info)))
                conn.execute("insert into orchestration_v2_projection_runs values (?,1,'completed',?)", (title, at))
                conn.execute("insert into orchestration_v2_projection_runs values (?,2,?,?)", (title, status, at))
                if more.get("asking"):
                    conn.execute("insert into orchestration_v2_projection_runtime_requests values (?,'pending')", (title,))
                for role, said in more.get("says", ()):
                    conn.execute("insert into orchestration_v2_projection_messages values (?,?,?,?)",
                                 (title, role, at, json.dumps({"text": said})))
            conn.commit()

    def omp(self, name, folder, *said, at=None, child=False):
        path = self.home / ".omp" / "agent" / "sessions" / "-slug" / ("s1/child.jsonl" if child else f"{name}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        head = [{"type": "title", "title": name}, {"type": "session", "cwd": str(folder)},
                {"type": "model_change", "model": "x/first"}, {"type": "model_change", "model": "x/astra"}]
        body = [{"type": "message", "timestamp": stamp(at or self.now), "message": {"role": role, "content": [{"type": "text", "text": text}]}}
                for role, text in said]
        path.write_text("\n".join(map(json.dumps, head + body)) + '\n{"half', encoding="utf-8")
        os.utime(path, (at or self.now,) * 2)


class BoardTests(Space):
    def test_open_work_is_listed_and_finished_work_is_only_counted(self):
        self.branch("done", keep=False)
        self.branch("idle")  # a clean worktree with nothing new
        self.branch("old", "old work", at=self.now - 20 * DAY, keep=False)
        self.branch("slice", "a slice", at=self.now - 3 * DAY)
        self.branch("round", "more", base="slice", at=self.now - 2 * DAY, keep=False)
        busy = self.branch("busy")
        (busy / "new.txt").write_text("x", encoding="utf-8")
        got, _ = self.read()
        self.assertEqual([(b.name, b.ahead) for b in got.open], [("busy", 0), ("round", 2)])
        self.assertEqual((got.finished, got.older, got.closed), (3, 1, 0))
        text = board.text(got, self.now)
        self.assertIn("busy: nothing new over main; last commit 5 weeks ago; 1 uncommitted, touched just now", text)
        self.assertIn("round: 2 commits not in main; last commit 2 days ago; only on this machine", text)
        self.assertIn("Not listed: 3 finished branches, 1 older branch with work not in main.", text)

    def test_a_landed_slice_with_someone_on_it_says_where_it_landed(self):
        tree = self.branch("slice", "a slice")
        self.branch("round", "more", base="slice")
        self.t3(("Fix it", tree, "completed", {}))
        got, _ = self.read()
        self.assertEqual([b.name for b in got.open], ["slice", "round"])
        self.assertIn("slice: 1 commit not in main; all of it in round;", board.text(got, self.now))

    def test_two_branches_at_the_same_commit_dont_hide_each_other(self):
        self.branch("one", "same", keep=False)
        git(self.game, "branch", "two", "one")
        got, _ = self.read()
        self.assertEqual(len(got.open), 1)
        self.assertEqual(got.finished, 1)

    def test_old_leftovers_share_a_line(self):
        for name in ("left", "right"):
            tree = self.branch(name)
            (tree / "n.txt").write_text("x", encoding="utf-8")
            log = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "logs/HEAD"))
            for path in (tree / "n.txt", log):
                os.utime(path, (self.now - 3 * DAY,) * 2)
        text = board.text(self.read()[0], self.now)
        self.assertIn("In main already, but with files left uncommitted: ", text)
        self.assertIn("left (1)", text)
        self.assertNotIn("left: ", text)

    def test_work_that_no_branch_shows_as_landed_isnt_called_landed(self):
        self.branch("topic", "not landed", keep=False)
        folder = self.root / "trees" / "loose"
        git(self.game, "worktree", "add", "-q", "--detach", str(folder), "topic")
        (folder / "n.txt").write_text("x", encoding="utf-8")
        log = Path(git(folder, "rev-parse", "--path-format=absolute", "--git-path", "logs/HEAD"))
        for path in (folder / "n.txt", log):
            os.utime(path, (self.now - 3 * DAY,) * 2)
        text = board.text(self.read()[0], self.now)
        self.assertNotIn("In main already", text)
        self.assertRegex(text, r"\(no branch, at \w+\): no commits of its own; .*1 uncommitted")
        git(folder, "checkout", "-q", "main~0")
        self.assertRegex(board.text(self.read()[0], self.now), r"\(no branch, at \w+\): .*last commit 5 weeks ago; 1 uncommitted")
        git(folder, "checkout", "-q", "--orphan", "fresh")
        self.assertRegex(board.text(self.read()[0], self.now), "fresh: .*; no commit yet; ")

    def test_closed_folders_and_deleted_ones(self):
        self.branch("gone")
        self.branch("away", "work")
        closed = self.root / "closed" / "away"
        closed.parent.mkdir()
        git(self.game, "worktree", "move", str(self.root / "trees" / "away"), str(closed))
        (closed / "x.txt").write_text("x", encoding="utf-8")
        gone = self.root / "trees" / "gone"
        gone.rename(self.root / "elsewhere")
        self.machine["closed_worktrees"] = "closed"
        got, _ = self.read()
        self.assertEqual(got.closed, 1)
        self.assertIsNone(next(b for b in got.open if b.name == "away").tree)
        del self.machine["closed_worktrees"]
        self.assertEqual(self.read()[0].closed, 0)

    def test_pushed_and_not(self):
        git(self.root, "init", "-q", "--bare", "hub.git")
        git(self.game, "remote", "add", "origin", str(self.root / "hub.git"))
        git(self.game, "push", "-q", "-u", "origin", "main")
        self.assertIn("; pushed", board.text(self.read()[0], self.now))
        self.commit(self.game, "two")
        self.assertEqual(self.read()[0].active.remote, "1 to push")
        git(self.game, "config", "--unset", "branch.main.merge")  # pushed once without -u
        self.assertEqual(self.read()[0].active.remote, "1 to push")
        round_ = self.branch("round", "three", base="origin/main")
        self.assertEqual(self.read()[0].open[0].remote, "1 to push")
        git(self.game, "push", "-q", "origin", "round")
        self.commit(round_, "four")
        git(round_, "reset", "-q", "--hard", "HEAD~1")
        self.assertIn("round: 1 commit not in main; last commit just now; pushed", board.text(self.read()[0], self.now))

    def test_a_fork_it_tracks_counts_before_origin(self):
        for name in ("origin", "fork"):
            git(self.root, "init", "-q", "--bare", f"{name}.git")
            git(self.game, "remote", "add", name, str(self.root / f"{name}.git"))
        git(self.game, "push", "-q", "-u", "fork", "main")
        self.commit(self.game, "two")
        git(self.game, "push", "-q", "origin", "main")
        self.assertEqual(self.read()[0].active.remote, "1 to push")
        git(self.game, "branch", "--unset-upstream", "main")
        self.assertEqual(self.read()[0].active.remote, "level")

    def test_a_local_branch_is_not_a_remote(self):
        self.branch("round", "work")
        git(self.game, "branch", "-q", "--set-upstream-to=round", "main")
        git(self.game, "branch", "-q", "--set-upstream-to=main", "round")
        text = board.text(self.read()[0], self.now)
        self.assertEqual((text.count("only on this machine"), text.count("push")), (2, 0))

    def test_a_worktree_inside_the_main_checkout_is_its_own_place(self):
        inner = self.game / "trees" / "inner"
        git(self.game, "worktree", "add", "-q", "-b", "inner", str(inner))
        for folder in (inner / "src", self.game / "treesandmore", self.root / "game2"):
            folder.mkdir()
        repo = board.locate("game", self.machine, self.root, self.root)
        self.assertEqual(repo.tree_of(str(inner / "src")).branch, "inner")
        self.assertEqual(repo.tree_of(str(self.game / "treesandmore")).branch, "main")
        self.assertIsNone(repo.tree_of(str(self.root / "game2")))
        if os.name == "nt":
            self.assertEqual(repo.tree_of(str(inner).upper().replace("\\", "/")).branch, "inner")

    def test_a_detached_checkout_and_a_missing_active_branch(self):
        folder = self.root / "trees" / "loose"
        git(self.game, "worktree", "add", "-q", "--detach", str(folder))
        (folder / "n.txt").write_text("x", encoding="utf-8")
        self.machine["repos"][0]["branch"] = "renamed-since"
        got, _ = self.read()
        self.assertEqual(got.active.name, "main")
        self.assertTrue(got.open[0].name.startswith("(no branch, at "))

    def test_tags_with_the_same_name_and_odd_subjects_dont_confuse_it(self):
        self.branch("round", "part one\x0btwo\u2028three")
        for tag in ("main", "round"):
            git(self.game, "tag", tag, "round" if tag == "main" else "main~0")
        got, _ = self.read()
        self.assertEqual([(b.name, b.ahead) for b in got.open], [("round", 1)])
        self.assertEqual(got.active.name, "main")

    def test_commits_on_no_branch_are_shown(self):
        folder = self.root / "trees" / "loose"
        git(self.game, "worktree", "add", "-q", "--detach", str(folder))
        self.assertEqual(self.read()[0].open, [])
        self.commit(folder, "only here")
        self.assertRegex(board.text(self.read()[0], self.now), r"\(no branch, at \w{7}\): 1 commit on no branch; ")
        git(folder, "branch", "kept")
        (folder / "new.txt").write_text("x", encoding="utf-8")
        self.assertRegex(board.text(self.read()[0], self.now), r"\(no branch, at \w{7}\): no commits of its own; .*1 uncommitted")

    def test_a_branch_that_appears_or_goes_while_reading(self):
        self.branch("round", "work", keep=False)
        real, seen = board._names, []

        def names(repo, *which):
            if not seen:
                seen.append(git(self.game, "branch", "late", "round"))
                git(self.game, "branch", "-D", "round")
            return real(repo, *which)

        with patch.object(board, "_names", names):
            self.assertEqual([b.name for b in self.read()[0].open], ["late"])

    def test_a_checkout_that_switches_branch_while_reading(self):
        tree = self.branch("before", "one more")
        git(self.game, "branch", "after", "main")
        (tree / "new.txt").write_text("x", encoding="utf-8")
        self.t3(("Fix it", tree, "running", {}))
        real, switches = board._look, ["after"]

        def look(which):
            if switches and board.same_folder(which.folder) == board.same_folder(str(tree)):
                git(tree, "checkout", "-q", switches.pop())
            return real(which)

        with patch.object(board, "_look", look):
            shown = {b.name: b for b in self.read()[0].open}
            self.assertEqual((shown["after"].tree.loose, [a.name for a in shown["after"].agents]), (1, ["Fix it"]))
            self.assertEqual((shown["before"].tree, shown["before"].agents), (None, []))
            switches += ["after", "before"] * 3
            with self.assertRaisesRegex(ValueError, "keep changing"):
                self.read()

    def test_a_branch_may_be_named_like_a_remark(self):
        self.branch("(test)", "work")
        self.assertIn("(test): 1 commit not in main; ", board.text(self.read()[0], self.now))

    def test_a_setting_that_hides_new_files_doesnt_hide_them_here(self):
        git(self.game, "config", "status.showUntrackedFiles", "no")
        (self.game / "new").mkdir()
        for name in "abc":
            (self.game / "new" / name).write_text("x", encoding="utf-8")
        self.assertEqual(self.read()[0].active.tree.loose, 1)

    def test_one_broken_checkout_costs_one_line(self):
        tree = self.branch("round", "work")
        (self.game / "new.txt").write_text("x", encoding="utf-8")
        index = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        index.write_bytes(b"not an index")
        got, _ = self.read()
        self.assertEqual((got.active.tree.loose, [b.name for b in got.open]), (1, ["round"]))
        self.assertRegex(board.text(got, self.now), r"Missing: uncommitted files in .*round \(")

    def test_in_a_sandbox_that_only_trusts_the_repo_its_worktrees_are_read_too(self):
        tree = self.branch("round", "work")
        (tree / "new.txt").write_text("x", encoding="utf-8")
        trust = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": self.game.as_posix()}
        with patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}):
            with self.assertRaisesRegex(ValueError, "dubious"):
                self.read()
            with patch.dict(os.environ, trust):
                got, _ = self.read()
        self.assertEqual((got.unread, got.open[0].tree.loose), ([], 1))

    def test_reading_never_writes_to_the_repo(self):
        (self.game / "a.txt").write_text("changed", encoding="utf-8")
        index = self.game / ".git" / "index"
        os.utime(index, (1, 1))  # git would refresh a stale index if it could
        self.read()
        self.assertEqual(index.stat().st_mtime, 1)


class RoundTests(Space):
    def rounds(self, folder, name, rows, started):
        path = folder / "docs" / "playtests" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        head = f"| {' | '.join(playtest.COLUMNS)} |\n{'|---' * 6}|\n"
        body = "".join(f"| {i} | {i} | n | {s} | | |\n" for i, s in enumerate(rows, 1))
        path.write_text(f"# R\n\n- Started: {datetime.fromtimestamp(started).astimezone().isoformat()}\n\n{playtest.TABLE}\n\n{head}{body}\n{playtest.NOTES}\n", encoding="utf-8")
        return path

    def test_the_newest_list_in_any_checkout_is_counted(self):
        tree = self.branch("round")
        self.rounds(self.game, "r1.md", ["done"], self.now - 5 * DAY)
        self.rounds(tree, "r2.md", ["done", "**done**", "your call: louder?", "not started", "hm"], self.now - DAY)
        (tree / "docs" / "playtests" / "README.md").write_text("# About these", encoding="utf-8")
        got = self.read()[0]
        self.assertEqual(got.round["counts"], {"done": 2, "your call": 1, "not started": 1, "without a status": 1})
        self.assertIn("Round list docs/playtests/r2.md on round: 2 done, 1 your call, 1 not started, 1 without a status", board.text(got, self.now))

    def test_a_finished_round_goes_away_but_an_unfinished_one_stays(self):
        for rows, there in ((["done", "skipped"], False), (["done", "in progress"], True)):
            with self.subTest(rows=rows):
                path = self.rounds(self.game, "r1.md", rows, self.now - 30 * DAY)
                os.utime(path, (self.now - 30 * DAY,) * 2)
                self.assertEqual(self.read()[0].round is not None, there)


class AgentTests(Space):
    def test_t3_threads(self):
        tree = self.branch("round")
        self.t3(
            ("Running", tree, "running", {"settled": True}),
            ("Asks you", tree, "running", {"asking": True}),
            ("Idle", None, "completed", {"at": self.now - 3 * DAY}),
            ("Settled", tree, "completed", {"settled": True}),
            ("No state", tree, None, {"settled": True}),
            ("Archived", tree, "running", {"archived": True}),
            ("Other repo", self.root / "other", "running", {}),
        )
        got, found = self.read()
        self.assertEqual([(a.name, a.state) for a in found.agents], [("Running", "working"), ("Asks you", "waiting"), ("Idle", "open")])
        self.assertEqual([a.name for a in got.active.agents], ["Idle"])
        text = board.text(got, self.now)
        self.assertIn("  T3: Asks you (opus), WAITING FOR YOU since 1 min ago", text)
        self.assertIn("  T3: Idle (opus), open, last active 3 days ago", text)

    def test_notes_are_aged_by_the_moment_not_the_clock_on_the_wall(self):
        said = [("assistant", "NOTES:\nfact: x")]
        self.t3(("East", self.game, "completed", {"says": said}), ("West", self.game, "completed", {"says": said}))
        with contextlib.closing(sqlite3.connect(self.home / ".t3" / "userdata" / "statev2.sqlite")) as conn:
            for name, hours, zone in (("East", 13, 8), ("West", 8, -8)):
                at = datetime.fromtimestamp(self.now - hours * 3600, timezone(timedelta(hours=zone))).isoformat()
                conn.execute("update orchestration_v2_projection_messages set created_at = ? where thread_id = ?", (at, name))
            conn.commit()
        self.assertEqual([n.author for n in self.read()[1].notes], ["West"])

    def test_a_subagent_in_another_repo_keeps_its_notes_there(self):
        self.omp("s1", self.game)
        self.omp("s1", self.root / "other", ("assistant", "NOTES:\nfact: private"), child=True)
        self.omp("s2", self.root / "other")
        child = self.home / ".omp" / "agent" / "sessions" / "-slug" / "s2"
        child.mkdir()
        (child / "c.jsonl").write_text((child.parent / "s1" / "child.jsonl").read_text(encoding="utf-8").replace("private", "ours")
                                       .replace(json.dumps(str(self.root / "other")), json.dumps(str(self.game))), encoding="utf-8")
        _, found = self.read()
        self.assertEqual([(n.author, n.text) for n in found.notes], [("s2", "ours")])
        self.assertEqual([a.name for a in found.agents], ["s1"])

    def subagent(self, *lines):
        path = self.home / ".omp" / "agent" / "sessions" / "-slug" / "s1" / "child.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        said = {"type": "message", "timestamp": stamp(self.now), "message": {"role": "assistant", "content": "NOTES:\nfact: from below"}}
        path.write_text("\n".join([*lines, json.dumps(said)]), encoding="utf-8")

    def test_a_subagents_note_goes_only_where_it_says_it_works(self):
        self.omp("s1", self.game)
        change = json.dumps({"type": "change"})
        for folder, notes in ((self.root / "other", 0), (self.game, 1)):
            header = json.dumps({"type": "session", "cwd": str(folder)})
            for before in ([], [""], ["{half"], [change] * 5):
                with self.subTest(folder=folder.name, before=before):
                    self.subagent(*before, header)
                    self.assertEqual(len(self.read()[1].notes), notes)
        for silent in ([], [change], [json.dumps({"type": "session"})]):
            with self.subTest(silent=silent):
                self.subagent(*silent)
                self.assertEqual(self.read()[1].notes, [])

    def test_a_repo_inside_a_repo_is_not_the_same_repo(self):
        inner = self.game / "plugins" / "secret"
        inner.mkdir(parents=True)
        git(inner, "init", "-q")
        self.omp("s1", inner / "src", ("assistant", "NOTES:\nfact: private"))
        self.assertEqual((self.read()[1].agents, self.read()[1].notes), ([], []))
        inner.rename(self.root / "moved")
        self.assertEqual((self.read()[1].agents, self.read()[1].notes), ([], []))
        self.omp("s2", inner.parent, ("assistant", "NOTES:\nfact: ours"))
        self.assertEqual([n.text for n in self.read()[1].notes], ["ours"])

    def test_a_chat_that_waits_for_its_subagents_is_still_open(self):
        self.omp("s1", self.game, ("assistant", "NOTES:\nfact: from yesterday"), at=self.now - DAY)
        self.assertEqual(self.read()[1].agents, [])
        self.subagent(json.dumps({"type": "session", "cwd": str(self.game)}))
        _, found = self.read()
        self.assertEqual([n.text for n in found.notes], ["from below"])
        self.assertEqual([a.name for a in found.agents], ["s1"])
        self.assertLess(self.now - found.agents[0].at, 3600)

    def test_notes_from_t3_and_omp(self):
        said = "Done.\nNOTES:\nfact: {}\nchatter"
        self.t3(
            ("Judge", self.game, "completed", {"settled": True, "says": [("assistant", said.format("t3 fact")), ("user", said.format("quoted"))]}),
            ("Old", self.game, "completed", {"settled": True, "at": self.now - DAY, "says": [("assistant", said.format("old"))]}),
        )
        self.omp("s1", self.game, ("assistant", said.format("omp fact")), ("user", said.format("typed")))
        self.omp("s1", self.game, ("assistant", said.format("from a subagent")), child=True)
        self.omp("s2", self.root / "other", ("assistant", said.format("elsewhere")))
        self.omp("s3", self.game, ("assistant", said.format("yesterday")), at=self.now - DAY)
        _, found = self.read()
        self.assertEqual({(n.app, n.author, n.text) for n in found.notes},
                         {("T3", "Judge", "t3 fact"), ("OMP", "s1", "omp fact"), ("OMP", "s1", "from a subagent")})
        self.assertEqual([(a.app, a.name, a.model, a.state) for a in found.agents], [("OMP", "s1", "astra", "open")])

    def probe(self, data):
        return [sys.executable, "-c", f"print({json.dumps(data)!r})"]

    def test_tern_comes_through_the_probe(self):
        row = {"app": "Tern", "name": "fix\u202e it\n", "model": "astra high", "folder": str(self.game), "state": "working", "at": 1}
        note = {"app": "Tern", "author": "codex-1", "kind": "fact", "text": "x", "folder": str(self.game), "at": self.now}
        data = {"agents": [row, {**row, "name": "older", "state": "done"}, {**row, "folder": str(self.root)},
                           {**row, "name": "new word", "state": "pondering", "at": self.now}],
                "notes": [note, {**note, "at": 1}, {**note, "kind": "order"}, {**note, "at": 10**400}, None]}
        _, found = self.read(command=self.probe(data), cwd=self.root)
        self.assertEqual([(a.name, a.state) for a in found.agents], [("fix it", "working"), ("new word", "open")])
        self.assertEqual([n.text for n in found.notes], ["x"])
        self.assertEqual(found.unread, ["Tern couldn't be read (3 of its entries)"])
        _, found = self.read(command=self.probe(data), cwd=self.root, skip=["tern"])
        self.assertEqual((found.agents, found.notes, found.unread), ([], [], []))

    def test_a_probe_may_be_a_path_in_the_workspace(self):
        python = Path(sys.executable)
        command = ["/".join(python.parts[-2:]), *self.probe({"agents": [], "notes": []})[1:]]
        self.assertEqual(self.read(command=command, cwd=python.parents[1])[1].unread, [])

    def test_who_finished_before_the_checkout_switched_wasnt_on_this_branch(self):
        tree = self.branch("feature", "work")
        git(self.game, "branch", "older", "main")
        (tree / "new.txt").write_text("x", encoding="utf-8")
        ended = {"app": "Tern", "model": "opus", "folder": str(tree), "at": self.now - 60, "name": "x", "state": "done"}
        command = self.probe({"notes": [], "agents": [ended]})
        log = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "logs/HEAD"))
        log.write_text(re.sub(r"> \d+ ", "> 1 ", log.read_text(encoding="utf-8")), encoding="utf-8")
        shown = lambda: {b.name: [a.name for a in b.agents] for b in self.read(command=command, cwd=self.root)[0].open}
        self.assertEqual(shown(), {"feature": ["x"]})
        git(tree, "checkout", "-q", "older")
        self.assertEqual(shown(), {"feature": [], "older": []})
        log.write_text(re.sub(r"> \d+ ", f"> {int(ended['at'])} ", log.read_text(encoding="utf-8")), encoding="utf-8")
        self.assertEqual(shown(), {"feature": [], "older": []})  # in the same second

    def test_who_finished_before_the_branch_existed_wasnt_on_it(self):
        tree = self.branch("second")
        row = {"app": "Tern", "model": "opus", "folder": str(tree), "at": self.now + 5}
        data = {"notes": [], "agents": [{**row, "name": "after", "state": "done"}, {**row, "name": "before", "state": "failed", "at": self.now - 3600},
                                        {**row, "name": "since then", "state": "working", "at": self.now - 3600}]}
        got, _ = self.read(command=self.probe(data), cwd=self.root)
        self.assertEqual([a.name for a in got.open[0].agents], ["since then", "after"])
        data["agents"].pop()
        got, _ = self.read(command=self.probe(data), cwd=self.root)
        self.assertEqual((got.open, got.finished), ([], 1))  # nobody there and nothing left: only counted

    def test_one_broken_chat_costs_one_line(self):
        self.t3(("Fine", self.game, "running", {}), ("Broken", self.game, "running", {}), ("Also fine", self.game, "running", {}))
        with contextlib.closing(sqlite3.connect(self.home / ".t3" / "userdata" / "statev2.sqlite")) as conn:
            conn.execute("update orchestration_v2_projection_threads set updated_at = null where title = 'Broken'")
            conn.commit()
        self.omp("s1", self.game)
        self.omp("s2", self.game, ("assistant", "NOTES:\nfact: x"))
        path = next(self.home.rglob("s2.jsonl"))
        path.write_text(path.read_text(encoding="utf-8").replace('"timestamp": "2', '"timestamp": "soon 2'), encoding="utf-8")
        _, found = self.read()
        self.assertEqual({a.name for a in found.agents}, {"Fine", "Also fine", "s1"})
        self.assertEqual(found.unread, ["T3 couldn't be read (1 of 3 chats)", "OMP couldn't be read (1 of 2 chats)"])

    def test_one_broken_app_costs_one_line(self):
        self.omp("s1", self.game)
        db = self.home / ".t3" / "userdata" / "statev2.sqlite"
        db.parent.mkdir(parents=True)
        db.write_bytes(b"not a database at all" * 50)
        for command in ([sys.executable, "-c", "raise SystemExit(1)"], self.probe([]), self.probe({"agents": [{}], "notes": []}),
                        [sys.executable, "-c", "print('{')"], ["no-such-program-here"]):
            with self.subTest(command=command[-1]):
                got, found = self.read(command=command, cwd=self.root)
                self.assertEqual([a.app for a in found.agents], ["OMP"])
                self.assertEqual([line.split()[0] for line in found.unread], ["T3", "Tern"])
                self.assertIn("Missing: T3 couldn't be read", board.text(got, self.now))

    def test_apps_that_arent_installed_say_nothing(self):
        _, found = self.read()
        self.assertEqual((found.agents, found.notes, found.unread), ([], [], []))

    def test_parse_notes_matches_what_agents_are_asked_for(self):
        answer = "NOTES: draft\n- fact: old\n\n**NOTES:**\n1. **fact:** a  b\n* `fail`: c\ndone: d\x1b[31m\nchatter"
        self.assertEqual(agents.parse_notes(answer), [("fact", "a b"), ("fail", "c"), ("done", "d [31m")])
        self.assertEqual(agents.parse_notes("keynotes: x\nfact: y"), [])
        self.assertEqual(len(agents.parse_notes("NOTES:\n" + "fact: x\n" * 9)), agents.MAX_NOTES)


class CommandTests(Space):
    def run_cli(self, *argv, cwd=None, stdin=""):
        profile = self.root / "profile"
        profile.mkdir(exist_ok=True)
        (profile / "machine.json").write_text(json.dumps(self.machine), encoding="utf-8")
        before = Path.cwd()
        os.chdir(cwd or self.root)
        try:
            with patch.object(paths, "get_profile_dir", return_value=profile if self.machine else None), \
                 patch.object(paths, "get_workspace_root", return_value=self.root), \
                 patch.object(Path, "home", return_value=self.home), \
                 patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin.encode()))), \
                 contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                code = cli.main(list(argv))
        finally:
            os.chdir(before)
        return code, out.getvalue(), err.getvalue()

    def test_status_by_name_by_folder_and_from_inside(self):
        for argv, cwd in ((["status", "game"], None), (["status", str(self.game)], None), (["status"], self.game)):
            with self.subTest(argv=argv):
                code, out, _ = self.run_cli(*argv, cwd=cwd)
                self.assertEqual(code, 0)
                self.assertTrue(out.startswith("game, "), out)
        code, out, _ = self.run_cli("status", "game", "--json")
        self.assertEqual(json.loads(out)["active"]["name"], "main")
        self.assertEqual(self.run_cli("status", "gmae")[0], 1)
        self.assertIn("one of: game", self.run_cli("status", "gmae")[2])

    def test_another_program_reads_utf8(self):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        code = "from centaur_style import cli; cli._dispatch = lambda _: print('832\u00d7468 \u2192'); cli.main([])"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, cwd=Path(cli.__file__).parents[1], env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(done.stdout.decode("utf-8").strip(), "832\u00d7468 \u2192", done.stderr)

    def test_without_a_profile_it_works_in_the_current_repo(self):
        self.machine = {}
        self.assertTrue(self.run_cli("status", cwd=self.game)[1].startswith("game, "))
        code, _, err = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("not in a git repo", err)

    def test_outside_a_repo_it_lists_them_all(self):
        quiet = self.root / "quiet"
        quiet.mkdir()
        git(quiet, "init", "-q", "-b", "main")
        self.commit(quiet, "x")
        self.machine["repos"] += [{"name": "quiet", "path": "quiet", "branch": "main", "push": "ask"},
                                  {"name": "not here", "path": "nope", "branch": "main", "push": "ask"}]
        self.branch("round", "x")
        self.omp("at the top", self.root)
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("game: 1 open branch\n", out)
        self.assertIn("not in one repo:\n  OMP: at the top (astra), open", out)
        self.assertIn("Quiet: quiet.", out)
        (self.root / "empty").mkdir()
        git(self.root / "empty", "init", "-q")
        self.machine["repos"].append({"name": "empty", "path": "empty", "branch": "main", "push": "ask"})
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("Quiet: quiet.\nMissing: empty (", out)
        self.assertEqual([r["repo"] for r in json.loads(self.run_cli("status", "--json")[1])["repos"]], ["game", "quiet"])


if __name__ == "__main__":
    unittest.main()
