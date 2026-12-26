# Centaur Orchestration: architecture

**Gemini (`agy`), Codex (`codex`), Claude (`claude`), and OMP (`oh-my-pi`)** share one portable rulebook and six skills — primarily inside **Tern** (desktop + phone) on your three flat-rate subscriptions, with secondary support for **OMP** and **T3 Code**.

![You say what you want. A lead in Tern, OMP or T3 Code plans the work and calls agy, codex and claude through an MCP server: tern-orchestrator for Tern and OMP, which refuses work a quota can't cover, and t3-code for T3 Code. Any lead can take over another lead's chat, in any app. Builders work side by side, a model from another family judges without seeing their notes, and you have the last look. Every answer ends in notes, which reach the next lead and builders with no setup. Centaur also keeps one set of rules and skills, a live board and an optional wiki.](overview.svg)

## System architecture

[![Centaur Orchestration system architecture in five layers: control plane, live quota and routing gate, host lanes and Tern workspace, execution gates, and coordination and verification ending in the owner's final call](system_architecture.svg)](system_architecture.svg)

*Open the figure on its own to read it at full size.*

1. **Control plane:** `centaur sync-rules` and `sync-skills` install the rulebook, the model table and six skills for every agent.
2. **Quota and routing gate:** `centaur route` picks a model that has quota left. It answers `confirm` for efforts listed in `confirm_efforts` (`xhigh`/`max`/`ultra` on `astra`, `opus`, and `sonnet`), and `blocked` when a judging task doesn't say which family wrote the change.
3. **Host lanes:** leads run in Tern, OMP or T3 Code. T3 Code spawns through its own `t3-code` MCP, so the gates in layer 4 cover Tern and OMP only.
4. **Execution gates:** `delegate_spawn` refuses a provider whose quota is used up, and a costly effort without `confirm_effort=true`. Each turn has a 3600-second limit (`TERN_ORCH_WALL_TIMEOUT_S`).
5. **Coordination and verification:** notes go to builders and never to judges. Code goes through `ams-judge`, images through `centaur sys1` and then `eyecheck`, and the owner decides.

## More diagrams

<details>
<summary><b>1 · Control plane and configuration sync</b>: how the rules and skills reach each agent</summary>

![Control Plane and Configuration Sync Flow](control_plane_sync.svg)

</details>

<details>
<summary><b>2 · Runtime information flow</b>: models, judging, the live board and shared notes</summary>

![Centaur Orchestration runtime information flow](architecture.svg)

</details>

## Stack at a Glance

| Node | Models / Runtime | Purpose | Source |
|---|---|---|---|
| **Shared Core** | `core/FLOW.md` (<= 10 KB), 6 skills, `centaur bootstrap` | One synced rulebook + portability spine across `~/.gemini`, `~/.codex`, `~/.claude`, and `~/.omp`. | [`core/FLOW.md`](../core/FLOW.md), [`bootstrap.py`](../open_centaur/bootstrap.py) |
| **Runtime Lanes** | **Tern** (primary: `tern-orchestrator` MCP + Delegate Tabs cards) · OMP (same MCP) · T3 Code (secondary: `t3-code` MCP) | Interchangeable hosts reading the same synced rules/skills, with `tern/` (and `t3/`) worktree isolation. | [`tern-orchestrator/`](../tern-orchestrator), [`core/FLOW.md`](../core/FLOW.md) |
| **1 · Conductor** | `gemini-4-neon (high)` (4–6 turns budget) or Partner Lead | Plans, picks AMS topology, runs `ams-debate`, commits `round N:`, holds 1 final verdict on high-stakes merges. | [`skills/ams-debate/SKILL.md`](../skills/ams-debate/SKILL.md) |
| **2 · Builders** | `gpt-6.3-astra` (`low`/`med`/`high`) · `opus` (`low`/`med`/`high`) · fallback `helium` (`low`/`med`) | Effort-tiered parallel coding, `REVISE` repairs, and verbose scans in isolated git worktrees (API keys stripped). | [`core/FLOW.md`](../core/FLOW.md) |
| **3 · Independent Judge** | Fresh cross-family judge (`helium (high)` on GPT/Claude; `gpt-6.3-astra` / `opus` (`high`) on Gemini) | Audits raw diffs, reruns decisive checks, and tests >=1 counterfactual before merge (`notes="blind"`). | [`skills/ams-judge/SKILL.md`](../skills/ams-judge/SKILL.md) |
| **4 · Visual & Local Gate** | `centaur sys1` (`Ollama gemma4:12b`) → `gpt-6.3-astra` / `opus` (`med`/`high`) + `extract-taste` | Local `$0` single-token logprob pre-filter (abstains on weak logprobs) + A/B visual critique. | [`sys1.py`](../open_centaur/sys1.py) |
| **Live picture & notes** | `centaur status` · `centaur brief` · `centaur wiki add` | Who is on which branch in any app, task-relevant `NOTES:` (with recent `fail:` protected; never sent to judges), and sourced wiki lessons. Computed on each call. | [`board.py`](../open_centaur/board.py), [`brief.py`](../open_centaur/brief.py), [`wiki.py`](../open_centaur/wiki.py) |
| **Handoff & Workspace** | `chat_handoff` · `centaur chats` · `centaur chat <id>` · `tern-plugins/` | Move a running chat across models/apps in auto mode (old tab parks as a card); monitor sessions, quotas, history, and updates from desktop or phone. | [`chats.py`](../open_centaur/chats.py), [`tern-plugins/`](../tern-plugins) |

## Project Memory & Coordination Scopes

Coordination works at two distinct scopes:
- **Per-project delegate board (automatic, zero setup):** `tern-orchestrator` scopes `NOTES:` (`fact:` / `fail:` / `done:`) automatically by git common dir (or folder) and injects recent relevant notes into every `share` delegate on that project — even brand-new repos not listed in `machine.json`. Direct `centaur status <dir>` and `centaur brief --repo <dir>` likewise work on any repo immediately.
- **Workspace-wide dashboard (`machine.json` allowlist):** `centaur status` (with no arguments), generated `MACHINE.md` tables, and round cleanup read an explicit repo list from the profile's `machine.json` so archive/scratch folders are skipped and every tracked repo has an explicit `push` policy (`auto`, `ask`, or `never`).

Memory is git-only. Durable taste rules, lessons, and decisions live in each repo's `AGENTS.md` and commit history. Agents catch up with `centaur brief`, then `delegate_status` (Tern), `t3_thread_search`/`t3_thread_read` (T3), and `git log`.

An optional [private wiki](WIKI.md) holds sourced history. The CLI reads Markdown on demand and ranks individual bullets within the selected project and shared pages. Only the private overlay supplies machine-specific lookup instructions.

## Audit boundaries

- `check` reports missing prerequisites, malformed profile input, configured wiki drift, rule drift, skill links, and optional theme assets. The optional loopback Ollama probe checks availability without inference. It does not test provider quotas, upstream freshness, or live model quality.
- Global writes require a primary checkout when git metadata is present. Rule sync validates every target before writing, then replaces each file atomically. A later filesystem error can leave some providers updated. Correct the cause and rerun sync and check.
- Skill sources and the active profile are trusted configuration. The installer checks the manifest and declared names. It does not sandbox upstream skill content. Skill links and theme copies are separate operations with no global rollback. Review upstream changes before using `sync-skills --update`.

## Day-to-Day Commands (Windows & Linux)

```bash
# Audit rules, six skills, wiki lint, and optional theme assets
uv run centaur check

# See what is open, who is on it in any app, and what is left of the round
uv run centaur status

# Catch up inside a repo: its board, agents' recent notes, and the private git wiki
uv run centaur brief "build cache"

# Check live quotas and Tern orchestrator health (zero model quota)
uv run --directory tern-orchestrator tern-orch doctor

# Add a sourced lesson to the private git wiki
uv run centaur wiki add "Key the cache by toolchain." --source "demo 12ab345"

# Local $0 visual yes/no check via Ollama gemma4:12b
uv run centaur sys1 --image screenshot.png --noul "Is the primary CTA legible?"
```
