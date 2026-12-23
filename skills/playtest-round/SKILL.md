---
name: playtest-round
description: >-
  Turn the owner's playtest or feedback notes into a checked list, so every note
  ends as done with a clip, the owner's call, or plainly not started. Use when a
  message holds three or more separate notes on a game, app, site, video or track
  ("round 6 notes", "played it, heres what i found"), when continuing such a
  round, or when the owner asks what changed, what's left or what to check.
---

# Playtest round

The owner writes notes in any shape. Never ask them to reformat. The list is your job, and a script
checks it, because "all done" from an agent (you included) is not evidence.

## 1. Start the list
Save the message word for word to a scratch file, then, before any work:

```text
centaur playtest new docs/playtests/2026-12-23-round-6.md --title "Playtest notes: round 6" --notes <scratch file> --test "<the repo's check command>" --keep-out "native/target" "dist"
```

If the repo already keeps such lists somewhere, put it there. Take `--test` and `--keep-out` from the
repo's `AGENTS.md`. Then fill the table, one row per separate ask, in the owner's own words. Split
"shorter and less bright" if the two parts can be finished separately. A question or a vague wish is
a row too. Commit the list.

| Status | Needs |
|---|---|
| `done` | A commit from this round, and a clip, screenshot or sound file made this round. If there is nothing to see or hear: `none: <why>` |
| `your call: <A or B>` | The choice, short enough to answer with one letter |
| `in progress`, `not started` | Nothing |
| `skipped: <why>` | The reason |

## 2. Work through it
- Do the clear notes first. Collect the `your call` ones instead of stopping at each.
- Capture the clip when you finish the item, while the build is right. Show the moment the note is about.
- Delegates get their rows pasted into the brief. **Only the lead edits the list**, after looking at
  the delegate's diff and clip.

## 3. Prove it
```text
centaur playtest check docs/playtests/2026-12-23-round-6.md
```

It confirms the commits and files exist and belong to this round, nothing off-limits changed, and the
tests pass. A `FAIL` means the note isn't done: fix the work or change its status, never the check.
It can't tell whether a clip shows the right thing, so open each one yourself and say what you saw.

## 4. Report
Keep the notes' order and numbers, so the owner can answer "3 is still off". Lead with what they need
to do:

```text
12 done, 2 need you, 1 not started

Your call
  2. enemy speed: A 1.2x or B 1.5x

Check these
  1. shield sound, less chime more sub: listen for the low hit at the break -> <clip>

Not started
  7. menu glow

Try it: <one copy-paste command>
```

Notes that come back next round go in a new list. Copy over whatever is still open.
