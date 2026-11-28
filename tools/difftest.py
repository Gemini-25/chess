#!/usr/bin/env python3
"""Differential test of cec-engine's rules against python-chess.

The engine is driven over UCI (one long-lived process per worker). Random
games are played with python-chess as the mover; at EVERY ply the engine is
given `position ... moves ...` and its answers to the league extensions are
compared with python-chess:

  legal   -> sorted legal moves (UCI notation)
  fen     -> board.fen()  (en-passant square only when a legal capture exists)
  status  -> checkmate > stalemate > draw_insufficient > draw_50move >
             draw_repetition > ongoing   (is_checkmate, is_stalemate,
             is_insufficient_material, halfmove clock >= 100, is_repetition(3))
  san     -> SAN of every move played so far
  d       -> diagram, fen line and hash key; the key must be a function of
             python-chess's transposition key (same position <=> same key)

Additional checks at randomly chosen plies:

  * `perft 1..3` / `go perft 1..3` divide output against a python-chess perft,
    followed by a check that the engine position is unchanged;
  * "FEN reset": the same position sent as a bare FEN (with the raw
    en-passant square after every double push, and sometimes with only 4 or 5
    fields) must give the same legal moves, the same normalised FEN and the
    SAME hash key as the position reached through the move list (this
    verifies incremental Zobrist == from scratch on the release binary);
  * "children": every legal move of the position is appended in turn and
    san / fen / status / legal of the resulting position are compared (SAN
    of ALL legal moves, not only of the move the game happens to play);
  * "illegal": tokens that are NOT legal moves (pseudo-legal but illegal
    moves, castling attempts, wrong promotion suffixes, king-takes-rook
    castling, 0000, garbage) must be refused with exactly
    `info string illegal move <tok>` and stop the move list at that point;
  * "search": `go depth D` / `go nodes N` twice; bestmove and the whole PV
    must be legal for python-chess, nodes <= N, a mate in one that
    python-chess finds must be reported as `score mate 1` and played, mate
    scores with a complete PV must end in checkmate, and both runs must be
    identical apart from time/nps;
  * "eval mirror": `eval` of the colour-flipped position (board.mirror())
    must be the same number (side-to-move point of view).

Self-play (--selfplay N): the engine plays both sides with `go nodes N` or
on the node clock (NodeClock=true, wtime/btime in nodes); python-chess is
the referee: every bestmove and PV must be legal, fen / status / legal must
agree at every ply, the reported nodes must not exceed the allowance
remaining/30 + inc*3/4 (clamped to [1, remaining]), and replaying the game
in a second engine process must reproduce every info line (apart from
time/nps).

Static checks (no random games): the tricky list in 6/5/4-field spellings,
perft 1..3 on it, every square as en-passant field on many positions
(python-chess trusts the field; the oracle here is board._valid_ep_square()),
move-counter edge values, and a FEN mutation fuzz (crash / acceptance /
agreement on every FEN both sides accept).

Games start from the initial position, from a list of tricky FENs (en
passant pins/discoveries, castling, promotions, mates, stalemates, 50-move
and insufficient-material cases, SAN disambiguation) or from synthetic
random piece placements. Move selection is biased toward captures, checks,
promotions (incl. under-promotions), castling, en passant, move reversals
(repetitions) and quiet shuffling (50-move rule), depending on a per-game
"style".

Everything is a pure function of --seed and the game index, so results do
not depend on --jobs. Each worker keeps ONE engine process alive for all of
its games (--jobs 1: a single process for the whole run; the static checks
and the self-play replays use short-lived extra processes). python-chess is
a development-time oracle only.

Usage:
    .venv/bin/python tools/difftest.py [--games N] [--seed S] [--jobs J]
                                       [--selfplay N] [--engine PATH]
                                       [--max-plies P] [--fuzz-fens N]
                                       [--crlf] [--json FILE] ...
    (see --help for the per-check rates; defaults: 3000 games, seed
    20261129, 150 self-play games, 4000 mutated FENs)

Harness self-tests: --inject-fault corrupts one expectation and must yield
mismatches. The harness was also run against deliberately broken copies of
the engine (wrong en-passant legality, castling through check, repetition
and 50-move thresholds, insufficient material, SAN disambiguation, Zobrist
updates, promotion suffix, mate scores, node-clock allowance, ...); every
rules mutant was reported.

Exit status: 0 = no mismatch, 1 = mismatches found, 2 = harness problem.
"""

import argparse
import collections
import json
import multiprocessing
import os
import queue
import random
import subprocess
import sys
import threading
import time

import chess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENGINE = os.path.join(
    ROOT, "engine", "target", "release", "cec-engine" + (".exe" if os.name == "nt" else "")
)

# --------------------------------------------------------------------------
# Start positions
# --------------------------------------------------------------------------

TRICKY_FENS = [
    # Chess Programming Wiki perft suite.
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
    "r2q1rk1/pP1p2pp/Q4n2/bbp1p3/Np6/1B3NBn/pPPP1PPP/R3K2R b KQ - 0 1",
    "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    # En passant: capture exposes the king along the rank (illegal).
    "8/8/8/8/k2Pp2Q/8/8/3K4 b - d3 0 1",
    "8/8/8/K2pP2r/8/8/8/7k w - d6 0 1",
    "8/8/8/8/1k1Pp2R/8/8/4K3 b - d3 0 1",
    # ... a second pawn keeps the rank closed (both captures legal).
    "8/8/8/8/1kpPp2R/8/8/4K3 b - d3 0 1",
    # Capturer pinned on a diagonal: leaving the line is illegal ...
    "8/8/2k5/8/3Pp3/8/8/4K2B b - d3 0 1",
    # ... capturing along the pin line is legal.
    "8/8/6k1/8/3Pp3/8/8/1B2K3 b - d3 0 1",
    # Capturer pinned on a file (illegal).
    "4k3/8/8/8/3Pp3/8/8/4RK2 b - d3 0 1",
    # En passant removes the checking pawn.
    "8/8/8/2k5/3Pp3/8/8/4K3 b - d3 0 1",
    "8/8/8/8/2pPp3/8/8/k3K3 b - d3 0 1",
    # Captured pawn on the king's file: the capturer blocks again (legal).
    "8/8/3k4/8/2pP4/8/8/3RK3 b - d3 0 1",
    "4k3/8/8/2pP4/8/8/8/4K2B w - c6 0 2",
    "rnbqkbnr/ppp1pppp/8/8/3pP3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 2",
    "3k4/3p4/8/K1P4r/8/8/8/8 b - - 0 1",
    "8/8/4k3/8/2p5/8/B2P2K1/8 w - - 0 1",
    "8/8/1k6/2b5/2pP4/8/5K2/8 b - d3 0 1",
    "8/8/8/2k5/2pP4/8/B7/4K3 b - d3 0 3",
    "8/2p5/8/KP5r/8/8/8/7k b - - 0 1",
    "7k/8/8/8/1p5r/8/P1K5/8 w - - 0 1",
    # Castling: rights, attacked squares, checks.
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1",
    "r3k2r/1b4bq/8/8/8/8/7B/R3K2R w KQkq - 0 1",
    "r3k2r/8/3Q4/8/8/5q2/8/R3K2R b KQkq - 0 1",
    "r3k2r/8/8/8/8/1r6/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/2r5/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/3r4/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/4r3/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/5r2/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/6r1/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/7r/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/5N2/8/8/8/8/R3K2R b KQkq - 0 1",
    "5k2/8/8/8/8/8/8/R3K2R w KQ - 0 1",
    "3k4/8/8/8/8/8/8/R3K2R w KQ - 0 1",
    "5k2/8/8/8/8/8/8/4K2R w K - 0 1",
    "3k4/8/8/8/8/8/8/R3K3 w Q - 0 1",
    "r6r/1b2k1bq/8/8/7B/8/8/R3K2R b KQ - 3 2",
    "r3k2r/p1pp1pb1/bn2Qnp1/2qPN3/1p2P3/2N5/PPPBBPPP/R3K2R b KQkq - 3 2",
    "2kr3r/p1ppqpb1/bn2Qnp1/3PN3/1p2P3/2N5/PPPBBPPP/R3K2R b KQ - 3 2",
    "rnb2k1r/pp1Pbppp/2p5/q7/2B5/8/PPPQNnPP/RNB1K2R w KQ - 3 9",
    "r1bqkbnr/pppppppp/n7/8/8/P7/1PPPPPPP/RNBQKBNR w KQkq - 2 2",
    # Castling rights not backed by the pieces (must be dropped).
    "r3k3/8/8/8/8/8/8/4K2R w KQkq - 0 1",
    "4k2r/8/8/8/8/8/8/R4K2 b KQkq - 0 1",
    # Promotions.
    "n1n5/PPPk4/8/8/8/8/4Kppp/5N1N b - - 0 1",
    "8/PPPPPPPP/8/2k5/8/2K5/pppppppp/8 w - - 0 1",
    "2K2r2/4P3/8/8/8/8/8/3k4 w - - 0 1",
    "4k3/1P6/8/8/8/8/K7/8 w - - 0 1",
    "8/P1k5/K7/8/8/8/8/8 w - - 0 1",
    "K1k5/8/P7/8/8/8/8/8 w - - 0 1",
    "8/k1P5/8/1K6/8/8/8/8 w - - 0 1",
    "8/8/1P2K3/8/2n5/1q6/8/5k2 b - - 0 1",
    "r1n3k1/1P1P4/8/8/8/8/1p1p4/R1N3K1 w - - 0 1",
    # Mates, stalemates, 50-move rule, insufficient material.
    "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1",
    "7k/6Q1/6K1/8/8/8/8/8 b - - 100 80",
    "7k/5Q2/6K1/8/8/8/8/8 b - - 100 80",
    "6k1/5Q2/6K1/8/8/8/8/8 b - - 99 80",
    "6k1/8/5QK1/8/8/8/8/8 w - - 99 80",
    "8/8/8/2k5/2pP4/8/B7/4K3 b - d3 99 60",
    "8/8/4k3/8/8/3BK3/8/8 w - - 0 1",
    "8/8/4k3/8/8/3BK3/8/8 w - - 100 1",
    "8/8/4k3/2n5/8/3BK3/8/8 w - - 0 1",
    "8/5b2/4k3/8/8/3BK3/8/8 w - - 0 1",
    "8/4b3/4k3/8/8/3BK3/8/8 w - - 0 1",
    "8/8/4k3/8/8/2NNK3/8/8 w - - 0 1",
    "8/8/3nk3/8/8/3NK3/8/8 w - - 0 1",
    "b7/4k3/8/8/2B1B3/3BK3/8/8 w - - 0 1",
    "8/8/4k3/8/8/3QK3/8/8 w - - 90 60",
    "4k3/8/8/8/8/8/4P3/4K2R w K - 95 70",
    "8/8/8/8/3k4/8/3p4/3K4 b - - 96 80",
    "2r5/3pk3/8/2P5/8/2K5/8/8 w - - 5 4",
    "8/8/2k5/5q2/5n2/8/5K2/8 b - - 0 1",
    "k7/2Q5/1K6/8/8/8/8/7n w - - 97 90",
    "8/8/8/8/8/5k2/6p1/6K1 b - - 98 90",
    # SAN disambiguation.
    "7k/8/8/3Q1Q2/8/3Q1Q2/8/K7 w - - 0 1",
    "7k/8/8/8/1N3N2/8/1N3N2/K7 w - - 0 1",
    "R6R/8/8/8/8/8/1k6/R3K2R w KQ - 0 1",
    "4k3/8/8/8/8/4r3/2N1N3/4K3 w - - 0 1",
    "1k6/8/8/8/8/8/8/KB1B1B1B w - - 0 1",
    "k7/8/2r3r1/8/8/2r3r1/8/7K b - - 0 1",
    "3r3r/8/8/R7/4Q2Q/1k6/8/R3K3 w Q - 0 1",
    # En passant with discovered check / mate, promotions with check and mate.
    "8/8/8/k2pP2R/8/8/8/4K3 w - d6 0 1",
    "7k/8/6K1/3pP3/2B5/8/8/B7 w - d6 0 1",
    "4k3/8/8/8/3pP3/8/8/4K2b b - e3 0 1",
    "6k1/4P3/5K2/8/8/8/8/8 w - - 0 1",
    "3r2k1/4P3/6K1/8/8/8/8/8 w - - 0 1",
    "6k1/4P2p/6pK/8/8/8/8/8 w - - 0 1",
    "8/8/8/8/8/6k1/4p3/3R2K1 b - - 0 1",
    # Castling that gives check or mate.
    "5k2/8/8/8/8/8/8/4K2R w K - 10 30",
    "3k4/8/8/8/8/8/8/R3K3 w Q - 10 30",
    "8/8/8/8/8/8/5PPP/4K2k b - - 0 1",
    "5rkr/5p1p/8/8/8/8/8/4K2R w K - 0 1",
    "r3k3/8/8/8/8/8/2PPP3/2RK1R2 b q - 0 1",
    # Disambiguation: file, rank, both; pinned twin (no disambiguation).
    "k7/8/8/8/N7/8/N7/K3N3 w - - 0 1",
    "6k1/8/8/1Q3Q2/8/8/1Q3Q2/K7 w - - 0 1",
    "4k3/8/8/b7/8/2N5/8/2N1K3 w - - 0 1",
    "1k2r3/8/8/8/8/8/4R3/R3K3 w Q - 0 1",
    "1k6/8/8/8/1q5R/8/3K4/1R5R w - - 0 1",
    "2r1k2r/8/8/8/8/8/8/2R1K2R b Kk - 0 1",
    "kb5b/8/8/8/8/K7/8/1b5b b - - 0 1",
    "kb6/8/8/8/8/7K/1b6/8 b - - 0 1",
    "8/1P1P4/8/1N1N4/8/7k/8/K7 w - - 0 1",
    "N1N5/8/N3N3/8/N3N3/8/2k5/K7 w - - 0 1",
    # En passant with TWO candidate capturers of which only one is legal
    # (the square is set, so each capturer needs its own legality test).
    "2r3k1/8/8/2PpP3/8/8/8/2K5 w - d6 0 1",
    "6k1/K7/8/2PpP3/8/4b3/8/8 w - d6 0 1",
    "4r1k1/8/8/2PpP3/4K3/8/8/8 w - d6 0 1",
    "6k1/8/8/2PpP3/8/8/6b1/2K4B w - d6 0 1",
    "6k1/8/8/1KPpP2r/8/8/8/8 w - d6 0 1",
    "6k1/8/8/2PpP3/1K6/8/8/6b1 w - d6 0 1",
    "6k1/8/1K6/2PpP3/8/4b3/8/8 w - d6 0 1",
    "3r2k1/8/8/2PpP3/8/8/8/3K4 w - d6 0 1",
    "6k1/8/8/q1PpP2K/8/8/8/8 w - d6 0 1",
]
# The same en-passant cases with colours reversed.
TRICKY_FENS += [chess.Board(f).mirror().fen(en_passant="fen") for f in TRICKY_FENS[-9:]]

