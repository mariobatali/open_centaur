"""`centaur playtest`: a list may only say what git, the files and the tests can prove."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from centaur_style import cli, playtest

NOTES = "played it!!\n- shield sound: less chime | more sub\n- enemy speed??\n- menu glow\n"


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
        self.git("add", "-A")
        self.git("commit", "-qm", "list")
        self.fix = self.commit("game.txt", "v1")
        self.clip = self.repo.parent / "shield.mp4"  # outside the repo: clips are rarely committed
        self.clip.write_bytes(b"clip")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name: str, text: str) -> str:
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", text)
        return self.git("rev-parse", "--short=10", "HEAD")

    def fill(self, *rows: str, **fields: str) -> None:
        text = self.list.read_text(encoding="utf-8")
        text = text.replace("|---|---|---|---|---|\n", "|---|---|---|---|---|\n" + "".join(f"| {r} |\n" for r in rows))
        for key, value in fields.items():
            label = key.replace("_", " ").capitalize()
            text = text.replace(f"- {label}: ", f"- {label}: {value}")
        self.list.write_text(text, encoding="utf-8")
        self.git("commit", "-qam", "fill")

    def check(self, **kwargs) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = playtest.check(self.list, self.repo, **kwargs)
        return code, out.getvalue()

    def test_new_keeps_the_words_and_never_overwrites(self):
        text = self.list.read_text(encoding="utf-8")
        self.assertIn(f"- Base: {self.old}\n", text)
        for line in NOTES.splitlines():
            self.assertIn(f"> {line}\n", text)
        with self.assertRaisesRegex(ValueError, "already exists"):
            playtest.new(self.list, self.repo, NOTES, title="again")

    def test_an_honest_list_passes(self):
        self.fill(
            rf"1 | shield sound: less chime \| more sub | **Done**: new layer | `{self.fix}` | {self.clip}",
            "2 | enemy speed | your call: A 1.2x or B 1.5x | | ",
            "3 | menu glow | not started | | ",
        )
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("1. shield sound", out)
        self.assertIn("A 1.2x or B 1.5x", out)
        self.assertIn("3 notes: 1 done, 1 your call, 1 not started", out)
        self.assertIn("nothing was tested", out)
        self.assertNotIn("dropped", out)

    def test_each_false_claim_fails(self):
        self.git("checkout", "-qb", "side")
        side = self.commit("side.txt", "side")
        self.git("checkout", "-q", "main")
        empty, stale = self.repo.parent / "empty.mp4", self.repo.parent / "stale.mp4"
        empty.touch()
        stale.write_bytes(b"clip")
        os.utime(stale, (1, 1))
        good = f"`{self.fix}` | {self.clip}"
        claims = {
            f"done |  | {self.clip}": "no commit",
            f"done | `deadbeef00` | {self.clip}": "doesn't exist",
            f"done | `{side}` | {self.clip}": "isn't on this branch",
            f"done | `{self.old}` | {self.clip}": "commit " + self.old + " is older",
            f"done | `{self.fix}` | ": "no clip",
            f"done | `{self.fix}` | gone.mp4": "missing or empty",
            f"done | `{self.fix}` | {empty}": "missing or empty",
            f"done | `{self.fix}` | {stale}": "is older than this round",
            f"done | `{self.fix}` | {self.clip}, gone.mp4": "missing or empty",
            f"done | `{self.fix}` | none": "say why",
            "your call | | ": "say what the choice is",
            "skipped | | ": "say why",
            f"finished | {good}": "status must start with",
            f"donezo | {good}": "status must start with",
        }
        self.fill(*(f"{n} | note | {claim}" for n, claim in enumerate(claims, 1)), f"99 | fine | done | {good}")
        code, out = self.check()
        self.assertEqual(code, 1)
        lines = [line for line in out.splitlines() if line.startswith("FAIL")]
        self.assertEqual(len(lines), len(claims), out)
        for line, expected in zip(lines, claims.values()):
            self.assertIn(expected, line)
        self.assertIn(f"1 done, {len(claims)} not proven", out)

    def test_nothing_to_see_needs_only_a_reason(self):
        self.fill(f"1 | loads faster | done | `{self.fix}` | none: startup time only")
        self.assertEqual(self.check()[0], 0)

    def test_a_number_used_twice_fails(self):
        self.fill("1 | a | not started | | ", "1 | b | not started | | ")
        self.assertEqual(self.check()[0], 1)

    def test_off_limits_files_fail_committed_or_not(self):
        self.fill("1 | a | not started | | ", keep_out="`dist/**`, native\\target, *.key")
        self.assertIn("no off-limits files changed", self.check()[1])
        for name in ("dist/app.js", "native/target/x.exe", "secret.key"):
            file = self.repo / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("x", encoding="utf-8")
            code, out = self.check()
            self.assertEqual((code, name in out), (1, True), out)
            file.unlink()
        self.assertEqual(self.check()[0], 0)
        self.commit("dist/app.js", "x")
        self.assertEqual(self.check()[0], 1)
        # Similar names are not the same folder.
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("distance.txt", "x")
        self.assertEqual(self.check()[0], 0)

    def test_the_test_command_decides(self):
        self.fill("1 | a | not started | | ", test="echo broken-thing; exit 3")
        code, out = self.check()
        self.assertEqual((code, "broken-thing" in out), (1, True), out)
        code, out = self.check(run_test=False)
        self.assertEqual((code, "tests not run" in out), (0, True), out)

    def test_a_dropped_note_is_pointed_out(self):
        self.fill("1 | shield sound | not started | | ")
        self.assertIn("3 list lines but only 1", self.check()[1])

    def test_empty_or_unfinished_lists_are_refused(self):
        with self.assertRaisesRegex(ValueError, "no notes"):
            self.check()
        self.fill("1 | a | not started | | ")
        text = self.list.read_text(encoding="utf-8")
        self.list.write_text(text.replace(f"- Base: {self.old}", "- Base: "), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Base must be"):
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
        self.assertIn("> 1. caf\u00e9 menu \u2728", text)
        self.assertIn("- Keep out: dist, *.key", text)
        self.assertIn("has no notes in its table", out.getvalue())


if __name__ == "__main__":
    unittest.main()
