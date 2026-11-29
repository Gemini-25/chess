"""Unit tests: budgets, the calc scale, seeds and the portable RNG."""

import unittest

import common  # noqa: F401 - puts league/ on sys.path
from cec import budget, profiles
from cec.config import Config, ConfigError, to_permille
from cec.seeds import DetRng, derive_seed


class CalcScaleTest(unittest.TestCase):
    def setUp(self):
        self.config = Config.load()

    def test_anchor_points(self):
        self.assertEqual(self.config.calc_permille(1), 700)
        self.assertEqual(self.config.calc_permille(10), 1000)
        self.assertEqual(self.config.calc_permille(20), 1400)

    def test_table_is_pinned(self):
        # Geometric interpolation, rounded to permille. Pinned so that a
        # platform with a different libm cannot silently change budgets.
        expected = [
            700, 728, 758, 788, 820, 853, 888, 924, 961, 1000,
            1034, 1070, 1106, 1144, 1183, 1224, 1266, 1309, 1354, 1400,
        ]
        self.assertEqual([self.config.calc_permille(level) for level in range(1, 21)], expected)

    def test_monotonic_and_clamped(self):
        table = [self.config.calc_permille(level) for level in range(1, 21)]
        self.assertEqual(table, sorted(table))
        self.assertEqual(self.config.calc_permille(0), 700)
        self.assertEqual(self.config.calc_permille(99), 1400)

    def test_to_permille(self):
        self.assertEqual(to_permille(1.4), 1400)
        self.assertEqual(to_permille(0.75), 750)
        self.assertEqual(to_permille(16), 16000)
        with self.assertRaises(ConfigError):
            to_permille(0)
        with self.assertRaises(ConfigError):
            to_permille("1.0")


