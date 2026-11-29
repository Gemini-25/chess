"""Unit tests: resign and draw adjudication on hand-built score sequences."""

import unittest

import common  # noqa: F401
from cec.adjudication import BLACK, WHITE, Adjudicator, AdjudicationSettings


def feed(adjudicator, plies, start_ply=1):
    """Feeds (referee_cp, white_own, black_own) rows; returns the list of
    (ply, candidate) for every completed streak."""
    found = []
    for offset, (ref, white, black) in enumerate(plies):
        ply = start_ply + offset
        candidate = adjudicator.update(ply, ref, {WHITE: white, BLACK: black})
        if candidate is not None:
            found.append((ply, candidate))
    return found


class ResignTest(unittest.TestCase):
    def setUp(self):
        self.adj = Adjudicator(AdjudicationSettings())

    def test_white_wins_after_ten_plies(self):
        # Referee +6, Black itself sees -4 (white point of view: +400).
        found = feed(self.adj, [(600, 600, 400)] * 10)
        self.assertEqual(len(found), 1)
        ply, candidate = found[0]
        self.assertEqual((ply, candidate.kind, candidate.winner), (10, "resign", WHITE))

    def test_nine_plies_are_not_enough(self):
        self.assertEqual(feed(self.adj, [(600, 600, 400)] * 9), [])

    def test_black_wins(self):
        found = feed(self.adj, [(-700, -350, -900)] * 10)
        self.assertEqual(found[0][1].winner, BLACK)

    def test_loser_must_agree(self):
        # The referee says +9 but Black's own score is only -2.5: no end.
        self.assertEqual(feed(self.adj, [(900, 900, 250)] * 40), [])
        # A player without any score never agrees.
        self.assertEqual(feed(self.adj, [(900, 900, None)] * 40), [])

    def test_winner_own_score_is_irrelevant(self):
        # White itself thinks it is equal; only the loser's view counts.
        found = feed(self.adj, [(600, 0, 500)] * 10)
        self.assertEqual(found[0][1].winner, WHITE)

    def test_referee_must_agree(self):
        self.assertEqual(feed(self.adj, [(499, 800, 800)] * 40), [])

    def test_streak_must_be_consecutive(self):
        rows = [(600, 600, 400)] * 9 + [(450, 600, 400)] + [(600, 600, 400)] * 9
        self.assertEqual(feed(self.adj, rows), [])
        found = feed(self.adj, [(600, 600, 400)], start_ply=20)
        self.assertEqual(found[0][0], 20)

    def test_missing_referee_score_breaks_the_streak(self):
        rows = [(600, 600, 400)] * 9 + [(None, 600, 400)] + [(600, 600, 400)] * 9
        self.assertEqual(feed(self.adj, rows), [])

    def test_boundaries_are_inclusive(self):
        found = feed(self.adj, [(500, 500, 300)] * 10)
        self.assertEqual(len(found), 1)

    def test_recheck(self):
        found = feed(self.adj, [(600, 600, 400)] * 10)
        candidate = found[0][1]
        # The deeper search disagrees: the game goes on, streak starts over.
        self.assertFalse(self.adj.resolve(candidate, 320))
        self.assertEqual(feed(self.adj, [(600, 600, 400)] * 9, start_ply=11), [])
        again = feed(self.adj, [(600, 600, 400)], start_ply=20)
        self.assertEqual(again[0][0], 20)
        self.assertTrue(self.adj.resolve(again[0][1], 505))
        self.assertFalse(self.adj.resolve(again[0][1], None))

    def test_recheck_sign_for_black(self):
        candidate = feed(self.adj, [(-600, -400, -600)] * 10)[0][1]
        self.assertFalse(self.adj.recheck_confirms(candidate, 600))
        self.assertTrue(self.adj.recheck_confirms(candidate, -500))


