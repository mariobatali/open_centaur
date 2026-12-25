# Centaur Orchestration Playbook

Practical patterns for running the **strict 5-model, 3-family panel** — **Google Pro (Antigravity: `gemini-4-neon` + `gemini-helium`)**, **ChatGPT Plus (Codex: `gpt-6.3-astra`)**, and **Claude Pro (`opus` + `sonnet` 5.6)** — across **Tern**, **Windows T3 Code**, and **Linux OMP (`oh-my-pi`)**, grounded in **Agent Management Science (AMS)**. The rules agents follow live in [`core/FLOW.md`](../core/FLOW.md); this page is for you.

## 1. 5-Model Effort-Tiered Panel & Quota Preservation
Stick strictly to `gemini-4-neon`, `gemini-helium`, `gpt-6.3-astra`, and Claude `opus` / `sonnet` (5.6) — vary **effort** (`low` / `medium` / `high`) by task instead of switching models. Use `gemini-4-neon (high)` as a thin conductor (4–6 turns per milestone). Delegate verbose scans and trace triage at `low` (`sonnet`, `gpt-6.3-astra`, or `gemini-helium`). Route routine coding, `REVISE` repairs, and standard `eyecheck` to `gpt-6.3-astra (medium)` or `opus (medium)` (with `gemini-helium (medium)` as fallback). Escalate to `high` (`gpt-6.3-astra` or `opus`) for tricky slices, complex `ams-debate`, dense `eyecheck`, and cross-family judging of Gemini diffs. Use `gemini-helium (high)` as the default cross-family judge on GPT/Claude diffs to save Neon quota. [Centaur Orchestration](../core/FLOW.md)

## 2. Agent Management Science (AMS) topologies
Instead of forcing every task through one rigid pattern, the lead declares a **Topology** in the `✦ Centaur Orchestration` dispatch header based on coupling and risk:

| Topology | When to use | Why (AMS finding) |
|---|---|---|
| `single` | Small tweaks, tightly coupled shared state, straightforward fixes | Flat tight loops beat over-splitting when information exchange is high |
| `parallel-worktrees` | 2–3 cleanly separable slices | Decoupled teams avoid interference on independent subtasks |
| `staged-pipeline` (`Design → Build → Test`) | Edge-case bugs, subtle regressions, high-stakes invariants | Separating test/spec from implementation prevents self-confirming checks |
| `decoupled-explore` | Design forks, A/B `eyecheck`, hard frontier bugs | Private independent passes prevent groupthink; synthesize while preserving disagreements, then commit & prune context |

Every non-trivial change finishes with an **independent cross-family judge** that reads the raw diff, reruns decisive checks, and tests at least **one counterfactual** so fixes don't merely overfit the single observed symptom.

## 3. Global skills (all providers + OMP)
Managed via [`core/skills.json`](../core/skills.json) and linked with `uv run centaur sync-skills`:
- **`ams-debate`** *(local)* — decoupled multi-family exploration, tension-preserving synthesis, and pruned spec handoff.
- **`ams-judge`** *(local)* — independent cross-family diff/visual verification + mandatory counterfactual test (`PASS / REVISE / BACKTRACK`).
- **`harness-rsi`** *(local)* — Harness² × AMS recursive self-improvement (`flow:rsi`, `flow:hillclimb`).
- **`playtest-round`** *(local)* — turns five or more playtest notes into a checked list; a note is done only when `centaur playtest check` passes.
- **`workspace-health`** *(local)* — read-only weekly workspace health, disk headroom, worktree/cache, and git hygiene scorecard.
- **`socratic-tutor`** *(Jane Street)* — say `"teach me <topic>"`, `"quiz me on <topic>"`, or `"drill me on <topic>"`.
- **`avoid-ai-writing`** *(Conor Bronsdon)* — say `"clean up AI writing"`, `"audit for AI tells"`, or `"remove AI-isms"`.
- **`extract-taste`** *(ibelick)* — extracts palette, typography, and components from visual references into a coded canvas.

## 4. Visual aesthetic (Custom T3 theme)
T3 Code supports custom themes (placed in `<profile>/theme/`) paired with compact celestial `✦ / ◈ / ◇ / ↳ / ✧` dispatch headers.

## 5. How to talk to it
- **Just describe what you want.** The lead picks the mode + AMS topology and prints the `✦ Centaur Orchestration` header before starting. Say **"wait"** to stop it.
- **Optional overrides:** `flow:quick`, `flow:debate`, `flow:build`, `flow:eyecheck`, `flow:rsi`.

## 6. Project memory

Memory is git-only. Keep durable taste rules, lessons, and decisions in the target repo's `AGENTS.md` and commit history. Catch up with `centaur brief "<keywords>"`, then `t3_thread_search`/`t3_thread_read` (T3), `delegate_status` (Tern) and `git log` for details. Read the repo's `harness-rsi` ledger before a hillclimb round.
