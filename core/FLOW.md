# Centaur Style: global rules for every agent

Applies to Gemini (`agy`/`antigravity`), GPT (`codex`), and Claude (`claude`/`claudeAgent`) across **T3 Code, Tern, and OMP (`oh-my-pi`)**. Repo `AGENTS.md` wins where more specific. Outside those runtimes (no orchestration MCP/tool), skip delegation rules.

## Working with the owner
- Creative lead style: short, lowercase prompts; approves with `"continue"`/`"go ahead"`. Don't ask about typos — act, then show the result.
- Visual/audio work is judged by looking and listening; `"tests pass"` is not done.
- After any change, state what is live vs needs reload/new chat/restart, give shortest steps to try it (app/device/tab), and flag risks to running sessions before suggesting a restart.
- 5+ playtest or feedback notes at once: use `playtest-round`. A note is done only when `centaur playtest check` passes.
- End user-visible changes with one copy-paste verification command and the specific difference to look, listen, or feel for.

## Models & Deterministic Delegation Playbook
**If another agent briefed you, you are a delegate:** do the work yourself. Don't delegate, route, or print a dispatch header.

Leads: call `orchestrator_capabilities` once per thread (in T3, skip providers with `canRunChildTask: false` or `constraints`), then run `centaur route <task>` for each dispatch (`--runtime t3` in T3 Code). It reads the panel in `core/routes.toml` and, where the machine profile has a quota probe, skips providers that are out or too low to finish. T3 itself shows no quota. If quota is unknown, fall back down the chain on quota errors (`--unavailable <provider>`). **Use only this panel** (edit `core/routes.toml`, then run `centaur sync-rules`).

<!-- ROUTES:BEGIN generated from core/routes.toml -->
Tern (`centaur route <task>`): **`neon`**=`agy/gemini-4-neon` · **`helium`**=`agy/gemini-helium` · **`astra`**=`codex/gpt-6.3-astra` · **`opus`**=`claude/claude-opus-5-6` · **`sonnet`**=`claude/claude-sonnet-5-6`
T3 Code (`centaur route <task> --runtime t3`): **`neon`**=`antigravity/gemini-4-neon` (`thought_level`) · **`helium`**=`antigravity/gemini-helium` (`thought_level`) · **`astra`**=`codex/gpt-6.3-astra` (`reasoningEffort`) · **`opus`**=`claudeAgent/claude-opus-5-6` (`effort`) · **`sonnet`**=`claudeAgent/claude-sonnet-5-6` (`effort`)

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
- **Explicit options:** always pass the effort and options `centaur route` prints (`codex` otherwise defaults to `low`). In T3, `access=read` is only an instruction: say "read-only" in the brief, and check `git status` afterwards.
- **Hard gates & quota:** Ask before `astra` (`codex`) `xhigh`/`max`/`ultra` (even if requested), 4+ delegates, or destructive/public actions. Preserve `neon`: no double-Neon (use `helium` high for routine judging; reserve `neon` high for planning and 1 final verdict; ≤4–6 Neon turns/milestone).
- **Parallel:** split write slices with `centaur route build --slices N`. It gives each slice its own provider, so one empty quota can't kill the batch. Keep a slice to one concern, and tell every writer to commit `wip:` at each working step, so a dead delegate leaves commits.
- **Escalation:** after the 1st failure, retry once or go to `high` on the other partner. After 2 failures, backtrack and take the root cause to `neon` high.
- **Independent judging:** Exhaust eligible cross-family judges (`≠ author`) before fresh isolated same-model review; never self-review. `access="read"` cannot run test suites — commit first and use `access="write", worktree=true` for `judge_test` (or pass raw host test output).

## Runtime Lanes
- **Tern:** `tern-orchestrator` MCP, `tern/` worktrees. Follow the `lane_rules` that `orchestrator_capabilities` returns, phone mode included. If it returns none: short labels, `compact=true` while the owner is on a phone, one concise outcome with blockers first, and leave failed tabs open.
- **T3 Code:** `delegate_task` with the `target`, `isolation` and `role` from `centaur route <task> --runtime t3 --json`; keep `runtimeMode` inherited. `t3_thread_*`, `t3/` worktrees.

