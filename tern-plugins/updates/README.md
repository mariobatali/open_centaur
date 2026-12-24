# Updates

A page for Tern that shows which agent apps are behind and keeps them current. It draws what
`centaur updates` finds, so install this repo's command first (`uv tool install -e .`).

| App | What happens |
|---|---|
| Claude Code, Codex, Antigravity | Updated here with their own `update` command, every three hours or when you press the button. Codex and Antigravity only while none is running. **Automatic: off** stops it. |
| Tern on a phone | **Download on this phone** opens the newest Android build (arm64) in the phone's browser. Open the file to install it over the old app. |
| Tern on the computer, T3 Code | Shown only. They install their own update when you restart them. |
| OMP | Shown only when Tern installed it, because Tern updates it. |

Tern never says which version a phone runs, only whether it is older than the computer. The page
compares the device that connected last, from Tern's own log.

```sh
tern plugin link tern-plugins/updates   # then open it: palette, Updates: Open
centaur updates                         # the same list in any terminal or agent chat
centaur updates --apply                 # update everything that is behind and idle
```
