"""Quota-aware routing, machine.json, per-tool overlays and generated files."""

import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from open_centaur import cli, machine, quota, route_text, routes, routing, rules

REPO_ROOT = Path(__file__).resolve().parent.parent


def reading(session=0.0, week=0.0, available=True, problem=None):
    return {"available": available, "session_used": session, "week_used": week, "problem": problem}


def fleet(**changes):
    return {**{p: reading() for p in ("claude", "codex", "agy")}, **changes}


class QuotaRoutingTests(unittest.TestCase):
    def test_a_dry_provider_is_skipped_and_named(self):
        res = routing.resolve_route("scan", quota=fleet(claude=reading(available=False, problem="weekly limit")))
        self.assertEqual((res["status"], res["slot"], res["fallback_used"]), ("ok", "astra", True))
        self.assertEqual(res["skipped"], {"claude": "weekly limit"})

    def test_long_jobs_need_more_headroom_than_short_ones(self):
        limit = routes.load_routes(REPO_ROOT)["tasks"]["build"]["session_max"]
        # Just past the build limit: enough left for a scan, not for a build that may run half an hour.
        low = fleet(codex=reading(session=limit + 1), claude=reading(session=limit + 1))
        self.assertEqual(routing.resolve_route("scan", quota=low)["slot"], "sonnet")
        self.assertEqual(routing.resolve_route("build", quota=low)["slot"], "helium")
        # The boundary itself.
        self.assertEqual(routing.resolve_route("build", quota=fleet(codex=reading(session=limit - 0.1)))["slot"], "astra")
        self.assertEqual(routing.resolve_route("build", quota=fleet(codex=reading(session=limit)))["slot"], "opus")

    def test_a_spent_week_blocks_even_with_a_fresh_session(self):
        self.assertEqual(routing.resolve_route("build", quota=fleet(codex=reading(week=98)))["slot"], "opus")

    def test_when_everyone_is_low_the_best_option_runs_with_a_warning(self):
        limit = routes.load_routes(REPO_ROOT)["tasks"]["build"]["session_max"]
        res = routing.resolve_route("build", quota={p: reading(session=limit) for p in ("claude", "codex", "agy")})
        self.assertEqual((res["status"], res["slot"], res["low_headroom"]), ("ok", "astra", True))
        self.assertIn("low headroom", route_text.format_cli_route(res))
        dry = {p: reading(session=99) for p in ("claude", "codex", "agy")}
        self.assertEqual(routing.resolve_route("build", quota=dry)["status"], "blocked")

    def test_unknown_usage_does_not_block(self):
        res = routing.resolve_route("build", quota=fleet(codex=reading(session=None, week=None)))
        self.assertEqual(res["slot"], "astra")

    def test_no_quota_leaves_the_old_result_shape(self):
        self.assertNotIn("quota", routing.resolve_route("build"))
        self.assertNotIn("skipped", routing.resolve_route("build"))

    def test_slices_never_share_a_provider(self):
        res = routing.resolve_route("build", slices=5, runtime="t3")
        providers = [s["target"]["providerInstanceId"] for s in res["slices"]]
        self.assertEqual(providers, ["codex", "claudeAgent", "antigravity"])
        self.assertEqual(res["unplaced"], 2)
        self.assertIn("2 more: run after", route_text.format_cli_route(res))
        fewer = routing.resolve_route("build", slices=3, quota=fleet(codex=reading(available=False, problem="out")))
        self.assertEqual([s["provider"] for s in fewer["slices"]], ["claude", "agy"])
        self.assertEqual(fewer["unplaced"], 1)
        with self.assertRaises(ValueError):
            routing.resolve_route("build", slices=0)

    def test_judge_still_avoids_the_author_family(self):
        res = routing.resolve_route("judge_test", author_family="anthropic", quota=fleet(codex=reading(available=False, problem="out")))
        self.assertEqual(res["slot"], "helium")

    def test_t3_routes_say_whether_access_is_read_or_write(self):
        self.assertEqual(routing.resolve_route("judge_static", author_family="openai", runtime="t3")["access"], "read")
        self.assertEqual(routing.resolve_route("build", runtime="t3")["access"], "write")

    def test_limits_must_be_percentages(self):
        for where in ("quota", "build"):
            data = json.loads(json.dumps(routes.load_routes(REPO_ROOT)))
            (data["quota"] if where == "quota" else data["tasks"]["build"])["session_max"] = 0
            with self.assertRaises(ValueError):
                routes.validate_routes(data)


