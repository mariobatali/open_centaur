import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from centaur_style import bootstrap, cli, fsutil, paths, rules, skills


class HarnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)

    def test_bad_profile_does_not_fall_back_to_core(self):
        for name in ("demo-nonexistent-xyz", "../demo", "C:\\demo", "/demo"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rules.sync_rules(profile=name, home=self.home, guard_worktree=False)
        self.assertFalse(list(self.home.iterdir()))

    def test_linked_checkout_guard_before_global_writes(self):
        for result in (subprocess.CompletedProcess([], 0, "x/y\nx\n"), subprocess.CompletedProcess([], 1, "")):
            with (
                patch.object(paths.subprocess, "run", return_value=result),
                patch.object(paths.shutil, "which", return_value="available"),
                self.assertRaises(RuntimeError),
            ):
                bootstrap.run_bootstrap(home=self.home, profile="core")
        self.assertFalse(list(self.home.iterdir()))

    def test_preflight_rejects_corrupt_last_file_without_touching_first(self):
        first, last = self.home / "first", self.home / "last"
        first.write_text("personal notes", encoding="utf-8")
        begin = "<!-- CENTAUR:BEGIN -->"
        end = "<!-- CENTAUR:END -->"
        for content in [begin, end, begin + begin + end, (begin + end) * 2, begin + "<!-- T3_FLOW:END -->"]:
            last.write_text(content, encoding="utf-8")
            with patch.object(rules, "get_rule_targets", return_value=[first, last]), self.assertRaises(ValueError):
                rules.sync_rules(profile="core", home=self.home, guard_worktree=False)
            self.assertEqual(first.read_text(), "personal notes")
            self.assertEqual(last.read_text(), content)

    def test_failed_atomic_replace_leaves_original_and_no_scratch_file(self):
        target = self.home / "only"
        target.write_text("keep", encoding="utf-8")
        with (
            patch.object(rules, "get_rule_targets", return_value=[target]),
            patch.object(Path, "replace", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            rules.sync_rules(profile="core", home=self.home, guard_worktree=False)
        self.assertEqual(list(self.home.iterdir()), [target])
        self.assertEqual(target.read_text(), "keep")

    def test_invalid_manifest_fails_before_sync(self):
        manifest = skills.read_manifest(paths.get_repo_root())
        directory = self.home / "core"
        directory.mkdir()
        for change in ({"skills": []}, {"targets": []}, {"schemaVersion": 0}, {"targets": ["~/../x"]},
                       {"targets": ["~/.agents/D:/elsewhere"]}, {"targets": ["~/"]},
                       {"skills": manifest["skills"] * 2}, {"skills": [{"name": "../x"}]}):
            (directory / "skills.json").write_text(json.dumps(manifest | change), encoding="utf-8")
            with self.subTest(change=str(change)[:20]), self.assertRaises(ValueError):
                skills.sync_skills(repo_root=self.home, home=self.home, guard_worktree=False)
        self.assertEqual(list(self.home.iterdir()), [directory])

    def test_linked_theme_preserves_audit_summary_and_refuses_install(self):
        profile = self.home / "demo"
        theme = profile / "theme"
        theme.mkdir(parents=True)
        (theme / "test.json").write_text("new", encoding="utf-8")
        outside = self.home / "outside"
        outside.mkdir()
        sentinel = outside / "test.json"
        sentinel.write_text("keep", encoding="utf-8")
        link = self.home / ".t3" / "userdata" / "themes"
        link.parent.mkdir(parents=True)
        fsutil.create_dir_link(link, outside)
        self.addCleanup(fsutil.unlink_non_recursive, link)
        with (
            patch.object(bootstrap, "get_profile_dir", return_value=profile),
            patch.object(bootstrap.shutil, "which", return_value="available"),
            patch.object(rules, "sync_rules", side_effect=[1, 0]),
            patch.object(skills, "sync_skills", return_value=0),
            patch.object(bootstrap, "ollama_available", return_value=False),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(bootstrap.run_bootstrap(check=True, home=self.home, profile="demo"), 1)
            report = output.getvalue()
            self.assertIn("INVALID   Refusing linked theme destination", report)
            self.assertIn("Ollama (optional for sys1): unavailable", report)
            self.assertIn("Bootstrap check found issues: global rules drift, theme asset test.json", report)
            with self.assertRaisesRegex(ValueError, "linked theme destination"):
                bootstrap.run_bootstrap(home=self.home, profile="demo")
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_relative_link_resolution_uses_link_parent(self):
        with patch.object(fsutil.os, "readlink", return_value="../source"):
            self.assertEqual(fsutil.read_link_target(self.home / "skills" / "link"),
                             fsutil.norm_path(self.home / "source"))

    def test_cli_reports_errors_and_sys1_leaves_argv_alone(self):
        original = sys.argv[:]
        with contextlib.redirect_stderr(io.StringIO()) as stderr, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["wiki", "lint", "--root", str(self.home)]), 1)
            self.assertIn("INDEX.md", stderr.getvalue())
            self.assertNotIn("Traceback", stderr.getvalue())
            self.assertEqual(cli.main(["sys1", "--help"]), 0)
        self.assertEqual(sys.argv, original)
