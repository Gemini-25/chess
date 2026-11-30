"""Unit tests: the exhibition league (pairings, openings, jobs, standings,
ratings, stakes, making and finding a league). No engine needed."""

import collections
import json
import sqlite3
import unittest

import common
import spectator as sp
from cec import exhibition as ex
from cec import game as game_mod
from cec import profiles
from cec.config import Config, ConfigError
from cec.source import GameResult, NoMoreRounds


def result(number, white, black, outcome, job=None):
    return GameResult(job or f"g{number}", number, 1, "m", white, black, outcome, "checkmate", 40)


class PairingTest(unittest.TestCase):
    def check_double_round_robin(self, count):
        rounds = ex.double_round_robin(count)
        expected_rounds = 2 * (count - 1) if count % 2 == 0 else 2 * count
        self.assertEqual(len(rounds), expected_rounds)
        meetings = collections.Counter()
        whites = collections.Counter()
        for pairs in rounds:
            seated = [seat for pair in pairs for seat in pair]
            self.assertEqual(len(seated), len(set(seated)))  # one match per player per round
            self.assertEqual(len(pairs), count // 2)
            for a, b in pairs:
                meetings[frozenset((a, b))] += 1
                whites[(a, b)] += 1
        self.assertEqual(len(meetings), count * (count - 1) // 2)
        self.assertEqual(set(meetings.values()), {2})  # two matches: four games
        # The second meeting swaps who has White in game 1.
        for pair in meetings:
            a, b = tuple(pair)
            self.assertEqual((whites[(a, b)], whites[(b, a)]), (1, 1))
        rests = collections.Counter()
        for pairs in rounds:
            seated = {seat for pair in pairs for seat in pair}
            for seat in set(range(count)) - seated:
                rests[seat] += 1
        if count % 2:
            self.assertEqual(set(rests.values()), {2})
        else:
            self.assertEqual(rests, collections.Counter())

    def test_double_round_robin(self):
        for count in (2, 3, 4, 5, 6, 7, 10):
            self.check_double_round_robin(count)

    def test_definition_variants(self):
        raw = ex.load_definition_file()
        full = ex.resolve_definition(raw, "full")
        self.assertEqual([len(d["players"]) for d in full["divisions"]], [10, 10])
        div1 = ex.resolve_definition(raw, "full", divisions=1)
        self.assertEqual(div1["variant"], "div1")
        self.assertEqual([len(d["players"]) for d in div1["divisions"]], [10])
        quick = ex.resolve_definition(raw, "quick")
        self.assertEqual(len(quick["divisions"][0]["players"]) , 6)
        self.assertEqual(quick["base_budget"], 2000)
        players = {p["key"]: p for d in full["divisions"] for p in d["players"]}
        self.assertEqual(players["alphabeta-spender"]["profile"]["personality"]["budget_habit"], -200)
        self.assertEqual(players["alphabeta-spender"]["profile"]["name"], "alphabeta-spender")
        self.assertEqual(players["alphabeta-standard"]["profile"]["personality"]["budget_habit"], 0)
        self.assertEqual(players["knowledge-awakened2"]["history"]["state"], "declining")
        for key, player in players.items():
            self.assertEqual(player["profile"]["name"], key)
            profiles.validate_profile(player["profile"])
        # Every family is in both divisions.
        for division in full["divisions"]:
            self.assertEqual({p["profile"]["family"] for p in division["players"]},
                             {"alphabeta", "human", "knowledge", "mcts", "planner"})

    def test_plan_is_deterministic_and_uses_each_opening_once(self):
        raw = ex.load_definition_file()
        definition = ex.resolve_definition(raw, "full")
        openings = sp.opening_set()
        players, matches = ex.plan_league(definition, openings)
        self.assertEqual(len(matches), 180)
        self.assertEqual(len({m["opening_id"] for m in matches}), 180)
        self.assertEqual(ex.plan_league(definition, openings), (players, matches))
        other = dict(definition, seed=definition["seed"] + 1)
        self.assertNotEqual(ex.plan_league(other, openings)[1], matches)
        per_round = collections.Counter(m["round"] for m in matches)
        self.assertEqual(set(per_round.values()), {10})
        self.assertEqual(max(per_round), 18)
        seats = collections.defaultdict(set)
        for p in players:
            seats[p["division"]].add(p["seat"])
        self.assertEqual(seats, {1: set(range(1, 11)), 2: set(range(1, 11))})
        with self.assertRaises(ConfigError):
            ex.plan_league(definition, openings[:100])


class StandingsTest(unittest.TestCase):
    DIVISION = [{"number": 1, "name": "1부", "players": ["a", "b", "c", "d"],
                 "zones": [{"kind": "champion", "top": 1}, {"kind": "relegation", "bottom": 1}]}]

    def test_points_and_tie_breaks(self):
        results = [
            result(1, "a", "b", "1-0"), result(2, "b", "a", "1-0"),   # a-b: 1 : 1
            result(3, "a", "c", "1/2-1/2"), result(4, "c", "d", "0-1"),
            result(5, "b", "c", "1-0"), result(6, "d", "a", "0-1"),
            result(7, "d", "b", "1/2-1/2"),
        ]
        table = ex.league_standings(self.DIVISION, results)
        rows = {r["key"]: r for r in table.divisions[0]["rows"]}
        self.assertEqual(rows["a"]["points"], 2.5)
        self.assertEqual(rows["b"]["points"], 2.5)
        self.assertEqual((rows["a"]["wins"], rows["a"]["draws"], rows["a"]["losses"]), (2, 1, 1))
        # a and b: equal points, equal head-to-head (1 : 1), equal wins (2);
        # Sonneborn-Berger decides: a beat b (2.5) and d (1.5) and drew c (0.5).
        self.assertEqual(rows["a"]["sb"], 2.5 + 1.5 + 0.5 * 0.5)
        order = [r["key"] for r in table.divisions[0]["rows"]]
        self.assertEqual(order[:2], ["a", "b"] if rows["a"]["sb"] > rows["b"]["sb"] else ["b", "a"])
        self.assertEqual(table.divisions[0]["rows"][0]["zone"], "champion")
        self.assertEqual(table.divisions[0]["rows"][-1]["zone"], "relegation")
        self.assertEqual(table.divisions[0]["cross"]["a"]["b"], [1.0, 0.0])
        self.assertEqual(rows["d"]["recent"], ["W", "L", "D"])

    def test_head_to_head_before_wins(self):
        results = [result(1, "a", "b", "0-1"), result(2, "a", "c", "1-0"), result(3, "d", "a", "0-1"),
                   result(4, "b", "c", "1/2-1/2"), result(5, "b", "d", "1/2-1/2")]
        table = ex.league_standings(self.DIVISION, results)
        order = [r["key"] for r in table.divisions[0]["rows"]]
        # a and b have 2 points; b beat a.
        self.assertEqual(order[:2], ["b", "a"])

    def test_full_tie_is_shown_as_a_tie(self):
        table = ex.league_standings(self.DIVISION, [])
        rows = table.divisions[0]["rows"]
        self.assertEqual({r["rank"] for r in rows}, {1})
        self.assertTrue(all(r["tied"] for r in rows))

    def test_ratings_follow_game_numbers(self):
        results = [result(2, "b", "a", "1-0"), result(1, "a", "b", "1-0"), result(3, "a", "c", "1/2-1/2")]
        from cec.source import RatingBook

        book = RatingBook(1500, 20, ["a", "b", "c"], results)
        again = RatingBook(1500, 20, ["a", "b", "c"], list(reversed(results)))
        self.assertEqual(book.current, again.current)
        self.assertEqual(book.before("g1"), (1500.0, 1500.0))
        self.assertAlmostEqual(book.rating("a"), 1500 + 10 - 10.575, delta=0.5)
        self.assertEqual(book.before("g9", "a", "b"), (book.rating("a"), book.rating("b")))
        self.assertLess(abs(book.change("g1")), 20)

    def test_stakes(self):
        division = {"rows": [{"key": k, "points": p} for k, p in (("a", 9.0), ("b", 8.5), ("c", 4.0), ("d", 1.0))],
                    "zones": [{"kind": "champion", "top": 1}]}
        # Early: everybody can still reach the top.
        early = ex.stakes_for(division, {k: 20 for k in "abcd"})
        self.assertIn("champion", early["a"])
        self.assertIn("champion", early["b"])
        # Late: d cannot catch a any more, a and b are close.
        late = ex.stakes_for(division, {k: 2 for k in "abcd"})
        self.assertEqual(late["d"], [])
        self.assertEqual(late["c"], [])
        self.assertIn("champion", late["b"])
        # Decided: a ahead by more than all remaining points.
        decided = ex.stakes_for(division, {"a": 0, "b": 0, "c": 0, "d": 0})
        self.assertEqual(decided["a"], [])


class LeagueFileTest(common.TempDirTestCase):
    def test_make_find_and_jobs(self):
        db = self.path("l.sqlite")
        config = Config.load()
        writer, source, warnings = sp.make_league(db, "quick")
        self.addCleanup(writer.close)
        self.assertEqual(warnings, [])
        self.assertEqual(source.base_budget, 2000)
        self.assertEqual(source.round_count, 10)
        self.assertIsInstance(source.round(11), NoMoreRounds)
        rnd = source.round(3)
        self.assertEqual(len(rnd.matches()), 3)
        for match in rnd.matches():
            g1, g2 = match.games
            self.assertEqual((g1.white, g1.black), (g2.black, g2.white))
            self.assertEqual(g1.job["opening"], g2.job["opening"])
            self.assertTrue(g1.job_id.startswith("s1/r03/d1/b"))
            self.assertLess(g1.number, g2.number)
            self.assertEqual(g1.job["referee_mode"], "every_move")
            self.assertNotIn("record_lines", g1.job)
            self.assertEqual(g1.job["meta"]["round"], 3)
        numbers = [g.number for i in range(1, 11) for g in source.round(i).games()]
        self.assertEqual(numbers, list(range(1, 61)))
        # The profile rows carry the runner's hash, and the budgets computed
        # from the job equal the runner's.
        league_config = source.config
        for slot in rnd.games():
            job = game_mod.normalize_job(slot.job, league_config)
            white = game_mod._Player("w", job["white"], job, league_config)
            self.assertEqual(white.hash, source.profile_hash(slot.white))
            self.assertEqual(source.job_budgets(slot.job)["white"], {"base": white.budget["base"], "inc": white.budget["inc"]})
        # The same league is found again; --new makes another one.
        writer.close()
        writer2, again, _ = sp.make_league(db, "quick")
        self.assertEqual(again.name, source.name)
        self.assertEqual(again.round(3).games()[0].job, rnd.games()[0].job)
        writer2.close()
        writer3, newer, _ = sp.make_league(db, "quick", new=True)
        self.addCleanup(writer3.close)
        self.assertNotEqual(newer.name, source.name)
        self.assertEqual(newer.round(3).games()[0].job["seed"], rnd.games()[0].job["seed"])
        db_rows = sqlite3.connect(db)
        self.addCleanup(db_rows.close)
        self.assertEqual(db_rows.execute("SELECT COUNT(*) FROM ex_leagues").fetchone()[0], 2)
        self.assertEqual(db_rows.execute("SELECT value FROM bc_meta WHERE key='active_source'").fetchone()[0],
                         "exhibition:" + newer.name)
        run = db_rows.execute("SELECT config_json FROM runs").fetchone()[0]
        self.assertNotIn("password", run)
        del config

    def test_another_engine_build_is_refused(self):
        db = self.path("b.sqlite")
        writer, source, _ = sp.make_league(db, "quick")
        writer.close()
        other = dict(sp.BUILD, binary_sha256="f" * 64)
        with self.assertRaises(ConfigError):
            sp.make_league(db, "quick", build=other)

    def test_changed_settings_warn_and_use_the_copy(self):
        db = self.path("c.sqlite")
        writer, source, _ = sp.make_league(db, "quick")
        writer.close()
        changed = Config.load().with_overrides({"adjudication": {"draw_plies": 33}})
        writer2, again, warnings = sp.make_league(db, "quick", config=changed)
        self.addCleanup(writer2.close)
        self.assertTrue(any("[adjudication]" in w for w in warnings))
        self.assertEqual(again.config.adjudication["draw_plies"], Config.load().adjudication["draw_plies"])
        # The league's own B (quick: 2,000) is not reported as a change.
        self.assertFalse(any("[budget]" in w for w in warnings))

    def test_players_and_declared_history(self):
        writer, source, _ = sp.make_league(self.path("p.sqlite"), "full")
        self.addCleanup(writer.close)
        players = {p.key: p for p in source.players()}
        self.assertEqual(len(players), 20)
        self.assertEqual(players["knowledge-awakened2"].state, "declining")
        self.assertEqual(players["knowledge-awakened2"].awakened_since, -2)
        self.assertTrue(players["knowledge-awakened2"].awakened)
        self.assertEqual(players["alphabeta-all15"].state, "normal")
        self.assertFalse(players["alphabeta-all15"].awakened)
        self.assertTrue(players["alphabeta-all15"].history_declared)
        self.assertEqual(players["mcts-standard"].division, 2)
        info = source.describe()
        self.assertEqual(info.competitions[0].rounds, 18)
        zones = {d.number: [(z.kind, z.ranks) for z in d.zones] for d in info.competitions[0].divisions}
        self.assertEqual(zones[1], [("champion", (1,)), ("relegation", (9, 10))])
        self.assertEqual(zones[2], [("promotion", (1, 2))])
        self.assertEqual(json.loads(json.dumps(source.definition))["variant"], "full")


if __name__ == "__main__":
    unittest.main()
