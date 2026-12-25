# Hidden-bug trial

Eight bugs in a 200-line change, found by reading only. One run each, so this doesn't rank models that
all score full marks; it shows what a reading review can and can't be trusted with.

| Date | Reviewer | Found | False alarms | Time | Input tokens (cached) |
|---|---|---|---|---|---|
| 2026-12-23 | `gpt-6.3-astra` high | 8/8 | 0 | 92 s | 646k (585k) |
| 2026-12-23 | `claude-opus-5-6` high | 8/8 | 0 | 73 s | 189k (102k) |
| 2026-12-23 | `gemini-helium` high | 8/8 | 0 | 80 s | 193k (119k) |

All three also found real defects in the original change, fixed in `c179c0f`: an unreadable folder could
cost an outcome already known, and a record that wasn't an object could stop every spawn.

All full marks means the trial is too easy to separate them. Before using it to choose a judge, add
harder bugs: ones that need two files or an unusual order of events to see.
