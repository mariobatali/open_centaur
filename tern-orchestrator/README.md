# tern_orchestrator

A small stdio MCP server that lets Claude, Codex and Antigravity (`agy`) chats in Tern hand work
to each other. Each delegate is the stock CLI running headlessly in Tern, under the login it
already has.

| Tool | Does |
|---|---|
| `orchestrator_capabilities` | Logins, models, effort levels, defaults, agy quota. Uses no model quota. |
| `delegate_spawn` | Starts a delegate in the background and returns its id at once. |
| `delegate_wait` | Waits for one or more (`wait_for`: `all` or `any`). Running out of time stops nothing. |
| `delegate_status` | One delegate in full, or the 20 most recent. |
| `delegate_send` | Follow-up in the same session, once the turn has ended. Reuses the open tab (or opens a new one if closed). |
| `delegate_stop` | Stops the CLI and everything it started. `close_tab` tidies up. |
| `chat_handoff` | Moves a whole chat to another lead, in a new tab. |

## Waking the lead

`delegate_wait` keeps the lead's turn open. `delegate_spawn` and `delegate_send` also return a
`wait_command`: a shell line (`tern-orch wait ID...`) that ends when all of those delegates have
finished or one goes wrong. A Claude or Gemini lead runs it as a background command and ends its
turn; both CLIs resume an idle chat when a background command ends, so nothing is typed into the
chat. Codex has no such wake-up and keeps `delegate_wait`. Closing the lead's chat ends the wait,
never the delegates.

## Moving a chat to another lead

The owner says "continue this in gpt", from the desk or a phone, and the lead calls `chat_handoff`. A new tab opens
in which that model is told to read the conversation, the state of the files and the old lead's note, and to answer
the owner's next message. The old chat stays open as a card under the new
tab, which counts it as `↩1`. The new lead starts in its app's auto mode, so it doesn't
ask about every step. It asks for quota first, so a chat isn't moved to a model that can't run.

`centaur chat` makes the record from what the app itself saved. That is also the way in when the old lead can't
help, because it ran out of quota or the chat lives in T3 Code or OMP: ask any lead to pick that chat up.

The files are in `<workspace>/.tern_handoffs` (beside `open_centaur`; `TERN_ORCH_HANDOFFS` moves them), and a handoff deletes those older than a week.
They hold chat text without the keys, so keep them out of git. A chat is recognised by the note its lead just wrote, or
by the app's own id while it is active. If neither settles it, the tool asks for the id instead of guessing.

## Notes between delegates

Delegates spawned from the same lead tab in the same repo share what they learned automatically —
keyed by git repo (or folder) with **zero setup** (no `machine.json` registration needed), so the
second delegate doesn't repeat the first one's dead end. Each is asked to end its answer with a few
typed lines (`fact:`, `fail:`, `done:`), and the next one gets them with its brief, as evidence to
check. A follow-up gets only what is new since its last turn. Notes go no further than 12 hours, 5
lines per answer and 12 lines per brief, and are read back from the saved answers, so nothing else
is stored.

`delegate_spawn(notes=...)`: `share` (default) reads and leaves notes. `blind` leaves them but never
reads them: use it for judges and for explorers that must not influence each other. `off` does
neither. Replies show how many lines were passed on as `team_notes`.

A delegate that shares also gets what earlier work learned about its task: up to three notes from the
private wiki that are clearly about it, and what agents in T3 Code and OMP noted on the same repo in the
last 12 hours. `centaur brief --delegate` finds them (`recall.py`), and replies count them as
`earlier_notes`. Most briefs match nothing. Without `centaur`, or if it takes over 8 seconds, the
delegate starts without them.

The other way round, `tern-orch agents --json` tells `centaur status` and `centaur brief` which
delegates are at work, where, and what they noted, so leads in T3 and OMP see them.

## Limits on a delegate

- `delegate_spawn` refuses a provider whose quota is used up, and an effort listed under
  `confirm_efforts` in `core/routes.toml` unless `confirm_effort: true` says the owner approved it.
- A turn that runs longer than an hour is stopped and reported as failed; `delegate_send` can resume
  it. Set `TERN_ORCH_WALL_TIMEOUT_S` (seconds) where Tern starts to change that.
- `tern-orch quota --json` gives each provider a `reason`: `ok`, `exhausted`, `no_login` or
  `probe_failed`. It always exits 0. `centaur route` doesn't cache the last two, which may only be
  true of the sandboxed shell that asked.

## Compact mode for phones

Ask the lead to use compact mode for mobile delegates. The MCP client can set
`compact: true` independently on three calls.

- `delegate_spawn` shortens the tab label and activity line, simplifies the status bar,
  and folds long briefs and file lists in Tern. Tap a folded heading for details.
  Follow-up turns in that tab keep the layout. Both desktop and phone see the same tab.
- `delegate_wait` and `delegate_status` return previews with up to 240 characters each
  for the answer and error, plus available change totals and denial counts. This
  uses the original output without another model call. A preview can omit important
  details. Check the full answer before acting on it.
- Call `delegate_status` with the delegate ID and omit `compact` for the usual result,
  including the turn folder. Its `result.json` contains the complete saved output.

Existing calls default to the full layout and results. A new MCP server process
loads the new options. No plugin update or session daemon restart is required.

## Delegates as cards in Tern (companion plugin)

With the bundled window plugin, a delegate doesn't add a tab. It opens as a card in Tern's own
**Parked panes**, and the title of the chat that started it counts its cards: `●3 ✗1  my chat` is
three working and one failed. **Ctrl+Shift+↑** opens the cards, sorted into needs you, done, failed,
working and idle; Enter puts the selected one beside the chat. A phone lists them under **Parked for
later**. The palette command **Toggle delegates as cards or tabs** brings the tabs back, grouped and
colored after their chat's. Link the plugin once:

```bash
tern plugin link <path/to/open_centaur>/tern-orchestrator/plugin
```

Each delegate also speaks Tern's Surface Protocol (`chat: true`) and Program Status Protocol
(`OSC 7501` + `OSC 9;4`), so it renders in Tern's native chat style, shows its provider icon
(`claude`, `codex`, `gemini`), appears in the **Agents** widget and **Notification Center**, and
stays open for follow-up turns. A completed delegate closes 10 seconds after finishing (paused
while you're viewing it; failed ones stay open). Use the palette command
**Toggle auto-close finished delegate tabs** (or set `TERN_ORCH_AUTO_CLOSE_S`) to change it.

## Register it in Tern

Once, from the `open_centaur` root, to build the environment and bootstrap Tern's `settings.json`:

```bash
uv sync --directory tern-orchestrator
uv run --directory tern-orchestrator tern-orch setup
uv run --directory tern-orchestrator tern-orch doctor
```

`tern-orch setup` idempotently enables `agents.auto_acp`, registers `tern-orchestrator` in
`agents.mcp`, pins `agent_command` to `tern acp agy --model gemini-4-neon --effort high --mode auto`
(pass `--no-pin-lead` to skip), and checks companion plugins. `tern-orch doctor` runs a
read-only, zero-quota health check (`--json` supported).

Or configure it manually in Tern: **Ctrl+,** › **Agents** › **MCP servers** › **+ Add**, and fill in the card:

| Field | Value |
|---|---|
| Name (replace `server-1`) | `tern-orchestrator` |
| Command | `uv` (or full path to `uv`) |
| Arguments | `run --no-sync --directory <path/to/open_centaur>/tern-orchestrator python -m tern_orchestrator` |
| Transport | Stdio |
| Agents | All agents |
| Switch | on |

Or click **{} settings.json** at the bottom of Settings and add `mcp` inside the `agents` object
that is already there:

```json
"agents": {
  "auto_acp": true,
  "mcp": [
    {
      "name": "tern-orchestrator",
      "transport": "stdio",
      "command": "uv",
      "args": ["run", "--no-sync", "--directory", "<path/to/open_centaur>/tern-orchestrator", "python", "-m", "tern_orchestrator"]
    }
  ]
}
```

Open a **new** chat afterwards; chats get their servers when they start. Then ask it:
`call orchestrator_capabilities`.

Register it only in Tern. Tern hands the server to its own chats, so T3 Code never sees it, and
nothing here reads or writes `~/.t3`, `%APPDATA%\t3code-v2`, or the config
files of Claude, Codex or agy. To remove it, click the bin on the card.

### If a chat itself won't start

Common CLI issues that affect Tern chats (delegates are not affected):

- **Codex chat exits with `createZstdDecompress`.** Tern's Codex adapter needs Node 22.15 or newer.
- **agy chat says "Authentication required" or asks for a Gemini API key.**
  `~/.gemini/antigravity-cli/settings.json` may have `"modelProvider": "gemini"`, which means API billing
  and needs a key. Delete that line to use the Google subscription.

## What to know

- **Access.** `write` (default) edits files and runs commands under each CLI's own guard: Claude
  and agy in `auto` mode, Codex in its `workspace-write` sandbox. `read` is for reviews. Nothing
  uses a bypass-permissions flag.
- **Defaults.** Codex `astra`, agy `helium` and Claude `opus`, each at `medium`. The model IDs come from
  `../core/routes.toml` (override with `CENTAUR_ROUTES`); without it each CLI picks its own
  default. Vary effort (`low`/`medium`/`high`) by task. Codex effort is always sent, because `config.toml` may say `xhigh`.
- **Worktrees** go on branch `tern/<id>` in `<workspace>/.tern_worktrees` (beside `open_centaur`, or `TERN_ORCH_WORKTREES`), from `HEAD`, so commit
  first if the delegate needs your latest work. They are never deleted for you. When done:
  `git worktree remove <path>`, then `git branch -d tern/<id>`.
- **Changes** are measured from the moment of the spawn, so your own uncommitted edits don't count.
  Delegates sharing a folder at the same time do show up in each other's diff; use worktrees.
- **Commits.** Codex's sandbox can't write to `.git`. Review the changes and commit them yourself.
- **Billing.** API key variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` and
  similar) are removed from delegates so they use your subscriptions. A test suite that needs one
  of those will not find it.
- **No chains.** A delegate can't spawn delegates, and the built-in subagents of Claude and Codex are
  off for it too: they spend quota nobody planned. agy 1.6.3 has no switch for its own
  (`invoke_subagent`, `swarm`, `run_workflow`), so there only the shared rules say not to.
- **Progress.** Codex and agy stream their steps into the tab. Claude shows a clock, then the
  answer, because `--output-format json` prints once at the end.
- **agy retries itself once.** A blocked command ends an agy run without an answer, so the worker
  resumes that conversation and asks it to go on without the command. A run that prints nothing for
  2 minutes is started again. One that goes quiet for 10 minutes with no tool running is stopped and
  reported, not restarted, because it may have edited files. `delegate_status` shows `rescued`.

Two CLI quirks are handled in `providers.py`: agy ends a read-only run at the first denied command,
and Codex's Windows sandbox starts PowerShell in `C:\` (openai/codex#21606). In both cases the
delegate is told in a short note before your prompt.

Everything a delegate was sent and printed is in `.state\jobs\<id>\turn-N\`. Delete old ones freely.

## Develop

```powershell
uv run pytest
```

Tests use real git repositories and real worker processes; only Tern and the agent CLIs are faked,
so they use no quota. `TERN_ORCH_HOME` and `TERN_ORCH_WORKTREES` move the two data folders.
