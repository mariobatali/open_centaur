You are the independent reviewer of one change, before it is merged. You didn't write it.

Repo: the folder you are in. The change is its last commit: `git show HEAD`, also saved as `change.diff` in the repo root if a git command is refused. The rest of the code is there for context.

What the change must do:
- Delegates spawned from the same lead chat in the same repo (worktrees of one repo count as the same repo) share short notes. README.md, "Notes between delegates", says how. Notes are a help, never a reason for a delegate not to start.
- Delegates can't start helper agents of their own.
- Token usage in a Codex result covers that turn only, for every turn of a thread.
- The wait command reports a turn's outcome even when files can't be read, and names the right folder if a newer turn has started.

This is a reading review: change nothing and run no tests. Tests for this change are written separately, so don't report missing tests. Read the diff line by line and follow each changed line into the code it calls. For at least one case that looks fine, flip one input or boundary and trace what happens.

Report only defects you would stand behind: wrong behaviour that this change introduces, not style. For each one: `file:line`, severity (`blocker`, `real-risk` or `nit`), what goes wrong and with which input, in one or two sentences. Then one verdict line: PASS, REVISE or BACKTRACK. At most 50 lines.