PIECE_WEIGHTS = [
    (chess.PAWN, 8),
    (chess.KNIGHT, 3),
    (chess.BISHOP, 3),
    (chess.ROOK, 3),
    (chess.QUEEN, 2),
]


def synthetic_fen(rng):
    """Random piece placement that both sides must accept: one king each,
    no pawns on the back ranks, at most 16 pieces / 8 pawns per side, the
    side that just moved is not in check. Castling rights and an en-passant
    square are added when the placement backs them. Returns (fen, valid)
    where `valid` is python-chess's opinion (board.is_valid())."""
    types = [t for t, w in PIECE_WEIGHTS for _ in range(w)]
    for _ in range(1000):
        board = chess.Board(None)
        home = rng.random() < 0.35
        free = list(range(64))
        rng.shuffle(free)

        def take(sq):
            free.remove(sq)
            return sq

        if home:
            wk, bk = take(chess.E1), take(chess.E8)
            for sq, col in ((chess.A1, True), (chess.H1, True), (chess.A8, False), (chess.H8, False)):
                if rng.random() < 0.75:
                    board.set_piece_at(take(sq), chess.Piece(chess.ROOK, col))
        else:
            wk = free.pop()
            bk = next(s for s in free if chess.square_distance(s, wk) > 1)
            free.remove(bk)
        board.set_piece_at(wk, chess.Piece(chess.KING, chess.WHITE))
        board.set_piece_at(bk, chess.Piece(chess.KING, chess.BLACK))

        for color in (chess.WHITE, chess.BLACK):
            budget = 15 - len(board.pieces(chess.ROOK, color))
            n = rng.randint(0, budget) if rng.random() < 0.7 else rng.randint(0, 4)
            pawns = 0
            for _ in range(n):
                pt = rng.choice(types)
                if pt == chess.PAWN and pawns >= 8:
                    pt = chess.KNIGHT
                cands = [s for s in free if pt != chess.PAWN or 1 <= chess.square_rank(s) <= 6]
                if not cands:
                    break
                sq = rng.choice(cands[:12])
                free.remove(sq)
                board.set_piece_at(sq, chess.Piece(pt, color))
                if pt == chess.PAWN:
                    pawns += 1

        board.turn = rng.random() < 0.5
        rights = 0
        for king, rook, color in (
            (chess.E1, chess.H1, chess.WHITE),
            (chess.E1, chess.A1, chess.WHITE),
            (chess.E8, chess.H8, chess.BLACK),
            (chess.E8, chess.A8, chess.BLACK),
        ):
            if (
                board.piece_at(king) == chess.Piece(chess.KING, color)
                and board.piece_at(rook) == chess.Piece(chess.ROOK, color)
                and rng.random() < 0.8
            ):
                rights |= chess.BB_SQUARES[rook]
        board.castling_rights = rights

        # En passant: an enemy pawn that could just have made a double step,
        # with (often) one of our pawns next to it.
        if rng.random() < 0.6:
            us, them = board.turn, not board.turn
            pawn_rank, ep_rank, origin_rank = (4, 5, 6) if us == chess.WHITE else (3, 2, 1)
            files = list(range(8))
            rng.shuffle(files)
            for f in files:
                psq = chess.square(f, pawn_rank)
                esq = chess.square(f, ep_rank)
                osq = chess.square(f, origin_rank)
                if board.piece_at(esq) or board.piece_at(osq):
                    continue
                cur = board.piece_at(psq)
                if cur is not None and cur != chess.Piece(chess.PAWN, them):
                    continue
                if cur is None:
                    if len(board.pieces(chess.PAWN, them)) >= 8 or chess.popcount(board.occupied_co[them]) >= 16:
                        continue
                    board.set_piece_at(psq, chess.Piece(chess.PAWN, them))
                if rng.random() < 0.8:
                    both = rng.random() < 0.4
                    for nf in rng.sample([f - 1, f + 1], 2):
                        if 0 <= nf <= 7:
                            nsq = chess.square(nf, pawn_rank)
                            if (
                                board.piece_at(nsq) is None
                                and len(board.pieces(chess.PAWN, us)) < 8
                                and chess.popcount(board.occupied_co[us]) < 16
                            ):
                                board.set_piece_at(nsq, chess.Piece(chess.PAWN, us))
                                if not both:
                                    break
                board.ep_square = esq
                break

        if board.was_into_check():
            continue
        if any(chess.popcount(board.occupied_co[c]) > 16 for c in (True, False)):
            continue
        if any(len(board.pieces(chess.PAWN, c)) > 8 for c in (True, False)):
            continue
        board.halfmove_clock = rng.choice([0, 0, 0, 3, 40, 94, 97, 99])
        board.fullmove_number = rng.randint(1, 120)
        return board.fen(en_passant="fen"), board.is_valid()
    raise RuntimeError("could not build a synthetic position")


# --------------------------------------------------------------------------
# Engine process
# --------------------------------------------------------------------------


class EngineError(Exception):
    pass


