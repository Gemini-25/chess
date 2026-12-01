"""The challenge (docs/m5-spectator.md 10.7) with fake engines: turns, the
token, one challenge at a time, the end, resuming after a restart, abandoning."""

import sqlite3
import time
import types

import common
import spectator as sp
from cec.broadcast import visibility as gate
from cec.broadcast.challenge import ChallengeError, ChallengeManager


class FakeRules:
    """A made-up game: two legal moves a side; the side to move after four
    plies is mated."""

    def __init__(self, mate_at=4):
        self.moves = []
        self.mate_at = mate_at
        self.closed = False

    def set_position(self, fen, moves):
        self.moves = list(moves)

    def status(self):
        return "checkmate" if len(self.moves) >= self.mate_at else "ongoing"

    def fen(self):
        return f"fen {len(self.moves)} w - - 0 1"

    def san(self):
        return [f"M{i + 1}" + ("#" if i + 1 == self.mate_at else "") for i in range(len(self.moves))]

    def legal(self):
        return ["a2a3", "b2b3"] if len(self.moves) % 2 == 0 else ["a7a6", "h7h6"]

    def close(self):
        self.closed = True


class PromotionRules(FakeRules):
    """White's first move may promote the a-pawn (four choices) or push b2b3."""

    def legal(self):
        if not self.moves:
            return ["a7a8q", "a7a8r", "a7a8b", "a7a8n", "b2b3"]
        return super().legal()


class FakePlayer:
    def __init__(self):
        self.calls = 0

    def think(self, fen, moves, clocks):
        self.calls += 1
        side_moves = ["a2a3", "b2b3"] if len(moves) % 2 == 0 else ["a7a6", "h7h6"]
        return types.SimpleNamespace(bestmove=side_moves[1], nodes=100)

    def close(self):
        pass