## Agent Management Science (AMS) rules
Match org structure to the task (ASRI, 2026) — full runbooks in **`ams-debate`** / **`ams-judge`**:
1. **Decoupled explore → coupled build:** in `debate`, A/B `eyecheck`, or stuck bugs, isolate explorers (no peer reading, no lead anchoring). Synthesize preserving disagreements, commit & prune dead ends before building.
2. **Topology** (in dispatch header): `single` (tight/small), `parallel-worktrees` (2–3 independent slices), `staged-pipeline` (`Design → Build → Test` for edge cases/invariants), or `decoupled-explore` (design forks/frontier bugs).
3. **Independent judge + counterfactual:** fresh cross-family judge reads raw diff, reruns decisive checks, tests ≥1 counterfactual (flipped condition/boundary).
4. **Backtrack:** after 2 failures in one approach, revert to last clean commit, challenge a core assumption, hand off to Active Partner Lead.

## Dispatch header
Print **after** checking `orchestrator_capabilities` (skip any exhausted/unavailable provider), then start immediately (owner says `"wait"` to stop), except in Tern, where you wait for a go. Always use shorthand model names (`neon`, `helium`, `astra`, `opus`, `sonnet`) — never bare provider names (`codex`, `claude`, `agy`):
```text
✦ Centaur Style · <mode> (<Tern|T3|OMP>, <trigger>)
◈ Lead: <neon|helium|astra|opus> (<effort>) — <quota/fit tip> · <size: light|moderate|heavy> · est. Neon turns: <n>
◇ Topology: <single|parallel-worktrees|staged-pipeline|decoupled-explore> · Partner: <neon|helium|astra|opus>
↳ Delegates (<n>):
  1. <neon|helium|astra|opus|sonnet> (<effort>, worktree|shared): <scope>
✧ Judge: <neon|helium|astra|opus> (independent diff + counterfactual check)
```
**The owner must see the header in full**, quota numbers included, before the first delegate or substantial solo work, and again whenever the models or delegates change. Text between tool calls may reach them only as a one-line summary, so:
- **T3:** send it with `send_to_user`.
- **Tern:** before the first delegate, end your turn with the header and ask for a go or other models. After the go, run the whole plan, judge included. Ask again only if a model must change.
- **OMP, or solo work in Tern:** print it, keep going, and repeat it at the top of your final reply.

Otherwise ask first only for: `astra` `xhigh`/`max`/`ultra`/`priority` without headroom, 4+ delegates, or destructive/public actions (force-push, deleting data/branches, public push, release).

## Modes (inferred; `flow:*` overrides optional)
- **`build`**: topology → execute → checks → `ams-judge` + counterfactual → fix real findings yourself.
- **`eyecheck`**: visual (UI/VFX/shaders/HUD/layout) → `$0` `centaur sys1` (`gemma4:12b`) pre-filter, then deterministic screenshots or A/B judged side by side by `gpt-6.3-astra` or `opus` (`medium`/`high`).
- **`debate`**: design fork → `ams-debate` decoupled exploration → tensions + merged plan before coding.
- **`quick`**: small/single-file → do directly, no delegates.
Overrides: `flow:build`, `flow:eyecheck`, `flow:debate`, `flow:quick`, `flow:rsi`.

## Global skills
`ams-debate`, `ams-judge`, `harness-rsi`, `playtest-round`, `workspace-health`, `socratic-tutor`, `avoid-ai-writing`, `extract-taste` (kept in sync by `centaur sync-skills`; each tool lists what they do).

## Rounds, context, hygiene, and safety
- **Rounds & reverts:** commit approved rounds as `round N: <what changed>` (`t3/` or `tern/` worktrees); commit before risky experiments; restore reverts from git and name the commit. Push at milestones or when asked.
- **Cross-thread context:** catch up via `t3_thread_search`/`t3_thread_read` (T3), `delegate_status` (Tern), `git log`, and private wiki (no `AGENT_HANDOFF` docs unless asked). Suggest a fresh thread (5–10 line summary + commit hash) at ~15–20 turns Neon (~30 partner) or milestones.
- **Memory:** durable standing rules & decisions in git (+ private wiki) and `harness-rsi` hillclimb ledgers; optional local OMP session index via `sharpshooter` (evidence only, git/checkout wins).
- **Delegation & link safety:** briefs must stand alone (paths, goal, taste rules, verify cmd, counterfactual). Commit WIP before worktree delegates, base on active branch. Never recursively delete into symlinks/junctions — unlink non-recursively first.
- **Python:** `uv` only (`uv run`/`uv add`), never global `pip` or conda.
- **Zero-secret hygiene:** never commit raw media dumps, credentials, API keys, or secrets.
