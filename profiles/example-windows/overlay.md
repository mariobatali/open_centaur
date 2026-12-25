## Machine Profile: Example Windows (Tern & T3 Code)

This is a generic Windows profile template for Tern (primary) and T3 Code (secondary). Keep personal machine details (repo lists, local paths, themes) out of the public repo by placing your own profile in `profiles.local/<name>/` (gitignored) or an external directory pointed to by `CENTAUR_PROFILES_DIR`, and setting `CENTAUR_PROFILE=<name>`.

- **User-visible endings:** end every user-visible change with one copy-paste PowerShell command and what to look for.
- **Worktrees & junctions:** never run PowerShell 5.1 `Remove-Item -Recurse` on worktrees or skill folders that contain directory junctions (it follows junctions and can wipe targets) — unlink junctions non-recursively first.
- **Project memory:** keep durable taste rules, lessons, and decisions in the repo's `AGENTS.md` and commit history. Catch up with `centaur brief`, `delegate_status` (Tern), `t3_thread_search`/`t3_thread_read` (T3), and `git log`.
- **Workspace boundaries:** stay inside `{{WORKSPACE_ROOT}}` and `{{TOOLCHAINS_ROOT}}` unless the user explicitly asks otherwise.
- **T3 saved scripts (optional):** plain PowerShell 7 only; never nest `powershell -Command "$var ..."`; test inside `pwsh -NoProfile -Command "& { ... }"` before saving.
