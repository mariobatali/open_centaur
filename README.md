# Centaur Orchestration: multi-agent rules, skills, and MCP orchestrator

**Centaur Orchestration** (`open_centaur`) is a small control plane and orchestrator for people who run several coding agents side by side. It keeps one set of global rules and skills in git and installs them into each agent's home folder, so Gemini (Antigravity), GPT (Codex), Claude, and OMP (`oh-my-pi`) all work from the same playbook. It runs under **Tern**, **T3 Code** on Windows, and **OMP** on Windows or headless Linux.

The `centaur` CLI is pure Python (3.12+, stdlib only, run through `uv`), has no server or database, and every check mode is read-only. The optional [`tern-orchestrator/`](./tern-orchestrator) sub-package adds the stdio MCP server and Delegate Tabs plugin for Tern and OMP.

![You say what you want. A lead in OMP, Tern or T3 Code plans the work and calls agy, codex and claude through an MCP server: tern-orchestrator for OMP and Tern, t3-code for T3 Code. Any lead can take over another lead's chat, in any app. Builders work side by side, a different model judges, and you have the last look. Every answer ends in notes, which Centaur passes to the next lead and builders along with the same rules, board and wiki.](docs/overview.svg)

*Day-to-day use is in [`docs/PLAYBOOK.md`](./docs/PLAYBOOK.md). The detailed diagrams are in [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md).*

## How it's coordinated
One lead agent plans and hands out the work, builders do it in separate git worktrees, and a different model judges the result. Any of the models can take any of those roles, as long as nobody judges their own work. How they are hooked up depends on the app:

| App | What runs | Signs in with | How one calls another |
|---|---|---|---|
| **Tern** | The normal `agy` (Gemini), `codex` (GPT) and `claude` command-line apps, leads in tabs and helpers as cards | Your Google, ChatGPT and Claude subscriptions. Delegates never see API keys | The lead calls `delegate_spawn` on the `tern-orchestrator` MCP server. It checks quota, adds earlier notes to the brief, opens another of the three as a card beside your tabs, and brings back the answer and the diff |
| **T3 Code** | The same three, as threads | The same subscriptions | The lead calls `delegate_task` on `t3-code`, the MCP server built into T3. It starts a child thread on another of the three. Quota and notes come from `centaur route` and `centaur brief` |
| **OMP** | OMP's own agent, on whichever model you give it | An API key for a cloud model, or none for a local one (for example through `llama.cpp`) | The same `tern-orchestrator` server as Tern, so a local model can lead while `agy`, `codex` and `claude` do the work on your subscriptions |

For example, in Tern, Gemini (`agy`) can lead, hand the build to GPT (`codex`) over MCP, then hand the diff to Claude to judge. Or Claude leads and calls `agy` and `codex` the same way.

Delegates don't delegate further, so there is always one lead. Both MCP servers run on your own machine. `t3-code` comes with T3 Code; `tern-orchestrator` is included right here in [`tern-orchestrator/`](./tern-orchestrator) as an optional sub-package (keeping the core `centaur` CLI stdlib-only). In an app with no way to delegate, agents skip the delegation rules and work alone.

What keeps them in step, whichever app they're in:
- **Routing:** `centaur route` picks the model, effort and fallback for each kind of task, and skips providers that are low on quota if your profile names a quota command.
- **Live board:** `centaur status` shows who is on which branch. T3 Code and OMP are read directly, Tern through a command your profile names.
- **Notes:** every delegate ends its answer with up to five `fact:`, `fail:` or `done:` lines under `NOTES:`. Nobody files them. They are read back from the chats each app already saves, and those from the last 12 hours go to the next lead and builders. Judges get none, so they stay independent.
- **Wiki:** when a lesson is worth keeping, the lead runs `centaur wiki add`, which commits it with its source to your own private Markdown wiki. Later briefs on that topic include it.
- **Handoff:** any lead can take over another's chat, across models and apps, even one that ran out of quota. `centaur chats` lists them, and `centaur chat <id>` prints what the next lead needs: the files as they are now, the app's last summary, what you said, the latest answers and what was done.
- **Local model gate:** `centaur sys1` asks a model on your machine for a quick yes or no on a screenshot before a paid one looks.

## What you get
- **One global rulebook** ([`core/FLOW.md`](./core/FLOW.md), capped at 10 KB): model routing, delegation topologies, quota rules, and a standard dispatch header. It is installed as a marked block, so your other text in those files is left alone.
- **Eight skills** linked into every agent: five local ones built on Agent Management Science (AMS) and workspace ops ideas, plus three pulled from upstream repos (see [`core/skills.json`](./core/skills.json)).
  - `ams-debate`: isolated explorers from different model families, then a synthesis that keeps their disagreements visible.
  - `ams-judge`: a fresh cross-family judge reads the raw diff, reruns checks, and tests at least one counterfactual.
  - `harness-rsi`: a recursive self-improvement loop for the harness itself, with blind A/B selection and a git ledger.
  - `playtest-round`: turns a long feedback message into a list where every note ends as done, your call, or not started.
  - `workspace-health`: read-only weekly workspace health, storage, git, toolchain, and bloat-prevention scorecard.
  - `socratic-tutor` (Jane Street), `avoid-ai-writing` (Conor Bronsdon), `extract-taste` (ibelick).
- **Machine profiles**: a small overlay per machine (Windows T3 Code, Linux + OMP) appended to the shared rules. Private profiles stay outside this repo.
- **`centaur playtest`**: checks that list against git, the clips and the tests. It catches dropped notes and "done" without a commit or a fresh clip; whether the clip shows the right thing is still for eyes and ears.
- **`centaur status`**: a live board for a repo or all of them. Open branches, which agent is on each in Tern, T3 Code or OMP, uncommitted files (a new folder counts as one) and what is left of the playtest round. Worked out from git and the apps' own records each time, so nobody keeps it up to date.
- **`centaur brief`**: the same board plus what agents noted in the last 12 hours and your wiki's notes on a topic. `--delegate` prints just the lines for a delegate's brief: recent notes on the repo, and the wiki's only when they clearly fit the task.
- **`centaur chats`** and **`centaur chat`**: list the chats Claude Code, Codex, Antigravity, OMP and T3 Code saved in your workspace, and turn one into a handoff, or search it with `--find`. They only read. Chats outside the workspace, delegates' chats, thinking and tool output are left out, and anything shaped like a common API key is removed. `centaur clean` does the same removal for any text you pipe into it.
- **`centaur wiki`**: optional lookup, lint and note-adding for a private Markdown wiki.
- **`centaur sys1`**: optional local yes/no gate on a screenshot, using Ollama `gemma4:12b`, that abstains when unsure.

## Tern plugins and orchestrator
- [`tern-orchestrator/`](./tern-orchestrator): optional stdio MCP server + **Delegate Tabs** plugin that lets Claude, Codex, and Antigravity (`agy`) chats in Tern and OMP delegate to each other as parked cards, share typed notes, check live quotas, and hand chats off between leads (`uv sync --directory tern-orchestrator && uv run --directory tern-orchestrator tern-orch setup`).
- [`tern-plugins/`](./tern-plugins): four pages for Tern on the desktop and phone — **Sessions** (every running agent, who needs you, and resuming a chat when its limit resets), **Usage Limits** (how much of each subscription is used), **Usage History** (cost and tokens over weeks and months) and **Updates** (keeps the agent apps current and gives your phone Tern's newest Android build). They are optional, `bootstrap` doesn't touch them, and each is linked with one `tern plugin link`.

## What `bootstrap` touches
| Target | What happens |
|---|---|
| `~/.claude/CLAUDE.md`, `~/.gemini/GEMINI.md`, `~/.codex/AGENTS.md`, `~/.omp/agent/AGENTS.md` | Replaces only the `<!-- CENTAUR:BEGIN … -->` … `<!-- CENTAUR:END -->` block, adding it if missing. OMP is skipped unless it is installed. |
| `~/.claude/skills`, `~/.gemini/config/skills`, `~/.agents/skills`, `~/.omp/agent/skills` | Links each skill (symlinks on POSIX, directory junctions on Windows). |
| `../_toolchains/skills/_repos` (or `$CENTAUR_TOOLCHAINS_ROOT`) | Clones the three upstream skill repos. |
| `~/.t3/userdata/themes` | Copies a profile's `theme/` files, if it has any. Skipped when either is absent. |

Run `uv run centaur check` first to see what would change. It writes nothing.

## Quickstart: Windows (T3 Code)
1. Install **Git**, **uv**, and **T3 Code**. For the optional `sys1` gate, also install **Ollama** with `gemma4:12b`.
2. Clone the repo into your workspace and run:
   ```powershell
   git clone https://github.com/mariobatali/open_centaur.git
   cd open_centaur
   uv sync
   uv run centaur check
   uv run centaur bootstrap --profile example-windows
   ```

## Quickstart: Linux compute server + OMP (`oh-my-pi`)
1. Install **Git** and **uv**. Optional: **omp** for agent use, **Ollama** with `gemma4:12b` for `sys1`.
2. Clone and run:
   ```bash
   git clone https://github.com/mariobatali/open_centaur.git
   cd open_centaur
   uv sync
   uv run centaur bootstrap --profile linux-server
   ```
   Headless-safe: T3 theme assets are skipped when `~/.t3/userdata` is absent, and OMP rules and skills are wired only when `~/.omp` or `omp` exists.

## Make it yours
`core/FLOW.md` is the author's working setup, not a neutral default. It assumes a Google AI Pro + ChatGPT Plus + Claude Pro panel and specific model names. Before you bootstrap, fork the repo and edit:
- the **Models** table and quota rules in `core/FLOW.md` to match your subscriptions;
- **Working with the owner** in `core/FLOW.md` to match how you like to work;
- `core/skills.json` to add or drop skills.

Keep machine-specific paths, project lists, and themes out of the shared repo:
- **Local, gitignored:** copy `profiles/example-windows` to `profiles.local/<your-machine>/` and set `CENTAUR_PROFILE=<your-machine>`.
- **External private repo:** point `CENTAUR_PROFILES_DIR` at a folder in your own private config repo.

Profile lookup order: `$CENTAUR_PROFILES_DIR/<profile>` → `profiles.local/<profile>` → `profiles/<profile>`.

## Project memory
Memory is git-only. Keep durable taste rules, lessons, and decisions in each repo's `AGENTS.md` and commit history. Catch up with `centaur brief`, then `t3_thread_search`/`t3_thread_read` (T3), `delegate_status` (Tern), and `git log`. The `harness-rsi` skill defines the repo-local hillclimb ledger.

For a private, searchable [Markdown wiki](docs/WIKI.md), put its directory path in the active profile's `wiki.path`. The CLI reads files directly. It needs no database, model, or background process.

## Common commands
```bash
uv run centaur check                  # read-only audit of rules, skills, theme and configured wiki
uv run centaur sync-rules             # install core/FLOW.md + profile overlay for Claude, Gemini, Codex, and OMP
uv run centaur sync-skills [--update] # link the skills (symlinks on POSIX, junctions on Windows)
uv run centaur status demo            # one repo; without a name: the one you are in, or outside any, all in machine.json
uv run centaur brief "build cache"    # inside a repo: catch up before you start
uv run centaur chats demo             # your chats on a repo, in any app
uv run centaur chat "build cache"     # take one over: by id, words from its title, or `last`
uv run centaur wiki add "Key the cache by toolchain." --source "demo 12ab345"
uv run centaur wiki brief --project demo "build cache"
uv run centaur wiki lint
uv run centaur sys1 --image screenshot.png --noul "Is the text legible?"
```

## Repository layout
- `centaur_style/`: Python package behind the `centaur` CLI (module map in [`AGENTS.md`](./AGENTS.md))
- `core/FLOW.md`, `core/skills.json`: portable rules and the skill manifest
- `skills/`: the five local skills (AMS, playtest rounds, workspace health)
- `profiles/`: `example-windows` template and `linux-server` overlay
- [`tern-orchestrator/`](./tern-orchestrator): optional stdio MCP orchestrator (`mcp>=2.3.0`, own `pyproject.toml`) + Delegate Tabs Tern plugin
- [`tern-plugins/`](./tern-plugins): the Sessions, Usage Limits, Usage History and Updates pages for Tern
- `docs/`: [`ARCHITECTURE.md`](./docs/ARCHITECTURE.md), [`PLAYBOOK.md`](./docs/PLAYBOOK.md), [`WIKI.md`](./docs/WIKI.md), and the SVG figures
- `tests/`: unit tests
- `AGENTS.md` / `CLAUDE.md`: instructions for agents working on this repo

## Contributing
Issues and PRs are welcome. Before opening a PR:
```bash
uv run python -m unittest discover -s tests -v
uv run centaur check
```
The tests also block personal home-directory paths from shipping in the rules, overlays, and figures, and keep `core/FLOW.md` under 10 KB.

## Changelog
- **1.10.0**: Renamed the public brand from **Centaur Style** to **Centaur Orchestration** (keeping the `centaur` CLI and `centaur_style` Python package name for compatibility). Added [`tern-orchestrator/`](./tern-orchestrator) as a self-contained optional sub-package (stdio MCP server + Delegate Tabs plugin) with portable path resolution and doc-leak guards.
- **1.9.0**: `centaur chats` and `centaur chat`: a lead in any app can take over a chat from any other. `agents_command` may name delegates' `sessions`, which are left out.
- **1.8.0**: The repo is now `open_centaur`; old links and clones still work, and the Python package, the `centaur` command and the installed "Centaur Style" rules keep their names. One picture across apps. `centaur status` shows open branches, who is on each in Tern, T3 Code and OMP, loose files and the round's notes. `centaur brief` adds recent `NOTES` from every app and the wiki's notes on a topic. `centaur wiki add` saves a sourced lesson, and lint names files, branches and commits that no longer exist. Profiles can set `agents_command` and `closed_worktrees`.
- **1.7.0**: Shorter rules: what a delegate needs comes first, the rest is marked for leads. Delegates end with `NOTES:` lines that leads pass on, except to judges and isolated explorers. `ams-judge` reads the diff first and runs the tests once. `centaur wiki` finds a page from every repo named in its source. `routing.py` split into `routes.py`, `routing.py` and `route_text.py` with identical output.
- **1.6.0**: `centaur playtest new|check` and the `playtest-round` skill.
- **1.5.0**: One source for changing facts. `centaur route` checks live quota through a probe your profile names, needs more headroom for long jobs, and `--slices N` puts parallel builders on different providers. Profiles can add `machine.json` (repos, active branches, push policy, generated blocks) and `overlay.<tool>.md`. OMP extensions get the panel as `~/.omp/agent/centaur-panel.json`. Shared rules are shorter, and delegates are told not to delegate.
- **1.4.2**: Claude moves to 5.6 with exact model IDs in both runtimes (the CLI's `opus` alias still resolved to 5.5). New `sonnet` slot leads `scan`.
- **1.4.1**: Replaced retired `gemini-4-hydrogen` with `gemini-helium` across the 4-model panel (`gemini-4-neon`, `gemini-helium`, `gpt-6.3-astra`, `opus`), skills, docs, diagrams, and regression tests.
- **1.4.0**: Renamed to `centaur_style` (GitHub repo, T3 project, Python project `centaur-style`, package `centaur_style`; the CLI is still `centaur`). Engineering cleanup: shared `fsutil` (links, atomic writes) and `report.Audit` (one check-vs-install policy) replace about ten copy-pasted branches; theme sync moved out of `bootstrap`; `sys1` primitives own their prompts and decisions; the CLI shares `--profile`/`--check` options.
- **1.3.0**: Renamed from `centaur_t3` to `centaur`. Rule blocks are now `CENTAUR:BEGIN/END` and the saved profile file is `~/.centaur_profile`. Old `CENTAUR_T3` blocks and `~/.centaur_t3_profile` are still recognized and migrate on the next `sync-rules`.
- **1.2.0**: Sourced git wiki recall (`centaur wiki`). Tern runtime lane and 3-family rules. A strict 4-model panel tiered by effort (`gemini-4-neon`, `gemini-4-hydrogen`, `gpt-6.3-astra`, `opus`). New architecture figures, doc leak checks, and a 10 KB FLOW budget test.
- **1.1.0**: Removed Hindsight. Memory is git-only.
- **1.0.0**: Initial public release.

## License
[MIT](./LICENSE)
