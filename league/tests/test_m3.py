"""Tests of the milestone 3 runner and tools (docs/m3-families.md 12).

Pure parts (families, plan statistics, personality statistics, exchange-rate
mathematics, distinctness statistics, schedules) run everywhere; the tool
runs at toy size need the engine binary and use the alpha-beta and baseline
families, the only ones every build has.
"""

import json
import math
import os
import random
import subprocess
import sys
import unittest

import common
from cec import distinct, elo, families, measure, profiles, rates, stylestats
from cec.config import Config, ConfigError
from cec.seeds import DetRng
from cec.store import Store

from test_store import sample_result

ROOT = os.path.dirname(common.LEAGUE)
TOOLS = os.path.join(ROOT, "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import m3_balance  # noqa: E402
import m3_league  # noqa: E402
import m3_rates  # noqa: E402
import m3_style  # noqa: E402


class Args:
    """The common command-line arguments of a measurement tool."""

    config = None
    base_budget = 400
    family = None
    referee_family = None
    seed = 2026
    jobs = 1
    quiet = True
    db = None
    report = None
    date = None
    openings = None
    allow_build_change = False
    allow_stale_openings = True


# -- configuration and families ------------------------------------------------------------


class ConfigFamiliesTest(unittest.TestCase):
    def test_league_families_and_placeholder_rates(self):
        config = Config.load()
        self.assertEqual(config.league_families, list(families.LEAGUE_FAMILIES))
        for family in families.NEW_FAMILIES:
            self.assertEqual(config.exchange_permille(family), 1000, family)
            for stage in (1, 2, 3):
                self.assertEqual(config.talent_permille(family, stage), config.talent_permille("default", stage))
        self.assertIn("baseline", config.known_families())

    def test_parse_families(self):
        config = Config.load()
        self.assertEqual(families.parse_families("league", config), list(families.LEAGUE_FAMILIES))
        self.assertEqual(families.parse_families("all", config), list(families.LEAGUE_FAMILIES))
        self.assertEqual(families.parse_families(None, config), list(families.LEAGUE_FAMILIES))
        self.assertEqual(families.parse_families(" human , mcts ", config), ["human", "mcts"])
        self.assertEqual(families.parse_families("baseline", config), ["baseline"])
        for bad in ("humans", "human,human", ","):
            with self.assertRaises(ConfigError, msg=bad):
                families.parse_families(bad, config)

    def test_korean_names(self):
        self.assertEqual(families.family_ko("mcts"), "직관파 (mcts)")
        self.assertEqual(len(families.PLANS), 8)
        self.assertEqual(families.PLAN_KO["trade_down"], "교환 후 엔드게임")


class RefereeStaysAlphaBetaTest(common.TempDirTestCase):
    """Design 12.2: --family changes the players only; the referee is
    always the alpha-beta referee unless --referee-family says otherwise."""

    def test_measure_context(self):
        args = Args()
        args.family = "baseline"
        ctx = measure.Context(args, "t")
        self.assertIsNone(ctx.config.referee.get("family"))
        self.assertEqual(ctx.referee_family(), "alphabeta")
        args.referee_family = "baseline"
        ctx = measure.Context(args, "t")
        self.assertEqual(ctx.config.referee.get("family"), "baseline")
        self.assertEqual(ctx.referee_family(), "baseline")

    def test_command_line(self):
        from cec.__main__ import _load_config, build_parser

        args = build_parser().parse_args(["batch", "jobs.json", "--db", "x", "--run", "r", "--family", "human"])
        self.assertIsNone(_load_config(args).referee.get("family"))
        args = build_parser().parse_args(["batch", "jobs.json", "--db", "x", "--run", "r", "--referee-family", "baseline"])
        self.assertEqual(_load_config(args).referee.get("family"), "baseline")

    def test_test_profiles_keep_an_alpha_beta_referee(self):
        for family in families.NEW_FAMILIES:
            players = profiles.test_profiles(family)
            self.assertEqual(players["referee"]["family"], "alphabeta")
            self.assertTrue(players["referee"]["referee"])
            alpha = profiles.test_profiles("alphabeta")
            for name in profiles.TEST_PLAYER_NAMES:
                self.assertEqual(players[name], profiles.with_family(alpha[name], family), name)

    def test_default_places_follow_the_milestone(self):
        args = Args()
        ctx = measure.Context(args, "sensitivity")
        self.assertTrue(ctx.db_path.endswith(os.path.join("data", "m2", "sensitivity.sqlite")))
        self.assertTrue(ctx.report_path.endswith(os.path.join("reports", "m2-sensitivity.md")))
        args.family = "human"
        ctx = measure.Context(args, "sensitivity")
        self.assertEqual(ctx.milestone, "m3")
        self.assertTrue(ctx.db_path.endswith(os.path.join("data", "m3", "sensitivity.sqlite")))
        self.assertTrue(ctx.report_path.endswith(os.path.join("reports", "m3-sensitivity-human.md")))
        args.family = None
        ctx = measure.Context(args, "balance", milestone="m3")
        self.assertTrue(ctx.report_path.endswith(os.path.join("reports", "m3-balance.md")))

    def test_run_names_change_with_the_referee_rule(self):
        args = Args()
        args.family = "baseline"
        plain = measure.Context(args, "t").run_name("x")
        args.referee_family = "baseline"
        self.assertNotEqual(plain, measure.Context(args, "t").run_name("x"))


class RandomProfileFamiliesTest(unittest.TestCase):
    def test_without_families_nothing_changes(self):
        a = profiles.random_profile(DetRng(5), "p", "alphabeta", 400)
        b = profiles.random_profile(DetRng(5), "p", "alphabeta", 400, families=None)
        self.assertEqual(a, b)

    def test_the_family_is_drawn_last(self):
        names = list(families.LEAGUE_FAMILIES)
        seen = set()
        for seed in range(200):
            fixed = profiles.random_profile(DetRng(seed), "p", "alphabeta", 400)
            mixed = profiles.random_profile(DetRng(seed), "p", "alphabeta", 400, families=names)
            self.assertIn(mixed["family"], names)
            seen.add(mixed["family"])
            self.assertEqual({k: v for k, v in mixed.items() if k != "family"}, {k: v for k, v in fixed.items() if k != "family"})
            self.assertEqual(profiles.profile_problems(mixed), [])
        self.assertEqual(seen, set(names))


class TestPlayerFilesTest(unittest.TestCase):
    def test_profiles_m3_match_the_generator(self):
        done = subprocess.run(
            [sys.executable, os.path.join(TOOLS, "m3_profiles.py"), "--check"],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stdout.decode("utf-8", "replace"))

    def test_trial_league_roster(self):
        roster = families.trial_league_roster()
        self.assertEqual(len(roster), 15)
        self.assertEqual(len({p["name"] for p in roster}), 15)
        for player in roster:
            self.assertEqual(profiles.profile_problems(player), [])
            self.assertTrue(all(v == 0 for v in player["personality"].values()))
        self.assertIn("planner-standard", {p["name"] for p in roster})
        with open(os.path.join(ROOT, "profiles", "m3", "test-league.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["players"], roster)

    def test_noise_free_players(self):
        profile = profiles.noise_free(profiles.make_profile("p", "human", 10))
        self.assertEqual((profile["abilities"]["focus"], profile["abilities"]["mental"]), (20, 20))
        self.assertEqual(profile["abilities"]["calc"], 10)


# -- the planner's plan line -------------------------------------------------------------------


def move(plan, fit=1, change=0, book=False, age=0):
    return {"plan": plan, "target": "-", "age": age, "change": change, "fit": fit, "book": book}


class PlanInfoTest(unittest.TestCase):
    def test_plan_line(self):
        extras = {"family": "planner", "plan": "open_file", "plantarget": "file:e", "planage": "2", "planchange": "0", "planfit": "1"}
        self.assertEqual(
            families.plan_info(extras), {"plan": "open_file", "target": "file:e", "age": 2, "change": 0, "fit": 1}
        )
        self.assertIsNone(families.plan_info({"family": "alphabeta"}))
        self.assertIsNone(families.plan_info(None))
        broken = families.plan_info({"plan": "none", "planage": "x"})
        self.assertEqual((broken["plan"], broken["age"], broken["fit"], broken["target"]), ("none", None, None, "-"))

    def test_statistics(self):
        game1 = [
            move("kingside_attack", fit=1, change=1, book=True),  # book: not in the fit share
            move("kingside_attack", fit=0),
            move("kingside_attack", fit=1),
            move("none", fit=0, change=1),
            move("trade_down", fit=1, change=1),
            move("trade_down", fit=1),
        ]
        game2 = [move("outpost", fit=0, change=1), move(None, fit=None)]
        stats = families.plan_statistics([game1, game2])
        self.assertEqual(stats["sides"], 2)
        self.assertEqual(stats["persistence"]["count"], 2)  # kingside 3, outpost 1 (ended by a move without a line)
        self.assertEqual(stats["persistence"]["mean"], 2.0)
        self.assertEqual(stats["censored"]["count"], 1)  # trade_down 2, cut by the game end
        self.assertEqual(stats["censored"]["mean"], 2.0)
        self.assertEqual(stats["none_runs"]["count"], 1)
        self.assertEqual(stats["fit_moves"], 5)  # 2 kingside (not the book move), 2 trade_down, 1 outpost
        self.assertAlmostEqual(stats["fit_ratio"], 3 / 5)
        self.assertEqual(stats["changes_per_side"], (3 + 1) / 2)
        self.assertEqual(stats["usage_counts"], {"kingside_attack": 3, "none": 1, "outpost": 1, "trade_down": 2})
        self.assertEqual(stats["moves_without_line"], 1)
        self.assertEqual(dict(stats["histogram"])["3"], 1)

    def test_sequences_from_a_store(self):
        result = sample_result("plan/00000a")
        planner = profiles.make_profile("planner-standard", "planner", 10)
        result["black_identity"] = planner
        result["black_hash"] = profiles.profile_hash(planner)
        for m in result["moves"]:
            if m["side"] == "b":
                m["extras"] = {"family": "planner", "plan": "central_break", "plantarget": "sq:d5",
                               "planage": "0", "planchange": "1", "planfit": "1"}
        path = os.path.join(self._tmp(), "p.sqlite")
        with Store(path) as store:
            run_id = store.ensure_run("r", common.make_config())
            store.save_game(run_id, result)
            game = store.games(run_id)[0]
            sides = families.plan_sequences(store, game)
        self.assertEqual(len(sides), 1)
        self.assertEqual([m["plan"] for m in sides[0]], ["central_break", "central_break"])
        self.assertEqual(families.plan_statistics(sides)["fit_ratio"], 1.0)

    def _tmp(self):
        import tempfile

        holder = tempfile.TemporaryDirectory(prefix="cec-test-")
        self.addCleanup(holder.cleanup)
        return holder.name


# -- personality statistics ----------------------------------------------------------------------


class StyleStatisticsTest(unittest.TestCase):
    START = "4k3/8/3p4/4n3/8/5N2/8/4K3 w - - 0 1"

    def test_board_and_captures(self):
        board = stylestats.board_of(self.START)
        self.assertEqual((board["e5"], board["f3"], board["d6"], board["e8"]), ("n", "N", "p", "k"))
        self.assertEqual(stylestats.capture_of(self.START, "f3e5"), ("N", "n"))
        self.assertEqual(stylestats.capture_of(self.START, "e1e2"), ("K", None))
        # En passant takes a pawn that is not on the target square.
        ep = "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2"
        self.assertEqual(stylestats.capture_of(ep, "e5d6"), ("P", "p"))
        self.assertEqual(stylestats.material_balance(self.START, "w"), -1)
        self.assertEqual(stylestats.pawn_count(ep), 2)

    def moves(self):
        return [
            {"ply": 1, "side": "w", "move": "f3e5", "fen": "4k3/8/3p4/4N3/8/8/8/4K3 b - - 0 1", "nodes": 100},
            {"ply": 2, "side": "b", "move": "d6e5", "fen": "4k3/8/8/4p3/8/8/8/4K3 w - - 0 2", "nodes": 50},
            {"ply": 3, "side": "w", "move": "e1d2", "fen": "4k3/8/8/4p3/8/8/3K4/8 b - - 1 2", "nodes": 120},
        ]

    def test_trades(self):
        self.assertEqual(stylestats.trades_in(self.START, self.moves()), 1)
        # A rook that took a knight and is taken back is no trade (3 against 5).
        start = "4k3/8/3p4/4n3/8/8/8/4RK2 w - - 0 1"
        moves = [
            {"ply": 1, "side": "w", "move": "e1e5", "fen": "4k3/8/3p4/4R3/8/8/8/5K2 b - - 0 1"},
            {"ply": 2, "side": "b", "move": "d6e5", "fen": "4k3/8/8/4p3/8/8/8/5K2 w - - 0 2"},
        ]
        self.assertEqual(stylestats.trades_in(start, moves), 0)

    def test_game_statistics(self):
        game = {"opening_fen": self.START, "opening_plies": 57, "result": "1/2-1/2", "start_fen": None}
        budgets = {"white": {"clock": "node_clock", "base": 1000, "inc": 10}}
        events = [{"kind": "sacrifice", "side": "w", "confirmed": True}, {"kind": "sacrifice", "side": "w", "confirmed": False}]
        stats = stylestats.game_statistics(game, self.moves(), events, "w", budgets)
        self.assertEqual(stats["sacrifices"], 1)
        self.assertEqual(stats["trades"], 1)
        self.assertEqual(stats["draw"], 1)
        # After 1.Nxe5 White is ahead, after 2...dxe5 and 3.Kd2 behind by a pawn.
        self.assertEqual(stats["behind_share"], 0.5)
        # Ply 57 + 3 = 60: the pawns after White's third move.
        self.assertEqual(stats["pawns_at_60"], 1)
        # The game never reaches ply 80.
        self.assertIsNone(stats["budget_share_80"])
        game["opening_plies"] = 77
        stats = stylestats.game_statistics(game, self.moves(), [], "w", budgets)
        self.assertIsNone(stats["pawns_at_60"])
        self.assertAlmostEqual(stats["budget_share_80"], 220 / (1000 + 2 * 10))

    def test_tests(self):
        rng = random.Random(1)
        high = [rng.gauss(1.0, 1.0) for _ in range(400)]
        low = [rng.gauss(0.0, 1.0) for _ in range(400)]
        diff, t, p = stylestats.welch_one_sided(high, low)
        self.assertGreater(diff, 0.5)
        self.assertLess(p, 1e-6)
        _, _, p_reverse = stylestats.welch_one_sided(low, high)
        self.assertGreater(p_reverse, 0.99)
        self.assertEqual(stylestats.welch_one_sided([1.0], [0.0, 1.0]), (None, None, None))
        self.assertEqual(stylestats.welch_one_sided([1.0, 1.0], [1.0, 1.0])[2], 0.5)
        _, z, p = stylestats.two_proportion_one_sided(120, 400, 60, 400)
        self.assertGreater(z, 4)
        self.assertLess(p, 1e-4)
        self.assertAlmostEqual(stylestats.normal_upper_tail(1.959963984540054), 0.025, places=6)

    def test_axis_directions(self):
        # Contempt +2 must draw less.
        plus = [0] * 90 + [1] * 10
        minus = [0] * 60 + [1] * 40
        result = stylestats.axis_test("contempt", plus, minus)
        self.assertLess(result["p"], 0.01)
        self.assertLess(result["diff"], 0)
        self.assertGreater(stylestats.axis_test("contempt", minus, plus)["p"], 0.99)
        # Materialism +2 must play behind less; None values are dropped.
        result = stylestats.axis_test("materialism", [0.1] * 50 + [0.2] * 50 + [None], [0.3] * 50 + [0.4] * 50)
        self.assertEqual(result["n_plus"], 100)
        self.assertLess(result["p"], 0.01)
        self.assertEqual(set(stylestats.AXIS_STATISTIC), set(profiles.PERSONALITY))


# -- exchange-rate mathematics -----------------------------------------------------------------


class RatesMathTest(unittest.TestCase):
    def test_interpolation_and_crossing(self):
        points = [(-2, -300.0), (-1, -150.0), (0, -50.0), (1, 40.0), (2, 120.0)]
        x, side, segment = rates.crossing(points)
        self.assertEqual((side, segment), ("inside", 2))
        self.assertAlmostEqual(x, 50 / 90)
        self.assertAlmostEqual(rates.interpolate(points, x)[0], 0.0)
        self.assertEqual(rates.interpolate(points, 3)[1], True)
        self.assertAlmostEqual(rates.interpolate(points, 3)[0], 200.0)
        self.assertEqual(rates.crossing([(0, 10.0), (1, 20.0)])[1], "below")
        self.assertEqual(rates.crossing([(0, -10.0), (1, -20.0)])[1], "above")
        self.assertEqual(rates.crossing([(0, -10.0), (1, 0.0)])[:2], (1, "inside"))
        self.assertTrue(rates.monotone(points))
        self.assertFalse(rates.monotone([(0, 1.0), (1, 0.0)]))

    def test_newton_fit_matches_the_reference_fit(self):
        results = [
            ("a-x1", "anchor", 120, 60, 220),
            ("a-x2", "a-x1", 200, 80, 120),
            ("a-x4", "a-x2", 180, 100, 120),
            ("a-x2", "anchor", 30, 4, 6),
        ]
        reference = elo.fit_ratings(results, anchor="anchor", prior_games=0.5)["ratings"]
        fast = rates.fit_newton(results, "anchor", prior_games=0.5)
        for player, value in reference.items():
            self.assertAlmostEqual(fast[player], value, delta=0.5, msg=player)

    def test_bootstrap_is_deterministic(self):
        results = [("b", "a", 50, 20, 30)]

        def statistic(sample):
            return rates.fit_newton(sample, "a")["b"]

        first = rates.bootstrap(results, statistic, replicates=200, seed=7)
        self.assertEqual(first, rates.bootstrap(results, statistic, replicates=200, seed=7))
        low, high = rates.interval_of(first)
        point = rates.fit_newton(results, "a")["b"]
        self.assertLess(low, point)
        self.assertGreater(high, point)
        self.assertTrue(rates.straddles(low, high, point))
        self.assertTrue(rates.straddles(None, high, 0))

    def test_link_choice(self):
        probes = {250: 0.10, 500: 0.30, 1000: 0.45, 2000: 0.55, 4000: 0.80}
        self.assertEqual(m3_rates.choose_link([250, 500, 1000, 2000, 4000], probes), 1000)
        self.assertEqual(m3_rates.choose_link([500, 2000], {500: 0.4, 2000: 0.6}), 500)
        self.assertIsNone(m3_rates.choose_link([500], {500: None}))

    def test_evaluate_finds_the_rate_and_the_gaps(self):
        ratings = {
            "human-x0.25": -400.0, "human-x0.5": -250.0, "human-x1": -100.0, "human-x2": 50.0, "human-x4": 200.0,
            "alphabeta-x0.5": -170.0, "alphabeta-x1": 0.0, "alphabeta-x2": 170.0,
        }
        result = m3_rates.evaluate(ratings, "human", [250, 500, 1000, 2000, 4000], [500, 1000, 2000])
        self.assertAlmostEqual(2 ** result["x"], 2 ** (2 / 3))
        gap_half, extrapolated = result["gaps"][0.5]
        self.assertFalse(extrapolated)
        self.assertAlmostEqual(gap_half, -150.0 - (-170.0))
        self.assertTrue(math.isinf(m3_rates.x_value({"x": None, "side": "above"})))


# -- distinctness ----------------------------------------------------------------------------------


class DistinctMathTest(unittest.TestCase):
    def test_agreement_and_differences(self):
        positions = ["p1", "p2", "p3", "p4"]
        a = {"p1": "e2e4", "p2": "d2d4", "p3": "g1f3", "p4": "c2c4"}
        b = {"p1": "e2e4", "p2": "d2d4", "p3": "b1c3"}
        self.assertEqual(distinct.agreement(a, b, positions), (2, 3))
        same = dict(a)
        mean, low, high, n = distinct.paired_difference((a, same), (a, b), positions)
        self.assertEqual(n, 3)
        self.assertAlmostEqual(mean, 1 / 3)
        self.assertLess(low, mean)
        self.assertTrue(distinct.pair_verdict(0.55, 0.70, 0.80))
        self.assertFalse(distinct.pair_verdict(0.65, 0.70, 0.80))  # only 5 points below
        self.assertFalse(distinct.pair_verdict(0.72, 0.95, 0.95))  # above 70%
        self.assertIsNone(distinct.pair_verdict(None, 0.7, 0.8))

    def test_candidates(self):
        self.assertEqual(distinct.candidate_plies(20), [16, 17, 18, 19])
        self.assertEqual(distinct.candidate_plies(10), [])
        order = distinct.seeded_order(range(10), 5, "game")
        self.assertEqual(order, distinct.seeded_order(range(10), 5, "game"))
        self.assertEqual(sorted(order), list(range(10)))
        self.assertNotEqual(order, distinct.seeded_order(range(10), 6, "game"))
        self.assertEqual(distinct.position_id("fen", ["e2e4"]), distinct.position_id("fen", ["e2e4"]))
        self.assertNotEqual(distinct.position_id("fen", ["e2e4"]), distinct.position_id("fen", []))


# -- schedules of the tools ----------------------------------------------------------------------


class ScheduleTest(unittest.TestCase):
    def openings(self, count):
        return [{"id": i, "fen": f"fen-{i}"} for i in range(count)]

    def test_trial_league_openings(self):
        roster = families.trial_league_roster()
        jobs, mode = m3_league.schedule(roster, 4, self.openings(420), 2026)
        self.assertEqual(len(jobs), 840)
        self.assertEqual(mode, "global")
        by_pair = {}
        for job in jobs:
            by_pair.setdefault(job["meta"]["match"], []).append(job)
        self.assertEqual(len(by_pair), 105)
        used = []
        for match, items in by_pair.items():
            fens = [j["opening"]["fen"] for j in items]
            # Two games per opening (colours swapped), four openings per pair.
            self.assertEqual(len(set(fens)), 4)
            for rnd in range(4):
                pair = [j for j in items if j["meta"]["round"] == rnd]
                self.assertEqual(len(pair), 2)
                self.assertEqual(pair[0]["opening"], pair[1]["opening"])
                self.assertEqual(pair[0]["white"]["profile"], pair[1]["black"]["profile"])
            used += list(set(fens))
        self.assertEqual(len(used), len(set(used)))  # no opening twice in the whole league
        self.assertEqual(len({j["seed"] for j in jobs}), 840)
        # With the provisional set (240) openings are distinct within a pair only.
        jobs, mode = m3_league.schedule(roster, 4, self.openings(240), 2026)
        self.assertEqual(mode, "per_pair")
        for match in {j["meta"]["match"] for j in jobs}:
            fens = [j["opening"]["fen"] for j in jobs if j["meta"]["match"] == match]
            self.assertEqual(len(set(fens)), 4)
        with self.assertRaises(ConfigError):
            m3_league.schedule(roster, 4, self.openings(3), 2026)

    def test_balance_conditions_and_loss_sets(self):
        class A:
            mult = None
            level = None
            conditions = "1,perfect"

        self.assertEqual(m3_balance.parse_conditions(A()), ["1", "perfect"])
        A.mult = 0.5
        self.assertEqual(m3_balance.parse_conditions(A()), ["0.5"])
        A.mult = 3
        with self.assertRaises(ConfigError):
            m3_balance.parse_conditions(A())
        self.assertEqual(len(m3_style.loss_players("human", "single")), 8)
        self.assertEqual(len(m3_style.loss_players("human", "both")), 14)
        labels = [label for label, _ in m3_style.loss_players("human", "both")]
        self.assertEqual(len(labels), len(set(labels)))


# -- the tools at toy size --------------------------------------------------------------------------


@common.requires_engine
class ToolRunTest(common.TempDirTestCase):
    """Every milestone 3 match tool runs end to end with the alpha-beta and
    baseline families at a tiny budget and writes its report."""

    TOY = ["--base-budget", "200", "--jobs", "1", "--quiet", "--allow-stale-openings", "--date", "2026-11-29"]

    def tool(self, name, *args, codes=(0, 1)):
        report = self.path(f"{name}.md")
        command = [sys.executable, os.path.join(TOOLS, name), "--report", report, *args]
        done = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
        output = done.stdout.decode("utf-8", "replace")
        self.assertIn(done.returncode, codes, output[-2000:])
        with open(report, encoding="utf-8") as handle:
            text = handle.read()
        for word in ("엔진 빌드 해시", "기준 예산 B", "가문 환율", "판 수", "심판 가문"):
            self.assertIn(word, text, name)
        return text

    def test_match_tools(self):
        league_db = self.path("league.sqlite")
        text = self.tool(
            "m3_league.py", "--families", "alphabeta,baseline", "--levels", "10", "--rounds", "2",
            "--db", league_db, *self.TOY,
        )
        self.assertIn("무승부율", text)
        self.assertIn("가문별 성적", text)
        text = self.tool(
            "m3_balance.py", "--families", "alphabeta,baseline", "--conditions", "1", "--games", "2",
            "--max-games", "2", "--db", self.path("balance.sqlite"), *self.TOY,
        )
        self.assertIn("가장 강한", text)
        text = self.tool(
            "m3_rates.py", "--families", "baseline", "--mults", "0.5,1", "--ab-mults", "1", "--games", "2",
            "--probe", "2", "--max-games", "2", "--bootstrap", "50", "--db", self.path("rates.sqlite"), *self.TOY,
        )
        self.assertIn("[budget.exchange_rate]", text)
        text = self.tool(
            "m3_style.py", "--families", "baseline", "--opponents", "baseline", "--axes", "trade",
            "--games", "2", "--db", self.path("style.sqlite"), *self.TOY,
        )
        self.assertIn("교환 성향", text)
        text = self.tool(
            "m3_style.py", "--loss", "--families", "baseline", "--games", "2", "--max-games", "2",
            "--db", self.path("loss.sqlite"), *self.TOY,
        )
        self.assertIn("all+2", text)
        text = self.tool(
            "m3_distinct.py", "--build", "--run", "--source", league_db, "--positions", "6", "--per-game", "2",
            "--families", "alphabeta,baseline", "--allow-no-searchmoves",
            "--positions-file", self.path("positions.json"), "--answers", self.path("answers.jsonl"), *self.TOY,
        )
        self.assertIn("가문 쌍", text)
        with open(self.path("positions.json"), encoding="utf-8") as handle:
            positions = json.load(handle)
        self.assertEqual(positions["meta"]["count"], 6)
        for position in positions["positions"]:
            self.assertGreaterEqual(len(position["moves"]), distinct.MIN_HISTORY)
        report = self.path("plans.md")
        done = subprocess.run(
            [sys.executable, os.path.join(TOOLS, "m3_plans.py"), "--db", league_db, "--family", "alphabeta", "--report", report],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stdout.decode("utf-8", "replace"))


# -- regressions of the verification (reports/m3-verification.md) --------------------------------


class VerificationFixesTest(common.TempDirTestCase):
    def test_source_tools_refuse_to_pool_runs(self):
        import m3_distinct
        import m3_plans

        config = Config.load()
        db = self.path("league.sqlite")
        with Store(db) as store:
            store.ensure_run("league-aaaa", config, base_budget=300)
        self.assertEqual(m3_distinct.load_source_games([db], "league-"), [])
        with Store(db) as store:
            store.ensure_run("league-bbbb", config, base_budget=200)
            with self.assertRaises(ConfigError):
                families.select_runs(store, "league-")
            self.assertEqual(len(families.select_runs(store, "league-", pool=True)), 2)
            self.assertEqual(list(families.select_runs(store, "league-bbbb").values()), ["league-bbbb"])
        with self.assertRaises(ConfigError):
            m3_distinct.load_source_games([db], "league-")
        with self.assertRaises(ConfigError):
            m3_plans.collect([db], "planner", "league-")
        self.assertEqual(m3_distinct.load_source_games([db], "league-", pool=True), [])

    def test_rates_referee_excludes_the_multiplier(self):
        from cec import budget

        config = Config.load()
        ones = {name: 1.0 for name in config.data["budget"].get("exchange_rate", {})}
        flat = config.with_overrides({"budget": {"exchange_rate": ones}})
        ab = profiles.make_profile("ab", "alphabeta", 10)
        std = profiles.make_profile("p", "human", 10)
        league_cfg = config.with_overrides({"budget": {"exchange_rate": dict(ones, human=4.0)}})
        league = budget.referee_budget(
            league_cfg, None,
            [budget.player_budget(std, league_cfg)["average"], budget.player_budget(ab, league_cfg)["average"]],
        )
        self.assertEqual(m3_rates.referee_nodes(flat, None, std, ab), league)
        self.assertEqual(league, 8 * config.base_budget)

    def test_rates_doubling_covers_the_crossing_segment(self):
        mults = [250, 500, 1000, 2000, 4000]
        # Crossing at 2.24x (segment x2-x4), link at 1x.
        keys = m3_rates.path_matches("human", mults, 2, math.log2(2.24))
        self.assertEqual(keys, ["curve/human/x1-x2", "curve/human/x2-x4"])
        self.assertEqual(m3_rates.segment_of(mults, 0.0), (1, 2))
        self.assertEqual(m3_rates.path_matches("human", mults, 2, -math.inf), [
            "curve/human/x0.25-x0.5", "curve/human/x0.5-x1"])
        self.assertEqual(m3_rates.path_matches("human", mults, 2, math.inf), [
            "curve/human/x1-x2", "curve/human/x2-x4"])
        self.assertEqual(m3_rates.path_matches("alphabeta", [500, 1000, 2000], 1, -1.0), ["curve/alphabeta/x0.5-x1"])

    def test_style_tests_use_pairs(self):
        # Two games of a pair share most of their value: the pair is the unit.
        rng = random.Random(3)
        plus, minus, kp, km = [], [], [], []
        for pair in range(60):
            base = rng.gauss(0.0, 1.0)
            for _ in range(2):
                plus.append(base + 0.3 + rng.gauss(0.0, 0.2))
                kp.append(("m", pair))
            base = rng.gauss(0.0, 1.0)
            for _ in range(2):
                minus.append(base + rng.gauss(0.0, 0.2))
                km.append(("n", pair))
        paired = stylestats.axis_test("budget_habit", minus, plus, km, kp)
        independent = stylestats.axis_test("budget_habit", minus, plus)
        self.assertEqual(paired["units"], "pairs")
        self.assertEqual(paired["n_plus_units"], 60)
        self.assertGreater(paired["p"], independent["p"])
        low, high = paired["ci"]
        self.assertLess(low, paired["diff"])
        self.assertGreater(high, paired["diff"])
        self.assertEqual(stylestats.pair_means([1.0, 3.0, None, 5.0], [1, 1, 2, 2]), [2.0, 5.0])

    def test_single_family_values(self):
        config = Config.load()
        self.assertEqual(families.parse_family("human", config), "human")
        for bad in ("league", "all", "human,mcts", "no-such-family"):
            with self.assertRaises(ConfigError):
                families.parse_family(bad, config)

    def test_configuration_ranges_and_pack_strength(self):
        config = Config.load()
        for override in (
            {"budget": {"exchange_rate": {"mcts": 6.0}}},
            {"budget": {"exchange_rate": {"mcts": 0.2}}},
            {"talent": {"budget_mult": {"mcts": {"stage3": 64.0}}}},
            {"talent": {"budget_mult": {"mcts": {"stage2": 0.5}}}},
            {"talent": {"pack_level": {"planner": {"stage2": 4}}}},
        ):
            with self.assertRaises(ConfigError, msg=str(override)):
                config.with_overrides(override)
        self.assertEqual([config.pack_level("planner", s) for s in range(4)], [0, 0, 2, 3])
        lowered = config.with_overrides({"talent": {"pack_level": {"planner": {"stage2": 1, "stage3": 2}}}})
        self.assertEqual([lowered.pack_level("planner", s) for s in (2, 3)], [1, 2])
        self.assertEqual(lowered.pack_level("mcts", 3), 3)
        config.with_overrides({"budget": {"exchange_rate": {"mcts": 4.0, "human": 0.25}}})

    def test_plan_intervals_use_game_sides(self):
        self.assertEqual(families.cluster_ratio_interval([(1, 2)]), (None, None))
        low, high = families.cluster_ratio_interval([(5, 10), (2, 10), (8, 10), (4, 10)])
        self.assertLess(low, 0.475)
        self.assertGreater(high, 0.475)

    def test_rating_against_the_mean(self):
        fit = elo.fit_ratings([("a", "b", 30, 10, 10), ("b", "c", 20, 10, 20), ("a", "c", 25, 10, 15)], prior_games=0.5)
        value, low, high = elo.against_mean_interval(fit, ["a"])
        self.assertAlmostEqual(value, fit["ratings"]["a"])
        self.assertLess(low, value)
        self.assertGreater(high, value)
        everyone, lo, hi = elo.against_mean_interval(fit, ["a", "b", "c"])
        self.assertAlmostEqual(everyone, 0.0, places=6)
        self.assertIsNone(lo)

    def test_balance_spread_interval_reselects_the_extremes(self):
        results = [("a", "b", 20, 20, 20), ("a", "c", 20, 20, 20), ("b", "c", 20, 20, 20)]
        low, high = m3_balance.spread_interval(results, ["a", "b", "c"], 300, 7)
        # Equal families: the max - min interval stays above 0 and is not
        # centred on the point estimate 0.
        self.assertGreaterEqual(low, 0.0)
        self.assertGreater(high, 20.0)

    def test_expected_cpu_time_of_a_job_list(self):
        config = Config.load()
        player = measure.as_player(profiles.make_profile("p", "alphabeta", 10))
        job = {"white": player, "black": player, "base_budget": 1000, "referee_mode": "every_move"}
        nodes = measure.expected_game_nodes(job, config)
        moves = config.average_moves
        self.assertGreater(nodes, 2 * moves * 8 * 1000)
        on_demand = measure.expected_game_nodes(dict(job, referee_mode="on_demand"), config)
        self.assertLess(on_demand, nodes)
        self.assertAlmostEqual(measure.expected_cpu_seconds([job, job], config), 2 * nodes / measure.ESTIMATE_NPS)

    def test_expected_cpu_counts_every_job_of_a_run_once(self):
        config = Config.load()
        player = measure.as_player(profiles.make_profile("p", "alphabeta", 10))

        def jobs(*ids):
            return [{"job_id": i, "white": player, "black": player, "base_budget": 1000} for i in ids]

        one = measure.expected_cpu_seconds(jobs("a"), config)
        runs = {}
        # A tool in phases: probes, then full matches that include the probes.
        first, last = measure.note_expected_cpu(runs, jobs("a", "b"), "run", config)
        self.assertEqual(first[0], 2)
        self.assertEqual(last[0], 2)
        first, last = measure.note_expected_cpu(runs, jobs("c"), "run", config)
        self.assertEqual((first[0], last[0]), (2, 3))
        first, last = measure.note_expected_cpu(runs, jobs("a", "b", "c", "d"), "run", config)
        self.assertEqual((first[0], last[0]), (2, 4))
        self.assertAlmostEqual(last[1], 4 * one)
        # A second run of the same tool adds to both totals.
        first, last = measure.note_expected_cpu(runs, jobs("x"), "other", config)
        self.assertEqual((first[0], last[0]), (3, 5))


if __name__ == "__main__":
    unittest.main()
