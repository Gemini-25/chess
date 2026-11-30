"""Integration tests: real games with the baseline family (B = 2000) and
engine-error handling with the fault-injecting proxy."""

import os
import stat
import sys
import unittest
from unittest import mock

import common
from cec import profiles
from cec.config import ENV_ENGINE, ConfigError
from cec.game import GameAborted, normalize_job, play_game
from cec.uci import MATE_CP, UciEngine

PLAYER_FIELDS = ("ply", "side", "move", "score_cp", "score_mate", "depth", "nodes", "pv", "remaining", "book")


def player_rows(result):
    return [tuple(m[k] for k in PLAYER_FIELDS) for m in result["moves"]]


@common.requires_engine
class GameTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = common.make_config()
        cls.job = common.make_job(
            "ref", white=common.player(10), black=common.player(15), referee_mode="every_move"
        )
        cls.game = play_game(cls.job, cls.config)

    def test_result_is_consistent(self):
        g = self.game
        self.assertIn(g["result"], ("1-0", "0-1", "1/2-1/2"))
        self.assertEqual(g["plies"], len(g["moves"]))
        self.assertEqual(g["attempts"], 1)
        self.assertEqual(g["errors"], [])
        self.assertEqual(g["winner"], {"1-0": "w", "0-1": "b", "1/2-1/2": None}[g["result"]])
        self.assertEqual([m["ply"] for m in g["moves"]], list(range(1, g["plies"] + 1)))
        self.assertEqual([m["side"] for m in g["moves"][:4]], ["w", "b", "w", "b"])
        self.assertTrue(all(m["san"] for m in g["moves"]))
        self.assertTrue(all(len(m["fen"].split()) == 6 for m in g["moves"]))
        self.assertEqual(g["base_budget"], common.TEST_BUDGET)
        self.assertEqual(g["seed"], 1)
        self.assertEqual(len(g["white_hash"]), 64)
        self.assertNotEqual(g["white_hash"], g["black_hash"])
        self.assertEqual(g["white_hash"], profiles.profile_hash(self.job["white"]["profile"]))
        self.assertIn("label", g["engine_build"])
        self.assertEqual(len(g["engine_build"]["binary_sha256"]), 64)
        self.assertEqual(g["adjudication"]["resign_plies"], 10)

    def test_budgets_follow_the_contract(self):
        budgets = self.game["budgets"]
        b = common.TEST_BUDGET
        self.assertEqual((budgets["white"]["base"], budgets["white"]["inc"]), (30 * b, b // 2))
        self.assertEqual(budgets["black"]["base"], 30 * b * 1183 // 1000)
        self.assertEqual(budgets["black"]["inc"], b * 1183 // 2000)
        self.assertEqual(budgets["referee_nodes"], 8 * b)
        self.assertEqual(budgets["recheck_nodes"], 64 * b)

    def test_node_bookkeeping(self):
        g = self.game
        remaining = {"w": g["budgets"]["white"]["base"], "b": g["budgets"]["black"]["base"]}
        inc = {"w": g["budgets"]["white"]["inc"], "b": g["budgets"]["black"]["inc"]}
        total = {"w": 0, "b": 0}
        for m in g["moves"]:
            side = m["side"]
            self.assertEqual(m["remaining_before"], remaining[side])
            self.assertGreater(m["nodes"], 0)
            self.assertLessEqual(m["nodes"], remaining[side])
            remaining[side] = remaining[side] - m["nodes"] + inc[side]
            self.assertEqual(m["remaining"], remaining[side])
            total[side] += m["nodes"]
        self.assertEqual(g["white_nodes"], total["w"])
        self.assertEqual(g["black_nodes"], total["b"])

    def test_records_match_the_engines_own_reports(self):
        """Replays every `go` of the game on a fresh engine process and
        compares move, score, depth and node count with the record."""
        g = self.game
        engines = {}
        for side, key in (("w", "white"), ("b", "black")):
            engine = UciEngine([self.config.engine_path], name=f"replay-{key}")
            engine.start()
            self.addCleanup(engine.close)
            engine.set_option("NodeClock", True)
            engine.set_option("Profile", profiles.canonical_json(self.job[key]["profile"]))
            engine.set_option("Seed", g["seed"])
            engine.new_game()
            engines[side] = engine
        clock = {"w": g["budgets"]["white"]["base"], "b": g["budgets"]["black"]["base"]}
        inc = {"w": g["budgets"]["white"]["inc"], "b": g["budgets"]["black"]["inc"]}
        moves = []
        for m in g["moves"]:
            engine = engines[m["side"]]
            engine.set_position(g["opening_fen"], moves)
            outcome = engine.go(f"wtime {clock['w']} btime {clock['b']} winc {inc['w']} binc {inc['b']}")
            sign = 1 if m["side"] == "w" else -1
            self.assertEqual(outcome.bestmove, m["move"], m["ply"])
            self.assertEqual(outcome.nodes, m["nodes"], m["ply"])
            self.assertEqual(outcome.depth, m["depth"], m["ply"])
            self.assertEqual(sign * outcome.cp, m["score_cp"], m["ply"])
            self.assertEqual(" ".join(outcome.pv), m["pv"], m["ply"])
            clock[m["side"]] += inc[m["side"]] - outcome.nodes
            self.assertEqual(clock[m["side"]], m["remaining"])
            moves.append(m["move"])

    def test_scores_are_from_whites_point_of_view(self):
        g = self.game
        for previous, m in zip([None] + g["moves"], g["moves"]):
            if m["side"] == "w":
                self.assertEqual(m["white_cp"], m["score_cp"])
            else:
                self.assertEqual(m["black_cp"], m["score_cp"])
            if previous is not None:
                # The other player's value is carried forward unchanged.
                other = "black_cp" if m["side"] == "w" else "white_cp"
                self.assertEqual(m[other], previous[other])
        # A decided game: both the winner's and the loser's last own scores
        # carry the winner's sign.
        if g["termination"] == "adjudication_resign":
            last = g["moves"][-1]
            sign = 1 if g["winner"] == "w" else -1
            self.assertGreaterEqual(sign * last["ref_cp"], 500)
            loser_own = last["black_cp"] if g["winner"] == "w" else last["white_cp"]
            self.assertGreaterEqual(sign * loser_own, 300)

    def test_every_move_referee(self):
        g = self.game
        self.assertIsNotNone(g["start_ref_cp"])
        for m in g["moves"]:
            self.assertIsNotNone(m["ref_cp"])
            self.assertIsNotNone(m["loss_cp"])
            self.assertGreaterEqual(m["loss_cp"], 0)
            if m["ref_nodes"]:
                self.assertLessEqual(m["ref_nodes"], g["budgets"]["referee_nodes"])
        self.assertGreaterEqual(g["referee_calls"], g["plies"])
        first = g["moves"][0]
        sign = 1 if first["side"] == "w" else -1
        expected = max(0, sign * g["start_ref_cp"] - sign * first["ref_cp"])
        self.assertEqual(first["loss_cp"], expected)
        for event in g["events"]:
            self.assertIn(event["kind"], ("blunder", "sacrifice", "reversal"))
            self.assertTrue(1 <= event["ply"] <= g["plies"])

    def test_same_job_same_game(self):
        again = play_game(self.job, self.config)
        self.assertEqual(again["fingerprint"], self.game["fingerprint"])
        self.assertEqual(again["player_fingerprint"], self.game["player_fingerprint"])
        self.assertEqual(again["referee_fingerprint"], self.game["referee_fingerprint"])
        self.assertEqual(again["moves"], self.game["moves"])
        self.assertEqual(again["events"], self.game["events"])
        self.assertEqual(again["adjudication_log"], self.game["adjudication_log"])

    def test_referee_modes_do_not_change_the_players(self):
        every = self.game
        demand = play_game(dict(self.job, referee_mode="on_demand"), self.config)
        off = play_game(dict(self.job, referee_mode="off"), self.config)
        # On demand: the same game, with far fewer referee calls.
        self.assertEqual(demand["fingerprint"], every["fingerprint"])
        self.assertEqual(player_rows(demand), player_rows(every))
        self.assertEqual((demand["result"], demand["termination"]), (every["result"], every["termination"]))
        self.assertLess(demand["referee_calls"], every["referee_calls"])
        self.assertEqual(demand["events"], [])
        self.assertEqual(demand["adjudication_log"], every["adjudication_log"])
        # Off: no referee search at all, no adjudication; the players make
        # the same moves for as long as the adjudicated game lasted.
        self.assertEqual(off["referee_calls"], 0)
        self.assertNotIn(off["termination"], ("adjudication_resign", "adjudication_draw"))
        self.assertGreaterEqual(off["plies"], every["plies"])
        self.assertEqual(player_rows(off)[: every["plies"]], player_rows(every))
        self.assertTrue(all(m["ref_cp"] is None for m in off["moves"][:-1]))

    def test_on_demand_calls_only_when_the_players_agree(self):
        demand = play_game(dict(self.job, referee_mode="on_demand"), self.config)
        rule = self.config.adjudication
        resign, after, window = rule["resign_own_cp"], rule["draw_after_ply"], rule["draw_own_cp"]
        for m in demand["moves"]:
            if m["ref_cp"] is None:
                continue
            white, black = m["white_cp"], m["black_cp"]
            agrees = (
                (black is not None and black >= resign)
                or (white is not None and white <= -resign)
                or (m["ply"] > after and white is not None and black is not None
                    and abs(white) <= window and abs(black) <= window)
            )
            self.assertTrue(agrees or m["ply"] == demand["plies"], m)


@common.requires_engine
class GameRulesTest(unittest.TestCase):
    def setUp(self):
        self.config = common.make_config()

    def test_move_cap(self):
        # The cap counts the plies of the whole game (spec: "한 판은 최대
        # 500수"): the test opening is 2 plies into the game, so a cap of 6
        # leaves 4 plies to play. (Until the milestone 2 verification the
        # runner counted from the opening position and played 6.)
        job = common.make_job("cap", adjudication={"max_plies": 6})
        g = play_game(job, self.config)
        self.assertEqual((g["result"], g["termination"], g["plies"]), ("1/2-1/2", "move_cap", 4))
        self.assertEqual(g["opening_plies"], 2)
        self.assertIsNone(g["winner"])
        # From the chess starting position all 6 plies are played.
        job = common.make_job("cap0", adjudication={"max_plies": 6})
        job["opening"] = {"fen": "startpos"}
        g = play_game(job, self.config)
        self.assertEqual((g["termination"], g["plies"], g["opening_plies"]), ("move_cap", 6, 0))

    def test_armageddon(self):
        job = common.make_job("arm", adjudication={"max_plies": 6}, armageddon=True)
        g = play_game(job, self.config)
        # A drawn game counts for Black, who plays with 75% of the budget.
        self.assertEqual((g["result"], g["winner"], g["termination"]), ("0-1", "b", "move_cap"))
        self.assertTrue(g["drawn_on_board"])
        self.assertEqual(g["budgets"]["black"]["base"], g["budgets"]["white"]["base"] * 3 // 4)
        self.assertEqual(g["budgets"]["white"]["draw_score"], -10000)
        self.assertEqual(g["budgets"]["black"]["draw_score"], 10000)

    def test_tournament_multiplier(self):
        g = play_game(common.make_job("cup", tournament="cup_final", adjudication={"max_plies": 2}), self.config)
        self.assertEqual(g["budgets"]["white"]["base"], 60 * common.TEST_BUDGET)
        self.assertEqual(g["tournament_permille"], 2000)
        self.assertEqual(g["budgets"]["referee_nodes"], 8 * common.TEST_BUDGET)

    def test_checkmate_ends_the_game(self):
        job = common.make_job("mate", referee_mode="every_move")
        job["opening"] = {"fen": "6k1/5ppp/8/8/8/8/8/R6K w - - 0 1"}
        g = play_game(job, self.config)
        self.assertEqual((g["result"], g["termination"], g["plies"]), ("1-0", "checkmate", 1))
        last = g["moves"][-1]
        self.assertEqual((last["move"], last["san"]), ("a1a8", "Ra8#"))
        self.assertEqual(last["score_mate"], 1)
        self.assertEqual((last["ref_cp"], last["ref_mate"]), (MATE_CP, 0))
        self.assertEqual(last["loss_cp"], 0)

    def test_black_mates(self):
        job = common.make_job("mate-b", referee_mode="every_move")
        job["opening"] = {"fen": "r6k/8/8/8/8/8/5PPP/6K1 b - - 0 1"}
        g = play_game(job, self.config)
        self.assertEqual((g["result"], g["winner"], g["termination"]), ("0-1", "b", "checkmate"))
        self.assertEqual(g["moves"][-1]["score_mate"], -1)
        self.assertEqual(g["moves"][-1]["ref_cp"], -MATE_CP)

    def test_finished_opening(self):
        job = common.make_job("done")
        job["opening"] = {"fen": "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"}
        g = play_game(job, self.config)
        self.assertEqual((g["result"], g["termination"], g["plies"]), ("0-1", "checkmate", 0))
        stalemate = common.make_job("stale")
        stalemate["opening"] = {"fen": "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1"}
        g = play_game(stalemate, self.config)
        self.assertEqual((g["result"], g["termination"]), ("1/2-1/2", "stalemate"))

    def test_draw_by_rule_is_immediate(self):
        job = common.make_job("bare")
        job["opening"] = {"fen": "8/8/4k3/8/8/4K3/8/7N w - - 0 1"}
        g = play_game(job, self.config)
        self.assertEqual((g["result"], g["termination"], g["plies"]), ("1/2-1/2", "draw_insufficient", 0))
        fifty = common.make_job("fifty", referee_mode="off")
        fifty["opening"] = {"fen": "8/8/4k3/8/8/4K3/R7/7r w - - 98 80"}
        g = play_game(fifty, self.config)
        self.assertEqual(g["termination"], "draw_50move")
        self.assertLessEqual(g["plies"], 2)

    def test_prefix_moves(self):
        job = common.make_job("prefix", adjudication={"max_plies": 8}, referee_mode="every_move")
        job["opening"] = {"fen": "startpos"}
        job["prefix_moves"] = ["e2e4", "e7e5", "g1f3"]
        g = play_game(job, self.config)
        self.assertEqual(g["plies"], 8)
        self.assertEqual([m["ply"] for m in g["moves"]], [4, 5, 6, 7, 8])
        self.assertEqual(g["moves"][0]["side"], "b")
        self.assertTrue(all(m["san"] for m in g["moves"]))
        self.assertEqual(g["prefix_moves"], ["e2e4", "e7e5", "g1f3"])
        self.assertTrue(all(4 <= e["ply"] <= 8 for e in g["events"]))

    def test_fixed_nodes_players(self):
        white = common.player(10)
        white.update({"clock": "fixed_nodes", "nodes_per_move": 300})
        job = common.make_job("fixed", white=white, adjudication={"max_plies": 10})
        g = play_game(job, self.config)
        for m in g["moves"]:
            if m["side"] == "w":
                self.assertLessEqual(m["nodes"], 300)
                self.assertIsNone(m["remaining"])
            else:
                self.assertIsNotNone(m["remaining"])
        self.assertEqual(g["budgets"]["white"]["nodes_per_move"], 300)
        # The referee budget ignores players without a node clock.
        self.assertEqual(g["budgets"]["referee_nodes"], 8 * common.TEST_BUDGET)

    def test_referee_budget_follows_the_stronger_player(self):
        strong = common.player(10)
        strong["budget_mult_permille"] = 8000
        g = play_game(common.make_job("strong", white=strong, adjudication={"max_plies": 2}), self.config)
        self.assertEqual(g["budgets"]["white"]["average"], 8 * common.TEST_BUDGET)
        self.assertEqual(g["budgets"]["referee_nodes"], 32 * common.TEST_BUDGET)
        self.assertEqual(g["budgets"]["recheck_nodes"], 256 * common.TEST_BUDGET)

    def test_bad_jobs(self):
        with self.assertRaises(ConfigError):
            play_game(common.make_job("x", referee_mode="sometimes"), self.config)
        with self.assertRaises(ConfigError):
            play_game(common.make_job("x", seed=-1), self.config)
        with self.assertRaises(ConfigError):
            play_game(common.make_job("x", white={"profile": "not-a-dict"}), self.config)
        with self.assertRaises(ConfigError):
            play_game(common.make_job("x", tournament="unknown"), self.config)
        bad = common.make_job("x")
        bad["opening"] = {"fen": "not a fen"}
        with self.assertRaises(ConfigError):
            play_game(bad, self.config)

    def test_unknown_family_is_not_played_silently(self):
        stranger = {"profile": profiles.make_profile("stranger", "no-such-family", 10)}
        with self.assertRaises(ConfigError) as caught:
            play_game(common.make_job("x", white=stranger), self.config)
        self.assertIn("profile error", str(caught.exception))

    def test_normalize_job_defaults(self):
        job = normalize_job({"white": common.player(10), "black": common.player(10)["profile"]}, self.config)
        self.assertEqual(job["referee_mode"], "every_move")
        self.assertEqual(job["base_budget"], common.TEST_BUDGET)
        self.assertEqual(job["opening"]["fen"].split()[1], "w")
        self.assertEqual(job["black"]["clock"], "node_clock")
        self.assertEqual(job["tournament_permille"], 1000)
        off = normalize_job(dict(common.make_job(), referee_mode="off"), self.config)
        self.assertEqual((off["adjudication"]["resign_plies"], off["adjudication"]["draw_plies"]), (0, 0))
        self.assertFalse(off["detect_events"])


@common.requires_engine
class EngineErrorTest(common.TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.config = common.make_config()

    def play(self, **fields):
        return play_game(common.make_job("err", referee_mode="on_demand", **fields), self.config)

    def test_illegal_move_loses_at_once(self):
        g = self.play(black=common.fake_player("illegal", 3))
        self.assertEqual((g["result"], g["winner"], g["termination"]), ("1-0", "w", "illegal_move"))
        self.assertEqual(g["attempts"], 1)
        self.assertEqual(g["plies"], 5)  # Black's third move was refused
        self.assertEqual(len(g["errors"]), 1)
        error = g["errors"][0]
        self.assertEqual((error["kind"], error["side"], error["ply"]), ("illegal_move", "b", 6))
        self.assertIn("a1a1", error["detail"])

    def test_crash_once_is_replayed_with_the_same_seed(self):
        marker = self.path("crashed")
        clean = self.play(white=common.player(10, name="fake-crash"))
        g = self.play(white=common.fake_player("crash", 4, marker=marker))
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(g["attempts"], 2)
        self.assertEqual([(e["attempt"], e["kind"], e["side"], e["ply"]) for e in g["errors"]], [(1, "crash", "w", 7)])
        self.assertNotIn(g["termination"], ("crash", "no_response"))
        # The replay is the game that would have been played anyway.
        self.assertEqual(g["fingerprint"], clean["fingerprint"])
        self.assertEqual(g["moves"], clean["moves"])

    def test_crash_twice_loses(self):
        g = self.play(white=common.fake_player("crash", 2))
        self.assertEqual((g["result"], g["winner"], g["termination"]), ("0-1", "b", "crash"))
        self.assertEqual(g["attempts"], 2)
        self.assertEqual([e["attempt"] for e in g["errors"]], [1, 2])
        self.assertTrue(all(e["kind"] == "crash" and e["side"] == "w" for e in g["errors"]))
        self.assertEqual(g["plies"], 2)

    def test_no_response_is_replayed_then_loses(self):
        hanging = common.fake_player("hang", 2, move_timeout_s=0.7)
        g = self.play(black=hanging)
        self.assertEqual((g["result"], g["termination"]), ("1-0", "no_response"))
        self.assertEqual(g["attempts"], 2)
        self.assertEqual({e["kind"] for e in g["errors"]}, {"no_response"})

    def test_hang_once_recovers(self):
        marker = self.path("hung")
        g = self.play(black=common.fake_player("hang", 1, marker=marker, move_timeout_s=0.7))
        self.assertEqual(g["attempts"], 2)
        self.assertEqual([e["kind"] for e in g["errors"]], ["no_response"])
        self.assertNotIn(g["termination"], ("no_response", "crash"))

    def test_overspending_loses_on_budget(self):
        g = self.play(white=common.fake_player("overspend", 2))
        self.assertEqual((g["result"], g["winner"], g["termination"]), ("0-1", "b", "budget"))
        self.assertEqual(g["attempts"], 1)
        self.assertEqual(g["errors"][0]["kind"], "budget")
        self.assertIn("999999999999", g["errors"][0]["detail"])
        self.assertEqual(g["plies"], 2)

    def test_answer_without_node_count(self):
        g = self.play(white=common.fake_player("nonodes", 1))
        self.assertEqual((g["winner"], g["termination"]), ("b", "protocol"))
        self.assertEqual(g["attempts"], 2)

    def test_book_moves_cost_nothing(self):
        # The proxy answers White's first three searches the way the
        # contract describes opening-book moves: "nodes 0" in the last info
        # line, preceded by "info string book=1 realnodes=<n>".
        g = self.play(white=common.fake_player("book", 3), adjudication={"max_plies": 12})
        white = [m for m in g["moves"] if m["side"] == "w"]
        inc = g["budgets"]["white"]["inc"]
        remaining = g["budgets"]["white"]["base"]
        for index, m in enumerate(white):
            if index < 3:
                self.assertEqual((m["book"], m["nodes"]), (1, 0))
                self.assertGreater(m["realnodes"], 0)
                self.assertEqual(m["extras"]["book"], "1")
            else:
                self.assertEqual(m["book"], 0)
                self.assertIsNone(m["realnodes"])
                self.assertGreater(m["nodes"], 0)
            remaining = remaining - m["nodes"] + inc
            self.assertEqual(m["remaining"], remaining)
            self.assertIsNotNone(m["score_cp"])
        self.assertEqual(white[2]["remaining"], g["budgets"]["white"]["base"] + 3 * inc)
        self.assertEqual(g["errors"], [])
        self.assertTrue(all(m["book"] == 0 for m in g["moves"] if m["side"] == "b"))

    def test_crash_at_startup(self):
        broken = common.player(10, name="broken")
        broken["command"] = [sys.executable, "-c", "raise SystemExit(3)"]
        g = self.play(black=broken)
        self.assertEqual((g["winner"], g["termination"], g["plies"]), ("w", "crash", 0))
        self.assertEqual(g["attempts"], 2)

    def test_missing_engine_binary(self):
        ghost = common.player(10)
        ghost["command"] = ["/no/such/engine"]
        with self.assertRaises(ConfigError):
            self.play(white=ghost)

    @unittest.skipIf(os.name == "nt", "uses a shell wrapper script")
    def test_referee_failure_aborts_without_a_loser(self):
        real = self.config.engine_path
        wrapper = self.path("crashing-referee.sh")
        with open(wrapper, "w", encoding="utf-8") as handle:
            handle.write(
                f'#!/bin/sh\nexec "{sys.executable}" "{common.FAKE_ENGINE}" '
                f'--engine "{real}" --mode crash --at 1\n'
            )
        os.chmod(wrapper, os.stat(wrapper).st_mode | stat.S_IXUSR)
        white = common.player(10)
        white["command"] = [real]
        black = common.player(10)
        black["command"] = [real]
        environment = {k: v for k, v in os.environ.items() if k != ENV_ENGINE}
        with mock.patch.dict(os.environ, environment, clear=True):
            config = common.make_config(engine={"path": wrapper})
            with self.assertRaises(GameAborted):
                play_game(common.make_job("ref", white=white, black=black, referee_mode="every_move"), config)


if __name__ == "__main__":
    unittest.main()
