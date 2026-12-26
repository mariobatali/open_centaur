# Centaur Orchestration: multi-agent rules, skills, and Tern MCP orchestrator

**Centaur Orchestration** (`open_centaur`) lets you orchestrate **Claude Code**, **Codex**, and **Antigravity (`agy` / Gemini)** side by side on your existing flat-rate subscriptions (**Claude Pro**, **ChatGPT Plus**, **Google AI Pro**) — primarily inside **[Tern](https://github.com/stencil-hq/tern)** on desktop and phone, with secondary support for **OMP (`oh-my-pi`)** and **T3 Code**.

It ships as one cohesive repo:
- **`centaur` CLI** (`open_centaur/`, pure Python 3.12+ stdlib only): syncs one rulebook and skill set into every CLI's home folder, routes tasks by live quota, builds a live git/agent board, shares typed `NOTES:` across apps, and hands chats off between models.
- **[`tern-orchestrator/`](./tern-orchestrator)** (optional sub-package, `mcp>=2.3.0`): stdio MCP server + **Delegate Tabs** plugin that spawns helpers as parked Tern cards, checks quotas, shares notes (while keeping judges blind), wakes leads asynchronously, and moves running chats between leads.
- **[`tern-plugins/`](./tern-plugins)**: four optional Tern workspace pages (**Sessions**, **Usage Limits**, **Usage History**, **Updates**) for desktop and phone.

![You say what you want. A lead in Tern, OMP or T3 Code plans the work and calls agy, codex and claude through an MCP server: tern-orchestrator for Tern and OMP, which refuses work a quota can't cover, and t3-code for T3 Code. Any lead can take over another lead's chat, in any app. Builders work side by side, a model from another family judges without seeing their notes, and you have the last look. Every answer ends in notes, which reach the next lead and builders with no setup. Centaur also keeps one set of rules and skills, a live board and an optional wiki.](docs/overview.svg)

*Day-to-day use is in [`docs/PLAYBOOK.md`](./docs/PLAYBOOK.md). The full engineering figure, with every gate and loop, is [`docs/system_architecture.svg`](./docs/system_architecture.svg); [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) explains it.*

## How it's coordinated
One lead agent plans and splits the work, builders execute in isolated git worktrees, and an independent model from another family judges the raw diff and tests at least one counterfactual. Nobody judges their own work, and delegates never see API keys (only your subscriptions).

| Host | Role | How one agent calls another |
|---|---|---|
| **Tern** *(primary)* | Desktop + phone workspace running stock `agy`, `codex`, and `claude` CLIs (leads in tabs, helpers as parked cards) | Lead calls `delegate_spawn` / `chat_handoff` on [`tern-orchestrator`](./tern-orchestrator). Checks live 5h/7d quotas, injects relevant notes, isolates worktrees, wakes the lead when done |
| **OMP** *(secondary)* | Local (`llama.cpp`) or API-key lead on Linux or Windows | Shares the same `tern-orchestrator` MCP server so a local model can lead while `agy`, `codex`, and `claude` build and judge on your subscriptions |
| **T3 Code** *(secondary)* | Desktop threads for `agy`, `codex`, and `claude` | Uses T3's built-in `t3-code` MCP (`delegate_task`) plus `centaur route` and `centaur brief` |

What keeps every agent in step across apps:
- **Quota-aware routing:** `centaur route` picks the model, effort, and fallback for each task, skipping providers low on quota.
- **Live board (`centaur status` / `centaur brief`):** shows open branches, active agents in Tern/OMP/T3, uncommitted files, and playtest progress — computed directly from git and app files. Works on any repo directly (`centaur status <dir>` or `centaur brief --repo <dir>`); an optional `machine.json` allowlist chooses which repos appear in the workspace-wide `centaur status` overview and sets each repo's `push` policy (`auto` / `ask` / `never`).
- **Per-project delegate notes (`NOTES:` — zero setup):** every delegate ends with up to 5 `fact:`, `fail:`, or `done:` lines. `tern-orchestrator` automatically scopes notes by git repo/folder and injects them into later `share` delegates on that project (no `machine.json` entry needed), filtering by branch/task relevance and protecting recent `fail:` warnings. Judges and isolated explorers stay `blind`.
- **Chat handoff:** any lead can take over another's chat across models or apps (`chat_handoff` in Tern, or `centaur chats` + `centaur chat <id>` anywhere).
- **Optional private wiki:** `centaur wiki add` commits sourced lessons into your own private Markdown wiki; `centaur brief` recalls matching notes.
- **Optional local visual gate:** `centaur sys1` asks a local Ollama model (`gemma4:12b`) for a `$0` yes/no pre-check on screenshots before paying a frontier model.

## Quickstart: Tern + 3 subscriptions (primary)
1. Install **Git**, **[uv](https://docs.astral.sh/uv/)**, **Node 22+**, **[Tern](https://github.com/stencil-hq/tern)**, and the official CLIs you subscribe to (`claude`, `codex`, `agy`), signed in under their normal accounts.
2. Clone the repo and sync rules + skills:
   ```powershell
   git clone https://github.com/mariobatali/open_centaur.git
   cd open_centaur
   uv sync
   uv run centaur check
   uv run centaur bootstrap --profile example-windows
   ```
3. Wire up the Tern MCP orchestrator and companion plugins:
   ```powershell
   uv sync --directory tern-orchestrator
   uv run --directory tern-orchestrator tern-orch setup
   uv run --directory tern-orchestrator tern-orch doctor
   tern plugin link tern-orchestrator/plugin
   tern plugin link tern-plugins/sessions
   tern plugin link tern-plugins/limits
   tern plugin link tern-plugins/history
   tern plugin link tern-plugins/updates
   ```
4. Open a new Tern chat and ask it to `call orchestrator_capabilities` — you're ready to orchestrate across Claude, Codex, and Gemini.

## Other hosts (secondary)
- **Linux compute server + OMP (`oh-my-pi`):**
  ```bash
  git clone https://github.com/mariobatali/open_centaur.git
  cd open_centaur
  uv sync
  uv run centaur bootstrap --profile linux-server
  ```
  Headless-safe: desktop theme assets are skipped automatically, and OMP rules/skills are wired when `~/.omp` or `omp` is present.
- **Windows T3 Code:** `uv run centaur bootstrap --profile example-windows` wires global rules, skills, and optional T3 themes; use `centaur route <task> --runtime t3` alongside T3's built-in `delegate_task`.

## What you get
- **One global rulebook** ([`core/FLOW.md`](./core/FLOW.md), capped at 10 KB): model routing, delegation topologies, quota rules, and the `✦ Centaur Orchestration` dispatch header, installed inside a marked block so your own instructions stay untouched.
- **Six skills** linked into every agent ([`core/skills.json`](./core/skills.json)):
  - `ams-debate`: isolated multi-family exploration with tension-preserving synthesis before coding.
  - `ams-judge`: fresh cross-family diff/visual verification + mandatory counterfactual check (`PASS / REVISE / BACKTRACK`).
  - `playtest-round`: turns long feedback/playtest notes into a script-checked list (`centaur playtest`).
  - `socratic-tutor` (Jane Street), `avoid-ai-writing` (Conor Bronsdon), `extract-taste` (ibelick).
- **Tern orchestrator & plugins:** [`tern-orchestrator/`](./tern-orchestrator) (MCP server + Delegate Tabs cards) and [`tern-plugins/`](./tern-plugins) (**Sessions**, **Usage Limits**, **Usage History**, **Updates**).
- **Machine profiles:** portable templates in `profiles/`; keep machine-specific paths, project lists, and private wiki pointers outside this repo in gitignored `profiles.local/<name>/` or `$CENTAUR_PROFILES_DIR/<name>/`.

## What `bootstrap` touches
| Target | What happens |
|---|---|
| `~/.claude/CLAUDE.md`, `~/.gemini/GEMINI.md`, `~/.codex/AGENTS.md`, `~/.omp/agent/AGENTS.md` | Replaces only the `<!-- CENTAUR:BEGIN … -->` … `<!-- CENTAUR:END -->` block, adding it if missing. OMP is skipped unless installed. |
| `~/.claude/skills`, `~/.gemini/config/skills`, `~/.agents/skills`, `~/.omp/agent/skills` | Links each skill (symlinks on POSIX, directory junctions on Windows). |
| `../_toolchains/skills/_repos` (or `$CENTAUR_TOOLCHAINS_ROOT`) | Clones the three upstream skill repos. |
| `~/.t3/userdata/themes` | Copies a profile's `theme/` files if both exist (optional, T3 Code only). |

Run `uv run centaur check` first to audit without writing anything.

## Make it yours
`core/FLOW.md` and `core/routes.toml` reflect the author's 3-subscription panel (**Google AI Pro + ChatGPT Plus + Claude Pro**). Fork and edit:
- `core/routes.toml` to match your models and subscriptions (then run `uv run centaur sync-rules`);
- **Working with the owner** in `core/FLOW.md` to match your workflow;
- `core/skills.json` to add or drop skills.

Profile lookup order: `$CENTAUR_PROFILES_DIR/<profile>` → `profiles.local/<profile>` → `profiles/<profile>`.

## Common commands
```bash
uv run centaur check                  # read-only audit of rules, skills, theme, and configured wiki
uv run centaur sync-rules             # install core/FLOW.md + profile overlay for Claude, Gemini, Codex, OMP
uv run centaur sync-skills [--update] # link the 6 skills (symlinks on POSIX, junctions on Windows)
uv run centaur route build            # resolve model, effort, and fallback using live quota
uv run centaur status demo            # live board for one repo (or all repos in machine.json)
uv run centaur brief "build cache"    # catch up inside a repo: board + recent NOTES + matching wiki
uv run centaur chats demo             # list saved chats on a repo across apps
uv run centaur chat "build cache"     # generate a clean handoff from any chat id, title words, or `last`
uv run centaur updates                # check Tern, OMP, T3, Claude, Codex, and agy versions
uv run centaur wiki add "Key cache by toolchain." --source "demo 12ab345"
uv run centaur sys1 --image shot.png --noul "Is the text legible?"
```

## Repository layout
- `open_centaur/`: pure-stdlib Python package behind the `centaur` CLI (module map in [`AGENTS.md`](./AGENTS.md))
- `core/`: portable `FLOW.md`, `routes.toml`, and `skills.json`
- `skills/`: the three local skills (`ams-debate`, `ams-judge`, `playtest-round`)
- [`tern-orchestrator/`](./tern-orchestrator): optional stdio MCP orchestrator (`mcp>=2.3.0`, own `pyproject.toml`) + Delegate Tabs plugin
- [`tern-plugins/`](./tern-plugins): the Sessions, Usage Limits, Usage History, and Updates pages for Tern
- `profiles/`: `example-windows` and `linux-server` templates
- `docs/`: [`ARCHITECTURE.md`](./docs/ARCHITECTURE.md), [`PLAYBOOK.md`](./docs/PLAYBOOK.md), [`WIKI.md`](./docs/WIKI.md), and SVG figures
- `tests/`: unit tests
- `AGENTS.md` / `CLAUDE.md`: instructions for agents working on this repo

## Contributing
Issues and PRs are welcome. Before opening a PR:
```bash
uv run python -m unittest discover -s tests -v
uv run --directory tern-orchestrator pytest
uv run centaur check
```
The tests block personal home-directory paths from shipping in rules, overlays, docs, and figures, and keep `core/FLOW.md` under 10 KB.

## Changelog
- **2.1.0**: Enforced cross-family `--author` judge guard, spawn-time quota and `confirm_effort` gates, 1-hour worker watchdog (`TERN_ORCH_WALL_TIMEOUT_S`), sandbox-safe quota caching, nested worktree fix, and GitLab secret blocking; added the 5-layer `docs/system_architecture.svg` figure and refreshed `docs/overview.svg`.
- **2.0.0**: Tern with three subscriptions is the main way to run this; OMP and T3 Code still work and come second. Dropped the `harness-rsi` and `workspace-health` skills and the `flow:rsi` mode; `sync-skills` now unlinks skills that left the manifest. Shared `NOTES:` are filtered by task across worktrees, keep recent `fail:` lines, and lose `file:///` links. Codex helpers keep their tab titles and resume with their tools.

Earlier versions: [`CHANGELOG.md`](./CHANGELOG.md).

## License
[MIT](./LICENSE)
