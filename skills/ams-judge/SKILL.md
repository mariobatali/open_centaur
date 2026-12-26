---
name: ams-judge
description: >-
  Run an Agent Management Science (AMS) independent cross-family judge and
  counterfactual verification pass after implementation, refactoring, bugfixing,
  or visual eyecheck. Keeps evaluation separate from generation, reruns decisive
  checks raw, and tests at least one counterfactual to prevent superstitious
  learning and symptom-overfitting.
---

# AMS Independent Judge & Counterfactual Audit

Grounded in Agent Management Science (Lattimer, Chong, Nandi, Shi et al., ASRI 2026):
78% of unchecked candidate edits fail re-evaluation because they overfit the observed
symptom; keeping an independent verifier separate from the builder and running a single
counterfactual cuts undetected wrong edits in half (52.5% → 27.5%).

## When to use
- After any multi-file `build` merge, subtle bugfix, refactor, or optimization.
- After visual/UI/shader work (`eyecheck`), using the model `centaur route eyecheck` gives (`--dense` for a dense screen) after `$0` `centaur sys1` pre-filtering.
- Never skip review and never let the builder self-judge its own work.

## Step 1: Pick the independent judge (cross-family & Neon-quota-safe)
Call `orchestrator_capabilities` once per thread when available (Tern primary; T3 Code secondary). Then let the router pick a fresh judge, with its model, effort, access and quota fallback:

```bash
centaur route judge_static --author <family>   # reads the diff
centaur route judge_test --author <family>     # runs the tests
```

`<family>` is the model family that wrote the change: `anthropic` (Claude), `openai` (GPT) or `gemini`. Without it the route is `BLOCKED`, because the judge could turn out to be the author's own model. Add `--runtime t3` in T3 Code. If every other family is out, `--allow-same-family` permits a fresh, isolated judge of the author's family. If more than one family wrote the change, name the main author and also rule out the others' providers with `--unavailable`.

**Read first, run second.** Start with a `judge_static` review of the diff: it takes minutes. Fix what it finds, then spend one `judge_test` on the fixed version. In a trial on 2026-12-23 (8 bugs hidden in a 200-line change), one judge from each family, at `high`, found all 8 by reading, in about 80 seconds, plus real bugs nobody had planted. A game or a UI still needs the run: reading can't see how it plays.

> **Tern `access="read"` caveat:** In Tern, `access="read"` is for static/diff inspection only across every provider (`agy` plan mode aborts on non-git commands, Claude `dontAsk` denies test/shell runs, and Codex `read-only` blocks temp-file writes). For a test-verifying `ams-judge`, either commit the work and spawn what `centaur route judge_test` gives (`access="write", worktree=true`), or run the decisive checks on the host and supply the raw captured output inline in the prompt (or saved inside the delegate's `cwd`) to the read-only judge.

## Step 2: Brief the judge without anchoring
Every judge delegation brief (`delegate_spawn` / `delegate_wait` in Tern, `delegate_task` in T3 Code) MUST:
1. Give the exact repo path, diff command (`git diff` or commit range), and exact verify/test command.
2. **Exclude the builder's self-congratulatory narrative and the team's `NOTES`.** Give only the objective goal, acceptance criteria, and owner taste rules. In Tern, spawn with `notes="blind"`.
3. Require the judge to:
   - **Read the raw diff** (or raw screenshots) directly,
   - **Rerun the decisive checks raw** (don't trust claimed test results). Start a slow suite once, in the background, and read the diff meanwhile; for counterfactuals run only the tests they touch,
   - **Design and test (or rigorously trace) at least ONE counterfactual:**
     *"Pick one passing case, flip one assumption/input/boundary while holding everything else fixed — does the fix still hold, or did it only accidentally satisfy the observed case?"*
   - Report findings by severity (`blocker` / `real-risk` / `nit`) and end with one verdict: **`PASS`**, **`REVISE`** (specific fixes), or **`BACKTRACK`** (approach is in a bad idea basin; name the broken assumption).

## Step 3: Act on the verdict
- **`PASS`**: summarize the counterfactual verified and hand back to the owner with how to see/hear the result.
- **`REVISE`**:
  - Route routine repairs with `centaur route build`. Escalate with `centaur route complex` for tricky slices, two failed slices, frontier bugs with an unknown cause, or an explicit owner request. Neon can fix a one- or two-line issue in a file it already owns.
  - Re-run checks; only re-judge with a **fresh** judge delegation (`delegate_spawn` in Tern, `delegate_task` in T3 Code) if the repair was substantial (never reuse the old judge via `delegate_send` or `t3_thread_send`).
- **`BACKTRACK`**: revert to the last clean commit, explicitly challenge the named broken assumption, and re-enter exploration (`ams-debate`) or escalate to the Partner named in the dispatch header.
