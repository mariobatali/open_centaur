# Usage Limits (Tern plugin)

How much of each subscription is used right now: Claude, Codex, Antigravity and omp pass. It has a page and a
small meter for each in the widget bar. The page also shows this PC's CPU, memory and GPU.

Open it from the palette (**Usage Limits: Open**). **History** opens the Usage History plugin (`../history`).
Link it once: `tern plugin link <this repo>\tern-plugins\limits`

## Where the numbers come from

Only from the vendors' own command-line apps, or logs they already wrote. It reads no credentials and calls no
vendor API itself.

| Provider | Source |
|---|---|
| omp pass | `omp usage --provider stencil --json` |
| Claude | `claude -p "/usage"`, answered locally: no turn, no tokens |
| Codex | `~/.codex` logs, through `codex_limits.mjs` |
| Antigravity | `agy usage --json`, through `agy_usage.ps1` on Windows |

Each is asked every 5 minutes. Another plugin can ask for a fresh reading by writing
`plugin-data/quota/refresh-request`; `sessions` does.

## Your own cards

Another plugin can put cards on this page, for example controls for a model you run yourself. While the page is
open (a pane whose program is `quota.usage`), write `plugin-data/quota/extra.json`:

```json
{ "at": 1798131600, "nodes": [], "toast": { "id": "1", "kind": "success", "title": "Started" } }
```

- `nodes` are `tern.ui` nodes, encoded with `tern.json.encode`. They show above the quota cards.
- `at` is `os.time()`. Cards older than 3 minutes are hidden, so write again now and then.
- `toast` is optional and shown once for each new `id`.
- A button's action that this page doesn't know is written to `plugin-data/quota/extra-action` as
  `{ "act": "...", "value": "..." }`. Read it, then remove it. **Refresh** and opening the page send `refresh`.
