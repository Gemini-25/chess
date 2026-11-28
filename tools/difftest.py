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
not depend on --jobs (--jobs 1 keeps a single engine process alive for the
whole run). python-chess is a development-time oracle only.

Usage:
    .venv/bin/python tools/difftest.py [--games N] [--seed S] [--jobs J]
                                       [--engine PATH] [--max-plies P]
                                       [--perft-per-game K] [--json FILE]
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
]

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
                    for nf in rng.sample([f - 1, f + 1], 2):
                        if 0 <= nf <= 7:
                            nsq = chess.square(nf, pawn_rank)
                            if (
                                board.piece_at(nsq) is None
                                and len(board.pieces(chess.PAWN, us)) < 8
                                and chess.popcount(board.occupied_co[us]) < 16
                            ):
                                board.set_piece_at(nsq, chess.Piece(chess.PAWN, us))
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
            self.proc.stdin.write((text + "\n").encode("utf-8"))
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
        """bestmove / PV legality, node cap, mate-in-one, determinism."""
        board = self.board
        rng = self.aux
        legal = oracle_legal(board)
        r = rng.random()
        node_cap = None
        if r < 0.45:
            go = f"go depth {rng.choice([1, 2, 2, 3])}"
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
    return gi, dict(game.stats), game.mismatches, game.key_samples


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
    ap.add_argument("--fuzz-fens", type=int, default=4000, help="mutated FENs in the static fuzz")
    ap.add_argument("--no-static", action="store_true", help="skip the static checks")
    ap.add_argument("--timeout", type=float, default=60.0, help="seconds without engine output = hang")
    ap.add_argument("--max-examples", type=int, default=5, help="examples printed per mismatch class")
    ap.add_argument("--json", default=None, help="write every mismatch to this file")
    ap.add_argument("--inject-fault", action="store_true", help="corrupt one expectation (harness self-test)")
    args = ap.parse_args()

    if not os.path.exists(args.engine):
        print(f"engine binary not found: {args.engine}", file=sys.stderr)
        return 2

    t0 = time.time()
    mismatches = []
    stats = collections.Counter()

    eng = Engine(args.engine, timeout=args.timeout)
    try:
        n_static, static_mm = static_checks(eng)
    finally:
        eng.close()
    stats["static_checks"] = n_static
    mismatches.extend(static_mm)

    key_by_pos = {}
    pos_by_key = {}
    cross = []
    done = 0
    ctx = multiprocessing.get_context("spawn" if os.name == "nt" else "fork")
    with ctx.Pool(args.jobs, initializer=worker_init, initargs=(args,)) as pool:
        for gi, gstats, gmm, samples in pool.imap_unordered(run_game, range(args.games), chunksize=4):
            stats.update(gstats)
            mismatches.extend(gmm)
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
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"stats": stats, "mismatches": mismatches}, f, indent=1)
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
