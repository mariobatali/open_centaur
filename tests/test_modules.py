"""Unit tests for the shared modules: report.Audit, fsutil, theme, skills install errors, sys1 schemas."""

import contextlib
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from open_centaur import cli, fsutil, report, skills, sys1, theme


class AuditTests(unittest.TestCase):
    def test_check_records_and_install_raises_the_given_error(self):
        audit = report.Audit(check=True)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            audit.problem("MISSING", "thing", FileNotFoundError)
        self.assertEqual(out.getvalue(), "MISSING   thing\n")
        self.assertEqual(audit.exit_code(), 1)
        with self.assertRaisesRegex(FileNotFoundError, "thing"):
            report.Audit(check=False).problem("MISSING", "thing", FileNotFoundError)
        self.assertEqual(report.Audit(check=False).exit_code(), 0)


class FsutilTests(unittest.TestCase):
    def test_atomic_write_replaces_content_and_leaves_no_scratch_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "rules.md"
            fsutil.atomic_write_text(target, "one\n")
            fsutil.atomic_write_text(target, "two\n")
            self.assertEqual(target.read_bytes(), b"two\n", "rules files stay LF on Windows")
            self.assertEqual([p.name for p in target.parent.iterdir()], ["rules.md"])


class ThemeTests(unittest.TestCase):
    def test_check_install_check_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, profile = Path(tmp) / "home", Path(tmp) / "profile"
            (profile / "theme").mkdir(parents=True)
            (profile / "theme" / "a.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(theme.theme_dirs(profile, home), "no ~/.t3/userdata means skip")
            (home / ".t3" / "userdata").mkdir(parents=True)
            src, dst = theme.theme_dirs(profile, home)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(theme.sync_theme(src, dst, check=True), ["a.json"])
                self.assertFalse(dst.exists(), "check mode must not write")
                self.assertEqual(theme.sync_theme(src, dst), [])
                self.assertEqual(theme.sync_theme(src, dst, check=True), [])
            self.assertEqual([line.split()[0] for line in out.getvalue().splitlines()], ["OUTDATED", "synced", "current"])


class SkillsInstallErrorTests(unittest.TestCase):
    def _repo(self, tmp: Path, skill_md: str | None, local_path: str = "skills/demo") -> Path:
        repo = tmp / "repo"
        (repo / "core").mkdir(parents=True)
        if skill_md is not None:
            (repo / "skills" / "demo").mkdir(parents=True)
            (repo / "skills" / "demo" / "SKILL.md").write_text(skill_md, encoding="utf-8")
        manifest = {"schemaVersion": 4, "targets": ["~/.claude/skills"],
                    "skills": [{"name": "demo", "type": "local", "localPath": local_path}]}
        (repo / "core" / "skills.json").write_text(json.dumps(manifest), encoding="utf-8")
        return repo

    def test_install_raises_and_check_reports_without_writing(self):
        cases = [
            (None, FileNotFoundError, "MISSING"),
            ("# no frontmatter\n", ValueError, "INVALID"),
            ("---\nname: other\n---\n", ValueError, "MISMATCH"),
        ]
        for skill_md, error, tag in cases:
            with self.subTest(tag=tag, skill_md=skill_md), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                repo, home = self._repo(tmp, skill_md), tmp / "home"
                kwargs = {"repo_root": repo, "home": home, "guard_worktree": False}
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(skills.sync_skills(check=True, **kwargs), 1)
                self.assertTrue(out.getvalue().startswith(tag), out.getvalue())
                self.assertFalse(home.exists(), "check mode must not create link folders")
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(error):
                    skills.sync_skills(**kwargs)
                self.assertFalse((home / ".claude" / "skills" / "demo").exists())


class Sys1SchemaTests(unittest.TestCase):
    def _evaluate(self, question, text, evidence, state=""):
        prompts = []

        def reply(system, prompt, **kwargs):
            prompts.append(prompt)
            return text, evidence, 1.0

        engine = sys1.LocalDecisionEngine()
        with patch.object(sys1.LocalDecisionEngine, "_single_token_logprobs", side_effect=reply):
            return engine.evaluate({"q": question}, state=state)["answers"]["q"], prompts[0]

    def test_choice_and_score_decided_schema(self):
        choice, prompt = self._evaluate(sys1.Choice(["red", "blue"]), "B",
                                        [{"token": "B", "logprob": math.log(0.75)},
                                         {"token": "A", "logprob": math.log(0.25)}])
        self.assertNotIn("STATE:", prompt)
        self.assertEqual(choice["type"], "choice")
        self.assertFalse(choice["abstained"])
        self.assertEqual(choice["value"], "blue")
        self.assertEqual(choice["distribution"], {"red": 0.25, "blue": 0.75})

        score, prompt = self._evaluate(sys1.Score("Contrast?"), "4", [{"token": "4", "logprob": 0.0}], state="ctx")
        self.assertIn("STATE:\nctx", prompt)
        self.assertEqual((score["raw_score"], score["normalized_score"], score["confidence"]), (4.0, 0.75, 1.0))

    def test_abstained_answers_do_not_share_mutable_fields(self):
        first, _ = self._evaluate(sys1.Score("x"), "?", [])
        second, _ = self._evaluate(sys1.Score("x"), "?", [])
        self.assertTrue(first["abstained"])
        self.assertEqual(set(first), {"type", "abstained", "confidence", "raw_score", "normalized_score",
                                      "distribution", "latency_ms"})
        first["distribution"]["leak"] = 1
        self.assertEqual(second["distribution"], {})
        third, _ = self._evaluate(sys1.Score("x"), "?", [])
        self.assertEqual(third["distribution"], {})


class CliTests(unittest.TestCase):
    def test_sync_skills_check_and_update_are_mutually_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit_info:
            cli.main(["sync-skills", "--check", "--update"])
        self.assertEqual(exit_info.exception.code, 2)

    def test_sync_rules_check_is_wired(self):
        with patch.object(cli.rules, "sync_rules", return_value=1) as sync:
            self.assertEqual(cli.main(["sync-rules", "--check", "--profile", "core"]), 1)
        sync.assert_called_once_with(check=True, profile="core")


if __name__ == "__main__":
    unittest.main()
