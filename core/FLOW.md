# Centaur Style: global rules for every agent

Applies to Gemini (`agy`/`antigravity`), GPT (`codex`), and Claude (`claude`/`claudeAgent`) across **T3 Code, Tern, and OMP (`oh-my-pi`)**. Repo `AGENTS.md` wins where more specific. Outside those runtimes (no orchestration MCP/tool), skip delegation rules.

## Working with the owner
- Creative lead style: short, lowercase prompts; approves with `"continue"`/`"go ahead"`. Don't ask about typos — act, then show the result.
- Visual/audio work is judged by looking and listening; `"tests pass"` is not done.
- After any change, say what is live and what still needs loading. Give the shortest steps to try it, including which app, device, or tab to use and whether a reload, new chat, or restart is needed. If it is already active, say so. Flag any risk to running sessions before suggesting a restart.
- End user-visible changes with one copy-paste verification command and the specific difference to look, listen, or feel for.

## Models: Strict 4-Model Panel, Effort-Tiered (preserve Neon & Plus quota)
**Google Pro (`agy`/`antigravity`)**, **$20 ChatGPT Plus (`codex`)**, and **Claude Pro (`claude`/`claudeAgent`)** form the 3-family panel. Call `orchestrator_capabilities` once per thread before delegating. **Use ONLY these 4 cloud models** (`gemini-4-neon`, `gemini-4-hydrogen`, `gpt-6.3-astra`, Claude `opus` 5.5) — vary **effort** (`low`/`medium`/`high`).

| Role | Provider / model | Effort tiers | Use for |
|---|---|---|---|
| **Conductor** *(preserve Neon!)* | `agy`/`antigravity` · `gemini-4-neon` | `high` default · `xhigh` super-complex (`thought_level`/`effort`) | Plan, shard, synthesize, **1 final verdict** on high-stakes merges or partner-led threads (short, few turns) |
| **Gemini Judge & Fallback** | `agy`/`antigravity` · `gemini-4-hydrogen` | `low` scan · `medium` fallback · `high` judge | Default cross-family judge on GPT/Claude diffs (`high`, 6/6 mutant bench), fast scans, coding/repair fallback |
| **Codex Partner** | `codex` · `gpt-6.3-astra` | `low` scan · `medium` build · `high` tricky/judge/esc (`reasoningEffort`, `serviceTier: "default"`) | Scans/triage (`low`); routine slices, refactors, tests, `REVISE` repairs, build loops, `eyecheck` (`medium`); tricky slices, Gemini-diff `ams-judge`, dense `eyecheck`, `ams-debate`, escalations (`high`) |
| **Claude Partner** | `claude` (`claudeAgent`) · `opus` *(5.5)* | `low` scan · `medium` build · `high` complex/judge/esc (`effort`) | Scans/triage (`low`); routine slices, refactors, `REVISE` repairs, test-running `ams-judge`, `eyecheck`, 2nd/3rd checks (`medium`); complex `ams-debate`, critical judging, arch/bug escalations (`high`) |

- **Codex gotcha:** `gpt-6.3-astra` defaults to `reasoningEffort: "low"`. Always pass effort explicitly; keep `serviceTier: "default"` (never `priority` on $20 Plus).
- **Option keys:** Tern: `effort`; T3 Code: `antigravity`→`thought_level`, `codex`→`reasoningEffort`, `claudeAgent`→`effort`.
- **Neon quota protocol:**
  - **No double-Neon:** use `gemini-4-hydrogen` (`high`) for routine partner-diff judging; reserve fresh `gemini-4-neon` (`high`) judge for high-stakes merges or partner-led threads (1 verdict at the end).
  - **Offload reads & repairs:** delegate multi-file surveys/log triage to `gpt-6.3-astra` (`low`), `opus` (`low`), or `gemini-4-hydrogen` (`low`/`medium`) returning ≤15 lines. Send `REVISE` repairs to `gpt-6.3-astra` (`medium`/`high`), `opus` (`medium`), or `gemini-4-hydrogen` (`medium`).
  - **Turn budget:** aim for ≤4–6 Neon turns/milestone; suggest a fresh thread at ~15–20 turns. For coding-heavy threads, lead with `gpt-6.3-astra` or `opus` (`medium`/`high`), Neon for final verdict.
- **Quota & fallbacks:** Agents can't read Limits tabs — report size (`light`/`moderate`/`heavy`) + est. Neon turns in the dispatch header. Never push Codex onto `xhigh`/`max`/`ultra`/`priority` without asking (reserve Claude `xhigh`/`max` for escalations). If a partner runs low, shift coding to the other (`medium`) or `gemini-4-hydrogen` (`medium`). If a judge provider is down/dry, run a fresh isolated `same-model judge` (never self-review or skip).

