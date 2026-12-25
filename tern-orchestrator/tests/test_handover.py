"""chat_handoff: which chat is meant, what the next lead reads, and how its tab is opened."""

import json
import os
import time

import pytest
from test_server import call

from tern_orchestrator import DelegateError, handover, jobs, panel, server, tern

SLOTS = {
    "neon": {"provider": "agy", "model": "gemini-9-neon"},
    "astra": {"provider": "codex", "model": "gpt-9-astra"},
    "opus": {"provider": "claude", "model": "claude-opus-9"},
    "sonnet": {"provider": "claude", "model": "claude-sonnet-9"},
}

NOTE = 'We "chose" the slower boss intro because the fast one hid the logo.'


def chat(name, app="Claude", ago=5, mine=False, folder="."):
    return {"id": name, "app": app, "title": f"About {name}", "model": "m", "folder": folder, "at": time.time() - ago, "mine": mine}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """Stand-ins for `centaur` and Tern. `desk.chats` is what is saved, `desk.wrote` who has the note in a tool call."""

    class Desk:
        chats = [chat("claude-1", folder=str(tmp_path))]
        wrote: list[str] = []
        asked: list[tuple] = []
        tabs: list[tuple] = []
        names: list[str] = []

    def centaur(*args, given=None):
        Desk.asked.append(args)
        if args[0] == "clean":
            assert "the record" not in given  # it is clean already, and could lose its end to half a key in the note
            return given.replace("sk-key", "[key removed]")
        if args[0] == "chat":
            return f"# Taking over: {args[1]}\nthe record ✓\n"
        return json.dumps([c for c in Desk.chats if "--calling" not in args or c["id"] in Desk.wrote])

    Desk.asked, Desk.tabs, Desk.names, Desk.wrote = [], [], [], ["claude-1"]
    monkeypatch.setenv("TERN_ORCH_HANDOFFS", str(tmp_path / "handoffs"))
    monkeypatch.setenv("TERN_ORCH_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("TERN_PANE", raising=False)
    monkeypatch.setattr(panel, "SLOTS", SLOTS)
    monkeypatch.setattr(handover, "_centaur", centaur)
    monkeypatch.setattr(tern, "new_tab", lambda cwd, argv: Desk.tabs.append((cwd, argv)) or 7)
    monkeypatch.setattr(tern, "rename", lambda block, name: Desk.names.append(name))
    return Desk


def test_the_new_lead_gets_the_note_the_record_and_the_owners_message(desk, tmp_path):
    done = handover.start("astra", message="make it $5 `now`", note=NOTE + " we chose blue with sk-key", client="claude-code")
    [(cwd, argv)] = desk.tabs
    assert (str(cwd), done["moved"], done["block"]) == (str(tmp_path), "claude-1", 7)
    assert argv[:-1] == ["tern", "acp", "--typed=codex", *handover.AUTO["codex"], "--model", "gpt-9-astra", "-c", "model_reasoning_effort=high"]
    assert argv[-1] == f"Take over chat claude-1 as the lead: read {(tmp_path / 'handoffs').as_posix()}/{os.path.basename(done['file'])} first, it says what to do. This tab already has its name, so do not rename it."
    text = open(done["file"], encoding="utf-8").read()
    order = [text.index(part) for part in (handover.CARRY_ON, "we chose blue with [key removed]", "the record ✓", "make it $5 `now`")]
    assert order == sorted(order)
    assert desk.names == ["About claude-1 · astra"] == [done["tab"]]


def test_the_old_tab_is_left_as_a_card_only_when_it_is_the_one_moved(desk, monkeypatch):
    moved = jobs.state_home() / "moved" / "55.json"
    monkeypatch.setenv("TERN_PANE", "55")
    desk.chats.append(chat("t3-8", "T3", ago=9000))
    assert handover.start("neon", chat="t3-8", note=NOTE)["this_tab"] == "stays open" and not moved.exists()
    assert "card" in handover.start("neon", chat="claude-1", note=NOTE)["this_tab"]  # its own, named because it was asked
    moved.unlink()
    assert "card" in handover.start("neon", note=NOTE, client="claude-code")["this_tab"]
    told = json.loads(moved.read_text(encoding="utf-8"))
    assert (told["pane"], told["to"], told["chat"]) == (55, 7, "claude-1")
    monkeypatch.delenv("TERN_PANE")
    assert handover.start("neon", note=NOTE, client="claude-code")["this_tab"] == "stays open"  # not in Tern


def test_an_omp_chat_is_found_by_its_file_as_all_of_them_share_one_server(desk, monkeypatch, tmp_path):
    monkeypatch.setenv("TERN_PANE", "55")  # the first OMP chat's, not this one's
    files = {55: tmp_path / "a_01a2-c0ef456a6999.jsonl", 66: tmp_path / "b_01a2-a1e42cc2a430.jsonl"}
    monkeypatch.setattr(tern, "omp_chats", lambda: files)
    desk.chats, desk.wrote = [chat("omp-2cc2a430", "OMP")], ["omp-2cc2a430"]
    assert "card" in handover.start("neon", note=NOTE, client="omp")["this_tab"]
    assert [p.name for p in (jobs.state_home() / "moved").iterdir()] == ["66.json"]
    del files[66]
    assert handover.start("neon", note=NOTE, client="omp")["this_tab"] == "stays open"


def test_a_delegate_belongs_to_the_omp_chat_that_wrote_last(monkeypatch, tmp_path):
    files = {55: tmp_path / "a.jsonl", 66: tmp_path / "b.jsonl"}
    for at, file in enumerate(files.values()):
        file.write_text("{}")
        os.utime(file, (1000 + at, 1000 + at))
    monkeypatch.setattr(tern, "omp_chats", lambda: files)
    monkeypatch.delenv("TERN_PANE", raising=False)
    assert jobs.lead_pane() is None
    monkeypatch.setenv("TERN_PANE", "55")
    assert jobs.lead_pane() == 66
    os.utime(files[55], (2000, 2000))
    assert jobs.lead_pane() == 55
    monkeypatch.setenv("TERN_PANE", "77")  # a Claude tab beside them
    assert jobs.lead_pane() == 77


def test_a_chat_moved_twice_keeps_its_first_name(desk):
    first, second = chat("omp-456a6999", "OMP", ago=9000), chat("gemini-3942dbe0", "Gemini", ago=9000)
    first["title"], second["title"] = "PENTA: victory", "Take over chat Omp-456a6999"
    desk.chats += [first, second]
    assert handover.start("neon", chat="gemini-3942dbe0")["tab"] == "PENTA: victory · neon"
    second["title"] = "Take over chat omp-00000000"  # gone since
    assert handover.start("neon", chat="gemini-3942dbe0")["tab"].startswith("Take over chat omp-0")


def test_without_a_message_it_catches_up_and_waits(desk):
    text = open(handover.start("neon", note=NOTE, client="claude-code")["file"], encoding="utf-8").read()
    assert handover.CATCH_UP in text and "next message\n" not in text


def test_each_app_is_opened_as_a_chat_with_the_panels_model(desk):
    neon = handover.command("neon", "low", "go")
    assert neon == ["tern", "acp", "--typed=agy", "--mode", "auto", "--model", "gemini-9-neon", "--effort", "low", "--prompt-interactive", "go"]
    handover.folder().mkdir()
    opus = handover.command("opus", "high", "go")
    assert opus[:9] == ["tern", "acp", "--typed=claude", "--permission-mode", "auto", "--model", "opus", "--effort", "high"] and opus[-1] == "go"
    env = json.loads(open(opus[10], encoding="utf-8").read())["env"]
    assert env == {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-9", "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-9"}


@pytest.mark.parametrize("slot", ["neon", "astra", "opus"])
def test_a_moved_chat_never_starts_in_an_apps_asking_mode(desk, slot):
    handover.folder().mkdir()
    argv = " ".join(handover.command(slot, "high", "go"))
    assert "--mode auto" in argv or "--permission-mode auto" in argv or "approvals_reviewer=auto_review" in argv
    assert "dangerously" not in argv and "bypass" not in argv and "danger-full-access" not in argv


def test_it_knows_its_own_chat_or_asks(desk):
    desk.chats = [chat("claude-1"), chat("claude-2", ago=100), chat("codex-3", "Codex"), chat("claude-4", ago=400)]
    desk.wrote = ["claude-2", "claude-4"]
    assert handover.own_chat("claude-code", NOTE)["id"] == "claude-2"  # not the latest, nor one that once said the same
    assert desk.asked[-1][-2] == "chat_handoff"
    assert desk.asked[-1][-1] in NOTE and '"' not in desk.asked[-1][-1]  # found whatever the app escapes
    desk.wrote = []
    with pytest.raises(DelegateError, match="Call again with its id.*codex-3"):
        handover.own_chat("codex-mcp-client", NOTE)  # the only active one, but nothing shows it is this one
    desk.wrote = ["claude-1", "claude-2"]  # two said the same
    for client, note in (("claude-code", NOTE), ("claude-code", "?!"), ("someone-else", NOTE)):
        with pytest.raises(DelegateError, match="can't tell"):
            handover.own_chat(client, note)


def test_what_the_app_says_counts_only_for_that_app_and_while_active(desk):
    desk.wrote = []
    desk.chats = [chat("claude-5", mine=True), chat("claude-1", ago=400), chat("gemini-6", "Gemini")]
    assert handover.own_chat("claude-code", NOTE)["id"] == "claude-5"
    with pytest.raises(DelegateError, match="can't tell"):
        handover.own_chat("antigravity", NOTE)  # started from a Claude chat, which left its id behind
    desk.chats = [chat("claude-1"), chat("claude-5", ago=9000, mine=True)]  # after /clear
    with pytest.raises(DelegateError, match="can't tell"):
        handover.own_chat("claude-code", NOTE)
    desk.wrote = ["claude-1"]
    assert handover.own_chat("claude-code", NOTE)["id"] == "claude-1"
    desk.chats = [chat("claude-1"), chat("claude-5", mine=True)]  # right after it: the two disagree
    with pytest.raises(DelegateError, match="claude-1 .*claude-5"):
        handover.own_chat("claude-code", NOTE)
    desk.wrote = []
    with pytest.raises(DelegateError, match="claude-5 .*claude-1"):  # and with nothing found, there are two it could be
        handover.own_chat("claude-code", NOTE)


@pytest.mark.parametrize("note", ["done, next: sound", "우리는 파란색을 골랐다", "ok"])
def test_a_short_or_foreign_note_is_looked_for_too(desk, note):
    desk.chats = [chat("claude-1"), chat("claude-5")]
    desk.wrote = ["claude-1"]
    assert handover.own_chat("claude-code", note)["id"] == "claude-1"
    assert desk.asked[-1][-1] and desk.asked[-1][-1] in note


def test_two_handoffs_at_once_keep_their_files(desk, monkeypatch):
    monkeypatch.setattr(time, "time_ns", lambda: 5)
    files = {handover.start("astra", note=NOTE, client="claude")["file"] for _ in range(2)}
    assert len(files) == 2


def test_another_chat_by_id_even_when_its_folder_is_gone(desk, tmp_path):
    desk.chats = [chat("t3-8", "T3", ago=90000, folder=str(tmp_path / "gone"))]
    assert handover.start("opus", chat="t3-8")["moved"] == "t3-8"
    assert desk.tabs[0][0].is_dir()
    with pytest.raises(DelegateError, match="no chat 't3-9'"):
        handover.start("opus", chat="t3-9")
    desk.chats *= 2
    with pytest.raises(DelegateError, match="2 chats have the id t3-8"):
        handover.start("opus", chat="t3-8")


def test_old_files_go_and_others_stay(desk):
    kept = handover.folder()
    kept.mkdir()
    for name, age in (("handoff-1.md", 8), ("handoff-2.md", 6), ("mine.md", 30)):
        (kept / name).write_text("x")
        os.utime(kept / name, (time.time() - age * 86400,) * 2)
    handover.start("astra", note=NOTE, client="claude")
    left = sorted(p.name for p in kept.iterdir())
    assert "handoff-1.md" not in left and {"handoff-2.md", "mine.md"} <= set(left)


def test_the_tool(desk, monkeypatch):
    monkeypatch.delenv(jobs.WORKER_FLAG, raising=False)
    state = {"available": True}
    monkeypatch.setattr(server, "_describe", lambda p: state)
    ask = ("chat_handoff", {"to": "astra", "note": "we chose blue", "chat": "claude-1"})
    [(failed, done)] = call(ask)
    assert not failed and done["to"] == "astra (gpt-9-astra, high)"
    state = {"available": False, "problem": "quota exhausted: 5h 100% used"}
    [(failed, said)] = call(ask)
    assert failed and "astra can't take over now: quota exhausted" in said
    [(failed, said)] = call(("chat_handoff", {"to": "gpt", "note": "x"}))
    assert failed and "neon, astra, opus, sonnet" in said
    monkeypatch.setenv(jobs.WORKER_FLAG, "1")
    [(failed, said)] = call(ask)
    assert failed and "itself a delegate" in said
    assert len(desk.tabs) == 1


def test_delegates_sessions_are_named_so_they_can_be_left_out(fake, repo):
    from test_jobs import finish

    result = finish(jobs.spawn("claude", "x", str(repo)))
    assert jobs.board()["sessions"] == [result["session_id"]]
    running = jobs.state_home() / "jobs" / "agy-1a2b3c" / "turn-1"
    running.mkdir(parents=True)
    (running / "stdout.log").write_text('{"event":"init","conversation_id":"at-work"}\n{"conversation_id":"later"}\n')
    assert "at-work" in jobs.board()["sessions"] and "later" not in jobs.board()["sessions"]
