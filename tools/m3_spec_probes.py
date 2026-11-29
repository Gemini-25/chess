#!/usr/bin/env python3
"""Spec-conformance probes of the Milestone 3 families (verification tool).

Development tool: plain UCI against the release binary, python-chess only as
an oracle. Each probe reproduces one place where the build and
docs/spec-v2.md disagree (or used to); it prints what it measured and
"PASS" or "FAIL" against the spec sentence it checks. Nothing here plays a
match: every probe is a handful of searches or one short self-play game.

    .venv/bin/python tools/m3_spec_probes.py                 # every probe
    .venv/bin/python tools/m3_spec_probes.py --only checks,krk

Probes:

    checks     spec "선택 탐색: 잡는 수와 체크는 항상 후보에 넣는다": a quiet
               check that mates in 2 must be among the human's root moves
               (the standard human must not report a longer mate than the
               alpha-beta player at the same nodes).
    evalshare  spec "지식형: 예산 대부분을 평가에 쓴다": share of evalnodes in
               the knowledge family's nodes at 20,000 nodes per move.
    krk        won K+R v K conversion of every family's standard player
               against the standard alpha-beta defender, 20,000 nodes a move.
    mctsverify docs/engine-interface.md 18 (MCTS pack: root verification in
               1/4 of the allowance, tree verification capped near 50%): the
               share of verifynodes and the number of playouts at pack 3.
    drawclaim  spec "무승부 가치 (DrawScore)": with DrawScore 10000 the side to
               move must claim an available threefold repetition.

The exit code is 0 when every probe passed.
"""

import argparse
import json
import os
import subprocess
import sys

import chess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENGINE = os.path.join(ROOT, "engine", "target", "release", "cec-engine")
FAMILIES = ("alphabeta", "human", "knowledge", "mcts", "planner")
ABILITIES = ("calc", "vision", "focus", "mental", "opening", "endgame", "positional", "memory", "diligence")
AXES = ("aggression", "materialism", "structure", "trade", "contempt", "budget_habit")


class Engine:
    """One engine process driven line by line."""

    def __init__(self, path):
        self.proc = subprocess.Popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def send(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def until(self, prefix):
        lines = []
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("engine closed its output: " + " | ".join(lines[-5:]))
            line = line.rstrip("\n")
            lines.append(line)
            if line.startswith(prefix):
                return lines

    def setup(self, profile, base=20000, seed=1, clock=False, draw=0):
        for name, value in (("Hash", 16), ("BaseBudget", base), ("NodeClock", "true" if clock else "false"),
                            ("DrawScore", draw), ("Seed", seed)):
            self.send(f"setoption name {name} value {value}")
        self.send("setoption name Profile value " + json.dumps(profile))
        self.send("ucinewgame")
        self.send("isready")
        self.until("readyok")

    def go(self, fen, moves, command):
        self.send("position fen " + fen + (" moves " + " ".join(moves) if moves else ""))
        self.send(command)
        return Answer(self.until("bestmove"))

    def close(self):
        try:
            self.send("quit")
            self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class Answer:
    """The parts of one search's output that the probes read."""

    def __init__(self, lines):
        self.lines = lines
        self.strings = {}
        for line in lines:
            if line.startswith("info string "):
                for token in line[len("info string "):].split():
                    if "=" in token:
                        key, value = token.split("=", 1)
                        self.strings[key] = value
        final = [line for line in lines if line.startswith("info ") and not line.startswith("info string")][-1]
        tokens = final.split()
        self.score = None
        self.nodes = 0
        self.pv = []
        i = 1
        while i < len(tokens):
            if tokens[i] == "score":
                self.score = (tokens[i + 1], int(tokens[i + 2]))
                i += 3
            elif tokens[i] == "nodes":
                self.nodes = int(tokens[i + 1])
                i += 2
            elif tokens[i] == "pv":
                self.pv = tokens[i + 1:]
                break
            else:
                i += 1
        self.bestmove = lines[-1].split()[1]


def profile(family, abilities=None, personality=None, talent=None):
    out = {"name": f"probe-{family}", "family": family,
           "abilities": {key: 10 for key in ABILITIES},
           "personality": {key: 0 for key in AXES}}
    out["abilities"]["opening"] = 1  # no opening-knowledge moves in the probes
    out["abilities"].update(abilities or {})
    out["personality"].update(personality or {})
    if talent:
        out["talent"] = talent
    return out


def search(path, prof, fen, moves, command, **setup):
    engine = Engine(path)
    try:
        engine.setup(prof, **setup)
        return engine.go(fen, moves, command)
    finally:
        engine.close()


# -- probes ------------------------------------------------------------------------


def probe_checks(path):
    """The quiet check f3f6+ mates in 2; the standard human must find a
    mate as short as the alpha-beta player's."""
    fen = "3k4/8/8/2Q5/8/5Q2/8/4K3 w - - 0 1"
    board = chess.Board(fen)
    quiet_checks = [m for m in board.legal_moves if board.gives_check(m) and not board.is_capture(m)]
    ab = search(path, profile("alphabeta"), fen, [], "go nodes 50000")
    ok = True
    for vision in (1, 10, 20):
        hu = search(path, profile("human", {"vision": vision}), fen, [], "go nodes 50000")
        shorter = ab.score[0] == "mate" and hu.score[0] == "mate" and hu.score[1] > ab.score[1]
        print(f"  human vision {vision:2}: {hu.score} pv {' '.join(hu.pv[:3])}; root moves {hu.strings.get('hroot')} "
              f"with {len(quiet_checks)} quiet checks; alpha-beta {ab.score} {ab.pv[0]}")
        ok &= not shorter
    return ok


def probe_evalshare(path):
    positions = [
        ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
         "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5a4 g8f6 e1g1 f8e7".split()),
        ("r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11", []),
        ("r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQK2R w KQ - 0 1", []),
        ("2r2rk1/pp1bqppp/2n1pn2/3p4/2PP4/P1N1PN2/1PQ2PPP/R1B2RK1 w - - 0 13", []),
    ]
    total = evaluated = 0
    for fen, moves in positions:
        answer = search(path, profile("knowledge"), fen, moves, "go nodes 20000")
        total += answer.nodes
        evaluated += int(answer.strings.get("evalnodes", 0))
    share = evaluated / total if total else 0.0
    print(f"  knowledge evalnodes {evaluated:,} of {total:,} nodes = {share:.1%} (spec: most of the budget)")
    return share > 0.5