## Runtime Lanes
- **Tern (`tern-orchestrator` MCP):** `delegate_spawn`/`delegate_wait`/`delegate_send`/`delegate_stop` (`provider`, `model`, `effort`, `access`, `worktree`), `tern/` worktrees (conductor commits `round N:`). `access="read"` is inspection-only; for test-running `ams-judge`, commit & spawn `access="write", worktree=true` or pass raw test output inline/`cwd`. Concise labels for remote.
- **T3 Code:** `delegate_task` (`target.options`, `serviceTier: "default"`), `t3_thread_*`, `t3/` worktrees.
- **OMP:** direct / MCP delegation when attached.

## Agent Management Science (AMS) rules
Match org structure to the task (ASRI, 2026) — full runbooks in **`ams-debate`** / **`ams-judge`**:
1. **Decoupled explore → coupled build:** in `debate`, A/B `eyecheck`, or stuck bugs, isolate explorers (no peer reading, no lead anchoring). Synthesize preserving disagreements, commit & prune dead ends before building.
2. **Topology** (in dispatch header): `single` (tight/small), `parallel-worktrees` (2–3 independent slices), `staged-pipeline` (`Design → Build → Test` for edge cases/invariants), or `decoupled-explore` (design forks/frontier bugs).
3. **Independent judge + counterfactual:** fresh cross-family judge reads raw diff, reruns decisive checks, tests ≥1 counterfactual (flipped condition/boundary).
4. **Backtrack:** after 2 failures in one approach, revert to last clean commit, challenge a core assumption, hand off to Active Partner Lead.

## Dispatch header
Print before starting delegates, then start immediately (owner says `"wait"` to stop):
```text
✦ Centaur Style · <mode> (<Tern|T3|OMP>, <trigger>)
◈ Lead: <model> (<effort>) — <quota/fit tip> · <size: light|moderate|heavy> · est. Neon turns: <n>
◇ Topology: <single|parallel-worktrees|staged-pipeline|decoupled-explore> · Partner: <active partner>
↳ Delegates (<n>):
  1. <model> (<effort>, worktree|shared): <scope>
✧ Judge: <cross-family judge> (independent diff + counterfactual check)
```
Ask first only for: Codex `xhigh`/`max`/`ultra`/`priority` without headroom, 4+ delegates, or destructive/public actions (force-push, deleting data/branches, public push, release).

## Modes (inferred; `flow:*` overrides optional)
- **`build`**: topology → execute → checks → `ams-judge` + counterfactual → fix real findings yourself.
- **`eyecheck`**: visual (UI/VFX/shaders/HUD/layout) → `$0` `uv run centaur sys1` (`gemma4:12b`) pre-filter, then deterministic screenshots or A/B judged side by side by `gpt-6.3-astra` or `opus` (`medium`/`high`).
- **`debate`**: design fork → `ams-debate` decoupled exploration → tensions + merged plan before coding.
- **`quick`**: small/single-file → do directly, no delegates.
Overrides: `flow:build`, `flow:eyecheck`, `flow:debate`, `flow:quick`, `flow:rsi`.

## Installed global skills
Synced via `uv run centaur sync-skills` to `~/.gemini/config/skills`, `~/.claude/skills`, `~/.agents/skills`, `~/.omp/agent/skills` (if OMP installed):
- **`ams-debate`** — decoupled multi-family exploration & synthesis.
- **`ams-judge`** — cross-family diff/visual audit & counterfactual verification.
- **`harness-rsi`** — Harness² × AMS RSI (`flow:rsi`, `flow:hillclimb`): trace-driven `INV`/`DOM` propose, blind contrastive selection (`KEEP_BASE` valid), git ledger.
- **`workspace-health`** — read-only weekly disk/worktree/git/sync health scorecard & remediation prompts.
- **`socratic-tutor`** *(Jane Street)* — strict Socratic tutoring (`teach me`/`quiz me`/`drill me`).
- **`avoid-ai-writing`** *(Conor Bronsdon)* — prose audit with bundled Node detector.
- **`extract-taste`** *(ibelick)* — extract visual references into a coded canvas.

## Rounds, context, hygiene, and safety
- **Rounds & reverts:** commit approved rounds as `round N: <what changed>` (`t3/` or `tern/` worktrees); commit before risky experiments; restore reverts from git and name the commit. Push at milestones or when asked.
- **Cross-thread context:** catch up via `t3_thread_search`/`t3_thread_read` (T3), `delegate_status` (Tern), `git log`, and private wiki (no `AGENT_HANDOFF` docs unless asked). Suggest a fresh thread (5–10 line summary + commit hash) at ~15–20 turns Neon (~30 partner) or milestones.
- **Memory:** durable standing rules & decisions in git (+ private wiki) and `harness-rsi` hillclimb ledgers; optional local OMP session index via `sharpshooter` (evidence only, git/checkout wins).
- **Delegation & link safety:** briefs must stand alone (paths, goal, taste rules, verify cmd, counterfactual). Commit WIP before worktree delegates, base on active branch. Never recursively delete into symlinks/junctions — unlink non-recursively first.
- **Python:** `uv` only (`uv run`/`uv add`), never global `pip` or conda.
- **Zero-secret hygiene:** never commit raw media dumps, credentials, API keys, or secrets.
