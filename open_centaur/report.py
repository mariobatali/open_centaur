"""One reporting policy for every sync step: audits record drift, installs fail fast."""

from __future__ import annotations


def status(tag: str, message: str) -> None:
    """Print one aligned status line, e.g. `current   ~/.claude/CLAUDE.md`."""
    print(f"{tag:<9} {message}")


class Audit:
    """Collects drift in check mode and raises on the same problem in install mode.

    Every sync step shares this rule, so callers write each failure once:
        audit.problem("MISSING", f"repo {name}", FileNotFoundError)
    """

    def __init__(self, check: bool):
        self.check = check
        self.drifted = False

    def problem(self, tag: str, message: str, error: type[Exception] = ValueError) -> None:
        """Record drift (check) or raise `error` (install)."""
        if not self.check:
            raise error(message)
        status(tag, message)
        self.drifted = True

    def exit_code(self) -> int:
        return int(self.check and self.drifted)
