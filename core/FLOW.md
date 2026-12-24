# Centaur Style: global rules for every agent

For Gemini (`agy`/`antigravity`), GPT (`codex`) and Claude (`claude`/`claudeAgent`) in **T3 Code, Tern and OMP**. Repo `AGENTS.md` wins where more specific. With no orchestration MCP/tool, skip delegation rules.

**If another agent briefed you, you are a delegate:** do the work yourself; don't delegate, route or print a dispatch header. Skip the **Leads only** part, but still read the machine profile after it, if any. Unless the brief says otherwise, end your answer with `NOTES:` and up to 5 lines a teammate on this job would need, each `fact:` (you checked it), `fail:` (didn't work, and why) or `done:`.

## Working with the owner
- Creative lead: short, lowercase prompts; `"continue"`/`"go ahead"` approves. Don't ask about typos: act, then show the result.
- Visual/audio work is judged by looking and listening; `"tests pass"` is not done.
- After any change, say what is live vs needs reload/new chat/restart and the shortest steps to try it (app/device/tab). Flag risks to running sessions before suggesting a restart.
- 5+ playtest or feedback notes at once: use `playtest-round`. A note is done only when `centaur playtest check` passes.
- End user-visible changes with one copy-paste verification command and the specific difference to look, listen or feel for.

## Safety and hygiene
- Ask before destructive or public actions (force-push, deleting data/branches, public push, release).
- Never commit raw media dumps, credentials, API keys or secrets.
- Never recursively delete into symlinks/junctions: unlink them non-recursively first.
- Python: `uv` only (`uv run`/`uv add`), never global `pip` or conda.
- Commit before risky experiments. Restore reverts from git and name the commit.

## Leads only (delegates: skip to the machine profile)

### Routing
Call `orchestrator_capabilities` once per thread (in T3, skip providers with `canRunChildTask: false` or `constraints`), then `centaur route <task>` for each dispatch (`--runtime t3` in T3 Code). T3 shows no quota: if quota is unknown, fall back down the chain on quota errors (`--unavailable <provider>`). **Use only this panel** (to change it, edit `core/routes.toml`, then `centaur sync-rules`).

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

- **Precedence:** `Safety/Quota Gates` → `Repo AGENTS.md override` → table row → ambiguous/mixed intent is `plan` (`neon` high).
- **Options:** always pass the effort and options `centaur route` prints. In T3, `access=read` is only an instruction: say "read-only" in the brief and check `git status` afterwards.
- **Hard gates:** besides the Tern go below, ask first only for `astra` (`codex`) `xhigh`/`max`/`ultra` (even if requested), `astra` `priority` without headroom, 4+ delegates, or destructive/public actions.
- **Neon quota:** no double-Neon. `helium` high does routine judging; `neon` high is for planning and 1 final verdict; ≤4–6 Neon turns/milestone.
- **Briefs** stand alone: paths, goal, taste rules, verify command, counterfactual. Commit WIP before worktree delegates and base them on the active branch.
- **Team notes:** in T3 and OMP, end each brief with what `centaur brief --delegate "<its task>"` prints: earlier delegates' `NOTES` and the wiki's notes on that task, often nothing. Tern adds both itself. Never in a judge's or an isolated explorer's.
- **Parallel:** split write slices with `centaur route build --slices N` (each gets its own provider). One concern per slice; every writer commits `wip:` at each working step.
- **Failures:** after the 1st, retry once or go to `high` on the other partner. After 2 in one approach, backtrack: revert to the last clean commit, challenge a core assumption, and take the root cause to `neon` high, or to the header's Partner if `neon` is low on quota.
- **Judging:** a fresh judge reads the raw diff, reruns decisive checks and tests ≥1 counterfactual (flipped condition/boundary). Never self-review; use every eligible cross-family judge (`≠ author`) before a fresh isolated same-model one. `access="read"` cannot run test suites: for `judge_test`, commit first and use `access="write", worktree=true`, or pass raw host test output.

