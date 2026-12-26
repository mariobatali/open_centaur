import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from open_centaur import bootstrap, cli, fsutil, paths, route_text, routes, routing, rules, skills


REPO_ROOT = Path(__file__).resolve().parent.parent


class PortabilityTests(unittest.TestCase):
    def test_release_diagram_and_repair_routing_are_current(self):
        manifest = json.loads((REPO_ROOT / "core" / "skills.json").read_text(encoding="utf-8"))
        figures = {
            "overview.svg": ("You", "Lead", "Builders", "Judge", "Tern", "T3 Code", "OMP", "local model", "tern-orchestrator MCP", "t3-code MCP", "Live board", "every answer ends in notes", "Notes + wiki"),
            "control_plane_sync.svg": ("uv run centaur <cmd>", "sync-rules", "centaur status", "centaur brief", f"({len(manifest['skills'])} skills)"),
            "architecture.svg": ("gemini-4-neon (high)", "gpt-6.3-astra", "opus 5.6", "helium (high)",
                                 "centaur status", "centaur brief", "centaur wiki add", "centaur chats"),
            "system_architecture.svg": ("core/FLOW.md", "core/routes.toml", *(skill["name"] for skill in manifest["skills"]),
                                        "tern-orch quota", "probe_failed", "centaur route <task>", "--author <family>", "chat_handoff",
                                        "confirm_effort=true", "wait_command", "NOTES:", "centaur sys1", "eyecheck", "final call"),
        }
        leak_tokens = ("C:\\Users", "C:/Users", "F:\\", "F:/", "Z:\\", "Z:/", "/Users/", "/home/")
        for filename, expected_substrings in figures.items():
            svg_path = REPO_ROOT / "docs" / filename
            raw = svg_path.read_text(encoding="utf-8")
            diagram = ET.parse(svg_path)
            joined = "\n".join(diagram.getroot().itertext())
            self.assertNotIn("bootstrap.ps1", raw, f"{filename} still references bootstrap.ps1")
            for leak in leak_tokens:
                self.assertNotIn(leak.lower(), raw.lower(), f"{filename} leaked {leak!r}")
            for token in expected_substrings:
                self.assertIn(token, joined, f"{filename} missing expected label {token!r}")
        overview = ET.parse(REPO_ROOT / "docs" / "overview.svg").iter("{http://www.w3.org/2000/svg}text")
        self.assertLessEqual(len(" ".join("".join(t.itertext()) for t in overview).split()), 130, "the README figure is meant to be simple")

        public_docs = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "tern-plugins" / "README.md",
            REPO_ROOT / "tern-orchestrator" / "README.md",
            REPO_ROOT / "tern-orchestrator" / "AGENTS.md",
            *sorted((REPO_ROOT / "docs").glob("*.md")),
            *sorted((REPO_ROOT / "skills").glob("*/SKILL.md")),
        ]
        for doc_path in public_docs:
            raw = doc_path.read_text(encoding="utf-8")
            for leak in leak_tokens:
                self.assertNotIn(leak.lower(), raw.lower(), f"{doc_path.name} leaked {leak!r}")

        judge = (REPO_ROOT / "skills" / "ams-judge" / "SKILL.md").read_text(encoding="utf-8")
        revise = judge.split("**`REVISE`**:", 1)[1].split("**`BACKTRACK`**:", 1)[0]
        self.assertIn("centaur route build", revise)
        self.assertIn("--author <family>", judge)
        # Models live in core/routes.toml only.
        for slot in routes.load_routes(REPO_ROOT)["slots"].values():
            self.assertNotIn(slot["model"], judge)
        retired_models = ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "opus-5-5", "sonnet-5-5", "gemini-4-hydrogen")
        for check_path in (
            REPO_ROOT / "core" / "FLOW.md",
            REPO_ROOT / "skills" / "ams-judge" / "SKILL.md",
            REPO_ROOT / "skills" / "ams-debate" / "SKILL.md",
        ):
            raw = check_path.read_text(encoding="utf-8")
            for retired in retired_models:
                self.assertNotIn(retired, raw, f"{check_path.name} still references retired model {retired!r}")

    def test_core_flow_stays_within_10kb_budget(self):
        size = (REPO_ROOT / "core" / "FLOW.md").stat().st_size
        self.assertLessEqual(size, 10 * 1024, f"core/FLOW.md is {size} bytes; keep it <= 10 KB")

    def test_project_and_lockfile_require_python_312(self):
        project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
        self.assertEqual(project["project"]["requires-python"], ">=3.12")
        self.assertEqual(lock["requires-python"], ">=3.12")

    def test_core_flow_and_overlays_have_no_windows_user_path_leaks(self):
        flow = (REPO_ROOT / "core" / "FLOW.md").read_text(encoding="utf-8")
        linux_overlay = (REPO_ROOT / "profiles" / "linux-server" / "overlay.md").read_text(encoding="utf-8")
        win_overlay = (REPO_ROOT / "profiles" / "example-windows" / "overlay.md").read_text(encoding="utf-8")
        for label, text in [
            ("core/FLOW.md", flow),
            ("profiles/linux-server/overlay.md", linux_overlay),
            ("profiles/example-windows/overlay.md", win_overlay),
        ]:
            for token in ["C:\\Users", "F:\\", "Z:\\"]:
                self.assertNotIn(token.lower(), text.lower(), f"{label} leaked {token!r}")
        for token in ["SuperCollider", "PowerShell", "pwsh"]:
            self.assertNotIn(token.lower(), flow.lower(), f"core/FLOW.md leaked {token!r}")
            self.assertNotIn(token.lower(), linux_overlay.lower(), f"profiles/linux-server/overlay.md leaked {token!r}")
        self.assertLessEqual(len(flow.encode("utf-8")), 10 * 1024)

    def test_profile_lookup_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_repo = tmp_path / "repo"
            ext_profiles = tmp_path / "ext_profiles"
            (fake_repo / "core").mkdir(parents=True)
            (fake_repo / "core" / "FLOW.md").write_text("# Core\n", encoding="utf-8")
            (fake_repo / "profiles" / "demo").mkdir(parents=True)
            (fake_repo / "profiles.local" / "demo").mkdir(parents=True)
            (ext_profiles / "demo").mkdir(parents=True)
            (ext_profiles / "demo" / "overlay.md").write_text("Profile dir: {{PROFILE_DIR}}\n", encoding="utf-8")

            with patch.dict(os.environ, {"CENTAUR_PROFILES_DIR": str(ext_profiles)}, clear=False):
                ext_dir = (ext_profiles / "demo").resolve()
                ext_overlay = ext_dir / "overlay.md"
                self.assertEqual(paths.get_profile_dir("demo", repo_root=fake_repo), ext_dir)
                prof, block = rules.compose_rules(profile="demo", repo_root=fake_repo, home=tmp_path)
                self.assertEqual(prof, "demo")
                self.assertIn(str(ext_dir), block)
                begin_line = block.splitlines()[0]
                self.assertIn(f"edit core/FLOW.md or {ext_overlay}", begin_line)
                self.assertNotIn("profiles/demo/overlay.md", begin_line)

            with patch.dict(os.environ, {"CENTAUR_PROFILES_DIR": ""}, clear=False):
                self.assertEqual(paths.get_profile_dir("demo", repo_root=fake_repo), fake_repo / "profiles.local" / "demo")
                _, local_block = rules.compose_rules(profile="demo", repo_root=fake_repo, home=tmp_path)
                self.assertIn("edit core/FLOW.md, then run", local_block.splitlines()[0])

            _, core_block = rules.compose_rules(profile="core", repo_root=fake_repo, home=tmp_path)
            self.assertIn("edit core/FLOW.md, then run", core_block.splitlines()[0])