def play_out(path, white_family, fen, nodes=20000, max_plies=200):
    white = Engine(path)
    black = Engine(path)
    try:
        white.setup(profile(white_family), seed=1)
        black.setup(profile("alphabeta"), seed=2)
        board = chess.Board(fen)
        moves = []
        while not board.is_game_over() and not board.is_repetition(3) and not board.is_fifty_moves() \
                and len(moves) < max_plies:
            side = white if board.turn == chess.WHITE else black
            answer = side.go(fen, moves, f"go nodes {nodes}")
            moves.append(answer.bestmove)
            board.push_uci(answer.bestmove)
        return board.is_checkmate() and board.turn == chess.BLACK, len(moves), board
    finally:
        white.close()
        black.close()


def probe_krk(path):
    fens = ["8/8/8/4k3/8/8/8/R3K3 w - - 0 1", "8/8/3k4/8/8/8/8/1R2K3 w - - 0 1", "4k3/8/8/8/8/8/8/R3K3 w - - 0 1"]
    ok = True
    for family in FAMILIES:
        results = []
        for fen in fens:
            mated, plies, board = play_out(path, family, fen)
            reason = "mate" if mated else ("50 moves" if board.is_fifty_moves() else
                                           "repetition" if board.is_repetition(3) else
                                           "insufficient" if board.is_insufficient_material() else "other")
            results.append(f"{reason}@{plies}")
            ok &= mated
        print(f"  {family:9}: " + ", ".join(results))
    return ok


def probe_mctsverify(path):
    moves = ("h2h3 f7f5 g1f3 e8f7 f3g5 f7f6 a2a3 e7e5 g5e6 h7h6 e2e4 f8b4 f1e2 c7c6 a3a4 a7a5 e6g7 b4c5 h1h2 f6g5 "
             "a1a3 g5f4 a3f3 f4e4 g7h5 e4d4 c2c3 d4d5 h5f6 d8f6 h3h4 f6f8 g2g3 f8f6 d2d4 b7b6 h2g2 f6d6 d4e5 c5d4 "
             "e1d2 a8a7 e2f1 b6b5").split()
    start = chess.STARTING_FEN
    ok = True
    for nodes in (10000, 20000, 40000):
        answer = search(path, profile("mcts", talent={"stage": 0, "pack_level": 3}), start, moves, f"go nodes {nodes}")
        verify = int(answer.strings.get("verifynodes", 0))
        playouts = int(answer.strings.get("playouts", 0))
        share = verify / answer.nodes if answer.nodes else 0.0
        print(f"  pack 3, {nodes:,} nodes: verifynodes {verify:,} ({share:.1%}), playouts {playouts}, "
              f"move {answer.bestmove} {answer.score}")
        ok &= share <= 0.80 and playouts > 0
    return ok


def probe_drawclaim(path):
    fen = chess.STARTING_FEN
    moves = "g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1".split()  # f6g8 now repeats the start position a third time
    ok = True
    for family in FAMILIES:
        answer = search(path, profile(family), fen, moves, "go wtime 600000 btime 600000 winc 10000 binc 10000",
                        clock=True, draw=10000)
        claimed = answer.bestmove == "f6g8"
        print(f"  {family:9}: {answer.bestmove} {answer.score} {'claims the draw' if claimed else 'misses the draw'}")
        ok &= claimed
    return ok


PROBES = {
    "checks": probe_checks,
    "evalshare": probe_evalshare,
    "krk": probe_krk,
    "mctsverify": probe_mctsverify,
    "drawclaim": probe_drawclaim,
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--engine", default=os.environ.get("CEC_ENGINE", DEFAULT_ENGINE))
    parser.add_argument("--only", default=",".join(PROBES), help="comma-separated probe names")
    args = parser.parse_args(argv)
    failed = []
    for name in [n.strip() for n in args.only.split(",") if n.strip()]:
        if name not in PROBES:
            parser.error(f"unknown probe {name!r}")
        print(f"== {name} ==")
        ok = PROBES[name](args.engine)
        print(f"  -> {'PASS' if ok else 'FAIL'}")
        if not ok:
            failed.append(name)
    print("failed: " + (", ".join(failed) if failed else "none"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