class QuotaProbeTests(unittest.TestCase):
    def probe(self, code):
        return [sys.executable, "-c", code]

    def test_probe_is_read_cached_and_refreshed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(quota.tempfile, "gettempdir", return_value=tmp):
            log = Path(tmp) / "calls"
            cmd = self.probe(
                f"import json,pathlib; p=pathlib.Path({str(log)!r}); p.write_text((p.read_text() if p.exists() else '')+'x');"
                "print(json.dumps({'claude': {'available': True, 'session_used': 40, 'week_used': None}}))"
            )
            first = quota.read_quota(cmd, Path(tmp), now=1000)
            self.assertEqual(first, {"claude": {"available": True, "problem": None, "session_used": 40.0, "week_used": None}})
            quota.read_quota(cmd, Path(tmp), now=1000 + quota.CACHE_SECONDS - 1)
            self.assertEqual(log.read_text(), "x")
            quota.read_quota(cmd, Path(tmp), now=1000 + quota.CACHE_SECONDS)
            self.assertEqual(log.read_text(), "xx")

    def answers(self, tmp, *readings):
        """A probe that gives these readings in turn, then repeats the last one. Also its call log."""
        log, script = Path(tmp) / "calls", Path(tmp) / "probe.py"
        script.write_text(
            "import json, pathlib\n"
            f"log = pathlib.Path({str(log)!r})\n"
            "n = len(log.read_text()) if log.exists() else 0\n"
            "log.write_text('x' * (n + 1))\n"
            f"rows = {list(readings)!r}\n"
            "print(json.dumps(rows[min(n, len(rows) - 1)]))\n",
            encoding="utf-8",
        )
        return [sys.executable, str(script)], log

    def test_what_a_sandboxed_shell_sees_is_not_kept_for_the_next_caller(self):
        well = {p: {**reading(10, 10), "reason": "ok"} for p in ("claude", "codex", "agy")}
        for why in ("no_login", "probe_failed"):
            blind = {**reading(None, None, False, why), "reason": why}
            # All three unseen, or only one of them beside a good and a spent one.
            spent = {**reading(100, 5, False, "quota exhausted"), "reason": "exhausted"}
            for first in ({p: blind for p in well}, {**well, "agy": blind}, {**well, "codex": spent, "agy": blind}):
                with self.subTest(why=why, first=first), tempfile.TemporaryDirectory() as tmp, \
                        patch.object(quota.tempfile, "gettempdir", return_value=tmp):
                    cmd, log = self.answers(tmp, first, well)
                    got = quota.read_quota(cmd, Path(tmp), now=1000)
                    self.assertEqual(got["agy"]["reason"], why)
                    self.assertFalse(got["agy"]["available"])
                    again = quota.read_quota(cmd, Path(tmp), now=1001)
                    self.assertTrue(all(r["available"] for r in again.values()))
                    self.assertEqual(routing.resolve_route("build", quota=again)["slot"], "astra")
                    quota.read_quota(cmd, Path(tmp), now=1002)
                    self.assertEqual(log.read_text(), "xx", "the good reading is kept")

    def test_three_spent_providers_stay_blocked_and_are_kept(self):
        spent = {p: {**reading(100, 20, False, "quota exhausted: 5h 100% used"), "reason": "exhausted"} for p in ("claude", "codex", "agy")}
        with tempfile.TemporaryDirectory() as tmp, patch.object(quota.tempfile, "gettempdir", return_value=tmp):
            cmd, log = self.answers(tmp, spent)
            for now in (1000, 1001):
                got = quota.read_quota(cmd, Path(tmp), now=now)
                self.assertIsNotNone(got)
                self.assertEqual(routing.resolve_route("build", quota=got)["status"], "blocked")
            self.assertEqual(log.read_text(), "x")

    def test_a_probe_without_reasons_is_kept_when_it_reached_an_account(self):
        out = reading(None, None, False, "no login")
        for first, calls in (
            ({"claude": out, "codex": out}, "xx"),
            ({"claude": out, "codex": reading(100, 5, False, "limit")}, "x"),
            ({"claude": out, "codex": reading(None, None)}, "x"),
        ):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(quota.tempfile, "gettempdir", return_value=tmp):
                cmd, log = self.answers(tmp, first)
                for now in (1000, 1001):
                    self.assertNotIn("reason", quota.read_quota(cmd, Path(tmp), now=now)["claude"])
                self.assertEqual(log.read_text(), calls)

    def test_a_broken_probe_means_unknown_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(quota.tempfile, "gettempdir", return_value=tmp):
            for code in ("raise SystemExit(3)", "print('not json')", "print('[]')"):
                self.assertIsNone(quota.read_quota(self.probe(code), Path(tmp)))
            self.assertIsNone(quota.read_quota(["no-such-probe-anywhere"], Path(tmp)))
            self.assertIsNone(quota.read_quota(None, Path(tmp)))

    def test_impossible_numbers_are_unknown_not_exhausted(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(quota.tempfile, "gettempdir", return_value=tmp):
            for number in ("1" + "0" * 400, "1e999", "-1", "110", "true", '"50"', "null"):
                row = '{"available": true, "session_used": %s, "week_used": 5}' % number
                got = quota.read_quota(self.probe(f"print('{{\"claude\": {row}}}')"), Path(tmp))
                self.assertEqual((got["claude"]["session_used"], got["claude"]["week_used"]), (None, 5.0), number)
                self.assertEqual(routing.resolve_route("scan", quota=got)["slot"], "sonnet")

    def test_the_timeout_covers_children_the_probe_started(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(quota.tempfile, "gettempdir", return_value=tmp), \
                patch.object(quota, "TIMEOUT_SECONDS", 1):
            child = "import time; time.sleep(20)"
            started = time.monotonic()
            hang = self.probe(f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])")
            self.assertIsNone(quota.read_quota(hang, Path(tmp)))
            # A probe that answers and exits is not held up by a child it left behind.
            leave = self.probe(f"import subprocess,sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)']); print('{{\"claude\": {{}}}}')")
            self.assertIn("claude", quota.read_quota(leave, REPO_ROOT))
            self.assertLess(time.monotonic() - started, 5)

    def test_cli_routes_without_quota_when_the_probe_fails(self):
        facts = {"quota_command": ["no-such-probe-anywhere"]}
        out, err = io.StringIO(), io.StringIO()
        with patch.object(cli.machine, "load_machine", return_value=facts), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["route", "build"]), 0)
        self.assertIn("OK (build)", out.getvalue())
        self.assertIn("quota unknown", err.getvalue())


