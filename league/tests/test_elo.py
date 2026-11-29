"""Unit tests: Elo mathematics."""

import math
import unittest

import common  # noqa: F401
from cec import elo


class ExpectedScoreTest(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(elo.expected_score(0), 0.5)
        self.assertAlmostEqual(elo.expected_score(100), 0.6400649998, places=9)
        self.assertAlmostEqual(elo.expected_score(250), 0.8083176, places=6)
        self.assertAlmostEqual(elo.expected_score(600), 0.9693466, places=6)
        self.assertAlmostEqual(elo.expected_score(-200), 1 - elo.expected_score(200))

    def test_inverse(self):
        for diff in (-700, -250, -40, 0, 13, 100, 400, 900):
            self.assertAlmostEqual(elo.elo_from_score(elo.expected_score(diff)), diff, places=6)
        self.assertEqual(elo.elo_from_score(1.0), math.inf)
        self.assertEqual(elo.elo_from_score(0.0), -math.inf)

    def test_score_of_result(self):
        self.assertEqual(elo.score_of_result("1-0", True), 1.0)
        self.assertEqual(elo.score_of_result("1-0", False), 0.0)
        self.assertEqual(elo.score_of_result("0-1", False), 1.0)
        self.assertEqual(elo.score_of_result("1/2-1/2", True), 0.5)
        with self.assertRaises(ValueError):
            elo.score_of_result("*", True)


class MatchStatsTest(unittest.TestCase):
    def test_counts_and_score(self):
        pairs = [[1, 0.5], [1, 1], [0, 0.5], [0.5, 0.5]]
        s = elo.match_stats(pairs)
        self.assertEqual((s["games"], s["pairs"]), (8, 4))
        self.assertEqual((s["wins"], s["draws"], s["losses"]), (3, 4, 1))
        self.assertAlmostEqual(s["score"], 5 / 8)
        self.assertAlmostEqual(s["draw_rate"], 0.5)
        self.assertAlmostEqual(s["elo"], elo.elo_from_score(5 / 8))

    def test_pair_level_variance(self):
        # Pair means 0.75, 1.0, 0.25, 0.5: sample variance / number of pairs.
        pairs = [[1, 0.5], [1, 1], [0, 0.5], [0.5, 0.5]]
        means = [0.75, 1.0, 0.25, 0.5]
        mean = sum(means) / 4
        variance = sum((m - mean) ** 2 for m in means) / 3 / 4
        s = elo.match_stats(pairs)
        self.assertAlmostEqual(s["se"], math.sqrt(variance))
        self.assertAlmostEqual(s["score_lo"], mean - elo.Z95 * math.sqrt(variance))
        self.assertLess(s["elo_lo"], s["elo"])
        self.assertGreater(s["elo_hi"], s["elo"])

    def test_pairing_reduces_variance_when_colours_cancel(self):
        # Every opening is won by White for both players: each pair scores
        # exactly 50%, so the pair-level variance is zero, while the games
        # taken one by one look like coin flips.
        paired = elo.match_stats([[1, 0]] * 50)
        self.assertAlmostEqual(paired["se"], 0.0)
        unpaired = elo.match_stats([[1] if i % 2 == 0 else [0] for i in range(100)])
        self.assertGreater(unpaired["se"], 0.04)

    def test_pairing_increases_variance_when_openings_decide(self):
        # One side wins both games of a pair: the pair is the real unit.
        lopsided = elo.match_stats([[1, 1], [0, 0]] * 25)
        independent = math.sqrt(0.25 / 100)
        self.assertGreater(lopsided["se"], independent * 1.3)

    def test_interval_width_at_400_games(self):
        # 400 games with a typical draw share: about +-30 Elo, as the spec says.
        pairs = []
        for i in range(200):
            pairs.append([[1, 0.5], [0.5, 0], [0.5, 0.5], [1, 0], [0, 1], [0.5, 1], [0, 0.5]][i % 7])
        s = elo.match_stats(pairs)
        half_width = (s["elo_hi"] - s["elo_lo"]) / 2
        self.assertTrue(15 < half_width < 40, half_width)

    def test_edge_cases(self):
        self.assertIsNone(elo.match_stats([])["score"])
        one = elo.match_stats([[1, 1]])
        self.assertEqual(one["score"], 1.0)
        self.assertIsNone(one["se"])
        perfect = elo.match_stats([[1, 1]] * 10)
        self.assertEqual(perfect["elo"], math.inf)
        self.assertEqual(elo.format_elo(perfect), "+inf [+inf, +inf]")
        self.assertEqual(elo.format_elo(elo.match_stats([])), "-")

    def test_unequal_clusters(self):
        s = elo.match_stats([[1, 0], [1], [0.5, 0.5], [0]])
        self.assertEqual(s["games"], 6)
        self.assertAlmostEqual(s["score"], 0.5)
        self.assertGreater(s["se"], 0)

    def test_elo_se(self):
        s = elo.match_stats([[1, 0.5], [0.5, 0], [0.5, 0.5], [1, 0]] * 25)
        se = elo.elo_se(s)
        self.assertAlmostEqual(se, s["se"] / (elo.ELO_C * 0.5 * 0.5))
        self.assertIsNone(elo.elo_se(elo.match_stats([[1, 1]] * 5)))


class IntervalTest(unittest.TestCase):
    def test_wilson(self):
        low, high = elo.wilson_interval(0, 500)
        self.assertEqual(low, 0.0)
        self.assertAlmostEqual(high, 0.00762, places=4)
        low, high = elo.wilson_interval(50, 100)
        self.assertAlmostEqual(low, 0.4038, places=3)
        self.assertAlmostEqual(high, 0.5962, places=3)
        self.assertEqual(elo.wilson_interval(0, 0), (None, None))
        self.assertEqual(elo.wilson_interval(10, 10)[1], 1.0)

    def test_mean_interval(self):
        mean, low, high = elo.mean_interval([1, 2, 3, 4, 5])
        self.assertAlmostEqual(mean, 3.0)
        half = elo.Z95 * math.sqrt(2.5 / 5)
        self.assertAlmostEqual(low, 3.0 - half)
        self.assertAlmostEqual(high, 3.0 + half)
        self.assertEqual(elo.mean_interval([]), (None, None, None))
        self.assertEqual(elo.mean_interval([7]), (7, None, None))


class AnchorFitTest(unittest.TestCase):
    def test_recovers_a_known_rating(self):
        true = 1870.0
        rows = []
        for anchor in (1500, 1700, 1900, 2100, 2300):
            games = 200
            rows.append({"anchor": anchor, "games": games, "points": games * elo.expected_score(true - anchor), "se": 0.03})
        fit = elo.fit_against_anchors(rows)
        self.assertAlmostEqual(fit["elo"], true, places=3)
        self.assertEqual(fit["games"], 1000)
        self.assertTrue(fit["lo"] < true < fit["hi"])
        self.assertTrue(10 < fit["se"] < 60)

    def test_single_anchor_equals_score_inversion(self):
        fit = elo.fit_against_anchors([{"anchor": 1900, "games": 100, "points": 64.0, "se": None}])
        self.assertAlmostEqual(fit["elo"], 1900 + elo.elo_from_score(0.64), places=4)

    def test_perfect_scores_stay_finite(self):
        fit = elo.fit_against_anchors([{"anchor": 1500, "games": 10, "points": 10.0, "se": None}])
        self.assertTrue(math.isfinite(fit["elo"]))
        self.assertGreater(fit["elo"], 3000)
        self.assertIsNone(elo.fit_against_anchors([])["elo"])


class RatingFitTest(unittest.TestCase):
    def test_recovers_known_ratings(self):
        true = {"a": 0.0, "b": 150.0, "c": 320.0, "d": -90.0}
        names = sorted(true)
        results = []
        for i, x in enumerate(names):
            for y in names[i + 1 :]:
                games = 10000
                e = elo.expected_score(true[x] - true[y])
                draws = 0.8 * min(e, 1 - e) * games
                wins = e * games - draws / 2
                losses = games - wins - draws
                results.append((x, y, wins, draws, losses))
        fit = elo.fit_ratings(results, anchor="a")
        for name in names:
            self.assertAlmostEqual(fit["ratings"][name], true[name], delta=0.5)
        self.assertEqual(fit["se"]["a"], 0.0)
        self.assertTrue(all(fit["se"][n] > 0 for n in names if n != "a"))

    def test_chain_without_direct_games(self):
        # a-b and b-c played, a-c did not: the chain still gives a-c.
        e1 = elo.expected_score(120)
        e2 = elo.expected_score(200)
        results = [("b", "a", e1 * 1000, 0, (1 - e1) * 1000), ("c", "b", e2 * 1000, 0, (1 - e2) * 1000)]
        fit = elo.fit_ratings(results, anchor="a")
        self.assertAlmostEqual(fit["ratings"]["b"], 120, delta=0.5)
        self.assertAlmostEqual(fit["ratings"]["c"], 320, delta=0.5)
        diff, se = elo.rating_difference(fit, "c", "a")
        self.assertAlmostEqual(diff, 320, delta=0.5)
        # The error of the chain is larger than that of either link.
        _, link = elo.rating_difference(fit, "b", "a")
        self.assertGreater(se, link)

    def test_mean_zero_without_anchor(self):
        fit = elo.fit_ratings([("x", "y", 60, 0, 40)])
        self.assertAlmostEqual(fit["ratings"]["x"] + fit["ratings"]["y"], 0.0, places=6)
        self.assertAlmostEqual(fit["ratings"]["x"] - fit["ratings"]["y"], elo.elo_from_score(0.6), delta=0.01)

    def test_draws_shrink_the_error(self):
        decisive = elo.fit_ratings([("x", "y", 50, 0, 50)], anchor="y")
        drawish = elo.fit_ratings([("x", "y", 10, 80, 10)], anchor="y")
        self.assertLess(drawish["se"]["x"], decisive["se"]["x"])
        # 100 decisive games at 50%: se of the score is 0.05.
        self.assertAlmostEqual(decisive["se"]["x"], 0.05 / (elo.ELO_C * 0.25), delta=0.5)

    def test_prior_keeps_perfect_scores_finite(self):
        fit = elo.fit_ratings([("x", "y", 20, 0, 0)], anchor="y", prior_games=1.0)
        self.assertTrue(math.isfinite(fit["ratings"]["x"]))
        self.assertGreater(fit["ratings"]["x"], 400)

    def test_empty(self):
        self.assertEqual(elo.fit_ratings([])["ratings"], {})


if __name__ == "__main__":
    unittest.main()
