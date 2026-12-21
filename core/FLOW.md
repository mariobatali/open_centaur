# Centaur Style: global rules for every agent

Applies to Gemini (`agy`/`antigravity`), GPT (`codex`), and Claude (`claude`/`claudeAgent`) across **T3 Code, Tern, and OMP (`oh-my-pi`)**. Repo `AGENTS.md` wins where more specific. Outside those runtimes (no orchestration MCP/tool), skip delegation rules.

## Working with the owner
- Creative lead style: short, lowercase prompts; approves with `"continue"`/`"go ahead"`. Don't ask about typos — act, then show the result.
- Visual/audio work is judged by looking and listening; `"tests pass"` is not done.
- After any change, state what is live vs needs reload/new chat/restart, give shortest steps to try it (app/device/tab), and flag risks to running sessions before suggesting a restart.
- End user-visible changes with one copy-paste verification command and the specific difference to look, listen, or feel for.

## Models & Deterministic Delegation Playbook
Call `orchestrator_capabilities` once per thread **before** printing the dispatch header or spawning. In Tern, check `available`/`quota_exhausted`/`unavailable_providers`; in T3 Code, check `canRunChildTask`/`constraints` (fall back on quota errors). Never list or spawn an unavailable/exhausted provider (pass `--unavailable` and fall back down the route chain). **Use ONLY the active panel in `core/routes.toml`** (edit there, then run `uv run centaur sync-rules`).

<!-- ROUTES:BEGIN generated from core/routes.toml -->
Registry (`core/routes.toml` · `uv run centaur route <task>`): **`neon`**=`agy/gemini-4-neon` · **`helium`**=`agy/gemini-helium` · **`astra`**=`codex/gpt-6.3-astra` · **`opus`**=`claude/claude-opus-5-6` · **`sonnet`**=`claude/claude-sonnet-5-6`
T3 Code (`--runtime t3` · `delegate_task`): **`neon`**=`antigravity/gemini-4-neon` (`thought_level`) · **`helium`**=`antigravity/gemini-helium` (`thought_level`) · **`astra`**=`codex/gpt-6.3-astra` (`reasoningEffort`) · **`opus`**=`claudeAgent/claude-opus-5-6` (`effort`) · **`sonnet`**=`claudeAgent/claude-sonnet-5-6` (`effort`)

| Task | Primary → fallback | Access / WT |
|---|---|---|
| **quick** — Trivial lookup / 1-line edit | Lead directly (no delegate) | — |
| **scan** — Repo scan / logs / survey (<=15 lines) | `sonnet` low → `astra` low → `helium` low | `read` / `false` |
| **plan** — Architecture / multi-slice plan / ambiguous intent | `neon` high → `opus` high → `astra` high | `read` / `false` |
| **build** — Routine build / tests / REVISE repair | `astra` medium → `opus` medium → `helium` medium | `write` / `true` |
| **complex** — Tricky bug / dense refactor / escalation | `opus` high → `astra` high → `helium` high | `write` / `true` |
| **debate** — Decoupled exploration (`ams-debate`) | Isolated `astra` high + `opus` high, synth `neon` high | `read` / `false` |
| **eyecheck** — Visual / UI / prose critique (after `$0` `sys1`) | `astra` medium → `opus` medium *(`high` dense)* | `read` / `false` |
| **judge_static** — Static diff `ams-judge` (no tests) | `helium` high → `astra` high → `opus` high *(≠ author)* | `read` / `false` |
| **judge_test** — Test-running `ams-judge` + counterfactual | `opus` medium → `astra` high → `helium` high *(≠ author)* | `write` / `true` |
| **verdict** — High-stakes merge / final verdict (once) | `neon` high → `opus` high → `astra` high *(≠ author)* | `read` / `false` |
<!-- ROUTES:END -->

