"""Unit tests: blunder, sacrifice and reversal detection, accuracy loss."""

import unittest

import common  # noqa: F401
from cec import events
from cec.events import BLACK, WHITE, EventDetector, EventSettings, accuracy_loss, detect_events

FULL_WHITE = "PPPPPPPPNNBBRRQ"
FULL_BLACK = "pppppppnnbbrrq" + "p"


def board(white=FULL_WHITE, black=FULL_BLACK, side="w"):
    """A FEN whose placement holds exactly the given pieces (plus kings).
    Only the material matters for the detector."""
    squares = list("k" + black) + [None] * (64 - 2 - len(white) - len(black)) + list(white + "K")
    ranks = []
    for r in range(8):
        text = ""
        empty = 0
        for piece in squares[r * 8 : r * 8 + 8]:
            if piece is None:
                empty += 1
                continue
            if empty:
                text += str(empty)
                empty = 0
            text += piece
        if empty:
            text += str(empty)
        ranks.append(text)
    return "/".join(ranks) + f" {side} - - 0 1"


def without(pieces, lost):
    """`pieces` minus the letters in `lost`."""
    result = list(pieces)
    for ch in lost:
        result.remove(ch)
    return "".join(result)


def run(plies, start_ref=0, start_fen=None, recheck=None, settings=None, start_ply=0):
    """plies: list of (referee_cp, fen or None). Sides alternate from White;
    a missing FEN repeats the previous one."""
    fen = start_fen or board()
    rows = []
    side = WHITE
    for ref_cp, new_fen in plies:
        if new_fen is not None:
            fen = new_fen
        rows.append((side, ref_cp, fen))
        side = BLACK if side == WHITE else WHITE
    return detect_events(
        settings or EventSettings(), start_ref, start_fen or board(), rows, recheck, start_ply
    )


def kinds(found):
    return [(e["ply"], e["kind"], e["side"], e["confirmed"]) for e in found]


