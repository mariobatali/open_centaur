"""`centaur` command-line entry point (`uv run centaur ...`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

from centaur_style import __version__, agents, board, bootstrap, brief, chats, machine, paths, playtest, quota, route_text, routes, routing, rules, skills, sys1, updates, wiki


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

    p_status = sub.add_parser("status", help="Live board: open branches, who is on each, uncommitted files, the round's notes")
    p_status.add_argument("repo", nargs="?", help="Name in machine.json or a folder (default: the current repo, or all of them)")
    p_status.add_argument("--json", action="store_true", help="Emit machine-readable JSON (times in Unix seconds)")

    p_brief = sub.add_parser("brief", help="Catch up on a repo: its board, other agents' recent notes, the wiki's notes on a topic")
    p_brief.add_argument("topic", nargs="?", default="", help="Quoted keywords, or - to read a whole brief from standard input")
    p_brief.add_argument("--repo", help="Name in machine.json or a folder (default: the current repo)")
    p_brief.add_argument("--delegate", action="store_true", help="Only the lines to end a delegate's brief with, if any: recent notes on the repo and the wiki's on the task. Not for judges")
    p_brief.add_argument("--skip", action="append", default=[], metavar="APP", help="Leave out one app's agents and notes (Tern, T3 or OMP)")

    p_updates = sub.add_parser("updates", help="Which agent apps are behind, and the phone's download link")
    p_updates.add_argument("--apply", nargs="*", metavar="APP", help="Update claude, codex or agy (default: all that are behind and not in use)")
    p_updates.add_argument("--json", action="store_true")
    p_chats = sub.add_parser("chats", help="List the owner's chats in any app, to pick one up in another")
    p_chats.add_argument("repo", nargs="?", help="Only chats in this repo (a name in machine.json, or a folder)")
    p_chats.add_argument("--find", default="", metavar="WORDS", help="Only chats with these words in the title")
    p_chats.add_argument("--calling", nargs="+", metavar="TEXT", help="Only chats whose agent lately made a tool call that holds all of these")
    p_chats.add_argument("--days", type=float, default=chats.DAYS, help="How far back to look (default: %(default)s)")
    p_chats.add_argument("--json", action="store_true")
    p_chat = sub.add_parser("chat", help="What a new lead needs to carry on with a chat: files, summary, conversation, work done")
    p_chat.add_argument("which", help="An id from `centaur chats`, words from its title, or `last` (the latest other chat)")
    p_chat.add_argument("--find", default="", metavar="WORDS", help="Search the whole chat instead")
    p_chat.add_argument("--max", type=int, default=chats.BUDGET, metavar="CHARS", help="Longest handoff, at least 4000 (default: %(default)s)")
    sub.add_parser("clean", help="Copy standard input without keys and terminal codes")

    p_wiki = sub.add_parser("wiki", help="Read, check or add to a private Markdown wiki")
    actions = p_wiki.add_subparsers(dest="action", required=True)
    lint = actions.add_parser("lint", help="Check page structure, dates, index and links")
    find = actions.add_parser("brief", help="List relevant pages or find cited notes")
    add = actions.add_parser("add", help="Save one lesson with its source: checked, dated and committed")
    for action in (lint, find, add):
        source = action.add_mutually_exclusive_group()
        source.add_argument("--root", type=Path, help="Wiki folder instead of profile wiki.path")
        source.add_argument("--profile", help="Machine profile override")
    find.add_argument("--project", help="Include this project's notes alongside shared notes")
    find.add_argument("--limit", type=int, choices=range(1, 11), default=5)
    find.add_argument("query", nargs="?", default="", help="Quoted keywords")
    add.add_argument("text", help="What the next agent should know, in a sentence or two")
    add.add_argument("--source", required=True, help="Where it can be checked: a commit, file, test or log")
    add.add_argument("--project", help="Main repo name (default: the current repo)")
    add.add_argument("--page", help="Page to put it on; a new name starts a page (default: the project's closest page)")
    add.add_argument("--title", help="Heading for a new page")
    add.add_argument("--replace", type=int, metavar="LINE", help="Replace the note on this line of --page")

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


def _where(profile: str | None = None) -> tuple[dict[str, Any] | None, Path]:
    return machine.load_machine(paths.get_profile_dir(paths.detect_profile(profile))), paths.get_workspace_root()


def _find_agents(repos: list[board.Repo], facts: dict[str, Any] | None, root: Path, *, skip: Sequence[str] = (), at_root: bool = False) -> agents.Found:
    top = agents.same_folder(str(root))

    def inside(folder: str) -> bool:
        return any(r.tree_of(folder) for r in repos) or (at_root and agents.same_folder(folder) == top)

    return agents.find(inside, command=(facts or {}).get("agents_command"), cwd=root, skip=skip)


def _status(wanted: str | None, as_json: bool) -> None:
    facts, root = _where()
    repo = board.locate(wanted, facts, root, Path.cwd())
    names = [] if repo else list(board.listed(facts, root))
    with ThreadPoolExecutor(8) as pool:
        broken: list[str] = []

        def listed(name: str) -> board.Repo | None:
            try:
                return board.locate(name, facts, root, root)
            except (OSError, ValueError) as exc:  # one broken repo must not hide the others
                broken.append(f"{name} ({agents.one_line(exc, 80)})")
                return None

        repos = [repo] if repo else [r for r in pool.map(listed, names) if r]
        if not repos:
            raise ValueError("not in a git repo; run it inside one or name its folder")
        found = _find_agents(repos, facts, root, at_root=repo is None)
        boards = list(pool.map(lambda r: board.read(r, found), repos))
    elsewhere = [a for a in found.agents if not any(r.tree_of(a.folder) for r in repos)]
    if as_json:
        print(json.dumps(asdict(boards[0]) if repo else {"repos": [asdict(b) for b in boards], "elsewhere": [asdict(a) for a in elsewhere]}))
    else:
        print(board.text(boards[0]) if repo else board.overview(boards, elsewhere, broken))


def _brief(topic: str, wanted: str | None, delegate: bool, skip: list[str]) -> None:
    facts, root = _where()
    known = board.listed(facts, root)
    text = sys.stdin.buffer.read().decode("utf-8", errors="replace") if topic == "-" else topic
    repo = board.locate(wanted, facts, root, Path.cwd()) or board.locate(brief.repo_in(text, known), facts, root, Path.cwd())
    if repo is None:
        if delegate:
            return
        raise ValueError(f"which repo? Add --repo with one of: {', '.join(known) or 'your folders'}")
    pages = wiki.configured_root(paths.get_profile_dir(paths.detect_profile()))
    repos = {**board.folders(facts, root), repo.name: repo.main}
    found = _find_agents([repo], facts, root, skip=skip)
    if delegate:
        lines = brief.wiki_lines(pages, repo.name.lower(), text, repos) if pages else []
        here_tree = repo.tree_of(os.path.realpath(Path.cwd()))
        same = (lambda folder: repo.tree_of(os.path.realpath(folder)) == here_tree) if here_tree is not None else None
        if said := brief.for_delegate(found, lines, text=text, same_tree=same):
            print(said)
        return
    print(brief.for_lead(board.read(repo, found), found, wiki.brief(pages, repo.name.lower(), text, repos=repos) if pages else ""))


def _chats(wanted: str | None, days: float) -> tuple[chats.Listed, Callable[[str], bool]]:
    """Chats inside the workspace, or in one repo and its worktrees, and the test for that. Never from anywhere else."""
    facts, root = _where()
    top = agents.same_folder(os.path.realpath(root))

    def in_workspace(folder: str) -> bool:
        path = agents.same_folder(os.path.realpath(folder))  # a link inside the workspace can lead out of it
        return path == top or path.startswith(top + os.sep)

    repo = board.locate(wanted, facts, root, Path.cwd()) if wanted else None
    if repo and not in_workspace(str(repo.main)):
        raise ValueError(f"{repo.main} is outside the workspace ({root}), and only its chats are read")
    inside = (lambda folder: repo.tree_of(os.path.realpath(folder)) is not None) if repo else in_workspace
    return chats.find(inside, days=days, not_chats=agents.delegate_sessions((facts or {}).get("agents_command"), root)), in_workspace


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
            # The apps that read this expect UTF-8. A console, or an encoding someone asked for, stays as it is.
            piped = not stream.isatty() and "PYTHONIOENCODING" not in os.environ
            stream.reconfigure(encoding="utf-8" if piped else None, errors="backslashreplace")
    try:
        return _dispatch(list(sys.argv[1:] if argv is None else argv))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"centaur: {chats.clean(exc)}", file=sys.stderr)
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
            return wiki.lint(root, board.folders(*_where(args.profile)))
        if args.action == "add":
            project = args.project
            if not project:
                facts, workspace = _where()
                repo = board.locate(None, facts, workspace, Path.cwd())
                if repo is None:
                    ap.error("add --project with the main repo's name")
                project = repo.name.lower()
            print(wiki.add(root, project, args.text, args.source, page=args.page, replace=args.replace, title=args.title))
            return 0
        print(wiki.brief(root, args.project, args.query, args.limit))
        return 0
    if args.command == "status":
        _status(args.repo, args.json)
        return 0
    if args.command == "brief":
        _brief(args.topic, args.repo, args.delegate, args.skip)
        return 0
    if args.command == "chats":
        found, mine = _chats(args.repo, args.days)[0], chats.own_key()
        listed = [c for c in found.chats if all(w in c.title.lower() for w in args.find.lower().split()) and (not args.calling or chats.called_with(c, args.calling))]
        if args.json:
            print(json.dumps([{"id": c.id, "app": c.app, "title": c.title, "model": c.model, "folder": chats.clean(c.folder), "at": c.at, "mine": c.key == mine} for c in listed]))
            print("\n".join(found.unread), end="", file=sys.stderr)
        else:
            print("\n".join([chats.line(c, mine=mine) for c in listed[:30]] + found.unread) or "no chats found")
        return 0
    if args.command == "chat":
        listed, inside = _chats(None, 36500)  # all of them: it may have taken over from an old one
        last = args.which.lower() == "last"
        chat = chats.pick(chats.latest_other(listed.chats, chats.own_key()) if last else listed.chats, args.which)
        print(chats.search(chat, args.find) if args.find else chats.handoff(chat, listed.chats, budget=max(4000, args.max), inside=inside))
        return 0
    if args.command == "updates":
        if args.apply is not None:
            print("\n".join(updates.apply(args.apply)))
        else:
            apps = updates.look()
            print(updates.as_json(apps) if args.json else updates.as_text(apps))
        return 0
    if args.command == "clean":
        print(chats.clean(sys.stdin.buffer.read().decode("utf-8", errors="replace").replace("\r\n", "\n")), end="")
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
