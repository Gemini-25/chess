#!/usr/bin/env python3
"""Builds and verifies the tactical test suite of the alpha-beta family.

Development tool (needs python-chess and Stockfish; neither is a runtime
dependency of the product).

    .venv/bin/python tools/m2_tactics.py build  --out engine/tests/data/tactics.epd
    .venv/bin/python tools/m2_tactics.py verify engine/tests/data/tactics.epd

`build` plays seeded games in which both sides pick among Stockfish's top
moves with occasional random moves (so that tactical chances appear), and
keeps positions that Stockfish judges to be one of two kinds:

* mate: Stockfish announces a mate in 2 or 3; the key moves are then found
  without any engine, by trying every move of both sides (an engine's
  second and third lines do not always show the shortest mate). The
  position is kept when one or two moves mate in that number of moves and
  none mates faster;
* material: the best move is at least 250 centipawns better than every
  other move at depth 16 and leaves the mover at least 150 centipawns
  ahead, the position is not already decided (the second best move is
  between -300 and +300), the same move already leads by
  150 centipawns at depth 7 (a "simple" win that needs no deep plan), and
  it is not just the capture of an undefended or more valuable piece.

Positions are chosen by these rules only, never by what the CEC engine
plays. Each line of the suite is

    <FEN> bm <uci move> [<uci move> ...]; id "<kind> <n>"; c0 "<stockfish facts>";

`verify` re-checks every line of an existing suite: the FEN is legal and
every `bm` move is legal; for a mate, the exhaustive search finds exactly
the `bm` moves and no faster mate; for a material win, Stockfish's choice at
depth 18 (six lines) is the `bm` move with a margin of 200 centipawns over
every other move.
"""

import argparse
import os
import random
import sys

import chess
import chess.engine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def configured_stockfish():
    """The league's Stockfish: $CEC_STOCKFISH or [stockfish] path of
    config/league.toml (a bare name is looked up on PATH)."""
    sys.path.insert(0, os.path.join(ROOT, "league"))
    from cec.config import Config

    return Config.load().stockfish_path


STOCKFISH = configured_stockfish()
SCREEN_DEPTH = 8
MATE_DEPTH = 14
DEEP_DEPTH = 16
SHALLOW_DEPTH = 7
VERIFY_DEPTH = 18


def analyse(engine, board, depth, multipv):
    infos = engine.analyse(board, chess.engine.Limit(depth=depth), multipv=multipv)
    out = []
    for info in infos:
        if "pv" not in info or not info["pv"]:
            continue
        pov = info["score"].pov(board.turn)
        out.append((info["pv"][0], pov.score(mate_score=100000), pov.mate()))
    return out


def can_mate(board, n):
    """Can the side to move force mate in at most n of its own moves?
    Exhaustive (no engine): every move of both sides is tried."""
    for move in list(board.legal_moves):
        if n == 1 and not board.gives_check(move):
            continue
        board.push(move)
        ok = is_lost(board, n - 1)
        board.pop()
        if ok:
            return True
    return False


def is_lost(board, n):
    """The side to move is checkmated, or cannot avoid mate within n more
    moves of the opponent."""
    if board.is_checkmate():
        return True
    if n == 0 or board.is_stalemate() or board.is_insufficient_material():
        return False
    for reply in list(board.legal_moves):
        board.push(reply)
        ok = can_mate(board, n)
        board.pop()
        if not ok:
            return False
    return True


def mating_moves(board, n):
    """All moves of the side to move that force mate in at most n moves."""
    found = []
    for move in list(board.legal_moves):
        board.push(move)
        if is_lost(board, n - 1):
            found.append(move)
        board.pop()
    return found


VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 99}


def trivial_capture(board, move):
    """Capturing an undefended piece, or a more valuable one: no tactic."""
    if not board.is_capture(move) or board.is_en_passant(move):
        return False
    victim = board.piece_at(move.to_square)
    attacker = board.piece_at(move.from_square)
    if victim is None or attacker is None:
        return False
    if VALUE[victim.piece_type] > VALUE[attacker.piece_type]:
        return True
    return not board.attackers(not board.turn, move.to_square)


def classify(engine, board):
    """Returns (kind, [moves], comment) or None."""
    if board.is_game_over() or board.legal_moves.count() < 3:
        return None
    screen = analyse(engine, board, SCREEN_DEPTH, 3)
    if len(screen) < 3:
        return None
    best_move, best_cp, best_mate = screen[0]
    if best_mate is not None and 2 <= best_mate <= 3:
        lines = analyse(engine, board, MATE_DEPTH, 6)
        if len(lines) < 3 or lines[0][2] is None or not (2 <= lines[0][2] <= 3):
            return None
        n = lines[0][2]
        # Stockfish only nominates the position. The solutions are found by
        # trying every move of both sides: every move that mates in n is a
        # solution, no move may mate faster, and the position is kept only
        # when at most two moves solve it.
        if can_mate(board, n - 1):
            return None
        solutions = mating_moves(board, n)
        if 1 <= len(solutions) <= 2:
            return ("mate%d" % n, solutions, "exhaustive: mate in %d, %d key move(s)" % (n, len(solutions)))
        return None
    if best_mate is not None or screen[1][2] is not None:
        return None
    if best_cp - screen[1][1] < 150 or not (-350 <= screen[1][1] <= 350):
        return None
    if trivial_capture(board, best_move):
        return None
    deep = analyse(engine, board, DEEP_DEPTH, 2)
    if len(deep) < 2:
        return None
    (m1, cp1, mate1), (m2, cp2, mate2) = deep[0], deep[1]
    if mate1 is not None or mate2 is not None or m1 != best_move:
        return None
    if cp1 - cp2 < 250 or not (-300 <= cp2 <= 300) or cp1 < 150:
        return None
    shallow = analyse(engine, board, SHALLOW_DEPTH, 2)
    if len(shallow) < 2 or shallow[0][0] != m1 or shallow[0][1] - shallow[1][1] < 150:
        return None
    return (
        "material",
        [m1],
        "sf best %+d second %+d depth %d" % (cp1, cp2, DEEP_DEPTH),
    )