class RulesTests(unittest.TestCase):
    def test_rules_sync_and_check_omp_only_when_installed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(paths.shutil, "which", return_value=None):
            home = Path(tmp)
            omp_rules = home / ".omp" / "agent" / "AGENTS.md"
            kwargs = {"profile": "linux-server", "repo_root": REPO_ROOT, "home": home}

            self.assertEqual(rules.sync_rules(guard_worktree=False, **kwargs), 0)
            self.assertEqual(rules.sync_rules(check=True, **kwargs), 0)
            self.assertFalse((home / ".omp").exists())

            (home / ".omp").mkdir()
            self.assertEqual(rules.sync_rules(check=True, **kwargs), 1)
            self.assertFalse(omp_rules.exists())
            self.assertEqual(rules.sync_rules(guard_worktree=False, **kwargs), 0)
            _, expected_block = rules.compose_rules(**kwargs)
            self.assertEqual(omp_rules.read_text(encoding="utf-8"), expected_block + "\n")
            self.assertEqual(rules.sync_rules(check=True, **kwargs), 0)

    def test_rules_replaces_legacy_t3_flow_markers_and_preserves_outside_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            claude_md = home / ".claude" / "CLAUDE.md"
            claude_md.parent.mkdir(parents=True, exist_ok=True)
            claude_md.write_text(
                "# Personal Header\n\n"
                "<!-- T3_FLOW:BEGIN old -->\nOLD BODY\n<!-- T3_FLOW:END -->\n\n"
                "# Personal Footer\n",
                encoding="utf-8",
            )

            rc = rules.sync_rules(profile="linux-server", repo_root=REPO_ROOT, home=home, guard_worktree=False)
            self.assertEqual(rc, 0)

            updated = claude_md.read_text(encoding="utf-8")
            self.assertIn("# Personal Header", updated)
            self.assertIn("# Personal Footer", updated)
            self.assertNotIn("OLD BODY", updated)
            self.assertNotIn("T3_FLOW:BEGIN", updated)
            self.assertIn("<!-- CENTAUR:BEGIN", updated)
            self.assertIn("<!-- CENTAUR:END -->", updated)
            self.assertIn("Linux Compute Server + OMP", updated)

            self.assertEqual(rules.sync_rules(check=True, profile="linux-server", repo_root=REPO_ROOT, home=home), 0)

    def test_rules_migrates_legacy_centaur_t3_block_and_profile_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            claude_md = home / ".claude" / "CLAUDE.md"
            claude_md.parent.mkdir(parents=True, exist_ok=True)
            claude_md.write_text(
                "# Mine\n\n<!-- CENTAUR_T3:BEGIN old -->\nOLD BODY\n<!-- CENTAUR_T3:END -->\n",
                encoding="utf-8",
            )
            self.assertEqual(rules.sync_rules(profile="linux-server", repo_root=REPO_ROOT, home=home, guard_worktree=False), 0)
            updated = claude_md.read_text(encoding="utf-8")
            self.assertIn("# Mine", updated)
            self.assertNotIn("OLD BODY", updated)
            self.assertNotIn("CENTAUR_T3", updated)
            self.assertEqual(updated.count("<!-- CENTAUR:BEGIN"), 1)

            (home / ".centaur_t3_profile").write_text("legacy-box\n", encoding="utf-8")
            with patch.dict(os.environ, {"CENTAUR_PROFILE": ""}):
                self.assertEqual(paths.detect_profile(home=home), "legacy-box")
                (home / ".centaur_profile").write_text("new-box\n", encoding="utf-8")
                self.assertEqual(paths.detect_profile(home=home), "new-box")