class MaterialTest(unittest.TestCase):
    def test_counts(self):
        white, black = events.material_counts("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
        self.assertEqual(white, (8, 2, 2, 2, 1))
        self.assertEqual(black, (8, 2, 2, 2, 1))
        self.assertEqual(events.material_value(white), 39)
        white, black = events.material_counts("8/P7/8/8/8/8/7k/K7 w - - 0 1")
        self.assertEqual((white, black), ((1, 0, 0, 0, 0), (0, 0, 0, 0, 0)))

    def test_board_helper(self):
        fen = board()
        self.assertEqual(events.material_counts(fen), ((8, 2, 2, 2, 1), (8, 2, 2, 2, 1)))
        fen = board(white=without(FULL_WHITE, "B"), black=without(FULL_BLACK, "p"))
        self.assertEqual(events.material_counts(fen), ((8, 2, 1, 2, 1), (7, 2, 2, 2, 1)))

    def test_promotion_gain(self):
        self.assertEqual(events.promotion_gain((3, 0, 0, 0, 0), (2, 0, 0, 0, 1)), 8)
        self.assertEqual(events.promotion_gain((3, 0, 0, 0, 0), (2, 1, 0, 0, 0)), 2)
        self.assertEqual(events.promotion_gain((3, 1, 0, 0, 0), (3, 1, 0, 0, 0)), 0)
        self.assertEqual(events.promotion_gain((3, 1, 0, 0, 0), (2, 1, 0, 0, 0)), 0)


class AccuracyTest(unittest.TestCase):
    def test_loss_from_the_movers_view(self):
        self.assertEqual(accuracy_loss(50, -30, WHITE), 80)
        self.assertEqual(accuracy_loss(50, 200, BLACK), 150)

    def test_gains_count_as_zero(self):
        self.assertEqual(accuracy_loss(-30, 50, WHITE), 0)
        self.assertEqual(accuracy_loss(200, 50, BLACK), 0)

    def test_clamp(self):
        # A missed mate costs at most the clamp range.
        self.assertEqual(accuracy_loss(31990, 900, WHITE, 1000), 100)
        self.assertEqual(accuracy_loss(300, -31995, WHITE, 1000), 1300)
        self.assertEqual(accuracy_loss(-31990, -31980, BLACK, 1000), 0)

    def test_unknown_values(self):
        self.assertIsNone(accuracy_loss(None, 10, WHITE))
        self.assertIsNone(accuracy_loss(10, None, BLACK))


class BlunderTest(unittest.TestCase):
    def test_confirmed_blunder(self):
        calls = []

        def recheck(ply):
            calls.append(ply)
            return (-10, -240)

        found = run([(0, None), (20, None), (-250, None)], start_ref=10, recheck=recheck)
        self.assertEqual(kinds(found), [(3, "blunder", WHITE, True)])
        data = found[0]["data"]
        self.assertEqual((data["before_cp"], data["after_cp"], data["loss_cp"]), (20, -250, 270))
        self.assertEqual(data["recheck_loss_cp"], 230)
        self.assertEqual(calls, [3])

    def test_recheck_rejects(self):
        found = run([(-250, None)], recheck=lambda ply: (0, -150))
        self.assertEqual(kinds(found), [(1, "blunder", WHITE, False)])
        self.assertTrue(found[0]["data"]["rechecked"])

    def test_threshold_is_two_pawns(self):
        self.assertEqual(run([(-199, None)], recheck=lambda ply: (0, -500)), [])
        self.assertEqual(len(run([(-200, None)], recheck=lambda ply: (0, -500))), 1)

    def test_black_blunder(self):
        found = run([(-50, None), (200, None)], recheck=lambda ply: (-50, 200))
        self.assertEqual(kinds(found), [(2, "blunder", BLACK, True)])
        self.assertEqual(found[0]["data"]["loss_cp"], 250)

    def test_decided_positions_do_not_count(self):
        # White is already 6 pawns down and drops more: not a blunder.
        self.assertEqual(run([(-900, None)], start_ref=-600, recheck=lambda ply: (-600, -900)), [])
        # White is 6 pawns up and throws most of it away: not counted either.
        self.assertEqual(run([(100, None)], start_ref=600, recheck=lambda ply: (600, 100)), [])
        # 4.99 pawns up still counts.
        self.assertEqual(len(run([(100, None)], start_ref=499, recheck=lambda ply: (499, 100))), 1)

    def test_recheck_applies_the_same_rule(self):
        # The deeper search says the position before was already decided.
        found = run([(-250, None)], recheck=lambda ply: (-700, -990))
        self.assertEqual(kinds(found), [(1, "blunder", WHITE, False)])

    def test_walking_into_mate(self):
        found = run([(100, None), (31995, None)], recheck=lambda ply: (120, 31995))
        self.assertEqual(kinds(found), [(2, "blunder", BLACK, True)])

    def test_without_recheck(self):
        found = run([(-300, None)])
        self.assertEqual(kinds(found), [(1, "blunder", WHITE, False)])
        self.assertFalse(found[0]["data"]["rechecked"])

    def test_unknown_scores(self):
        self.assertEqual(run([(None, None), (-300, None)], recheck=lambda ply: (0, -300)), [])

    def test_start_ply_offset(self):
        found = run([(0, None), (-300, None)], recheck=lambda ply: (0, -300) if ply == 42 else None, start_ply=40)
        # Sides alternate from White in the helper, so ply 42 is Black's.
        self.assertEqual(found, [])
        found = run([(300, None)], recheck=lambda ply: (0, 300) if ply == 41 else None, start_ply=40)
        self.assertEqual(found, [])
        found = run([(-300, None)], recheck=lambda ply: (0, -300) if ply == 41 else None, start_ply=40)
        self.assertEqual(kinds(found), [(41, "blunder", WHITE, True)])


class SacrificeTest(unittest.TestCase):
    def setUp(self):
        self.after_capture = board(black=without(FULL_BLACK, "p"))
        self.after_recapture = board(white=without(FULL_WHITE, "B"), black=without(FULL_BLACK, "p"))

    def bishop_sacrifice(self, scores):
        """Bxh7+ on ply 3, Kxh7 on ply 4, then quiet moves."""
        return [
            (scores[0], None),
            (scores[1], None),
            (scores[2], self.after_capture),
            (scores[3], self.after_recapture),
            (scores[4], None),
            (scores[5], None),
        ]

    def test_sound_sacrifice(self):
        calls = []

        def recheck(ply):
            calls.append(ply)
            return (30, 60)

        found = run(self.bishop_sacrifice([20, 30, 40, 50, 60, 70]), recheck=recheck)
        self.assertEqual(kinds(found), [(3, "sacrifice", WHITE, True)])
        data = found[0]["data"]
        self.assertEqual(data["material_drop"], 2)
        self.assertEqual((data["quiet_before_ply"], data["quiet_after_ply"]), (2, 6))
        self.assertEqual((data["before_cp"], data["after_cp"]), (30, 70))
        self.assertEqual(calls, [3])

    def test_tolerance(self):
        # The score may dip by up to 20 centipawns and still count as held.
        held = run(self.bishop_sacrifice([20, 30, 30, 30, 30, 10]), recheck=lambda ply: (30, 10))
        self.assertEqual(kinds(held), [(3, "sacrifice", WHITE, True)])
        dropped = run(self.bishop_sacrifice([20, 30, 30, 30, 30, 9]), recheck=lambda ply: (30, 30))
        self.assertEqual([k for k in kinds(dropped) if k[1] == "sacrifice"], [])

    def test_recheck_rejects(self):
        found = run(self.bishop_sacrifice([20, 30, 40, 50, 60, 70]), recheck=lambda ply: (30, -200))
        self.assertEqual(kinds(found), [(3, "sacrifice", WHITE, False)])

    def test_losing_a_piece_is_not_a_sacrifice(self):
        # Same material story, but the referee score collapses.
        found = run(self.bishop_sacrifice([20, 30, 40, -150, -160, -170]), recheck=lambda ply: (30, -150))
        self.assertEqual([k for k in kinds(found) if k[1] == "sacrifice"], [])

    def test_a_loss_that_was_already_priced_in_is_not_a_sacrifice(self):
        # White is "lost" by 4 pawns on equal material because a piece is
        # trapped; when it finally falls the score does not move. Nobody
        # sacrificed anything.
        found = run(self.bishop_sacrifice([-400, -400, -400, -400, -400, -400]), start_ref=-400, recheck=lambda p: (-400, -400))
        self.assertEqual(found, [])
        # Up to half of the lost material (2 pawns here) may be priced in.
        edge = run(self.bishop_sacrifice([-100, -100, -100, -100, -100, -100]), start_ref=-100, recheck=lambda p: (-100, -100))
        self.assertEqual(kinds(edge), [(3, "sacrifice", WHITE, True)])
        over = run(self.bishop_sacrifice([-101, -101, -101, -101, -101, -101]), start_ref=-101, recheck=lambda p: (-101, -101))
        self.assertEqual(over, [])
        # The deeper search can also show that the loss was priced in.
        found = run(self.bishop_sacrifice([20, 30, 40, 50, 60, 70]), recheck=lambda p: (-300, -300))
        self.assertEqual(kinds(found), [(3, "sacrifice", WHITE, False)])
        # The rule can be switched off.
        loose = EventSettings({"sacrifice_priced_in_permille": 100000})
        found = run(self.bishop_sacrifice([-400] * 6), start_ref=-400, recheck=lambda p: (-400, -400), settings=loose)
        self.assertEqual(kinds(found), [(3, "sacrifice", WHITE, True)])

    def test_material_lead_counts_towards_the_balance(self):
        # White is a rook up (+5) with a score of +500 and gives the
        # exchange back to simplify; the score holds: a sacrifice.
        start = board(black=without(FULL_BLACK, "r"))
        took = board(black=without(FULL_BLACK, "rb"))
        retook = board(white=without(FULL_WHITE, "R"), black=without(FULL_BLACK, "rb"))
        plies = [(500, None), (500, None), (500, took), (500, retook), (500, None), (500, None)]
        found = run(plies, start_ref=500, start_fen=start, recheck=lambda p: (500, 500))
        self.assertEqual(kinds(found), [(3, "sacrifice", WHITE, True)])

    def test_even_trade(self):
        traded = board(white=without(FULL_WHITE, "N"), black=without(FULL_BLACK, "n"))
        half = board(black=without(FULL_BLACK, "n"))
        found = run([(0, None), (0, None), (10, half), (0, traded), (0, None), (0, None)], recheck=lambda p: (0, 0))
        self.assertEqual(found, [])

    def test_one_pawn_is_not_enough(self):
        gambit = board(white=without(FULL_WHITE, "P"))
        found = run([(0, None), (0, gambit), (20, None), (20, None)], recheck=lambda p: (0, 0))
        self.assertEqual(found, [])

    def test_no_event_while_the_exchange_is_running(self):
        plies = self.bishop_sacrifice([20, 30, 40, 50, 60, 70])[:5]
        self.assertEqual(run(plies, recheck=lambda p: (30, 60)), [])

    def test_exchange_sacrifice_by_black(self):
        # Black gives a rook for a bishop (5 - 3 = 2 pawns): ...Rxc3 on
        # ply 2, bxc3 on ply 3.
        took = board(white=without(FULL_WHITE, "B"))
        retook = board(white=without(FULL_WHITE, "B"), black=without(FULL_BLACK, "r"))
        plies = [(0, None), (-10, took), (-20, retook), (-30, None), (-30, None)]
        found = run(plies, recheck=lambda ply: (0, -20))
        self.assertEqual(kinds(found), [(2, "sacrifice", BLACK, True)])

    def test_piece_left_en_prise(self):
        # White plays a quiet move on ply 3, Black takes a knight on ply 4
        # and the referee still likes White: the sacrificing move is ply 3.
        taken = board(white=without(FULL_WHITE, "N"))
        plies = [(0, None), (0, None), (40, None), (50, taken), (60, None), (60, None)]
        calls = []

        def recheck(ply):
            calls.append(ply)
            return (0, 45)

        found = run(plies, recheck=recheck)
        self.assertEqual(kinds(found), [(3, "sacrifice", WHITE, True)])
        self.assertEqual(found[0]["data"]["before_cp"], 0)
        self.assertEqual(calls, [3])

    def test_opponent_promotion_is_not_a_sacrifice(self):
        # Black promotes a pawn on ply 2: the balance moves by 8 pawns but
        # White gave nothing up.
        start = board(white="PPP", black="pp")
        promoted = board(white="PPP", black="pq")
        plies = [(-900, None), (-900, promoted), (-900, None), (-900, None)]
        found = run(plies, start_ref=-900, start_fen=start, recheck=lambda p: (-900, -900))
        self.assertEqual(found, [])

    def test_own_promotion_then_capture(self):
        # White promotes (ply 1), Black takes the new queen (ply 2): White
        # is one pawn down overall, which is not a sacrifice.
        start = board(white="PPP", black="rpp")
        promoted = board(white="PPQ", black="rpp")
        captured = board(white="PP", black="rpp")
        plies = [(0, promoted), (0, captured), (0, None), (0, None)]
        found = run(plies, start_fen=start, recheck=lambda p: (0, 0))
        self.assertEqual(found, [])


class ReversalTest(unittest.TestCase):
    def test_reversal(self):
        scores = [150, 200, 180, -100, -150, -200, -120, -110, -300]
        found = run([(s, None) for s in scores], start_ref=120, recheck=lambda p: None)
        reversals = [e for e in found if e["kind"] == "reversal"]
        self.assertEqual(kinds(reversals), [(4, "reversal", BLACK, True)])
        data = reversals[0]["data"]
        self.assertEqual(data["from_side"], WHITE)
        self.assertEqual(data["lost_lead_cp"], 200)
        self.assertEqual(data["confirmed_ply"], 9)
        self.assertEqual(data["swing_cp"], 500)

    def test_five_plies_are_not_enough(self):
        scores = [150, -100, -150, -200, -120, -110, 0, 0]
        found = run([(s, None) for s in scores], start_ref=0)
        self.assertEqual([e for e in found if e["kind"] == "reversal"], [])

    def test_a_dip_into_the_neutral_zone_restarts_the_count(self):
        scores = [150, -100, -150, -99, -200, -120, -110, -105, -100]
        found = run([(s, None) for s in scores])
        self.assertEqual([e for e in found if e["kind"] == "reversal"], [])
        scores += [-100]
        found = run([(s, None) for s in scores])
        self.assertEqual(kinds([e for e in found if e["kind"] == "reversal"]), [(5, "reversal", BLACK, True)])

    def test_nobody_was_ahead(self):
        found = run([(s, None) for s in [0, 50, -50, -100, -100, -100, -100, -100, -100, -100]])
        self.assertEqual([e for e in found if e["kind"] == "reversal"], [])

    def test_two_reversals(self):
        scores = [-150] + [150] * 6 + [-150] * 6
        found = run([(s, None) for s in scores])
        self.assertEqual(
            kinds([e for e in found if e["kind"] == "reversal"]),
            [(2, "reversal", WHITE, True), (8, "reversal", BLACK, True)],
        )

    def test_threshold_is_inclusive(self):
        scores = [100] + [-100] * 6
        found = run([(s, None) for s in scores])
        self.assertEqual(len([e for e in found if e["kind"] == "reversal"]), 1)
        scores = [99] + [-100] * 6
        found = run([(s, None) for s in scores])
        self.assertEqual([e for e in found if e["kind"] == "reversal"], [])


class DetectorTest(unittest.TestCase):
    def test_incremental_equals_batch(self):
        scores = [0, 10, -260, -250, -240, 150, 160, 170, 180, 190, 200, 210]
        rows = []
        side = WHITE
        for s in scores:
            rows.append((side, s, board()))
            side = BLACK if side == WHITE else WHITE
        recheck = lambda ply: (0, -300 if ply == 3 else 0)  # noqa: E731
        detector = EventDetector(EventSettings(), 0, board(), recheck)
        incremental = []
        for row in rows:
            incremental.extend(detector.on_move(*row))
        self.assertEqual(incremental, detect_events(EventSettings(), 0, board(), rows, recheck))
        self.assertIn((3, "blunder", WHITE, True), kinds(incremental))

    def test_recheck_is_cached_per_move(self):
        # A blunder and a sacrifice on the same move share one re-check.
        calls = []

        def recheck(ply):
            calls.append(ply)
            return (0, 0)

        detector = EventDetector(EventSettings(), 0, board(), recheck)
        detector._recheck(3)
        detector._recheck(3)
        self.assertEqual(calls, [3])

    def test_count_events(self):
        found = [
            events.make_event(1, "blunder", WHITE, True, {}),
            events.make_event(2, "blunder", BLACK, False, {}),
            events.make_event(3, "reversal", BLACK, True, {}),
        ]
        self.assertEqual(events.count_events(found), {"blunder": 1, "sacrifice": 0, "reversal": 1})
        self.assertEqual(events.count_events(found, confirmed_only=False)["blunder"], 2)

    def test_settings_from_config(self):
        settings = EventSettings({"blunder_loss_cp": 300, "other": 1})
        self.assertEqual(settings.blunder_loss_cp, 300)
        self.assertEqual(settings.as_dict()["reversal_hold_plies"], 6)
        self.assertEqual(run([(-250, None)], settings=settings, recheck=lambda p: (0, -250)), [])


if __name__ == "__main__":
    unittest.main()
