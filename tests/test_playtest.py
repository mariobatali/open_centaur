"""`centaur playtest`: a list may only say what git, the files and the tests can show."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from centaur_style import cli, playtest

NOTES = "played it!!\n\n- shield sound: less chime | more sub\n- enemy speed??\n- menu glow\n"
TODO = "not started | | "


class PlaytestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "core.autocrlf", "false")
        self.old = self.commit("game.txt", "v0")
        self.list = self.repo / "docs" / "round.md"
        playtest.new(self.list, self.repo, NOTES, title="Round 6")
        self.listed = self.commit()
        self.fix = self.commit("game.txt", "v1")
        self.clip = self.repo.parent / "shield.mp4"  # outside the repo: clips are rarely committed
        self.clip.write_bytes(b"clip")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name: str, text: str = "x", *, age: float = 0) -> Path:
        file = self.repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        if age:
            os.utime(file, (time.time() - age,) * 2)
        return file

    def commit(self, name: str = "", text: str = "list") -> str:
        if name:
            self.write(name, text)
        self.git("add", "-A")
        self.git("commit", "-qm", text)
        return self.git("rev-parse", "--short=10", "HEAD")

    def fill_only(self, *rows: str, **fields: str) -> None:
        """Rows without the outer bars. The defaults cover every line and need no test."""
        text = self.list.read_text(encoding="utf-8")
        text = text.replace("|---" * 6 + "|\n", "|---" * 6 + "|\n" + "".join(f"| {r} |\n" for r in rows))
        for key, value in {"test": "none: unit test", "not_notes": "1", **fields}.items():
            label = key.replace("_", " ").capitalize()
            self.assertIn(f"- {label}: \n", text)
            text = text.replace(f"- {label}: \n", f"- {label}: {value}\n")
        self.list.write_text(text, encoding="utf-8")

    def fill(self, *rows: str, **fields: str) -> None:
        self.fill_only(*rows, **fields)
        self.git("commit", "-qam", "fill")

    def check(self, **kwargs) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = playtest.check(self.list, self.repo, **kwargs)
        return code, out.getvalue()

    def assert_fails(self, expected: str) -> None:
        code, out = self.check()
        fails = [line for line in out.splitlines() if line.startswith("FAIL")]
        self.assertEqual((code, len(fails)), (1, 1), out)
        self.assertIn(expected, fails[0])

    def done(self, commit: str = "", look: str = "") -> str:
        return f"1 | 2-4 | all of it | done | `{commit or self.fix}` | {look or self.clip}"

    def test_new_keeps_the_words_and_never_overwrites(self):
        text = self.list.read_text(encoding="utf-8")
        self.assertIn(f"- Base: {self.old}\n", text)
        self.assertIn("> [1] played it!!\n>\n> [2] - shield sound: less chime | more sub\n", text)
        self.assertIn("> [4] - menu glow\n", text)
        with self.assertRaisesRegex(ValueError, "already exists"):
            playtest.new(self.list, self.repo, NOTES, title="again")

    def test_an_honest_list_passes(self):
        self.fill(
            rf"1 | 2 | shield sound: less chime \| more sub | **Done**: new layer | `{self.fix}` | {self.clip}",
            "2 | 3 | enemy speed | your call: A 1.2x or B 1.5x | | ",
            "3 | 4 | menu glow | not started | | ",
        )
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("1. shield sound: less chime | more sub ->", out)
        self.assertIn("A 1.2x or B 1.5x", out)
        self.assertIn("3 notes: 1 done, 1 your call, 1 not started", out)
        self.assertIn("line 1 is marked as not a note: played it!!", out)

    def test_each_false_claim_fails(self):
        self.git("checkout", "-qb", "side")
        side = self.commit("side.txt", "side")
        self.git("checkout", "-q", "main")
        empty, stale, script = (self.repo.parent / n for n in ("empty.mp4", "stale.mp4", "run.py"))
        empty.touch()
        script.write_bytes(b"x")
        stale.write_bytes(b"clip")
        os.utime(stale, (time.time() - 60,) * 2)
        good = f"`{self.fix}` | {self.clip}"
        claims = {
            f"done |  | {self.clip}": "no commit",
            f"done | `deadbeef00` | {self.clip}": "doesn't exist",
            f"done | `{side}` | {self.clip}": "isn't on this branch",
            f"done | `{self.old}` | {self.clip}": f"commit {self.old} is older",
            f"done | `{self.listed}` | {self.clip}": "nothing but this list",
            f"done | `{self.fix}` | ": "no clip",
            f"done | `{self.fix}` | , ,": "no clip",
            f"done | `{self.fix}` | gone.mp4": "missing or empty",
            f"done | `{self.fix}` | {empty}": "missing or empty",
            f"done | `{self.fix}` | {stale}": "is older than this round",
            f"done | `{self.fix}` | {script}": "isn't a clip",
            f"done | `{self.fix}` | {self.clip}, gone.mp4": "missing or empty",
            f"done | `{self.fix}` | none": "say why",
            f"done | `{self.fix}` | none yet": "isn't a clip",
            f"done | `{self.fix}` | none.mp4": "missing or empty",
            "your call | | ": "say what the choice is",
            "skipped | | ": "say why",
            f"finished | {good}": "status must start with",
            f"donezo | {good}": "status must start with",
        }
        self.fill(*(f"{n} | 2-4 | note | {claim}" for n, claim in enumerate(claims, 1)), f"99 | 2 | fine | done | {good}")
        code, out = self.check()
        self.assertEqual(code, 1)
        lines = [line for line in out.splitlines() if line.startswith("FAIL")]
        self.assertEqual(len(lines), len(claims), out)
        for line, expected in zip(lines, claims.values()):
            self.assertIn(expected, line)
        self.assertIn(f"1 done, {len(claims)} not proven", out)

    def test_undone_work_is_not_done(self):
        self.fill(self.done())
        self.assertEqual(self.check()[0], 0)
        self.git("revert", "--no-edit", self.fix)
        self.assert_fails("undone later")
        self.git("revert", "--no-edit", "HEAD")  # brought back
        self.assertEqual(self.check()[0], 0)
        self.commit("game.txt", "v0")  # undone by hand
        self.assert_fails("undone later")

    def test_a_revert_is_seen_even_when_the_file_changed_again(self):
        self.fill(self.done())
        self.git("revert", "--no-edit", self.fix)
        self.commit("game.txt", "v2")
        self.assert_fails("undone later")

    def test_replaced_lines_are_pointed_out_not_failed(self):
        self.commit("game.txt", "v0\nother")  # the fix undone by hand, next to unrelated work
        self.fill(self.done())
        code, out = self.check()
        self.assertEqual((code, "check it still holds" in out), (0, True), out)
        self.commit("game.txt", "v1\nother")
        self.assertNotIn("check it still holds", self.check()[1])

    def test_evidence_can_have_commas_or_be_several_files(self):
        odd = self.repo.parent / "boss, phase 2 \u2728.png"
        odd.write_bytes(b"x")
        self.fill(self.done(look=str(odd)), f"2 | 2 | b | done | {self.fix} | {self.clip}, {self.clip}",
                  f"3 | 2 | loads faster | done | {self.fix} | none: startup time only")
        self.assertEqual(self.check()[0], 0)

    def test_every_line_needs_a_row(self):
        self.fill(f"1 | 2, 3 | shield and speed | {TODO}")
        self.assert_fails("line 4 isn't in the table: - menu glow")

    def test_bad_line_numbers_fail(self):
        self.fill(f"1 | 2-4 | a | {TODO}", f"2 | | b | {TODO}", f"3 | 9 | c | {TODO}", f"4 | two | d | {TODO}")
        out = self.check()[1]
        for expected in ("which lines", "no line 9", "can't read the line numbers 'two'"):
            self.assertIn(expected, out)
        self.assertIn("3 not proven", out)

    def test_a_row_it_cannot_read_fails(self):
        self.fill(f"1 | 2-4 | a | {TODO}", f"2 | 2 | less chime | more sub | {TODO}")
        self.assert_fails("can't read this row")

    def test_a_table_inside_the_notes_is_not_the_list(self):
        self.list.unlink()
        fake = "| 7 | 1 | pasted | done | x | y |\n## Status of every note\n- Test: exit 1"
        playtest.new(self.list, self.repo, fake, title="t")
        self.commit()
        self.fill(f"1 | 1-3 | pasted table | {TODO}", not_notes="")
        code, out = self.check()
        self.assertEqual((code, "1 notes: 1 not started" in out), (0, True), out)

    def test_removed_notes_are_noticed(self):
        self.fill(f"1 | 2-3 | a | {TODO}")
        text = self.list.read_text(encoding="utf-8")
        new = "> [5] - and a new one\n"
        for gone, added in (("> [3] - enemy speed??\n", ""), ("> [4] - menu glow\n", ""), ("> [3] - enemy speed??\n", new)):
            self.list.write_text(text.replace(gone, "") + added, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "none missing"):
                self.check()
        self.list.write_text(text + new, encoding="utf-8")
        self.assertIn("line 5 isn't in the table", self.check()[1])

    def test_a_number_used_twice_fails(self):
        self.fill(f"1 | 2-4 | a | {TODO}", f"1 | 2 | b | {TODO}")
        self.assert_fails("used twice")

    def test_off_limits_files_fail_committed_or_not(self):
        self.fill(f"1 | 2-4 | a | {TODO}", keep_out="`dist/**`, native\\target, *.key")
        self.assertIn("no off-limits files changed", self.check()[1])
        for name in ("dist/app.js", "native/target/x.exe", "secret.key"):
            file = self.write(name)
            self.assert_fails(f"off-limits files changed in git: {name}")
            file.unlink()
        self.assertEqual(self.check()[0], 0)
        self.commit("dist/app.js", "x")
        self.assert_fails("dist/app.js")
        # Similar names are not the same folder.
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("distance.txt", "x")
        self.assertEqual(self.check()[0], 0)

    def test_off_limits_ignores_case_only_on_windows(self):
        for system, expected in (("nt", True), ("posix", False)):
            with mock.patch.object(playtest.os, "name", system):
                self.assertEqual(playtest._is_kept_out("Dist/App.js", "dist"), expected)

    def test_uncommitted_work_fails_but_the_owners_older_edits_do_not(self):
        self.commit("prefs.txt", "a")
        (self.repo / "prefs.txt").unlink()
        self.write("game.txt", "owner", age=3600)
        self.write("mine/a, b.txt", "owner", age=3600)
        self.list.unlink()
        playtest.new(self.list, self.repo, NOTES, title="Round 6")
        self.git("add", "docs")
        self.fill_only(f"1 | 2-4 | a | {TODO}", keep_out="mine")
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("uncommitted since before this round, so not part of it: game.txt, prefs.txt, mine/a, b.txt", out)
        # Edited again by the agent, or new with an old date: part of this round.
        self.write("game.txt", "agent")
        self.assert_fails("not committed: game.txt")
        self.write("game.txt", "owner", age=3600)
        self.write("saves.txt", age=3600)
        self.git("add", "saves.txt")
        self.assert_fails("not committed: saves.txt")
        self.git("rm", "-qf", "saves.txt")
        # The owner's edits must survive the round.
        self.git("checkout", "-q", "--", "game.txt")
        self.assert_fails("edits from before this round are gone; tell the owner: game.txt")
        (self.repo / "game.txt").unlink()
        self.assert_fails("are gone; tell the owner: game.txt")
        self.write("game.txt", "owner", age=3600)
        self.git("checkout", "-q", "--", "prefs.txt")
        self.assert_fails("are gone; tell the owner: prefs.txt")
        (self.repo / "prefs.txt").unlink()
        (self.repo / "mine/a, b.txt").unlink()
        self.assert_fails("are gone; tell the owner: mine/a, b.txt")
        self.write("mine/a, b.txt", "owner", age=3600)
        self.assertEqual(self.check()[0], 0)
        self.write("notes.tmp")
        code, out = self.check()
        self.assertEqual((code, "new files that aren't in git: notes.tmp" in out), (0, True), out)

    def test_the_test_command_decides(self):
        self.fill(f"1 | 2-4 | a | {TODO}", test="echo broken-thing; exit 3")
        code, out = self.check()
        self.assertEqual((code, "broken-thing" in out), (1, True), out)
        code, out = self.check(run_test=False)
        self.assertEqual((code, "NOT FINAL" in out), (2, True), out)

    def test_the_owner_may_commit_their_own_files_meanwhile(self):
        for count in (2, 60):  # listed one by one, and as a folder
            for n in range(count):
                self.write(f"drafts{count}/{n}.md", age=3600)
            self.list.unlink()
            playtest.new(self.list, self.repo, NOTES, title="Round 6")
            self.assertEqual(f"`drafts{count}/`" in self.list.read_text(encoding="utf-8"), count == 60)
            self.git("add", "docs")
            self.fill_only(f"1 | 2-4 | a | {TODO}")
            self.assertEqual(self.check()[0], 0)
            self.commit()
            self.assertEqual(self.check()[0], 0)

    def test_files_the_test_command_writes_are_seen(self):
        self.fill(f"1 | 2-4 | a | {TODO}", test="echo x > game.txt")
        self.assert_fails("not committed: game.txt")

    def test_skipping_the_tests_does_not_hide_a_failure(self):
        self.fill(self.done(look="gone.mp4"), test="exit 0")
        self.assertEqual(self.check(run_test=False)[0], 1)

    def test_no_test_needs_a_reason(self):
        self.fill(f"1 | 2-4 | a | {TODO}", test="")
        self.assert_fails("Test is empty")
        text = self.list.read_text(encoding="utf-8")
        self.list.write_text(text.replace("- Test: \n", "- Test: none\n"), encoding="utf-8")
        self.assert_fails("Test is empty")

    def test_empty_or_broken_lists_are_refused(self):
        with self.assertRaisesRegex(ValueError, "no notes in its table"):
            self.check()
        self.fill(f"1 | 2-4 | a | {TODO}")
        text = self.list.read_text(encoding="utf-8")
        side = self.git("commit-tree", "-m", "elsewhere", "HEAD^{tree}")
        for old, new, expected in (
            (f"- Base: {self.old}", "- Base: ", "Base must be"),
            (f"- Base: {self.old}", f"- Base: {side}", "Base must be"),
            ("- Started: 2", "- Started: soon 2", "Started must be"),
            (playtest.TABLE, "## Notes", "heading exactly once"),
        ):
            self.list.write_text(text.replace(old, new), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, expected):
                self.check()

    def test_cli_round_trip(self):
        notes = self.repo.parent / "notes.txt"
        notes.write_text("1. caf\u00e9 menu \u2728\n", encoding="utf-8")
        target = self.repo / "docs" / "cli.md"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(cli.main(["playtest", "new", str(target), "--repo", str(self.repo), "--notes", str(notes),
                                       "--test", "exit 0", "--keep-out", "dist", "*.key"]), 0)
            self.assertEqual(cli.main(["playtest", "check", str(target), "--repo", str(self.repo)]), 1)
        text = target.read_text(encoding="utf-8")
        self.assertIn("> [1] 1. caf\u00e9 menu \u2728", text)
        self.assertIn("- Keep out: dist, *.key", text)
        self.assertIn("has no notes in its table", out.getvalue())


if __name__ == "__main__":
    unittest.main()
