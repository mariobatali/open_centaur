# Tern plugins

Four pages for [Tern](https://github.com/stencil-hq/tern) that work on the desktop and in the phone app:

| Folder | Page | What it shows |
|---|---|---|
| [`sessions`](./sessions) | **Sessions** | Every running agent: who needs you, who is out of quota, and resuming a chat when its limit resets. It also keeps these pages on top of the tab list |
| [`limits`](./limits) | **Usage Limits** | How much of each subscription's 5-hour and weekly limit is used, and this PC's CPU, memory and GPU |
| [`history`](./history) | **Usage History** | Cost and tokens per app and model, from the last 24 hours to everything it ever read |
| [`updates`](./updates) | **Updates** | Checks `centaur updates`, auto-updates idle CLIs, and offers a one-tap Android Tern download link |

For multi-agent delegation cards in Tern, also link the companion **Delegate Tabs** plugin in [`../tern-orchestrator/plugin`](../tern-orchestrator/plugin).

Link the ones you want, once:

```powershell
tern plugin link <this repo>\tern-plugins\sessions
tern plugin link <this repo>\tern-plugins\limits
tern plugin link <this repo>\tern-plugins\history
tern plugin link <this repo>\tern-plugins\updates
tern plugin link <this repo>\tern-orchestrator\plugin
```

They need Node 22 or newer. Built and tested on Windows with Tern 1.0.4+; `limits` reads this PC's load and
Antigravity's quota through PowerShell, so those two parts are Windows only. Each works alone, but `sessions`
puts the names on the tabs: without it `limits` and `history` are called `k9s` and `btop`, which is how they get an icon.

They read what the agents' own command-line apps report or already saved on this PC. None reads a credential.

Tests: `node --test tern-plugins/history/history.test.mjs` and `node tern-plugins/sessions/test.mjs` (needs the
`luau` runner on PATH, or its path in `LUAU`).
