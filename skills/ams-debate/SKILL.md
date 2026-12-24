---
name: ams-debate
description: >-
  Run an Agent Management Science (AMS) decoupled multi-family exploration and
  synthesis workflow when facing an architecture fork, design tradeoff, visual
  A/B ideation, or stuck frontier bug. Prevents groupthink by keeping explorers
  isolated until synthesis, preserving explicit disagreements, and committing
  only a pruned spec before implementation.
---

# AMS Decoupled Debate & Exploration

Grounded in Agent Management Science (Lattimer, Chong, Nandi, Shi et al., ASRI 2026):
peer reading during exploration triples shared wrong answers (11% → 33%). Isolate
exploration first, preserve real disagreements, then commit & prune context before
handing a clean spec to builders.

## When to use
- Architecture or design forks with non-obvious tradeoffs (`flow:debate`, or inferred `debate`).
- Visual / creative A/B ideation (`eyecheck`) where premature convergence kills strong directions.
- Frontier or unknown-cause bugs after 2 failed attempts in one idea basin (backtrack + devil's advocacy).

Do **not** use for straightforward single-file tasks or clear implementation slices.

## Step 1: Check live providers & choose the explorer panel
Call `orchestrator_capabilities` once per thread if available (Tern & T3 Code), and resolve model IDs and required options/efforts from the **Models table in `core/FLOW.md`** (never hardcode stale model IDs here):
- **Standard:** the two isolated explorers of the `debate` row (`centaur route debate`), from two families; its synthesizer merges them. A lead that is one of the two writes its own position first and spawns only the other.
- **Bonus 3-family panel** *(when two partner families are live alongside the Anchor)*: a third isolated explorer from the remaining family.
- Never exceed 3 delegates without asking the owner first.

## Step 2: Issue strictly isolated briefs (anti-groupthink & context-lean)
Start partner delegates in parallel (`delegate_spawn` with `notes="blind"` in Tern, then wait for all of them as its `lane_rules` say; `delegate_task` with `mode: "async"` in T3 Code). Every brief MUST:
1. State the exact problem, constraints, relevant file paths, and owner taste rules.
2. **Omit the lead's preferred hypothesis and every other explorer's draft or `NOTES`** — zero anchoring, zero peer reading.
3. Require each explorer to:
   - propose 2 genuinely distinct approaches (not minor tweaks of one idea),
   - apply **devil's advocacy** to its own favorite (what breaks it / what assumption could be false),
   - name one decisive test or counterfactual that would separate the competing approaches,
   - **keep its reply concise (≤ 40 lines)** so it never bloats a Neon lead's context window.

If the lead also drafts a position, write a crisp ≤ 10-line summary **before** reading the delegates' replies so the lead doesn't retroactively conform. To preserve Neon quota, stay at two explorers unless the owner wants the bonus panel.

## Step 3: Synthesize while preserving tensions
Once all independent passes return:
1. **Do not smooth over disagreements.** Build a compact comparison table listing:
   - Consensus points (independently reached by 2+ families — high confidence),
   - Explicit tensions / disagreements (who recommends what, and what assumption each side depends on),
   - Decisive counterfactual / tie-breaker check.
2. Propose one recommended path with clear tradeoff ownership.
3. Wait for owner approval (`"go ahead"` / choice) before coding.

## Step 4: Commit & prune context before execution
When moving from debate to `build`:
- Pass builders **only the winning spec, exact file paths, constraints, and verification command**.
- **Prune** the dead-end alternatives and back-and-forth debate history so executors stay focused in a clean context window.
