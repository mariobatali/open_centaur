# Sessions (Tern plugin)

A **Session Manager** inside Tern (desktop and phone) for live agents,
context/token usage, and scheduling or auto-continuing sessions that run out of
quota mid-turn.

## What it shows
- **Live Quota Strip** at the top: Claude, Codex, and Gemini 5h/7d usage and
  reset times read from the Usage Limits plugin (`../limits`), with
  **Refresh** and **Usage ›** jumping straight to the full page.
- **Ongoing Agent Cards** sorted **Needs you → Out of quota → Working → Done**:
  - Shorthand model name (`astra`, `opus`, `neon`, `helium`),
    working repo, state, and age.
  - Context window % / tokens and turn counts (from local Codex/Claude session
    logs, `tern_orchestrator` delegate state, and native `omp` transcripts —
    read-only, zero credentials, zero network).
  - Tap a card (or press `1`–`9` on desktop) to jump to that agent's tab.

## Pinned pages

The window half keeps the plugin pages on top of the tab list: Sessions, Usage Limits, Usage History. The
order is the `PINNED` list in `window.luau`. A page in a split tab is left where it is, and nothing is
reopened. It also names these tabs (`NAMES`). Tern picks a tab's icon from the page's own title and gives
plugins none, so each page is titled after a program whose icon fits: `htop`, `k9s`, `btop`. A name you
type yourself stays. It needs a Tern window open on the PC; the phone shows the same order.

Your own plugin's page can join them: write `plugin-data/inbox/pages/<id>.json` with
`{ "block": "<plugin>.<block>", "name": "<tab name>" }`. It goes below the three, within 10 seconds.

## Mid-turn quota recovery & scheduling
- Detects usage/weekly/5h/rate-limit errors at the head **or** tail of an
  agent's last message (and in `delivery_error`), even when quota runs out
  mid-turn after partial output.
- **Manual arming by default:** Out-of-quota cards show **Resume at reset**
  (sends `continue` 90 s after the provider's future reset time) and **Resume
  now**; any waiting or idle session can also be resumed with **Continue**,
  **At reset**, or **In 30m**.
- **Auto-continue: off / on** toggle in the footer (and palette:
  **Session Manager: Toggle Auto-continue on quota reset**): when turned on,
  a chat that stopped on its CLI's own quota error is sent `continue` 90 s after the
  reset. It is strict, because it types into chats by itself:
  - The error must be the chat's whole last message, in that CLI's own words, and the
    time in it must match a window the usage reading shows as used up. If they don't
    match, nothing is sent.
  - Everything is checked again right before sending. Moving the chat on yourself,
    cancelling, or switching the toggle off drops the resume.
  - Each stop is resumed once.
  - Claude and Codex chats only. Gemini's error wording isn't known yet, and delegate
    tabs are left to their lead.
- Schedule persists in `plugin-data/inbox/resume.json` and runs while the
  desktop Tern window is open.
- A file in `plugin-data/inbox/requests/` can ask for a new agent, but only in the folder
  that holds this repo's checkout.

Tests: `node test.mjs` (needs the `luau` runner on PATH, or its path in `LUAU`).

Install: `tern plugin link <this repo>\tern-plugins\sessions`
Open: palette › **Session Manager: Open Sessions**, or run `open-inbox.ps1`.
Keys (desktop): `1`–`9` jump to that session, `r` refreshes.
