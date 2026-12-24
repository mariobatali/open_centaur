# Private Markdown memory

Keep a small wiki in a private git checkout. Put one directory path in the active profile's `wiki.path`. Relative paths start at that profile directory. To try another folder without changing settings, pass `--root DIR` after `lint` or `brief`.

## Minimal example

Create `INDEX.md` with a short description for each root-relative link.

```md
# Project notes
- [[projects/demo/build]] Build cache
```

Create `projects/demo/build.md` in the same wiki.

```md
# Build cache

Reviewed: 2025-01-15
Source: demo 12ab345, build log

- The release build reused a stale cache after the compiler changed. Keying the cache by toolchain fixed it.
```

```sh
uv run centaur wiki lint
uv run centaur wiki brief --project demo
uv run centaur wiki brief --project demo --limit 3 "release cache"
```

## What agents read

Without keywords the brief lists active pages. With keywords it ranks individual bullets by distinct matching terms. Rare terms carry more weight and a matching title boosts the score. Ties favor project pages, then path and line. `--project` finds pages filed under that name and pages whose Source names that repo. Results cite file, line, review date and source. Search is lexical, so try identifiers from the code. A miss provides no evidence.

Pages under `projects/<slug>.md` or `projects/<slug>/` belong to one project. Other pages are shared. Use the main repository slug even in a worktree. Omitting the project selects shared pages only. The CLI validates the whole wiki before filtering. Scope controls relevance, not access. Anyone with filesystem access can read every page. Keep secrets and raw transcripts out.

## Maintenance

At a milestone, capture a repeatable lesson with a source such as a commit or test. Replace superseded claims and use git history for old versions. Add `Expires: YYYY-MM-DD` after Reviewed for temporary information. On that local date the brief omits the page and lint reports it for review. Verify the source before renewing. The tool never edits or expires files on disk.

Use UTF-8, lowercase names, one bullet per line, and exact `[[path/without-extension]]` links. Keep the index within 60 lines, each file within 8192 bytes, headings within 100 characters, sources within 160 and bullets within 480. Hidden files are ignored. Symlinks and junctions inside the wiki are rejected. Lint checks structure and links, not the truth of a source.

Add a lookup command to the private overlay and sync rules to make recall part of agent work. Run lint before committing changes to the private checkout. The unified check includes the wiki when configured. No scheduler or automatic writes are installed.
