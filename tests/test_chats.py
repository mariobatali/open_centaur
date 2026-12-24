"""`centaur chats` and `centaur chat`: every app's saved chats, and what the next lead reads."""

import contextlib
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from centaur_style import chats, cli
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

    def codex(self, source="vscode", key="0199-cccccccc", first="paint it", folder=None):
        path = self.home / ".codex" / "sessions" / f"rollout-{key}.jsonl"
        mark = {"internal_chat_message_metadata_passthrough": {"content_item_kinds": ["user.instructions", "user.text"]}}
        lines(
            path,
            {"type": "session_meta", "timestamp": iso(self.at), "payload": {"cwd": str(self.work)}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "message", "role": "user", "content": [{"text": "# AGENTS.md rules"}, {"text": "paint it red"}], **mark}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "message", "role": "user", "content": [{"text": "<environment_context>x"}]}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "custom_tool_call", "name": "exec", "input": "cargo test"}},
            {"type": "response_item", "timestamp": iso(self.at), "payload": {"type": "message", "role": "assistant", "content": [{"text": "It is red."}]}},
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

    def test_a_chat_is_found_by_what_it_just_said(self):
        self.claude()
        self.assertTrue(chats.holds(self.one("Claude"), "louder and slower"))
        self.assertFalse(chats.holds(self.one("Claude"), "never said"))
        self.assertEqual(chats.own_key({"CLAUDE_CODE_SESSION_ID": "", "CODEX_THREAD_ID": "k"}), "k")


class HandoffTests(Home):
    def text(self, app="Claude", **kw):
        return chats.handoff(self.one(app), self.find().chats, now=NOW, **kw)

    def test_it_says_where_things_stand(self):
        git(self.work, "init", "-q", "-b", "main")
        (self.work / "boss.rs").write_text("loud", encoding="utf-8")
        self.claude()
        text = self.text()
        for part in ("# Taking over: Fix the boss", "on main: 1 uncommitted", "?? boss.rs", "- edited boss.rs", "### Owner\nand slower", "### Agent\nThe boss is louder and slower."):
            self.assertIn(part, text)
        for part in ("secret plan", "helper", "stopped before"):
            self.assertNotIn(part, text)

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

    def test_a_long_chat_keeps_its_summary_the_owners_words_and_the_end(self):
        many = [e for n in range(120) for e in (("user", f"wish {n} " + "w" * 150), ("assistant", [{"type": "text", "text": f"answer {n} " + "a" * 3000}]))]
        self.claude(extra=[("user", "SUMMARY of it all", {"isCompactSummary": True}), *many])
        text = self.text(budget=30_000)
        self.assertLess(len(text), 32_000)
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

    def test_two_chats_that_name_each_other_end(self):
        self.claude(extra=[], title="Loop")
        path = self.home / ".claude" / "projects" / "p" / "aaaa-11111111.jsonl"
        opening = {"type": "user", "cwd": str(self.work), "entrypoint": "sdk-ts", "message": {"content": "Take over chat claude-11111111 as the lead"}}
        path.write_text(json.dumps(opening) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        os.utime(path, (NOW - 60, NOW - 60))
        self.assertNotIn("Before that", self.text())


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
        self.assertEqual([(c["id"], c["mine"]) for c in listed], [("claude-11111111", False)])
        self.assertEqual(json.loads(self.run_cli("chats", "--json", "--saying", "not said")[1]), [])
        self.assertIn("1 places in", self.run_cli("chat", "boss", "--find", "slower louder")[1])
        self.assertEqual(self.run_cli("chat", "zzz")[0], 1)


if __name__ == "__main__":
    unittest.main()