class DrawTest(unittest.TestCase):
    def setUp(self):
        self.adj = Adjudicator(AdjudicationSettings())

    def test_draw_after_ply_80(self):
        # Plies 1..80 do not count, so the 20th counted ply is ply 100.
        found = feed(self.adj, [(0, 10, -10)] * 120)
        self.assertEqual(found[0][0], 100)
        self.assertEqual(found[0][1].kind, "draw")
        self.assertIsNone(found[0][1].winner)

    def test_no_draw_before_ply_80(self):
        self.assertEqual(feed(self.adj, [(0, 0, 0)] * 99), [])

    def test_both_players_must_agree(self):
        self.assertEqual(feed(self.adj, [(0, 60, 0)] * 200), [])
        self.assertEqual(feed(self.adj, [(0, 0, -51)] * 200), [])
        self.assertEqual(feed(self.adj, [(0, None, 0)] * 200), [])

    def test_referee_window(self):
        self.assertEqual(feed(self.adj, [(11, 0, 0)] * 200), [])
        self.assertEqual(len(feed(self.adj, [(-10, 50, -50)] * 100)), 1)

    def test_streak_resets(self):
        rows = [(0, 0, 0)] * 99 + [(30, 0, 0)] + [(0, 0, 0)] * 19
        self.assertEqual(feed(self.adj, rows), [])
        self.assertEqual(feed(self.adj, [(0, 0, 0)], start_ply=120)[0][0], 120)

    def test_recheck(self):
        candidate = feed(self.adj, [(0, 0, 0)] * 100)[0][1]
        self.assertFalse(self.adj.resolve(candidate, 40))
        self.assertEqual(self.adj.draw_streak, 0)
        self.assertTrue(self.adj.recheck_confirms(candidate, -10))


class OnDemandTest(unittest.TestCase):
    """`needs_referee` must be true on every ply where a streak can grow."""

    def test_needs_referee(self):
        adj = Adjudicator(AdjudicationSettings())
        self.assertFalse(adj.needs_referee(10, {WHITE: 50, BLACK: 50}))
        self.assertFalse(adj.needs_referee(10, {WHITE: None, BLACK: None}))
        self.assertTrue(adj.needs_referee(10, {WHITE: 50, BLACK: 300}))  # Black agrees it is lost
        self.assertTrue(adj.needs_referee(10, {WHITE: -300, BLACK: 0}))  # White agrees it is lost
        self.assertFalse(adj.needs_referee(80, {WHITE: 0, BLACK: 0}))
        self.assertTrue(adj.needs_referee(81, {WHITE: 0, BLACK: 0}))
        self.assertFalse(adj.needs_referee(81, {WHITE: 0, BLACK: 51}))

    def test_same_verdict_as_every_move(self):
        # Scripted scores: the on-demand adjudicator only sees the referee
        # where needs_referee is true and must reach the same candidates.
        rows = []
        for ply in range(1, 260):
            phase = ply % 97
            referee = (phase - 48) * 25
            white = (phase - 40) * 20
            black = (phase - 55) * 18
            rows.append((referee, white, black))
        every = Adjudicator(AdjudicationSettings())
        demand = Adjudicator(AdjudicationSettings())
        for ply, (referee, white, black) in enumerate(rows, start=1):
            own = {WHITE: white, BLACK: black}
            a = every.update(ply, referee, own)
            b = demand.update(ply, referee if demand.needs_referee(ply, own) else None, own)
            self.assertEqual(repr(a), repr(b))
            self.assertEqual(every.resign_streak, demand.resign_streak)
            self.assertEqual(every.draw_streak, demand.draw_streak)


class SettingsTest(unittest.TestCase):
    def test_overrides_and_disabling(self):
        settings = AdjudicationSettings({"resign_plies": 4, "draw_plies": 0, "unknown": 1})
        self.assertEqual(settings.resign_plies, 4)
        self.assertFalse(settings.draw_enabled)
        adj = Adjudicator(settings)
        self.assertEqual(feed(adj, [(0, 0, 0)] * 200), [])
        self.assertEqual(feed(adj, [(600, 600, 400)] * 4)[0][0], 4)
        self.assertEqual(AdjudicationSettings().as_dict()["max_plies"], 500)

    def test_everything_off(self):
        adj = Adjudicator(AdjudicationSettings({"resign_plies": 0, "draw_plies": 0}))
        self.assertFalse(adj.needs_referee(200, {WHITE: -900, BLACK: -900}))
        self.assertEqual(feed(adj, [(-900, -900, -900)] * 50), [])


if __name__ == "__main__":
    unittest.main()
