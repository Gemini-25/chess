"""Tests of the UCI wrapper: parsing (unit) and a real engine process."""

import sys
import time
import unittest

import common
from cec.config import ConfigError
from cec.uci import (
    MATE_CP,
    EngineFailure,
    UciEngine,
    parse_info,
    parse_info_string,
    score_to_cp,
)


class ParsingTest(unittest.TestCase):
    def test_parse_info(self):
        info = parse_info("info depth 3 score cp 10 nodes 2750 nps 8358662 time 0 pv b8c6 b1c3 g8f6")
        self.assertEqual(info["depth"], 3)
        self.assertEqual((info["score_kind"], info["score_value"]), ("cp", 10))
        self.assertEqual(info["nodes"], 2750)
        self.assertEqual(info["pv"], ["b8c6", "b1c3", "g8f6"])

    def test_parse_info_stockfish_style(self):
        line = (
            "info depth 12 seldepth 17 multipv 1 score cp -31 upperbound nodes 20123 nps 900000 "
            "hashfull 3 tbhits 0 time 22 pv e7e5 g1f3"
        )
        info = parse_info(line)
        self.assertEqual((info["depth"], info["seldepth"], info["multipv"]), (12, 17, 1))
        self.assertEqual((info["score_kind"], info["score_value"], info["bound"]), ("cp", -31, "upperbound"))
        self.assertEqual(info["nodes"], 20123)
        self.assertEqual(info["pv"], ["e7e5", "g1f3"])

    def test_parse_info_mate_and_oddities(self):
        self.assertEqual(parse_info("info depth 0 score mate 0 nodes 0 nps 0 time 0")["score_kind"], "mate")
        self.assertEqual(parse_info("info depth 4 score mate -3 nodes 9")["score_value"], -3)
        self.assertEqual(parse_info("info depth 5 currmove e2e4 currmovenumber 1"), {"depth": 5})
        self.assertEqual(parse_info("info nodes"), {})
        self.assertIsNone(parse_info("info string hello nodes 5"))
        self.assertIsNone(parse_info("bestmove e2e4"))
        self.assertEqual(parse_info("info depth x score cp y nodes 7"), {"nodes": 7})

    def test_parse_info_string(self):
        text, pairs = parse_info_string("info string book=1 realnodes=15234")
        self.assertEqual(text, "book=1 realnodes=15234")
        self.assertEqual(pairs, {"book": "1", "realnodes": "15234"})
        self.assertEqual(parse_info_string("info string profile error: bad")[1], {})
        self.assertIsNone(parse_info_string("info depth 1"))

    def test_score_to_cp(self):
        self.assertEqual(score_to_cp("cp", 34), 34)
        self.assertEqual(score_to_cp("cp", 99999), 31000)
        self.assertEqual(score_to_cp("mate", 3), MATE_CP - 3)
        self.assertEqual(score_to_cp("mate", -2), -(MATE_CP - 2))
        self.assertEqual(score_to_cp("mate", 0), -MATE_CP)
        self.assertIsNone(score_to_cp(None, None))
        # Any mate outranks any plain score.
        self.assertGreater(score_to_cp("mate", 900), score_to_cp("cp", 10**9))