class SkillsTests(unittest.TestCase):
    def test_windows_reparse_point_fallback_detects_and_unlinks_junctions(self):
        junction = Path("skill-junction")
        with (
            patch.object(fsutil.os, "name", "nt"),
            patch.object(fsutil.os.path, "islink", return_value=False),
            patch.object(fsutil.os.path, "isjunction", None, create=True),
            patch.object(fsutil.os, "lstat") as lstat,
            patch.object(fsutil.os, "rmdir") as rmdir,
        ):
            lstat.return_value.st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
            self.assertTrue(fsutil.is_link(junction))
            fsutil.unlink_non_recursive(junction)
            rmdir.assert_called_once_with(junction)

            lstat.return_value.st_file_attributes = stat.FILE_ATTRIBUTE_DIRECTORY
            self.assertFalse(fsutil.is_link(junction))
            with self.assertRaises(RuntimeError):
                fsutil.unlink_non_recursive(junction)
            rmdir.assert_called_once()

    def test_a_skill_that_left_the_manifest_is_unlinked_and_nothing_else_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, home = Path(tmp) / "repo", Path(tmp) / "home"
            for name in ("kept", "dropped"):
                (repo / "skills" / name).mkdir(parents=True)
                (repo / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
            (repo / "core").mkdir()
            manifest = {"schemaVersion": 4, "targets": ["~/.claude/skills"], "ompTarget": "",
                        "skills": [{"name": "kept", "type": "local", "localPath": "skills/kept"}]}
            (repo / "core" / "skills.json").write_text(json.dumps(manifest), encoding="utf-8")
            root, other = home / ".claude" / "skills", Path(tmp) / "elsewhere" / "theirs"
            other.mkdir(parents=True)
            (root / "own-folder").mkdir(parents=True)
            fsutil.create_dir_link(root / "dropped", repo / "skills" / "dropped")
            fsutil.create_dir_link(root / "theirs", other)
            sync = {"repo_root": repo, "home": home, "guard_worktree": False}
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(skills.sync_skills(check=True, **sync), 1)
            self.assertIn("RETIRED", out.getvalue())
            self.assertTrue(fsutil.is_link(root / "dropped"), "a check changes nothing")

            # its folder is usually gone by then, which leaves a dangling link
            (repo / "skills" / "dropped" / "SKILL.md").unlink()
            (repo / "skills" / "dropped").rmdir()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(skills.sync_skills(**sync), 0)
                self.assertEqual(skills.sync_skills(check=True, **sync), 0)
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["kept", "own-folder", "theirs"])
            self.assertTrue(other.is_dir())

    def test_skills_sync_check_non_recursive_unlink_and_omp_wiring(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_repo = tmp_path / "repo"
            fake_home = tmp_path / "home"
            (fake_repo / "core").mkdir(parents=True)
            (fake_repo / "skills" / "demo-skill").mkdir(parents=True)
            (fake_repo / "skills" / "demo-skill" / "SKILL.md").write_text(
                "---\nname: demo-skill\n---\n# Demo\n", encoding="utf-8"
            )
            (fake_repo / "skills" / "old-target").mkdir(parents=True)
            sentinel = fake_repo / "skills" / "old-target" / "keep.txt"
            sentinel.write_text("do not delete", encoding="utf-8")

            manifest = {
                "schemaVersion": 4,
                "reposRoot": "../_toolchains/skills/_repos",
                "targets": ["~/.gemini/config/skills"],
                "ompTarget": "~/.omp/agent/skills",
                "skills": [
                    {"name": "demo-skill", "type": "local", "localPath": "skills/demo-skill"},
                ],
            }
            (fake_repo / "core" / "skills.json").write_text(json.dumps(manifest), encoding="utf-8")

            # Create ~/.omp so OMP target is active
            (fake_home / ".omp").mkdir(parents=True)

            # Pre-create a stale link pointing to old-target to verify non-recursive unlink
            gem_skills = fake_home / ".gemini" / "config" / "skills"
            gem_skills.mkdir(parents=True)
            stale_link = gem_skills / "demo-skill"
            fsutil.create_dir_link(stale_link, (fake_repo / "skills" / "old-target").resolve())

            # Check should detect drift
            self.assertEqual(
                skills.sync_skills(check=True, repo_root=fake_repo, home=fake_home, guard_worktree=False),
                1,
            )

            # Sync should relink without deleting old-target contents and wire OMP
            self.assertEqual(
                skills.sync_skills(check=False, repo_root=fake_repo, home=fake_home, guard_worktree=False),
                0,
            )
            self.assertTrue(sentinel.is_file(), "non-recursive unlink must preserve old target contents")
            self.assertTrue((fake_home / ".omp" / "agent" / "skills" / "demo-skill").exists())
            self.assertEqual(
                skills.sync_skills(check=True, repo_root=fake_repo, home=fake_home, guard_worktree=False),
                0,
            )


class BootstrapTests(unittest.TestCase):
    def test_cli_check_prints_success_to_cp1252_stdout(self):
        script = """
import sys
from unittest.mock import patch
from open_centaur import bootstrap, cli

assert sys.stdout.encoding == 'cp1252'
assert sys.flags.utf8_mode == 0
with (
    patch.object(bootstrap.shutil, 'which', return_value='available'),
    patch.object(bootstrap.rules, 'sync_rules', return_value=0),
    patch.object(bootstrap.skills, 'sync_skills', return_value=0),
    patch.object(bootstrap, 'ollama_available', return_value=False),
):
    raise SystemExit(cli.main(['check', '--profile', 'core']))
"""
        env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
        result = subprocess.run(
            [sys.executable, "-"], input=script, capture_output=True, encoding="cp1252", env=env, cwd=REPO_ROOT,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn("Ollama (optional for sys1): unavailable", result.stdout)
        self.assertIn("All checks passed", result.stdout)

    def test_bootstrap_check_reports_missing_git_and_continues_the_audit(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as output:
            home = Path(tmp)
            with (
                patch.object(bootstrap.shutil, "which", return_value=None),
                patch.object(bootstrap, "ollama_available", return_value=False),
                patch.object(paths.subprocess, "run", side_effect=FileNotFoundError("git")) as run,
            ):
                rc = bootstrap.run_bootstrap(check=True, profile="core", repo_root=REPO_ROOT, home=home)
                run.assert_called_once()
            self.assertEqual(rc, 1)
            report = output.getvalue()
            self.assertIn("MISSING   git not found on PATH", report)
            self.assertIn("Bootstrap check found issues: git missing, uv missing, global rules drift, skills drift", report)
            self.assertNotIn("Traceback", report)

    def test_bootstrap_check_aggregates_failures_and_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch("open_centaur.bootstrap.rules.sync_rules", return_value=1), patch(
                "open_centaur.bootstrap.skills.sync_skills", return_value=1
            ), patch.object(bootstrap, "ollama_available", return_value=False):
                rc = bootstrap.run_bootstrap(
                    check=True,
                    profile="linux-server",
                    repo_root=REPO_ROOT,
                    home=home,
                )
                self.assertEqual(rc, 1)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        # These tests pin the policy itself, so never read this machine's live quota.
        live = patch.object(cli, "_live_quota", return_value=None)
        live.start()
        self.addCleanup(live.stop)

    def test_routes_registry_valid_and_in_sync_with_flow(self):
        data = routes.load_routes(REPO_ROOT)
        self.assertFalse(
            route_text.sync_flow_routes(REPO_ROOT, check=True),
            "core/FLOW.md routes table drifted from core/routes.toml; run `uv run centaur sync-rules`",
        )
        size = (REPO_ROOT / "core" / "FLOW.md").stat().st_size
        self.assertLessEqual(size, 10 * 1024, f"core/FLOW.md is {size} bytes; must stay <= 10 KB")
        self.assertEqual(tuple(data["slots"].keys()), ("neon", "helium", "astra", "opus", "sonnet"))
        self.assertIn("plan", data["tasks"])
        flow = (REPO_ROOT / "core" / "FLOW.md").read_text(encoding="utf-8")
        self.assertIn("**`astra`**=`codex/gpt-6.3-astra`", flow)
        self.assertIn("**`opus`**=`claude/claude-opus-5-6`", flow)
        self.assertIn("`astra` medium → `opus` medium → `helium` medium", flow)

    def test_decisive_counterfactual_capability_and_exhaustion_fallback(self):
        # Astra's counterfactual: replace astra with a model lacking 'medium', exhaust opus, replay 100 builds.
        data = routes.load_routes(REPO_ROOT)
        mutated = json.loads(json.dumps(data))
        mutated["slots"]["astra"]["model"] = "gpt-7-nomedium"
        mutated["slots"]["astra"]["efforts"] = ["low", "high"]
        mutated["slots"]["astra"]["default_effort"] = "high"
        # Only test-validate slots/chain compatibility via available_efforts override as well:
        for _ in range(100):
            res = routing.resolve_route(
                "build",
                unavailable=("opus",),
                available_efforts={"astra": ("low", "high")},
                routes=data,
            )
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["provider"], "agy")
            self.assertEqual(res["model"], "gemini-helium")
            self.assertEqual(res["effort"], "medium")
            self.assertEqual(res["access"], "write")
            self.assertTrue(res["worktree"])
            self.assertTrue(res["fallback_used"])

    def test_cross_family_judge_excludes_author_and_gates_codex_xhigh(self):
        # Codex diff -> judge_test picks Opus medium (write, worktree=True)
        jt = routing.resolve_route("judge_test", author_family="openai")
        self.assertEqual((jt["status"], jt["slot"], jt["provider"], jt["model"], jt["effort"], jt["access"], jt["worktree"]),
                         ("ok", "opus", "claude", "claude-opus-5-6", "medium", "write", True))
        # Claude diff -> judge_test skips Opus and picks Astra high (write, worktree=True)
        jt2 = routing.resolve_route("judge_test", author_family="anthropic")
        self.assertEqual((jt2["status"], jt2["slot"], jt2["provider"], jt2["model"], jt2["effort"], jt2["access"], jt2["worktree"]),
                         ("ok", "astra", "codex", "gpt-6.3-astra", "high", "write", True))
        # Codex xhigh hits confirm gate even when explicitly requested
        cf = routing.resolve_route("build", requested_effort="xhigh")
        self.assertEqual(cf["status"], "confirm")
        # All eligible slots unavailable -> BLOCKED (never silent fallback or retired ID)
        blk = routing.resolve_route("judge_static", author_family="openai", unavailable=("helium", "opus"))
        self.assertEqual(blk["status"], "blocked")
        # Provider/model names also work in --unavailable alongside slot shorthands
        blk_provider = routing.resolve_route("judge_static", author_family="openai", unavailable=("gemini-helium", "claude"))
        self.assertEqual(blk_provider["status"], "blocked")
        # Explicit isolated same-family fallback allowed only when requested
        iso = routing.resolve_route("judge_static", author_family="openai", unavailable=("helium", "opus"), allow_same_family_isolated=True)
        self.assertEqual(iso["status"], "ok")
        self.assertTrue(iso["same_family_isolated"])

    def test_a_judge_is_never_picked_without_knowing_the_author(self):
        for task in ("judge_static", "judge_test", "verdict"):
            for runtime in ("tern", "t3"):
                for author in (None, "", " ", "claude"):  # a provider's name is not a family: it would match nobody
                    res = routing.resolve_route(task, author_family=author, runtime=runtime)
                    self.assertEqual(res["status"], "blocked", (task, runtime, author))
                    self.assertNotIn("model", res)
                    self.assertIn("--author <family> (anthropic, gemini, openai)", res["reason"])
            for family in ("anthropic", "OpenAI", "gemini"):
                res = routing.resolve_route(task, author_family=family)
                self.assertEqual(res["status"], "ok")
                self.assertNotEqual(res["family"], family.lower())
        # Asking for the author's own family is an explicit choice, and other tasks have no author.
        self.assertEqual(routing.resolve_route("judge_static", allow_same_family_isolated=True)["status"], "ok")
        self.assertEqual(routing.resolve_route("build")["status"], "ok")
        # Not even low quota finds a way around it.
        low = {p: {"available": True, "session_used": 96.0, "week_used": 0.0, "problem": None} for p in ("claude", "codex", "agy")}
        self.assertEqual(routing.resolve_route("judge_test", quota=low)["status"], "blocked")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["route", "judge_static"]), 2)
        self.assertIn("BLOCKED (judge_static)", out.getvalue())

    def test_scan_leads_with_sonnet_and_leaves_claude_when_it_is_exhausted(self):
        scan = routing.resolve_route("scan")
        self.assertEqual((scan["slot"], scan["model"], scan["effort"], scan["access"]),
                         ("sonnet", "claude-sonnet-5-6", "low", "read"))
        t3 = routing.resolve_route("scan", runtime="t3")
        self.assertEqual(t3["target"], {"providerInstanceId": "claudeAgent", "model": "claude-sonnet-5-6",
                                        "options": {"effort": "low"}})
        # Sonnet shares Claude's quota, so a dry Claude must fall through to another provider.
        for out in ("claude", "claudeAgent"):
            self.assertEqual(routing.resolve_route("scan", runtime="t3", unavailable=(out,))["slot"], "astra")
        # Pinning a slot back to the retired release is refused in either runtime.
        for table in ("tern", "t3"):
            old = json.loads(json.dumps(routes.load_routes(REPO_ROOT)))
            slot = old["slots"]["opus"] if table == "tern" else old["slots"]["opus"]["t3"]
            slot["model"] = "claude-opus-5-5"
            with self.assertRaises(ValueError):
                routes.validate_routes(old)

    def test_cli_route_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["route", "plan", "--json"])
        self.assertEqual(rc, 0)
        doc = json.loads(buf.getvalue())
        self.assertEqual((doc["status"], doc["provider"], doc["model"], doc["effort"]),
                         ("ok", "agy", "gemini-4-neon", "high"))
        self.assertNotIn("runtime", doc)
        self.assertNotIn("target", doc)

    def test_t3_runtime_protocol_mapping_and_tern_unchanged(self):
        # Tern default stays untouched (access/worktree, no T3 target/isolation wrapper)
        tern_build = routing.resolve_route("build")
        self.assertEqual(
            (tern_build["provider"], tern_build["model"], tern_build["effort"], tern_build["access"], tern_build["worktree"]),
            ("codex", "gpt-6.3-astra", "medium", "write", True),
        )
        self.assertNotIn("target", tern_build)
        self.assertNotIn("isolation", tern_build)

        # T3 Code maps providerInstanceId, full model IDs, target.options, isolation, and role
        t3_build = routing.resolve_route("build", runtime="t3")
        self.assertEqual(t3_build["runtime"], "t3")
        self.assertEqual(t3_build["isolation"], "worktree")
        self.assertEqual(t3_build["role"], "implementation")
        self.assertEqual(
            t3_build["target"],
            {
                "providerInstanceId": "codex",
                "model": "gpt-6.3-astra",
                "options": {"reasoningEffort": "medium", "serviceTier": "default"},
            },
        )

        # Cross-family T3 judge_test maps claude/opus -> claudeAgent/claude-opus-5-6
        t3_judge = routing.resolve_route("judge_test", author_family="openai", runtime="t3")
        self.assertEqual(t3_judge["isolation"], "worktree")
        self.assertEqual(t3_judge["role"], "review")
        self.assertEqual(
            t3_judge["target"],
            {
                "providerInstanceId": "claudeAgent",
                "model": "claude-opus-5-6",
                "options": {"effort": "medium"},
            },
        )

        # T3 provider/model IDs work in --unavailable too
        t3_fallback = routing.resolve_route(
            "judge_test",
            author_family="openai",
            unavailable=("claudeAgent",),
            runtime="t3",
        )
        self.assertEqual(t3_fallback["target"]["providerInstanceId"], "antigravity")
        self.assertEqual(t3_fallback["target"]["model"], "gemini-helium")
        self.assertEqual(t3_fallback["target"]["options"], {"thought_level": "high"})
        self.assertTrue(t3_fallback["fallback_used"])

        # Parallel debate + synthesizer in T3 mode
        t3_debate = routing.resolve_route("debate", runtime="t3")
        self.assertEqual(t3_debate["runtime"], "t3")
        self.assertEqual(
            [d["target"]["providerInstanceId"] for d in t3_debate["delegates"]],
            ["codex", "claudeAgent"],
        )
        self.assertEqual(t3_debate["delegates"][1]["target"]["model"], "claude-opus-5-6")
        self.assertEqual(t3_debate["synthesizer"]["target"]["providerInstanceId"], "antigravity")
        self.assertEqual(t3_debate["synthesizer"]["target"]["options"], {"thought_level": "high"})

        # Confirm gate in T3 mode uses T3 model IDs
        t3_confirm = routing.resolve_route("build", requested_effort="xhigh", runtime="t3")
        self.assertEqual(t3_confirm["status"], "confirm")
        self.assertEqual(t3_confirm["runtime"], "t3")
        self.assertEqual(t3_confirm["provider"], "codex")

        # Validation rejects retired model in t3 table, partial t3 tables, empty service_tier_key, and unknown runtime
        bad = json.loads(json.dumps(routes.load_routes(REPO_ROOT)))
        bad["slots"]["helium"]["t3"]["model"] = "gemini-4-hydrogen"
        with self.assertRaises(ValueError):
            routes.validate_routes(bad)

        partial = json.loads(json.dumps(routes.load_routes(REPO_ROOT)))
        del partial["slots"]["helium"]["t3"]
        with self.assertRaises(ValueError):
            routes.validate_routes(partial)

        empty_tier = json.loads(json.dumps(routes.load_routes(REPO_ROOT)))
        empty_tier["slots"]["astra"]["t3"]["service_tier_key"] = ""
        with self.assertRaises(ValueError):
            routes.validate_routes(empty_tier)

        with self.assertRaises(ValueError):
            routing.resolve_route("plan", runtime="unknown")

        # Parallel confirm skips unavailable slots and preserves Tern key set
        tern_par_cf = routing.resolve_route("debate", requested_effort="xhigh")
        self.assertEqual(set(tern_par_cf.keys()), {"status", "task", "slot", "model", "effort", "reason"})
        t3_par_cf = routing.resolve_route("debate", requested_effort="xhigh", unavailable=("astra",), runtime="t3")
        self.assertEqual((t3_par_cf["status"], t3_par_cf["slot"], t3_par_cf["provider"], t3_par_cf["model"]),
                         ("confirm", "opus", "claudeAgent", "claude-opus-5-6"))

        # CLI --runtime t3 works for both JSON and text output
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["route", "judge_test", "--runtime", "t3", "--author", "openai", "--json"])
        self.assertEqual(rc, 0)
        doc = json.loads(buf.getvalue())
        self.assertEqual(doc["target"]["providerInstanceId"], "claudeAgent")
        self.assertEqual(doc["target"]["model"], "claude-opus-5-6")

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = cli.main(["route", "judge_test", "--runtime", "t3", "--author", "openai"])
        self.assertEqual(rc2, 0)
        self.assertIn("[t3]", buf2.getvalue())
        self.assertIn("claudeAgent/claude-opus-5-6", buf2.getvalue())
        self.assertIn("isolation=worktree", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
