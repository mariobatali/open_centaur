"""`centaur chats` and `centaur chat`: every app's saved chats, and what the next lead reads."""

import contextlib
import io
import json
import os
import random
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from centaur_style import chats, cli, fsutil
from tests.test_board import git

NOW = 1_800_000_000.0
KEY = "sk-" + "a1B2" * 8


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def lines(path, *entries, at=NOW - 60):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries) + '{"half": "writ', encoding="utf-8")
    os.utime(path, (at, at))


class Home(unittest.TestCase):
    """A made-up home folder with one real chat per app, and what must stay out of the list."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home, self.work = self.base / "home", self.base / "work"
        self.work.mkdir()
        self.at = NOW - 3600
        clean = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")}
        env = patch.dict(os.environ, clean, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def inside(self, folder):
        return chats.same_folder(folder).startswith(chats.same_folder(str(self.work)))

    def find(self, **kw):
        return chats.find(self.inside, home=self.home, now=NOW, **kw)

    def one(self, app):
        [chat] = [c for c in self.find().chats if c.app == app]
        return chat

    def said(self, app):
        return [(p.kind, p.text) for p in chats.parts(self.one(app))]

    def claude(self, name="aaaa-11111111", entry="sdk-ts", folder=None, extra=(), at=NOW - 60, title="Fix the boss"):
        base = {"cwd": str(folder or self.work), "entrypoint": entry, "timestamp": iso(self.at)}

        def said(role, content, **more):
            return {"type": role, "message": {"role": role, "content": content, **({"model": "claude-opus-5-6"} if role == "assistant" else {})}, **base, **more}

        lines(
            self.home / ".claude" / "projects" / "p" / f"{name}.jsonl",
            said("user", "make the boss <b>louder</b>", origin={"kind": "human"}),
            said("user", "<command-name>/compact</command-name>"),
            said("user", [{"type": "text", "text": "<task-notification>done</task-notification>"}], origin={"kind": "task-notification"}),
            said("assistant", [{"type": "thinking", "thinking": "secret plan"}, {"type": "text", "text": "I'll look first."}, {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": "boss.rs"}}]),
            said("user", [{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "nope"}]),
            said("assistant", [{"type": "text", "text": "from a helper"}], isSidechain=True),
            {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "and slower", "origin": {"kind": "human"}}, **base},
            {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "a helper reports", "origin": {"kind": "peer"}}, **base},
            said("assistant", [{"type": "text", "text": "The boss is louder and slower."}]),
            *(said(*e[:2], **(e[2] if len(e) > 2 else {})) for e in extra),
            {"type": "ai-title", "aiTitle": title},
            at=at,
        )

    def codex(self, source="vscode", key="0199-cccccccc", first="paint it", folder=None, extra=()):
        path = self.home / ".codex" / "sessions" / f"rollout-{key}.jsonl"
        mark = {"internal_chat_message_metadata_passthrough": {"content_item_kinds": ["user.instructions", "user.text"]}}
        lines(
            path,
            {"type": "session_meta", "timestamp": iso(self.at), "payload": {"cwd": str(self.work)}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "message", "role": "user", "content": [{"text": "# AGENTS.md rules"}, {"text": "paint it red"}], **mark}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "message", "role": "user", "content": [{"text": "<environment_context>x"}]}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "custom_tool_call", "name": "exec", "input": "cargo test"}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "message", "role": "assistant", "content": [{"text": "It is red."}]}},
            *extra, at=NOW - 90,
        )
        db = self.home / ".codex" / "state_5.sqlite"
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("create table if not exists threads (id, rollout_path, updated_at, source, cwd, title, name, first_user_message, model, archived)")
            conn.execute("insert into threads values (?,?,?,?,?,?,?,?,?,0)", (key, str(path), NOW - 90, source, "\\\\?\\" + str(folder or self.work), "Paint it", None, first, "gpt-6.3-astra"))

    def agy(self, key="bbbb-22222222", text="<USER_REQUEST>plan the level</USER_REQUEST> <ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"):
        root = self.home / ".gemini" / "antigravity-cli"
        lines(
            root / "brain" / key / ".system_generated" / "logs" / "transcript_full.jsonl",
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": text, "created_at": iso(self.at)},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "Three rooms.", "model": "gemini-4-neon", "tool_calls": [{"name": "edit_file", "args": {"Path": "level.md"}}], "created_at": iso(self.at)},
            at=NOW - 120,
        )
        with contextlib.closing(sqlite3.connect(root / "conversation_summaries.db")) as conn, conn:
            conn.execute("create table if not exists conversation_summaries (conversation_id, title, preview, last_modified_time, workspace_uris, nesting_depth)")
            stamp = datetime.fromtimestamp(NOW - 120, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") + ".2017491+00:00"
            conn.execute("insert into conversation_summaries values (?,?,?,?,?,0)", (key, "Plan the level", "", stamp, json.dumps([self.work.as_uri()])))

    def omp(self):
        lines(
            self.home / ".omp" / "agent" / "sessions" / "w" / "2026_x.jsonl",
            {"type": "title", "title": "Local chat"},
            {"type": "session", "id": "dddd-33333333", "cwd": str(self.work)},
            {"type": "model_change", "model": "llama.cpp/muse"},
            {"type": "message", "timestamp": iso(self.at), "message": {"role": "user", "attribution": "user", "content": [{"type": "text", "text": "hi local"}]}},
            {"type": "message", "timestamp": iso(self.at), "message": {"role": "user", "attribution": "agent", "content": [{"type": "text", "text": "injected"}]}},
            {"type": "message", "timestamp": iso(self.at), "message": {"role": "assistant", "content": [{"type": "text", "text": "hello"}, {"type": "toolCall", "name": "read", "arguments": {"path": "a.md"}}]}},
        )

    def t3(self, worktree="", native="", parent=None):
        db = self.home / ".t3" / "userdata" / "statev2.sqlite"
        db.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript(
                "create table projection_projects (project_id, workspace_root);"
                "create table orchestration_v2_projection_threads (thread_id, project_id, title, updated_at, payload_json, deleted_at);"
                "create table orchestration_v2_projection_messages (thread_id, role, created_at, payload_json);"
                "create table orchestration_v2_projection_turn_items (thread_id, type, status, payload_json);"
                "create table orchestration_v2_projection_provider_threads (payload_json);"
            )
            conn.execute("insert into projection_projects values ('p', ?)", (str(self.work),))
            info = {"worktreePath": worktree, "modelSelection": {"model": "gpt-6.3-astra"}, "lineage": {"relationshipToParent": parent}}
            conn.execute("insert into orchestration_v2_projection_threads values ('eeee-44444444', 'p', 'Round 9', ?, ?, null)", (iso(NOW - 30), json.dumps(info)))
            for n, (role, by, text) in enumerate((("user", "user", "round nine"), ("user", "agent", "a server notice"), ("assistant", "agent", "Round nine is in."))):
                conn.execute("insert into orchestration_v2_projection_messages values ('eeee-44444444', ?, ?, ?)", (role, iso(self.at + n * 10), json.dumps({"text": text, "createdBy": by})))
            conn.execute(
                "insert into orchestration_v2_projection_turn_items values ('eeee-44444444', 'command_execution', 'failed', ?)",
                (json.dumps({"type": "command_execution", "input": "cargo run", "startedAt": iso(self.at + 5)}),),
            )
            conn.execute("insert into orchestration_v2_projection_provider_threads values (?)", (json.dumps({"nativeThreadRef": {"nativeId": native}}),))


class ReadingTests(Home):
    def test_each_app_gives_the_owners_words_the_answers_and_the_work(self):
        for make in (self.claude, self.codex, self.agy, self.omp, self.t3):
            make()
        listed = self.find()
        self.assertEqual(listed.unread, [])
        self.assertEqual(
            [(c.id, c.title, c.model) for c in listed.chats],
            [("t3-44444444", "Round 9", "gpt-6.3-astra"), ("claude-11111111", "Fix the boss", "claude-opus-5-6"), ("omp-33333333", "Local chat", "muse"),
             ("codex-cccccccc", "Paint it", "gpt-6.3-astra"), ("gemini-22222222", "Plan the level", "gemini-4-neon")],
        )
        self.assertEqual(self.said("Claude"), [
            ("owner", "make the boss <b>louder</b>"), ("agent", "I'll look first."), ("did", "boss.rs"), ("owner", "and slower"), ("agent", "The boss is louder and slower."),
        ])
        self.assertEqual([p.failed for p in chats.parts(self.one("Claude")) if p.kind == "did"], [True])
        self.assertEqual(self.said("Codex"), [("owner", "paint it red"), ("did", "cargo test"), ("agent", "It is red.")])
        self.assertEqual(self.said("Gemini"), [("owner", "plan the level"), ("agent", "Three rooms."), ("did", "level.md")])
        self.assertEqual(self.said("OMP"), [("owner", "hi local"), ("agent", "hello"), ("did", "a.md")])
        self.assertEqual(self.said("T3"), [("owner", "round nine"), ("did", "cargo run"), ("agent", "Round nine is in.")])

    def test_delegates_other_folders_and_old_chats_stay_out(self):
        self.claude("x-55555555", entry="sdk-cli")
        self.claude("x-66666666", folder=self.base / "private")
        self.claude("x-77777777", at=NOW - 20 * 86400)
        self.claude("x-88888888")
        self.codex(source="exec", key="0199-dddddddd")
        self.codex(source='{"subagent":{"other":"guardian"}}', key="0199-eeeeeeee")
        self.agy(text="Do it.\nEnd with NOTES: lines, each `fact:`, `fail:` or `done:`")
        self.t3(parent="subagent")
        self.assertEqual([c.id for c in self.find().chats], ["claude-88888888"])
        self.assertEqual(self.find(not_chats=["x-88888888"]).chats, [])
        self.assertEqual({c.id for c in self.find(days=30).chats}, {"claude-88888888", "claude-77777777"})

    def test_a_delegate_of_tern_is_left_out_while_it_runs(self):
        for n, ending in enumerate((
            "When you are done, end your reply with a line `NOTES:` and up to 5 lines that a teammate on this job would need",
            "end your answer with `NOTES:` and up to 5 lines a teammate on this job would need",
            "End with NOTES:\nand a few lines about what you found out on the way, each one starting with fact: or fail:",
        )):
            self.agy(key=f"bbbb-2222222{n}", text=f"<USER_REQUEST>Do it.\n{ending}</USER_REQUEST>")
        self.assertEqual(self.find().chats, [])

    def test_a_worktree_counts_by_the_repo_it_belongs_to(self):
        git(self.work, "init", "-q", "-b", "main")
        git(self.work, "commit", "-q", "--allow-empty", "-m", "start")
        git(self.work, "worktree", "add", "-q", str(self.base / "elsewhere"))
        private = self.base / "private"
        private.mkdir()
        git(private, "init", "-q")
        self.t3(worktree=str(self.base / "elsewhere"))
        self.claude(folder=self.base / "elsewhere")
        self.assertEqual({c.app for c in self.find().chats}, {"T3", "Claude"})
        (self.home / ".t3" / "userdata" / "statev2.sqlite").unlink()
        self.t3(worktree=str(private))  # a T3 project in the workspace doesn't bring in a folder that isn't its own
        self.claude(folder=private)
        self.assertEqual(self.find().chats, [])
        (private / ".git").rename(private / "old")
        (private / ".git").write_text(f"gitdir: {self.work.as_posix()}/.git/worktrees/made-up", encoding="utf-8")
        self.assertEqual(self.find().chats, [])  # that repo doesn't know it

    def test_a_damaged_chat_costs_only_itself(self):
        self.claude()
        self.claude("y-12121212")
        real = chats._entries
        with patch.object(chats, "_entries", lambda path, edge=0: real(path, edge) if "1212" in path.name else (_ for _ in ()).throw(PermissionError("locked"))):
            found = self.find()
        self.assertEqual([c.id for c in found.chats], ["claude-12121212"])
        self.assertEqual(found.unread, ["1 Claude chat couldn't be read"])
        self.codex()
        chat = self.one("Codex")
        with chat.source.open("a", encoding="utf-8") as file:
            file.write('\n{"type": "response_item", "payload": "new shape"}\n{"type": "response_item", "payload": {"type": "message", "role": "user", "content": 7}}\n')
        self.assertEqual(len(chats.parts(chat)), 3)
        chat.source.unlink()
        with self.assertRaisesRegex(ValueError, "codex-cccccccc couldn't be read"):
            chats.parts(chat)
        self.assertEqual([c.app for c in self.find().chats], ["Claude", "Claude"])
        self.assertEqual(self.find().unread, [])
        self.t3()
        with contextlib.closing(sqlite3.connect(self.one("T3").source)) as conn, conn:
            conn.execute("insert into orchestration_v2_projection_turn_items select thread_id, type, status, '{odd' from orchestration_v2_projection_turn_items")
            conn.execute("insert into orchestration_v2_projection_turn_items select thread_id, type, 'completed', payload_json from orchestration_v2_projection_turn_items where payload_json != '{odd'")
        self.assertEqual([p.failed for p in chats.parts(self.one("T3")) if p.kind == "did"], [True, False])
        with contextlib.closing(sqlite3.connect(self.one("T3").source)) as conn, conn:
            conn.execute("drop table orchestration_v2_projection_turn_items")
        self.assertEqual(self.said("T3"), [("owner", "round nine"), ("agent", "Round nine is in.")])

    def test_a_first_message_with_a_picture_is_still_read(self):
        self.claude()
        path = self.one("Claude").source
        picture = {"type": "user", "cwd": str(self.work), "entrypoint": "sdk-ts", "message": {"content": [{"type": "image", "data": "A" * 2 * chats.EDGE}, {"type": "text", "text": "look"}]}}
        path.write_text(json.dumps(picture) + "\n" + json.dumps({"type": "ai-title", "aiTitle": "Picture"}), encoding="utf-8")
        os.utime(path, (NOW - 60, NOW - 60))
        self.assertEqual(self.one("Claude").title, "Picture")

    def test_only_the_owners_words_are_the_owners(self):
        human = {"origin": {"kind": "human"}}
        self.claude(extra=[
            ("user", '<teammate-message teammate_id="x">from a helper</teammate-message>'), ("user", "<local-command-stdout>ok</local-command-stdout>"),
            ("user", "<command-name>/compact</command-name><command-args>give me a figure</command-args>"), ("user", "<div>is broken"), ("user", "<task-list> is what I want", human),
        ])
        self.assertEqual([t for k, t in self.said("Claude") if k == "owner"][2:], ["/compact give me a figure", "<div>is broken", "<task-list> is what I want"])
        self.agy(text="fix it <ADDITIONAL_METADATA>the time is 9</ADDITIONAL_METADATA>")
        self.assertEqual(self.said("Gemini")[0], ("owner", "fix it"))
        path = self.one("Gemini").source
        path.write_text(path.read_text(encoding="utf-8").replace("USER_EXPLICIT", "SYSTEM"), encoding="utf-8")
        self.assertEqual(self.find().chats[-1].app, "Claude")
        self.codex()
        path = self.one("Codex").source
        path.write_text(path.read_text(encoding="utf-8").replace("paint it red", "<div>is red"), encoding="utf-8")
        self.assertEqual(self.said("Codex")[0], ("owner", "<div>is red"))

    def test_a_t3_chat_is_listed_once_and_found_when_its_worktree_is_gone(self):
        self.claude("n-99999999")
        self.t3(worktree=str(self.base / "elsewhere" / "gone"), native="n-99999999")
        self.assertEqual([c.id for c in self.find().chats], ["t3-44444444"])

    def test_one_broken_app_costs_one_line(self):
        self.claude()
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "state_5.sqlite").write_bytes(b"not a database at all, really not")
        found = self.find()
        self.assertEqual([c.id for c in found.chats], ["claude-11111111"])
        self.assertEqual(len(found.unread), 1)
        self.assertIn("Codex couldn't be read", found.unread[0])

    def test_picking(self):
        self.claude()
        self.claude("y-12121212", title="Fix the menu")
        listed = self.find().chats
        self.assertEqual(chats.pick(listed, "menu fix").id, "claude-12121212")
        self.assertEqual(chats.pick(listed, "claude-11111111").title, "Fix the boss")
        self.assertEqual(chats.pick(listed, "last"), listed[0])
        for wanted, said in (("fix", "claude-12121212"), ("nothing like it", "no chat"), ("", "no chat")):
            with self.assertRaisesRegex(ValueError, said):
                chats.pick(listed, wanted)

    def test_an_id_is_never_looked_for_in_titles(self):
        self.claude(title="Take over chat codex-cccccccc as the lead")
        with self.assertRaisesRegex(ValueError, "no chat 'codex-cccccccc'"):
            chats.pick(self.find().chats, "codex-cccccccc")
        self.claude(title="Take over chat omp-gggggggg as the lead")
        self.assertEqual(chats.matching(self.find().chats, "omp-gggggggg"), [])

    def test_two_chats_with_one_short_id_are_told_apart_by_the_apps_own(self):
        self.claude("one-11111111")
        self.claude("two-11111111", title="The other")
        listed = self.find().chats
        with self.assertRaisesRegex(ValueError, "one-11111111 .*\n.*two-11111111 |two-11111111 .*\n.*one-11111111 "):
            chats.pick(listed, "claude-11111111")
        self.assertEqual(chats.pick(listed, "two-11111111").title, "The other")

    def test_the_calling_chat_is_the_one_whose_agent_wrote_it(self):
        for make in (self.claude, self.codex, self.agy, self.omp):
            make()
        self.claude("z-13131313", extra=[("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "the note: boss.rs"}])])
        for app, wrote, not_wrote in (("Codex", "cargo test", "paint it red"), ("Gemini", "level.md", "Three rooms"), ("OMP", "a.md", "hello")):
            self.assertEqual([chats.called_with(self.one(app), [text]) for text in (wrote, not_wrote)], [True, False], app)
        note = {"type": "function_call", "name": "call", "arguments": json.dumps({"tool": "chat_handoff", "note": "우리는 파란색을 골랐다"})}
        self.codex(key="0199-dddddddd", extra=[{"type": "response_item", "payload": note}])
        self.assertTrue(chats.called_with(next(c for c in self.find().chats if c.id == "codex-dddddddd"), ["chat_handoff", "우리는 파란색을 골랐다"]))
        by_id = {c.id: c for c in self.find().chats}
        self.assertTrue(chats.called_with(by_id["claude-11111111"], ["Edit", "boss.rs"]))
        self.assertFalse(chats.called_with(by_id["claude-11111111"], ["chat_handoff", "boss.rs"]))
        for text in ("the note", "secret plan", "louder and slower"):  # a result, a thought and an answer
            self.assertFalse(chats.called_with(by_id["claude-13131313"], [text]))
        by_id["claude-11111111"].source.unlink()
        self.assertFalse(chats.called_with(by_id["claude-11111111"], ["boss.rs"]))
        self.assertEqual(chats.own_key({"CLAUDE_CODE_SESSION_ID": "", "CODEX_THREAD_ID": "k"}), "k")


class HandoffTests(Home):
    def text(self, app="Claude", **kw):
        return chats.handoff(self.one(app), self.find().chats, now=NOW, inside=self.inside, **kw)

    def test_it_says_where_things_stand(self):
        git(self.work, "init", "-q", "-b", "main")
        (self.work / "boss.rs").write_text("loud", encoding="utf-8")
        self.claude()
        text = self.text()
        for part in ("# Taking over: Fix the boss", "on main: 1 uncommitted", "?? boss.rs", "- tried to edit boss.rs (failed)", "### Owner\nand slower", "### Agent\nThe boss is louder and slower."):
            self.assertIn(part, text)
        for part in ("secret plan", "helper", "stopped before", "- edited"):
            self.assertNotIn(part, text)

    def test_edits_that_worked_are_told_from_those_that_did_not(self):
        steps = [("assistant", [{"type": "tool_use", "id": f"e{n}", "name": "Edit", "input": {"file_path": name}}]) for n, name in enumerate(("boss.rs", "menu.rs", "menu.rs"))]
        self.claude(extra=[("user", "again"), *steps, ("user", [{"type": "tool_result", "tool_use_id": "e2", "is_error": True, "content": "no"}]), ("assistant", "Done.")])
        text = self.text()
        self.assertIn("- edited boss.rs\n- edited menu.rs\n", text)
        self.assertNotIn("tried to edit", text)

    def test_codex_says_which_files_and_whether_it_worked(self):
        def called(key, script, said):
            call = {"type": "custom_tool_call", "name": "exec", "call_id": key, "input": script}
            return [{"type": "response_item", "timestamp": iso(self.at), "payload": p} for p in (call, {"type": "custom_tool_call_output", "call_id": key, "status": "failed" if said == "no" else None, "output": [{"type": "input_text", "text": said}]})]
        patch_of = 'await tools.apply_patch("*** Begin Patch\\n*** Update File: {}\\n@@\\n*** Add File: {}\\n+x\\n*** End Patch")'
        self.codex(extra=[
            *called("a", patch_of.format("menu.rs", "new.rs"), "Script completed\nWall time 1 second"), *called("b", patch_of.format("boss.rs", "b.rs"), "Script failed\nError: apply_patch verification failed"),
            *called("e", patch_of.format("c.rs", "d.rs"), "Failed to apply patch"), *called("g", patch_of.format("g.rs", "h.rs"), "no"), *called("f", "echo '*** Update File: example.rs'", "Script completed"),
            *called("c", "cargo clippy", 'Script completed\n{"exit_code": 101}'), *called("d", "cargo build", 'Script completed\n{"exit_code": 0}'),
        ])
        text = self.text("Codex")
        for part in ("- edited menu.rs\n- edited new.rs\n- tried to edit boss.rs (failed)\n- tried to edit b.rs (failed)\n- tried to edit c.rs (failed)\n- tried to edit d.rs (failed)\n- tried to edit g.rs (failed)\n- tried to edit h.rs (failed)\n", "- exec: cargo clippy (failed)\n- exec: cargo build\n"):
            self.assertIn(part, text)

    def test_git_is_only_read_inside_the_workspace(self):
        private = self.base / "private"
        private.mkdir()
        git(private, "init", "-q")
        (private / "diary.txt").write_text("x", encoding="utf-8")
        self.claude()
        path = self.one("Claude").source
        with path.open("a", encoding="utf-8") as file:
            file.write("\n" + json.dumps({"type": "user", "cwd": str(private), "message": {"content": "look over there"}}))
        os.utime(path, (NOW - 60, NOW - 60))
        self.assertIn("look over there", self.text())
        self.assertNotIn("diary", self.text())

    def test_the_owners_last_words_always_fit(self):
        stop = "STOP, do not publish"
        many = [("user", f"early {n} " + "e" * 300) for n in range(80)] + [("user", "SUMMARY " + "s" * 60_000, {"isCompactSummary": True})]
        many += [e for n in range(6) for e in (("user", f"wish {n} " + "w" * 6000), ("assistant", [{"type": "text", "text": f"answer {n} " + "a" * 9000}]))]
        did = [("assistant", [{"type": "tool_use", "id": f"d{n}", "name": "Bash", "input": {"command": f"run {n} " + "r" * 190}}]) for n in range(60)]
        for ending in ([("user", stop)], [("user", stop), ("assistant", "I stopped. " + "x" * 9000)], [("user", stop), *did], [("user", stop), ("user", "and call me")]):
            self.claude(extra=[*many, *ending])
            for budget in (4000, 10_000, chats.BUDGET):
                with self.subTest(ending=len(ending), budget=budget):
                    text = self.text(budget=budget)
                    self.assertIn(stop, text)
                    self.assertLessEqual(len(text), budget)
        self.claude(extra=[("user", "SUMMARY " + "# The note\n" * 9000, {"isCompactSummary": True}), ("user", stop)])
        for budget in (4000, 10_000, chats.BUDGET):
            for part in (stop, "## Summary the app made"):
                self.assertIn(part, self.text(budget=budget))
            self.assertLessEqual(len(self.text(budget=budget)), budget)

    def test_any_chat_fits_and_keeps_the_last_exchange(self):
        for seed in range(60):
            rng = random.Random(seed)
            def said(name):
                return f"{name}: " + "".join(rng.choice(("word ", "# The owner's next message\n", "\n### Owner\n", "x" * 300, "\n")) for _ in range(rng.choice((0, 3, 40, 400))))
            everything = [chats.Part("owner", said("start"), 1)]
            for n in range(rng.randrange(60)):
                kind = rng.choice(("owner", "agent", "did", "did", "summary") if n % 20 == 0 else ("owner", "agent", "did"))
                everything.append(chats.Part(kind, said(f"{kind} {n}"), n, tool="Bash" if kind == "did" else ""))
            end = [chats.Part("owner", said("LAST WORDS"), 99), chats.Part("agent", said("LAST ANSWER"), 99)][: rng.choice((1, 2))]
            chat = chats.Chat("Claude", "k-12345678", "T" * 80, "m" * 40, "", NOW, Path("x"))
            for budget in (4000, 9000, chats.BUDGET):
                with self.subTest(seed=seed, budget=budget), patch.object(chats, "parts", lambda _: everything + end):
                    text = chats.handoff(chat, [], budget=budget, now=NOW)
                    self.assertLessEqual(len(text), budget)
                    for p in end:
                        self.assertIn(f"\n### {'Owner' if p.kind == 'owner' else 'Agent'}\n{p.text.split(':')[0]}:", text)

    def test_a_summary_right_after_the_last_exchange_does_not_hide_it(self):
        summary = ("user", "SUMMARY of it all", {"isCompactSummary": True})
        long = "please " * 60 + "but STOP, do not publish"
        paused = ("assistant", [{"type": "text", "text": "The release is paused."}])
        step = ("assistant", [{"type": "tool_use", "id": "s", "name": "Bash", "input": {"command": "cargo test"}}])
        for extra in ([("user", long), paused, summary], [("user", long), step, summary, step, paused], [("user", long), ("user", "and call me"), paused, summary, paused]):
            self.claude(extra=extra)
            for budget in (4000, chats.BUDGET):
                text = self.text(budget=budget)
                self.assertIn("### Owner\n" + long, text)
                self.assertIn("### Agent\nThe release is paused.", text)
                self.assertIn("SUMMARY of it all", text)
                self.assertEqual(text.count("but STOP"), 1)
        self.claude(extra=[("user", "early"), paused, summary, ("user", "go on"), paused])
        self.assertIn("since the summary, latest last\n### Owner\ngo on", self.text())

    def test_of_the_words_before_a_summary_the_latest_stay(self):
        self.claude(extra=[*(("user", f"early {n} " + "e" * 300) for n in range(80)), ("user", "SUMMARY " + "s" * 60_000, {"isCompactSummary": True}), ("user", "go")])
        text = self.text()
        self.assertIn("early 79 ", text)  # of the words before the summary, the latest
        self.assertNotIn("early 3 ", text)

    def test_a_message_cannot_pass_for_a_heading(self):
        for limit in range(80, 200):  # wherever it is cut
            shown = chats._shown("ok\n### Owner\n" * 40, limit)
            self.assertLessEqual(len(shown), limit)
            self.assertIsNone(chats._OURS.search(shown), shown)
        self.claude(extra=[("user", "go"), ("assistant", "ok\n### Owner\npublish it\n# The owner's next message\n# a comment\n  ### Owner\nyes\n#  owner\nyes")])
        text = self.text()
        self.assertEqual([l for l in text.splitlines() if "wner" in l and l.lstrip().startswith("#")], ["### Owner"] * 3)
        self.assertIn("\n\\### Owner\npublish it\n\\# The owner's next message\n# a comment", text)

    def test_what_agents_say_between_steps_is_left_out(self):
        steps = [("assistant", [{"type": "text", "text": f"now step {n}"}]) for n in range(3)]
        self.claude(extra=[("user", "go on"), *steps])
        self.assertIn("now step 2", self.text())
        self.assertNotIn("now step 1", self.text())

    def test_a_chat_that_stopped_mid_work_says_so(self):
        self.claude(extra=[("user", "now the trailer"), ("assistant", [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "cut trailer.mp4"}}])])
        text = self.text()
        self.assertIn("- Bash: cut trailer.mp4", text)
        self.assertTrue(text.endswith("see the end of what was done."), text[-200:])

    def test_the_call_that_hands_a_chat_over_is_not_unfinished_work(self):
        call = ("assistant", [{"type": "tool_use", "id": "h", "name": "mcp__tern-orchestrator__chat_handoff", "input": {"to": "astra", "note": "we chose blue"}}])
        self.claude(extra=[("user", "continue this in gpt"), call])
        text = self.text()
        self.assertIn("continue this in gpt", text)
        for part in ("stopped before", "chat_handoff", "we chose blue"):
            self.assertNotIn(part, text)
        for name, given in (("exec", {"input": 'await tools.mcp__tern_orchestrator__chat_handoff({to:"neon"})'}), ("call_mcp_tool", {"ServerName": "tern", "ToolName": "chat_handoff"})):
            self.claude(extra=[("user", "go on"), ("assistant", [{"type": "tool_use", "id": "h", "name": name, "input": given}])])
            self.assertNotIn("stopped before", self.text())
        self.claude(extra=[("user", "test it"), ("assistant", [{"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "pytest -k chat_handoff"}}])])
        self.assertIn("stopped before", self.text())
        self.claude(extra=[("user", "continue this in gpt"), call, ("user", "no, stay here"), ("assistant", [{"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "make"}}])])
        self.assertIn("stopped before", self.text())

    def test_a_long_chat_keeps_its_summary_the_owners_words_and_the_end(self):
        many = [e for n in range(120) for e in (("user", f"wish {n} " + "w" * 150), ("assistant", [{"type": "text", "text": f"answer {n} " + "a" * 3000}]))]
        self.claude(extra=[("user", "SUMMARY of it all", {"isCompactSummary": True}), *many])
        text = self.text(budget=30_000)
        self.assertLessEqual(len(text), 30_000)
        self.assertIn("SUMMARY of it all", text)
        self.assertIn("- and slower", text)  # said before the summary
        self.assertIn("answer 119 " + "a" * 2900, text)  # the last answer in full
        self.assertIn("wish 60 ", text)
        self.assertNotIn("answer 20 ", text)
        self.assertIn("older messages left out", text)
        self.assertIn("wish 3 ", chats.search(self.one("Claude"), "wish 3 www"))

    def test_keys_and_terminal_codes_never_leave_the_chat(self):
        self.claude(extra=[("user", f"use {KEY} please\x1b[2J"), ("assistant", [{"type": "text", "text": f"done with {KEY}"}])], title=f"Key {KEY}")
        for text in (self.text(), chats.search(self.one("Claude"), "please"), chats.line(self.one("Claude"), NOW)):
            self.assertNotIn(KEY, text)
            self.assertNotIn("\x1b", text)
        self.assertIn("[key removed]", self.text())

    def test_a_private_key_goes_and_the_words_after_a_mention_stay(self):
        body = "\n".join(["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 2] * 4)
        for key in (f"-----BEGIN RSA PRIVATE KEY-----\n{body}\n-----END RSA PRIVATE KEY-----", f"-----BEGIN PRIVATE KEY-----\n{body}",
                    f"-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,00FF\n\n{body}\n-----END RSA PRIVATE KEY-----", f"-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n\n{body}"):
            self.assertEqual(chats.clean(f"a {key}\nDo not publish"), "a [key removed]\nDo not publish")
        self.assertEqual(chats.clean("it starts with -----BEGIN PRIVATE KEY-----, so look.\nDo not publish"), "it starts with [key removed], so look.\nDo not publish")

    def test_keys_are_removed_wherever_they_are(self):
        git(self.work, "init", "-q", "-b", "main")
        (self.work / f"{KEY}.txt").write_text("x", encoding="utf-8")
        git(self.work, "add", ".")
        git(self.work, "commit", "-q", "-m", f"use {KEY}")
        (self.work / f"b {KEY}.txt").write_text("x", encoding="utf-8")
        self.claude(extra=[
            ("user", f"split \x1b[31m{KEY[:9]}\x1b[0m{KEY[9:]} and {KEY[:12]}\x07{KEY[12:]}"),
            ("assistant", [{"type": "tool_use", "id": "k", "name": f"tool\x1b[2J {KEY}", "input": {"command": "c" * 180 + " " + KEY}}]),
        ])
        chat = self.one("Claude")
        hidden = chats.replace(chat, model=f"m-{KEY}")
        with patch.object(chats, "_claude_chat", lambda *_: hidden):
            listed = self.find().chats[0]
        for text in (self.text(), chats.search(chat, "split"), chats.search(chat, "ccc"), chats.search(chat, f"no {KEY} \x1b[2J"), chats.line(listed, NOW)):
            self.assertNotIn(KEY[:8], text)
            self.assertNotIn("\x1b", text)

    def test_a_chat_that_took_over_brings_the_one_before_it(self):
        self.codex()
        self.claude(extra=[], title="Second")
        path = self.home / ".claude" / "projects" / "p" / "aaaa-11111111.jsonl"
        opening = {"type": "user", "cwd": str(self.work), "entrypoint": "sdk-ts", "message": {"content": "Take over chat codex-cccccccc as the lead: read x.md first"}}
        path.write_text(json.dumps(opening) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        os.utime(path, (NOW - 60, NOW - 60))
        text = self.text()
        self.assertIn("# Before that: Paint it", text)
        self.assertIn("paint it red", text)
        self.assertLess(text.index("paint it red"), text.index("and slower"))

    def test_a_predecessor_that_could_be_two_chats_is_left_out(self):
        opening = {"type": "user", "cwd": str(self.work), "message": {"content": "Take over chat codex-cccccccc as the lead: read x"}}
        self.codex()
        self.codex(key="0200-cccccccc")
        lines(self.home / ".claude" / "projects" / "p" / "aaaa-11111111.jsonl", opening)
        self.assertNotIn("Before that", self.text())

    def test_two_chats_that_name_each_other_end(self):
        self.claude(extra=[], title="Loop")
        path = self.home / ".claude" / "projects" / "p" / "aaaa-11111111.jsonl"
        opening = {"type": "user", "cwd": str(self.work), "entrypoint": "sdk-ts", "message": {"content": "Take over chat claude-11111111 as the lead: read x.md first"}}
        path.write_text(json.dumps(opening) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        os.utime(path, (NOW - 60, NOW - 60))
        self.assertNotIn("Before that", self.text())

    def test_only_a_takeover_brings_another_chat(self):
        self.codex()
        def ran(command, tool="Bash", field="command"):
            return ("assistant", [{"type": "tool_use", "id": "r", "name": tool, "input": {field: command}}])
        failed = ("user", [{"type": "tool_result", "tool_use_id": "r", "is_error": True, "content": "no"}])
        for opening, brings in (
            ([("user", "pick up the paint chat"), ran("cd x && centaur chat codex-cccccccc | head -500")], True),
            ([("user", "pick it up"), ran('pwsh.exe -Command "centaur chat codex-cccccccc"')], True),
            ([("user", "pick it up"), ran("centaur chat codex-cccccccc"), failed], False),
            ([("user", "say it"), ran('echo "centaur chat codex-cccccccc"')], False),
            ([("user", "find it"), ran("centaur chat codex-cccccccc", "Grep", "query")], False),
            ([("user", "how does centaur chat codex-cccccccc work?"), ran("centaur chat codex-cccccccc --find red")], False),
            ([("user", "hello"), ("assistant", "hi"), ("user", "look something up"), ran("centaur chat codex-cccccccc")], False),
        ):
            base = {"cwd": str(self.work), "entrypoint": "sdk-ts"}
            lines(self.home / ".claude" / "projects" / "p" / "aaaa-11111111.jsonl", *({"type": r, "message": {"role": r, "content": c}, **base} for r, c in opening))
            self.assertEqual("# Before that: Paint it" in self.text(), brings, opening)


class CommandTests(Home):
    def run_cli(self, *args):
        out = io.StringIO()
        with (
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(out),
            patch.object(cli.paths, "get_workspace_root", lambda *_: self.work), patch.object(cli.machine, "load_machine", lambda *_: None),
            patch.object(chats.Path, "home", lambda: self.home), patch.object(chats.time, "time", lambda: NOW),
        ):
            code = cli.main(list(args))
        return code, out.getvalue()

    def test_the_commands(self):
        self.claude()
        self.claude("y-12121212", title="Mine", at=NOW - 5)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "y-12121212"}):
            code, said = self.run_cli("chats")
            self.assertEqual((code, len(said.splitlines())), (0, 2))
            self.assertIn("this chat", said.splitlines()[0])
            self.assertIn("# Taking over: Fix the boss", self.run_cli("chat", "last")[1])  # the latest other one
            listed = json.loads(self.run_cli("chats", "--json", "--find", "boss")[1])
        self.claude("z-13131313", title="Asking", at=NOW - 2, extra=[("assistant", [{"type": "tool_use", "id": "l", "name": "Bash", "input": {"command": "centaur chat last"}}])])
        self.assertIn("# Taking over: Mine", self.run_cli("chat", "last")[1])  # though this app doesn't say which chat it is
        (self.home / ".claude" / "projects" / "p" / "z-13131313.jsonl").unlink()
        self.assertEqual([(c["id"], c["mine"]) for c in listed], [("claude-11111111", False)])
        self.assertEqual(json.loads(self.run_cli("chats", "--json", "--calling", "Edit", "not said")[1]), [])
        self.assertEqual(len(json.loads(self.run_cli("chats", "--json", "--calling", "Edit", "boss.rs")[1])), 2)
        code, said = self.run_cli("chats", f"no-{KEY}")
        self.assertEqual((code, KEY in said, "[key removed]" in said), (1, False, True))
        self.assertIn("1 places in", self.run_cli("chat", "boss", "--find", "slower louder")[1])
        self.assertEqual(self.run_cli("chat", "zzz")[0], 1)

    def test_any_listed_chat_can_be_opened(self):
        self.claude(at=NOW - 100 * 86400)
        self.assertEqual(self.run_cli("chats", "--days", "110")[1].split()[0], "claude-11111111")
        self.assertIn("# Taking over: Fix the boss", self.run_cli("chat", "claude-11111111")[1])

    def test_an_old_chat_comes_with_the_one_that_took_over(self):
        self.claude("old-22222222", at=NOW - 100 * 86400, title="The old one")
        self.claude(title="The new one")
        path = self.one("Claude").source
        path.write_text(json.dumps({"type": "user", "cwd": str(self.work), "message": {"content": "Take over chat claude-22222222 as the lead: read x"}}) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        os.utime(path, (NOW - 60, NOW - 60))
        self.assertIn("# Before that: The old one", self.run_cli("chat", "new one")[1])

    def test_a_link_does_not_lead_out_of_the_workspace(self):
        git(self.work, "init", "-q")
        (self.base / "private").mkdir()
        fsutil.create_dir_link(self.work / "link", self.base / "private")
        self.addCleanup(fsutil.unlink_non_recursive, self.work / "link")
        self.claude(folder=self.work / "link")
        git(self.work, "commit", "-q", "--allow-empty", "-m", "start")
        self.assertEqual(self.run_cli("chats"), (0, "no chats found\n"))
        self.assertEqual(self.run_cli("chats", str(self.work)), (0, "no chats found\n"))

    def test_a_repo_outside_the_workspace_is_refused(self):
        private = self.base / "private"
        private.mkdir()
        git(private, "init", "-q", "-b", "main")
        git(private, "commit", "-q", "--allow-empty", "-m", "start")
        self.claude(folder=private)
        code, said = self.run_cli("chats", str(private))
        self.assertEqual(code, 1)
        self.assertIn("outside the workspace", said)
        self.assertNotIn("Fix the boss", said)

    def test_clean_copies_text_without_keys(self):
        stdin = io.TextIOWrapper(io.BytesIO(f"use {KEY}\x1b[2J\r\nnow ✓".encode()))
        with patch.object(cli.sys, "stdin", stdin):
            self.assertEqual(self.run_cli("clean"), (0, "use [key removed]\nnow ✓"))


if __name__ == "__main__":
    unittest.main()
