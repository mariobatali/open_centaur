"""`centaur` command-line entry point (`uv run centaur ...`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from centaur_style import __version__, bootstrap, machine, paths, playtest, quota, route_text, routes, routing, rules, skills, sys1, wiki


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="centaur",
        description="One rulebook and skill set for Gemini, Codex, and Claude agents (Tern, T3 Code, OMP)",
    )
    ap.add_argument("--version", action="version", version=f"centaur_style {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    profile = argparse.ArgumentParser(add_help=False)
    profile.add_argument("--profile", help="Machine profile override (e.g. example-windows, linux-server, core)")
    check = argparse.ArgumentParser(add_help=False)
    check.add_argument("--check", action="store_true", help="Read-only audit (exit 1 on drift)")

    sub.add_parser("bootstrap", parents=[profile, check], help="Install or audit the complete setup")
    sub.add_parser("check", parents=[profile], help="Alias for `centaur bootstrap --check`")
    sub.add_parser("sync-rules", parents=[profile, check], help="Compose and install global rules into provider files")

    p_skills = sub.add_parser("sync-skills", help="Install, update, or verify global skills")
    mode = p_skills.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Read-only audit (exit 1 on drift)")
    mode.add_argument("--update", action="store_true", help="Fast-forward pull upstream git skills")

    p_wiki = sub.add_parser("wiki", help="Read or validate a private Markdown wiki")
    actions = p_wiki.add_subparsers(dest="action", required=True)
    lint = actions.add_parser("lint", help="Check page structure, dates, index and links")
    brief = actions.add_parser("brief", help="List relevant pages or find cited notes")
    for action in (lint, brief):
        source = action.add_mutually_exclusive_group()
        source.add_argument("--root", type=Path, help="Wiki folder instead of profile wiki.path")
        source.add_argument("--profile", help="Machine profile override")
    brief.add_argument("--project", help="Include this project's notes alongside shared notes")
    brief.add_argument("--limit", type=int, choices=range(1, 11), default=5)
    brief.add_argument("query", nargs="?", default="", help="Quoted keywords")

    p_play = sub.add_parser("playtest", help="Keep and check the list of the owner's playtest notes")
    steps = p_play.add_subparsers(dest="action", required=True)
    p_new = steps.add_parser("new", help="Start a list from the notes, word for word")
    p_new.add_argument("--title", default="Playtest notes")
    p_new.add_argument("--notes", default="-", help="UTF-8 text file with the notes (default: standard input)")
    p_new.add_argument("--test", default="", help="Command that has to pass at the end of the round, or 'none: <why>'. `check` runs it, so join steps with &&")
    p_new.add_argument("--keep-out", nargs="*", default=[], metavar="GLOB", help="Files the round must not touch")
    p_check = steps.add_parser("check", help="Test what the list claims and run its Test command (exit 1: a claim doesn't hold, 2: tests skipped)")
    p_check.add_argument("--no-test", action="store_true", help="Skip the test command mid-round; the result is not final")
    for step in (p_new, p_check):
        step.add_argument("file", type=Path, help="The list, a Markdown file")
        step.add_argument("--repo", type=Path, help="Repo the notes are about (default: the current one)")

    p_route = sub.add_parser("route", help="Resolve deterministic delegate args for a task from core/routes.toml")
    p_route.add_argument("task", help="Task key (quick, scan, plan, build, complex, debate, eyecheck, judge_static, judge_test, verdict)")
    p_route.add_argument("--runtime", choices=routes.SUPPORTED_RUNTIMES, default="tern", help="Target orchestration protocol (default: tern; use t3 for T3 Code delegate_task)")
    p_route.add_argument("--author", help="Author family to exclude for cross-family judge (gemini, openai, anthropic)")
    p_route.add_argument("--unavailable", default="", help="Comma-separated unavailable slots/providers/families/models (e.g. opus,astra,codex,claudeAgent)")
    p_route.add_argument("--effort", help="Explicit effort override (checked against slot capabilities and confirm gates)")
    p_route.add_argument("--dense", action="store_true", help="Use dense effort tier when task defines one (e.g. eyecheck)")
    p_route.add_argument("--allow-same-family", action="store_true", help="Allow fresh isolated same-family fallback if all other families are dry")
    p_route.add_argument("--slices", type=int, default=1, help="Parallel delegates to place, each on a different provider")
    p_route.add_argument("--no-quota", action="store_true", help="Skip the live quota check named in the profile's machine.json")
    p_route.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    # Listed for --help only; arguments pass straight through to sys1.main.
    sub.add_parser("sys1", help="Run local multimodal System-1 decision engine", add_help=False)
    return ap


def _live_quota() -> dict | None:
    """Quota for routing. Any problem here only costs the check, never the route."""
    try:
        facts = machine.load_machine(paths.get_profile_dir(paths.detect_profile()))
        command = (facts or {}).get("quota_command")
        reading = quota.read_quota(command, paths.get_workspace_root())
    except (OSError, ValueError) as exc:
        print(f"centaur: quota check skipped: {exc}", file=sys.stderr)
        return None
    if command and reading is None:
        print("centaur: quota unknown (the probe failed); fall back down the chain on quota errors", file=sys.stderr)
    return reading


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        return _dispatch(list(sys.argv[1:] if argv is None else argv))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"centaur: {exc}", file=sys.stderr)
        return 1


def _dispatch(argv: list[str]) -> int:
    if argv and argv[0] == "sys1":
        try:
            sys1.main(argv[1:])
            return 0
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 1

    ap = build_parser()
    args = ap.parse_args(argv)

    if args.command == "route":
        unavail = [u.strip() for u in args.unavailable.split(",") if u.strip()]
        res = routing.resolve_route(
            args.task,
            author_family=args.author,
            unavailable=unavail,
            requested_effort=args.effort,
            dense=args.dense,
            allow_same_family_isolated=args.allow_same_family,
            runtime=args.runtime,
            slices=args.slices,
            quota=None if args.no_quota else _live_quota(),
        )
        print(route_text.format_cli_route(res, as_json=args.json))
        return 0 if res["status"] in {"ok", "direct"} else 2
    if args.command == "wiki":
        root = args.root or wiki.configured_root(paths.get_profile_dir(paths.detect_profile(args.profile)))
        if root is None:
            ap.error("configure wiki.path in your profile or pass --root DIR")
        if args.action == "lint":
            return wiki.lint(root)
        print(wiki.brief(root, args.project, args.query, args.limit))
        return 0
    if args.command == "playtest":
        repo = playtest.repo_root(args.repo or Path.cwd())
        if args.action == "check":
            return playtest.check(args.file, repo, run_test=not args.no_test)
        raw = sys.stdin.buffer.read() if args.notes == "-" else Path(args.notes).read_bytes()
        playtest.new(args.file, repo, raw.decode("utf-8-sig"), title=args.title, test=args.test, keep_out=args.keep_out)
        print(f"started {args.file}: fill in one row per note, then run `centaur playtest check {args.file}`")
        return 0
    if args.command in {"bootstrap", "check"}:
        return bootstrap.run_bootstrap(check=args.command == "check" or args.check, profile=args.profile)
    if args.command == "sync-rules":
        return rules.sync_rules(check=args.check, profile=args.profile)
    return skills.sync_skills(check=args.check, update=args.update)


if __name__ == "__main__":
    raise SystemExit(main())
