"""Exercise the chat's in-process MCP server without a Claude account or a network connection."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import httpx
from mcp.client import Client


def setUpModule():
    # The app opens its stores at import time. Never use a player's games, chats or login.
    home = Path(unittest.enterModuleContext(tempfile.TemporaryDirectory()))
    unittest.enterModuleContext(patch.dict(os.environ, COACH_HOME=str(home), COACH_DATA=str(home / "app")))
    global chat, config, engine, jobs, repertoire
    from coach.chat import chat
    from coach.common import config, jobs
    from coach.engine import engine
    from coach.openings import repertoire
    if config.HOME != home or config.DATA != home / "app":
        raise RuntimeError("coach was already loaded with a different data folder")

    # Both the game history and the report subprocess use these data.
    config.FILE.write_text('lichess_user = "player"\n')
    game = {"id": "sample", "moves": "e4 e5", "players": {"white": {"user": {"id": "player"}}}, "pgn": "raw data"}
    config.GAMES.parent.mkdir(exist_ok=True)
    config.GAMES.write_text(json.dumps(game) + "\n")
    row = {"game": "sample", "move_no": 1, "material": 78, "win_loss": 0, "win_after": 50, "clock_cs": None, "best": "e5"}
    config.MOVES.parent.mkdir(exist_ok=True)
    config.MOVES.write_text("".join(json.dumps({**row, "is_user": mine}) + "\n" for mine in (True, False)))


class ChatToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = chat.Chat({"id": "test"})
        servers = chat.CHATS._options(self.chat).mcp_servers
        if not isinstance(servers, dict) or "instance" not in servers["board"]:
            self.fail("missing in-process board server")
        self.server = servers["board"]["instance"]

    async def call(self, tool, *, error=False, **args) -> Any:
        async with Client(self.server) as client:
            result = await client.call_tool(tool, args)
        self.assertEqual(result.is_error, error, result.content)
        block = result.content[0]
        if block.type != "text":
            self.fail(f"unexpected tool result: {block.type}")
        return block.text if error else json.loads(block.text)

    def test_new_and_resumed_sessions_are_chess_only(self):
        for session in (None, "previous-session"):
            with self.subTest(session=session):
                self.chat.session_id = session
                options = chat.CHATS._options(self.chat)
                self.assertEqual(options.resume, session)
                self.assertEqual(options.tools, [])
                self.assertTrue(options.strict_mcp_config)
                if not isinstance(options.mcp_servers, dict):
                    self.fail("expected only in-process MCP")
                self.assertEqual(list(options.mcp_servers), ["board"])
                self.assertEqual(options.mcp_servers["board"].get("type"), "sdk")
                self.assertEqual(options.allowed_tools, ["mcp__board"])
                self.assertEqual(options.permission_mode, "dontAsk")
                self.assertIsNone(options.can_use_tool)
                self.assertEqual(options.setting_sources, [])
                self.assertEqual(options.add_dirs, [])
                self.assertTrue(options.verbatim_prompts)
                self.assertIn("disable-slash-commands", options.extra_args)
                self.assertNotIn(str(config.HOME), str(options.system_prompt))

    def web_client(self):
        from coach.entry.server import app
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")

    async def test_old_permission_requests_are_read_only(self):
        entry = {"kind": "permission", "state": "pending", "req": "old", "tool": "Write"}
        with patch.object(chat, "load_json", return_value=[entry]):
            legacy = chat.Chat({"id": "legacy"})
        self.assertEqual(legacy.entries[0]["state"], "denied")
        with patch.dict(chat.CHATS.chats, legacy=legacy):
            async with self.web_client() as web:
                response = await web.post("/api/chat/legacy/permission", json={"req": "old", "allow": True})
        self.assertEqual(response.status_code, 404)

    async def test_board_server_only_exposes_chess_operations(self):
        async with Client(self.server) as client:
            tools = (await client.list_tools()).tools
        self.assertEqual({t.name for t in tools}, {
            "board_state", "show", "add_line", "annotate", "goto", "edit", "analyse", "puzzles",
            "games", "run_job", "job_status", "opening_explorer", "repertoire_state", "repertoire_add",
            "repertoire_edit", "repertoire_section", "repertoire_notes", "repertoire_chapter", "repertoire_play",
        })
        self.assertIn("this_chat_boards", await self.call("board_state"))
        self.assertIn("total", await self.call("puzzles", action="stats"))

    async def test_analysis(self):
        if not shutil.which(engine.STOCKFISH):
            self.skipTest("Stockfish not installed")
        self.addCleanup(engine.ENGINE.close)
        data = await self.call("analyse", position="start", lines=1, seconds=0.2)
        self.assertTrue(data["lines"][0]["moves"])

    async def test_jobs_accept_only_known_kinds_and_no_extra_arguments(self):
        with patch.object(jobs, "start", side_effect=AssertionError) as start:
            for args in ({}, {"kind": "other"}, {"kind": "report", "path": "other.py"}, {"kind": "report", "args": []}):
                with self.subTest(args=args):
                    await self.call("run_job", error=True, **args)
            start.assert_not_awaited()

    async def test_job_runner_rechecks_the_job_kind(self):
        # The same runner backs the app's HTTP API, where no MCP schema is involved.
        async with self.web_client() as web:
            for kind in ("other", "scripts/report.py", ["report"]):
                response = await web.post("/api/job", json={"kind": kind})
                self.assertEqual(response.status_code, 400)
                self.assertIn("unknown job", response.json()["error"])

    async def test_report_runs_on_sample_game(self):
        with patch.object(jobs, "JOBS", {}):
            job = (await self.call("run_job", kind="report"))["started"]
            async with asyncio.timeout(10):
                while job["status"] == "running":
                    await asyncio.sleep(0.02)
                    job = await self.call("job_status", id=job["id"])
            self.assertEqual(job["status"], "done", job["tail"])
            self.assertIn("games analysed: 1, user moves: 1", job["tail"])

    async def test_games_returns_summaries_and_moves_by_id_only(self):
        history = await self.call("games")
        self.assertEqual(history["games"][0]["id"], "sample")
        detail = await self.call("games", id="sample")
        self.assertEqual(detail["moves"], ["e4", "e5"])
        self.assertNotIn("pgn", detail)
        await self.call("games", error=True, id="unknown")
        await self.call("games", error=True, path="other.json")

    async def test_history_pages_across_finished_and_stored_games(self):
        stored = [{"id": str(i)} for i in range(10)]
        finished = Mock(id="new", playing=False)
        live = Mock(id="live", playing=True)
        with (patch.object(chat.review, "stored_games", return_value=stored),
              patch.object(chat.review.live.L, "games", {"new": finished, "live": live}),
              patch.object(chat.review, "_live_summary", return_value={"id": "new", "date": 1})):
            first = await self.call("games")
            second = await self.call("games", offset=10)
            self.assertEqual(first["total"], 11)
            self.assertEqual([g["id"] for g in first["games"]], ["new", *map(str, range(9))])
            self.assertEqual([g["id"] for g in second["games"]], ["9"])

    async def test_lesson_catch_up_is_limited_to_missed_dialogue_in_its_section(self):
        rep = repertoire.Repertoire()
        here = rep.add_section("white", "e4", "King pawn")["id"]
        other = rep.add_section("white", "d4", "Queen pawn")["id"]
        chats = {"test": self.chat}
        rep.d["lessons"]["test"] = {"section": here}
        for cid, section in [("missed", here), ("recorded", here), ("unrelated", other)]:
            rep.d["lessons"][cid] = {"section": section, "notes_at": 2 if cid == "recorded" else 0}
            chats[cid] = chat.Chat({"id": cid})
            chats[cid].entries = [{"kind": "user", "text": cid, "ts": 1}, {"kind": "tool", "summary": "private"},
                                  {"kind": "assistant", "text": "answer", "ts": 1}]
        with patch.object(repertoire, "REP", rep), patch.object(chat.CHATS, "chats", chats):
            prompt = chat.CHATS._options(self.chat).system_prompt
            self.assertNotIn(str(config.HOME), str(prompt))
            state = await self.call("repertoire_state")
            self.assertEqual(state["section"]["lessons_to_catch_up"],
                             [[{"role": "user", "text": "missed"}, {"role": "assistant", "text": "answer"}]])
            self.assertNotIn("lessons_to_catch_up", (await self.call("repertoire_state", section=other))["section"])
            await self.call("repertoire_notes", text="Updated notes")
            self.assertNotIn("lessons_to_catch_up", (await self.call("repertoire_state"))["section"])

    async def test_live_game_lock_covers_history_and_jobs(self):
        with patch.object(chat.S, "lock", "playing"), patch.object(jobs, "start") as start:
            for name, args in [("games", {}), ("run_job", {"kind": "report"}), ("job_status", {})]:
                self.assertEqual(await self.call(name, error=True, **args), "playing")
            start.assert_not_awaited()
