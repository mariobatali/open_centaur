"""`centaur brief` and the notes behind it: matching, flags for what is gone, and adding one."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from centaur_style import agents, brief, wiki
from tests.test_board import CommandTests as _Commands
from tests.test_board import git

TODAY = date(2024, 5, 1)
FILLER = ["Launch the packaged installer from a clean account.", "Colour tokens come from one palette sheet.",
          "Keep translations beside their screen.", "Nightly backups rotate weekly.", "Icons ship as one sprite.",
          "Fonts load before layout begins.", "Sessions expire after thirty idle minutes."]


class Notes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "wiki"
        (self.root / "projects").mkdir(parents=True)
        self.page("projects/game", "Boss sounds", "The dragon roar clips when the reverb buffer overflows at 48 kHz.",
                  "The victory board slides down after a practice win.")
        self.page("projects/site", "Site", *FILLER, source="site 12ab345")
        self.page("shared", "Habits", "Dragon roar reverb buffer overflow is a shared story.")
        self.index()

    def page(self, key, title, *notes, source="game abc1234"):
        path = self.root / f"{key}.md"
        path.write_text(f"# {title}\n\nReviewed: 2024-01-01\nSource: {source}\n\n" + "".join(f"- {n}\n" for n in notes), encoding="utf-8")

    def index(self):
        keys = [p.relative_to(self.root).with_suffix("").as_posix() for p in self.root.rglob("*.md") if p.name != "INDEX.md"]
        (self.root / "INDEX.md").write_text("# Index\n\n" + "".join(f"- [[{k}]] x\n" for k in sorted(keys)), encoding="utf-8")


class RelatedTests(Notes):
    def found(self, text, project="game"):
        return [entry[:12] for _, _, entry in wiki.related(self.root, project, text, today=TODAY)]

    def test_a_short_task_and_a_long_brief_find_the_note_about_them(self):
        self.assertEqual(self.found("fix the dragon roar reverb"), ["The dragon r"])
        long = "Make the dragon roar cleaner: the reverb buffer overflows. " + "Unrelated words about builds and menus here. " * 40
        self.assertEqual(self.found(long + " ".join(f"word{i}" for i in range(300))), ["The dragon r"])

    def test_nothing_clear_means_nothing(self):
        for text in ("", "make the dragon bigger", "rename the readme heading", "the victory of the first round"):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_shared_pages_and_other_projects_stay_out(self):
        self.assertEqual(self.found("dragon roar reverb buffer overflow", project="site"), [])
        self.assertEqual(self.found("icons ship as one sprite, fonts load before layout"), [])
        self.page("projects/site", "Site", *FILLER, source="site and game 12ab345")
        self.assertEqual(self.found("icons ship as one sprite"), ["Icons ship a"])

    def test_an_expired_page_is_left_out(self):
        path = self.root / "projects" / "game.md"
        path.write_text(path.read_text(encoding="utf-8").replace("Source:", "Expires: 2024-05-01\nSource:"), encoding="utf-8")
        self.assertEqual(self.found("fix the dragon roar reverb"), [])


class GoneTests(Notes):
    def setUp(self):
        super().setUp()
        self.repo = self.base / "game"
        (self.repo / "src" / "ui").mkdir(parents=True)
        (self.repo / "src" / "ui" / "board.rs").write_text("x", encoding="utf-8")
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "x")
        git(self.repo, "branch", "t3/round-9")
        (self.repo / "local.json").write_text("{}", encoding="utf-8")
        self.head = git(self.repo, "rev-parse", "--short", "HEAD")

    def test_only_what_is_really_gone_is_named(self):
        entry = (f"`board.rs` `ui/board.rs` `src\\ui\\board.rs` `game/src/ui/board.rs` `local.json` `t3/round-9` `{self.head}` "
                 "`old.rs` `src/old.rs` `t3/round-8` `ab12cd3` `oard.rs` old.md `~/.x/conf.toml` `cargo test` `main` `--flag` `1234567` `v0.0.21`")
        self.assertEqual(wiki.Checkouts([self.repo]).gone(entry), ["old.rs", "src/old.rs", "t3/round-8", "ab12cd3", "oard.rs"])
        blob = git(self.repo, "rev-parse", "HEAD:src/ui/board.rs")
        self.assertEqual(wiki.Checkouts([self.repo]).gone(f"`{blob}`"), [blob])  # exists, but is no commit

    def test_lint_lists_them_without_failing(self):
        self.page("projects/game", "Boss sounds", "See `src/roar.rs`.", "See `board.rs`.")
        self.page("shared", "Habits", "See `src/roar.rs`.")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(wiki.lint(self.root, {"game": self.repo, "site": self.base / "nope"}), 0)
        self.assertEqual([line.split()[:4] for line in out.getvalue().splitlines()[1:]],
                         [["GONE", "projects/game.md:6", "mentions", "src/roar.rs:"]])

    def test_without_a_checkout_nothing_is_claimed(self):
        self.assertEqual(wiki.Checkouts([self.base / "nope"]).gone("`old.rs`"), [])
        with patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}):  # as in a sandbox
            self.assertEqual(wiki.Checkouts([self.repo]).gone("`old.rs`"), [])

    def test_the_brief_says_so_next_to_the_note(self):
        self.page("projects/game", "Boss sounds", "The dragon roar clips when the reverb buffer overflows, see `src/roar.rs` and `board.rs`.")
        repos = {"game": self.repo}
        self.assertIn("| game abc1234 | can't find src/roar.rs any more]", wiki.brief(self.root, "game", "dragon", repos=repos))
        self.assertNotIn("can't find", wiki.brief(self.root, "game", "dragon"))
        self.assertEqual(brief.wiki_lines(self.root, "game", "dragon roar reverb", repos), [
            "- The dragon roar clips when the reverb buffer overflows, see `src/roar.rs` and `board.rs`. "
            "[wiki projects/game.md:6, page reviewed 2024-01-01; can't find src/roar.rs any more]"])


class AddTests(Notes):
    def setUp(self):
        super().setUp()
        git(self.base, "init", "-q")
        git(self.base, "config", "user.name", "t")
        git(self.base, "config", "user.email", "t@example.com")
        git(self.base, "add", "-A")
        git(self.base, "commit", "-qm", "x")

    def add(self, text, source="game 12ab345", project="game", **more):
        return wiki.add(self.root, project, text, source, today=TODAY, **more)

    def body(self, key="projects/game"):
        return (self.root / f"{key}.md").read_text(encoding="utf-8")

    def refused(self, message, *args, **more):
        before = {p: p.read_bytes() for p in self.root.rglob("*.md")}
        with self.assertRaisesRegex(ValueError, message):
            self.add(*args, **more)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*.md")}, before)
        self.assertEqual(git(self.base, "diff", "--cached", "--name-only"), "")

    def test_a_note_lands_on_the_closest_page_dated_and_committed_alone(self):
        self.page("projects/game2", "Menus", "The pause menu keeps focus.")
        self.index()
        git(self.base, "add", "-A")
        git(self.base, "commit", "-qm", "y")
        (self.base / "staged.txt").write_text("someone else's", encoding="utf-8")
        git(self.base, "add", "staged.txt")
        said = self.add("  Lower the reverb send\n before the roar peaks. ")
        self.assertTrue(said.startswith("projects/game.md:8 - Lower the reverb send before the roar peaks. (game 12ab345, 2024-05-01)\ncommitted"), said)
        self.assertTrue(self.body().endswith("- Lower the reverb send before the roar peaks. (game 12ab345, 2024-05-01)\n"))
        self.assertIn("Reviewed: 2024-01-01", self.body())  # nobody reviewed the other notes
        self.assertEqual(git(self.base, "show", "--name-only", "--format=%s"), "wiki: add a note in projects/game\n\nwiki/projects/game.md")
        self.assertEqual(git(self.base, "status", "--porcelain"), "A  staged.txt")

    def test_a_project_without_pages_and_a_named_new_page(self):
        self.add("Deploys need the VPN.", project="shop")
        self.add("Refunds are manual.", project="shop", page="money", title="Money matters")
        self.assertTrue(self.body("projects/shop/notes").startswith("# Notes\n\nReviewed: 2024-05-01\nSource: game 12ab345\n"))
        self.assertTrue(self.body("projects/shop/money").startswith("# Money matters\n"))
        self.assertIn("- [[projects/shop/money]] Money matters\n", self.body("INDEX"))
        self.assertEqual(git(self.base, "status", "--porcelain"), "")
        self.assertEqual(len(wiki.load(self.root)), 5)

    def test_saying_it_twice_points_at_the_first_and_replace_updates_it(self):
        again = "The dragon roar clips when its reverb buffer overflows."
        self.refused(r"projects/game\.md:6 already says .*(.|\n)*--page projects/game --replace 6", again)
        said = self.add("The dragon roar no longer clips: the reverb buffer grew.", page="projects/game", replace=6)
        self.assertTrue(said.startswith("projects/game.md:6 - The dragon roar no longer clips"))
        self.assertNotIn("overflows at 48", self.body())
        self.assertIn("The victory board", self.body())
        self.refused("no note on line 3", "Something new entirely here.", page="projects/game", replace=3)
        self.refused("--page", "Something new entirely here.", replace=6)

    def test_what_is_refused_changes_nothing(self):
        self.refused("source", "A lesson.", source=" ")
        self.refused("source", " ")
        self.refused("characters too long", "word " * 100)
        self.refused("secret", "Use key ghp_" + "a1B2" * 9 + " for it.")
        self.refused("lowercase", "A lesson.", project="My Game")
        for page in ("Bad Name", "../sibling", "projects/../../sibling", "C:/x", "INDEX", "projects//x"):
            self.refused("lowercase", "A lesson.", page=page)
        self.refused("secret", "A lesson.", page="new", title="ghp_" + "a1B2" * 9)
        self.refused("broken link", "See [[projects/nowhere]] for the roar.")
        self.page("projects/full", "Full", *[f"{i} " + "x" * 440 for i in range(18)])
        self.index()
        git(self.base, "add", "-A")
        git(self.base, "commit", "-qm", "full")
        self.refused("is full; add --page", "Room for one more lesson? " * 10, page="projects/full")
        self.page("projects/game", "Boss sounds", "Half an edit by someone else.")
        self.refused("uncommitted edits", "A lesson.", page="projects/game")

    def during(self, step, does):
        """Have `does` happen once, just before the first git call that is this step of an add."""
        real, left = wiki._raw_git, [does]

        def git_with_company(root, *args, **more):
            if args[0] == step and left:
                left.pop()()
            return real(root, *args, **more)

        return patch.object(wiki, "_raw_git", git_with_company)

    def theirs(self, name="theirs.txt", text="x", *how):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        git(self.base, "add", name)
        git(self.base, "commit", "-qm", "theirs", *how)

    def test_nothing_changes_until_the_commit_is_in(self):
        head = git(self.base, "rev-parse", "HEAD")

        def killed():
            raise KeyboardInterrupt

        for project in ("game", "shop"):
            for step in ("read-tree", "commit-tree", "merge"):
                with self.subTest(project=project, step=step), self.during(step, killed), self.assertRaises(KeyboardInterrupt):
                    self.add("Exports need sound off.", project=project)
                self.assertEqual((git(self.base, "rev-parse", "HEAD"), git(self.base, "status", "--porcelain")), (head, ""))

    def test_a_commit_by_someone_else_in_the_middle_is_kept_apart(self):
        for project in ("game", "shop"):  # a page that exists, and a new one
            for step in ("read-tree", "commit-tree", "merge"):
                with self.subTest(project=project, step=step):
                    name, n = f"{project}-{step}", f"{project}{step}".replace("-", "")
                    with self.during(step, lambda: self.theirs(name + ".txt")):
                        self.add(f"Lesson{n} about{n} topic{n}.", project=project, page=step)
                    self.assertEqual(git(self.base, "status", "--porcelain"), "")
                    self.assertIn(f"Lesson{n} ", self.body(f"projects/{project}/{step}"))
                    self.assertEqual((self.base / f"{name}.txt").read_text(encoding="utf-8"), "x")
                    for commit in git(self.base, "log", "-3", "--format=%H", "--grep=^wiki: add").split():
                        self.assertNotIn(".txt", git(self.base, "show", "--name-only", "--format=", commit))

    def test_an_edit_of_the_same_page_in_the_middle_survives(self):
        page = "wiki/projects/game.md"
        edited = self.body() + "- Their new lesson.\n"
        with self.during("merge", lambda: self.theirs(page, edited)):
            self.add("Exports need sound off.")
        self.assertIn("- Their new lesson.\n- Exports need sound off.", self.body())
        head, unsaved = git(self.base, "rev-parse", "HEAD"), self.body() + "- Still typing.\n"
        git(self.base, "config", "merge.autoStash", "true")
        for staged in (False, True):
            git(self.base, "checkout", "-q", "HEAD", "--", page)

            def typing():
                (self.base / page).write_text(unsaved, encoding="utf-8")
                if staged:
                    git(self.base, "add", page)
                    (self.base / page).write_text(git(self.base, "show", f"HEAD:{page}") + "\n", encoding="utf-8")

            with self.subTest(staged=staged), self.during("merge", typing), self.assertRaisesRegex(ValueError, "uncommitted edits"):
                self.add("Loading takes two frames.")
            kept = git(self.base, "show", f":{page}") + "\n" if staged else self.body()
            self.assertEqual((kept, git(self.base, "rev-parse", "HEAD")), (unsaved, head))

    def test_a_new_page_someone_else_just_started_is_left_alone(self):
        path = self.root / "projects" / "shop" / "notes.md"

        def starts():
            path.parent.mkdir(parents=True)
            path.write_text("theirs", encoding="utf-8")

        with self.during("merge", starts), self.assertRaisesRegex(ValueError, "shop/notes"):
            self.add("Deploys need the VPN.", project="shop")
        self.assertEqual((path.read_text(encoding="utf-8"), git(self.base, "status", "--porcelain")), ("theirs", "?? wiki/projects/shop/"))

    def test_sweeping_commands_in_the_middle_dont_lose_it(self):
        def everything():
            (self.base / "theirs.txt").write_text(str(time.time()), encoding="utf-8")
            git(self.base, "add", "-A")
            git(self.base, "commit", "-qam", "all of it")

        def stash():
            (self.base / "theirs.txt").write_text("x", encoding="utf-8")
            git(self.base, "stash", "push", "-qu")

        def switch():
            git(self.base, "checkout", "-qB", "side")

        for number, does in enumerate((everything, stash, switch)):
            with self.subTest(does=does.__name__), self.during("merge", does):
                self.add(f"Lesson{number} about{number} topic{number}.", page=f"new{number}")
            self.assertIn(f"Lesson{number} ", self.body(f"projects/game/new{number}"))
            self.assertIn(f"game/new{number}]]", git(self.base, "show", "HEAD:wiki/INDEX.md"))
            self.assertEqual(git(self.base, "status", "--porcelain"), "")
        self.assertNotIn("new2", git(self.base, "stash", "show", "-u", "--name-only") + git(self.base, "show", "HEAD~1:wiki/INDEX.md"))

    def test_a_note_that_went_in_with_someone_elses_commit_is_in(self):
        real = wiki._commit
        with patch.object(wiki, "_commit", lambda *args: real(*args) or "cannot lock ref 'HEAD'"):
            self.assertIn("committed, not pushed", self.add("Exports need sound off."))

    def test_a_note_inside_the_old_one_is_not_taken_for_saved(self):
        self.add("Do not enable tracing.")
        line = len(self.body().splitlines())
        text = self.body().replace("Do not enable", "Do not ever enable")
        self.theirs("wiki/projects/game.md", text)
        old, new = "Do not ever enable tracing.", "ever enable tracing."
        self.assertIn(old, text)
        with patch.object(wiki, "LOCK_SECONDS", 1), self.during("merge", (self.base / ".git" / "index.lock").touch):
            self.refused("nothing was saved", new, page="projects/game", replace=line)

    def test_a_line_that_moves_in_the_middle_is_not_replaced(self):
        page, line = "wiki/projects/game.md", 1 + self.body().splitlines().index(next(l for l in self.body().splitlines() if l.startswith("- ")))
        moved = self.body().replace("\n- ", "\n- Their new first lesson.\n- ", 1)
        with self.during("merge", lambda: self.theirs(page, moved)), self.assertRaisesRegex(ValueError, "is another note: Their new"):
            self.add("Exports need sound off.", page="projects/game", replace=line)
        self.assertEqual((self.body(), git(self.base, "status", "--porcelain")), (moved, ""))

    def test_a_switch_to_an_older_branch_brings_nothing_along(self):
        git(self.base, "branch", "old")
        self.theirs()
        old, main = git(self.base, "rev-parse", "old"), git(self.base, "rev-parse", "HEAD")
        with self.during("commit-tree", lambda: git(self.base, "checkout", "-q", "old")):
            self.add("Exports need sound off.")
        self.assertEqual((git(self.base, "rev-parse", "old~1"), git(self.base, "rev-parse", "@{-1}")), (old, main))

    def test_committed_means_on_the_branch(self):
        with self.during("merge", lambda: git(self.base, "checkout", "-q", "--detach")), self.assertRaisesRegex(ValueError, "middle of a rebase"):
            self.add("Exports need sound off.")

    def test_a_repo_that_stays_locked_is_said(self):
        head = git(self.base, "rev-parse", "HEAD")
        with patch.object(wiki, "LOCK_SECONDS", 1), self.during("merge", (self.base / ".git" / "index.lock").touch):
            self.refused("nothing was saved, .*index.lock", "Exports need sound off.")
        self.assertEqual(git(self.base, "rev-parse", "HEAD"), head)

    def test_the_repos_hooks_and_settings_dont_interfere(self):
        for hook in ("post-merge", "reference-transaction", "post-index-change"):
            path = self.base / ".git" / "hooks" / hook
            path.parent.mkdir(exist_ok=True)
            path.write_text("#!/bin/sh\necho x >> hook-ran\nexit 1\n", encoding="utf-8", newline="\n")
            path.chmod(0o755)
        for name, value in (("merge.ff", "false"), ("merge.autoStash", "true"), ("merge.verifySignatures", "true"),
                            (f"branch.{git(self.base, 'branch', '--show-current')}.mergeOptions", "--squash")):
            git(self.base, "config", name, value)
        (self.base / "typing.txt").write_text("x", encoding="utf-8")
        self.add("Exports need sound off.")
        self.assertEqual(git(self.base, "status", "--porcelain"), "?? typing.txt")
        self.assertEqual(git(self.base, "show", "--name-only", "--format=%P").split()[1:], ["wiki/projects/game.md"])

    def test_a_rebase_or_an_empty_repo_is_left_alone(self):
        git(self.base, "checkout", "-q", "--detach")
        self.refused("middle of a rebase", "Exports need sound off.")

    def test_it_waits_while_someone_else_holds_the_index(self):
        lock = self.base / ".git" / "index.lock"
        lock.touch()
        timer = threading.Timer(1, lock.unlink)
        timer.start()
        self.addCleanup(timer.join)
        self.assertIn("committed", self.add("Exports need sound off."))
        self.assertEqual(git(self.base, "status", "--porcelain"), "")

    def test_line_ends_and_the_byte_order_mark_stay(self):
        page = self.root / "projects" / "game.md"
        page.write_bytes(b"\xef\xbb\xbf" + self.body().replace("\n", "\r\n").encode())
        for setting in ("false", "true"):
            with self.subTest(autocrlf=setting):
                git(self.base, "config", "core.autocrlf", setting)
                git(self.base, "add", "-A")
                git(self.base, "commit", "-qm", "windows", "--allow-empty")
                self.add(f"Lesson{setting} about{setting} endings.")
                self.assertEqual(git(self.base, "show", "--numstat", "--format=").split()[:2], ["1", "0"])
                self.assertTrue(page.read_bytes().startswith(b"\xef\xbb\xbf# "))
                self.assertNotIn(b"x\n", page.read_bytes().replace(b"\r\n", b""))
                self.assertEqual(git(self.base, "status", "--porcelain"), "")

    def test_windows_line_ends_on_disk_only_stay_out_of_the_commit(self):
        git(self.base, "config", "core.autocrlf", "true")
        page = self.root / "projects" / "game.md"
        page.unlink()
        git(self.base, "checkout", "-q", "--", ".")
        self.assertIn(b"\r\n", page.read_bytes())
        self.add("Exports need sound off.")
        self.assertEqual(git(self.base, "show", "--numstat", "--format=").split()[:2], ["1", "0"])
        self.assertNotIn(b"\n", page.read_bytes().replace(b"\r\n", b""))
        self.assertEqual(git(self.base, "status", "--porcelain"), "")

    def test_a_full_index_is_refused(self):
        index = self.root / "INDEX.md"
        index.write_text(self.body("INDEX") + "x" * (wiki.MAX_BYTES - index.stat().st_size - 20), encoding="utf-8")
        git(self.base, "commit", "-qam", "long")
        self.refused("INDEX.md is full", "Deploys need the VPN.", project="shop")

    def test_agents_adding_at_the_same_time_all_get_in(self):
        lessons = ["Deploys need the tunnel.", "Refunds happen by hand.", "Search ignores accents.", "Uploads stop at forty megabytes."]
        failed = []

        def one(text):
            try:
                self.add(text)
            except ValueError as exc:
                failed.append(exc)

        threads = [threading.Thread(target=one, args=(text,)) for text in lessons]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(failed, [])
        self.assertTrue(all(text in self.body() for text in lessons))
        self.assertEqual(git(self.base, "rev-list", "--count", "HEAD"), "5")

    def test_only_one_adds_at_a_time(self):
        with wiki._only_writer(self.base / ".git"), patch.object(wiki, "LOCK_SECONDS", 0.3):
            with self.assertRaisesRegex(ValueError, "still being added"):
                self.add("Deploys need the VPN.")
        self.add("Deploys need the VPN.")

    def test_an_expired_page_takes_no_notes(self):
        path = self.root / "projects" / "game.md"
        path.write_text(self.body().replace("Source:", "Expires: 2024-05-01\nSource:"), encoding="utf-8")
        git(self.base, "commit", "-qam", "expired")
        self.refused("has expired", "Deploys need the VPN.", page="projects/game")
        self.assertTrue(self.add("Deploys need the VPN.").startswith("projects/game/notes.md:6"))
        path = self.root / "projects" / "game" / "notes.md"
        path.write_text(path.read_text(encoding="utf-8").replace("Reviewed: 2024-05-01", "Reviewed: 2024-01-01\nExpires: 2024-05-01"), encoding="utf-8")
        git(self.base, "commit", "-qam", "expired")
        self.refused("has expired", "Refunds are manual.")

    def test_a_relative_root_a_first_commit_and_odd_characters(self):
        before = Path.cwd()
        os.chdir(self.base)
        try:
            said = wiki.add(Path("wiki"), "game", "Exports\0need\x1b sound off.", "x", today=TODAY)
        finally:
            os.chdir(before)
        self.assertIn(" - Exports need sound off. (x, 2024-05-01)\ncommitted", said)
        shutil.rmtree(self.base / ".git", onexc=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
        git(self.base, "init", "-q")
        self.refused("no commit yet", "Deploys need the VPN.")

    def test_a_repo_git_may_not_open_is_not_taken_for_no_repo(self):
        before = self.body()
        with patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}), self.assertRaisesRegex(ValueError, "wiki: fatal: .*dubious ownership"):
            self.add("Exports need sound off.")
        self.assertEqual(self.body(), before)

    def test_a_folder_its_repo_ignores_is_not_in_git(self):
        (self.base / ".gitignore").write_text("other/\n", encoding="utf-8")
        self.root.rename(self.base / "other")
        self.root = self.base / "other"
        self.assertIn("no git repo tracks this wiki", self.add("Deploys need the VPN."))

    def test_outside_git_it_still_saves(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(self, "root", Path(tmp).resolve() / "w"):
            (self.root / "projects").mkdir(parents=True)
            self.page("projects/game", "Boss sounds", "x")
            self.index()
            if subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], capture_output=True).returncode == 0:
                self.skipTest("the temp folder is inside a git repo")
            self.assertIn("no git repo tracks", self.add("Deploys need the VPN."))


class BriefTests(_Commands):
    """The command, in the workspace `CommandTests` sets up. Its own tests don't run again here."""

    def setUp(self):
        super().setUp()
        notes = self.root / "wiki"
        (notes / "projects").mkdir(parents=True)
        (notes / "INDEX.md").write_text("[[projects/game]] [[projects/site]]", encoding="utf-8")
        head = "\n\nReviewed: 2024-01-01\nSource: x\n\n- "
        (notes / "projects" / "game.md").write_text(f"# Sounds{head}The dragon roar clips when the reverb buffer overflows.\n", encoding="utf-8")
        (notes / "projects" / "site.md").write_text(f"# Site{head}" + "\n- ".join(FILLER) + "\n", encoding="utf-8")
        (self.root / "profile").mkdir()
        (self.root / "profile" / "wiki.path").write_text("../wiki", encoding="utf-8")
        self.omp("shader work", self.game, ("assistant", "NOTES:\nfact: port 0 works"))

    def test_a_lead_gets_the_board_the_notes_and_the_wiki(self):
        code, out, _ = self.run_cli("brief", "dragon", cwd=self.game)
        self.assertEqual(code, 0)
        order = [out.index(part) for part in ("game, ", "OMP: shader work", "- fact (OMP, shader work): port 0 works", "The dragon roar")]
        self.assertEqual(order, sorted(order))

    def test_a_delegate_gets_only_what_fits_its_task(self):
        code, out, _ = self.run_cli("brief", "--delegate", "fix the dragon roar reverb", "--repo", "game")
        self.assertEqual((code, out.count("\n")), (0, 3))
        self.assertTrue(out.startswith(brief.INTRO))
        self.assertIn("port 0 works", out)
        self.assertEqual(self.run_cli("brief", "--delegate", "--skip", "omp", "rename a heading", cwd=self.game)[:2], (0, ""))

    def test_the_repo_comes_from_the_brief_when_it_runs_at_the_root(self):
        text = "Work in C:\\ws\\game\\src and fix the dragon roar reverb in game."
        self.assertIn("The dragon roar", self.run_cli("brief", "--delegate", "-", stdin=text)[1])
        self.assertEqual(self.run_cli("brief", "--delegate", "-", stdin="endgame gameplay dragon roar reverb")[:2], (0, ""))
        code, _, err = self.run_cli("brief", "dragon")
        self.assertEqual(code, 1)
        self.assertIn("--repo with one of: game", err)

    def test_the_repo_named_most_wins_and_a_tie_is_nobody(self):
        known = dict.fromkeys(("app", "app_web", "lib"), (Path(), "main"))
        self.assertEqual(brief.repo_in("app_web, app_web/x and lib", known), "app_web")
        self.assertEqual(brief.repo_in("see /ws/app/x.py", known), "app")
        self.assertIsNone(brief.repo_in("app and lib", known))
        self.assertEqual(brief.repo_in("Edit lib/src/app.py and run app.py. Not app.", known), None)
        self.assertEqual(brief.repo_in("Edit lib/src/app.py and run app.py.", known), "lib")
        self.assertIsNone(brief.repo_in("nothing", known))
        self.assertIsNone(brief.repo_in("anything", {}))

    def test_add_uses_the_current_repo(self):
        code, out, _ = self.run_cli("wiki", "add", "Exports need sound off.", "--source", "game 12ab345", cwd=self.game)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("projects/game.md:7 - Exports need sound off. (game 12ab345, "), out)

    def test_repeated_notes_come_once_newest_kept(self):
        notes = [agents.Note("T3", "a", "fact", f"n{i}", "x", i) for i in range(20)] + [agents.Note("OMP", "b", "fact", "N19", "x", 0)]
        lines = brief.note_lines(notes)
        self.assertEqual((len(lines), lines[0], lines[-1]), (brief.MAX_NOTES, "- fact (T3, a): n8", "- fact (T3, a): n19"))

    def test_cross_worktree_notes_filter_unrelated_branches_but_keep_same_or_matching(self):
        here = str(self.game)
        other_wt = str(self.root / "wt-chess")
        notes = [
            agents.Note("T3", "CHESS judge", "fact", "clock.css hides the endgame timer", other_wt, 10),
            agents.Note("T3", "CHESS judge", "fail", "endgame.py stops the timer on a draw", other_wt, 11),
            agents.Note("T3", "Clock", "fact", "cache key drifts past toolchain upgrade", other_wt, 12),
            agents.Note("OMP", "same tree", "fact", "linker flags need dev.ps1", here, 13),
        ]
        found = agents.Found(notes=notes)
        out = brief.for_delegate(found, [], text="fix cache key after toolchain upgrade", same_tree=lambda f: f == here)
        self.assertIn("linker flags need dev.ps1", out)  # same worktree always kept
        self.assertIn("cache key drifts", out)  # matching keywords in another worktree kept
        self.assertNotIn("clock.css", out)  # unrelated branch dropped
        self.assertNotIn("endgame.py", out)
        # Counterfactual: when working on the endgame, those exact notes ARE kept.
        out_v = brief.for_delegate(found, [], text="tune endgame.py and clock.css timer", same_tree=lambda f: f == here)
        self.assertIn("clock.css", out_v)
        self.assertIn("endgame.py", out_v)
        self.assertNotIn("cache key", out_v)

    def test_parse_notes_strips_file_urls_and_none_placeholders(self):
        raw = "NOTES:\n- fact: see [bell.rs](file:///C:/Users/me/repo/bell.rs) line 12\n- done: none\n- fail: N/A\n"
        self.assertEqual(agents.parse_notes(raw), [("fact", "see bell.rs line 12")])


for _name in [n for n in dir(_Commands) if n.startswith("test_") and n not in BriefTests.__dict__]:
    setattr(BriefTests, _name, None)  # inherited: they already run in test_board
del _Commands

if __name__ == "__main__":
    unittest.main()
