#!/usr/bin/env python3
"""Hand-picked rule edge cases and perft suites for cec-engine.

This is a verification tool, not part of the product. It drives the release
binary through its UCI extensions (`fen`, `legal`, `status`, `san`, `d`,
`perft`) and checks four things:

1. RULE CASES - an explicit table of positions (FEN + moves) with expected
   results written down by hand: castling legality and castling rights,
   en passant (pins, the double-rank discovery, "only immediately", the ep
   square in FEN output), promotions, stalemate/checkmate corner cases,
   double check, threefold repetition (castling rights / legal en passant
   make positions different), the 50-move rule, insufficient material and
   SAN. Every case is additionally cross-checked against python-chess, and
   the table itself is checked against python-chess so that a wrong
   expectation in the table cannot hide (or fake) an engine defect.

2. HASH KEY CASES - pairs of positions whose Zobrist keys (from `d`) must be
   equal or different.

3. SWEEPS - small systematic families around the hand-picked cases, compared
   with python-chess: every enemy piece on every square around a castling
   position, every king/slider placement around an en-passant capture (pins
   and discoveries), and the insufficient-material table for all small sets
   of minor pieces.

4. PERFT - the six standard Chess Programming Wiki positions at every listed
   depth (including the deepest ones and the start position depth 6 speed
   target), plus additional positions from well-known perft suites (Martin
   Sedlak / Peter Ellis Jones collection, the ROCE "perftsuite.epd", CPW
   mirrored position 4, ...). Each suite position is run at its full depth,
   its colour-flipped mirror must give the same count, and the per-root-move
   split is compared with python-chess at a depth python-chess can do in
   reasonable time (`--oracle-nodes`). `--extra-deep` adds the well-known
   deeper counts (start position depth 7, Kiwipete depth 6, ...; about 22
   billion nodes).

python-chess is a development-time oracle only.

Usage:
    .venv/bin/python tools/rules_cases.py [--engine PATH] [--verbose]
        [--skip-perft] [--skip-deep] [--skip-sweeps] [--extra-deep]
        [--only SUBSTRING] [--oracle-nodes N] [--jobs N]
        [--speed-limit SECONDS]

Exit status: 0 when everything matches, 1 otherwise.
"""

import argparse
import multiprocessing
import os
import queue
import subprocess
import sys
import threading
import time

import chess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = "cec-engine.exe" if os.name == "nt" else "cec-engine"
DEFAULT_ENGINE = os.path.join(ROOT, "engine", "target", "release", EXE)

START = chess.STARTING_FEN
KIWI = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
CASTLE = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"

# A base FEN in the tables must not have any of these python-chess problems
# (the engine rightly refuses such positions).
TABLE_FEN_ERRORS = (
    chess.STATUS_NO_WHITE_KING
    | chess.STATUS_NO_BLACK_KING
    | chess.STATUS_TOO_MANY_KINGS
    | chess.STATUS_PAWNS_ON_BACKRANK
    | chess.STATUS_OPPOSITE_CHECK
)

STATUSES = (
    "ongoing",
    "checkmate",
    "stalemate",
    "draw_insufficient",
    "draw_50move",
    "draw_repetition",
)


# ---------------------------------------------------------------------------
# Engine driver
# ---------------------------------------------------------------------------


class EngineError(Exception):
    pass


