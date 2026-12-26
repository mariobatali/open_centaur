"""Delegates' NOTES are read by two packages that can't import each other. They must agree."""

import importlib.util
import sys
import unittest
from pathlib import Path

from open_centaur import agents

TEAMNOTES = Path(__file__).resolve().parent.parent / "tern-orchestrator" / "src" / "tern_orchestrator" / "teamnotes.py"


@unittest.skipUnless(TEAMNOTES.is_file(), "tern-orchestrator is not in this checkout")
class NotesContractTests(unittest.TestCase):
    def test_both_packages_read_notes_with_the_same_patterns(self):
        spec = importlib.util.spec_from_file_location("_teamnotes_contract", TEAMNOTES)
        teamnotes = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = teamnotes  # dataclasses look their module up
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(teamnotes)
        for name in ("_HEADING", "_LINE", "_FILE_LINK", "_NONE"):
            with self.subTest(pattern=name):
                ours, theirs = getattr(agents, name), getattr(teamnotes, name)
                self.assertEqual((ours.pattern, ours.flags), (theirs.pattern, theirs.flags))


if __name__ == "__main__":
    unittest.main()