- **Precedence:** `Safety/Quota Gates` → `Repo AGENTS.md override` → `Task row above` → **ambiguous/mixed intent defaults to `plan` (`neon` high)**.
- **Explicit options:** Always pass effort explicitly (`codex` defaults to `low`; keep `serviceTier: "default"`). Tern uses `effort`; T3 uses `target.options` keys from the T3 line above.
- **Hard gates & quota:** Ask before `astra` (`codex`) `xhigh`/`max`/`ultra` (even if requested), 4+ delegates, or destructive/public actions. Preserve `neon`: no double-Neon (use `helium` high for routine judging; reserve `neon` high for planning and 1 final verdict; ≤4–6 Neon turns/milestone).
- **Parallel & escalation:** Split parallel slices across families (`astra` medium + `opus` medium, `worktree: true`). After 1st failure, retry once or escalate to `high` on the other partner; after 2 failures, backtrack and escalate root-cause to `neon` high.
- **Independent judging:** Exhaust eligible cross-family judges (`≠ author`) before fresh isolated same-model review; never self-review. `access="read"` cannot run test suites — commit first and use `access="write", worktree=true` for `judge_test` (or pass raw host test output).

## Runtime Lanes
- **Tern (`tern-orchestrator` MCP):** `delegate_spawn`/`delegate_wait`/`delegate_send`/`delegate_stop` (`provider`, `model`, `effort`, `access`, `worktree`), `tern/` worktrees (conductor commits `round N:`). Concise labels for remote.
- **Tern mobile:** On phone/mobile mode, keep on until switched back: use `compact=true` on spawn/wait/status/send; give each delegate a distinct verb-first label (≤24 chars); wait for related jobs together; report one concise outcome (blockers first, then changes + verification; skip repeated progress/raw output); check full status before acting on partial results; leave failed tabs open.
- **T3 Code:** `delegate_task` (`uv run centaur route <task> --runtime t3` → `target`, `isolation: "worktree"|"shared"`, `role`; keep `runtimeMode` inherited), `t3_thread_*`, `t3/` worktrees.
- **OMP:** direct / MCP delegation when attached.

## Agent Management Science (AMS) rules
Match org structure to the task (ASRI, 2026) — full runbooks in **`ams-debate`** / **`ams-judge`**:
1. **Decoupled explore → coupled build:** in `debate`, A/B `eyecheck`, or stuck bugs, isolate explorers (no peer reading, no lead anchoring). Synthesize preserving disagreements, commit & prune dead ends before building.
2. **Topology** (in dispatch header): `single` (tight/small), `parallel-worktrees` (2–3 independent slices), `staged-pipeline` (`Design → Build → Test` for edge cases/invariants), or `decoupled-explore` (design forks/frontier bugs).
3. **Independent judge + counterfactual:** fresh cross-family judge reads raw diff, reruns decisive checks, tests ≥1 counterfactual (flipped condition/boundary).
4. **Backtrack:** after 2 failures in one approach, revert to last clean commit, challenge a core assumption, hand off to Active Partner Lead.

## Dispatch header
Print **after** checking `orchestrator_capabilities` (skip any exhausted/unavailable provider), then start immediately (owner says `"wait"` to stop). Always use shorthand model names (`neon`, `helium`, `astra`, `opus`, `sonnet`) — never bare provider names (`codex`, `claude`, `agy`):
```text
✦ Centaur Style · <mode> (<Tern|T3|OMP>, <trigger>)
◈ Lead: <neon|helium|astra|opus> (<effort>) — <quota/fit tip> · <size: light|moderate|heavy> · est. Neon turns: <n>
◇ Topology: <single|parallel-worktrees|staged-pipeline|decoupled-explore> · Partner: <neon|helium|astra|opus>
↳ Delegates (<n>):
  1. <neon|helium|astra|opus> (<effort>, worktree|shared): <scope>
✧ Judge: <neon|helium|astra|opus> (independent diff + counterfactual check)
```
Ask first only for: `astra` `xhigh`/`max`/`ultra`/`priority` without headroom, 4+ delegates, or destructive/public actions (force-push, deleting data/branches, public push, release).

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
