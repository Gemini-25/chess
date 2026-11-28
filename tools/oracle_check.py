#!/usr/bin/env python3
"""Development-time cross-check of the engine's rules against python-chess.

Plays seeded random games with python-chess and, after every ply, asks the
engine (through the UCI extensions) for the FEN, the legal moves and the
game status of the same position; at the end of each game the SAN of the
whole game is compared as well. python-chess is only an oracle for tests,
never a runtime dependency of the product.

Usage:
    .venv/bin/python tools/oracle_check.py [--engine PATH] [--games N] [--seed S]
"""

import argparse
import os
import random
import subprocess
import sys

import chess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENGINE = os.path.join(
    ROOT, "engine", "target", "release", "cec-engine" + (".exe" if os.name == "nt" else "")
)

START_FENS = [
    chess.STARTING_FEN,
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
    "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    # Sparse endings: insufficient material, stalemates, 50-move rule.
    "8/8/4k3/8/8/3BK3/8/8 w - - 0 1",
    "8/8/4k3/2n5/8/3BK3/8/8 w - - 0 1",
    "8/5b2/4k3/8/8/3BK3/8/8 w - - 0 1",
    "8/8/4k3/8/8/3QK3/8/8 w - - 90 60",
    "4k3/8/8/8/8/8/4P3/4K2R w K - 95 70",
    "8/8/8/8/3k4/8/3p4/3K4 b - - 96 80",
    # En-passant corner cases.
    "8/8/8/8/k2Pp2Q/8/8/3K4 b - d3 0 1",
    "8/8/8/K2pP2r/8/8/8/7k w - d6 0 1",
    "4k3/8/8/2pP4/8/8/8/4K2B w - c6 0 2",
    "rnbqkbnr/ppp1pppp/8/8/3pP3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 2",
]


class Engine:
    def __init__(self, path):
        self.proc = subprocess.Popen(
            [path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
        )

    def ask(self, command, keyword):
        self.proc.stdin.write(command + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("engine closed its output")
            line = line.rstrip("\r\n")
            if line == keyword or line.startswith(keyword + " "):
                return line[len(keyword):].strip()

    def send(self, command):
        self.proc.stdin.write(command + "\n")
        self.proc.stdin.flush()

    def close(self):
        try:
            self.send("quit")
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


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


def pick_move(board, rng):
    moves = list(board.legal_moves)
    moves.sort(key=lambda m: m.uci())
    # Often undo the previous own move to provoke repetitions.
    if len(board.move_stack) >= 2 and rng.random() < 0.35:
        prev = board.move_stack[-2]
        back = chess.Move(prev.to_square, prev.from_square)
        if back in moves:
            return back
    return rng.choice(moves)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=DEFAULT_ENGINE)
    ap.add_argument("--games", type=int, default=200)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--max-plies", type=int, default=220)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    eng = Engine(args.engine)
    positions = 0
    counts = {}
    try:
        for game in range(args.games):
            start = START_FENS[game % len(START_FENS)]
            board = chess.Board(start)
            ucis = []
            sans = []
            for _ in range(args.max_plies + 1):
                cmd = "position fen " + start
                if ucis:
                    cmd += " moves " + " ".join(ucis)
                eng.send(cmd)
                where = f"game {game} start '{start}' moves {' '.join(ucis)}"
                fen = eng.ask("fen", "fen")
                if fen != board.fen():
                    sys.exit(f"FEN mismatch at {where}\n engine: {fen}\n oracle: {board.fen()}")
                legal = eng.ask("legal", "legal")
                expected = " ".join(sorted(m.uci() for m in board.legal_moves))
                if legal != expected:
                    sys.exit(f"legal mismatch at {where}\n engine: {legal}\n oracle: {expected}")
                status = eng.ask("status", "status")
                want = oracle_status(board)
                if status != want:
                    sys.exit(f"status mismatch at {where}\n engine: {status}\n oracle: {want}")
                counts[status] = counts.get(status, 0) + 1
                positions += 1
                if status in ("checkmate", "stalemate"):
                    break
                move = pick_move(board, rng)
                sans.append(board.san(move))
                ucis.append(move.uci())
                board.push(move)
            san = eng.ask("san", "san")
            # The engine reports the SAN of the moves in its current position.
            n = len(san.split()) if san else 0
            if san != " ".join(sans[:n]) or n < len(ucis) - 1:
                sys.exit(f"SAN mismatch in game {game}\n engine: {san}\n oracle: {' '.join(sans)}")
    finally:
        eng.close()
    print(f"OK: {args.games} games, {positions} positions; statuses: {sorted(counts.items())}")


if __name__ == "__main__":
    main()