class Engine:
    """One engine process; a pump thread turns its stdout into a queue so
    that a hang becomes a timeout instead of blocking the test forever."""

    # Line terminator for everything sent to the engine (--crlf: "\r\n",
    # as a Windows GUI would send it).
    eol = "\n"

    def __init__(self, path, timeout=60.0):
        self.path = path
        self.timeout = timeout
        self.proc = None
        self.start()

    def start(self):
        self.proc = subprocess.Popen(
            [self.path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        self.lines = queue.Queue()
        self.stderr_tail = collections.deque(maxlen=20)
        threading.Thread(target=self._pump, args=(self.proc.stdout, self.lines), daemon=True).start()
        threading.Thread(target=self._pump_err, args=(self.proc.stderr,), daemon=True).start()
        self.send("uci")
        self.read_until(lambda l: l == "uciok")

    @staticmethod
    def _pump(stream, q):
        try:
            for raw in stream:
                q.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        finally:
            q.put(None)

    def _pump_err(self, stream):
        for raw in stream:
            self.stderr_tail.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, text):
        try:
            self.proc.stdin.write((text.replace("\n", self.eol) + self.eol).encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise EngineError(f"engine pipe closed ({e}); stderr: {list(self.stderr_tail)}")

    def getline(self):
        try:
            line = self.lines.get(timeout=self.timeout)
        except queue.Empty:
            raise EngineError(f"engine did not answer within {self.timeout}s (hang)")
        if line is None:
            raise EngineError(
                f"engine exited (code {self.proc.poll()}); stderr: {list(self.stderr_tail)}"
            )
        return line

    def read_until(self, pred):
        out = []
        while True:
            line = self.getline()
            if pred(line):
                return out, line
            out.append(line)

    def batch(self, cmds):
        """Sends commands followed by `isready`; returns every line printed
        before `readyok`. Only for commands the worker answers in order
        (never `go`/`perft`, during which the reader answers `isready`)."""
        self.send("\n".join(cmds) + "\nisready")
        out, _ = self.read_until(lambda l: l == "readyok")
        return out

    def perft(self, cmd):
        """Runs `perft N` or `go perft N`; returns (divide dict, order list,
        total, raw lines)."""
        self.send(cmd)
        out, last = self.read_until(
            lambda l: l.startswith("Nodes searched:") or l.startswith("info string")
        )
        raw = out + [last]
        if not last.startswith("Nodes searched:"):
            return None, None, None, raw
        divide, order = {}, []
        ok = True
        for line in out:
            if not line.strip():
                continue
            name, sep, count = line.partition(": ")
            if not sep or not count.strip().isdigit():
                ok = False
                continue
            divide[name] = int(count)
            order.append(name)
        try:
            total = int(last.split(":", 1)[1])
        except ValueError:
            ok = False
            total = None
        if not ok:
            return None, None, None, raw
        return divide, order, total, raw

    def go(self, cmd):
        """Runs a `go ...` search; returns every line up to and including
        `bestmove`. (Never batch this with `isready`: while a search is
        pending the reader thread answers `isready` out of order.)"""
        self.send(cmd)
        out, last = self.read_until(lambda l: l.startswith("bestmove"))
        return out + [last]

    def restart(self):
        self.close(kill=True)
        self.start()

    def close(self, kill=False):
        if self.proc is None:
            return
        try:
            if not kill:
                self.send("quit")
                self.proc.wait(timeout=5)
        except Exception:
            kill = True
        if kill:
            try:
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:
                pass
        self.proc = None


# --------------------------------------------------------------------------
# Oracle helpers
# --------------------------------------------------------------------------


def oracle_status(board):
    if board.is_checkmate():
        return "checkmate"
    if board.is_stalemate():
        return "stalemate"
    if board.is_insufficient_material():
        return "draw_insufficient"
    if board.halfmove_clock >= 100:
        return "draw_50move"
    if board.is_repetition(3):
        return "draw_repetition"
    return "ongoing"


def oracle_legal(board):
    return sorted(m.uci() for m in board.legal_moves)


def py_perft(board, depth):
    if depth == 0:
        return 1
    if depth == 1:
        return board.legal_moves.count()
    n = 0
    for m in list(board.legal_moves):
        board.push(m)
        n += py_perft(board, depth - 1)
        board.pop()
    return n


def py_divide(board, depth):
    out = {}
    for m in list(board.legal_moves):
        board.push(m)
        out[m.uci()] = py_perft(board, depth - 1)
        board.pop()
    return out


def mating_moves(board):
    out = []
    for m in list(board.legal_moves):
        board.push(m)
        if board.is_checkmate():
            out.append(m)
        board.pop()
    return out


def forced_mate_oracle(board, max_moves):
    """Shortest forced mate for the side to move within `max_moves` (1 or 2)
    under the league rules (a position whose status is a draw ends the
    game), or -1 when every move allows a mate in one, else None.
    Brute force with python-chess; `board` must carry its move stack so that
    repetitions are seen."""
    if mating_moves(board):
        return 1
    moves = list(board.legal_moves)
    if not moves:
        return None
    # Mated in one: every move leads to a non-drawn position with a mate in one.
    mated = True
    for m in moves:
        board.push(m)
        ok = oracle_status(board) == "ongoing" and bool(mating_moves(board))
        board.pop()
        if not ok:
            mated = False
            break
    if mated:
        return -1
    if max_moves < 2:
        return None
    for m in moves:
        board.push(m)
        forced = oracle_status(board) == "ongoing"
        if forced:
            for r in list(board.legal_moves):
                board.push(r)
                ok = oracle_status(board) == "ongoing" and bool(mating_moves(board))
                board.pop()
                if not ok:
                    forced = False
                    break
        board.pop()
        if forced:
            return 2
    return None


def position_id(board):
    """Identity of a position for repetition purposes (python-chess
    semantics): placement, side, clean castling rights, legal ep square."""
    return " ".join(board.fen().split()[:4])


def diagram_placement(lines):
    """Parses the engine's `d` diagram into a FEN placement field, or None."""
    rows = [l for l in lines if l.lstrip().startswith("|")]
    if len(rows) != 8:
        return None
    out = []
    for row in rows:
        cells = row.split("|")
        if len(cells) < 10:
            return None
        text, empty = "", 0
        for cell in cells[1:9]:
            c = cell.strip()
            if c == "":
                empty += 1
            else:
                if len(c) != 1:
                    return None
                if empty:
                    text += str(empty)
                    empty = 0
                text += c
        if empty:
            text += str(empty)
        out.append(text)
    return "/".join(out)


# --------------------------------------------------------------------------
# Move selection
# --------------------------------------------------------------------------

STYLES = {
    # name: (reverse prob, special prob, quiet prob, pawn prob, max-plies factor)
    "uniform": (0.00, 0.00, 0.00, 0.00, 1.0),
    "tactical": (0.05, 0.75, 0.00, 0.00, 1.0),
    "mixed": (0.15, 0.40, 0.30, 0.10, 1.0),
    "shuffle": (0.35, 0.08, 0.92, 0.00, 1.6),
    "pawnrace": (0.02, 0.45, 0.00, 0.55, 1.0),
}
STYLE_NAMES = ["uniform", "tactical", "tactical", "mixed", "mixed", "shuffle", "shuffle", "pawnrace"]

CATEGORY_WEIGHTS = {
    "ep": 8,
    "castle": 5,
    "under": 4,
    "promo": 3,
    "epbait": 4,
    "check": 2,
    "capture": 2,
}


def pick_move(board, rng, style):
    rev, special, quiet, pawn, _ = STYLES[style]
    moves = list(board.legal_moves)
    if len(board.move_stack) >= 2 and rng.random() < rev:
        prev = board.move_stack[-2]
        back = chess.Move(prev.to_square, prev.from_square)
        if prev.promotion is None and back in moves and not board.is_capture(back):
            return back
    if rng.random() < special:
        cats = {}
        for m in moves:
            if board.is_en_passant(m):
                cats.setdefault("ep", []).append(m)
            elif board.is_capture(m):
                cats.setdefault("capture", []).append(m)
            if board.is_castling(m):
                cats.setdefault("castle", []).append(m)
            if m.promotion:
                cats.setdefault("promo" if m.promotion == chess.QUEEN else "under", []).append(m)
            piece = board.piece_type_at(m.from_square)
            if piece == chess.PAWN and abs(m.to_square - m.from_square) == 16:
                f = chess.square_file(m.to_square)
                r = chess.square_rank(m.to_square)
                for nf in (f - 1, f + 1):
                    if 0 <= nf <= 7 and board.piece_at(chess.square(nf, r)) == chess.Piece(
                        chess.PAWN, not board.turn
                    ):
                        cats.setdefault("epbait", []).append(m)
                        break
            if board.gives_check(m):
                cats.setdefault("check", []).append(m)
        if cats:
            names = sorted(cats)
            name = rng.choices(names, weights=[CATEGORY_WEIGHTS[n] for n in names])[0]
            return rng.choice(cats[name])
    if rng.random() < pawn:
        pm = [m for m in moves if board.piece_type_at(m.from_square) == chess.PAWN]
        if pm:
            return rng.choice(pm)
    if rng.random() < quiet:
        qm = [m for m in moves if not board.is_zeroing(m)]
        if qm:
            return rng.choice(qm)
    return rng.choice(moves)


# --------------------------------------------------------------------------
# One game
# --------------------------------------------------------------------------

OPTS = None
ENG = None
KEY_BY_POS = {}
POS_BY_KEY = {}
START_STD = chess.STARTING_FEN


def worker_init(opts):
    global OPTS, ENG
    OPTS = opts
    if opts.crlf:
        Engine.eol = "\r\n"
    ENG = Engine(opts.engine, timeout=opts.timeout)


def choose_start(gi, rng):
    slot = gi % 20
    if slot < 10:
        return "startpos", START_STD
    if slot < 16:
        idx = ((gi // 20) * 6 + (slot - 10)) % len(TRICKY_FENS)
        return "tricky", TRICKY_FENS[idx]
    fen, valid = synthetic_fen(rng)
    return ("synthetic" if valid else "synthetic-odd"), fen


class Game:
    def __init__(self, gi):
        self.gi = gi
        self.rng = random.Random(f"{OPTS.seed}/{gi}")
        # Separate stream for scheduling the auxiliary checks, so that
        # switching them on or off never changes the games themselves.
        self.aux = random.Random(f"{OPTS.seed}/{gi}/aux")
        self.kind, self.start = choose_start(gi, self.rng)
        self.style = self.rng.choice(STYLE_NAMES)
        self.board = chess.Board(self.start)
        self.ucis = []
        self.sans = []
        self.mismatches = []
        self.stats = collections.Counter()
        self.key_samples = []
        self.last_key = None
        self.notes = []

    # ----- reporting -----

    def pos_cmd(self, extra=()):
        if self.kind == "startpos":
            cmd = "position startpos"
        else:
            cmd = "position fen " + self.start
        moves = self.ucis + list(extra)
        if moves:
            cmd += " moves " + " ".join(moves)
        return cmd

    def report(self, cls, command, expected, actual, note=""):
        self.mismatches.append(
            {
                "class": cls,
                "game": self.gi,
                "kind": self.kind,
                "style": self.style,
                "ply": len(self.ucis),
                "position": self.pos_cmd(),
                "oracle_fen": self.board.fen(),
                "command": command,
                "expected": expected,
                "actual": actual,
                "note": note,
            }
        )

    # ----- checks -----

    def check_ply(self):
        """Compares everything at the current position. Returns False when
        the game cannot sensibly continue."""
        board = self.board
        lines = ENG.batch([self.pos_cmd(), "fen", "legal", "status", "san", "d"])
        self.stats["positions"] += 1

        infos = [l for l in lines if l.startswith("info")]
        if infos:
            self.report("unexpected-info", "position/fen/legal/status/san/d", "(no info lines)", infos)
            return False
        if len(lines) < 6 or not (
            lines[0].startswith("fen ")
            and (lines[1] == "legal" or lines[1].startswith("legal "))
            and lines[2].startswith("status ")
            and (lines[3] == "san" or lines[3].startswith("san "))
            and lines[-2].startswith("fen ")
            and lines[-1].startswith("key ")
        ):
            self.report("protocol", "fen/legal/status/san/d", "fen, legal, status, san, diagram, fen, key", lines)
            return False

        ok = True
        fen = lines[0][4:]
        want_fen = board.fen()
        faulty = OPTS.inject_fault and self.gi == 0 and len(self.ucis) == 3
        if faulty:
            want_fen = want_fen.replace(" b ", " w ") if " b " in want_fen else want_fen.replace(" w ", " b ")
        if fen != want_fen:
            self.report("fen", "fen", want_fen, fen)
            ok = False

        legal = lines[1].split()[1:]
        want_legal = oracle_legal(board)
        if faulty:
            want_legal = want_legal[:-1]
        if legal != want_legal:
            if sorted(legal) == want_legal:
                self.report("legal-order", "legal", want_legal, legal, "same set, not sorted")
            else:
                missing = sorted(set(want_legal) - set(legal))
                extra = sorted(set(legal) - set(want_legal))
                self.report(
                    "legal", "legal", " ".join(want_legal), " ".join(legal), f"missing={missing} extra={extra}"
                )
            ok = False

        status = lines[2][7:]
        want_status = oracle_status(board)
        self.stats["status:" + want_status] += 1
        if status != want_status:
            self.report(
                "status",
                "status",
                want_status,
                status,
                f"halfmove={board.halfmove_clock} rep3={board.is_repetition(3)} "
                f"insufficient={board.is_insufficient_material()}",
            )
            ok = False

        san = lines[3].split()[1:]
        if san != self.sans:
            first = next(
                (i for i, (a, b) in enumerate(zip(san, self.sans)) if a != b), min(len(san), len(self.sans))
            )
            self.report(
                "san",
                "san",
                " ".join(self.sans),
                " ".join(san),
                f"first difference at ply index {first}: expected "
                f"{self.sans[first] if first < len(self.sans) else '(none)'} got "
                f"{san[first] if first < len(san) else '(none)'}",
            )
            ok = False

        # `d`: diagram, fen, key.
        dfen = lines[-2][4:]
        if dfen != fen:
            self.report("d-fen", "d", fen, dfen, "fen line of d differs from the fen command")
            ok = False
        placement = diagram_placement(lines[4:-2])
        if placement != board.board_fen():
            self.report("d-diagram", "d", board.board_fen(), placement if placement else lines[4:-2])
            ok = False
        key = lines[-1][4:].strip()
        if len(key) != 16 or any(c not in "0123456789abcdef" for c in key):
            self.report("d-key-format", "d", "key <16 lowercase hex digits>", lines[-1])
            ok = False
        else:
            self.check_key(position_id(board), key)
        self.last_key = key
        return ok

    def check_key(self, pid, key):
        self.stats["key_checks"] += 1
        known = KEY_BY_POS.get(pid)
        if known is None:
            if len(KEY_BY_POS) < 3_000_000:
                KEY_BY_POS[pid] = key
            other = POS_BY_KEY.get(key)
            if other is not None and other != pid:
                self.report("zobrist-collision", "d", f"distinct keys for '{other}' and '{pid}'", key)
            elif len(POS_BY_KEY) < 3_000_000:
                POS_BY_KEY[key] = pid
            if len(self.key_samples) < 4:
                self.key_samples.append((pid, key))
        elif known != key:
            self.report("zobrist-transposition", "d", known, key, f"same position '{pid}', different keys")

    def check_perft(self):
        board = self.board
        want_fen = board.fen()
        want_legal = oracle_legal(board)
        # Always re-send the position: other checks (FEN reset, children,
        # eval mirror) leave the engine on a different position object.
        ENG.batch([self.pos_cmd()])
        for depth in (1, 2, 3):
            if depth == 3 and py_perft(board, 2) > OPTS.perft_d3_limit:
                self.stats["perft_d3_skipped"] += 1
                break
            cmd = f"perft {depth}" if (self.rng.random() < 0.5) else f"go perft {depth}"
            want = py_divide(board, depth)
            divide, order, total, raw = ENG.perft(cmd)
            self.stats["perft_checks"] += 1
            self.stats["perft_nodes"] += sum(want.values())
            if divide is None:
                self.report("perft-format", cmd, "divide lines, blank line, 'Nodes searched: N'", raw[-6:])
                break
            if divide != want:
                diff = {
                    m: (want.get(m), divide.get(m))
                    for m in sorted(set(want) | set(divide))
                    if want.get(m) != divide.get(m)
                }
                self.report("perft", cmd, sum(want.values()), total, f"per-move (expected, actual): {diff}")
                break
            if total != sum(want.values()):
                self.report("perft-total", cmd, sum(want.values()), total, "divide rows match but the total does not")
            if order != sorted(order):
                self.report("perft-order", cmd, sorted(order), order, "root moves not sorted")
            if depth >= 1 and raw[-2:-1] != [""] and want:
                self.report("perft-format", cmd, "blank line before 'Nodes searched'", raw[-3:])
        # The engine position must be untouched by perft.
        lines = ENG.batch(["fen", "legal"])
        if len(lines) != 2 or lines[0] != "fen " + want_fen or lines[1].split()[1:] != want_legal:
            self.report(
                "perft-side-effect",
                "perft N; fen; legal",
                ["fen " + want_fen, ("legal " + " ".join(want_legal)).strip()],
                lines,
            )

    def check_fen_reset(self):
        """The same position given as a bare FEN (raw ep square, maybe fewer
        fields) must normalise to board.fen(), have the same legal moves and
        the same hash key as the position reached through the move list."""
        board = self.board
        raw = board.fen(en_passant="fen")
        fields = raw.split()
        r = self.rng.random()
        if r < 0.15:
            fields = fields[:4]
        elif r < 0.30:
            fields = fields[:5]
        fen_in = " ".join(fields)
        fresh = chess.Board(fen_in)
        cmd = "position fen " + fen_in
        lines = ENG.batch([cmd, "fen", "legal", "status", "d"])
        self.stats["fen_reset_checks"] += 1
        if any(l.startswith("info") for l in lines) or len(lines) < 5:
            self.report("fen-reset", cmd, "accepted", lines, "engine did not accept python-chess's FEN")
            return
        want = [
            "fen " + fresh.fen(),
            ("legal " + " ".join(oracle_legal(fresh))).strip(),
            "status " + oracle_status(fresh),
        ]
        if lines[:3] != want:
            self.report("fen-reset", cmd + " ; fen ; legal ; status", want, lines[:3])
        key = lines[-1][4:].strip() if lines[-1].startswith("key ") else None
        if key != self.last_key:
            self.report(
                "zobrist-incremental",
                cmd + " ; d",
                self.last_key,
                key,
                "key after `position ... moves ...` differs from the key of the same position set up from its FEN",
            )

    def check_children(self):
        """Appends every legal move in turn and compares san / fen / status /
        legal of the child position (history included)."""
        board = self.board
        moves = list(board.legal_moves)
        if not moves:
            return
        cmds, want = [], []
        for m in moves:
            san = board.san(m)
            board.push(m)
            cmds += [self.pos_cmd([m.uci()]), "san", "fen", "status", "legal"]
            want.append(
                [
                    ("san " + " ".join(self.sans + [san])).strip(),
                    "fen " + board.fen(),
                    "status " + oracle_status(board),
                    ("legal " + " ".join(oracle_legal(board))).strip(),
                ]
            )
            board.pop()
        lines = ENG.batch(cmds)
        self.stats["children_checks"] += 1
        self.stats["children_positions"] += len(moves)
        if len(lines) != 4 * len(moves):
            self.report("children-protocol", "; ".join(cmds[:5]) + " ...", f"{4 * len(moves)} lines", lines[:12])
            return
        for i, m in enumerate(moves):
            got = lines[4 * i : 4 * i + 4]
            for name, w, g in zip(("san", "fen", "status", "legal"), want[i], got):
                if w != g:
                    note = ""
                    if name == "san":
                        note = f"SAN of the last move: expected {w.split()[-1]} got {g.split()[-1] if g.split() else ''}"
                    self.report(
                        "child-" + name,
                        self.pos_cmd([m.uci()]) + " ; " + name,
                        w,
                        g,
                        note,
                    )

    def illegal_candidates(self):
        board = self.board
        rng = self.aux
        legal = oracle_legal(board)
        legal_set = set(legal)
        cands = []
        # Pseudo-legal but illegal (pinned pieces, king into check, ...).
        cands += [m.uci() for m in board.pseudo_legal_moves]
        # Castling attempts in both notations.
        cands += ["e1g1", "e1c1", "e8g8", "e8c8", "e1h1", "e1a1", "e8h8", "e8a8"]
        # Promotion suffix variants.
        for u in rng.sample(legal, min(len(legal), 6)):
            if len(u) == 4:
                cands += [u + rng.choice("qrbn"), u + "k", u + "p", u.upper(), u[2:] + u[:2]]
            else:
                cands += [u[:4], u[:4] + "k", u[:4] + "p", u[:4] + u[4].upper(), u + "q"]
        # Diagonal pawn steps to empty squares (fake en passant) and
        # arbitrary from/to pairs starting on own and enemy pieces.
        for sq in board.pieces(chess.PAWN, board.turn):
            f, r = chess.square_file(sq), chess.square_rank(sq)
            r2 = r + (1 if board.turn else -1)
            for f2 in (f - 1, f + 1):
                if 0 <= f2 <= 7 and 0 <= r2 <= 7:
                    cands.append(chess.SQUARE_NAMES[sq] + chess.square_name(chess.square(f2, r2)))
            if 0 <= r + (2 if board.turn else -2) <= 7:
                cands.append(chess.SQUARE_NAMES[sq] + chess.square_name(chess.square(f, r + (2 if board.turn else -2))))
        occupied = list(chess.SquareSet(board.occupied))
        for _ in range(12):
            a = rng.choice(occupied) if rng.random() < 0.8 else rng.randrange(64)
            b = rng.randrange(64)
            cands.append(chess.SQUARE_NAMES[a] + chess.SQUARE_NAMES[b])
        cands += ["0000", "a1a1", "e2", "e2e4e5", "i2i4", "e9e4", "e2-e4", "e2e", "Nf3", "O-O", "0-0", "--", "e7e8=q"]
        out = []
        for c in cands:
            if c not in legal_set and c not in out and c.split() == [c]:
                out.append(c)
        rng.shuffle(out)
        return out[: OPTS.illegal_per_check], legal

    def check_illegal(self):
        """Tokens that are not legal moves must be refused with exactly
        `info string illegal move <tok>` and must end the move list."""
        board = self.board
        bad_list, legal = self.illegal_candidates()
        want_fen = "fen " + board.fen()
        for bad in bad_list:
            tail = [bad]
            if legal and self.aux.random() < 0.7:
                tail.append(self.aux.choice(legal))  # must NOT be applied
            cmd = self.pos_cmd(tail)
            lines = ENG.batch([cmd, "fen"])
            self.stats["illegal_checks"] += 1
            want = ["info string illegal move " + bad, want_fen]
            if lines != want:
                accepted = len(lines) == 1 and lines[0].startswith("fen ")
                self.report(
                    "illegal-move-accepted" if accepted else "illegal-move-reply",
                    cmd + " ; fen",
                    want,
                    lines,
                    f"'{bad}' is not a legal move for python-chess here",
                )

    @staticmethod
    def parse_info(line):
        """Parses an `info depth ...` line into a dict (None if malformed)."""
        toks = line.split()
        out = {"pv": []}
        i = 1
        try:
            while i < len(toks):
                t = toks[i]
                if t in ("depth", "nodes", "nps", "time", "seldepth", "multipv", "hashfull"):
                    out[t] = int(toks[i + 1])
                    i += 2
                elif t == "score":
                    out["score"] = (toks[i + 1], int(toks[i + 2]))
                    i += 3
                elif t == "pv":
                    out["pv"] = toks[i + 1 :]
                    break
                else:
                    return None
        except (IndexError, ValueError):
            return None
        return out

    @staticmethod
    def strip_timing(lines):
        out = []
        for l in lines:
            toks = l.split()
            keep, skip = [], False
            for t in toks:
                if skip:
                    skip = False
                    continue
                if t in ("nps", "time") and l.startswith("info depth"):
                    skip = True
                    continue
                keep.append(t)
            out.append(" ".join(keep))
        return out

    def check_search(self):
        """bestmove / PV legality, node cap, forced mates (mate 1, mate 2,
        mated in 1 against a brute-force oracle), determinism of two runs."""
        board = self.board
        rng = self.aux
        legal = oracle_legal(board)
        r = rng.random()
        node_cap = None
        want_depth = None
        if r < 0.45:
            # Depth-limited, but with a node cap as a safety net: the
            # baseline's quiescence search has no depth limit and explodes
            # on promotion-rich positions (reported as a note, see below).
            want_depth = rng.choice([1, 2, 2, 3])
            go = f"go depth {want_depth} nodes {OPTS.depth_node_cap}"
        else:
            node_cap = rng.choice([1, 2, 3, 5, 8, 20, 64, 257, 1000, 1024, 1025, 3000, rng.randint(1, 4000)])
            go = f"go nodes {node_cap}"
        cmd = self.pos_cmd() + " ; " + go
        runs = []
        for _ in range(2):
            ENG.batch([self.pos_cmd()])
            runs.append(ENG.go(go))
        self.stats["search_checks"] += 1
        lines = runs[0]
        if self.strip_timing(runs[0]) != self.strip_timing(runs[1]):
            self.report("search-nondeterministic", cmd, self.strip_timing(runs[0])[-3:], self.strip_timing(runs[1])[-3:])
        errors = [l for l in lines if l.startswith("info string") and ("error" in l or "illegal" in l)]
        if errors:
            self.report("search-internal-error", cmd, "no error notes", errors)
        best = lines[-1].split()
        best = best[1] if len(best) >= 2 else ""
        infos = [l for l in lines if l.startswith("info depth")]
        if not infos:
            self.report("search-no-info", cmd, "at least one info line with nodes before bestmove", lines[-4:])
            return
        last_info_idx = max(i for i, l in enumerate(lines) if l.startswith("info"))
        if not lines[last_info_idx].startswith("info depth"):
            self.report("search-last-info", cmd, "the LAST info line before bestmove carries nodes", lines[-3:])
        parsed = [self.parse_info(l) for l in infos]
        if any(p is None or "nodes" not in p or "score" not in p or "depth" not in p for p in parsed):
            self.report("search-info-format", cmd, "info depth D score cp|mate V nodes N nps X time T pv ...", infos[-2:])
            return
        final = parsed[-1]
        nodes = [p["nodes"] for p in parsed]
        if nodes != sorted(nodes):
            self.report("search-nodes-not-monotonic", cmd, "non-decreasing node counts", nodes)
        if node_cap is not None and final["nodes"] > node_cap:
            self.report("search-node-cap", cmd, f"nodes <= {node_cap}", final["nodes"])
        if want_depth is not None and legal:
            if final["nodes"] > OPTS.depth_node_cap:
                self.report("search-node-cap", cmd, f"nodes <= {OPTS.depth_node_cap}", final["nodes"])
            if final["depth"] > want_depth:
                self.report("search-depth", cmd, f"depth <= {want_depth}", infos[-1])
            elif final["depth"] < want_depth:
                if final["nodes"] >= OPTS.depth_node_cap:
                    self.stats["search_depth_not_reached_within_cap"] += 1
                    self.notes.append(
                        (
                            f"depth-limited search did not finish within {OPTS.depth_node_cap} nodes (quiescence explosion)",
                            (board.fen(), go, infos[-1]),
                        )
                    )
                else:
                    self.report("search-depth", cmd, f"depth {want_depth} reached (node cap not hit)", infos[-1])
        kind, value = final["score"]
        if not legal:
            if best not in ("0000", "(none)"):
                self.report("search-bestmove", cmd, "bestmove 0000 (no legal move)", lines[-1])
            if board.is_checkmate() and (kind, value) != ("mate", 0):
                self.report("search-score", cmd, "score mate 0 (side to move is checkmated)", infos[-1])
            if not board.is_checkmate() and kind != "cp":
                self.report("search-score", cmd, "score cp <draw> (stalemate)", infos[-1])
            return
        if best not in legal:
            self.report("search-bestmove", cmd, "a legal move: " + " ".join(legal), lines[-1])
            return
        # Every PV must be a legal line; the final PV starts with bestmove.
        for p, raw in zip(parsed, infos):
            b = board.copy(stack=False)
            for k, u in enumerate(p["pv"]):
                try:
                    mv = chess.Move.from_uci(u)
                except ValueError:
                    mv = None
                if mv is None or mv not in b.legal_moves:
                    self.report("search-pv-illegal", cmd, f"legal PV (move #{k + 1} '{u}' is illegal)", raw)
                    break
                b.push(mv)
        if final["pv"] and final["pv"][0] != best:
            self.report("search-pv-bestmove", cmd, f"final pv starts with bestmove {best}", infos[-1])
        if not final["pv"]:
            self.report("search-pv-empty", cmd, "final info line with a pv", infos[-1])
        # Mate in one (checkmate beats every draw rule, so this is exact).
        mates = []
        for m in board.legal_moves:
            board.push(m)
            if board.is_checkmate():
                mates.append(m.uci())
            board.pop()
        self.stats["search_mate1_positions"] += bool(mates)
        searched_all_root = final["depth"] >= 1
        if mates and searched_all_root:
            if (kind, value) != ("mate", 1) or best not in mates:
                self.report("search-mate1-missed", cmd, f"score mate 1 and bestmove in {mates}", [infos[-1], lines[-1]])
        if (kind, value) == ("mate", 1) and best not in mates:
            self.report("search-mate1-wrong", cmd, f"no mate in one exists (mating moves: {mates})", [infos[-1], lines[-1]])
        if kind == "mate" and value == 0:
            self.report("search-score", cmd, "mate 0 only when the root is checkmated", infos[-1])
        # Forced mates that a full-width search of the requested depth sees
        # exactly: mate 1 (depth >= 1), mated in 1 (depth >= 2), mate 2
        # (depth >= 3). Oracle: brute force under the league's draw rules.
        if want_depth is not None and final["depth"] == want_depth and want_depth >= 2:
            oracle = forced_mate_oracle(board, 2 if want_depth >= 3 else 1)
            self.stats["search_mate_oracle_checks"] += 1
            if oracle is not None:
                self.stats[f"search_mate_oracle:{oracle}"] += 1
            exact = {1: ("mate", 1), 2: ("mate", 2), -1: ("mate", -1)}
            if oracle is not None and (kind, value) != exact[oracle]:
                self.report(
                    "search-mate-missed",
                    cmd,
                    f"score mate {oracle} (brute force with python-chess, league draw rules)",
                    [infos[-1], lines[-1]],
                )
            elif oracle is None and (kind, value) in (("mate", 1), ("mate", -1)) + ((("mate", 2),) if want_depth >= 3 else ()):
                self.report(
                    "search-mate-wrong",
                    cmd,
                    "no such forced mate exists (brute force with python-chess, league draw rules)",
                    [infos[-1], lines[-1]],
                )
        if kind == "mate" and value != 0:
            full = 2 * value - 1 if value > 0 else -2 * value
            pv = final["pv"]
            if len(pv) > full:
                self.report("search-mate-pv", cmd, f"pv of at most {full} plies for mate {value}", infos[-1])
            elif len(pv) == full:
                b = board.copy(stack=False)
                try:
                    for u in pv:
                        b.push_uci(u)
                    if not b.is_checkmate():
                        self.report("search-mate-pv", cmd, f"pv of mate {value} ends in checkmate", infos[-1])
                except ValueError:
                    pass  # reported as search-pv-illegal above

    def check_eval_mirror(self):
        """Static evaluation must not depend on the colour: the mirrored
        position evaluates to the same number for its side to move."""
        board = self.board
        mirror = board.mirror()
        cmds = ["position fen " + board.fen(), "eval", "position fen " + mirror.fen(), "eval", "legal"]
        lines = ENG.batch(cmds)
        self.stats["eval_mirror_checks"] += 1
        ok = len(lines) == 3 and lines[0].startswith("eval ") and lines[1].startswith("eval ")
        if ok:
            try:
                a, b = int(lines[0][5:]), int(lines[1][5:])
            except ValueError:
                ok = False
        if not ok:
            self.report("eval-format", " ; ".join(cmds), "eval <int> twice", lines)
            return
        if a != b:
            self.report("eval-asymmetric", " ; ".join(cmds), f"eval {a} for both", lines[:2], "colour-flipped position evaluates differently")
        # Point of view: a crushing material lead of the side to move must
        # give a positive number (and a crushing deficit a negative one).
        values = {chess.PAWN: 100, chess.KNIGHT: 300, chess.BISHOP: 300, chess.ROOK: 500, chess.QUEEN: 900}
        balance = sum(
            v * (len(board.pieces(pt, board.turn)) - len(board.pieces(pt, not board.turn))) for pt, v in values.items()
        )
        if (balance >= 1500 and a <= 0) or (balance <= -1500 and a >= 0):
            self.report(
                "eval-pov",
                "position fen " + board.fen() + " ; eval",
                f"sign of the side to move's material balance ({balance:+d})",
                lines[0],
            )
        want_legal = ("legal " + " ".join(oracle_legal(mirror))).strip()
        if lines[2] != want_legal:
            self.report("legal", "position fen " + mirror.fen() + " ; legal", want_legal, lines[2], "mirrored position")

    # ----- driver -----

    def play(self):
        board = self.board
        max_plies = int(OPTS.max_plies * STYLES[self.style][4])
        perft_plies = set(self.rng.sample(range(0, 90), OPTS.perft_per_game)) if OPTS.perft_per_game else set()
        perft_done = 0
        self.stats["games"] += 1
        self.stats["kind:" + self.kind] += 1
        self.stats["style:" + self.style] += 1
        for ply in range(max_plies + 1):
            if not self.check_ply():
                # State is consistent enough to go on unless the protocol broke.
                if self.mismatches and self.mismatches[-1]["class"] in ("unexpected-info", "protocol"):
                    break
            if ply in perft_plies:
                self.check_perft()
                perft_done += 1
            if self.rng.random() < OPTS.fen_reset_rate:
                self.check_fen_reset()
            if self.aux.random() < OPTS.children_rate:
                self.check_children()
            if self.aux.random() < OPTS.illegal_rate:
                self.check_illegal()
            if self.aux.random() < OPTS.search_rate or (
                OPTS.search_rate > 0 and not any(board.legal_moves) and self.aux.random() < 0.25
            ):
                self.check_search()
            if self.aux.random() < OPTS.eval_rate:
                self.check_eval_mirror()
            if not any(board.legal_moves):
                self.stats["ended_no_moves"] += 1
                break
            if len(self.mismatches) >= 12:
                break  # one broken game should not flood the report
            move = pick_move(board, self.rng, self.style)
            if board.is_en_passant(move):
                self.stats["mv:en_passant"] += 1
            elif board.is_capture(move):
                self.stats["mv:capture"] += 1
            if board.is_castling(move):
                self.stats["mv:castle"] += 1
            if move.promotion:
                self.stats["mv:promotion" if move.promotion == chess.QUEEN else "mv:underpromotion"] += 1
            san = board.san(move)
            if san.endswith("+"):
                self.stats["mv:check"] += 1
            elif san.endswith("#"):
                self.stats["mv:mate"] += 1
            core = san.rstrip("+#").replace("x", "")
            if core[0] in "NBRQ" and len(core) > 3:
                self.stats["mv:disambiguated"] += 1
                if len(core) > 4:
                    self.stats["mv:disambiguated_file_and_rank"] += 1
            self.sans.append(san)
            self.ucis.append(move.uci())
            board.push(move)
            self.stats["plies"] += 1
        if perft_done < OPTS.perft_per_game and OPTS.perft_per_game:
            self.check_perft()


def run_game(gi):
    global ENG
    game = Game(gi)
    try:
        game.play()
    except EngineError as e:
        game.report("engine-crash-or-hang", "(see position)", "engine alive and answering", str(e))
        try:
            ENG.restart()
        except Exception as e2:  # pragma: no cover
            game.report("engine-restart-failed", "", "", str(e2))
    except Exception as e:  # harness bug: surface it, do not hide it
        import traceback

        game.report("harness-error", "", "", traceback.format_exc())
        try:
            ENG.restart()
        except Exception:
            pass
    return gi, dict(game.stats), game.mismatches, game.key_samples, game.notes


# --------------------------------------------------------------------------
# Engine self-play refereed by python-chess (the league scenario)
# --------------------------------------------------------------------------


def node_allowance(remaining, inc):
    """The brief's baseline rule: remaining/30 + inc*3/4, clamped to
    [1, remaining] (0 when nothing is left)."""
    if remaining <= 0:
        return 0
    return max(1, min(remaining, remaining // 30 + inc * 3 // 4))


def run_selfplay(gi):
    """The engine plays both sides on a node budget; python-chess checks
    every move, FEN and status, the node accounting and (in a second engine
    process) that the whole game is reproduced bit for bit."""
    global ENG
    rng = random.Random(f"{OPTS.seed}/selfplay/{gi}")
    stats = collections.Counter()
    mismatches = []
    slot = gi % 10
    if slot < 7:
        kind, start = "startpos", START_STD
    elif slot < 9:
        kind, start = "tricky", rng.choice(TRICKY_FENS)
    else:
        kind, start = "synthetic", synthetic_fen(rng)[0]
    board = chess.Board(start)
    ucis = []

    def pos_cmd():
        cmd = "position startpos" if kind == "startpos" else "position fen " + start
        return cmd + (" moves " + " ".join(ucis) if ucis else "")

    def report(cls, command, expected, actual, note=""):
        mismatches.append(
            {
                "class": cls,
                "game": gi,
                "kind": "selfplay-" + kind,
                "style": mode,
                "ply": len(ucis),
                "position": pos_cmd(),
                "oracle_fen": board.fen(),
                "command": command,
                "expected": expected,
                "actual": actual,
                "note": note,
            }
        )

    mode = rng.choice(["nodes", "nodeclock", "nodeclock"])
    seed = rng.randrange(2**64)
    draw_score = rng.choice([0, 0, -25, 40])
    options = [
        "setoption name NodeClock value " + ("true" if mode == "nodeclock" else "false"),
        f"setoption name Seed value {seed}",
        f"setoption name DrawScore value {draw_score}",
        "ucinewgame",
    ]
    fixed_nodes = rng.choice([1, 7, 100, 400, 1500, 5000])
    remaining = [rng.choice([3000, 30000, 150000, 600000])] * 2  # index by colour (False/True)
    inc = rng.choice([0, 0, 50, 2000])
    for _ in range(rng.randint(0, 8)):  # random opening plies for variety
        moves = list(board.legal_moves)
        if not moves or oracle_status(board) != "ongoing":
            break
        m = rng.choice(moves)
        ucis.append(m.uci())
        board.push(m)
    transcript = []
    stats["selfplay_games"] += 1
    stats["selfplay_mode:" + mode] += 1
    try:
        info = ENG.batch(options)
        if info:
            report("selfplay-setoption", " ; ".join(options), "no output", info)
        end = "ply-limit"
        while len(ucis) < OPTS.selfplay_plies:
            want_status = oracle_status(board)
            lines = ENG.batch([pos_cmd(), "fen", "status", "legal"])
            want = oracle_triplet(board)
            want = [want[0], want[2], want[1]]
            if lines != want:
                report("selfplay-referee", "fen ; status ; legal", want, lines)
                end = "mismatch"
                break
            if want_status != "ongoing":
                end = want_status
                break
            legal = oracle_legal(board)
            side = board.turn
            if mode == "nodes":
                cap = fixed_nodes
                go = f"go nodes {cap}"
            else:
                if remaining[side] <= 0:
                    end = "budget"
                    break
                cap = node_allowance(remaining[side], inc)
                go = f"go wtime {remaining[True]} btime {remaining[False]} winc {inc} binc {inc}"
            out = ENG.go(go)
            stats["selfplay_moves"] += 1
            transcript.append((pos_cmd(), go, Game.strip_timing(out), cap))
            cmd = pos_cmd() + " ; " + go
            errors = [l for l in out if l.startswith("info string") and "error" in l]
            if errors:
                report("selfplay-internal-error", cmd, "no error notes", errors)
            infos = [l for l in out if l.startswith("info depth")]
            parsed = Game.parse_info(infos[-1]) if infos else None
            best = out[-1].split()[1] if len(out[-1].split()) > 1 else ""
            if parsed is None or "nodes" not in parsed or "score" not in parsed:
                report("selfplay-info", cmd, "a final info line with depth, score and nodes", out[-3:])
                end = "mismatch"
                break
            last_info = [l for l in out if l.startswith("info")][-1]
            if not last_info.startswith("info depth"):
                report("selfplay-last-info", cmd, "the LAST info line before bestmove carries nodes", out[-3:])
            if parsed["nodes"] > cap:
                report("selfplay-node-cap", cmd, f"nodes <= {cap}", infos[-1], f"mode={mode} remaining={remaining[side]} inc={inc}")
            if best not in legal:
                report("selfplay-bestmove", cmd, "a legal move: " + " ".join(legal), out[-1])
                end = "mismatch"
                break
            b = board.copy(stack=False)
            for k, u in enumerate(parsed["pv"]):
                try:
                    mv = chess.Move.from_uci(u)
                except ValueError:
                    mv = None
                if mv is None or mv not in b.legal_moves:
                    report("selfplay-pv-illegal", cmd, f"legal PV (move #{k + 1} '{u}' is illegal)", infos[-1])
                    break
                b.push(mv)
            if parsed["pv"] and parsed["pv"][0] != best:
                report("selfplay-pv-bestmove", cmd, f"pv starts with bestmove {best}", infos[-1])
            mates = [m.uci() for m in mating_moves(board)]
            if mates and parsed["depth"] >= 1 and (parsed["score"] != ("mate", 1) or best not in mates):
                report("selfplay-mate1-missed", cmd, f"score mate 1 and bestmove in {mates}", [infos[-1], out[-1]])
            if parsed["score"] == ("mate", 1) and best not in mates:
                report("selfplay-mate1-wrong", cmd, f"no mate in one exists (mating moves: {mates})", [infos[-1], out[-1]])
            if mode == "nodeclock":
                remaining[side] = remaining[side] - parsed["nodes"] + inc
            ucis.append(best)
            board.push_uci(best)
        stats["selfplay_end:" + end] += 1
        stats["selfplay_plies"] += len(ucis)
        # Reproducibility across processes: replay every search of the game
        # in a second engine process. Node-clock games are replayed either
        # identically or (every other one) as plain `go nodes <allowance>`
        # with NodeClock off, which must give exactly the same search: this
        # pins the allowance to remaining/30 + inc*3/4 clamped to
        # [1, remaining].
        if transcript and gi % OPTS.selfplay_replay_every == 0:
            as_nodes = mode == "nodeclock" and (gi // OPTS.selfplay_replay_every) % 2 == 1
            replay_options = list(options)
            if as_nodes:
                replay_options[0] = "setoption name NodeClock value false"
                stats["selfplay_replays_as_go_nodes"] += 1
            other = Engine(OPTS.engine, timeout=OPTS.timeout)
            try:
                other.batch(replay_options)
                for pos, go, want_lines, cap in transcript:
                    other.batch([pos])
                    if as_nodes:
                        go = f"go nodes {cap}"
                    got = Game.strip_timing(other.go(go))
                    stats["selfplay_replayed_moves"] += 1
                    if got != want_lines:
                        diff = next((i for i, (a, b2) in enumerate(zip(want_lines, got)) if a != b2), min(len(want_lines), len(got)))
                        mismatches.append(
                            {
                                "class": "selfplay-nondeterministic",
                                "game": gi,
                                "kind": "selfplay-" + kind,
                                "style": mode,
                                "ply": 0,
                                "position": pos,
                                "oracle_fen": "-",
                                "command": " ; ".join(replay_options) + " ; " + go,
                                "expected": want_lines[diff : diff + 2],
                                "actual": got[diff : diff + 2],
                                "note": (
                                    "node-clock search replayed as `go nodes <remaining/30 + inc*3/4>` with NodeClock off"
                                    if as_nodes
                                    else "same build, options, position and budget in a second process"
                                )
                                + " (time/nps removed)",
                            }
                        )
                        break
            finally:
                other.close()
    except EngineError as e:
        report("engine-crash-or-hang", "(self-play)", "engine alive and answering", str(e))
        try:
            ENG.restart()
        except Exception:
            pass
    except Exception:
        import traceback

        report("harness-error", "", "", traceback.format_exc())
    finally:
        try:
            ENG.batch(
                [
                    "setoption name NodeClock value false",
                    "setoption name Seed value 0",
                    "setoption name DrawScore value 0",
                    "ucinewgame",
                ]
            )
        except Exception:
            pass
    return gi, dict(stats), mismatches


# --------------------------------------------------------------------------
# Static checks (no random games)
# --------------------------------------------------------------------------


def static_checks(eng):
    """Positions compared exactly as given, without moves: the whole tricky
    list in three spellings (6, 5 and 4 fields) plus perft 1..3."""
    out = []
    n = 0
    for fen in [chess.STARTING_FEN] + TRICKY_FENS:
        for nfields in (6, 5, 4):
            fen_in = " ".join(fen.split()[:nfields])
            board = chess.Board(fen_in)
            cmd = "position fen " + fen_in
            lines = eng.batch([cmd, "fen", "legal", "status", "san"])
            want = [
                "fen " + board.fen(),
                ("legal " + " ".join(oracle_legal(board))).strip(),
                "status " + oracle_status(board),
                "san",
            ]
            n += 1
            if lines != want:
                out.append(
                    {
                        "class": "static",
                        "game": -1,
                        "kind": "tricky",
                        "style": "-",
                        "ply": 0,
                        "position": cmd,
                        "oracle_fen": board.fen(),
                        "command": "fen ; legal ; status ; san",
                        "expected": want,
                        "actual": lines,
                        "note": f"{nfields}-field FEN, python-chess valid={board.is_valid()}",
                    }
                )
        # Every legal move of the position: SAN, FEN and status afterwards.
        board = chess.Board(fen)
        moves = list(board.legal_moves)
        cmds, want = [], []
        for m in moves:
            san = board.san(m)
            board.push(m)
            cmds += [f"position fen {fen} moves {m.uci()}", "san", "fen", "status"]
            want.append(["san " + san, "fen " + board.fen(), "status " + oracle_status(board)])
            board.pop()
        lines = eng.batch(cmds) if cmds else []
        n += len(moves)
        for i, m in enumerate(moves):
            got = lines[3 * i : 3 * i + 3]
            if got != want[i]:
                out.append(
                    {
                        "class": "static-child",
                        "game": -1,
                        "kind": "tricky",
                        "style": "-",
                        "ply": 0,
                        "position": f"position fen {fen} moves {m.uci()}",
                        "oracle_fen": want[i][1][4:],
                        "command": "san ; fen ; status",
                        "expected": want[i],
                        "actual": got,
                        "note": "",
                    }
                )
        board = chess.Board(fen)
        eng.batch(["position fen " + fen])
        for depth in (1, 2, 3):
            want = py_divide(board, depth)
            divide, order, total, raw = eng.perft(f"perft {depth}")
            n += 1
            if divide != want or total != sum(want.values()) or order != sorted(order):
                out.append(
                    {
                        "class": "static-perft",
                        "game": -1,
                        "kind": "tricky",
                        "style": "-",
                        "ply": 0,
                        "position": "position fen " + fen,
                        "oracle_fen": board.fen(),
                        "command": f"perft {depth}",
                        "expected": sum(want.values()),
                        "actual": total if divide is not None else raw[-4:],
                        "note": "",
                    }
                )
    return n, out


def static_mm(cls, position, oracle_fen, command, expected, actual, note=""):
    return {
        "class": cls,
        "game": -1,
        "kind": "static",
        "style": "-",
        "ply": 0,
        "position": position,
        "oracle_fen": oracle_fen,
        "command": command,
        "expected": expected,
        "actual": actual,
        "note": note,
    }


def oracle_triplet(board):
    return [
        "fen " + board.fen(),
        ("legal " + " ".join(oracle_legal(board))).strip(),
        "status " + oracle_status(board),
    ]


def normalised_board(fen):
    """python-chess board for `fen` with the en-passant square dropped when
    it is not a possible one (python-chess itself trusts the FEN field and
    would generate a "capture" of nothing, or of a non-pawn)."""
    board = chess.Board(fen)
    board.ep_square = board._valid_ep_square()
    return board


# Positions python-chess parses but that are not legal chess positions, plus
# syntactically odd spellings. The engine may refuse them (info string) or
# accept them; it must never crash, and when it accepts a position that
# python-chess considers valid it must agree with python-chess.
ODD_FENS = [
    "8/8/8/8/8/8/8/8 w - - 0 1",
    "4k3/8/8/8/8/8/8/8 w - - 0 1",
    "8/8/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/8/4KK2 w - - 0 1",
    "kk6/8/8/8/8/8/8/4K3 b - - 0 1",
    "4k3/4R3/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/3p4/4K3 b - - 0 1",
    "4k2P/8/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/8/p3K3 w - - 0 1",
    "P3k3/8/8/8/8/8/8/4K2p b - - 0 1",
    "4k3/pppppppp/p7/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/P7/PPPPPPPP/4K3 w - - 0 1",
    "qqqqkqqq/qqqqqqqq/q7/8/8/8/8/4K3 b - - 0 1",
    "4k3/8/8/8/8/8/QQQQQQQQ/QQQQKQQQ w - - 0 1",
    "QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQkQQK w - - 0 1",
    "4k3/8/8/8/8/2n1n3/8/3RKR2 w - - 0 1",
    "4k3/8/8/8/8/3n1n2/4r3/4K3 w - - 0 1",
    "4k3/8/8/8/1b5b/8/3n1n2/r3K2r w - - 0 1",
    "R3k2R/3N1N2/8/1B5B/8/8/8/4K3 b - - 0 1",
    "4k3/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/4K3 w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w qkQK - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KKQQkkqq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w HAha - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w AHah - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq",
    "r3k2r/8/8/8/8/8/8/R3K2R w",
    "r3k2r/8/8/8/8/8/8/R3K2R",
    "r3k2r/8/8/8/8/8/8/R3K2R  w   KQkq   -   3   7",
    "\tr3k2r/8/8/8/8/8/8/R3K2R\tw\tKQkq\t-\t3\t7\t",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1 extra",
    "r3k2r/8/8/8/8/8/8/R3K2R W KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - -1 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 -1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - +3 +7",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 0",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - x y",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 1.5 2",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0x10 2",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq e3 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq E6 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq e9 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq -- 0 1",
    "r3k2r/9/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R/8 w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8 w KQkq - 0 1",
    "r3k2r/44/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/71/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/08/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/7/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/ppppppppp/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r//8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K2R/ w KQkq - 0 1",
    "/r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/R3K1xR w KQkq - 0 1",
    "4k3/8/8/3nP3/8/8/8/4K3 w - d6 0 1",
    "4k3/8/8/4P3/8/8/8/4K3 w - d6 0 1",
    "4k3/3p4/8/3pP3/8/8/8/4K3 w - d6 0 1",
    "4k3/8/3n4/3pP3/8/8/8/4K3 w - d6 0 1",
    "4k3/8/8/3pP3/8/8/8/4K3 b - d6 0 1",
    "4k3/8/8/8/3pP3/8/8/4K3 w - e3 0 1",
    "4k3/8/8/8/3pP3/8/8/4K3 b - e6 0 1",
    "4k3/8/8/8/3pP3/8/4N3/4K3 b - e3 0 1",
    "4k3/8/8/8/3pP3/4N3/8/4K3 b - e3 0 1",
    "4k3/8/8/8/3pP3/8/8/4K3 b - e4 0 1",
    "4k3/8/8/8/3pP3/8/8/4K3 b - a1 0 1",
    "4k3/8/8/8/3pP3/8/8/4K3 b - h8 0 1",
]

COUNTER_VALUES = [0, 1, 2, 49, 50, 98, 99, 100, 101, 149, 150, 151, 199, 200, 255, 256, 999, 1000, 9999, 32767, 32768, 65535, 65536, 99999, 100000]
BIG_COUNTERS = [100001, 123456, 2147483647, 2147483648, 4294967295, 4294967296, 9223372036854775807, 18446744073709551616, 10**30]


def reset_and_set(eng, fen):
    """Sends a FEN after resetting to the start position. Returns
    (accepted, notes, fen line)."""
    lines = eng.batch(["position startpos", "position fen " + fen, "fen"])
    notes = [l for l in lines if l.startswith("info")]
    fen_line = lines[-1] if lines and lines[-1].startswith("fen ") else ""
    accepted = not notes and fen_line != "fen " + chess.STARTING_FEN
    if not notes and fen_line == "fen " + chess.STARTING_FEN:
        # Either the start position itself was sent or it was ignored silently.
        # python-chess cannot decide that: it refuses spellings of the start
        # position that the engine tolerates (castling letters in another
        # order, e.g. "QkKq"). So ask the engine again from a different
        # position: an ignored command leaves that one in place.
        other = chess.Board()
        other.push_uci("e2e4")
        again = eng.batch(["position startpos moves e2e4", "position fen " + fen, "fen"])
        silent = not again or again[-1] == "fen " + other.fen()
        accepted = not silent and again[-1] == fen_line and not any(l.startswith("info") for l in again)
    return accepted, notes, fen_line


def smoke(eng, fen, out, cls):
    """Crash / internal-error smoke test of an accepted position."""
    lines = eng.batch(["position fen " + fen, "legal", "status", "san", "eval", "d"])
    _, _, total, raw = eng.perft("perft 2")
    go = eng.go("go nodes 64")
    go += eng.go("go depth 2 nodes 20000")
    bad = [l for l in lines + raw + go if "internal error" in l]
    legal = lines[0].split()[1:] if lines else []
    best = go[-1].split()[1] if len(go[-1].split()) > 1 else ""
    if bad:
        out.append(static_mm(cls, "position fen " + fen, "-", "legal ; status ; san ; eval ; d ; perft 2 ; go nodes 64 ; go depth 2 nodes 20000", "no internal error", bad))
    elif (legal and best not in legal) or (not legal and best not in ("0000", "(none)")):
        out.append(static_mm(cls, "position fen " + fen, "-", "go depth 2 nodes 20000", "bestmove from: " + " ".join(legal), go[-1]))
    return total


def ep_field_checks(eng, rng, n_synthetic):
    """Every square as en-passant field on many positions. The oracle is
    python-chess with the field validated (board._valid_ep_square())."""
    out, n = [], 0
    bases = [chess.STARTING_FEN] + TRICKY_FENS
    while len(bases) < 1 + len(TRICKY_FENS) + n_synthetic:
        fen, valid = synthetic_fen(rng)
        if valid:
            bases.append(fen)
    for base in bases:
        fields = base.split()
        cmds, want, fens = [], [], []
        for sq in chess.SQUARE_NAMES:
            fen = " ".join(fields[:3] + [sq] + fields[4:])
            board = normalised_board(fen)
            cmds += ["position startpos", "position fen " + fen, "fen", "legal", "status", "d", "position fen " + board.fen(), "d"]
            want.append(oracle_triplet(board))
            fens.append(fen)
        lines = eng.batch(cmds)
        # Split the output per FEN: each block ends with the second `key` line.
        blocks, cur, keys = [], [], 0
        for l in lines:
            cur.append(l)
            if l.startswith("key "):
                keys += 1
                if keys == 2:
                    blocks.append(cur)
                    cur, keys = [], 0
        if len(blocks) != 64:
            out.append(static_mm("ep-field-protocol", "position fen " + base, base, "64 ep-field variants", "64 answer blocks", lines[:6]))
            continue
        for fen, w, block in zip(fens, want, blocks):
            n += 1
            keylines = [l for l in block if l.startswith("key ")]
            if block[:3] != w:
                out.append(
                    static_mm(
                        "ep-field",
                        "position fen " + fen,
                        w[0][4:],
                        "fen ; legal ; status",
                        w,
                        block[:3],
                        "en-passant field of the FEN replaced by an arbitrary square; oracle = python-chess with a validated ep square",
                    )
                )
            elif keylines[0] != keylines[1]:
                out.append(
                    static_mm(
                        "ep-field-key",
                        "position fen " + fen,
                        w[0][4:],
                        "d",
                        keylines[1],
                        keylines[0],
                        "hash key differs from the key of the normalised FEN of the same position",
                    )
                )
    return n, out


def counter_checks(eng):
    """Move-counter edge values in the FEN, then one quiet and one zeroing
    move. Values above 100000 are reported as notes (the engine clamps)."""
    out, notes, n = [], collections.Counter(), 0
    bases = [
        "r3k2r/8/8/8/8/8/8/R3K2R w KQkq -",
        "r3k2r/8/8/8/8/8/8/R3K2R b KQkq -",
        "4k3/8/8/8/8/8/4P3/4K2R w K -",
        "7k/5Q2/6K1/8/8/8/8/8 b - -",
        "7k/6Q1/6K1/8/8/8/8/8 b - -",
        "8/8/4k3/8/8/3BK3/8/8 w - -",
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -",
    ]
    for base in bases:
        for hm in COUNTER_VALUES + BIG_COUNTERS:
            for fm in (COUNTER_VALUES if hm in (0, 99, 100, 65535) else [1, 0, 77]) + (BIG_COUNTERS if hm in (0, 100001) else []):
                fen = f"{base} {hm} {fm}"
                board = chess.Board(fen)
                big = hm > 100000 or fm > 100000
                moves = list(board.legal_moves)
                quiet = next((m for m in moves if not board.is_zeroing(m)), None)
                zero = next((m for m in moves if board.is_zeroing(m)), None)
                cmds = ["position startpos", "position fen " + fen, "fen", "legal", "status"]
                want = oracle_triplet(board)
                for m in (quiet, zero):
                    if m is not None:
                        board.push(m)
                        cmds += [f"position fen {fen} moves {m.uci()}", "fen", "status"]
                        want += ["fen " + board.fen(), "status " + oracle_status(board)]
                        board.pop()
                lines = eng.batch(cmds)
                n += 1
                if any("internal error" in l for l in lines):
                    out.append(static_mm("counter-crash", "position fen " + fen, "-", " ; ".join(cmds[2:]), "no internal error", lines))
                elif lines != want:
                    if big:
                        notes["counter above 100000 answered differently from python-chess (engine clamps)"] += 1
                        # Still require sane behaviour: accepted, same board, same legal moves.
                        if len(lines) != len(want) or lines[1] != want[1] or lines[0].split()[:5] != want[0].split()[:5]:
                            out.append(static_mm("counter-big", "position fen " + fen, want[0][4:], " ; ".join(cmds[2:]), want, lines, "beyond the clamp: board / legal moves must still be right"))
                    else:
                        out.append(static_mm("counter", "position fen " + fen, want[0][4:], " ; ".join(cmds[2:]), want, lines))
    return n, out, notes


FUZZ_ALPHABET = "pnbrqkPNBRQK12345678/ wb-KQkqabcdefgh09"


def mutate_fen(rng, fen):
    fields = fen.split()
    op = rng.randrange(12)
    if not fields or len(fen) < 2:
        return fen
    if len(fields) < 4 and op in (4, 5, 6, 7):
        op = rng.choice([1, 2, 3])
    if op == 0:  # replace a character of the board
        b = list(fields[0])
        b[rng.randrange(len(b))] = rng.choice("pnbrqkPNBRQK12345678/")
        fields[0] = "".join(b)
    elif op == 1:  # delete a character anywhere
        i = rng.randrange(len(fen))
        return fen[:i] + fen[i + 1 :]
    elif op == 2:  # insert a character anywhere
        i = rng.randrange(len(fen) + 1)
        return fen[:i] + rng.choice(FUZZ_ALPHABET) + fen[i:]
    elif op == 3:  # replace a character anywhere
        i = rng.randrange(len(fen))
        return fen[:i] + rng.choice(FUZZ_ALPHABET) + fen[i + 1 :]
    elif op == 4:  # flip the side to move
        fields[1] = "b" if fields[1] == "w" else "w"
    elif op == 5:  # random castling field
        k = rng.randint(0, 4)
        fields[2] = "".join(rng.sample("KQkq", k)) or "-"
        if rng.random() < 0.3:
            fields[2] = "".join(rng.choice("KQkqAHah-") for _ in range(rng.randint(1, 5)))
    elif op == 6:  # random en-passant field
        fields[3] = rng.choice(chess.SQUARE_NAMES + ["-", "-", "e", "3", "e33", "z9"])
    elif op == 7 and len(fields) >= 5:  # counters
        vals = ["0", "1", "50", "99", "100", "101", "300", "-1", "+4", "007", "1e3", "x", "4294967296", "99999999999999999999", ""]
        fields[4] = rng.choice(vals)
        if len(fields) >= 6 and rng.random() < 0.5:
            fields[5] = rng.choice(vals)
        fields = [f for f in fields if f != ""]
    elif op == 8:  # drop trailing fields
        fields = fields[: rng.randint(1, len(fields))]
    elif op == 9:  # move one piece to another square (keeps the syntax valid)
        try:
            board = chess.Board(fen)
        except ValueError:
            return fen
        sqs = list(chess.SquareSet(board.occupied))
        if sqs:
            a = rng.choice(sqs)
            piece = board.remove_piece_at(a)
            board.set_piece_at(rng.randrange(64), piece)
        return board.fen(en_passant="fen")
    elif op == 10:  # add a random piece
        try:
            board = chess.Board(fen)
        except ValueError:
            return fen
        board.set_piece_at(rng.randrange(64), chess.Piece(rng.randint(1, 6), rng.random() < 0.5))
        return board.fen(en_passant="fen")
    else:  # swap two ranks / duplicate a field
        ranks = fields[0].split("/")
        if len(ranks) >= 2:
            i, j = rng.sample(range(len(ranks)), 2)
            ranks[i], ranks[j] = ranks[j], ranks[i]
            fields[0] = "/".join(ranks)
        if rng.random() < 0.2:
            fields.insert(rng.randrange(len(fields)), rng.choice(fields))
    return " ".join(fields)


def classify_and_check_fen(eng, fen, out, notes, examples, perft_check):
    """One FEN through both parsers. Returns a short class name."""
    try:
        py = chess.Board(fen)
        py_ok = True
    except ValueError:
        py, py_ok = None, False
    nfields = len(fen.split())
    accepted, info, fen_line = reset_and_set(eng, fen)
    if any("internal error" in l for l in info):
        out.append(static_mm("fen-crash", "position fen " + fen, "-", "position fen", "accepted or 'info string invalid fen'", info))
        return "crash"
    if not accepted and not info:
        out.append(static_mm("fen-silently-ignored", "position fen " + fen, "-", "position fen ; fen", "accepted or an info string note", fen_line))
        return "silent"
    if accepted and info:
        out.append(static_mm("fen-accepted-with-note", "position fen " + fen, "-", "position fen ; fen", "either a note or a new position", info + [fen_line]))
    if not py_ok:
        if accepted:
            notes["engine accepts a FEN that python-chess refuses to parse"] += 1
            examples["tolerated"].append((fen, fen_line))
            smoke(eng, fen, out, "fen-crash")
            return "tolerated"
        return "both-reject"
    valid = py.is_valid()
    if not accepted:
        fields = fen.split()
        if valid and len(fields) >= 3 and any(c not in "KQkq-" for c in fields[2]):
            notes["Shredder-FEN castling letters (python-chess accepts them) refused by the engine"] += 1
            return "rejected"
        if valid and any(not (f.isascii() and f.isdigit()) for f in fields[4:6]):
            notes["counter that only Python's int() accepts (e.g. '+4') refused by the engine"] += 1
            return "rejected"
        if valid and 4 <= nfields <= 6:
            out.append(
                static_mm(
                    "valid-fen-rejected",
                    "position fen " + fen,
                    py.fen(),
                    "position fen",
                    "accepted (python-chess: valid position)",
                    info,
                )
            )
            return "valid-rejected"
        if valid:
            notes[f"valid position with {nfields} FEN field(s) refused (the brief asks for 4 to 6 fields)"] += 1
        else:
            notes["position python-chess parses but calls invalid is refused by the engine"] += 1
            examples["refused-invalid"].append((fen, str(py.status()), info[0] if info else ""))
        return "rejected"
    board = normalised_board(fen)
    lines = eng.batch(["position fen " + fen, "fen", "legal", "status"])
    want = oracle_triplet(board)
    if (board.halfmove_clock > 100000 or board.fullmove_number > 100000) and lines != want:
        # The engine clamps both counters at 100000; everything else must agree.
        notes["counter above 100000 answered differently from python-chess (engine clamps)"] += 1
        clamped = board.copy(stack=False)
        clamped.halfmove_clock = min(board.halfmove_clock, 100000)
        clamped.fullmove_number = min(board.fullmove_number, 100000)
        want = oracle_triplet(clamped)
    if valid or board.is_valid():
        if lines != want:
            out.append(static_mm("valid-fen-differs", "position fen " + fen, want[0][4:], "fen ; legal ; status", want, lines))
        elif perft_check:
            div, order, total, raw = eng.perft("perft 2")
            w = py_perft(board, 2)
            if total != w:
                out.append(static_mm("static-perft", "position fen " + fen, want[0][4:], "perft 2", w, total if total is not None else raw[-3:]))
        smoke(eng, fen, out, "fen-crash")
        return "valid-ok"
    # Accepted although python-chess calls the position invalid.
    notes["engine accepts a position python-chess calls invalid (" + str(py.status()).replace("Status.", "") + ")"] += 1
    if lines != want:
        examples["odd-differs"].append((fen, str(py.status()), want, lines))
        notes["... and answers differently from python-chess there (see examples)"] += 1
    smoke(eng, fen, out, "fen-crash")
    return "odd-accepted"


def fen_checks(eng, rng, n_fuzz):
    out, notes, n = [], collections.Counter(), 0
    examples = collections.defaultdict(list)
    classes = collections.Counter()
    def one(fen, perft_check):
        try:
            classes[classify_and_check_fen(eng, fen, out, notes, examples, perft_check)] += 1
        except EngineError as e:
            out.append(static_mm("engine-crash-or-hang", "position fen " + fen, "-", "fen ; legal ; status ; perft 2 ; go", "engine alive and answering", str(e)))
            classes["crash"] += 1
            eng.restart()

    for fen in ODD_FENS:
        one(fen, True)
        n += 1
    bases = [chess.STARTING_FEN] + TRICKY_FENS
    for _ in range(60):
        bases.append(synthetic_fen(rng)[0])
    for i in range(n_fuzz):
        fen = rng.choice(bases)
        for _ in range(rng.choice([1, 1, 1, 2, 3])):
            fen = mutate_fen(rng, fen)
        if not fen.strip() or not fen.isascii() or "moves" in fen.split():
            continue
        one(fen, i % 4 == 0)
        n += 1
    return n, out, notes, examples, classes


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default=DEFAULT_ENGINE)
    ap.add_argument("--games", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    ap.add_argument("--max-plies", type=int, default=160, help="plies per game (x1.6 for shuffle games)")
    ap.add_argument("--perft-per-game", type=int, default=1, help="positions per game with perft 1..3")
    ap.add_argument("--perft-d3-limit", type=int, default=2500, help="skip depth 3 when perft(2) exceeds this")
    ap.add_argument("--fen-reset-rate", type=float, default=0.08)
    ap.add_argument("--children-rate", type=float, default=0.03, help="per-ply rate of the all-children check")
    ap.add_argument("--illegal-rate", type=float, default=0.04, help="per-ply rate of the illegal-move check")
    ap.add_argument("--illegal-per-check", type=int, default=8)
    ap.add_argument("--search-rate", type=float, default=0.015, help="per-ply rate of the search sanity check")
    ap.add_argument("--eval-rate", type=float, default=0.02, help="per-ply rate of the eval mirror check")
    ap.add_argument("--depth-node-cap", type=int, default=300000, help="node cap added to `go depth D` searches")
    ap.add_argument("--fuzz-fens", type=int, default=4000, help="mutated FENs in the static fuzz")
    ap.add_argument("--selfplay", type=int, default=150, help="engine self-play games refereed by python-chess")
    ap.add_argument("--selfplay-plies", type=int, default=300)
    ap.add_argument("--selfplay-replay-every", type=int, default=3, help="replay every k-th self-play game in a second process")
    ap.add_argument("--no-static", action="store_true", help="skip the static checks")
    ap.add_argument("--timeout", type=float, default=60.0, help="seconds without engine output = hang")
    ap.add_argument("--max-examples", type=int, default=5, help="examples printed per mismatch class")
    ap.add_argument("--json", default=None, help="write every mismatch to this file")
    ap.add_argument("--inject-fault", action="store_true", help="corrupt one expectation (harness self-test)")
    ap.add_argument("--crlf", action="store_true", help="terminate every line sent to the engine with CR LF")
    args = ap.parse_args()
    if args.crlf:
        Engine.eol = "\r\n"

    if not os.path.exists(args.engine):
        print(f"engine binary not found: {args.engine}", file=sys.stderr)
        return 2

    t0 = time.time()
    mismatches = []
    stats = collections.Counter()

    notes = collections.Counter()
    examples = collections.defaultdict(list)
    if not args.no_static:
        srng = random.Random(f"{args.seed}/static")
        eng = Engine(args.engine, timeout=args.timeout)
        try:
            n_static, static_out = static_checks(eng)
            stats["static_checks"] = n_static
            mismatches.extend(static_out)
            n, out = ep_field_checks(eng, srng, 150)
            stats["static_ep_field_checks"] = n
            mismatches.extend(out)
            n, out, nt = counter_checks(eng)
            stats["static_counter_checks"] = n
            mismatches.extend(out)
            notes.update(nt)
            n, out, nt, ex, classes = fen_checks(eng, srng, args.fuzz_fens)
            for k, v in ex.items():
                examples[k].extend(v)
            stats["static_fen_fuzz_checks"] = n
            for k, v in classes.items():
                stats["fuzz:" + k] = v
            mismatches.extend(out)
            notes.update(nt)
        except EngineError as e:
            mismatches.append(static_mm("engine-crash-or-hang", "(static checks)", "-", "-", "engine alive and answering", str(e)))
        finally:
            eng.close()

    key_by_pos = {}
    pos_by_key = {}
    cross = []
    done = 0
    ctx = multiprocessing.get_context("spawn" if os.name == "nt" else "fork")
    with ctx.Pool(args.jobs, initializer=worker_init, initargs=(args,)) as pool:
        for gi, gstats, gmm, samples, gnotes in pool.imap_unordered(run_game, range(args.games), chunksize=4):
            stats.update(gstats)
            mismatches.extend(gmm)
            for title, example in gnotes:
                notes[title] += 1
                examples.setdefault(title, []).append(example)
            for pid, key in samples:
                if key_by_pos.setdefault(pid, key) != key:
                    cross.append((pid, key_by_pos[pid], key))
                if pos_by_key.setdefault(key, pid) != pid:
                    cross.append((pid, pos_by_key[key], key))
            done += 1
            if done % 250 == 0:
                print(
                    f"  ... {done}/{args.games} games, {stats['positions']} positions, "
                    f"{len(mismatches)} mismatches, {time.time() - t0:.0f}s",
                    file=sys.stderr,
                    flush=True,
                )
        for gi, gstats, gmm in pool.imap_unordered(run_selfplay, range(args.selfplay), chunksize=2):
            stats.update(gstats)
            mismatches.extend(gmm)
    for pid, a, b in cross:
        mismatches.append(
            {
                "class": "zobrist-cross-process",
                "game": -1,
                "kind": "-",
                "style": "-",
                "ply": 0,
                "position": "position fen " + pid,
                "oracle_fen": pid,
                "command": "d",
                "expected": a,
                "actual": b,
                "note": "key differs between engine processes (or collides)",
            }
        )

    mismatches.sort(key=lambda m: (m["class"], m["game"], m["ply"]))
    by_class = collections.defaultdict(list)
    for m in mismatches:
        by_class[m["class"]].append(m)

    print(f"difftest: engine={args.engine}")
    print(f"python-chess {chess.__version__}; games={args.games} seed={args.seed} jobs={args.jobs}")
    print(f"elapsed {time.time() - t0:.1f}s")
    print()
    print("coverage:")
    for key in sorted(stats):
        print(f"  {key:28s} {stats[key]}")
    print()
    if not mismatches:
        print("RESULT: no mismatch")
    else:
        print(f"RESULT: {len(mismatches)} mismatches in {len(by_class)} classes")
        for cls in sorted(by_class):
            items = by_class[cls]
            games = len({m["game"] for m in items})
            print(f"\n== class '{cls}': {len(items)} mismatches in {games} games ==")
            for m in items[: args.max_examples]:
                print(f"  game {m['game']} ({m['kind']}, {m['style']}) ply {m['ply']}")
                print(f"    {m['position']}")
                print(f"    oracle fen : {m['oracle_fen']}")
                print(f"    command    : {m['command']}")
                print(f"    expected   : {m['expected']}")
                print(f"    actual     : {m['actual']}")
                if m["note"]:
                    print(f"    note       : {m['note']}")
    if notes:
        print("\nnotes (differences that are NOT counted as mismatches):")
        for k in sorted(notes):
            print(f"  {notes[k]:6d} x {k}")
        for name in sorted(examples):
            print(f"  examples '{name}':")
            for ex in examples[name][: args.max_examples]:
                print(f"    {ex}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "stats": stats,
                    "mismatches": mismatches,
                    "notes": notes,
                    "examples": {k: v[:50] for k, v in examples.items()},
                },
                f,
                indent=1,
            )
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
