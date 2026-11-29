"""Unit tests: the rung ladder of tools/m2_talent.py (no engine needed)."""

import os
import sys
import unittest
from unittest import mock

import common  # noqa: F401
from cec import profiles
from cec.config import Config

TOOLS = os.path.join(os.path.dirname(common.LEAGUE), "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import m2_talent as talent  # noqa: E402

PERFECT = profiles.make_profile("perfect", "alphabeta", 20)


class FakeTarget:
    def __init__(self, label):
        self.label = label


class RungTest(unittest.TestCase):
    def test_budget_ladder_is_the_original_one(self):
        self.assertEqual(talent.build_rungs(2.0, 8), [1000, 2000, 4000, 8000])
        self.assertEqual(talent.budget_rungs(2.0, 8), [(0, 1000), (0, 2000), (0, 4000), (0, 8000)])
        self.assertEqual(talent.ladder_rungs("budget", 2.0, 32)[-1], (0, 32000))
        self.assertEqual(talent.budget_rungs(1.0, 8), [(0, 1000)])

    def test_pack_ladder(self):
        self.assertEqual(
            talent.pack_rungs(2.0, 8),
            [(0, 1000), (1, 1000), (2, 1000), (3, 1000), (3, 2000), (3, 4000), (3, 8000)],
        )
        self.assertEqual(talent.pack_rungs(2.0, 1), [(0, 1000), (1, 1000), (2, 1000), (3, 1000)])
        self.assertEqual(talent.pack_rungs(1.0, 8), [(0, 1000), (1, 1000), (2, 1000), (3, 1000)])
        self.assertEqual(talent.ladder_rungs("pack", 2.0, 2), talent.pack_rungs(2.0, 2))
        with self.assertRaises(talent.ConfigError):
            talent.ladder_rungs("other", 2.0, 2)

    def test_default_tops_bracket_the_targets(self):
        tops = talent.DEFAULT_RUNG_MAX["pack"]
        self.assertEqual(talent.pack_rungs(2.0, tops[1])[-1], (3, 1000))
        self.assertEqual(talent.pack_rungs(2.0, tops[2])[-1], (3, 2000))
        self.assertEqual(talent.pack_rungs(2.0, tops[3])[-1], (3, 8000))
        self.assertEqual(talent.DEFAULT_RUNG_MAX["budget"], {1: 2.0, 2: 8.0, 3: 32.0})

    def test_limit_rungs_end_at_pack3_x32(self):
        rungs = talent.limit_rungs(2.0)
        self.assertEqual(rungs[:4], [(0, 1000), (1, 1000), (2, 1000), (3, 1000)])
        self.assertEqual(rungs[-1], (3, 32000))
        self.assertEqual(len(rungs), 9)
        self.assertEqual(rungs[: len(talent.pack_rungs(2.0, 8))], talent.pack_rungs(2.0, 8))
        odd = talent.limit_rungs(3.0)
        self.assertEqual(odd[-2:], [(3, 27000), (3, 32000)])
        self.assertEqual(talent.limit_rungs(1.0)[-2:], [(3, 1000), (3, 32000)])

    def test_labels(self):
        self.assertEqual(talent.rung_label((0, 1000)), "perfect-x1")
        self.assertEqual(talent.rung_label((0, 1000)), talent.ANCHOR)
        self.assertEqual(talent.rung_label((0, 2000)), "perfect-x2")
        self.assertEqual(talent.rung_label((0, 1500)), "perfect-x1.5")
        self.assertEqual(talent.rung_label((1, 1000)), "perfect-p1-x1")
        self.assertEqual(talent.rung_label((3, 4000)), "perfect-p3-x4")

    def test_match_names_of_budget_rungs_are_unchanged(self):
        target = FakeTarget("s2-none-m1000")
        self.assertEqual(talent.target_match(target, (0, 4000)), "talent/s2-none-m1000/x4000")
        self.assertEqual(talent.chain_match((0, 1000), (0, 2000)), "talent/chain/x1000-x2000")
        self.assertEqual(talent.target_match(target, (3, 2000)), "talent/s2-none-m1000/p3x2000")
        self.assertEqual(talent.chain_match((2, 1000), (3, 1000)), "talent/chain/p2x1000-p3x1000")

    def test_names_are_unique(self):
        rungs = sorted(set(talent.limit_rungs(2.0) + talent.budget_rungs(2.0, 32) + talent.pack_rungs(1.5, 32)))
        self.assertEqual(len({talent.rung_label(r) for r in rungs}), len(rungs))
        self.assertEqual(len({talent.rung_key(r) for r in rungs}), len(rungs))
        chains = [talent.chain_match(a, b) for a in rungs for b in rungs if a != b]
        self.assertEqual(len(set(chains)), len(chains))

    def test_rung_profiles(self):
        self.assertIs(talent.rung_profile(PERFECT, (0, 4000)), PERFECT)
        hashes = set()
        for pack in range(4):
            profile = talent.rung_profile(PERFECT, (pack, 1000))
            self.assertEqual(profiles.pack_level(profile), pack)
            self.assertEqual(profiles.talent_stage(profile), 0)
            self.assertEqual(profiles.talent_flaw(profile), "none")
            self.assertEqual(profile["abilities"], PERFECT["abilities"])
            self.assertEqual(profile, talent.rung_profile(PERFECT, (pack, 1000)))
            profiles.validate_profile(profile)
            hashes.add(profiles.profile_hash(profile))
            if pack:
                self.assertEqual(profile["name"], f"perfect-p{pack}-x1")
                self.assertEqual(profile["talent"]["style_window_cp"], profiles.STYLE_WINDOWS[0])
        self.assertEqual(len(hashes), 4)
        self.assertNotIn("talent", PERFECT)

    def test_referee_gets_the_pack_of_stage0_rungs(self):
        base = {"name": "referee", "family": "alphabeta", "referee": True}
        p2 = talent.rung_profile(PERFECT, (2, 1000))
        p3 = talent.rung_profile(PERFECT, (3, 1000))
        referee = talent.rung_referee(base, [p3, p2])
        self.assertEqual(profiles.pack_level(referee), 3)
        self.assertTrue(referee["referee"])
        self.assertNotIn("talent", base)
        self.assertIsNone(talent.rung_referee(base, [PERFECT, PERFECT]))
        stage2 = profiles.make_profile("t", talent=profiles.talent_block(2, flaw="none"))
        self.assertEqual(profiles.pack_level(talent.rung_referee(base, [stage2, p3])), 3)
        self.assertIsNone(talent.rung_referee(base, [stage2, p2]))
        stage1 = profiles.make_profile("t", talent=profiles.talent_block(1, flaw="none"))
        self.assertEqual(profiles.pack_level(talent.rung_referee(base, [stage1, p2])), 2)

    def test_ladder_text(self):
        text = talent.ladder_text("pack", talent.pack_rungs(2.0, 8))
        self.assertIn("가문 팩 1~3단계", text)
        self.assertIn("팩 3에 예산 2·4·8배", text)
        self.assertIn("`perfect-p3-x8`", text)
        self.assertNotIn("예산 2", talent.ladder_text("pack", talent.pack_rungs(2.0, 1)))
        self.assertIn("예산 1·2·4배", talent.ladder_text("budget", talent.budget_rungs(2.0, 4)))

    def test_wide_step_hint(self):
        self.assertEqual(talent.wide_step_hint([]), "")
        pack = talent.wide_step_hint([((1, 1000), (2, 1000), 240.0)])
        self.assertIn("옵션으로 줄일 수 없습니다", pack)
        self.assertIn("`pack_rungs`", pack)
        self.assertIn("--ladder budget", pack)
        self.assertNotIn("예산 2배", pack)
        # The limit chain ignores --ladder, so it must not suggest it.
        limit = talent.wide_step_hint([((1, 1000), (2, 1000), 240.0)], "limit")
        self.assertIn("옵션으로 줄일 수 없습니다", limit)
        self.assertNotIn("--ladder", limit)
        budget = talent.wide_step_hint([((3, 2000), (3, 4000), 230.0)], "limit")
        self.assertIn("`--rung-step`을 줄여 다시 재야 합니다", budget)
        self.assertNotIn("--ladder budget", budget)

    def test_referee_text(self):
        self.assertNotIn("사다리 칸끼리", talent.referee_text(talent.budget_rungs(2.0, 8)))
        text = talent.referee_text(talent.pack_rungs(2.0, 8))
        self.assertIn("리그 규칙", text)
        self.assertIn("두 선수 중 높은 팩 단계", text)
        self.assertIn("팩 3 심판", text)
        self.assertNotIn("팩 2 심판", text)


class ProbeTest(unittest.TestCase):
    rungs = talent.pack_rungs(2.0, 8)

    def test_probing_goes_up_and_stops_below_the_line(self):
        r = self.rungs
        self.assertEqual(talent.next_probe_rung(r, {}), r[0])
        self.assertEqual(talent.next_probe_rung(r, {r[0]: 0.9}), r[1])
        self.assertEqual(talent.next_probe_rung(r, {r[0]: 0.9, r[1]: 0.26}), r[2])
        self.assertIsNone(talent.next_probe_rung(r, {r[0]: 0.9, r[1]: 0.25}))
        self.assertIsNone(talent.next_probe_rung(r, {r[0]: 0.1}))
        everything = {rung: 0.9 for rung in r}
        self.assertIsNone(talent.next_probe_rung(r, everything))

    def test_missing_scores_do_not_stop(self):
        r = self.rungs
        self.assertEqual(talent.next_probe_rung(r, {r[0]: None}), r[1])

    def test_negative_stop_probes_everything(self):
        r = self.rungs
        self.assertEqual(talent.next_probe_rung(r, {r[0]: 0.0}, stop=-1), r[1])

    def test_skipped(self):
        r = self.rungs
        self.assertEqual(talent.skipped_rungs(r, {r[0]: 0.9, r[1]: 0.1}), r[2:])
        self.assertEqual(talent.skipped_rungs(r, {rung: 0.6 for rung in r}), [])

    def test_choose_with_skipped_rungs(self):
        r = self.rungs
        # Closest is r[2] (45%), below 50%: the neighbour below.
        self.assertEqual(talent.choose_rungs(r, {r[0]: 0.9, r[1]: 0.7, r[2]: 0.45, r[3]: 0.2}), [r[1], r[2]])
        # Closest is r[1] (55%), above 50%: the neighbour above was probed.
        self.assertEqual(talent.choose_rungs(r, {r[0]: 0.9, r[1]: 0.55, r[2]: 0.2}), [r[1], r[2]])
        # Ties go to the lower rung.
        self.assertEqual(talent.choose_rungs(r, {r[0]: 0.6, r[1]: 0.4}), [r[0], r[1]])

    def test_choose_takes_an_unprobed_neighbour_anyway(self):
        r = self.rungs
        self.assertEqual(talent.choose_rungs(r, {r[0]: 0.9, r[1]: 0.6, r[2]: None}), [r[1], r[2]])

    def test_choose_at_the_ends(self):
        r = self.rungs
        everything = {rung: 0.95 - 0.02 * i for i, rung in enumerate(r)}
        self.assertEqual(talent.choose_rungs(r, everything), [r[-2], r[-1]])
        self.assertEqual(talent.choose_rungs(r, {r[0]: 0.1}), [r[0], r[1]])
        self.assertEqual(talent.choose_rungs(r, {}), r[:2])
        self.assertTrue(talent.above_top(r, everything))
        self.assertFalse(talent.above_top(r, {r[0]: 0.9}))

    def test_with_the_stop_rule_the_neighbour_was_probed(self):
        # Whatever the scores, the neighbour on the side the closest score
        # points to was probed (at the bottom of the ladder the only
        # neighbour is taken, probed or not).
        r = self.rungs
        patterns = [
            [0.9, 0.8, 0.7, 0.6, 0.55, 0.3, 0.1],
            [0.5, 0.2],
            [0.95, 0.8, 0.6, 0.4, 0.35, 0.3, 0.26],
            [0.2],
            [0.9, 0.85, 0.24],
        ]
        for values in patterns:
            scores = {}
            values = list(values)
            while True:
                rung = talent.next_probe_rung(r, scores)
                if rung is None:
                    break
                scores[rung] = values.pop(0)
            chosen = talent.choose_rungs(r, scores)
            best = min(scores, key=lambda x: (abs(scores[x] - 0.5), r.index(x)))
            side = r.index(best) + (1 if scores[best] > 0.5 else -1)
            if 0 <= side < len(r):
                self.assertIn(r[side], chosen)
                self.assertIn(r[side], scores, (values, scores))
            self.assertIn(best, chosen)


OPENINGS_240 = [None] * 240
OPENINGS_800 = [None] * 800


class LimitTest(unittest.TestCase):
    rungs = talent.limit_rungs(2.0)

    def run_fake(self, gaps, games=400, max_games=1600, openings=OPENINGS_800):
        """`gaps` maps index or (index, games) to (gap, se)."""
        calls = []

        def measure_at(index, count):
            calls.append((index, count))
            return gaps.get((index, count), gaps.get(index, (None, None)))

        history = talent.limit_search(self.rungs, 3, games, measure_at, openings, max_games)
        return calls, history

    def test_stops_when_the_lower_bound_reaches_600(self):
        calls, history = self.run_fake({3: (400, 20), 4: (520, 25), 5: (580, 30), 6: (760, 35), 7: (900, 40)})
        self.assertEqual([c[0] for c in calls], [3, 4, 5, 6])
        self.assertEqual({c[1] for c in calls}, {400})
        self.assertEqual(history[-1]["rung"], (3, 8000))
        self.assertEqual((history[-1]["action"], history[-1]["value"]), ("stop", "shown"))
        self.assertGreaterEqual(history[-1]["low"], 600)
        self.assertLess(history[-2]["low"], 600)
        self.assertEqual(history[-2]["action"], "step")

    def test_stops_at_x32_when_the_interval_is_below(self):
        calls, history = self.run_fake({i: (300 + 20 * i, 30) for i in range(9)})
        self.assertEqual([c[0] for c in calls], [3, 4, 5, 6, 7, 8])
        self.assertEqual(history[-1]["rung"], (3, 32000))
        self.assertEqual(history[-1]["value"], "judged")

    def test_doubles_at_x32_while_the_interval_straddles(self):
        gaps = {i: (300, 30) for i in range(8)}
        gaps[(8, 400)] = (650, 40)
        gaps[(8, 800)] = (640, 30)
        gaps[(8, 1600)] = (630, 20)
        calls, history = self.run_fake(gaps)
        self.assertEqual(calls[-3:], [(8, 400), (8, 800), (8, 1600)])
        self.assertEqual([h["action"] for h in history[-3:]], ["extend", "extend", "stop"])
        self.assertEqual(history[-1]["value"], "judged")
        self.assertEqual(history[-1]["games"], 1600)

    def test_doubling_stops_at_the_opening_ceiling(self):
        gaps = {i: (300, 30) for i in range(8)}
        gaps[8] = (650, 40)
        calls, history = self.run_fake(gaps, openings=[None] * 300)
        self.assertEqual(calls[-2:], [(8, 400), (8, 600)])
        self.assertEqual(history[-1]["games"], 600)

    def test_doubles_below_x32_when_the_estimate_reaches_600(self):
        gaps = {3: (400, 20), 4: (520, 25), (5, 400): (650, 40), (5, 800): (660, 28)}
        calls, history = self.run_fake(gaps)
        self.assertEqual(calls, [(3, 400), (4, 400), (5, 400), (5, 800)])
        self.assertEqual(history[-1]["value"], "shown")
        # Below 600 the chain moves up instead of doubling.
        calls, _ = self.run_fake({3: (550, 40), 4: (700, 20)})
        self.assertEqual(calls, [(3, 400), (4, 400)])

    def test_a_rung_at_the_ceiling_moves_up(self):
        calls, _ = self.run_fake({3: (400, 20), 4: (500, 20), 5: (650, 40), 6: (800, 20)}, games=1600)
        self.assertEqual(calls[-2:], [(5, 1600), (6, 1600)])

    def test_a_broken_chain_stops(self):
        calls, history = self.run_fake({3: (700, None)})
        self.assertEqual(calls, [(3, 400)])
        self.assertEqual(history[-1]["value"], "failed")
        calls, history = self.run_fake({3: (400, 20), 4: (None, None)})
        self.assertEqual(calls, [(3, 400), (4, 400)])
        self.assertEqual(history[-1]["value"], "failed")

    def test_limit_step(self):
        o = OPENINGS_240
        self.assertEqual(talent.limit_step(4, 9, 700, 40, 400, o, 1600), ("stop", "shown"))
        self.assertEqual(talent.limit_step(4, 9, 500, 40, 400, o, 1600), ("step", 5))
        self.assertEqual(talent.limit_step(4, 9, 620, 40, 400, o, 1600), ("extend", 480))
        self.assertEqual(talent.limit_step(8, 9, 620, 40, 400, o, 1600), ("extend", 480))
        self.assertEqual(talent.limit_step(8, 9, 620, 40, 480, o, 1600), ("stop", "judged"))
        self.assertEqual(talent.limit_step(8, 9, 400, 40, 400, o, 1600), ("stop", "judged"))
        self.assertEqual(talent.limit_step(4, 9, None, None, 400, o, 1600), ("stop", "failed"))
        self.assertEqual(talent.limit_step(4, 9, 900, None, 400, o, 1600), ("stop", "failed"))

    @staticmethod
    def entry(rung, gap, se, games=1600):
        return {"rung": rung, "gap": gap, "se": se, "games": games}

    def conclude(self, rung, gap, se, games=1600, openings=None):
        openings = openings if openings is not None else [None] * 800
        return talent.limit_conclusion(self.entry(rung, gap, se, games), openings, 1600)

    def test_conclusion_below_x32_is_stated_as_an_assumption(self):
        text, shown = self.conclude((3, 8000), 760, 35, 400)
        self.assertTrue(shown)
        self.assertIn("가정하면", text)
        self.assertIn("직접 재지 않았습니다", text)
        self.assertIn("+691", text)
        self.assertIn("600 이상을 확인했습니다", text)

    def test_conclusion_at_x32(self):
        x32 = (3, 32000)
        text, shown = self.conclude(x32, 800, 40)
        self.assertTrue(shown)
        self.assertIn("직접", text)
        # Wholly below 600: fix the pack.
        text, shown = self.conclude(x32, 400, 40)
        self.assertFalse(shown)
        self.assertIn("구간 전체가 600 아래", text)
        self.assertIn("가문 팩을 고쳐야", text)
        # Straddling at the 1,600-game ceiling: judged on the value.
        text, shown = self.conclude(x32, 650, 40)
        self.assertTrue(shown)
        self.assertIn("상한 1,600판", text)
        self.assertIn("그 값으로 판정하면 600 이상입니다", text)
        self.assertNotIn("고쳐야", text)
        text, shown = self.conclude(x32, 580, 40)
        self.assertFalse(shown)
        self.assertIn("그 값으로 판정하면 600에 못 미칩니다", text)
        # Straddling at the opening ceiling below 1,600: undecided.
        text, shown = self.conclude(x32, 650, 40, 480, [None] * 240)
        self.assertFalse(shown)
        self.assertIn("판정 보류", text)
        self.assertIn("오프닝이 240개뿐", text)
        self.assertNotIn("고쳐야", text)

    def test_conclusion_of_a_failed_chain(self):
        for gap, se in ((700, None), (None, None)):
            text, shown = self.conclude((3, 32000), gap, se)
            self.assertFalse(shown)
            self.assertIn("측정 실패", text)
            self.assertIn("근거는 아닙니다", text)
            self.assertNotIn("없음로", text)


class CompletionTest(unittest.TestCase):
    def test_gaps(self):
        flaws = list(profiles.REAL_FLAWS)
        self.assertEqual(talent.completion_gaps(400, 30000, 30000, flaws, []), [])
        gaps = talent.completion_gaps(8, 1000, 30000, ["none"], [((1, 1000), (2, 1000), 230.0)])
        self.assertEqual(len(gaps), 4)
        self.assertIn("200 Elo 초과", gaps[0])
        self.assertIn("400판 미만(8판)", gaps[1])
        self.assertIn("리그 예산이 아님", gaps[2])
        self.assertIn("약점 세 가지", gaps[3])
        self.assertEqual(talent.completion_gaps(1600, 30000, 30000, list(reversed(flaws)), []), [])


class FakeConfig:
    def talent_permille(self, family, stage):
        return {1: 1000, 2: 1000, 3: 2000}[stage]

    def style_window_cp(self, stage):
        return profiles.STYLE_WINDOWS[stage]

    def pack_level(self, family, stage):
        return profiles.default_pack_level(stage)


class FakeContext:
    config = FakeConfig()

    def family_name(self):
        return "alphabeta"


class TargetTest(unittest.TestCase):
    def test_the_configured_multiplier_gives_the_ladder_job(self):
        ctx = FakeContext()
        ladder = talent.Target(ctx, 3, "endgame")
        calibration = talent.Target(ctx, 3, "endgame", mult_permille=2000)
        self.assertEqual(ladder.label, calibration.label)
        self.assertEqual(ladder.player, calibration.player)
        self.assertNotIn("talent_mult_permille", calibration.player)
        other = talent.Target(ctx, 3, "endgame", mult_permille=4000)
        self.assertEqual(other.label, "s3-endgame-m4000")
        self.assertEqual(other.player["talent_mult_permille"], 4000)


class FakeStore:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_run(self, name):
        return {"id": 1}


class LadderContext(FakeContext):
    """A context whose games are drawn from a fixed strength table."""

    openings = [None] * 20
    run_seed = 1
    base_budget = 1000

    def __init__(self, strength):
        self.strength = strength
        self.calls = []

    def profile(self, name):
        return PERFECT

    def run_name(self, base):
        return base

    def run(self, jobs, run):
        self.calls.append(jobs)

    def store(self):
        return FakeStore()


def fake_pair_jobs(match, a, b, games, openings, run_seed, **fields):
    return [{"match": match, "games": games}]


def fake_stats(ctx, rungs):
    elo_of = {talent.rung_key(r): 100.0 * i for i, r in enumerate(rungs)}

    def stats_of(store, run_id, match, games):
        parts = match.split("/")
        if parts[1] == "chain":
            low, high = parts[2].split("-")
            diff = elo_of[high] - elo_of[low]
        else:
            diff = ctx.strength[parts[1]] - elo_of[parts[2]]
        score = 1.0 / (1.0 + 10 ** (-diff / 400.0))
        wins = int(round(score * games))
        return {"games": games, "wins": wins, "draws": 0, "losses": games - wins, "score": wins / games}, []

    return stats_of


class MeasureTargetsTest(unittest.TestCase):
    rungs = talent.pack_rungs(2.0, 8)

    def run_ladder(self, strength):
        ctx = LadderContext(strength)
        targets = [talent.Target(ctx, 2, flaw) for flaw in strength]
        ctx.strength = {t.label: strength[t.flaw] for t in targets}
        with mock.patch.object(talent.measure, "pair_jobs", fake_pair_jobs), mock.patch.object(
            talent, "referee_fields", lambda ctx, *players: {}
        ), mock.patch.object(talent, "stats_of", fake_stats(ctx, self.rungs)), mock.patch("builtins.print"):
            outcome = talent.measure_targets(ctx, targets, self.rungs, 40, 4)
        return ctx, targets, outcome

    def test_probes_run_one_rung_at_a_time_for_the_targets_still_probing(self):
        # Rungs are 100 Elo apart and probes have 4 games: the weak target
        # scores 1/4 at rung 1 and stops there, the strong one at rung 5.
        ctx, targets, outcome = self.run_ladder({"none": 0.0, "endgame": 320.0})
        weak, strong = targets
        probe_calls = ctx.calls[:-1]
        self.assertEqual(len(probe_calls), 6)
        self.assertEqual(len(probe_calls[0]), 2)
        self.assertEqual(len(probe_calls[1]), 2)
        for jobs in probe_calls[2:]:
            self.assertEqual([j["match"].split("/")[1] for j in jobs], [strong.label])
            self.assertEqual(jobs[0]["games"], 4)
        self.assertEqual(outcome["skipped"][weak.label], self.rungs[2:])
        self.assertEqual(outcome["skipped"][strong.label], self.rungs[6:])
        self.assertEqual(outcome["chosen"][weak.label], self.rungs[0:2])
        # 50% at rungs 3 and 4: the lower one, and its lower neighbour.
        self.assertEqual(outcome["chosen"][strong.label], self.rungs[2:4])
        # The last call holds the full matches and the chain up to rung 3.
        final = ctx.calls[-1]
        self.assertEqual(len([j for j in final if "/chain/" in j["match"]]), 3)
        self.assertEqual(len([j for j in final if "/chain/" not in j["match"]]), 4)
        self.assertEqual({j["games"] for j in final}, {40})
        self.assertAlmostEqual(outcome["gaps"][strong.label][0], 320.0, delta=60)

    def test_probing_ends_when_no_target_is_left(self):
        ctx, _, outcome = self.run_ladder({"none": -400.0})
        self.assertEqual(len(ctx.calls), 2)
        self.assertEqual(outcome["skipped"][talent.Target(ctx, 2, "none").label], self.rungs[1:])

    def test_missing_probe_scores_keep_probing(self):
        ctx = LadderContext({})
        target = talent.Target(ctx, 2, "none")
        ctx.strength = {target.label: -400.0}

        def stats_of(store, run_id, match, games):
            if "/chain/" not in match and match.endswith("/x1000"):
                return {"games": 0, "wins": 0, "draws": 0, "losses": 0, "score": None}, []
            return fake_stats(ctx, self.rungs)(store, run_id, match, games)

        with mock.patch.object(talent.measure, "pair_jobs", fake_pair_jobs), mock.patch.object(
            talent, "referee_fields", lambda ctx, *players: {}
        ), mock.patch.object(talent, "stats_of", stats_of), mock.patch("builtins.print"):
            outcome = talent.measure_targets(ctx, [target], self.rungs, 40, 4)
        self.assertEqual(outcome["scores"][target.label][self.rungs[0]], None)
        self.assertIn(self.rungs[1], outcome["scores"][target.label])


class RefereeFieldsTest(unittest.TestCase):
    """The referee the game runner gives the engine, through
    `profiles.referee_profile_for` as cec/game.py calls it."""

    @classmethod
    def setUpClass(cls):
        cls.ctx = FakeContext()
        cls.ctx.config = Config.load()
        cls.ctx.profile = lambda name: PERFECT

    def referee_of(self, a, b):
        from cec.game import _base_referee_profile

        fields = talent.referee_fields(self.ctx, a, b)
        base = fields.get("referee_profile") or _base_referee_profile(self.ctx.config)
        return fields, profiles.referee_profile_for(base, [a["profile"], b["profile"]])

    def test_pack0_games_keep_the_configured_referee(self):
        fields, referee = self.referee_of(talent.rung_player(self.ctx, (0, 1000)), talent.rung_player(self.ctx, (0, 2000)))
        self.assertEqual(fields, {})
        self.assertEqual(profiles.pack_level(referee), 0)

    def test_pack_rungs_get_their_highest_pack(self):
        fields, referee = self.referee_of(talent.rung_player(self.ctx, (2, 1000)), talent.rung_player(self.ctx, (3, 1000)))
        self.assertIn("referee_profile", fields)
        self.assertEqual(profiles.pack_level(referee), 3)
        stage1 = talent.Target(self.ctx, 1, "none")
        _, referee = self.referee_of(stage1.player, talent.rung_player(self.ctx, (2, 1000)))
        self.assertEqual(profiles.pack_level(referee), 2)

    def test_stage2_games_follow_the_league_rule(self):
        stage2 = talent.Target(self.ctx, 2, "none")
        fields, referee = self.referee_of(stage2.player, talent.rung_player(self.ctx, (2, 1000)))
        self.assertEqual(fields, {})
        self.assertEqual(profiles.pack_level(referee), 2)

    def test_a_pack3_rung_raises_the_referee_of_a_stage2_game(self):
        stage2 = talent.Target(self.ctx, 2, "none")
        fields, referee = self.referee_of(stage2.player, talent.rung_player(self.ctx, (3, 2000)))
        self.assertIn("referee_profile", fields)
        self.assertEqual(profiles.pack_level(referee), 3)


class ReportTest(unittest.TestCase):
    rungs = talent.pack_rungs(2.0, 2)

    def outcome(self, step=100.0, drop=None, wins=None):
        needed = self.rungs
        matches = []
        results = []
        fixed = wins
        for i, (low, high) in enumerate(zip(needed, needed[1:])):
            a, b = talent.rung_label(high), talent.rung_label(low)
            wins = fixed if fixed is not None else (30 if step < 150 else 38)
            stats = {"games": 40, "wins": wins, "draws": 0, "losses": 40 - wins, "score": wins / 40, "elo": 0.0, "se": 1.0}
            if drop != i:
                matches.append({"a": a, "b": b, "stats": stats, "kind": "chain", "low": low, "high": high})
            results.append((a, b, wins, 0, 40 - wins))
        fit = talent.elo.fit_ratings(results, anchor=talent.ANCHOR, prior_games=0.5)
        return {"fit": fit, "matches": matches, "needed": needed}

    def test_ladder_lines_survive_a_missing_chain_match(self):
        lines = talent.ladder_lines(self.outcome(drop=1))
        self.assertEqual(len([l for l in lines if l.startswith("| perfect")]), len(self.rungs) - 2)

    def test_wide_steps_are_reported_with_their_context(self):
        outcome = self.outcome(step=300.0)
        self.assertTrue(talent.wide_steps(outcome))
        self.assertEqual(talent.wide_steps(outcome, self.rungs[:1]), [])
        self.assertIn("--ladder budget", "\n".join(talent.ladder_lines(outcome)))
        self.assertNotIn("--ladder", "\n".join(talent.ladder_lines(outcome, "limit")))
        self.assertEqual(talent.wide_steps(self.outcome()), [])

    def test_steps_that_do_not_go_up_are_flagged(self):
        flat = self.outcome(wins=14)
        self.assertTrue(talent.flat_steps(flat))
        self.assertEqual(talent.flat_steps(self.outcome()), [])
        text = "\n".join(talent.ladder_lines(flat))
        self.assertIn("강하지 않은", text)
        self.assertIn("--ladder budget", text)
        self.assertNotIn("--ladder", "\n".join(talent.ladder_lines(flat, "limit")))
        flaws = sorted(profiles.REAL_FLAWS)
        self.assertIn("사다리 칸이 오르지 않음", talent.completion_gaps(400, 30000, 30000, flaws, [], talent.flat_steps(flat)))
        self.assertEqual(talent.completion_gaps(400, 30000, 30000, flaws, [], []), [])

    def test_the_default_ladder_follows_the_family(self):
        self.assertEqual(talent.default_ladder(None), "pack")
        self.assertEqual(talent.default_ladder("alphabeta"), "pack")
        self.assertEqual(talent.default_ladder("baseline"), "pack")
        for family in ("human", "knowledge", "mcts", "planner"):
            self.assertEqual(talent.default_ladder(family), "budget")

    def test_probe_rule_text(self):
        self.assertIn("건너뛰는 칸 없음", talent.probe_rule_text(40, -1))
        text = talent.probe_rule_text(40, 0.25)
        self.assertIn("25% 이하", text)
        self.assertIn("'프로필별 측정값'", text)
        self.assertIn("'측정 순서'", talent.probe_rule_text(40, 0.25, "측정 순서"))

    def test_skips_and_beyond(self):
        target = FakeTarget("s2-none-m1000")
        other = FakeTarget("s2-endgame-m1000")
        outcome = {"skipped": {target.label: self.rungs[2:], other.label: []}, "beyond": [], "rungs": self.rungs}
        self.assertEqual(talent.skipped_text(outcome, other), "-")
        self.assertEqual(talent.skipped_text(outcome, target), "perfect-p2-x1, perfect-p3-x1, perfect-p3-x2")
        target.flaw, other.flaw = "none", "endgame"
        self.assertEqual(talent.calibration_skips(outcome, [target, other]), "약점 없음: perfect-p2-x1, perfect-p3-x1, perfect-p3-x2")
        self.assertEqual(talent.calibration_skips(outcome, [other]), "-")
        self.assertEqual(talent.beyond_lines(outcome), [])
        outcome["beyond"] = [target.label]
        self.assertIn("`--rung-max`", talent.beyond_lines(outcome)[-1])


class Reached(Exception):
    pass


class MainTest(unittest.TestCase):
    def main(self, *argv):
        def context(args, tool):
            raise Reached(tool)

        with mock.patch.object(talent.measure, "Context", context):
            return talent.main(list(argv))

    def refused(self, *argv):
        with self.assertRaises(talent.ConfigError):
            self.main(*argv)

    def test_refused_options(self):
        self.refused("--limit", "--calibrate", "2")
        self.refused("--stages", "none")
        self.refused("--stages", "a")
        self.refused("--probe-stop", "0.5")
        self.refused("--probe-stop", "0.9")
        self.refused("--rung-step", "1")
        self.refused("--rung-step", "0.5", "--limit")
        self.refused("--games", "5")
        self.refused("--games", "4")  # probe 40 > games with stages
        self.refused("--games", "4", "--probe", "3")

    def test_accepted_options(self):
        for argv, tool in (
            (("--stages", "none", "--limit", "--games", "4"), "talent-limit"),
            (("--games", "4", "--probe", "2", "--probe-stop", "-1"), "talent"),
            (("--calibrate", "2", "--games", "4", "--probe", "2"), "talent-calibration"),
            (("--limit", "--games", "400"), "talent"),
        ):
            with self.assertRaises(Reached) as caught:
                self.main(*argv)
            self.assertEqual(str(caught.exception), tool)


class StagesTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(talent.parse_stages("1,2,3"), [1, 2, 3])
        self.assertEqual(talent.parse_stages(""), [])
        self.assertEqual(talent.parse_stages("none"), [])
        with self.assertRaises(talent.ConfigError):
            talent.parse_stages("4")
        with self.assertRaises(talent.ConfigError):
            talent.parse_stages("a")
        with self.assertRaises(talent.ConfigError):
            talent.parse_stages("1,x")


if __name__ == "__main__":
    unittest.main()
