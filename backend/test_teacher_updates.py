"""Keep reconnect bursts cheap without dropping final teacher answer history."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import main

TASK = {
    "id": "teacher-load",
    "type": "choice",
    "title": "Test",
    "prompt": "Pick B",
    "options": ["A", "B"],
    "answer": 1,
    "level": 1,
}


class TeacherUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_burst_does_not_send_full_state_per_student(self):
        game = main.Game()
        game.send = AsyncMock()
        game.broadcast_teacher = AsyncMock()
        connections = [object() for _ in range(60)]
        with patch.dict(main.config["qrRotation"], enabled=False):
            for idx, ws in enumerate(connections):
                await game.handle_student(ws, {"type": "join", "nick": f"Class {idx}"}, "127.0.0.1")
            game.session.update(status="running", test=True)
            game.order = [TASK]
            game.round = 0
            for idx, ws in enumerate(connections):
                await game.on_student_disconnect(ws)
                await game.handle_student(
                    object(), {"type": "join", "nick": f"Class {idx}"}, "127.0.0.1"
                )
        self.assertEqual(len(game.students), 60)
        self.assertTrue(game._teacher_dirty)
        game.broadcast_teacher.assert_not_awaited()
        joined = [c.args[1] for c in game.send.call_args_list if c.args[1]["type"] == "joined"]
        self.assertEqual(len(joined), 120)

    async def test_connection_logs_correlate_reconnect_without_identity_or_token(self):
        game = main.Game()
        game.send = AsyncMock()
        first, second = object(), object()
        with (
            patch.dict(main.config["qrRotation"], enabled=False),
            self.assertLogs(main.connection_log, level="INFO") as logs,
        ):
            await game.handle_student(first, {"type": "join", "nick": "Private Name"}, "127.0.0.1")
            await game.on_student_disconnect(first)
            await game.handle_student(
                second,
                {
                    "type": "join",
                    "nick": "Private Name",
                    "token": "SECRET",
                    "recovery": "heartbeat_timeout",
                },
                "127.0.0.1",
            )
        records = [json.loads(line.split("connection ", 1)[1]) for line in logs.output]
        self.assertEqual([r["event"] for r in records], ["joined", "reconnected"])
        self.assertEqual(records[0]["participant"], records[1]["participant"])
        self.assertEqual(records[1]["recovery"], "heartbeat_timeout")
        self.assertNotIn("Private Name", str(logs.output))
        self.assertNotIn("SECRET", str(logs.output))
        self.assertNotIn("127.0.0.1", str(logs.output))

    async def test_full_history_is_only_built_and_sent_after_finish(self):
        game = main.Game()
        game.send = AsyncMock()
        with patch.dict(main.config["qrRotation"], enabled=False):
            await game.handle_student(object(), {"type": "join", "nick": "Student"}, "127.0.0.1")
        game.session.update(status="running", test=True)
        game.order = [TASK]
        game.round = 0
        game.by_nick["Student"]["answers"][0] = {
            "answered": True,
            "correct": True,
            "points": 100,
            "ansText": "B",
            "ms": 100,
        }
        teacher = object()
        game.teachers.add(teacher)
        game.session_details = Mock(wraps=game.session_details)
        await game.broadcast_teacher()
        live = game.send.call_args.args[1]
        self.assertEqual(live["details"], [])
        self.assertEqual(live["leaderboard"][0]["answers"], [])
        game.session_details.assert_not_called()
        game.session["status"] = "finished"
        await game.broadcast_teacher()
        final = game.send.call_args.args[1]
        self.assertEqual(final["details"][0]["responses"][0]["answer"], "B")
        self.assertTrue(final["leaderboard"][0]["answers"][0]["correct"])
        game.session_details.assert_called_once()

    async def test_live_state_carries_question_text_and_server_clock(self):
        game = main.Game()
        game.send = AsyncMock()
        game.teachers.add(object())
        game.session.update(status="running", test=True)
        game.order = [TASK]
        game.round = 0
        game.round_perm = [1, 0]
        game.round_deadline = 9_999_999_999_999
        await game.broadcast_teacher()
        live = game.send.call_args.args[1]
        self.assertEqual(live["currentPrompt"], "Pick B")
        self.assertEqual(live["currentOptions"], ["B", "A"])
        self.assertEqual(live["deadline"], game.round_deadline)
        self.assertEqual(live["pauseRemaining"], 0)
        self.assertGreater(live["serverTime"], 0)

        game._schedule = Mock()
        game.broadcast_students = AsyncMock()
        game.round_deadline = live["serverTime"] + 20_000
        await game.pause_round()
        paused = game.send.call_args.args[1]
        self.assertEqual(paused["deadline"], 0)
        self.assertTrue(19_000 < paused["pauseRemaining"] <= 20_000)
        await game.add_round_time(15_000)
        extended = game.send.call_args.args[1]
        self.assertEqual(extended["pauseRemaining"], paused["pauseRemaining"] + 15_000)
        await game.resume_round()
        resumed = game.send.call_args.args[1]
        self.assertEqual(resumed["pauseRemaining"], 0)
        self.assertEqual(resumed["deadline"], game.round_deadline)
        self.assertTrue(
            34_000 < resumed["deadline"] - resumed["serverTime"] <= 35_000,
            "the resumed deadline keeps the frozen remainder plus the added time",
        )

        game.intermission = True
        await game.broadcast_teacher()
        self.assertEqual(game.send.call_args.args[1]["deadline"], 0)


if __name__ == "__main__":
    unittest.main()