class Engine:
    """Talks to one engine process; every read has a timeout."""

    def __init__(self, path, timeout=120.0):
        self.path = path
        self.timeout = timeout
        self.proc = subprocess.Popen(
            [path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self.lines = queue.Queue()
        self.reader = threading.Thread(target=self._pump, daemon=True)
        self.reader.start()

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\r\n"))
        self.lines.put(None)

    def send(self, text):
        try:
            self.proc.stdin.write(text + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise EngineError(f"engine died while sending {text!r}: {exc}")

    def getline(self, timeout=None):
        try:
            line = self.lines.get(timeout=timeout or self.timeout)
        except queue.Empty:
            raise EngineError("timeout waiting for engine output")
        if line is None:
            raise EngineError("engine closed its output")
        return line

    def sync(self):
        """Waits until everything sent so far was handled; returns the lines
        printed meanwhile (for example `info string illegal move ...`)."""
        self.send("isready")
        seen = []
        while True:
            line = self.getline()
            if line == "readyok":
                return seen
            seen.append(line)

    def ask(self, command, keyword=None):
        """Sends an extension command and returns the text after the keyword
        of its one-line reply."""
        keyword = keyword or command.split()[0]
        self.send(command)
        while True:
            line = self.getline()
            if line == keyword:
                return ""
            if line.startswith(keyword + " "):
                return line[len(keyword) + 1 :]

    def position(self, fen, moves=()):
        cmd = "position fen " + fen
        if moves:
            cmd += " moves " + " ".join(moves)
        self.send(cmd)
        return self.sync()

    def snapshot(self, fen):
        """Sets a position and returns (notes, fen, legal, status) with one
        round trip (used by the sweeps)."""
        self.send(f"position fen {fen}\nfen\nlegal\nstatus")
        notes, out = [], {}
        while "status" not in out:
            line = self.getline()
            word, _, rest = line.partition(" ")
            if word in ("fen", "legal", "status"):
                out[word] = rest
            else:
                notes.append(line)
        return notes, out.get("fen"), out.get("legal"), out["status"]

    def key(self):
        self.send("d")
        key = None
        while True:
            line = self.getline()
            if line.startswith("key "):
                key = line[4:].strip()
                break
        return key

    def perft(self, depth, timeout=600.0):
        """Returns (per-move dict, total, seconds)."""
        start = time.perf_counter()
        self.send(f"perft {depth}")
        split = {}
        while True:
            line = self.getline(timeout)
            if line.startswith("Nodes searched:"):
                total = int(line.split(":")[1])
                return split, total, time.perf_counter() - start
            if line.startswith("info string"):
                raise EngineError(f"perft {depth}: {line}")
            if ": " in line:
                move, count = line.split(": ")
                split[move.strip()] = int(count)

    def close(self):
        try:
            self.send("quit")
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


# ---------------------------------------------------------------------------
# python-chess oracle
# ---------------------------------------------------------------------------


def oracle_status(board):
    """Game status with the precedence required by the project brief."""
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
    nodes = 0
    for move in list(board.legal_moves):
        board.push(move)
        nodes += py_perft(board, depth - 1)
        board.pop()
    return nodes


def py_divide(task):
    fen, depth = task
    board = chess.Board(fen)
    out = {}
    for move in list(board.legal_moves):
        board.push(move)
        out[move.uci()] = py_perft(board, depth - 1)
        board.pop()
    return out


# ---------------------------------------------------------------------------
# Rule cases
# ---------------------------------------------------------------------------


def C(name, base, moves="", /, **expect):
    """One rule case. `moves` is a space-separated UCI move list played from
    the FEN `base`. Expectations (all optional, all about the final position):
        has / lacks   moves that must / must not be in `legal`
        legal         the exact `legal` reply (sorted, space separated)
        count         number of legal moves
        fen           exact `fen` reply
        status        exact `status` reply
        san           exact `san` reply (SAN of the whole move list)
        illegal       moves that `position ... moves` must reject here
    """
    allowed = {"has", "lacks", "legal", "count", "fen", "status", "san", "illegal"}
    unknown = set(expect) - allowed
    if unknown:
        raise ValueError(f"case {name}: unknown keys {unknown}")
    return {"name": name, "fen": base, "moves": moves.split(), "expect": expect}


KN = "g1f3 g8f6 f3g1 f6g8 "  # knights out and back: 4 plies, same position
RC = "a1a2 a8a7 a2a1 a7a8 "  # a-rooks out and back (loses the Q/q rights)
EPC = "e8d8 h1g3 d8e8 g3h1 "  # king and knight out and back
EP_BASE = "4k3/8/8/8/1p6/8/P7/4K2N w - - 0 1"
NOEP_BASE = "4k3/8/8/8/8/8/P7/4K2N w - - 0 1"
RANK_BASE = "8/8/8/8/k3p2R/8/3P4/4K3 w - - 0 1"
RANK_CYCLE = "a4a5 e1e2 a5a4 e2e1 "
TEMPO_BASE = "4k3/8/8/8/8/8/8/R3K3 w - - 0 1"
PROMO_W = "8/4P1k1/8/8/8/8/8/4K3 w - - 0 1"
PROMO_WX = "3r2k1/4P3/8/8/8/8/8/4K3 w - - 0 1"
PROMO_B = "8/8/8/8/8/4k3/1p6/R3K3 b Q - 0 1"
FIFTY_99 = "4k3/8/8/8/8/8/8/R3K3 w - - 99 80"
FIFTY_98 = "4k3/8/8/8/8/8/8/R3K3 w - - 98 80"
OPERA = (
    "e2e4 e7e5 g1f3 d7d6 d2d4 c8g4 d4e5 g4f3 d1f3 d6e5 f1c4 g8f6 f3b3 d8e7 "
    "b1c3 c7c6 c1g5 b7b5 c3b5 c6b5 c4b5 b8d7 e1c1 a8d8 d1d7 d8d7 h1d1 e7e6 "
    "b5d7 f6d7 b3b8 d7b8 d1d8"
)
LOYD = (
    "e2e3 a7a5 d1h5 a8a6 h5a5 h7h5 h2h4 a6h6 a5c7 f7f6 c7d7 e8f7 d7b7 d8d3 "
    "b7b8 d3h7 b8c8 f7g6 c8e6"
)

CASES = [
    # ----- castling: availability -----------------------------------------
    C("castle/white-both-available", CASTLE, has="e1g1 e1c1", count=26),
    C("castle/black-both-available", "r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1",
      has="e8g8 e8c8", count=26),
    C("castle/queenside-b1-attacked-is-allowed", "1r2k3/8/8/8/8/8/8/R3K2R w KQ - 0 1",
      has="e1c1 e1g1"),
    C("castle/black-queenside-b8-attacked-is-allowed", "r3k2r/8/8/8/8/8/8/1R2K3 b kq - 0 1",
      has="e8c8 e8g8"),
    C("castle/rook-a1-attacked-is-allowed", "r3k3/8/8/8/8/8/8/R3K2R w KQq - 0 1",
      has="e1c1 e1g1"),
    C("castle/rook-h1-attacked-is-allowed", "4k2r/8/8/8/8/8/8/R3K2R w KQk - 0 1",
      has="e1c1 e1g1"),
    C("castle/out-of-check-illegal", "4r1k1/8/8/8/8/8/8/R3K2R w KQ - 0 1",
      lacks="e1g1 e1c1", illegal="e1g1 e1c1"),
    C("castle/through-f1-illegal", "5rk1/8/8/8/8/8/8/R3K2R w KQ - 0 1",
      has="e1c1", lacks="e1g1", illegal="e1g1"),
    C("castle/through-d1-illegal", "3r2k1/8/8/8/8/8/8/R3K2R w KQ - 0 1",
      has="e1g1", lacks="e1c1", illegal="e1c1"),
    C("castle/into-g1-illegal", "1k4r1/8/8/8/8/8/8/R3K2R w KQ - 0 1",
      has="e1c1", lacks="e1g1", illegal="e1g1"),
    C("castle/into-c1-illegal", "2r3k1/8/8/8/8/8/8/R3K2R w KQ - 0 1",
      has="e1g1", lacks="e1c1", illegal="e1c1"),
    C("castle/black-out-of-check-illegal", "r3k2r/8/8/8/8/8/8/4R1K1 b kq - 0 1",
      lacks="e8g8 e8c8", illegal="e8g8 e8c8"),
    C("castle/black-through-f8-illegal", "r3k2r/8/8/8/8/8/8/5RK1 b kq - 0 1",
      has="e8c8", lacks="e8g8"),
    C("castle/black-through-d8-illegal", "r3k2r/8/8/8/8/8/8/3R2K1 b kq - 0 1",
      has="e8g8", lacks="e8c8"),
    C("castle/black-into-g8-illegal", "r3k2r/8/8/8/8/8/8/1K4R1 b kq - 0 1",
      has="e8c8", lacks="e8g8"),
    C("castle/black-into-c8-illegal", "r3k2r/8/8/8/8/8/8/2R3K1 b kq - 0 1",
      has="e8g8", lacks="e8c8"),
    C("castle/pawn-e2-attacks-d1-and-f1", "4k3/8/8/8/8/8/4p3/R3K2R w KQ - 0 1",
      lacks="e1g1 e1c1"),
    C("castle/pawn-h2-attacks-g1", "4k3/8/8/8/8/8/7p/R3K2R w KQ - 0 1",
      has="e1c1", lacks="e1g1"),
    C("castle/pawn-a2-attacks-only-b1", "4k3/8/8/8/8/8/p7/R3K2R w KQ - 0 1",
      has="e1c1 e1g1"),
    C("castle/pawn-b2-attacks-c1", "4k3/8/8/8/8/8/1p6/R3K2R w KQ - 0 1",
      has="e1g1", lacks="e1c1"),
    C("castle/black-pawn-e7-attacks-d8-and-f8", "r3k2r/4P3/8/8/8/8/8/4K3 b kq - 0 1",
      lacks="e8g8 e8c8"),
    C("castle/black-pawn-a7-attacks-only-b8", "r3k2r/P7/8/8/8/8/8/4K3 b kq - 0 1",
      has="e8g8 e8c8"),
    C("castle/knight-e3-attacks-d1-and-f1", "4k3/8/8/8/8/4n3/8/R3K2R w KQ - 0 1",
      lacks="e1g1 e1c1"),
    C("castle/knight-a3-attacks-only-b1", "4k3/8/8/8/8/n7/8/R3K2R w KQ - 0 1",
      has="e1c1 e1g1"),
    C("castle/enemy-king-g2-covers-f1-g1", "8/8/8/8/8/8/6k1/R3K2R w KQ - 0 1",
      has="e1c1", lacks="e1g1"),
    C("castle/enemy-king-b2-covers-c1", "8/8/8/8/8/8/1k6/R3K2R w KQ - 0 1",
      has="e1g1", lacks="e1c1"),
    C("castle/blocked-on-b1", "4k3/8/8/8/8/8/8/RN2K2R w KQ - 0 1",
      has="e1g1", lacks="e1c1", illegal="e1c1"),
    C("castle/black-blocked-on-g8-by-enemy", "r3k1Nr/8/8/8/8/8/8/4K3 b kq - 0 1",
      has="e8c8", lacks="e8g8"),
    # ----- castling: rights -----------------------------------------------
    C("castle/rights-lost-rook-captured-on-a8", "r3k2r/8/1N6/r7/8/8/8/4K3 w kq - 0 1",
      "b6a8", fen="N3k2r/8/8/r7/8/8/8/4K3 b k - 0 1", has="e8g8", lacks="e8c8"),
    C("castle/rights-stay-lost-when-another-rook-lands-on-a8",
      "r3k2r/8/1N6/r7/8/8/8/4K3 w kq - 0 1", "b6a8 a5a8 e1e2",
      fen="r3k2r/8/8/8/8/8/4K3/8 b k - 1 2", has="e8g8", lacks="e8c8", illegal="e8c8"),
    C("castle/rights-lost-rook-captured-on-h1", "4k3/8/8/8/8/8/6b1/R3K2R b KQ - 0 1",
      "g2h1", fen="4k3/8/8/8/8/8/8/R3K2b w Q - 0 2", has="e1c1", lacks="e1g1",
      illegal="e1g1"),
    C("castle/rights-lost-rook-captured-on-h8-by-bishop", "r3k2r/8/8/8/8/8/1B6/4K3 w kq - 0 1",
      "b2h8", fen="r3k2B/8/8/8/8/8/8/4K3 b q - 0 1", has="e8c8", lacks="e8g8"),
    C("castle/rook-takes-rook-both-sides-lose-the-right", CASTLE, "h1h8",
      fen="r3k2R/8/8/8/8/8/8/R3K3 b Qq - 0 1", legal="e8d7 e8e7 e8f7", san="Rxh8+"),
    C("castle/rook-returned-home-right-stays-lost", CASTLE, "h1h2 h8h7 h2h1 h7h8",
      fen="r3k2r/8/8/8/8/8/8/R3K2R w Qq - 4 3", has="e1c1", lacks="e1g1",
      illegal="e1g1"),
    C("castle/king-returned-home-rights-stay-lost", CASTLE, "e1e2 e8e7 e2e1 e7e8",
      fen="r3k2r/8/8/8/8/8/8/R3K2R w - - 4 3", lacks="e1g1 e1c1", illegal="e1g1 e1c1"),
    C("castle/short-then-long", CASTLE, "e1g1 e8c8",
      fen="2kr3r/8/8/8/8/8/8/R4RK1 w - - 2 2", san="O-O O-O-O"),
    C("castle/long-then-short", CASTLE, "e1c1 e8g8",
      fen="r4rk1/8/8/8/8/8/8/2KR3R w - - 2 2", san="O-O-O O-O"),
    C("castle/short-gives-check", "5k2/8/8/8/8/8/8/4K2R w K - 0 1", "e1g1",
      fen="5k2/8/8/8/8/8/8/5RK1 b - - 1 1", san="O-O+"),
    C("castle/long-gives-check", "3k4/8/8/8/8/8/8/R3K3 w Q - 0 1", "e1c1",
      fen="3k4/8/8/8/8/8/8/2KR4 b - - 1 1", san="O-O-O+"),
    C("castle/long-gives-mate", "2rkr3/2p1p3/8/8/8/8/8/R3K3 w Q - 0 1", "e1c1",
      san="O-O-O#", status="checkmate", legal=""),
    C("castle/no-rights-in-fen-means-no-castling", "r3k2r/8/8/8/8/8/8/R3K2R w - - 0 1",
      lacks="e1g1 e1c1", count=24, illegal="e1g1 e1c1"),
    C("castle/king-takes-rook-on-h1-removes-the-right", "8/8/8/8/8/8/6k1/R3K2R b KQ - 0 1",
      "g2h1", fen="8/8/8/8/8/8/8/R3K2k w Q - 0 2", has="e1c1", lacks="e1g1"),
    C("castle/fen-rights-without-rook-are-dropped", "4k3/8/8/8/8/8/8/4K2R w KQkq - 0 1",
      fen="4k3/8/8/8/8/8/8/4K2R w K - 0 1", has="e1g1", lacks="e1c1"),
    C("castle/fen-rights-with-king-off-home-are-dropped", "4k3/8/8/8/8/8/4K3/R6R w KQ - 0 1",
      fen="4k3/8/8/8/8/8/4K3/R6R w - - 0 1"),
    # ----- en passant -----------------------------------------------------
    C("ep/basic", "4k3/8/8/8/1p6/8/P7/4K3 w - - 0 1", "a2a4",
      fen="4k3/8/8/8/Pp6/8/8/4K3 b - a3 0 1", has="b4a3"),
    C("ep/capture-removes-the-pawn", "4k3/8/8/8/1p6/8/P7/4K3 w - - 0 1", "a2a4 b4a3",
      fen="4k3/8/8/8/8/p7/8/4K3 w - - 0 2", san="a4 bxa3"),
    C("ep/no-capturer-no-ep-square-in-fen", "4k3/8/8/8/8/8/P7/4K3 w - - 0 1", "a2a4",
      fen="4k3/8/8/8/P7/8/8/4K3 b - - 0 1"),
    C("ep/startpos-e4-no-ep-square-in-fen", START, "e2e4",
      fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"),
    C("ep/fen-ep-square-without-capturer-is-dropped",
      "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1",
      fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"),
    C("ep/fen-ep-square-with-legal-capture-is-kept", "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1",
      fen="4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", has="e5d6"),
    C("ep/fen-black-ep-square-with-legal-capture-is-kept", "4k3/8/8/8/3pP3/8/8/4K3 b - e3 0 1",
      fen="4k3/8/8/8/3pP3/8/8/4K3 b - e3 0 1", has="d4e3"),
    C("ep/only-immediately", "4k3/8/8/8/1p6/8/P7/4K3 w - - 0 1", "a2a4 e8e7 e1e2",
      fen="8/4k3/8/8/Pp6/8/4K3/8 b - - 2 2", lacks="b4a3", illegal="b4a3"),
    C("ep/single-step-is-not-ep", "4k3/8/3p4/4P3/8/8/8/4K3 b - - 0 1", "d6d5",
      fen="4k3/8/8/3pP3/8/8/8/4K3 w - - 0 2", lacks="e5d6", illegal="e5d6"),
    C("ep/capturer-pinned-on-file", "4r1k1/3p4/8/4P3/8/8/8/4K3 b - - 0 1", "d7d5",
      fen="4r1k1/8/8/3pP3/8/8/8/4K3 w - - 0 2", has="e5e6", lacks="e5d6",
      illegal="e5d6"),
    C("ep/capturer-pinned-on-diagonal-capture-leaves-the-line",
      "6kb/3p4/8/4P3/8/8/8/K7 b - - 0 1", "d7d5",
      fen="6kb/8/8/3pP3/8/8/8/K7 w - - 0 2", legal="a1a2 a1b1 a1b2", illegal="e5d6"),
    C("ep/capturer-pinned-on-diagonal-capture-stays-on-the-line",
      "6kb/5p2/8/4P3/8/8/8/K7 b - - 0 1", "f7f5",
      fen="6kb/8/8/4Pp2/8/8/8/K7 w - f6 0 2", has="e5f6", lacks="e5e6"),
    C("ep/capturer-pinned-on-other-diagonal-capture-stays-on-the-line",
      "1b4k1/3p4/8/4P3/8/8/7K/8 b - - 0 1", "d7d5",
      fen="1b4k1/8/8/3pP3/8/8/7K/8 w - d6 0 2", has="e5d6", lacks="e5e6"),
    C("ep/double-rank-discovery-black-capturer", RANK_BASE, "d2d4",
      fen="8/8/8/8/k2Pp2R/8/8/4K3 b - - 0 1", has="e4e3", lacks="e4d3", illegal="e4d3"),
    C("ep/double-rank-discovery-white-capturer", "4k3/2p5/8/KP5r/8/8/8/8 b - - 0 1", "c7c5",
      fen="4k3/8/8/KPp4r/8/8/8/8 w - - 0 2", has="b5b6", lacks="b5c6", illegal="b5c6"),
    C("ep/double-rank-discovery-by-queen", "8/8/8/8/k3p2Q/8/3P4/4K3 w - - 0 1", "d2d4",
      fen="8/8/8/8/k2Pp2Q/8/8/4K3 b - - 0 1", lacks="e4d3"),
    C("ep/double-rank-discovery-king-on-the-other-side", "8/8/8/8/R2p3k/8/4P3/4K3 w - - 0 1",
      "e2e4", fen="8/8/8/8/R2pP2k/8/8/4K3 b - - 0 1", lacks="d4e3", illegal="d4e3"),
    C("ep/double-rank-third-piece-blocks-so-ep-is-legal", "8/8/8/8/k3p1NR/8/3P4/4K3 w - - 0 1",
      "d2d4", fen="8/8/8/8/k2Pp1NR/8/8/4K3 b - d3 0 1", has="e4d3"),
    C("ep/double-rank-bishop-is-no-rank-attacker", "8/8/8/8/k3p2B/8/3P4/4K3 w - - 0 1",
      "d2d4", fen="8/8/8/8/k2Pp2B/8/8/4K3 b - d3 0 1", has="e4d3"),
    C("ep/two-capturers-one-pinned", "4r1k1/3p4/8/2P1P3/8/8/8/4K3 b - - 0 1", "d7d5",
      fen="4r1k1/8/8/2PpP3/8/8/8/4K3 w - d6 0 2", has="c5d6", lacks="e5d6",
      illegal="e5d6"),
    C("ep/two-capturers-both-legal", "6k1/3p4/8/2P1P3/8/8/8/4K3 b - - 0 1", "d7d5",
      fen="6k1/8/8/2PpP3/8/8/8/4K3 w - d6 0 2", has="c5d6 e5d6"),
    C("ep/capture-resolves-check-by-the-pushed-pawn", "4k3/3p4/8/2P5/4K3/8/8/8 b - - 0 1",
      "d7d5", fen="4k3/8/8/2Pp4/4K3/8/8/8 w - d6 0 2", has="c5d6", san="d5+"),
    C("ep/only-legal-move-is-the-ep-capture", "8/p4p2/8/4P1k1/4Kb2/7r/8/3q4 b - - 0 1",
      "f7f5", legal="e5f6", status="ongoing", san="f5+"),
    C("ep/discovered-check-is-not-answered-by-ep", "3b2k1/4p3/8/5P2/7K/8/8/8 b - - 0 1",
      "e7e5", fen="3b2k1/8/8/4pP2/7K/8/8/8 w - - 0 2",
      legal="f5f6 h4g3 h4g4 h4h3 h4h5", illegal="f5e6", san="e5+"),
    C("ep/fen-only-captured-pawn-shields-the-king", "4k3/1b6/8/3pP3/8/8/8/7K w - d6 0 1",
      fen="4k3/1b6/8/3pP3/8/8/8/7K w - - 0 1", lacks="e5d6", illegal="e5d6"),
    C("ep/capture-gives-check", "8/2kp4/8/4P3/8/8/8/4K3 b - - 0 1", "d7d5 e5d6",
      fen="8/2k5/3P4/8/8/8/8/4K3 b - - 0 2", san="d5 exd6+"),
    C("ep/capture-discovers-check-on-the-file", "4k3/3p4/8/4P3/8/8/8/4RK2 b - - 0 1",
      "d7d5 e5d6", san="d5 exd6+"),
    C("ep/removing-the-captured-pawn-discovers-check", "6k1/3p4/8/2P5/8/8/B7/4K3 b - - 0 1",
      "d7d5 c5d6", san="d5 cxd6+"),
    C("ep/capture-gives-mate", "8/3p1Q2/6K1/2P5/8/4b3/k7/2Q5 b - - 0 1", "d7d5 c5d6",
      san="d5 cxd6#", status="checkmate", legal=""),
    C("ep/stalemate-because-the-ep-capture-is-illegal",
      "1R6/8/2N5/8/k3p2R/4K3/1P1P4/8 w - - 0 1", "d2d4",
      fen="1R6/8/2N5/8/k2Pp2R/4K3/1P6/8 b - - 0 1", legal="", status="stalemate"),
    # ----- promotions -----------------------------------------------------
    C("promo/four-choices", PROMO_W, has="e7e8q e7e8r e7e8b e7e8n", count=9,
      illegal="e7e8 e7e8k e7e8p"),
    C("promo/knight-with-check", PROMO_W, "e7e8n",
      fen="4N3/6k1/8/8/8/8/8/4K3 b - - 0 1", san="e8=N+", status="draw_insufficient"),
    C("promo/queen-without-check", PROMO_W, "e7e8q", san="e8=Q", status="ongoing"),
    C("promo/rook", PROMO_W, "e7e8r", san="e8=R", fen="4R3/6k1/8/8/8/8/8/4K3 b - - 0 1"),
    C("promo/bishop", PROMO_W, "e7e8b", san="e8=B", status="draw_insufficient"),
    C("promo/capture-to-knight", PROMO_WX, "e7d8n",
      fen="3N2k1/8/8/8/8/8/8/4K3 b - - 0 1", san="exd8=N", status="draw_insufficient"),
    C("promo/capture-to-bishop", PROMO_WX, "e7d8b", san="exd8=B",
      status="draw_insufficient"),
    C("promo/capture-to-rook-with-check", PROMO_WX, "e7d8r", san="exd8=R+"),
    C("promo/capture-to-queen-with-check", PROMO_WX, "e7d8q", san="exd8=Q+"),
    C("promo/push-to-queen-with-check", PROMO_WX, "e7e8q", san="e8=Q+",
      legal="d8e8 g8g7 g8h7"),
    C("promo/knight-mate", "6nb/5Ppk/7p/8/8/8/8/K7 w - - 0 1", "f7f8n",
      san="f8=N#", status="checkmate", legal=""),
    C("promo/knight-mate-queen-would-not-even-check", "6nb/5Ppk/7p/8/8/8/8/K7 w - - 0 1",
      "f7f8q", san="f8=Q", status="ongoing"),
    C("promo/capture-knight-with-queen-check", "6nb/5Ppk/7p/8/8/8/8/K7 w - - 0 1",
      "f7g8q", san="fxg8=Q+", legal="h7g6 h7g8"),
    C("promo/queen-stalemates", "8/5P1k/5K2/8/8/8/8/8 w - - 0 1", "f7f8q",
      san="f8=Q", status="stalemate", legal=""),
    C("promo/rook-instead-avoids-stalemate", "8/5P1k/5K2/8/8/8/8/8 w - - 0 1", "f7f8r",
      san="f8=R", status="ongoing", legal="h7h6"),
    C("promo/black-capture-to-queen-mates-and-removes-the-right", PROMO_B, "b2a1q",
      fen="8/8/8/8/8/4k3/8/q3K3 w - - 0 2", san="bxa1=Q#", status="checkmate"),
    C("promo/black-capture-to-rook-mates", PROMO_B, "b2a1r", san="bxa1=R#",
      status="checkmate"),
    C("promo/black-capture-to-bishop", PROMO_B, "b2a1b", san="bxa1=B",
      status="draw_insufficient"),
    C("promo/black-capture-to-knight", PROMO_B, "b2a1n", san="bxa1=N",
      status="draw_insufficient"),
    C("promo/black-push-to-queen-check-no-castling-out", PROMO_B, "b2b1q",
      fen="8/8/8/8/8/4k3/8/Rq2K3 w Q - 0 2", san="b1=Q+", legal="a1b1"),
    # ----- checkmate / stalemate ------------------------------------------
    C("mate/queen-f7-is-stalemate", "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1",
      status="stalemate", legal=""),
    C("mate/queen-g7-is-checkmate", "7k/6Q1/6K1/8/8/8/8/8 b - - 0 1",
      status="checkmate", legal=""),
    C("mate/loyd-stalemate-fen", "5bnr/4p1pq/4Qpkr/7p/7P/4P3/PPPP1PP1/RNB1KBNR b KQ - 2 10",
      status="stalemate", legal=""),
    C("mate/loyd-stalemate-game", START, LOYD,
      fen="5bnr/4p1pq/4Qpkr/7p/7P/4P3/PPPP1PP1/RNB1KBNR b KQ - 2 10",
      san="e3 a5 Qh5 Ra6 Qxa5 h5 h4 Rah6 Qxc7 f6 Qxd7+ Kf7 Qxb7 Qd3 Qxb8 Qh7 Qxc8 Kg6 Qe6",
      status="stalemate"),
    C("mate/pinned-bishop-cannot-move-stalemate", "8/8/8/8/8/7k/8/r5BK w - - 0 1",
      status="stalemate", legal=""),
    C("mate/same-without-the-bishop-is-checkmate", "8/8/8/8/8/7k/8/r6K w - - 0 1",
      status="checkmate", legal=""),
    C("mate/back-rank", "6k1/5ppp/8/8/8/8/8/R3K2R w KQ - 0 1", "a1a8",
      san="Ra8#", status="checkmate"),
    C("mate/back-rank-with-interposition-is-only-check", "6k1/5ppp/8/8/8/8/1r6/R3K2R w KQ - 0 1",
      "a1a8", san="Ra8+", status="ongoing", legal="b2b8"),
    C("mate/smothered", "6rk/6pp/8/6N1/8/8/8/4K3 w - - 0 1", "g5f7",
      san="Nf7#", status="checkmate"),
    C("mate/only-defender-is-pinned", "7b/8/8/7r/8/1k6/1N6/K7 b - - 0 1", "h5h1",
      san="Rh1#", status="checkmate", legal=""),
    C("mate/same-without-the-pin-is-only-check", "8/8/8/7r/8/1k6/1N6/K7 b - - 0 1", "h5h1",
      san="Rh1+", status="ongoing", legal="b2d1"),
    C("mate/fools-mate", START, "f2f3 e7e5 g2g4 d8h4", san="f3 e5 g4 Qh4#",
      status="checkmate", legal=""),
    C("mate/scholars-mate", START, "e2e4 e7e5 d1h5 b8c6 f1c4 g8f6 h5f7",
      san="e4 e5 Qh5 Nc6 Bc4 Nf6 Qxf7#", status="checkmate"),
    C("mate/opera-game", START, OPERA,
      fen="1n1Rkb1r/p4ppp/4q3/4p1B1/4P3/8/PPP2PPP/2K5 b k - 1 17",
      san="e4 e5 Nf3 d6 d4 Bg4 dxe5 Bxf3 Qxf3 dxe5 Bc4 Nf6 Qb3 Qe7 Nc3 c6 Bg5 b5 "
          "Nxb5 cxb5 Bxb5+ Nbd7 O-O-O Rd8 Rxd7 Rxd7 Rd1 Qe6 Bxd7+ Nxd7 Qb8+ Nxb8 Rd8#",
      status="checkmate", legal=""),
    # ----- checks ---------------------------------------------------------
    C("check/double-check-only-king-moves", "4k3/6b1/8/r7/4N3/8/8/4R1K1 w - - 0 1", "e4f6",
      legal="e8d8 e8f7 e8f8", san="Nf6+", illegal="g7f6 a5e5"),
    C("check/double-check-mate", "3qkb2/5p2/8/8/4N3/8/8/4R1K1 w - - 0 1", "e4f6",
      san="Nf6#", status="checkmate", legal=""),
    C("check/single-check-block-or-move", "4k3/8/8/8/1b6/8/8/R2QK3 w Q - 0 1",
      legal="d1d2 e1e2 e1f1 e1f2"),
    C("check/king-cannot-step-back-along-the-checking-ray", "4k3/8/8/8/8/8/4r3/R3K3 w Q - 0 1",
      legal="e1d1 e1e2 e1f1"),
    # ----- threefold repetition ------------------------------------------
    C("rep/startpos-second-occurrence", START, KN, status="ongoing"),
    C("rep/startpos-7-plies", START, KN + "g1f3 g8f6 f3g1", status="ongoing"),
    C("rep/startpos-third-occurrence", START, KN * 2, status="draw_repetition",
      fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 8 5"),
    C("rep/startpos-fourth-occurrence", START, KN * 3, status="draw_repetition"),
    C("rep/non-consecutive-routes", START, KN + "b1c3 b8c6 c3b1 c6b8",
      status="draw_repetition"),
    C("rep/pawn-move-restarts-the-count", START, KN + "e2e4 e7e5 " + KN, status="ongoing"),
    C("rep/pawn-move-then-three-occurrences", START, KN + "e2e4 e7e5 " + KN * 2,
      status="draw_repetition"),
    C("rep/castling-rights-differ-8-plies-is-not-a-draw", CASTLE, RC * 2,
      fen="r3k2r/8/8/8/8/8/8/R3K2R w Kk - 8 5", status="ongoing"),
    C("rep/castling-rights-differ-9-plies-is-not-a-draw", CASTLE, RC * 2 + "a1a2",
      status="ongoing"),
    C("rep/castling-rights-differ-10-plies-is-a-draw", CASTLE, RC * 2 + "a1a2 a8a7",
      status="draw_repetition"),
    C("rep/legal-ep-at-first-occurrence-9-plies-is-not-a-draw", EP_BASE, "a2a4 " + EPC * 2,
      fen="4k3/8/8/8/Pp6/8/8/4K2N b - - 8 5", status="ongoing"),
    C("rep/legal-ep-at-first-occurrence-10-plies-is-a-draw", EP_BASE,
      "a2a4 " + EPC * 2 + "e8d8", status="draw_repetition"),
    C("rep/fen-base-with-legal-ep-8-plies-is-not-a-draw",
      "4k3/8/8/8/Pp6/8/8/4K2N b - a3 0 1", EPC * 2, status="ongoing"),
    C("rep/fen-base-with-pseudo-ep-field-8-plies-is-a-draw",
      "4k3/8/8/8/P7/8/8/4K2N b - a3 0 1", EPC * 2, status="draw_repetition"),
    C("rep/double-push-without-capturer-counts-5-plies", NOEP_BASE, "a2a4 " + EPC,
      status="ongoing"),
    C("rep/double-push-without-capturer-counts-9-plies", NOEP_BASE, "a2a4 " + EPC * 2,
      status="draw_repetition"),
    C("rep/double-push-with-illegal-ep-counts-5-plies", RANK_BASE, "d2d4 " + RANK_CYCLE,
      status="ongoing"),
    C("rep/double-push-with-illegal-ep-counts-9-plies", RANK_BASE, "d2d4 " + RANK_CYCLE * 2,
      fen="8/8/8/8/k2Pp2R/8/8/4K3 b - - 8 5", status="draw_repetition"),
    C("rep/side-to-move-differs-9-plies-is-not-a-draw", TEMPO_BASE,
      "a1a2 e8d8 a2a3 d8e8 a3a1 e8d8 a1a2 d8e8 a2a1", status="ongoing"),
    C("rep/side-to-move-differs-13-plies-is-a-draw", TEMPO_BASE,
      "a1a2 e8d8 a2a3 d8e8 a3a1 e8d8 a1a2 d8e8 a2a1 e8d8 a1a2 d8e8 a2a1",
      status="draw_repetition"),
    # ----- 50-move rule ---------------------------------------------------
    C("fifty/clock-99-is-ongoing", FIFTY_99, status="ongoing"),
    C("fifty/clock-reaches-100", FIFTY_99, "a1a2",
      fen="4k3/8/8/8/8/8/R7/4K3 b - - 100 80", status="draw_50move"),
    C("fifty/fen-clock-100", "4k3/8/8/8/8/8/8/R3K3 w - - 100 80", status="draw_50move"),
    C("fifty/fen-clock-150", "4k3/8/8/8/8/8/8/R3K3 w - - 150 100", status="draw_50move"),
    C("fifty/98-plus-one-is-ongoing", FIFTY_98, "a1a2", status="ongoing"),
    C("fifty/98-plus-two-is-a-draw", FIFTY_98, "a1a2 e8e7", status="draw_50move"),
    C("fifty/mate-on-the-100th-halfmove-wins", "7k/8/6K1/8/8/8/8/R7 w - - 99 80", "a1a8",
      fen="R6k/8/6K1/8/8/8/8/8 b - - 100 80", san="Ra8#", status="checkmate"),
    C("fifty/fen-mate-with-clock-100", "R6k/8/6K1/8/8/8/8/8 b - - 100 80",
      status="checkmate"),
    C("fifty/stalemate-on-the-100th-halfmove", "7k/8/6K1/8/8/8/8/5Q2 w - - 99 80", "f1f7",
      status="stalemate"),
    C("fifty/pawn-move-resets", "4k3/8/8/8/8/8/P7/R3K3 w - - 99 80", "a2a3",
      fen="4k3/8/8/8/8/P7/8/R3K3 b - - 0 80", status="ongoing"),
    C("fifty/capture-resets", "4k3/8/8/8/8/8/r7/R3K3 w - - 99 80", "a1a2",
      fen="4k3/8/8/8/8/8/R7/4K3 b - - 0 80", status="ongoing"),
    C("fifty/castling-does-not-reset", "4k3/8/8/8/8/8/8/R3K2R w KQ - 99 80", "e1g1",
      fen="4k3/8/8/8/8/8/8/R4RK1 b - - 100 80", status="draw_50move"),
    C("fifty/insufficient-material-comes-first", "4k3/8/8/8/8/8/8/4K3 w - - 100 80",
      status="draw_insufficient"),
    C("fifty/50-move-comes-before-repetition", "4k3/8/8/8/8/8/8/R3K3 w - - 92 80",
      "a1a2 e8d8 a2a1 d8e8 " * 2, fen="4k3/8/8/8/8/8/8/R3K3 w - - 100 84",
      status="draw_50move"),
    C("fifty/repetition-just-before-the-clock", "4k3/8/8/8/8/8/8/R3K3 w - - 91 80",
      "a1a2 e8d8 a2a1 d8e8 " * 2, status="draw_repetition"),
    # ----- insufficient material -----------------------------------------
    C("insuff/K-v-K", "4k3/8/8/8/8/8/8/4K3 w - - 0 1", status="draw_insufficient"),
    C("insuff/KN-v-K", "4k3/8/8/8/8/8/8/4KN2 w - - 0 1", status="draw_insufficient"),
    C("insuff/K-v-KN", "4kn2/8/8/8/8/8/8/4K3 w - - 0 1", status="draw_insufficient"),
    C("insuff/KB-v-K", "4k3/8/8/8/8/8/8/4KB2 w - - 0 1", status="draw_insufficient"),
    C("insuff/K-v-KB", "4kb2/8/8/8/8/8/8/4K3 b - - 0 1", status="draw_insufficient"),
    C("insuff/KB-v-KB-same-colour", "4kb2/8/8/8/8/8/8/2B1K3 w - - 0 1",
      status="draw_insufficient"),
    C("insuff/KB-v-KB-opposite-colours", "4k1b1/8/8/8/8/8/8/2B1K3 w - - 0 1",
      status="ongoing"),
    C("insuff/KBB-v-K-same-colour", "4k3/8/8/8/8/4B3/8/2B1K3 w - - 0 1",
      status="draw_insufficient"),
    C("insuff/KBBB-v-K-same-colour", "4k3/8/8/8/8/4B3/3B4/2B1K3 w - - 0 1",
      status="draw_insufficient"),
    C("insuff/KBB-v-KBB-all-same-colour", "4kb2/8/5b2/8/8/4B3/8/2B1K3 w - - 0 1",
      status="draw_insufficient"),
    C("insuff/KBB-v-K-opposite-colours", "4k3/8/8/8/8/8/8/2B1KB2 w - - 0 1",
      status="ongoing"),
    C("insuff/KNN-v-K-is-not-insufficient", "4k3/8/8/8/8/8/8/3NKN2 w - - 0 1",
      status="ongoing"),
    C("insuff/KN-v-KN", "4kn2/8/8/8/8/8/8/4KN2 w - - 0 1", status="ongoing"),
    C("insuff/KB-v-KN", "4kn2/8/8/8/8/8/8/4KB2 w - - 0 1", status="ongoing"),
    C("insuff/KBN-v-K", "4k3/8/8/8/8/8/8/3BKN2 w - - 0 1", status="ongoing"),
    C("insuff/KP-v-K", "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1", status="ongoing"),
    C("insuff/KR-v-K", "4k3/8/8/8/8/8/8/4K2R w - - 0 1", status="ongoing"),
    C("insuff/KQ-v-K", "4k3/8/8/8/8/8/8/3QK3 w - - 0 1", status="ongoing"),
    C("insuff/after-capturing-the-last-piece", "4k3/8/8/8/8/8/8/3rK3 w - - 0 1", "e1d1",
      fen="4k3/8/8/8/8/8/8/3K4 b - - 0 1", san="Kxd1", status="draw_insufficient"),
    C("insuff/stalemate-comes-first", "k7/2B5/1K6/8/8/8/8/8 b - - 0 1",
      status="stalemate", legal=""),
    # ----- SAN ------------------------------------------------------------
    C("san/file-disambiguation-b", "4k3/8/8/8/8/5N2/8/1N2K3 w - - 0 1", "b1d2", san="Nbd2"),
    C("san/file-disambiguation-f", "4k3/8/8/8/8/5N2/8/1N2K3 w - - 0 1", "f3d2", san="Nfd2"),
    C("san/rank-disambiguation-1", "4k3/8/8/R7/8/8/8/R3K3 w - - 0 1", "a1a3", san="R1a3"),
    C("san/rank-disambiguation-5", "4k3/8/8/R7/8/8/8/R3K3 w - - 0 1", "a5a3", san="R5a3"),
    C("san/file-and-rank-disambiguation", "8/K7/8/k7/4Q2Q/8/8/7Q w - - 0 1", "h4e1",
      san="Qh4e1+"),
    C("san/three-queens-file-is-enough", "8/K7/8/k7/4Q2Q/8/8/7Q w - - 0 1", "e4e1",
      san="Qee1+"),
    C("san/three-queens-rank-is-enough", "8/K7/8/k7/4Q2Q/8/8/7Q w - - 0 1", "h1e1",
      san="Q1e1+"),
    C("san/three-knights-file-and-rank", "4k3/8/8/4N3/8/8/8/K3N1N1 w - - 0 1", "e1f3",
      san="Ne1f3"),
    C("san/three-knights-file", "4k3/8/8/4N3/8/8/8/K3N1N1 w - - 0 1", "g1f3", san="Ngf3"),
    C("san/three-knights-rank", "4k3/8/8/4N3/8/8/8/K3N1N1 w - - 0 1", "e5f3", san="N5f3"),
    C("san/pinned-knight-causes-no-disambiguation", "4k3/8/8/8/8/r4N1K/8/1N6 w - - 0 1",
      "b1d2", san="Nd2"),
    C("san/blocked-rook-causes-no-disambiguation", "4k3/8/8/8/8/8/8/R3K2R w - - 0 1",
      "a1d1", san="Rd1"),
    C("san/enemy-knight-causes-no-disambiguation", "4k3/8/8/8/8/1n3N2/8/4K3 w - - 0 1",
      "f3d2", san="Nd2"),
    C("san/capture-with-file-disambiguation", "4k3/8/8/8/8/8/4K3/R2n3R w - - 0 1", "a1d1",
      san="Raxd1"),
    C("san/bishops-of-the-same-colour", "4k3/8/8/8/8/8/8/B1B1K3 w - - 0 1", "a1b2",
      san="Bab2"),
    C("san/pawn-capture", START, "e2e4 d7d5 e4d5", san="e4 d5 exd5"),
    C("san/kiwipete-castle-and-captures", KIWI, "e1g1 b4c3 e5f7 e8g8 f7h6",
      san="O-O bxc3 Nxf7 O-O Nh6+"),
    C("san/kiwipete-long-castle-both", KIWI, "e1c1 e8c8", san="O-O-O O-O-O"),
    C("legal/record-218-moves-position", "R6R/3Q4/1Q4Q1/4Q3/2Q4Q/Q4Q2/pp1Q4/kBNN1KB1 w - - 0 1",
      count=218, status="ongoing"),
    C("san/record-218-moves-position-queen-capture-mates",
      "R6R/3Q4/1Q4Q1/4Q3/2Q4Q/Q4Q2/pp1Q4/kBNN1KB1 w - - 0 1", "b6b2",
      san="Qbxb2#", status="checkmate"),
    # ----- FEN tolerance / round trips -----------------------------------
    C("fen/four-fields", "4k3/8/8/8/8/8/8/4K2R w K -", fen="4k3/8/8/8/8/8/8/4K2R w K - 0 1"),
    C("fen/five-fields", "4k3/8/8/8/8/8/8/4K2R w K - 7",
      fen="4k3/8/8/8/8/8/8/4K2R w K - 7 1"),
    C("fen/startpos-round-trip", START, fen=START, count=20),
    C("fen/kiwipete-round-trip", KIWI, fen=KIWI, count=48),
]

# (name, (fen, moves), (fen, moves), keys must be equal?)
KEY_CASES = [
    ("key/knights-out-and-back-equals-startpos", (START, KN), (START, ""), True),
    ("key/transposition-by-move-order", (START, "e2e4 e7e5 g1f3"), (START, "g1f3 e7e5 e2e4"),
     True),
    ("key/castling-rights-are-part-of-the-key", (CASTLE, RC), (CASTLE, ""), False),
    ("key/legal-ep-is-part-of-the-key", (EP_BASE, "a2a4"), (EP_BASE, "a2a4 " + EPC), False),
    ("key/double-push-without-capturer-is-not", (NOEP_BASE, "a2a4"),
     (NOEP_BASE, "a2a4 " + EPC), True),
    ("key/double-push-with-illegal-ep-is-not", (RANK_BASE, "d2d4"),
     (RANK_BASE, "d2d4 " + RANK_CYCLE), True),
    ("key/side-to-move-is-part-of-the-key", (TEMPO_BASE, ""),
     (TEMPO_BASE, "a1a2 e8d8 a2a3 d8e8 a3a1"), False),
    ("key/fen-ep-field-without-capturer-is-ignored",
     ("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1", ""),
     ("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", ""), True),
    ("key/fen-ep-field-with-illegal-capture-is-ignored",
     ("8/8/8/8/k2Pp2R/8/8/4K3 b - d3 0 1", ""), ("8/8/8/8/k2Pp2R/8/8/4K3 b - - 0 1", ""),
     True),
    ("key/move-counters-are-not-part-of-the-key", ("4k3/8/8/8/8/8/8/R3K3 w - - 0 1", ""),
     ("4k3/8/8/8/8/8/8/R3K3 w - - 57 93", ""), True),
    ("key/fen-rights-without-rook-are-ignored", ("4k3/8/8/8/8/8/8/4K2R w KQkq - 0 1", ""),
     ("4k3/8/8/8/8/8/8/4K2R w K - 0 1", ""), True),
]


# ---------------------------------------------------------------------------
# perft tables
# ---------------------------------------------------------------------------

# The six standard Chess Programming Wiki positions (project brief, part B).
STANDARD = [
    ("std-1 startpos", START, [20, 400, 8902, 197281, 4865609, 119060324]),
    ("std-2 kiwipete", KIWI, [48, 2039, 97862, 4085603, 193690690]),
    ("std-3", "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
     [14, 191, 2812, 43238, 674624, 11030083]),
    ("std-4", "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
     [6, 264, 9467, 422333, 15833292]),
    ("std-5", "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
     [44, 1486, 62379, 2103487, 89941194]),
    ("std-6", "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
     [46, 2079, 89890, 3894594, 164075551]),
]

# Well-known deeper counts for the standard positions (`--extra-deep`).
EXTRA_DEEP = [
    ("std-1 startpos", START, 7, 3195901860),
    ("std-2 kiwipete", KIWI, 6, 8031647685),
    ("std-3", "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1", 7, 178633661),
    ("std-3", "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1", 8, 3009794393),
    ("std-4", "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1", 6,
     706045033),
    ("std-6", "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10", 6,
     6923051137),
]

# Additional positions: (source tag, FEN, depth, expected nodes).
#   sedlak = Martin Sedlak's collection as published by Peter Ellis Jones
#   roce   = "perftsuite.epd" distributed with ROCE (and many other engines)
#   cpw    = Chess Programming Wiki "Perft Results"
#   misc   = other widely quoted positions (TalkChess)
SUITE = [
    ("sedlak", "r6r/1b2k1bq/8/8/7B/8/8/R3K2R b KQ - 3 2", 1, 8),
    ("sedlak", "8/8/8/2k5/2pP4/8/B7/4K3 b - d3 0 3", 1, 8),
    ("sedlak", "r1bqkbnr/pppppppp/n7/8/8/P7/1PPPPPPP/RNBQKBNR w KQkq - 2 2", 1, 19),
    ("sedlak", "r3k2r/p1pp1pb1/bn2Qnp1/2qPN3/1p2P3/2N5/PPPBBPPP/R3K2R b KQkq - 3 2", 1, 5),
    ("sedlak", "2kr3r/p1ppqpb1/bn2Qnp1/3PN3/1p2P3/2N5/PPPBBPPP/R3K2R b KQ - 3 2", 1, 44),
    ("sedlak", "rnb2k1r/pp1Pbppp/2p5/q7/2B5/8/PPPQNnPP/RNB1K2R w KQ - 3 9", 1, 39),
    ("sedlak", "2r5/3pk3/8/2P5/8/2K5/8/8 w - - 5 4", 1, 9),
    ("sedlak", "3k4/3p4/8/K1P4r/8/8/8/8 b - - 0 1", 6, 1134888),
    ("sedlak", "8/8/4k3/8/2p5/8/B2P2K1/8 w - - 0 1", 6, 1015133),
    ("sedlak", "8/8/1k6/2b5/2pP4/8/5K2/8 b - d3 0 1", 6, 1440467),
    ("sedlak", "5k2/8/8/8/8/8/8/4K2R w K - 0 1", 6, 661072),
    ("sedlak", "3k4/8/8/8/8/8/8/R3K3 w Q - 0 1", 6, 803711),
    ("sedlak", "r3k2r/1b4bq/8/8/8/8/7B/R3K2R w KQkq - 0 1", 4, 1274206),
    ("sedlak", "r3k2r/8/3Q4/8/8/5q2/8/R3K2R b KQkq - 0 1", 4, 1720476),
    ("sedlak", "2K2r2/4P3/8/8/8/8/8/3k4 w - - 0 1", 6, 3821001),
    ("sedlak", "8/8/1P2K3/8/2n5/1q6/8/5k2 b - - 0 1", 5, 1004658),
    ("sedlak", "4k3/1P6/8/8/8/8/K7/8 w - - 0 1", 6, 217342),
    ("sedlak", "8/P1k5/K7/8/8/8/8/8 w - - 0 1", 6, 92683),
    ("sedlak", "K1k5/8/P7/8/8/8/8/8 w - - 0 1", 6, 2217),
    ("sedlak", "8/k1P5/8/1K6/8/8/8/8 w - - 0 1", 7, 567584),
    ("sedlak", "8/8/2k5/5q2/5n2/8/5K2/8 b - - 0 1", 4, 23527),
    ("roce", "4k3/8/8/8/8/8/8/4K2R w K - 0 1", 6, 764643),
    ("roce", "4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", 6, 846648),
    ("roce", "4k2r/8/8/8/8/8/8/4K3 w k - 0 1", 6, 899442),
    ("roce", "r3k3/8/8/8/8/8/8/4K3 w q - 0 1", 6, 1001523),
    ("roce", "4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1", 6, 2788982),
    ("roce", "r3k2r/8/8/8/8/8/8/4K3 w kq - 0 1", 6, 3517770),
    ("roce", "8/8/8/8/8/8/6k1/4K2R w K - 0 1", 6, 185867),
    ("roce", "8/8/8/8/8/8/1k6/R3K3 w Q - 0 1", 6, 413018),
    ("roce", "4k2r/6K1/8/8/8/8/8/8 w k - 0 1", 6, 179869),
    ("roce", "r3k3/1K6/8/8/8/8/8/8 w q - 0 1", 6, 367724),
    ("roce", "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", 6, 179862938),
    ("roce", "r3k2r/8/8/8/8/8/8/1R2K2R w Kkq - 0 1", 5, 8153719),
    ("roce", "r3k2r/8/8/8/8/8/8/2R1K2R w Kkq - 0 1", 5, 7736373),
    ("roce", "r3k2r/8/8/8/8/8/8/R3K1R1 w Qkq - 0 1", 5, 7878456),
    ("roce", "1r2k2r/8/8/8/8/8/8/R3K2R w KQk - 0 1", 5, 8198901),
    ("roce", "2r1k2r/8/8/8/8/8/8/R3K2R w KQk - 0 1", 5, 7710115),
    ("roce", "r3k1r1/8/8/8/8/8/8/R3K2R w KQq - 0 1", 5, 7848606),
    ("roce", "8/1n4N1/2k5/8/8/5K2/1N4n1/8 w - - 0 1", 6, 8107539),
    ("roce", "8/1k6/8/5N2/8/4n3/8/2K5 w - - 0 1", 6, 2594412),
    ("roce", "8/8/4k3/3Nn3/3nN3/4K3/8/8 w - - 0 1", 6, 19870403),
    ("roce", "K7/8/2n5/1n6/8/8/8/k6N w - - 0 1", 6, 588695),
    ("roce", "k7/8/2N5/1N6/8/8/8/K6n w - - 0 1", 6, 688780),
    ("roce", "B6b/8/8/8/2K5/4k3/8/b6B w - - 0 1", 6, 22823890),
    ("roce", "8/8/1B6/7b/7k/8/2B1b3/7K w - - 0 1", 6, 28861171),
    ("roce", "k7/B7/1B6/1B6/8/8/8/K6b w - - 0 1", 6, 7881673),
    ("roce", "K7/b7/1b6/1b6/8/8/8/k6B w - - 0 1", 6, 7382896),
    ("roce", "7k/RR6/8/8/8/8/rr6/7K w - - 0 1", 6, 44956585),
    ("roce", "R6r/8/8/2K5/5k2/8/8/r6R w - - 0 1", 5, 20506480),
    ("roce", "6kq/8/8/8/8/8/8/7K w - - 0 1", 6, 391507),
    ("roce", "K7/8/8/3Q4/4q3/8/8/7k w - - 0 1", 6, 3370175),
    ("roce", "8/8/8/8/8/K7/P7/k7 w - - 0 1", 6, 6249),
    ("roce", "K7/p7/k7/8/8/8/8/8 w - - 0 1", 6, 2343),
    ("roce", "8/2k1p3/3pP3/3P2K1/8/8/8/8 w - - 0 1", 6, 34834),
    ("roce", "8/8/3k4/3p4/8/3P4/3K4/8 w - - 0 1", 6, 158065),
    ("roce", "8/Pk6/8/8/8/8/6Kp/8 w - - 0 1", 6, 1030499),
    ("roce", "n1n5/1Pk5/8/8/8/8/5Kp1/5N1N w - - 0 1", 6, 37665329),
    ("roce", "8/PPPk4/8/8/8/8/4Kppp/8 w - - 0 1", 6, 28859283),
    ("roce", "n1n5/PPPk4/8/8/8/8/4Kppp/5N1N w - - 0 1", 6, 71179139),
    ("cpw", "r2q1rk1/pP1p2pp/Q4n2/bbp1p3/Np6/1B3NBn/pPPP1PPP/R3K2R b KQ - 0 1", 5, 15833292),
    ("misc", "rnbqkb1r/ppppp1pp/7n/4Pp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", 5, 11139762),
    ("misc", "8/5bk1/8/2Pp4/8/1K6/8/8 w - d6 0 1", 6, 824064),
    ("misc", "8/5k2/8/2Pp4/2B5/1K6/8/8 w - d6 0 1", 6, 1440467),
    ("misc", "1k6/1b6/8/8/7R/8/8/4K2R b K - 0 1", 5, 1063513),
]


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


class Report:
    def __init__(self, verbose):
        self.verbose = verbose
        self.checks = 0
        self.failures = []  # engine defects
        self.table_issues = []  # expectation in this file disagrees with python-chess

    def ok(self, text):
        self.checks += 1
        if self.verbose:
            print("  ok    " + text)

    def fail(self, case, what, expected, actual, repro):
        self.checks += 1
        self.failures.append((case, what, expected, actual, repro))
        print(f"  FAIL  {case}: {what}")
        print(f"        expected: {expected}")
        print(f"        actual:   {actual}")
        print(f"        repro:    {repro}")

    def table(self, case, what, table_value, oracle_value):
        self.table_issues.append((case, what, table_value, oracle_value))
        print(f"  TABLE {case}: {what}: table says {table_value!r}, "
              f"python-chess says {oracle_value!r}")

    def check(self, case, what, expected, actual, repro):
        if expected == actual:
            self.ok(f"{case}: {what}")
            return True
        self.fail(case, what, expected, actual, repro)
        return False


def repro_text(fen, moves, command):
    cmd = "position fen " + fen
    if moves:
        cmd += " moves " + " ".join(moves)
    return f"{cmd} ; {command}"


# ---------------------------------------------------------------------------
# Running the rule cases
# ---------------------------------------------------------------------------


def run_rule_case(eng, case, rep):
    name, fen, moves, expect = case["name"], case["fen"], case["moves"], case["expect"]

    # Oracle: replay with python-chess (the table's position must be one
    # that can occur and its moves must be legal).
    board = chess.Board(fen)
    broken = board.status() & TABLE_FEN_ERRORS
    if broken:
        rep.table(name, "base FEN", fen, repr(broken))
        return
    oracle_san = []
    for uci in moves:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            rep.table(name, "move list", uci, "illegal in " + board.fen())
            return
        oracle_san.append(board.san(move))
        board.push(move)
    o_fen = board.fen()
    o_legal = oracle_legal(board)
    o_status = oracle_status(board)
    o_san = " ".join(oracle_san)

    notes = eng.position(fen, moves)
    if notes:
        rep.fail(name, "unexpected output for the position command", "(nothing)",
                 " | ".join(notes), repro_text(fen, moves, ""))
    e_fen = eng.ask("fen")
    e_legal = eng.ask("legal")
    e_status = eng.ask("status")
    e_san = eng.ask("san")
    e_key = eng.key()
    legal_list = e_legal.split()

    # 1. python-chess cross-check.
    rep.check(name, "fen vs python-chess", o_fen, e_fen, repro_text(fen, moves, "fen"))
    rep.check(name, "legal vs python-chess", " ".join(o_legal), e_legal,
              repro_text(fen, moves, "legal"))
    rep.check(name, "status vs python-chess", o_status, e_status,
              repro_text(fen, moves, "status"))
    rep.check(name, "san vs python-chess", o_san, e_san, repro_text(fen, moves, "san"))

    # 2. Explicit expectations (and the table against the oracle).
    if "fen" in expect:
        if expect["fen"] != o_fen:
            rep.table(name, "fen", expect["fen"], o_fen)
        rep.check(name, "fen (table)", expect["fen"], e_fen, repro_text(fen, moves, "fen"))
    if "legal" in expect:
        if expect["legal"] != " ".join(o_legal):
            rep.table(name, "legal", expect["legal"], " ".join(o_legal))
        rep.check(name, "legal (table)", expect["legal"], e_legal,
                  repro_text(fen, moves, "legal"))
    if "count" in expect:
        if expect["count"] != len(o_legal):
            rep.table(name, "count", expect["count"], len(o_legal))
        rep.check(name, "number of legal moves (table)", expect["count"], len(legal_list),
                  repro_text(fen, moves, "legal"))
    for uci in expect.get("has", "").split():
        if uci not in o_legal:
            rep.table(name, "has", uci, "not legal")
        rep.check(name, f"{uci} is legal (table)", True, uci in legal_list,
                  repro_text(fen, moves, "legal"))
    for uci in expect.get("lacks", "").split():
        if uci in o_legal:
            rep.table(name, "lacks", uci, "legal")
        rep.check(name, f"{uci} is not legal (table)", False, uci in legal_list,
                  repro_text(fen, moves, "legal"))
    if "status" in expect:
        if expect["status"] not in STATUSES:
            rep.table(name, "status keyword", expect["status"], STATUSES)
        if expect["status"] != o_status:
            rep.table(name, "status", expect["status"], o_status)
        rep.check(name, "status (table)", expect["status"], e_status,
                  repro_text(fen, moves, "status"))
    if "san" in expect:
        if expect["san"] != o_san:
            rep.table(name, "san", expect["san"], o_san)
        rep.check(name, "san (table)", expect["san"], e_san, repro_text(fen, moves, "san"))

    # 3. Moves that the position command must reject in this position.
    for uci in expect.get("illegal", "").split():
        try:
            if chess.Move.from_uci(uci) in board.legal_moves:
                rep.table(name, "illegal", uci, "legal")
        except ValueError:
            pass
        notes = eng.position(fen, moves + [uci])
        rep.check(name, f"position rejects {uci}", [f"info string illegal move {uci}"], notes,
                  repro_text(fen, moves + [uci], ""))
        rep.check(name, f"position unchanged after rejected {uci}", e_fen, eng.ask("fen"),
                  repro_text(fen, moves + [uci], "fen"))

    # 4. FEN round trip: the engine's own FEN, given back without history,
    #    must describe the same position (same key, same moves), and its
    #    status must be the history-free status.
    notes = eng.position(e_fen)
    if notes:
        rep.fail(name, "engine rejects its own FEN", "(nothing)", " | ".join(notes),
                 "position fen " + e_fen)
        return
    rep.check(name, "fen round trip", e_fen, eng.ask("fen"), f"position fen {e_fen} ; fen")
    rep.check(name, "legal after round trip", e_legal, eng.ask("legal"),
              f"position fen {e_fen} ; legal")
    rep.check(name, "hash key: incremental == from FEN", e_key, eng.key(),
              repro_text(fen, moves, "d") + f"  versus  position fen {e_fen} ; d")
    try:
        plain = oracle_status(chess.Board(e_fen))
    except ValueError:
        plain = None
    if plain is not None:
        rep.check(name, "status without history vs python-chess", plain, eng.ask("status"),
                  f"position fen {e_fen} ; status")


def run_key_cases(eng, rep, only):
    for name, (fen_a, moves_a), (fen_b, moves_b), equal in KEY_CASES:
        if only and only not in name:
            continue
        eng.position(fen_a, moves_a.split())
        key_a = eng.key()
        eng.position(fen_b, moves_b.split())
        key_b = eng.key()
        # Table sanity through python-chess transposition keys.
        ba = chess.Board(fen_a)
        for m in moves_a.split():
            ba.push_uci(m)
        bb = chess.Board(fen_b)
        for m in moves_b.split():
            bb.push_uci(m)
        o_equal = ba._transposition_key() == bb._transposition_key()
        if o_equal != equal:
            rep.table(name, "keys equal", equal, o_equal)
        repro = (repro_text(fen_a, moves_a.split(), "d") + "  versus  "
                 + repro_text(fen_b, moves_b.split(), "d"))
        rep.check(name, "keys equal" if equal else "keys differ", equal, key_a == key_b,
                  repro + f"  (keys {key_a} / {key_b})")


# ---------------------------------------------------------------------------
# Sweeps: systematic families compared with python-chess
# ---------------------------------------------------------------------------


def sweep_check(eng, rep, name, board, stats):
    """Compares fen / legal / status of one python-chess board."""
    fen = board.fen(en_passant="fen")
    notes, e_fen, e_legal, e_status = eng.snapshot(fen)
    stats[0] += 1
    problems = []
    if notes:
        problems.append(("output", "(nothing)", " | ".join(notes)))
    else:
        if e_fen != board.fen():
            problems.append(("fen", board.fen(), e_fen))
        o_legal = " ".join(oracle_legal(board))
        if e_legal != o_legal:
            problems.append(("legal", o_legal, e_legal))
        if e_status != oracle_status(board):
            problems.append(("status", oracle_status(board), e_status))
    for what, expected, actual in problems:
        stats[1] += 1
        if stats[1] <= 10:  # do not flood the output
            rep.fail(name, what + " vs python-chess", expected, actual,
                     f"position fen {fen} ; {what}")
        else:
            rep.failures.append((name, what, expected, actual, f"position fen {fen}"))


def sweep_castling(eng, rep):
    """Every enemy piece on every empty square around a full castling setup."""
    stats = [0, 0]
    for turn in (chess.WHITE, chess.BLACK):
        base = chess.Board(CASTLE)
        base.turn = turn
        for sq in chess.SQUARES:
            if base.piece_at(sq):
                continue
            for pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
                if pt == chess.PAWN and chess.square_rank(sq) in (0, 7):
                    continue
                board = base.copy()
                board.set_piece_at(sq, chess.Piece(pt, not turn))
                if not board.is_valid():
                    continue
                sweep_check(eng, rep, "sweep/castling", board, stats)
    return stats


def sweep_en_passant(eng, rep):
    """White pawn(s) next to a black pawn that just made a double step; the
    white king and one black slider visit every square. Also the mirrored
    (black captures) version of every position."""
    stats = [0, 0]
    layouts = [
        # (white pawns, black pawn, ep square, black king squares)
        ([chess.E5], chess.D5, chess.D6, [chess.G8, chess.A1]),
        ([chess.C5, chess.E5], chess.D5, chess.D6, [chess.G8, chess.A1]),
        ([chess.B5], chess.A5, chess.A6, [chess.G8]),
        ([chess.G5], chess.H5, chess.H6, [chess.B8]),
    ]
    for white_pawns, black_pawn, ep, black_kings in layouts:
        for bk in black_kings:
            for wk in chess.SQUARES:
                for sq in chess.SQUARES:
                    for pt in (chess.BISHOP, chess.ROOK, chess.QUEEN):
                        board = chess.Board(None)
                        for wp in white_pawns:
                            board.set_piece_at(wp, chess.Piece(chess.PAWN, chess.WHITE))
                        board.set_piece_at(black_pawn, chess.Piece(chess.PAWN, chess.BLACK))
                        fixed = set(white_pawns) | {black_pawn, ep, ep + 8, bk}
                        if wk in fixed or sq in fixed or wk == sq:
                            continue
                        board.set_piece_at(bk, chess.Piece(chess.KING, chess.BLACK))
                        board.set_piece_at(wk, chess.Piece(chess.KING, chess.WHITE))
                        board.set_piece_at(sq, chess.Piece(pt, chess.BLACK))
                        board.turn = chess.WHITE
                        board.ep_square = ep
                        if not board.is_valid():
                            continue
                        sweep_check(eng, rep, "sweep/en-passant", board, stats)
                        if pt != chess.QUEEN:
                            mirrored = chess.Board(board.mirror().fen(en_passant="fen"))
                            sweep_check(eng, rep, "sweep/en-passant-mirrored", mirrored, stats)
    return stats


def sweep_insufficient(eng, rep):
    """All sets of up to three minor pieces (knight, light bishop, dark
    bishop) distributed over both sides, kings on e1/e8."""
    stats = [0, 0]
    # Squares per kind and colour; all far away from both kings' neighbourhood
    # so that no position is a check, a stalemate or a mate.
    squares = {
        ("N", chess.WHITE): [chess.A3, chess.B3, chess.C3],
        ("L", chess.WHITE): [chess.A4, chess.C4, chess.E4],  # light squares
        ("D", chess.WHITE): [chess.B4, chess.D4, chess.F4],  # dark squares
        ("N", chess.BLACK): [chess.A6, chess.B6, chess.C6],
        ("L", chess.BLACK): [chess.B5, chess.D5, chess.F5],  # light squares
        ("D", chess.BLACK): [chess.A5, chess.C5, chess.E5],  # dark squares
    }
    kinds = [(k, c) for k in "NLD" for c in (chess.WHITE, chess.BLACK)]

    def multisets(n, start=0):
        if n == 0:
            yield []
            return
        for i in range(start, len(kinds)):
            for rest in multisets(n - 1, i):
                yield [kinds[i]] + rest

    for size in range(0, 4):
        for combo in multisets(size):
            board = chess.Board("4k3/8/8/8/8/8/8/4K3 w - - 0 1")
            used = {}
            for kind, colour in combo:
                index = used.get((kind, colour), 0)
                used[(kind, colour)] = index + 1
                pt = chess.KNIGHT if kind == "N" else chess.BISHOP
                board.set_piece_at(squares[(kind, colour)][index], chess.Piece(pt, colour))
            for turn in (chess.WHITE, chess.BLACK):
                board.turn = turn
                if board.is_valid():
                    sweep_check(eng, rep, "sweep/insufficient", board.copy(), stats)
    return stats


def run_sweeps(eng, rep):
    print("== sweeps (python-chess comparison) ==")
    for label, func in (("castling", sweep_castling), ("en passant", sweep_en_passant),
                        ("insufficient material", sweep_insufficient)):
        start = time.perf_counter()
        positions, mismatches = func(eng, rep)
        rep.checks += positions
        print(f"  {label}: {positions} positions, {mismatches} mismatches, "
              f"{time.perf_counter() - start:.1f}s")


# ---------------------------------------------------------------------------
# Running perft
# ---------------------------------------------------------------------------


def run_perft_format(eng, rep):
    """Output format of `perft N` / `go perft N` (raw lines)."""
    def raw(command):
        eng.send(command)
        lines = []
        while True:
            line = eng.getline()
            lines.append(line)
            if line.startswith("Nodes searched:"):
                return lines

    eng.position(KIWI)
    lines = raw("perft 2")
    moves = [ln.split(": ")[0] for ln in lines[:-2]]
    rep.check("perft-format", "one '<move>: <count>' line per root move", 48, len(moves),
              f"position fen {KIWI} ; perft 2")
    rep.check("perft-format", "root moves sorted", sorted(moves), moves,
              f"position fen {KIWI} ; perft 2")
    rep.check("perft-format", "blank line then total", ["", "Nodes searched: 2039"],
              lines[-2:], f"position fen {KIWI} ; perft 2")
    rep.check("perft-format", "go perft N == perft N", lines, raw("go perft 2"),
              f"position fen {KIWI} ; go perft 2")
    rep.check("perft-format", "perft 0", ["", "Nodes searched: 1"], raw("perft 0"),
              f"position fen {KIWI} ; perft 0")
    mate = "7k/6Q1/6K1/8/8/8/8/8 b - - 0 1"
    eng.position(mate)
    rep.check("perft-format", "perft in a mate position", ["", "Nodes searched: 0"],
              raw("perft 3"), f"position fen {mate} ; perft 3")


def run_extra_deep(rep, args):
    print(f"== perft: extra deep ({len(EXTRA_DEEP)} entries, one process each) ==")

    def one(entry):
        name, fen, depth, expected = entry
        eng = Engine(args.engine)
        try:
            eng.position(fen)
            _, total, secs = eng.perft(depth, timeout=3600.0)
            return name, fen, depth, expected, total, secs
        finally:
            eng.close()

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max(1, args.jobs)) as pool:
        for name, fen, depth, expected, total, secs in pool.map(one, EXTRA_DEEP):
            nps = int(total / secs) if secs > 0 else 0
            print(f"  {name:16s} d{depth}  {total:>12d}  {'O' if total == expected else 'X'}"
                  f"  {secs:7.1f}s  {nps:>11d} nps")
            rep.check(name, f"perft {depth}", expected, total,
                      f"position fen {fen} ; perft {depth}")


def mirror_fen(fen):
    """Colour-flipped mirror image (python-chess keeps rights and ep square)."""
    board = chess.Board(fen)
    mirrored = board.mirror()
    # board.mirror() drops a syntactically valid ep square only when it is
    # None; keep the raw field so that "ep given but not capturable" survives.
    return mirrored.fen(en_passant="fen")


def run_standard(eng, rep, args):
    print("== perft: six standard positions, every listed depth ==")
    rows = []
    for name, fen, counts in STANDARD:
        depths = list(range(1, len(counts) + 1))
        if args.skip_deep:
            depths = [d for d in depths if counts[d - 1] <= 5_000_000]
        eng.position(fen)
        for depth in depths:
            expected = counts[depth - 1]
            _, total, secs = eng.perft(depth)
            rep.check(name, f"perft {depth}", expected, total,
                      f"position fen {fen} ; perft {depth}")
            nps = int(total / secs) if secs > 0 else 0
            rows.append((name, depth, expected, total, secs, nps))
            print(f"  {name:16s} d{depth}  {total:>11d}  {'O' if total == expected else 'X'}"
                  f"  {secs:7.3f}s  {nps:>11d} nps")
    if not args.skip_deep:
        # Speed target: start position depth 6 in under 5 seconds (best of 3,
        # because other processes may be using the machine).
        eng.position(START)
        best = min(eng.perft(6)[2] for _ in range(3))
        print(f"  startpos depth 6 best of 3: {best:.3f}s (limit {args.speed_limit:.1f}s)")
        rep.check("std-1 startpos", f"perft 6 under {args.speed_limit:.1f} seconds", True,
                  best < args.speed_limit, f"position startpos ; perft 6  ({best:.3f}s)")
    return rows


def run_suite(eng, rep, args, pool):
    print(f"== perft: {len(SUITE)} additional suite positions (+ colour mirrors) ==")
    oracle_tasks = []
    total_nodes = 0
    for index, (source, fen, depth, expected) in enumerate(SUITE, 1):
        name = f"suite-{index:02d} {source}"
        if args.only and args.only not in name and args.only not in fen:
            continue
        # Table sanity: the FEN must be a valid position for python-chess.
        if not chess.Board(fen).is_valid():
            rep.table(name, "fen validity", fen, "invalid")
            continue
        notes = eng.position(fen)
        if notes:
            rep.fail(name, "position rejected", "(nothing)", " | ".join(notes),
                     "position fen " + fen)
            continue
        # Full depth against the published number; lower depths to pick the
        # depth python-chess is asked to confirm.
        by_depth = {}
        for d in range(1, depth + 1):
            split, total, secs = eng.perft(d)
            by_depth[d] = (split, total)
        total = by_depth[depth][1]
        total_nodes += total
        rep.check(name, f"perft {depth} vs published count", expected, total,
                  f"position fen {fen} ; perft {depth}")
        # Colour-flipped mirror image must give the same count.
        mfen = mirror_fen(fen)
        eng.position(mfen)
        _, mtotal, _ = eng.perft(depth)
        total_nodes += mtotal
        rep.check(name, f"mirrored perft {depth}", expected, mtotal,
                  f"position fen {mfen} ; perft {depth}")
        # python-chess confirmation at the deepest affordable depth.
        odepth = 1
        for d in range(1, depth + 1):
            if by_depth[d][1] <= args.oracle_nodes:
                odepth = d
        oracle_tasks.append((name, fen, odepth, by_depth[odepth][0], by_depth[odepth][1]))
        if args.verbose:
            print(f"  {name:18s} d{depth} {total:>11d} {'O' if total == expected else 'X'}"
                  f"  mirror {'O' if mtotal == expected else 'X'}  oracle depth {odepth}")
    print(f"  engine searched {total_nodes} perft nodes in this section")

    print(f"== perft: python-chess split comparison ({len(oracle_tasks)} positions, "
          f"up to {args.oracle_nodes} nodes each) ==")
    results = pool.map(py_divide, [(fen, odepth) for _, fen, odepth, _, _ in oracle_tasks])
    oracle_nodes = 0
    for (name, fen, odepth, split, total), osplit in zip(oracle_tasks, results):
        oracle_nodes += sum(osplit.values())
        if split == osplit:
            rep.ok(f"{name}: divide {odepth} vs python-chess ({total} nodes)")
            continue
        diffs = []
        for move in sorted(set(split) | set(osplit)):
            if split.get(move) != osplit.get(move):
                diffs.append(f"{move}: engine {split.get(move)} / python-chess "
                             f"{osplit.get(move)}")
        rep.fail(name, f"divide {odepth} vs python-chess", sum(osplit.values()), total,
                 f"position fen {fen} ; perft {odepth}  [" + "; ".join(diffs[:6]) + "]")
    print(f"  python-chess confirmed {oracle_nodes} nodes")


def run_standard_oracle(eng, rep, args, pool):
    """python-chess split comparison for the six standard positions."""
    tasks = []
    for name, fen, counts in STANDARD:
        odepth = 1
        for d, n in enumerate(counts, 1):
            if n <= args.oracle_nodes:
                odepth = d
        eng.position(fen)
        split, total, _ = eng.perft(odepth)
        tasks.append((name, fen, odepth, split, total))
    results = pool.map(py_divide, [(fen, odepth) for _, fen, odepth, _, _ in tasks])
    for (name, fen, odepth, split, total), osplit in zip(tasks, results):
        rep.check(name, f"divide {odepth} vs python-chess", osplit, split,
                  f"position fen {fen} ; perft {odepth}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--engine", default=DEFAULT_ENGINE)
    ap.add_argument("--verbose", action="store_true", help="print every passing check")
    ap.add_argument("--only", default="", help="run only cases whose name contains this")
    ap.add_argument("--skip-perft", action="store_true")
    ap.add_argument("--skip-sweeps", action="store_true")
    ap.add_argument("--extra-deep", action="store_true",
                    help="also run the deeper well-known counts (about 22 billion nodes)")
    ap.add_argument("--skip-deep", action="store_true",
                    help="skip standard perft entries above 5M nodes and the speed check")
    ap.add_argument("--oracle-nodes", type=int, default=300_000,
                    help="python-chess confirms each perft position up to this many nodes")
    ap.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    ap.add_argument("--speed-limit", type=float, default=5.0,
                    help="seconds allowed for startpos perft 6")
    args = ap.parse_args()

    if not os.path.exists(args.engine):
        print(f"engine binary not found: {args.engine}", file=sys.stderr)
        return 2

    rep = Report(args.verbose)
    eng = Engine(args.engine)
    try:
        eng.send("uci")
        while eng.getline() != "uciok":
            pass

        names = [c["name"] for c in CASES]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            rep.table("table", "duplicate case names", sorted(dup), "unique names")

        selected = [c for c in CASES if not args.only or args.only in c["name"]]
        print(f"== rule cases: {len(selected)} of {len(CASES)} ==")
        for case in selected:
            run_rule_case(eng, case, rep)

        print(f"== hash key cases: {len(KEY_CASES)} ==")
        run_key_cases(eng, rep, args.only)

        if not args.skip_sweeps and not args.only:
            run_sweeps(eng, rep)

        if not args.skip_perft:
            with multiprocessing.Pool(max(1, args.jobs)) as pool:
                if not args.only:
                    run_perft_format(eng, rep)
                    run_standard(eng, rep, args)
                    run_standard_oracle(eng, rep, args, pool)
                run_suite(eng, rep, args, pool)
            if args.extra_deep and not args.only:
                run_extra_deep(rep, args)
    except EngineError as exc:
        rep.fail("engine", "process failure", "a live engine", str(exc), "(see above)")
    finally:
        eng.close()

    print()
    print(f"checks: {rep.checks}   engine failures: {len(rep.failures)}   "
          f"table issues: {len(rep.table_issues)}")
    for case, what, expected, actual, repro in rep.failures:
        print(f"  FAIL {case}: {what}: expected {expected!r}, got {actual!r}")
    return 0 if not rep.failures and not rep.table_issues else 1


if __name__ == "__main__":
    sys.exit(main())
