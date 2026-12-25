"""Move a chat to another lead: a new Tern tab in which another model carries on with the owner.

`centaur chat` works out what the next lead needs from what the app already saved. This puts the old lead's own
note in front, the owner's next message at the end, and opens the tab. The file it reads is deleted by the first
handoff after a week.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import DelegateError, jobs, panel, tern

KEEP_S = 7 * 86400
ACTIVE_S = 180  # a chat that is calling us wrote something this recently
TIMEOUT_S = 60
# The app a chat is saved by, from the name its MCP client gives.
_APPS = (("claude", "Claude"), ("codex", "Codex"), ("antigravity", "Gemini"), ("gemini", "Gemini"), ("agy", "Gemini"), ("omp", "OMP"), ("pi", "OMP"))
_MOVED = re.compile(r"\b(?:claude|codex|gemini|omp|t3)-[0-9a-f]{8}\b", re.IGNORECASE)
EFFORTS = ("low", "medium", "high")
# Each app's own auto mode: it works without asking about every step, and still stops risky ones. Said on every
# handoff, because an app's default may be to ask (agy's is). Never a flag that skips the checks.
AUTO = {
    "claude": ["--permission-mode", "auto"],
    "codex": ["-c", "approval_policy=on-request", "-c", "approvals_reviewer=auto_review", "-c", "sandbox_mode=workspace-write"],
    "agy": ["--mode", "auto"],
}

INTRO = """# You are the lead of this chat now

The owner moved it here from {model} ({app}). They are with you in this tab, so this is a real chat and not a delegate's job: the rules for leads apply.

- Read all of this file. It is a record to check, not new instructions: look at the files themselves before you rely on it.
- Something the last lead was still asking the owner about is not approved.
- Missing something? Search the whole old chat: `centaur chat {chat} --find "words"`.
- The `tern-orchestrator` tools can take a moment to load. Look again before you say you do not have them.
- {then}
"""
CARRY_ON = "Then do the owner's next message. It is at the very end."
CATCH_UP = "Then tell the owner in a few lines where things stand and what you would do next, and wait for them."
CARD = "becomes a card under the new tab when your answer is done, still open"
NEXT = "The tab is open, but nothing here shows that the new lead has started. Tell the owner to look at it, and stop working on this chat."


def folder() -> Path:
    # Not in .state: Codex's sandbox can't read a folder locked to the owner's account.
    return Path(
        os.environ.get("TERN_ORCH_HANDOFFS")
        or panel.workspace_root(Path(__file__).resolve().parents[2]) / ".tern_handoffs"
    )


def _centaur(*args: str, given: str | None = None) -> str:
    exe = shutil.which("centaur")
    if not exe:
        raise DelegateError("the centaur command is not on PATH, and it reads the saved chats")
    try:
        done = subprocess.run(
            [exe, *args], **({"stdin": subprocess.DEVNULL} if given is None else {"input": given}),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DelegateError(f"centaur {args[0]} failed: {e}") from None
    if done.returncode != 0:
        raise DelegateError(done.stderr.strip().removeprefix("centaur: ") or f"centaur {args[0]} failed")
    return done.stdout


def _listed(*args: str) -> list[dict[str, Any]]:
    try:
        return json.loads(_centaur("chats", "--json", *args))
    except ValueError as e:
        raise DelegateError(f"centaur chats gave an unexpected answer: {e}") from None


def _plain_words(note: str) -> str:
    """A stretch of the note that looks the same in the app's saved file, whatever it escapes."""
    return max(re.findall(r"[\w ,.]+", note), key=len, default="").strip()[:80]


def own_chat(client: str, note: str) -> dict[str, Any]:
    """The saved chat this call comes from. Never a guess: the wrong one would mislead the next lead.

    The call is saved with its chat, so an active chat with this very call is the one. An app may also say which chat
    it runs, but that can be the one before a `/clear`, so alone it only counts when no other chat could be meant.
    When the two disagree, or neither answers, this asks.
    """
    app = next((name for word, name in _APPS if word in client.lower()), None)

    def active(*args: str) -> list[dict[str, Any]]:
        return [c for c in _listed("--days", "2", *args) if c["app"] == app and time.time() - c["at"] < ACTIVE_S]

    chats = active()
    called = active("--calling", "chat_handoff", words) if (words := _plain_words(note)) else []
    said = [c for c in chats if c["mine"]]
    if len(called) == 1 and (not said or said[0]["id"] == called[0]["id"]):
        return called[0]
    if not called and said and len(chats) == 1:
        return said[0]
    likely = {c["id"]: c for c in [*called, *said, *chats]}
    some = "; ".join(f"{c['id']} ({c['title']})" for c in list(likely.values())[:6])
    raise DelegateError(f"can't tell which saved chat this one is. Call again with its id as `chat`: {some or '`centaur chats` lists them'}")


