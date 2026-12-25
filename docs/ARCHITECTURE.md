# Centaur Orchestration: architecture

**Gemini (Antigravity / `agy`), OpenAI (Codex), Claude, and OMP (`oh-my-pi`)** share one portable rulebook and eight skills across **Tern**, **Windows T3 Code**, and **Linux compute servers**.

![You say what you want. A lead in OMP, Tern or T3 Code plans the work and calls agy, codex and claude through an MCP server: tern-orchestrator for OMP and Tern, t3-code for T3 Code. Any lead can take over another lead's chat, in any app. Builders work side by side, a different model judges, and you have the last look. Every answer ends in notes, which Centaur passes to the next lead and builders along with the same rules, board and wiki.](overview.svg)

## Detailed diagrams

<details>
<summary><b>1 · Control plane and configuration sync</b>: how the rules and skills reach each agent</summary>

![Control Plane and Configuration Sync Flow](control_plane_sync.svg)

</details>

<details>
<summary><b>2 · Runtime information flow</b>: models, judging, the live board and the improvement loop</summary>

![Open Centaur runtime information flow](architecture.svg)

</details>

## Stack at a Glance

| Node | Models / Runtime | Purpose | Source |
|---|---|---|---|
| **Shared Core** | `core/FLOW.md` (<= 10 KB), 8 skills, `centaur bootstrap` | One synced rulebook + portability spine across `~/.gemini`, `~/.codex`, `~/.claude`, and `~/.omp`. | [`core/FLOW.md`](../core/FLOW.md), [`bootstrap.py`](../centaur_style/bootstrap.py) |
| **Runtime Lanes** | Tern and OMP (`tern-orchestrator` MCP) · T3 Code (built-in `t3-code` MCP, `delegate_task`) | Interchangeable hosts reading the same synced rules/skills, with `tern/` and `t3/` worktree isolation. | [`tern-orchestrator/`](../tern-orchestrator), [`core/FLOW.md`](../core/FLOW.md) |
| **1 · Conductor** | `gemini-4-neon (high)` (4–6 turns budget) or Partner Lead | Plans, picks AMS topology, runs `ams-debate`, commits `round N:`, holds 1 final verdict on high-stakes merges. | [`skills/ams-debate/SKILL.md`](../skills/ams-debate/SKILL.md) |
| **2 · Builders** | `gpt-6.3-astra` (`low`/`med`/`high`) · `opus` (`low`/`med`/`high`) · fallback `helium` (`low`/`med`) | Effort-tiered parallel coding, `REVISE` repairs, and verbose scans in isolated git worktrees (API keys stripped). | [`core/FLOW.md`](../core/FLOW.md) |
| **3 · Independent Judge** | Fresh cross-family judge (`helium (high)` on GPT/Claude; `gpt-6.3-astra` / `opus` (`high`) on Gemini) | Audits raw diffs, reruns decisive checks, and tests >=1 counterfactual before merge. | [`skills/ams-judge/SKILL.md`](../skills/ams-judge/SKILL.md) |
| **4 · Visual & Local Gate** | `centaur sys1` (`Ollama gemma4:12b`) → `gpt-6.3-astra` / `opus` (`med`/`high`) + `extract-taste` | Local `$0` single-token logprob pre-filter (abstains on weak logprobs) + A/B visual critique. | [`sys1.py`](../centaur_style/sys1.py) |
| **Live picture** | `centaur status` · `centaur brief` · `centaur wiki add` | Who is on which branch in any app, notes that fit the next task (never for judges or isolated explorers), and lessons saved with their source. Computed on each call. | [`board.py`](../centaur_style/board.py), [`brief.py`](../centaur_style/brief.py), [`wiki.py`](../centaur_style/wiki.py) |
| **Handoff** | `centaur chats` · `centaur chat <id>` | A lead takes over a chat from any app or model: files now, the last summary, the owner's words, latest answers, work done. | [`chats.py`](../centaur_style/chats.py) |
| **5 · Recursive Hillclimb** | `harness-rsi` + Git-tracked hillclimb ledger | Freezes baselines, tests `INV`/`DOM` proposals blind (`KEEP_BASE` valid), promotes proven `KEEP` wins. | [`skills/harness-rsi/SKILL.md`](../skills/harness-rsi/SKILL.md) |

## Project Memory

Memory is git-only. Durable taste rules, lessons, and decisions live in each repo's `AGENTS.md` and commit history. Agents catch up with `centaur brief`, then `t3_thread_search`/`t3_thread_read` (T3), `delegate_status` (Tern), and `git log`.

An optional [private wiki](WIKI.md) holds sourced history. The CLI reads Markdown on demand and ranks individual bullets within the selected project and shared pages. Only the private overlay supplies machine-specific lookup instructions.

## Audit boundaries

- `check` reports missing prerequisites, malformed profile input, configured wiki drift, rule drift, skill links and theme assets. The optional loopback Ollama probe checks availability without inference. It does not test provider quotas, upstream freshness or live model quality.
- Global writes require a primary checkout when git metadata is present. Rule sync validates every target before writing, then replaces each file atomically. A later filesystem error can leave some providers updated. Correct the cause and rerun sync and check.
- Skill sources and the active profile are trusted configuration. The installer checks the manifest and declared names. It does not sandbox upstream skill content. Skill links and theme copies are separate operations with no global rollback. Review upstream changes before using `sync-skills --update`.

## Day-to-Day Commands (Windows & Linux)

```bash
# Audit rules, eight skills, wiki lint, and theme assets when configured
uv run centaur check

# See what is open, who is on it in any app, and what is left of the round
uv run centaur status

# Catch up inside a repo: its board, agents' recent notes and the private git wiki
uv run centaur brief "build cache"

# Run an optional visual pre-filter using Ollama
uv run centaur sys1 --image screenshot.png --noul "Is the text legible?"
```
