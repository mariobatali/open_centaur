import json
import unittest
from unittest.mock import patch

from centaur_style import updates

LOG = """\
2026 INFO main tern: daemon started path=x
2026 INFO main tern: client protocol level differs id=5 version=87 daemon=89
2026 INFO main tern: daemon client attached id=5 kind=Remote every=true
"""
BUILD = {"products": [{"id": "other"}, {"id": "tern", "latest": {"id": "b1", "version": "1.0.10"}}]}


class Fakes:
    """Installed versions, the newest ones, and the programs running."""

    def __init__(self, have, latest=None, running=(), log="", broken=()):
        self.have, self.latest, self.log, self.broken = dict(have), latest or {}, log, broken
        self.programs, self.updated = running, []

    def run(self, argv, timeout=30):
        name = argv[0]
        if name not in self.have:
            raise FileNotFoundError(name)
        if argv[1] == "update":
            if name in self.broken:
                raise OSError(f"{name} failed: no space left")
            self.updated.append(name)
            self.have[name] = self.latest.get(name, self.have[name])
        return f"{name} {self.have[name]} (build)"

    def fetch(self, url):
        if url.startswith(updates.BUILDS):
            return BUILD
        return next({"version": self.latest[t.id]} for t in updates.TOOLS if t.package and t.package in url)

    def __enter__(self):
        names = {"run": self.run, "fetch": self.fetch, "t3": lambda: [], "running": lambda: set(self.programs), "_tail": lambda _: self.log}
        self.patches = [patch.object(updates, k, v) for k, v in names.items()]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *_):
        for p in self.patches:
            p.stop()


def by_id(apps):
    return {a.id: a for a in apps}


class UpdatesTest(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertTrue(updates.older("1.0.9", "1.0.10"))
        self.assertFalse(updates.older("1.0.10", "1.0.9"))
        self.assertFalse(updates.older("1.0", "1.0"))
        self.assertIsNone(updates.older("", "1.0"))

    def test_the_phone_is_the_last_remote_device(self):
        self.assertEqual(updates.phone_level(LOG), -2)
        same = LOG + "x client attached id=9 kind=Remote\nx client attached id=10 kind=Cli\n"
        self.assertEqual(updates.phone_level(same), 0)
        restarted = LOG + "x daemon started\nx client attached id=5 kind=Remote\n"
        self.assertEqual(updates.phone_level(restarted), 0)
        self.assertIsNone(updates.phone_level("x client attached id=1 kind=Window\n"))

    def test_the_phone_is_compared_with_the_installed_build_not_an_old_daemon(self):
        updated = "protocol level differs id=6 version=98 daemon=89\nx client attached id=6 kind=Window\nx client attached id=7 kind=Tray\n"
        phone = "protocol level differs id=8 version={} daemon=89\nx client attached id=8 kind=Remote\n"
        self.assertEqual(updates.phone_level(updated + phone.format(98)), 0)
        self.assertEqual(updates.phone_level(updated + phone.format(97)), -1)
        self.assertEqual(updates.phone_level(updated + "x client attached id=9 kind=Remote\n"), -9)

    def test_look(self):
        with Fakes({"tern": "1.0.9", "claude": "2.1.3", "codex": "0.180.0"}, {"claude": "2.1.10", "codex": "0.180.0"}, log=LOG):
            apps = by_id(updates.look())
        self.assertEqual(set(apps), {"tern", "phone", "claude", "codex"})  # agy and omp aren't installed
        self.assertTrue(apps["tern"].behind and apps["phone"].behind and apps["claude"].behind)
        self.assertEqual(apps["phone"].link, "https://build.stencil.so/d/tern/b1/Tern-1.0.10-android-arm64.apk")
        self.assertFalse(apps["codex"].behind)

    def test_a_phone_as_new_as_a_current_computer_is_current(self):
        with Fakes({"tern": "1.0.10"}, log="x client attached id=1 kind=Remote"):
            self.assertIs(by_id(updates.look())["phone"].behind, False)
        with Fakes({"tern": "1.0.10"}):
            self.assertNotIn("phone", by_id(updates.look()))

    def test_one_app_that_cannot_be_checked_does_not_hide_the_rest(self):
        with Fakes({"claude": "2.1.3", "codex": "0.1.0"}, {"claude": "2.1.3"}) as fake:
            real = fake.fetch
            with patch.object(updates, "fetch", lambda url: (_ for _ in ()).throw(OSError("offline")) if "codex" in url else real(url)):
                apps = by_id(updates.look())
        self.assertIn("offline", apps["codex"].note)
        self.assertIs(apps["claude"].behind, False)

    def test_apply_skips_what_is_current_or_in_use(self):
        have, latest = {"claude": "1.0", "codex": "1.0", "agy": "1.0"}, {"claude": "1.1", "codex": "1.1"}
        with Fakes(have, latest, running={"claude", "codex"}) as fake:
            lines = updates.apply([])
        self.assertEqual(fake.updated, ["claude", "agy"])  # claude can be updated while it runs
        self.assertEqual(lines, ["Claude Code: 1.0 to 1.1", "Codex: in use, so left at 1.0", "Antigravity: no change, still 1.0"])
        with Fakes({"codex": "1.1"}, latest) as fake:
            self.assertEqual(updates.apply([]), ["nothing to update"])
            self.assertEqual(fake.updated, [])

    def test_apply_names_and_failures(self):
        with Fakes({"claude": "1.0", "codex": "1.0"}, {"claude": "1.1", "codex": "1.1"}, broken=("codex",)) as fake:
            self.assertEqual(updates.apply(["codex"]), ["Codex: not updated (codex failed: no space left)"])
            self.assertEqual(fake.updated, [])
            with self.assertRaises(ValueError):
                updates.apply(["tern"])

    def test_run_reports_the_last_line_of_a_failure(self):
        self.assertIn("Python", updates.run(["python", "--version"]))
        with self.assertRaisesRegex(OSError, "boom"):
            updates.run(["python", "-c", "import sys; sys.exit('first\\nboom')"])
        with self.assertRaises(TimeoutError):
            updates.run(["python", "-c", "import time; time.sleep(20)"], timeout=0.5)

    def test_output(self):
        app = updates.App("phone", "Tern on your phone", latest="1.1", behind=True, link="https://x/y.apk")
        self.assertIn("open https://x/y.apk", updates.as_text([app]))
        self.assertEqual(json.loads(updates.as_json([app]))[0]["link"], "https://x/y.apk")


if __name__ == "__main__":
    unittest.main()