def wait_for(fn, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("condition not reached")


class ChallengeTest(common.TempDirTestCase):
    def make(self, db, clock=None, mate_at=4, rules=FakeRules):
        writer, source, _ = sp.make_league(db)
        self.addCleanup(writer.close)
        players = {p.key: gate.public_player(p) for p in source.players(1)}
        manager = ChallengeManager(writer, source, source.config, players,
                                   monotonic=clock or time.monotonic,
                                   engine_factory=lambda: rules(mate_at), player_factory=lambda c: FakePlayer())
        self.addCleanup(manager.close)
        return manager, writer, source, players

    def test_turns_token_and_the_end(self):
        manager, writer, _source, players = self.make(self.path("c.sqlite"))
        key = sorted(players)[0]
        token = manager.start(key, "w")
        state = wait_for(lambda: (lambda s: s if s["turn"] == "user" else None)(manager.state(token)))
        self.assertTrue(state["owner"])
        self.assertEqual(state["legal"], ["a2a3", "b2b3"])
        # another screen: no legal moves, no moves of its own, no second challenge
        other = manager.state("someone-else")
        self.assertFalse(other["owner"])
        self.assertEqual(other["legal"], [])
        with self.assertRaises(ChallengeError) as busy:
            manager.start(key, "b")
        self.assertEqual(busy.exception.code, "busy")
        with self.assertRaises(ChallengeError):
            manager.move("someone-else", "a2a3")
        with self.assertRaises(ChallengeError) as illegal:
            manager.move(token, "e2e4")
        self.assertEqual(illegal.exception.code, "illegal")
        manager.move(token, "a2a3")
        state = wait_for(lambda: (lambda s: s if s["turn"] == "user" else None)(manager.state(token)))
        self.assertEqual(state["moves"], ["a2a3", "h7h6"])
        self.assertNotIn("score", str(state))  # no evaluation is ever sent
        manager.move(token, "b2b3")
        state = wait_for(lambda: (lambda s: s if s["outcome"] else None)(manager.state(token)))
        self.assertEqual((state["result"], state["termination"], state["outcome"]), ("0-1", "checkmate", "loss"))
        self.assertFalse(state["active"])
        writer.flush()
        db = sqlite3.connect(self.path("c.sqlite"))
        try:
            row = db.execute("SELECT moves, result, termination, ended_at FROM ch_games").fetchone()
            self.assertEqual(row[:3], ("a2a3 h7h6 b2b3 h7h6", "0-1", "checkmate"))
            self.assertIsNotNone(row[3])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM games").fetchone()[0], 0)
        finally:
            db.close()
        # a new challenge may start now
        manager.start(key, "b")

    def test_promotion_needs_the_chosen_piece(self):
        # The page shows every promotion of the legal list (the picker after a
        # drop or a second tap); the server takes only a move of that list, so
        # a promotion without its piece is refused.
        manager, writer, _source, players = self.make(self.path("p.sqlite"), mate_at=40, rules=PromotionRules)
        token = manager.start(sorted(players)[0], "w")
        state = wait_for(lambda: (lambda s: s if s["turn"] == "user" else None)(manager.state(token)))
        self.assertEqual([m for m in state["legal"] if m.startswith("a7a8")], ["a7a8q", "a7a8r", "a7a8b", "a7a8n"])
        for bad in ("a7a8", "a7a8k", "a7a8Q", "a7b8q"):
            with self.assertRaises(ChallengeError) as refused:
                manager.move(token, bad)
            self.assertEqual(refused.exception.code, "illegal")
        manager.move(token, "a7a8n")
        state = wait_for(lambda: (lambda s: s if s["turn"] == "user" else None)(manager.state(token)))
        self.assertEqual(state["moves"][0], "a7a8n")
        writer.flush()
        db = sqlite3.connect(self.path("p.sqlite"))
        try:
            self.assertTrue(db.execute("SELECT moves FROM ch_games").fetchone()[0].startswith("a7a8n "))
        finally:
            db.close()

    def test_resign_and_engine_first_as_black(self):
        manager, _writer, _source, players = self.make(self.path("r.sqlite"))
        token = manager.start(sorted(players)[1], "b")
        state = wait_for(lambda: (lambda s: s if s["turn"] == "user" else None)(manager.state(token)))
        self.assertEqual(state["moves"], ["b2b3"])
        manager.resign(token)
        state = manager.state(token)
        self.assertEqual((state["result"], state["outcome"]), ("1-0", "loss"))

    def test_resume_after_restart(self):
        db = self.path("s.sqlite")
        manager, writer, source, players = self.make(db, mate_at=40)
        token = manager.start(sorted(players)[0], "w")
        wait_for(lambda: manager.state(token)["turn"] == "user")
        manager.move(token, "a2a3")
        wait_for(lambda: len(manager.state(token)["moves"]) == 2 and manager.state(token)["turn"] == "user")
        manager.close()
        writer.flush()
        again = ChallengeManager(writer, source, source.config, players,
                                 engine_factory=lambda: FakeRules(40), player_factory=lambda c: FakePlayer())
        self.addCleanup(again.close)
        again.restore()
        state = wait_for(lambda: (lambda s: s if s["turn"] == "user" else None)(again.state(token)))
        self.assertEqual(state["moves"], ["a2a3", "h7h6"])
        self.assertTrue(state["owner"])

    def test_abandoned_after_ten_minutes(self):
        now = [1000.0]
        manager, _writer, _source, players = self.make(self.path("a.sqlite"), clock=lambda: now[0])
        token = manager.start(sorted(players)[0], "w")
        wait_for(lambda: manager.state(token)["turn"] == "user")
        now[0] += 601
        state = wait_for(lambda: (lambda s: s if s["outcome"] else None)(manager.state("viewer")), timeout=5)
        self.assertEqual((state["result"], state["termination"], state["outcome"]), ("*", "abandoned", "aborted"))


if __name__ == "__main__":
    import unittest

    unittest.main()