@common.requires_engine
class EngineProcessTest(unittest.TestCase):
    def setUp(self):
        self.config = common.make_config()
        self.engine = UciEngine([self.config.engine_path], name="test")
        self.engine.start()
        self.addCleanup(self.engine.close)

    def test_handshake(self):
        self.assertTrue(self.engine.id_name.startswith("CEC Engine"))
        for option in ("Hash", "NodeClock", "DrawScore", "Seed", "Profile"):
            self.assertTrue(self.engine.has_option(option), option)
        self.assertFalse(self.engine.has_option("NoSuchOption"))
        self.assertEqual(self.engine.is_ready(), [])

    def test_extension_commands(self):
        self.engine.set_position(None, ["e2e4", "e7e5", "g1f3"])
        legal = self.engine.legal()
        self.assertEqual(len(legal), 29)
        self.assertEqual(legal, sorted(legal))
        self.assertIn("b8c6", legal)
        self.assertEqual(self.engine.status(), "ongoing")
        self.assertEqual(
            self.engine.fen(), "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
        )
        self.assertEqual(self.engine.san(), ["e4", "e5", "Nf3"])
        self.engine.set_position("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")
        self.assertEqual(self.engine.status(), "stalemate")
        self.assertEqual(self.engine.legal(), [])
        self.assertEqual(self.engine.san(), [])

    def test_go_nodes(self):
        self.engine.set_option("NodeClock", True)
        self.engine.set_position(None, ["e2e4"])
        legal = self.engine.legal()
        for limit in (1, 100, 5000):
            outcome = self.engine.go(f"nodes {limit}")
            self.assertIn(outcome.bestmove, legal)
            self.assertIsNotNone(outcome.nodes)
            self.assertLessEqual(outcome.nodes, limit)
            self.assertEqual(outcome.score_kind, "cp")
            self.assertEqual(outcome.strings.get("family"), "baseline")
        self.assertGreater(outcome.depth, 1)
        self.assertEqual(outcome.pv[0], outcome.bestmove)

    def test_node_clock(self):
        self.engine.set_option("NodeClock", True)
        self.engine.set_position(None, [])
        outcome = self.engine.go("wtime 60000 btime 60000 winc 1000 binc 1000")
        self.assertTrue(0 < outcome.nodes <= 60000)
        self.assertIsNotNone(outcome.cp)

    def test_mate_score(self):
        self.engine.set_position("6k1/5ppp/8/8/8/8/8/R6K w - - 0 1")
        outcome = self.engine.go("nodes 2000")
        self.assertEqual(outcome.bestmove, "a1a8")
        self.assertEqual(outcome.mate, 1)
        self.assertEqual(outcome.cp, MATE_CP - 1)

    def test_setup_errors_arrive_as_notes(self):
        self.engine.set_option("Profile", '{"family":"no-such-family"}')
        notes = self.engine.is_ready()
        self.assertTrue(any(n.startswith("profile error") for n in notes), notes)

    def test_close_is_idempotent_and_final(self):
        self.engine.close()
        self.engine.close()
        self.assertFalse(self.engine.alive)
        with self.assertRaises(EngineFailure) as caught:
            self.engine.is_ready()
        self.assertEqual(caught.exception.kind, "crash")


@common.requires_engine
class FailureTest(unittest.TestCase):
    def fake(self, mode, at=1):
        config = common.make_config()
        engine = UciEngine(
            [sys.executable, common.FAKE_ENGINE, "--engine", config.engine_path, "--mode", mode, "--at", str(at)],
            name=f"fake-{mode}",
        )
        engine.start()
        self.addCleanup(engine.close)
        return engine

    def test_crash_is_detected(self):
        engine = self.fake("crash")
        engine.set_position(None, [])
        with self.assertRaises(EngineFailure) as caught:
            engine.go("nodes 100", timeout=20)
        self.assertEqual(caught.exception.kind, "crash")
        self.assertIn("exit code 7", caught.exception.detail)
        self.assertFalse(engine.alive)
        with self.assertRaises(EngineFailure):
            engine.is_ready(timeout=2)

    def test_hang_hits_the_watchdog(self):
        engine = self.fake("hang")
        engine.set_position(None, [])
        started = time.monotonic()
        with self.assertRaises(EngineFailure) as caught:
            engine.go("nodes 100", timeout=0.5)
        self.assertEqual(caught.exception.kind, "no_response")
        self.assertLess(time.monotonic() - started, 5.0)
        # A hanging engine is still removed quickly.
        started = time.monotonic()
        engine.kill()
        self.assertLess(time.monotonic() - started, 8.0)
        self.assertFalse(engine.alive)

    def test_fault_happens_at_the_requested_go(self):
        engine = self.fake("illegal", at=2)
        engine.set_position(None, [])
        self.assertNotEqual(engine.go("nodes 50").bestmove, "a1a1")
        self.assertEqual(engine.go("nodes 50").bestmove, "a1a1")
        self.assertNotEqual(engine.go("nodes 50").bestmove, "a1a1")

    def test_missing_binary_is_a_configuration_error(self):
        engine = UciEngine(["/no/such/engine-binary"])
        with self.assertRaises(ConfigError):
            engine.start()

    def test_process_that_is_not_an_engine(self):
        engine = UciEngine([sys.executable, "-c", "import time; time.sleep(30)"], startup_timeout=0.5)
        with self.assertRaises(EngineFailure) as caught:
            engine.start()
        self.assertEqual(caught.exception.kind, "no_response")
        engine.kill()
        self.assertFalse(engine.alive)

    def test_process_that_exits_at_once(self):
        engine = UciEngine([sys.executable, "-c", "print('bye')"], startup_timeout=10)
        with self.assertRaises(EngineFailure) as caught:
            engine.start()
        self.assertEqual(caught.exception.kind, "crash")
        engine.close()


if __name__ == "__main__":
    unittest.main()