def build(args):
    rng = random.Random(args.seed)
    engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH)
    engine.configure({"Threads": 1, "Hash": 64})
    found = {"mate2": [], "mate3": [], "material": []}
    want = {"mate2": args.mates // 2, "mate3": args.mates - args.mates // 2, "material": args.material}
    seen = set()
    games = 0
    try:
        while any(len(found[k]) < want[k] for k in want) and games < args.max_games:
            games += 1
            board = chess.Board()
            for _ in range(rng.randrange(4, 9)):
                moves = list(board.legal_moves)
                if not moves:
                    break
                board.push(rng.choice(moves))
            per_game = 0
            while not board.is_game_over() and board.fullmove_number < 70 and per_game < 2:
                key = board.board_fen() + (" w" if board.turn else " b")
                if key not in seen:
                    result = classify(engine, board)
                    if result is not None:
                        kind, moves, comment = result
                        if len(found[kind]) < want[kind]:
                            seen.add(key)
                            found[kind].append((board.fen(), moves, comment))
                            per_game += 1
                            print("%s %d/%d (game %d)" % (kind, len(found[kind]), want[kind], games), file=sys.stderr)
                # Play on: mostly a reasonable move, sometimes a random one.
                roll = rng.random()
                moves = list(board.legal_moves)
                if roll < 0.18:
                    board.push(rng.choice(moves))
                else:
                    lines = analyse(engine, board, 6, 3)
                    if not lines:
                        break
                    board.push(rng.choice(lines)[0])
    finally:
        engine.quit()
    lines = []
    for kind in ("mate2", "mate3", "material"):
        for i, (fen, moves, comment) in enumerate(found[kind], 1):
            lines.append(
                '%s bm %s; id "%s %d"; c0 "%s";'
                % (fen, " ".join(m.uci() for m in moves), kind, i, comment)
            )
    with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    print("wrote %d positions to %s after %d games" % (len(lines), args.out, games))
    return 0


def parse_line(line):
    head, _, rest = line.partition(" bm ")
    moves_part, _, tail = rest.partition(";")
    ident = tail.split('id "', 1)[1].split('"', 1)[0] if 'id "' in tail else "?"
    return head.strip(), moves_part.split(), ident


def verify(args):
    engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH)
    engine.configure({"Threads": 1, "Hash": 64})
    bad = 0
    count = 0
    try:
        with open(args.suite, "r", encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                count += 1
                fen, moves, ident = parse_line(line)
                board = chess.Board(fen)
                problems = []
                if not board.is_valid():
                    problems.append("invalid position")
                legal = {m.uci() for m in board.legal_moves}
                for m in moves:
                    if m not in legal:
                        problems.append("illegal bm %s" % m)
                if ident.startswith(("mate2", "mate3")):
                    # Exhaustive check without any engine.
                    n = int(ident[4])
                    if can_mate(board, n - 1):
                        problems.append("there is a mate in %d" % (n - 1))
                    exact = sorted(m.uci() for m in mating_moves(board, n))
                    if exact != sorted(moves):
                        problems.append("moves mating in %d: %s" % (n, exact))
                else:
                    lines = analyse(engine, board, VERIFY_DEPTH, 6)
                    best_move, best_cp, best_mate = lines[0]
                    if best_move.uci() not in moves:
                        problems.append("stockfish plays %s" % best_move.uci())
                    rest = [cp for (m, cp, _) in lines if m.uci() not in moves]
                    if rest and best_cp - max(rest) < 200:
                        problems.append("margin only %d" % (best_cp - max(rest)))
                if problems:
                    bad += 1
                    print("FAIL %s: %s" % (ident, "; ".join(problems)))
    finally:
        engine.quit()
    print("%d positions checked, %d failed" % (count, bad))
    return 1 if bad else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", required=True)
    b.add_argument("--seed", type=int, default=2026)
    b.add_argument("--mates", type=int, default=20)
    b.add_argument("--material", type=int, default=20)
    b.add_argument("--max-games", type=int, default=4000)
    v = sub.add_parser("verify")
    v.add_argument("suite")
    args = parser.parse_args()
    return build(args) if args.command == "build" else verify(args)


if __name__ == "__main__":
    sys.exit(main())