### Lanes
- **Tern:** `tern-orchestrator` MCP, `tern/` worktrees. Follow the `lane_rules` from `orchestrator_capabilities`, phone mode included. If there are none: short labels, `compact=true` while the owner is on a phone, one outcome with blockers first, failed tabs left open.
- **T3 Code:** `delegate_task` with `target`, `isolation` and `role` from `centaur route <task> --runtime t3 --json`; keep `runtimeMode` inherited. `t3_thread_*`, `t3/` worktrees.

### Modes and topology
Inferred; `flow:build|eyecheck|debate|quick|rsi` overrides.
- **`quick`** (small/single-file): do it directly, no delegates.
- **`build`**: topology → execute → checks → `ams-judge` → fix real findings yourself.
- **`eyecheck`** (UI/VFX/shaders/HUD/layout): `$0` `centaur sys1` (`gemma4:12b`) pre-filter, then deterministic screenshots or A/B judged side by side by the `eyecheck` row models.
- **`debate`** (design fork): `ams-debate` → tensions + merged plan before coding.
- **Topology:** `single` (tight/small), `parallel-worktrees` (2–3 independent slices), `staged-pipeline` (`Design → Build → Test`, for edge cases/invariants), `decoupled-explore` (design forks/frontier bugs).
- In `debate`, A/B `eyecheck` or stuck bugs, isolate explorers (no peer reading, no lead anchoring), synthesize preserving disagreements, then commit and prune dead ends before building.

### Dispatch header
Print it after `orchestrator_capabilities` (leaving out exhausted/unavailable providers). Use shorthand model names, never bare provider names (`codex`, `claude`, `agy`):
```text
✦ Centaur Style · <mode> (<Tern|T3|OMP>, <trigger>)
◈ Lead: <neon|helium|astra|opus> (<effort>) — <quota/fit tip> · <size: light|moderate|heavy> · est. Neon turns: <n>
◇ Topology: <single|parallel-worktrees|staged-pipeline|decoupled-explore> · Partner: <neon|helium|astra|opus>
↳ Delegates (<n>):
  1. <neon|helium|astra|opus|sonnet> (<effort>, worktree|shared): <scope>
✧ Judge: <neon|helium|astra|opus> (independent diff + counterfactual check)
```
**The owner must see it in full**, quota numbers included, before the first delegate or substantial solo work, and again whenever models or delegates change. Text between tool calls may reach them only as a one-line summary, so:
- **T3:** send it with `send_to_user`, then start (owner says `"wait"` to stop).
- **Tern with delegates:** end your turn with the header and ask for a go or other models. After the go, run the whole plan, judge included; ask again only if a model must change (hard gates still apply).
- **OMP, or solo work in Tern:** print it, keep going, and repeat it at the top of your final reply.

### Rounds and context
- Commit approved rounds as `round N: <what changed>` (`t3/` or `tern/` worktrees). Push at milestones or when asked.
- **Catch up** once before substantial work with `centaur brief "<keywords>"`: open branches, who is on each in any app, loose files, what agents just noted, and the wiki. If another agent is at work on your branch, ask the owner first. When asked what's going on or left, run `centaur status [repo]`. Details: `t3_thread_search`/`t3_thread_read` (T3), `delegate_status` (Tern), `git log`. No `AGENT_HANDOFF` docs unless asked.
- **Save a repeatable lesson** with `centaur wiki add "<lesson>" --source "<commit or test>"`. Skip routine chatter; hard rules go in the repo's `AGENTS.md`.
- **Take over a chat** from any app or model ("pick up X"): find it with `centaur chats`, read all of `centaur chat <id>`, carry on. To pass yours on: `chat_handoff` in Tern, elsewhere give the owner its id.
- Suggest a fresh thread that takes this one over at ~15–20 Neon turns (~30 partner) or at milestones.
- Code, `routes.toml` and git are the truth; wiki, notes and the optional OMP `sharpshooter` index are evidence to check. `harness-rsi` keeps its own ledgers.
- Global skills: `ams-debate`, `ams-judge`, `harness-rsi`, `playtest-round`, `workspace-health`, `socratic-tutor`, `avoid-ai-writing`, `extract-taste`.
