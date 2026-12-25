# Centaur Orchestration: control plane

This repo (`open_centaur`) is the single source of truth for **Centaur Orchestration** — primarily **Tern + 3 subscriptions (Claude, Codex, Gemini)**, with secondary support for **OMP (`oh-my-pi`)** and **T3 Code**.

## What lives here
- `centaur_style/`: pure-stdlib Python `>=3.12` package. The CLI is still `centaur` (`uv run centaur ...`).
  - `paths.py`: repo/workspace/toolchains roots (`CENTAUR_TOOLCHAINS_ROOT` or `../_toolchains`), profile lookup (`CENTAUR_PROFILES_DIR` -> `profiles.local/` -> `profiles/`) and detection, `join_rel` for manifest paths, linked-worktree guard.
  - `fsutil.py`: the only place that touches links: symlink/junction detection, non-recursive unlink, directory links, atomic text writes.
  - `report.py`: `status()` lines and `Audit`, the one check-vs-install policy (check records drift, install raises).
  - `rules.py`: composes `core/FLOW.md` + `<profile>/overlay.md` (+ `overlay.<claude|gemini|codex|omp>.md` for that tool only) into a `CENTAUR` marker block for `~/.claude/CLAUDE.md`, `~/.gemini/GEMINI.md`, `~/.codex/AGENTS.md`, and `~/.omp/agent/AGENTS.md` (when OMP is installed). Legacy `T3_FLOW` / `CENTAUR_T3` blocks are replaced in place.
  - `routes.py`: loads and checks `core/routes.toml` (models, tasks). `route_text.py`: the table in `FLOW.md` and what `centaur route` prints.
  - `routing.py` + `quota.py`: resolve a task to a dispatch, skipping providers whose live quota is too low (`[quota]` and per-task `session_max`), and placing `--slices` on different providers. A broken probe never blocks a route.
  - `board.py` + `agents.py`: `centaur status`, worked out on each call from git, the round's checklist, and what T3, OMP and an `agents_command` probe (Tern) already save. Never writes, takes no git locks, and an app that can't be read costs one line.
  - `brief.py`: `centaur brief`, the board plus other agents' recent `NOTES` and the wiki's notes on a topic. `--delegate` prints only the lines for a delegate's brief.
  - `chats.py`: `centaur chats` and `centaur chat`, every app's saved chats read from its own files, and the handoff made from one. Only the workspace's chats, never thinking or tool output. Every text goes through `clean` before it is cut. A new app needs a lister and a reader.
  - `updates.py`: `centaur updates`, what is behind and which tools may be updated while they run. The `updates` plugin only draws it.
  - `machine.py`: the profile's optional `machine.json` (repos, active branches, push policy, `quota_command`, `agents_command`) and the `GENERATED` blocks rendered from it.
  - `skills.py`: links 3 local + 3 upstream git skills from `core/skills.json` into every provider's skills folder.
  - `theme.py`: copies a profile's `theme/` into `~/.t3/userdata/themes`.
  - `playtest.py`: `centaur playtest new|check`, the list behind the `playtest-round` skill. Checks read git, files and the test command, never an agent's claim.
  - `wiki.py`: deterministic Markdown lookup, lint (also names files, branches and commits that are gone) and `add`, the only command that writes to the wiki. Keep private content and `wiki.path` in the external profile repo.
  - `sys1.py`: local multimodal System-1 gate (`Noul`/`Choice`/`Score`, each owning its prompt and decision) on Ollama `gemma4:12b`.
  - `bootstrap.py`: runs prerequisites, wiki, rules, skills, theme in order; `--check` audits all and reports every issue.
  - `cli.py`: argument parsing and dispatch only.

## Engineering rules
- Each sync step takes `check`, writes nothing in check mode, and reports through `report.Audit`. Don't reintroduce per-branch `if check: print ... else: raise` blocks.
- New filesystem link or replace logic goes in `fsutil.py`; never call `Path.is_junction()` / `shutil.rmtree` on link paths elsewhere.
- Validate every input before the first global write (see `sync_rules` and `bootstrap`).
- A fact that can change (model, branch, repo, quota) lives in `core/routes.toml` or `machine.json`. Generate or read it everywhere else; never type it twice.
- Stdlib only. Keep `core/FLOW.md` <= 10 KB (enforced by tests).
- `core/FLOW.md`: 100% portable global rules (≤ 10 KB; zero machine-specific paths).
- `core/skills.json`: manifest for all 6 global skills (`ams-debate`, `ams-judge`, `playtest-round`, `socratic-tutor`, `avoid-ai-writing`, `extract-taste`).
- `profiles/example-windows/`: generic Windows Tern/T3 profile template (keep personal profiles in gitignored `profiles.local/` or `$CENTAUR_PROFILES_DIR`).
- `profiles/linux-server/`: headless Linux + OMP (`oh-my-pi`) overlay.
- `tern-orchestrator/`: optional stdio MCP server (`tern-orch`) + Delegate Tabs plugin (`plugin/window.luau`) with its own `pyproject.toml` (`mcp>=2.3.0`) so `centaur_style/` stays stdlib-only. Reads `core/routes.toml` through `panel.py` and keeps `.tern_worktrees` / `.tern_handoffs` beside this repo.
- `tern-plugins/`: the `sessions`, `limits`, `history` and `updates` plugins for Tern (Luau, Node). Not part of the Python package or `bootstrap`. They must stay free of private paths and projects: a private plugin adds its own cards and pages through files (see their READMEs).
- `docs/`: `ARCHITECTURE.md`, `PLAYBOOK.md`, `WIKI.md`, and the SVG figures (`overview.svg` is the README's: keep it readable on a phone).

## Project memory

Durable standing rules & decisions live in git (+ private wiki) and commit history; optional local OMP session index via `sharpshooter` (evidence only, git/checkout wins). Catch up with `centaur brief`, `delegate_status` (Tern), `t3_thread_search`/`t3_thread_read` (T3), and `git log`.

## Keeping a private T3 manifest true
If your private profile keeps a `t3_manifest.json`, never hand-edit it to describe a change you hope happened. After any T3 project, script, or theme change, regenerate it:
1. Call `t3_environment_read`, `t3_project_list`, and `t3_theme_read`.
2. Rewrite `t3_manifest.json` in the existing shape. Drop ids and timestamps, keep `archived` projects with `"archived": true`, and include machine paths as-is.
3. Diff it, then commit and push to your private profile repo.

When you change a T3 setting through the T3 tools, read it back (`t3_project_read` / `t3_project_list` / `t3_theme_read`) before reporting it done.

## Verification
Keep check modes read-only and console diagnostics safe on legacy Windows encodings. Test failure paths against temporary homes.

```bash
uv run python -m unittest discover -s tests -v
uv run --directory tern-orchestrator pytest
node --test tern-plugins/history/history.test.mjs
node tern-plugins/sessions/test.mjs   # needs luau on PATH or in LUAU
uv run centaur check
```