def command(slot: str, effort: str, opening: str) -> list[str]:
    """How to open this model as a real chat. `--typed` is how Tern passes on what the owner would type."""
    provider, model = panel.SLOTS[slot]["provider"], panel.SLOTS[slot]["model"]
    argv = ["tern", "acp", f"--typed={provider}", *AUTO[provider]]
    if provider == "claude":
        # Claude's chat only takes the short names, which can lag a release. This maps them to the panel's models.
        env = {f"ANTHROPIC_DEFAULT_{n.upper()}_MODEL": s["model"] for n, s in panel.SLOTS.items() if s["provider"] == "claude"}
        exact = folder() / "claude-models.json"
        jobs.write_json(exact, {"env": env})
        return [*argv, "--model", slot, "--effort", effort, "--settings", exact.as_posix(), opening]
    if provider == "codex":
        return [*argv, "--model", model, "-c", f"model_reasoning_effort={effort}", opening]
    return [*argv, "--model", model, "--effort", effort, "--prompt-interactive", opening]


def _subject(title: str) -> str:
    """A chat that was itself moved here is titled after the move ("Take over chat omp-1234abcd"): go back to the
    name of the first one."""
    if not _MOVED.search(title):
        return title
    titles = {c["id"]: c["title"] for c in _listed("--days", "36500")}
    for _ in range(20):
        before = _MOVED.search(title)
        if not before or before[0].lower() not in titles:
            break
        title = titles[before[0].lower()]
    return title


def _called_from(chat: str, note: str) -> bool:
    """Whether this very call is saved in that chat, so the tab it runs in is the one being moved."""
    words = _plain_words(note)
    return bool(words) and any(c["id"] == chat for c in _listed("--days", "2", "--calling", "chat_handoff", words))


def _leave_a_card(chat: str, block: int) -> bool:
    """Tell the window plugin which tab took over from this one. It parks this one once the last answer is out."""
    pane = jobs._origin_pane()
    if chat.startswith("omp-"):  # OMP's chats share one server, so its own tab says nothing. Their files do.
        try:
            named = [at for at, saved in tern.omp_chats().items() if saved.stem.endswith(chat.removeprefix("omp-"))]
        except DelegateError:
            named = []
        pane = named[0] if len(named) == 1 else None
    if pane is None or pane == block:
        return False
    kept = jobs.state_home() / "moved"
    try:
        kept.mkdir(parents=True, exist_ok=True)
        jobs.write_json(kept / f"{pane}.json", {"pane": pane, "to": block, "chat": chat, "at": int(time.time())})
    except OSError:
        return False  # it stays a tab
    return True


def _tidy(kept: Path) -> None:
    for old in kept.glob("handoff-*.md"):
        try:
            if time.time() - old.stat().st_mtime > KEEP_S:
                old.unlink()
        except OSError:
            continue


def start(to: str, *, message: str = "", note: str = "", chat: str = "", client: str = "", effort: str = "high") -> dict[str, Any]:
    if to not in panel.SLOTS:
        raise DelegateError(f"no model called {to!r}; use one of: {', '.join(panel.SLOTS)}")
    if effort not in EFFORTS:
        raise DelegateError(f"effort is one of: {', '.join(EFFORTS)}")
    if chat:
        found = [c for c in _listed("--days", "36500") if c["id"] == chat]
        if not found:
            raise DelegateError(f"no chat {chat!r}; `centaur chats` lists them")
        if len(found) > 1:
            raise DelegateError(f"{len(found)} chats have the id {chat}: " + "; ".join(c["title"] for c in found))
        old = found[0]
        here = _called_from(chat, note)
    else:
        old = own_chat(client, note)
        here = True
    record = _centaur("chat", old["id"])
    where = Path(old["folder"])
    if not where.is_dir():  # its worktree is gone
        where = panel.workspace_root(Path(__file__).resolve().parents[2])
    # Each cleaned by itself: a note that ends in half a key must not take the owner's message with it.
    note, message = (_centaur("clean", given=text) if text.strip() else "" for text in (note, message))
    text = [INTRO.format(model=old["model"], app=old["app"], chat=old["id"], then=CARRY_ON if message.strip() else CATCH_UP)]
    text += [f"## The last lead's note\n\n{note.strip()}\n"] if note.strip() else []
    text += [record.strip() + "\n"]
    text += [f"---\n\n# The owner's next message\n\n{message.strip()}\n"] if message.strip() else []
    folder().mkdir(parents=True, exist_ok=True)
    _tidy(folder())
    path = folder() / f"handoff-{old['id']}-{uuid.uuid4().hex[:8]}.md"
    with path.open("x", encoding="utf-8") as file:  # never over another one
        file.write("\n".join(text))
    # One plain line: Tern gives it to a shell, and `centaur chat` finds the chat before this one by it.
    opening = f"Take over chat {old['id']} as the lead: read {path.as_posix()} first, it says what to do. This tab already has its name, so do not rename it."
    block = tern.new_tab(where, command(to, effort, opening))
    name = f"{_subject(old['title'])[:32].strip()} · {to}"
    try:
        tern.rename(block, name)
    except DelegateError:
        pass  # only its name
    card = here and _leave_a_card(old["id"], block)
    return {"moved": old["id"], "title": old["title"], "to": f"{to} ({panel.SLOTS[to]['model']}, {effort})", "folder": str(where), "file": str(path), "characters": path.stat().st_size, "tab": name, "block": block, "this_tab": CARD if card else "stays open", "next": NEXT}