class PlayerBudgetTest(unittest.TestCase):
    def setUp(self):
        self.config = Config.load(overrides={"budget": {"base_budget": 20000}})

    def budget_of(self, profile, **kwargs):
        return budget.player_budget(profile, self.config, **kwargs)

    def test_standard_player(self):
        b = self.budget_of(profiles.make_profile("s", "alphabeta", 10))
        self.assertEqual(b["base"], 600000)  # 30 x B
        self.assertEqual(b["inc"], 10000)  # 0.5 x B
        self.assertEqual(b["average"], 20000)  # B per move over 60 own moves

    def test_calc_multiplier(self):
        low = self.budget_of(profiles.make_profile("l", "alphabeta", 10, abilities={"calc": 1}))
        high = self.budget_of(profiles.make_profile("h", "alphabeta", 10, abilities={"calc": 20}))
        self.assertEqual((low["base"], low["inc"]), (420000, 7000))
        self.assertEqual((high["base"], high["inc"]), (840000, 14000))

    def test_only_calc_matters(self):
        # The other abilities do not touch the budget.
        a = self.budget_of(profiles.make_profile("a", "alphabeta", 10))
        b = self.budget_of(profiles.make_profile("b", "alphabeta", 20, abilities={"calc": 10}))
        self.assertEqual((a["base"], a["inc"]), (b["base"], b["inc"]))

    def test_awakened_counts_as_calc_20(self):
        stage1 = profiles.make_profile("g", "alphabeta", 5, talent=profiles.talent_block(1))
        b = self.budget_of(stage1)
        self.assertEqual(b["calc_level"], 20)
        self.assertEqual((b["base"], b["inc"]), (840000, 14000))

    def test_talent_multiplier(self):
        stage2 = profiles.make_profile("m", "alphabeta", 10, talent=profiles.talent_block(2))
        stage3 = profiles.make_profile("l", "alphabeta", 10, talent=profiles.talent_block(3))
        b2 = self.budget_of(stage2)
        b3 = self.budget_of(stage3)
        # Configured multipliers: stage 2 x1 (the family pack carries the
        # gain), stage 3 x2.
        self.assertEqual((b2["base"], b2["inc"]), (840000, 14000))
        self.assertEqual((b3["base"], b3["inc"]), (840000 * 2, 14000 * 2))
        self.assertEqual(b3["average"], 20000 * 2 * 14 // 10)

    def test_budget_binge_increment(self):
        binge = profiles.make_profile(
            "b", "alphabeta", 10, talent=profiles.talent_block(3, flaw="budget_binge")
        )
        b = self.budget_of(binge)
        self.assertEqual(b["base"], 840000 * 2)
        # The increment is not multiplied by the talent multiplier.
        self.assertEqual(b["inc"], 14000)
        self.assertTrue(b["budget_binge"])
        # A flaw without an awakening has no effect.
        latent = profiles.make_profile(
            "x", "alphabeta", 10, talent=profiles.talent_block(0, flaw="budget_binge")
        )
        self.assertEqual(self.budget_of(latent)["inc"], 10000)

    def test_talent_override_and_extra(self):
        stage2 = profiles.make_profile("m", "alphabeta", 10, talent=profiles.talent_block(2))
        b = self.budget_of(stage2, talent_permille=2500, extra_permille=2000)
        self.assertEqual(b["base"], 30 * 20000 * 14 // 10 * 5)
        self.assertEqual(b["inc"], 14000 * 5)

    def test_tournament_and_armageddon(self):
        std = profiles.make_profile("s", "alphabeta", 10)
        final = self.budget_of(std, tournament="cup_final")
        allstar = self.budget_of(std, tournament="allstar")
        black = self.budget_of(std, armageddon_permille=750)
        self.assertEqual((final["base"], final["inc"]), (1200000, 20000))
        self.assertEqual((allstar["base"], allstar["inc"]), (300000, 5000))
        self.assertEqual((black["base"], black["inc"]), (450000, 7500))
        with self.assertRaises(ConfigError):
            self.budget_of(std, tournament="no-such-cup")

    def test_exchange_rate_excluded_from_average(self):
        config = self.config.with_overrides({"budget": {"exchange_rate": {"mcts": 2.5}}})
        mcts = profiles.make_profile("m", "mcts", 10)
        b = budget.player_budget(mcts, config)
        self.assertEqual(b["base"], 1500000)
        self.assertEqual(b["inc"], 25000)
        self.assertEqual(b["average"], 20000)

    def test_small_budgets_stay_positive(self):
        config = Config.load(overrides={"budget": {"base_budget": 1}})
        b = budget.player_budget(profiles.make_profile("s", "alphabeta", 1), config)
        self.assertGreaterEqual(b["base"], 1)
        self.assertGreaterEqual(b["inc"], 0)


class RefereeBudgetTest(unittest.TestCase):
    def setUp(self):
        self.config = Config.load(overrides={"budget": {"base_budget": 20000}})

    def test_floor_is_8b(self):
        self.assertEqual(budget.referee_budget(self.config, 20000, [20000, 20000]), 160000)
        self.assertEqual(budget.referee_budget(self.config, 20000, []), 160000)

    def test_four_times_the_largest_average(self):
        # Perfect player: 1.4 B per move, 4 x 1.4 B < 8 B.
        self.assertEqual(budget.referee_budget(self.config, 20000, [28000, 20000]), 160000)
        # Stage 2 at 4x: 4 x 4 x 1.4 B = 22.4 B.
        self.assertEqual(budget.referee_budget(self.config, 20000, [112000, 20000]), 448000)

    def test_recheck_is_8_times(self):
        self.assertEqual(budget.recheck_budget(self.config, 160000), 1280000)


class AllowanceTest(unittest.TestCase):
    def test_divisor(self):
        # k = 30 + 7.5 x habit: -2 => 15, 0 => 30, +2 => 45.
        self.assertEqual(budget.allowance_divisor_x40(-200), 15 * 40)
        self.assertEqual(budget.allowance_divisor_x40(0), 30 * 40)
        self.assertEqual(budget.allowance_divisor_x40(200), 45 * 40)
        self.assertEqual(budget.allowance_divisor_x40(-999), 15 * 40)

    def test_allowance(self):
        self.assertEqual(budget.move_allowance(600000, 10000, 0), 30000)
        self.assertEqual(budget.move_allowance(600000, 10000, -200), 50000)
        self.assertEqual(budget.move_allowance(600000, 10000, 200), 23333)
        # Never more than what is left.
        self.assertEqual(budget.move_allowance(5000, 10000, 0), 5000)
        self.assertEqual(budget.move_allowance(0, 10000, 0), 0)


class SeedTest(unittest.TestCase):
    def test_derive_seed_is_pinned(self):
        # SHA-256 based: the same everywhere, forever.
        self.assertEqual(derive_seed(2026, "game", 0), 6200604946982348021)
        self.assertEqual(derive_seed(2026, "game", 1), 2387410357623500278)
        self.assertEqual(derive_seed("league", "openings", 3, 7), 4855450825442262499)

    def test_derive_seed_range_and_spread(self):
        seeds = {derive_seed(1, "x", i) for i in range(2000)}
        self.assertEqual(len(seeds), 2000)
        self.assertTrue(all(0 <= s < (1 << 63) for s in seeds))
        self.assertNotEqual(derive_seed(1, "a", 2), derive_seed(1, "b", 2))
        self.assertNotEqual(derive_seed(1, "a", 2), derive_seed(2, "a", 2))
        # ("a", 12) and ("a1", 2) must not collide.
        self.assertNotEqual(derive_seed(1, "a", 12), derive_seed(1, "a1", 2))

    def test_rng_is_pinned(self):
        rng = DetRng(42)
        self.assertEqual(
            [rng.next_u64() for _ in range(3)],
            [13679457532755275413, 2949826092126892291, 5139283748462763858],
        )

    def test_rng_helpers(self):
        rng = DetRng(7)
        values = [rng.below(10) for _ in range(5000)]
        self.assertEqual(set(values), set(range(10)))
        for digit in range(10):
            self.assertTrue(400 < values.count(digit) < 600)
        self.assertTrue(all(3 <= DetRng(i).randint(3, 5) <= 5 for i in range(50)))
        items = list(range(20))
        shuffled = DetRng(1).shuffle(list(items))
        self.assertEqual(sorted(shuffled), items)
        self.assertNotEqual(shuffled, items)
        self.assertEqual(shuffled, DetRng(1).shuffle(list(items)))
        self.assertEqual(len(set(DetRng(3).sample(items, 8))), 8)
        with self.assertRaises(ValueError):
            rng.below(0)


class ProfileTest(unittest.TestCase):
    def test_hash_is_canonical(self):
        a = {"name": "x", "family": "alphabeta", "abilities": {"calc": 3, "vision": 4}}
        b = {"abilities": {"vision": 4, "calc": 3}, "family": "alphabeta", "name": "x"}
        self.assertEqual(profiles.profile_hash(a), profiles.profile_hash(b))
        b["abilities"]["calc"] = 4
        self.assertNotEqual(profiles.profile_hash(a), profiles.profile_hash(b))

    def test_defaults_and_clamping(self):
        self.assertEqual(profiles.ability({}, "calc"), 10)
        self.assertEqual(profiles.ability({"abilities": {"calc": 99}}, "calc"), 20)
        self.assertEqual(profiles.ability({"abilities": {"calc": "x"}}, "calc"), 10)
        self.assertEqual(profiles.personality({}, "budget_habit"), 0)
        self.assertEqual(profiles.personality({"personality": {"budget_habit": -900}}, "budget_habit"), -200)
        self.assertEqual(profiles.talent_stage({}), 0)
        self.assertEqual(profiles.talent_flaw({"talent": {"flaw": "weird"}}), "none")

    def test_effective_values(self):
        binge = profiles.make_profile("b", talent=profiles.talent_block(2, flaw="budget_binge"))
        self.assertEqual(profiles.effective_calc(binge), 20)
        self.assertEqual(profiles.effective_budget_habit(binge), -200)
        plain = profiles.make_profile("p", personality_values={"budget_habit": 150})
        self.assertEqual(profiles.effective_budget_habit(plain), 150)

    def test_test_players(self):
        players = profiles.test_profiles()
        self.assertEqual(
            sorted(players),
            sorted(["standard", "all5", "all15", "perfect", "attacker", "materialist", "awakened2", "awakened3", "referee"]),
        )
        self.assertTrue(all(v == 10 for v in players["standard"]["abilities"].values()))
        self.assertTrue(all(v == 20 for v in players["perfect"]["abilities"].values()))
        self.assertEqual(players["attacker"]["personality"]["aggression"], 200)
        self.assertEqual(players["materialist"]["personality"]["materialism"], 200)
        self.assertEqual(players["awakened2"]["talent"]["stage"], 2)
        self.assertEqual(players["awakened2"]["talent"]["pack_level"], 2)
        self.assertEqual(players["awakened3"]["talent"]["flaw"], "glass_mental")
        self.assertEqual(players["awakened3"]["talent"]["pack_level"], 3)
        self.assertTrue(players["referee"]["referee"])
        self.assertNotIn("talent", players["standard"])

    def test_referee_profile_follows_the_pack(self):
        base = profiles.test_profiles()["referee"]
        players = profiles.test_profiles()
        plain = profiles.referee_profile_for(base, [players["standard"], players["perfect"]])
        self.assertNotIn("talent", plain)
        packed = profiles.referee_profile_for(base, [players["standard"], players["awakened3"]])
        self.assertEqual(packed["talent"]["pack_level"], 3)
        # A stage-1 player does not switch the pack on.
        stage1 = profiles.make_profile("g", talent=profiles.talent_block(1, pack=3))
        self.assertNotIn("talent", profiles.referee_profile_for(base, [stage1]))

    def test_random_profiles_are_in_range_and_reproducible(self):
        for seed in range(200):
            p = profiles.random_profile(DetRng(seed), f"r{seed}")
            self.assertTrue(all(1 <= v <= 20 for v in p["abilities"].values()))
            self.assertTrue(all(-200 <= v <= 200 for v in p["personality"].values()))
            if "talent" in p:
                self.assertIn(p["talent"]["stage"], (1, 2, 3))
                self.assertIn(p["talent"]["flaw"], profiles.FLAWS)
                self.assertTrue(20 <= p["talent"]["style_window_cp"] <= 50)
            self.assertEqual(p, profiles.random_profile(DetRng(seed), f"r{seed}"))
        stages = {profiles.talent_stage(profiles.random_profile(DetRng(s), "r")) for s in range(200)}
        self.assertEqual(stages, {0, 1, 2, 3})


if __name__ == "__main__":
    unittest.main()
