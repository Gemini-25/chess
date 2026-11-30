"""Short notation of principal variations (docs/m5-spectator.md 8.3)."""

import random
import unittest

import common  # noqa: F401
from cec import notation

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


class NotationTest(unittest.TestCase):
    def test_pieces_captures_and_pawns(self):
        self.assertEqual(notation.short_pv(START, "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5c6 d7c6"),
                         ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6", "dxc6"])

    def test_castling_both_ways_moves_the_rook(self):
        fen = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
        self.assertEqual(notation.short_pv(fen, "e1g1 e8c8 f1f8 d8f8"), ["O-O", "O-O-O", "Rf8", "Rxf8"])

    def test_en_passant_and_promotion(self):
        fen = "4k3/8/8/3pP3/8/8/1p6/4K3 w - d6 0 1"
        self.assertEqual(notation.short_pv(fen, "e5d6 b2b1q d6d7 e8d7"), ["exd6", "b1=Q", "d7", "Kxd7"])
        board, _ = notation.parse_fen(fen)
        notation.play(board, "e5d6")
        self.assertNotIn("d5", board)  # the captured pawn is gone
        fen = "8/P7/8/8/8/8/8/k6K w - - 0 1"
        self.assertEqual(notation.short_pv(fen, "a7a8n"), ["a8=N"])
        fen = "1r6/P7/8/8/8/8/8/k6K w - - 0 1"
        self.assertEqual(notation.short_pv(fen, "a7b8q"), ["axb8=Q"])

    def test_bad_input_is_passed_through(self):
        self.assertEqual(notation.short_pv(START, "e3e4 zz 0000"), ["e3e4", "zz", "0000"])
        self.assertIsNone(notation.short_pv_text(START, ""))
        self.assertEqual(notation.short_pv_text(START, "e2e4 e7e5", 1), "e4")

    def test_against_python_chess_when_available(self):
        try:
            import chess  # development tool only
        except ImportError:
            self.skipTest("python-chess is not installed (development tool)")
        rng = random.Random(7)
        for _ in range(300):
            board = chess.Board()
            for _ in range(rng.randint(0, 40)):
                moves = list(board.legal_moves)
                if not moves:
                    break
                board.push(rng.choice(moves))
            fen = board.fen()
            pv = []
            expect = []
            for _ in range(8):
                moves = list(board.legal_moves)
                if not moves:
                    break
                move = rng.choice(moves)
                san = board.san(move).rstrip("+#")
                if san[0] in "NBRQK":
                    # Short notation leaves out the origin of ambiguous moves.
                    san = san[0] + ("x" if "x" in san else "") + san[-2:]
                pv.append(move.uci())
                expect.append(san)
                board.push(move)
            self.assertEqual(notation.short_pv(fen, " ".join(pv)), expect)


if __name__ == "__main__":
    unittest.main()