class MachineTests(unittest.TestCase):
    def workspace(self, tmp, facts=None):
        """A fake workspace: <tmp>/open_centaur checkout, <tmp>/notes.md, and a `demo` profile."""
        repo = Path(tmp) / "open_centaur"
        profile = repo / "profiles.local" / "demo"
        profile.mkdir(parents=True)
        (repo / "core").mkdir()
        for name in ("FLOW.md", "routes.toml"):
            (repo / "core" / name).write_text((REPO_ROOT / "core" / name).read_text(encoding="utf-8"), encoding="utf-8")
        (profile / "overlay.md").write_text("Shared overlay.\n", encoding="utf-8")
        (profile / "overlay.omp.md").write_text("Only for OMP.\n", encoding="utf-8")
        (Path(tmp) / "notes.md").write_text(
            "before\n<!-- GENERATED:BEGIN repos -->\nstale\n<!-- GENERATED:END -->\nafter\n", encoding="utf-8")
        facts = facts if facts is not None else {
            "repos": [{"name": "game", "path": "games/game", "branch": "main", "push": "ask", "remote": "me/game"}],
            "generated": {"notes.md": "repos"},
        }
        (profile / "machine.json").write_text(json.dumps(facts), encoding="utf-8")
        home = Path(tmp) / "home"
        (home / ".omp").mkdir(parents=True)
        return repo, home

    def sync(self, repo, home, check=False):
        with contextlib.redirect_stdout(io.StringIO()):
            return rules.sync_rules(check=check, profile="demo", repo_root=repo, home=home, guard_worktree=False)

    def test_sync_fills_generated_blocks_and_only_omp_gets_its_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, home = self.workspace(tmp)
            self.assertEqual(self.sync(repo, home, check=True), 1)
            self.assertEqual(self.sync(repo, home), 0)
            self.assertEqual(self.sync(repo, home, check=True), 0)
            notes = (Path(tmp) / "notes.md").read_text(encoding="utf-8")
            self.assertTrue(notes.startswith("before\n") and notes.endswith("\nafter\n"))
            self.assertIn("| `game` | `games/game` | `main` | `me/game` (**PUBLIC**, ask before pushing) |", notes)
            self.assertNotIn("stale", notes)
            omp = (home / ".omp" / "agent" / "AGENTS.md").read_text(encoding="utf-8")
            claude = (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertIn("Only for OMP.", omp)
            self.assertNotIn("Only for OMP.", claude)
            self.assertIn("Shared overlay.", claude)
            shared = json.loads((home / ".omp" / "agent" / "centaur-panel.json").read_text(encoding="utf-8"))
            self.assertEqual(shared, routes.panel(routes.load_routes(REPO_ROOT)))

    def test_a_model_change_reaches_every_generated_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            facts = {"generated": {"notes.md": "tern-rows"}}
            repo, home = self.workspace(tmp, facts)
            notes = Path(tmp) / "notes.md"
            notes.write_text("<!-- GENERATED:BEGIN tern-rows -->\n<!-- GENERATED:END -->\n", encoding="utf-8")
            routes = repo / "core" / "routes.toml"
            routes.write_text(routes.read_text(encoding="utf-8").replace("claude-opus-5-6", "claude-opus-9"), encoding="utf-8")
            self.sync(repo, home)
            for path in (notes, repo / "core" / "FLOW.md", home / ".claude" / "CLAUDE.md", home / ".omp" / "agent" / "centaur-panel.json"):
                text = path.read_text(encoding="utf-8")
                self.assertIn("claude-opus-9", text, path)
                self.assertNotIn("claude-opus-5-6", text, path)

    def test_bad_facts_stop_before_any_write(self):
        bad = [
            {"repos": [{"name": "a", "path": "a", "branch": "main", "push": "sometimes"}]},
            {"repos": [{"name": "a", "path": "a", "push": "auto"}]},
            {"repos": [{"name": "a", "path": p, "branch": "main", "push": "auto"} for p in "ab"]},
            {"quota_command": "probe --json"},
            {"generated": {"notes.md": "nonsense"}},
            {"generated": {"missing.md": "repos"}},
            {"generated": {"notes.md": "tern-rows"}},  # the file has a repos block, not this one
        ]
        for facts in bad:
            with self.subTest(facts=facts), tempfile.TemporaryDirectory() as tmp:
                repo, home = self.workspace(tmp, facts)
                with self.assertRaises(ValueError):
                    self.sync(repo, home)
                self.assertFalse((home / ".claude" / "CLAUDE.md").exists())

    def test_profiles_without_machine_json_are_unchanged(self):
        self.assertIsNone(machine.load_machine(None))
        self.assertIsNone(machine.load_machine(REPO_ROOT / "profiles" / "example-windows"))


if __name__ == "__main__":
    unittest.main()
