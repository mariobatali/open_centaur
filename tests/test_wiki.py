import contextlib
import io
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from open_centaur import bootstrap, cli, fsutil, wiki


class WikiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "notes"
        self.root.mkdir()
        self.index = self.root / "INDEX.md"
        self.index.write_text("[[common]] [[projects/red/map]] [[projects/blue]]", encoding="utf-8")
        self.page("common", "- Map shared.\n- Another topic.")
        self.page("projects/red/map", "- Map shared.\n- Map route bridge.")
        self.page("projects/blue", "- Bridge map secret.")

    def page(self, key, body, extra=""):
        path = self.root / (key + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# Map\nReviewed: 2024-01-01\nSource: abc123\n{extra}\n{body}\n", encoding="utf-8")

    def test_project_scope_ranking_and_citations(self):
        result = wiki.brief(self.root, "red", "what is the map route?", limit=2)
        self.assertIn("projects/red/map.md:6 | 2024-01-01 | abc123", result)
        self.assertLess(result.index("bridge"), result.index("Map shared"))
        self.assertNotIn("secret", result)
        self.assertNotIn("common.md", result)
        self.assertNotIn("Another topic", wiki.brief(self.root, None, "map"))
        self.assertIn("No matching evidence", wiki.brief(self.root, None, "bridge"))
        self.assertIn("secret", wiki.brief(self.root, "blue", "bridge"))
        self.assertNotIn("projects/blue", wiki.brief(self.root, "red", ""))
        self.assertIn("no active project page", wiki.brief(self.root, "typo", ""))

    def test_a_page_is_found_from_every_repo_it_names_as_a_source(self):
        page = self.root / "projects/blue.md"
        page.write_text(page.read_text(encoding="utf-8").replace("abc123", "blue/tool, https://host/me/green.git, red_widget."), encoding="utf-8")
        for project in ("red_widget", "tool", "green"):
            with self.subTest(project=project):
                found = wiki.brief(self.root, project, "secret")
                self.assertIn("projects/blue.md", found)
                self.assertNotIn("no active project page", found)
        self.assertNotIn("secret", wiki.brief(self.root, "widget", "secret"))  # whole names only
        self.assertNotIn("secret", wiki.brief(self.root, None, "secret"))

    def test_a_name_without_pages_says_which_names_have_them(self):
        self.assertIn("pages exist for: blue, red", wiki.brief(self.root, "typo", "bridge"))

    def test_expiry_boundary_and_lint(self):
        self.page("common", "- Temporary", "Expires: 2024-01-03\n")
        self.assertIn("Temporary", wiki.brief(self.root, None, "temporary", today=date(2024, 1, 2)))
        self.assertNotIn("Temporary", wiki.brief(self.root, None, "temporary", today=date(2024, 1, 3)))
        self.assertEqual(wiki.lint(self.root), 1)

    def test_read_only_and_no_stale_cache(self):
        def snapshot():
            return [(p, p.stat().st_mtime_ns) for p in sorted(self.root.rglob("*"))]

        before = snapshot()
        self.assertEqual(cli.main(["wiki", "lint", "--root", str(self.root)]), 0)
        self.assertEqual(cli.main(["wiki", "brief", "--root", str(self.root), "map"]), 0)
        self.assertEqual(before, snapshot())
        self.page("common", "- Revised")
        self.assertIn("Revised", wiki.brief(self.root, None, "revised"))

    def test_bad_links_orphan_and_size(self):
        self.index.write_text("[[absent]] [[broken", encoding="utf-8")
        with self.assertRaises(ValueError) as error:
            wiki.load(self.root)
        for message in ("missing from INDEX", "broken link", "malformed"):
            self.assertIn(message, str(error.exception))
        self.index.write_text("x" * 8193, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "8192"):
            wiki.load(self.root)

    def test_invalid_provenance_dates_and_unbounded_bullets(self):
        for body in ("- missing metadata", "Reviewed: 2099-01-01\nSource: test\n- future",
                     "Reviewed: 2024-01-01\nSource: x\n- " + "b" * 481):
            with self.subTest(body=body[:20]), self.assertRaises(ValueError):
                (self.root / "common.md").write_text("# Map\n" + body, encoding="utf-8")
                wiki.load(self.root)

    def test_a_note_with_a_token_is_refused(self):
        self.page("projects/blue", "- Bridge map.")
        for token in ("glpat-" + "a1B2_c3-D4e5F6g", "ghp_" + "a1" * 10):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, "key or token") as caught:
                wiki.add(self.root, "blue", f"CI logs in with {token}", "ci run")
            self.assertNotIn(token, str(caught.exception))
        # Naming the prefix is not a secret.
        self.assertIsNone(wiki._SECRET.search("GitLab tokens start with glpat- and expire"))

    def test_linked_directory_is_not_traversed(self):
        outside = self.base / "elsewhere"
        outside.mkdir()
        link = self.root / "jump"
        fsutil.create_dir_link(link, outside)
        try:
            with self.assertRaisesRegex(ValueError, "linked wiki entry"):
                wiki.load(self.root)
        finally:
            fsutil.unlink_non_recursive(link)
        self.assertTrue(outside.exists())

    def test_profile_resolution_and_check_without_network_or_global_writes(self):
        profile = self.base / "profiles" / "demo"
        profile.mkdir(parents=True)
        pointer = profile / "wiki.path"
        pointer.write_text("../../notes\n", encoding="utf-8")
        self.assertEqual(wiki.configured_root(profile), self.root)
        with (
            patch.dict(os.environ, {"CENTAUR_PROFILES_DIR": str(profile.parent)}),
            patch.object(bootstrap.shutil, "which", return_value="present"),
            patch.object(bootstrap, "ollama_available", return_value=False),
            patch.object(bootstrap.skills, "sync_skills", return_value=0),
            patch.object(bootstrap.rules, "sync_rules", return_value=0),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cli.main(["check", "--profile", "demo"]), 0)
            pointer.write_text("../../missing", encoding="utf-8")
            self.assertEqual(cli.main(["check", "--profile", "demo"]), 1)
            self.assertFalse((self.base / "missing").exists())
