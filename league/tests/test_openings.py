"""Integration tests: opening generation with the referee, and Stockfish
through the same game runner."""

import json
import os
import unittest

import common
from cec import openings, stockfish
from cec.config import Config, ConfigError
from cec.game import play_game

SMALL = 300  # B for the generator tests: 600 nodes per candidate move


@common.requires_engine
class OpeningGenerationTest(common.TempDirTestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = common.make_config(SMALL)
        cls.set = openings.generate_set(cls.config, 8, seed=5, workers=1)

    def test_openings_follow_the_rules(self):
        items = self.set["openings"]
        self.assertEqual(len(items), 8)
        self.assertEqual([o["id"] for o in items], list(range(8)))
        keys = {openings.position_key(o["fen"]) for o in items}
        self.assertEqual(len(keys), 8)
        for o in items:
            moves = o["moves"].split()
            # Both sides have made 2 to 4 moves: 4, 6 or 8 plies, White to
            # move (spec "백·흑 각 2~4번").
            self.assertIn(len(moves), (4, 6, 8))
            self.assertEqual(o["plies"], len(moves))
            self.assertLessEqual(abs(o["ref_cp"]), 50)
            self.assertEqual(o["fen"].split()[1], "w")
        attempts = [o["attempt"] for o in items]
        self.assertEqual(attempts, sorted(attempts))

    def test_meta(self):
        meta = self.set["meta"]
        self.assertEqual(meta["count"], 8)
        self.assertEqual(meta["seed"], 5)
        self.assertEqual(meta["base_budget"], SMALL)
        # Candidate moves and the final position are both scored with the
        # referee budget of 8 x B (the configuration's child_factor was 2
        # until the milestone 2 verification).
        self.assertEqual((meta["child_nodes"], meta["final_nodes"]), (8 * SMALL, 8 * SMALL))
        self.assertEqual((meta["min_plies"], meta["max_plies"]), (4, 8))
        self.assertEqual((meta["candidate_window_cp"], meta["keep_abs_cp"]), (30, 50))
        self.assertEqual(meta["referee_family"], common.TEST_FAMILY)
        self.assertGreaterEqual(meta["attempts"], 8)
        self.assertEqual(
            meta["attempts"],
            8 + meta["rejected_duplicate"] + meta["rejected_score"] + meta["rejected_terminal"],
        )

    def test_same_seed_same_set_for_any_number_of_workers(self):
        again = openings.generate_set(self.config, 8, seed=5, workers=3)
        self.assertEqual(again["openings"], self.set["openings"])
        other = openings.generate_set(self.config, 8, seed=6, workers=1)
        self.assertNotEqual(other["openings"], self.set["openings"])

    def test_a_longer_set_extends_a_shorter_one(self):
        shorter = openings.generate_set(self.config, 5, seed=5, workers=1)
        self.assertEqual(shorter["openings"], self.set["openings"][:5])

    def test_candidates_are_within_the_window(self):
        generator = openings.OpeningGenerator(self.config)
        self.addCleanup(generator.close)
        scored = generator.score_moves([])
        self.assertEqual(len(scored), 20)
        self.assertIs(generator.score_moves([]), scored)  # cached
        best = max(value for _, value in scored)
        for opening in self.set["openings"]:
            first = opening["moves"].split()[0]
            value = dict(scored)[first]
            self.assertGreaterEqual(value, best - 30)

    def test_save_load_and_resume(self):
        path = self.path("openings.json")
        openings.save_set(self.set, path)
        self.assertEqual(openings.load_set(path), self.set)
        self.assertEqual(openings.load_openings(path), self.set["openings"])
        with open(path, "r", encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["meta"]["count"], 8)
        # An interrupted generation continues from its partial file.
        partial = self.path("partial.jsonl")
        first = openings.generate_set(self.config, 3, seed=5, workers=1, partial_path=partial)
        self.assertTrue(os.path.exists(partial))
        with open(partial, "r", encoding="utf-8") as handle:
            lines_before = len(handle.readlines())
        resumed = openings.generate_set(self.config, 8, seed=5, workers=1, partial_path=partial)
        self.assertEqual(resumed["openings"], self.set["openings"])
        self.assertEqual(first["openings"], self.set["openings"][:3])
        with open(partial, "r", encoding="utf-8") as handle:
            self.assertGreater(len(handle.readlines()), lines_before)

    def test_bad_files(self):
        with self.assertRaises(ConfigError):
            openings.load_set(self.path("missing.json"))
        bad = self.path("bad.json")
        with open(bad, "w", encoding="utf-8") as handle:
            handle.write('{"openings": [{"moves": "e2e4"}]}')
        with self.assertRaises(ConfigError):
            openings.load_set(bad)

    def test_games_start_from_generated_openings(self):
        opening = self.set["openings"][0]
        # The move cap counts the plies of the opening, too.
        job = common.make_job("from-opening", adjudication={"max_plies": opening["plies"] + 4})
        job["opening"] = {"fen": opening["fen"], "id": opening["id"]}
        game = play_game(job, common.make_config())
        self.assertEqual(game["opening_fen"], opening["fen"])
        self.assertEqual((game["opening_plies"], game["plies"]), (opening["plies"], 4))
        self.assertEqual(game["moves"][0]["side"], opening["fen"].split()[1])


class ProvisionalSetTest(unittest.TestCase):
    """The committed provisional set (skipped until it has been generated)."""

    def test_provisional_set(self):
        path = Config.load().openings_path
        if not os.path.exists(path):
            self.skipTest("data/openings-provisional.json not generated yet")
        data = openings.load_set(path)
        items = data["openings"]
        self.assertGreaterEqual(len(items), 200)
        self.assertEqual(len({openings.position_key(o["fen"]) for o in items}), len(items))
        for o in items:
            self.assertIn(o["plies"], (4, 6, 8))
            self.assertEqual(o["fen"].split()[1], "w")
            self.assertLessEqual(abs(o["ref_cp"]), 50)
            self.assertEqual(len(o["fen"].split()), 6)
        # The set was made by the configured referee (alpha-beta), not by a
        # stand-in family.
        self.assertEqual(data["meta"]["referee_family"], "alphabeta")


class StockfishTest(unittest.TestCase):
    def setUp(self):
        self.config = common.make_config(1000)

    def test_player_spec(self):
        spec = stockfish.stockfish_player(self.config, 1900, nodes=5000)
        self.assertEqual(spec["kind"], "uci")
        self.assertEqual(spec["name"], "stockfish-1900")
        self.assertEqual(spec["options"]["UCI_Elo"], 1900)
        self.assertIs(spec["options"]["UCI_LimitStrength"], True)
        self.assertEqual((spec["clock"], spec["nodes_per_move"]), ("fixed_nodes", 5000))
        full = stockfish.stockfish_player(self.config)
        self.assertNotIn("UCI_Elo", full["options"])
        self.assertEqual(full["nodes_per_move"], 200000)
        with self.assertRaises(ConfigError):
            stockfish.stockfish_player(self.config, 1000)

    @common.requires_engine
    def test_game_against_stockfish(self):
        if not stockfish.stockfish_available(self.config):
            self.skipTest("Stockfish is not installed")
        self.assertIn("Stockfish", stockfish.stockfish_version(self.config))
        sf = stockfish.stockfish_player(self.config, 1320, nodes=300)
        for colour in ("white", "black"):
            job = common.make_job(f"sf-{colour}", referee_mode="on_demand", adjudication={"max_plies": 40})
            job[colour] = sf
            game = play_game(job, self.config)
            self.assertEqual(game["errors"], [])
            self.assertIn(game["result"], ("1-0", "0-1", "1/2-1/2"))
            self.assertEqual(game[f"{colour}_name"], "stockfish-1320")
            self.assertEqual(game[f"{colour}_kind"], "uci")
            side = colour[0]
            for m in game["moves"]:
                if m["side"] == side:
                    self.assertIsNone(m["remaining"])
                    self.assertIsNotNone(m["score_cp"])
                else:
                    self.assertIsNotNone(m["remaining"])
            self.assertEqual(game["budgets"][colour]["nodes_per_move"], 300)
            self.assertEqual(game["budgets"]["referee_nodes"], 8000)


if __name__ == "__main__":
    unittest.main()
