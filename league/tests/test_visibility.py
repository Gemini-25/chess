"""Unit tests: the gate (result hiding, docs/m5-spectator.md 7)."""

import os
import re
import unittest

import common
import spectator as sp
from cec.broadcast import visibility as gate
from cec.source import PlayerInfo

FORBIDDEN_KEYS = (
    "flaw", "pack_level", "style_window_cp", "base_personality", "adjudication_log", "wall_ms", "cpu_ms",
    "fingerprint", "player_fingerprint", "referee_fingerprint", "done_seq", "game_id", "referee_calls",
    "job_hash", "profile_hash", "private", "qnodes", "secret",
)


def record(plies=10, events=()):
    job = {"job_id": "g", "white": {"profile": {"name": "a"}}, "black": {"profile": {"name": "b"}},
           "opening": {"fen": sp.START_FEN, "id": 1}, "seed": 1, "base_budget": 1000}

    class _Src:
        def profile_hash(self, key):
            return key

    return sp.synthetic_result(_Src(), job, plies, "0-1", "checkmate", events)


def keys_of(obj):
    out = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            out.add(key)
            out |= keys_of(value)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            out |= keys_of(value)
    return out


class GateUnitTest(unittest.TestCase):
    def test_moves_and_lines_up_to_the_position(self):
        rec = record(10)
        self.assertEqual(gate.visible_moves(rec, gate.Position("pregame", 5)), [])
        moves = gate.visible_moves(rec, gate.Position("live", 4))
        self.assertEqual([m["ply"] for m in moves], [1, 2, 3, 4])
        for m in moves:
            self.assertEqual(set(m), set(gate.MOVE_FIELDS) | {"info"})
            self.assertEqual(set(m["info"]), {"family"})  # stop, qnodes, secret are not listed
        lines = gate.visible_lines(rec, gate.Position("live", 4, 0))
        self.assertEqual(sorted(lines), [1, 2, 3, 4])
        lines = gate.visible_lines(rec, gate.Position("live", 4, 2))
        self.assertEqual(len(lines[5]), 2)
        # Never the last line of the next move, even if think_shown is too big.
        lines = gate.visible_lines(rec, gate.Position("live", 4, 99))
        self.assertEqual(len(lines[5]), len(rec["moves"][4]["lines"]) - 1)
        self.assertNotIn(5, gate.visible_lines(rec, gate.Position("postgame", 4, 2)))

    def test_events_appear_when_known(self):
        events = [
            {"ply": 3, "kind": "blunder", "side": "w", "confirmed": True,
             "data": {"loss_cp": 250, "before_cp": 0, "after_cp": -250, "recheck_before_cp": 1}},
            {"ply": 4, "kind": "sacrifice", "side": "b", "confirmed": True,
             "data": {"material_drop": 3, "quiet_after_ply": 7, "quiet_before_ply": 2}},
            {"ply": 5, "kind": "reversal", "side": "b", "confirmed": True, "data": {"confirmed_ply": 9}},
            {"ply": 2, "kind": "blunder", "side": "b", "confirmed": False, "data": {}},
        ]
        rec = record(10, events)
        kinds = lambda ply: [(e["kind"], e["ply"]) for e in gate.visible_events(rec, gate.Position("live", ply))]
        self.assertEqual(kinds(2), [])
        self.assertEqual(kinds(3), [("blunder", 3)])
        self.assertEqual(kinds(6), [("blunder", 3)])
        self.assertEqual(kinds(7), [("blunder", 3), ("sacrifice", 4)])
        self.assertEqual(kinds(9), [("blunder", 3), ("sacrifice", 4), ("reversal", 5)])
        shown = gate.visible_events(rec, gate.Position("live", 9))
        self.assertNotIn("recheck_before_cp", shown[0]["data"])
        self.assertNotIn("quiet_before_ply", shown[1]["data"])

    def test_header_hides_start_score_and_result_until_their_phase(self):
        writer, source, _ = sp.make_league(os.path.join(self._tmp(), "h.sqlite"))
        self.addCleanup(writer.close)
        rnd = source.round(1)
        slot = rnd.games()[0]
        rec = sp.synthetic_result(source, slot.job, 12, "1-0")
        book = source.ratings([])
        players = {p.key: gate.public_player(p) for p in source.players()}
        budgets = source.job_budgets(slot.job)
        opening = source.opening_info(slot.job)
        for phase, start, result in (("scheduled", False, False), ("pregame", False, False), ("live", True, False),
                                     ("postgame", True, True), ("done", True, True)):
            header = gate.game_header(slot, gate.Position(phase, 3), players, book, budgets, opening, rec, 1)
            self.assertEqual(header["start_ref_cp"] is not None, start, phase)
            self.assertEqual(header["result"] is not None, result, phase)
        # The header of a game that is not computed is the same as of one
        # that is (nothing from the stored game before "live").
        computed = gate.game_header(slot, gate.Position("pregame"), players, book, budgets, opening, rec, 1)
        missing = gate.game_header(slot, gate.Position("pregame"), players, book, budgets, opening, None, 1)
        self.assertEqual(computed, missing)

    def _tmp(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory(prefix="cec-test-")
        self.addCleanup(tmp.cleanup)
        return tmp.name

    def test_public_player_allow_list(self):
        info = PlayerInfo(
            key="x", name="X", family="mcts", personality={"aggression": 120, "secret_axis": 5},
            abilities={"calc": 7, "vision": 3}, stage=2, state="peak", awakened_since=1, division=1,
            private={"profile": {"talent": {"flaw": "glass_mental", "pack_level": 2}}},
        )
        out = gate.public_player(info)
        self.assertEqual(set(out["abilities"].values()), {20})
        self.assertNotIn("secret_axis", out["personality"])
        self.assertFalse(keys_of(out) & set(FORBIDDEN_KEYS))
        plain = gate.public_player(PlayerInfo("y", "Y", "alphabeta", {}, {"calc": 7}, 0, "normal", None, 2))
        self.assertEqual(plain["abilities"]["calc"], 7)
        self.assertFalse(plain["awakened"])

    def test_listing_rules(self):
        self.assertFalse(gate.game_listed(gate.Position("scheduled"), "watch", introduced=False))
        self.assertTrue(gate.game_listed(gate.Position("scheduled"), "watch", introduced=True))
        self.assertFalse(gate.game_listed(gate.Position("scheduled"), "fast", introduced=True))
        self.assertTrue(gate.game_listed(gate.Position("done"), "fast", introduced=True))


class BroadcastSpoilerTest(common.TempDirTestCase):
    """Runs the room and checks every message against the broadcast
    position at the time it was sent."""

    def test_no_message_runs_ahead_of_the_broadcast(self):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("s.sqlite"), speed=5.0)
        self.addCleanup(writer.close)
        room.command("start")
        room.step(clk.now)
        seen_moves = {}
        result_seen = set()
        positions = {}
        for _ in range(600):
            start = len(hub.messages)
            room.step(clk.advance(0.2))
            for game in (room.round.games() if room.round else []):
                positions[game.slot.job_id] = (game.position.phase, game.position.visible_ply,
                                               game.plies, game.position.think_shown)
            for channel, msg in hub.messages[start:]:
                kind = msg["type"]
                gid = msg.get("gid")
                if kind == "move":
                    phase, visible, plies, _ = positions[gid]
                    self.assertLessEqual(msg["ply"], visible)
                    self.assertEqual(msg["ply"], seen_moves.get(gid, 0) + 1)
                    seen_moves[gid] = msg["ply"]
                if kind == "think":
                    # Thinking lines of move p come after move p - 1 and
                    # before move p, in the order of the messages.
                    self.assertEqual(msg["ply"], seen_moves.get(gid, 0) + 1)
                    lines = room._find(gid).record["moves"][msg["ply"] - 1]["lines"]
                    self.assertLess(msg["line"], len(lines) - 1)
                    self.assertNotIn("lines", msg)
                if kind in ("phase", "game"):
                    header = msg["header"]
                    if header["result"] is not None:
                        self.assertIn(header["phase"], ("postgame", "done"))
                        result_seen.add(gid)
                    else:
                        self.assertNotIn(header["phase"], ("postgame", "done"))
                if kind == "standings":
                    shown = {g for g, p in positions.items() if p[0] in ("postgame", "done")}
                    counted = sum(r["played"] for d in msg["divisions"] for r in d["rows"]) // 2
                    self.assertLessEqual(counted, len(shown) + len(room.results))
            if room.rounds_completed >= 2:
                break
        self.assertGreaterEqual(room.rounds_completed, 2)
        self.assertTrue(result_seen)
        found = keys_of([m for _c, m in hub.messages]) & set(FORBIDDEN_KEYS)
        self.assertEqual(found, set())

    def test_standings_count_shown_results_only(self):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("t.sqlite"))
        self.addCleanup(writer.close)
        room.command("start")
        sp.run_for(room, clk, 30)
        # Round 1 and 2 are computed, but nothing is shown yet.
        self.assertGreaterEqual(len(room.results), 6)
        standings = hub.snapshots[-1]["standings"]
        played = sum(r["played"] for d in standings["divisions"] for r in d["rows"])
        shown = [g for g in room.round.games() if g.position.result_visible]
        self.assertEqual(played, 2 * len(shown))
        elos = {r["elo"] for d in standings["divisions"] for r in d["rows"]}
        if not shown:
            self.assertEqual(elos, {1500})

    def test_unshown_games_look_like_missing_games(self):
        from cec.web.app import Api

        room, writer, source, sched, hub, clk = sp.make_room(self.path("u.sqlite"))
        self.addCleanup(writer.close)
        room.command("start")
        sp.run_for(room, clk, 3)

        class _Hub:
            phone_local = {}
            phones = set()

            def snapshot_now(self):
                return room.snapshot(), {}

            def viewers(self):
                return 1

        api = Api(room, _Hub(), writer, source, self.path("u.sqlite"), sp.screen_settings(), [])
        current = room.round.games()[0].slot.job_id
        self.assertIsNotNone(api.game(current))
        next_round = "s1/r02/d1/b1/g1"
        self.assertIn(next_round, room.results)  # computed ...
        self.assertIsNone(api.game(next_round))  # ... but answered like a missing game
        self.assertIsNone(api.game("s1/r99/d1/b1/g1"))
        missing = api.snapshot_messages(f"live:{next_round}", room.snapshot(), None)
        nothing = api.snapshot_messages("live:nope", room.snapshot(), None)
        self.assertEqual(missing[0]["code"], nothing[0]["code"])
        self.assertEqual(set(missing[0]), set(nothing[0]))
        self.assertIsNone(api.round(2))

    def test_web_modules_never_read_tables(self):
        folder = os.path.join(common.LEAGUE, "cec", "web")
        for name in os.listdir(folder):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(folder, name), "r", encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotRegex(text, r"from \.\.store|import sqlite3|from \.\. import store", name)
            self.assertIsNone(re.search(r"\bSELECT\b|\bINSERT\b|\bUPDATE\b \w+ SET", text), name)


if __name__ == "__main__":
    unittest.main()
