#!/usr/bin/env python3
"""Independent probes of the alpha-beta search and the evaluation (Milestone 2).

Development / verification tool. It talks to the engine through UCI only and
uses python-chess and Stockfish as oracles (neither is a runtime dependency
of the product). Nothing here is used by the league.

    .venv/bin/python tools/m2_search_probe.py <command> [options]

Commands
  mates      mate-in-N positions (nominated by Stockfish, distances established
             by an exhaustive solver): is the reported mate score sound, and
             is the mate delivered when played out?
  symmetry   `eval` of random positions against their colour-flipped mirror,
             for many random profiles.
  mirror     `go depth 1` and `go depth 2` scores of positions against their
             mirror (equal for a search without order-dependent pruning).
  endings    K+Q v K, K+R v K, K+B+N v K and K+P v K from random squares.
  match      a match between two profiles at `go nodes N` or on the node clock.
  style      how a personality changes the moves chosen in a fixed position set.
  caps       node caps and repeatability of `go nodes N` for random profiles.

Every command is deterministic for a given command line (except for the
Stockfish oracle, which is only used to classify positions).
"""

import argparse
import json
import math
import os
import random
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import chess
import chess.engine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENGINE = os.path.join(ROOT, "engine", "target", "release", "cec-engine" + (".exe" if os.name == "nt" else ""))
DEFAULT_OPENINGS = os.path.join(ROOT, "data", "openings-provisional.json")
def configured_stockfish():
    """The league's Stockfish: $CEC_STOCKFISH or [stockfish] path of
    config/league.toml (a bare name is looked up on PATH)."""
    sys.path.insert(0, os.path.join(ROOT, "league"))
    from cec.config import Config

    return Config.load().stockfish_path


STOCKFISH = configured_stockfish()

ABILITIES = ["calc", "vision", "focus", "mental", "opening", "endgame", "positional", "memory",
             "diligence"]
AXES = ["aggression", "materialism", "structure", "trade", "contempt", "budget_habit"]
GROUPS = ["material", "piece_square", "mobility", "king_safety", "king_attack", "pawn_structure",
          "passed_pawns", "rooks", "minors", "space", "threats", "tempo"]


# ----- engine wrapper ---------------------------------------------------------

class EngineError(Exception):
    pass


class Engine:
    """One engine process."""

    def __init__(self, path, profile=None, options=None):
        self.path = path
        self.proc = subprocess.Popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, bufsize=1)
        self.send("uci")
        self.read_until("uciok")
        self.notes = []
        for name, value in (options or {}).items():
            self.send(f"setoption name {name} value {value}")
        if profile is not None:
            self.set_profile(profile)
        self.ready()

    def send(self, line):
        try:
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise EngineError(f"engine died on '{line}': {e}")

    def read_until(self, token):
        lines = []
        while True:
            line = self.proc.stdout.readline()
            if line == "":
                raise EngineError(f"engine closed its output while waiting for '{token}'; "
                                  f"last lines: {lines[-5:]}")
            line = line.rstrip("\n")
            lines.append(line)
            if line == token or line.startswith(token + " "):
                return lines

    def ready(self):
        self.send("isready")
        lines = self.read_until("readyok")
        self.notes.extend(l for l in lines[:-1] if l)
        return lines[:-1]

    def set_profile(self, profile):
        text = profile if isinstance(profile, str) else json.dumps(profile, separators=(",", ":"))
        self.send(f"setoption name Profile value {text}")
        notes = self.ready()
        bad = [n for n in notes if "profile error" in n]
        if bad:
            raise EngineError(f"profile rejected: {bad}")
        return notes

    def option(self, name, value):
        self.send(f"setoption name {name} value {value}")
        return self.ready()

    def newgame(self):
        self.send("ucinewgame")
        self.ready()

    def position(self, fen, moves=()):
        cmd = "position startpos" if fen is None else f"position fen {fen}"
        if moves:
            cmd += " moves " + " ".join(moves)
        self.send(cmd)

    def query(self, command, prefix):
        self.send(command)
        return self.read_until(prefix)[-1]

    def eval(self):
        line = self.query("eval", "eval")
        return int(line.split()[1])

    def go(self, go_cmd):
        """Runs one search. Returns a dict with bestmove, score ('cp'|'mate', n),
        nodes, depth, pv, strings (info string key/values), lines."""
        self.send(go_cmd)
        lines = self.read_until("bestmove")
        best = lines[-1].split()[1]
        last = None
        strings = {}
        raw_strings = []
        for l in lines[:-1]:
            if l.startswith("info string "):
                raw_strings.append(l[len("info string "):])
                for tok in l[len("info string "):].split():
                    if "=" in tok:
                        k, v = tok.split("=", 1)
                        strings[k] = v
            elif l.startswith("info ") and " score " in l:
                last = l
        out = {"bestmove": best, "score": None, "nodes": None, "depth": None, "pv": [],
               "strings": strings, "raw_strings": raw_strings, "lines": lines}
        if last is not None:
            t = last.split()
            i = t.index("score")
            out["score"] = (t[i + 1], int(t[i + 2]))
            if "nodes" in t:
                out["nodes"] = int(t[t.index("nodes") + 1])
            if "depth" in t:
                out["depth"] = int(t[t.index("depth") + 1])
            if "pv" in t:
                out["pv"] = t[t.index("pv") + 1:]
        return out

    def close(self):
        try:
            self.send("quit")
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def cp_of(score, mate_value=30000):
    """Centipawn-like number of a ('cp'|'mate', n) score."""
    if score is None:
        return 0
    kind, n = score
    if kind == "cp":
        return n
    return mate_value - abs(n) if n > 0 else -mate_value + abs(n)


def ab_profile(abilities=None, personality=None, talent=None, referee=False, **extra):
    p = {"family": "alphabeta"}
    if abilities:
        p["abilities"] = dict(abilities)
    if personality:
        p["personality"] = dict(personality)
    if talent:
        p["talent"] = dict(talent)
    if referee:
        p["referee"] = True
    p.update(extra)
    return p


def all_abilities(level, **override):
    a = {k: level for k in ABILITIES}
    a.update(override)
    return a


def parse_profile(text):
    """Inline JSON, a path, or a shorthand like 'all=10,vision=1,pack=2,aggression=200'."""
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    if os.path.exists(text):
        with open(text) as f:
            return json.load(f)
    abilities = {}
    personality = {}
    talent = {}
    extra = {}
    for part in text.split(","):
        if not part:
            continue
        k, v = part.split("=")
        k = k.strip()
        if k == "all":
            abilities.update({a: int(v) for a in ABILITIES})
        elif k in ABILITIES:
            abilities[k] = int(v)
        elif k in AXES:
            personality[k] = int(v)
        elif k == "pack":
            talent["pack_level"] = int(v)
        elif k == "stage":
            talent["stage"] = int(v)
        elif k == "flaw":
            talent["flaw"] = v
        elif k == "window":
            talent["style_window_cp"] = int(v)
        elif k == "referee":
            extra["referee"] = v in ("1", "true")
        elif k == "family":
            extra["family"] = v
        else:
            raise SystemExit(f"unknown profile key '{k}'")
    p = ab_profile(abilities or None, personality or None, talent or None)
    p.update(extra)
    return p


# ----- statistics ---------------------------------------------------------------

def elo_of(p):
    if p <= 0.0:
        return -9999.0
    if p >= 1.0:
        return 9999.0
    return -400.0 * math.log10(1.0 / p - 1.0)


def elo_summary(pair_scores, single_scores):
    """Elo and a 95 % interval from game pairs (each pair score in 0..2)."""
    n_games = len(single_scores)
    if n_games == 0:
        return "no games"
    p = sum(single_scores) / n_games
    if len(pair_scores) >= 2:
        xs = [s / 2.0 for s in pair_scores]
        m = sum(xs) / len(xs)
        var = sum((x - m) ** 2 for x in xs) / (len(xs) - 1)
        se = math.sqrt(var / len(xs))
    else:
        se = math.sqrt(max(p * (1 - p), 1e-9) / n_games)
    lo, hi = max(p - 1.96 * se, 1e-6), min(p + 1.96 * se, 1 - 1e-6)
    return f"score {p * 100:.1f}%  Elo {elo_of(p):+.0f} [{elo_of(lo):+.0f}, {elo_of(hi):+.0f}]"


# ----- game playing -------------------------------------------------------------

def game_over(board, max_plies):
    """Rule result ('1-0', '0-1', '1/2-1/2') with a reason, or None."""
    if board.is_checkmate():
        return ("0-1" if board.turn == chess.WHITE else "1-0", "checkmate")
    if board.is_stalemate():
        return ("1/2-1/2", "stalemate")
    if board.is_insufficient_material():
        return ("1/2-1/2", "insufficient")
    if board.halfmove_clock >= 100:
        return ("1/2-1/2", "fifty")
    if board.is_repetition(3):
        return ("1/2-1/2", "repetition")
    if len(board.move_stack) >= max_plies:
        return ("1/2-1/2", "max_plies")
    return None


def play_game(white, black, fen, seed, go_for, max_plies=400, resign_cp=0, resign_plies=10,
              clock=None, record=None):
    """Plays one game from `fen`. `go_for(colour_index, state)` returns the go command.

    clock: None or dict(base=[w, b], inc=[w, b]) for the node clock (the probe
    does the bookkeeping the runner would do).
    Returns (result, reason, plies, extra)."""
    board = chess.Board(fen)
    start_fen = fen
    engines = [white, black]
    for e in engines:
        e.option("Seed", seed)
        e.newgame()
    moves = []
    remaining = list(clock["base"]) if clock else None
    agree = 0
    extra = {"budget_loss": None, "illegal": None, "tilt": [0, 0], "book": [0, 0],
             "nodes": [0, 0], "moves": [0, 0], "picks": [0, 0]}
    while True:
        over = game_over(board, max_plies)
        if over:
            return over[0], over[1], len(moves), extra
        side = 0 if board.turn == chess.WHITE else 1
        eng = engines[side]
        eng.position(start_fen, moves)
        if clock:
            cmd = (f"go wtime {remaining[0]} btime {remaining[1]} "
                   f"winc {clock['inc'][0]} binc {clock['inc'][1]}")
        else:
            cmd = go_for(side)
        r = eng.go(cmd)
        mv = r["bestmove"]
        try:
            move = chess.Move.from_uci(mv)
            legal = move in board.legal_moves
        except ValueError:
            legal = False
        if not legal:
            extra["illegal"] = (board.fen(), mv)
            return ("0-1" if side == 0 else "1-0"), "illegal", len(moves), extra
        nodes = r["nodes"] or 0
        extra["nodes"][side] += nodes
        extra["moves"][side] += 1
        if "tilt" in r["strings"]:
            extra["tilt"][side] += 1
        if "book" in r["strings"]:
            extra["book"][side] += 1
        if r["strings"].get("style") == "pick":
            extra["picks"][side] += 1
        if clock:
            if nodes > remaining[side]:
                extra["budget_loss"] = (board.fen(), nodes, remaining[side])
                return ("0-1" if side == 0 else "1-0"), "budget", len(moves), extra
            remaining[side] = remaining[side] - nodes + clock["inc"][side]
        if record is not None:
            record.append({"fen": board.fen(), "side": side, "move": mv, "score": r["score"],
                           "nodes": nodes, "depth": r["depth"], "strings": r["strings"]})
        # Adjudication: both players see the same winner beyond resign_cp.
        if resign_cp > 0:
            white_view = cp_of(r["score"]) * (1 if side == 0 else -1)
            if abs(white_view) >= resign_cp:
                sign = 1 if white_view > 0 else -1
                agree = agree + sign if (agree == 0 or (agree > 0) == (sign > 0)) else sign
            else:
                agree = 0
            if abs(agree) >= resign_plies:
                board.push(move)
                moves.append(mv)
                return ("1-0" if agree > 0 else "0-1"), "adjudicated", len(moves), extra
        board.push(move)
        moves.append(mv)


def load_openings(path):
    with open(path) as f:
        data = json.load(f)
    return [o["fen"] for o in data["openings"]]


def run_match(args):
    prof_a = parse_profile(args.a)
    prof_b = parse_profile(args.b)
    openings = load_openings(args.openings)
    n_pairs = args.games // 2
    opts = {"BaseBudget": args.base_budget, "Hash": args.hash}
    if args.clock:
        opts["NodeClock"] = "true"
    lock = threading.Lock()
    results = {}
    log = open(args.log, "a") if args.log else None
    totals = {"tilt": [0, 0], "book": [0, 0], "nodes": [0, 0], "moves": [0, 0], "picks": [0, 0]}
    problems = []
    reasons = {}

    def worker(pair_indices):
        ea = Engine(args.engine, prof_a, opts)
        eb = Engine(args.engine, prof_b, opts)
        try:
            for pi in pair_indices:
                fen = openings[(args.skip + pi) % len(openings)]
                for g in (0, 1):
                    a_white = g == 0
                    white, black = (ea, eb) if a_white else (eb, ea)
                    seed = (args.seed * 1_000_003 + pi * 2 + g) & ((1 << 63) - 1)
                    nodes_w = args.nodes_a if a_white else args.nodes_b
                    nodes_b_ = args.nodes_b if a_white else args.nodes_a
                    clock = None
                    if args.clock:
                        ma, mb = args.mult_a, args.mult_b
                        mw, mbk = (ma, mb) if a_white else (mb, ma)
                        clock = {"base": [30 * args.clock * mw // 1000, 30 * args.clock * mbk // 1000],
                                 "inc": [args.clock * mw // 2000, args.clock * mbk // 2000]}
                    record = [] if log else None
                    res, why, plies, extra = play_game(
                        white, black, fen, seed,
                        lambda side: f"go nodes {nodes_w if side == 0 else nodes_b_}",
                        max_plies=args.max_plies, resign_cp=args.resign, clock=clock,
                        record=record)
                    score_a = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}[res]
                    if not a_white:
                        score_a = 1.0 - score_a
                    with lock:
                        results[(pi, g)] = score_a
                        reasons[why] = reasons.get(why, 0) + 1
                        for key in totals:
                            a_idx = 0 if a_white else 1
                            totals[key][0] += extra[key][a_idx]
                            totals[key][1] += extra[key][1 - a_idx]
                        if extra["illegal"] or extra["budget_loss"]:
                            problems.append((pi, g, why, extra["illegal"], extra["budget_loss"]))
                        if log:
                            log.write(json.dumps({"pair": pi, "game": g, "a_white": a_white,
                                                  "fen": fen, "seed": seed, "result": res,
                                                  "reason": why, "plies": plies,
                                                  "record": record}) + "\n")
                            log.flush()
        finally:
            ea.close()
            eb.close()

    jobs = max(1, args.jobs)
    chunks = [list(range(n_pairs))[i::jobs] for i in range(jobs)]
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(worker, c) for c in chunks if c]
        for f in futures:
            f.result()
    singles = [results[k] for k in sorted(results)]
    pairs = [results[(pi, 0)] + results[(pi, 1)] for pi in range(n_pairs)
             if (pi, 0) in results and (pi, 1) in results]
    w = sum(1 for s in singles if s == 1.0)
    d = sum(1 for s in singles if s == 0.5)
    l = sum(1 for s in singles if s == 0.0)
    label = args.label or f"A={args.a} vs B={args.b}"
    print(f"== {label}")
    print(f"   games {len(singles)}  W-D-L (A) {w}-{d}-{l}  {elo_summary(pairs, singles)}")
    print(f"   ends: {dict(sorted(reasons.items()))}  time {time.time() - t0:.0f}s")
    for key in ("moves", "nodes", "book", "tilt", "picks"):
        print(f"   {key:6s} A {totals[key][0]}  B {totals[key][1]}")
    if problems:
        print(f"   PROBLEMS: {problems[:5]}")
    sys.stdout.flush()


# ----- mates --------------------------------------------------------------------

def random_positions(rng, count, min_plies, max_plies, max_pieces=32, min_pieces=2):
    """Positions from random playouts (legal, not game over)."""
    out = []
    while len(out) < count:
        board = chess.Board()
        target = rng.randint(min_plies, max_plies)
        ok = True
        for _ in range(target):
            moves = list(board.legal_moves)
            if not moves:
                ok = False
                break
            # Prefer captures a little so that material thins out.
            caps = [m for m in moves if board.is_capture(m)]
            mv = rng.choice(caps) if caps and rng.random() < 0.35 else rng.choice(moves)
            board.push(mv)
        if not ok or board.is_game_over(claim_draw=True):
            continue
        n = len(board.piece_map())
        if n > max_pieces or n < min_pieces:
            continue
        out.append(board.fen())
    return out


# Exact mate solver (exhaustive AND/OR search). Stockfish only nominates
# positions: its mate distances are sound but not always the shortest, so the
# shortest distance is established here, by trying every move of both sides.

_MATE_MEMO = {}
# Work limit of the solver per position (positions visited); `SolverLimit`
# is raised beyond it and the position is skipped.
_MATE_BUDGET = [0]


class SolverLimit(Exception):
    pass


def _ordered(board):
    moves = list(board.legal_moves)
    moves.sort(key=lambda m: (not board.gives_check(m), not board.is_capture(m)))
    return moves


def can_mate(board, n):
    """True when the side to move can force mate in at most n own moves."""
    if n <= 0:
        return False
    key = (board._transposition_key(), n, True)
    if key in _MATE_MEMO:
        return _MATE_MEMO[key]
    _MATE_BUDGET[0] -= 1
    if _MATE_BUDGET[0] < 0:
        raise SolverLimit()
    res = False
    for m in _ordered(board):
        board.push(m)
        if board.is_checkmate():
            ok = True
        elif n == 1 or board.is_stalemate() or board.is_insufficient_material():
            ok = False
        else:
            ok = is_mated(board, n - 1)
        board.pop()
        if ok:
            res = True
            break
    _MATE_MEMO[key] = res
    return res


def is_mated(board, n):
    """True when the side to move (not yet mated) is mated in at most n moves
    of the opponent whatever it plays."""
    key = (board._transposition_key(), n, False)
    if key in _MATE_MEMO:
        return _MATE_MEMO[key]
    moves = list(board.legal_moves)
    if not moves:
        return board.is_checkmate()
    res = True
    for m in moves:
        board.push(m)
        ok = can_mate(board, n)
        board.pop()
        if not ok:
            res = False
            break
    _MATE_MEMO[key] = res
    return res


def exact_mate(board, limit, budget=60000):
    """Shortest forced mate for the side to move (n > 0), shortest forced loss
    (n < 0), or None when neither exists within `limit` moves (or the work
    limit was reached)."""
    _MATE_BUDGET[0] = budget
    try:
        for n in range(1, limit + 1):
            if can_mate(board, n):
                return n
            if is_mated(board, n):
                return -n
    except SolverLimit:
        return None
    return None


def mate_exists(board, n, budget=60000):
    """True / False, or None when the work limit was reached."""
    _MATE_BUDGET[0] = budget
    try:
        return can_mate(board, n)
    except SolverLimit:
        return None


def find_mates(rng, want_per_n, max_n, sf):
    """Positions with an exactly known mate in 1..max_n for the side to move
    and positions where the side to move is mated in 1..max_n."""
    found = {}
    attempts = 0
    keys = list(range(1, max_n + 1)) + list(range(-max_n, 0))
    while attempts < 20000 and any(len(found.get(k, [])) < want_per_n for k in keys):
        attempts += 1
        fen = random_positions(rng, 1, 30, 140, max_pieces=10)[0]
        board = chess.Board(fen)
        if board.halfmove_clock > 80:
            continue
        info = sf.analyse(board, chess.engine.Limit(depth=12))
        m = info["score"].pov(board.turn).mate()
        if m is None or m == 0 or abs(m) > max_n:
            continue
        exact = exact_mate(board, abs(m))
        if exact is None:
            continue
        lst = found.setdefault(exact, [])
        if len(lst) < want_per_n:
            lst.append(fen)
    return found


def run_mates(args):
    rng = random.Random(args.seed)
    sf = chess.engine.SimpleEngine.popen_uci(STOCKFISH)
    sf.configure({"Threads": 1, "Hash": 64})
    found = find_mates(rng, args.per_n, args.max_n, sf)
    total = sum(len(v) for v in found.values())
    print(f"mate positions: { {k: len(v) for k, v in sorted(found.items())} } (total {total})")
    sys.stdout.flush()
    profiles = [parse_profile(p) for p in args.profiles]
    problems = 0
    for prof_text, prof in zip(args.profiles, profiles):
        eng = Engine(args.engine, prof, {"BaseBudget": args.base_budget})
        stats = {"exact": 0, "longer": 0, "no_mate": 0, "unsound": 0, "wrong_sign": 0,
                 "weak_defence": 0, "played_ok": 0, "played_fail": 0}
        for true_n, fens in sorted(found.items()):
            for fen in fens:
                eng.option("Seed", args.seed)
                eng.newgame()
                eng.position(fen)
                r = eng.go(f"go nodes {args.nodes}")
                kind, n = r["score"]
                if kind != "mate":
                    stats["no_mate"] += 1
                    if args.verbose:
                        print(f"  [{prof_text}] no mate seen (true {true_n}): {fen} -> {r['score']}")
                elif (n > 0) != (true_n > 0):
                    stats["wrong_sign"] += 1
                    problems += 1
                    print(f"  WRONG SIGN [{prof_text}] true mate {true_n}, engine mate {n}: {fen}")
                elif abs(n) < abs(true_n) and true_n > 0:
                    # A mate announced sooner than the shortest possible one.
                    stats["unsound"] += 1
                    problems += 1
                    print(f"  UNSOUND [{prof_text}] true mate {true_n}, engine says mate {n}: {fen} "
                          f"bestmove {r['bestmove']} pv {' '.join(r['pv'])}")
                elif abs(n) < abs(true_n):
                    # The losing side expects to be mated sooner than the best
                    # defence allows: true of the move it plays (a weaker
                    # defence), so not an error of the score.
                    stats["weak_defence"] += 1
                    if args.verbose:
                        print(f"  [{prof_text}] mated in {-true_n} at best, plays {r['bestmove']} "
                              f"with mate {n}: {fen}")
                elif abs(n) == abs(true_n):
                    stats["exact"] += 1
                else:
                    stats["longer"] += 1
                    if args.verbose:
                        print(f"  [{prof_text}] longer mate {n} (true {true_n}): {fen}")
                # Play the winning side out against Stockfish's defence.
                if true_n > 0 and args.playout:
                    ok, why = playout_mate(eng, sf, fen, true_n, args.nodes, args.seed)
                    stats["played_ok" if ok else "played_fail"] += 1
                    if not ok:
                        problems += 1
                        print(f"  PLAYOUT FAIL [{prof_text}] true mate {true_n}: {fen}: {why}")
        print(f"[{prof_text}] nodes {args.nodes}: {stats}")
        sys.stdout.flush()
        eng.close()
    sf.quit()
    print(f"problems: {problems}")


def playout_mate(eng, sf, fen, true_n, nodes, seed):
    """The engine plays the mating side from `fen`, Stockfish defends. The mate
    must come within true_n + 6 own moves and an announced mate may never be
    shorter than the shortest one that exists (checked exactly for
    announcements of up to four moves). An announced distance that does not
    shrink from one own move to the next is printed as a note."""
    board = chess.Board(fen)
    eng.option("Seed", seed)
    eng.newgame()
    moves = []
    own = 0
    last_announced = None
    while not board.is_game_over(claim_draw=True):
        if own > true_n + 6:
            return False, f"no mate after {own} own moves"
        eng.position(fen, moves)
        r = eng.go(f"go nodes {nodes}")
        kind, n = r["score"]
        if kind == "mate" and n > 0:
            # "Mate in n" must be true: a forced mate in at most n moves exists.
            if n <= 4 and mate_exists(board, n) is False:
                return False, f"announced mate {n} but no mate in {n} exists at {board.fen()}"
            if last_announced is not None and n > last_announced - 1:
                # Not an error by itself (every search starts afresh), but
                # worth seeing: the announced distance did not shrink.
                print(f"    note: mate {last_announced} was followed by mate {n} at {board.fen()}")
            last_announced = n
        elif kind == "mate" and n < 0:
            return False, f"the mating side announced mate {n} at {board.fen()}"
        board.push_uci(r["bestmove"])
        moves.append(r["bestmove"])
        own += 1
        if board.is_game_over(claim_draw=True):
            break
        reply = sf.play(board, chess.engine.Limit(depth=16)).move
        board.push(reply)
        moves.append(reply.uci())
    if board.is_checkmate():
        return True, ""
    return False, f"game ended without mate: {board.result(claim_draw=True)} {board.fen()}"


# ----- evaluation symmetry ------------------------------------------------------

def random_profile(rng, family="alphabeta"):
    p = {"family": family,
         "abilities": {a: rng.randint(1, 20) for a in ABILITIES},
         "personality": {a: rng.randint(-200, 200) for a in AXES}}
    if rng.random() < 0.5:
        p["eval_weights"] = {g: rng.choice([0, 250, 500, 1000, 1000, 1500, 2000, 4000])
                             for g in rng.sample(GROUPS, rng.randint(1, len(GROUPS)))}
    roll = rng.random()
    if roll < 0.3:
        p["talent"] = {"stage": rng.randint(1, 3), "pack_level": rng.randint(0, 3),
                       "flaw": rng.choice(["none", "glass_mental", "endgame", "budget_binge"])}
    elif roll < 0.4:
        p["talent"] = {"stage": 0, "pack_level": rng.randint(0, 3)}
    return p


def endgame_positions(rng, count):
    """Random legal positions with few men (kings plus up to five others)."""
    pieces = [chess.PAWN, chess.PAWN, chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK,
              chess.QUEEN]
    out = []
    while len(out) < count:
        board = chess.Board(None)
        squares = rng.sample(range(64), 2 + rng.randint(1, 5))
        board.set_piece_at(squares[0], chess.Piece(chess.KING, chess.WHITE))
        board.set_piece_at(squares[1], chess.Piece(chess.KING, chess.BLACK))
        for sq in squares[2:]:
            pt = rng.choice(pieces)
            if pt == chess.PAWN and chess.square_rank(sq) in (0, 7):
                continue
            board.set_piece_at(sq, chess.Piece(pt, rng.choice([chess.WHITE, chess.BLACK])))
        board.turn = rng.choice([chess.WHITE, chess.BLACK])
        board.halfmove_clock = rng.choice([0, 0, 0, 5, 17, 40, 80, 99])
        if not board.is_valid() or board.is_game_over():
            continue
        out.append(board.fen())
    return out


def run_symmetry(args):
    rng = random.Random(args.seed)
    fens = random_positions(rng, args.positions, 8, 160)
    fens += endgame_positions(rng, args.positions // 2)
    # Give some positions a non-zero fifty-move counter.
    eng = Engine(args.engine, ab_profile(), {})
    mism = 0
    checked = 0
    for pi in range(args.profiles):
        prof = random_profile(rng) if pi > 0 else ab_profile(all_abilities(20))
        eng.set_profile(prof)
        for fen in fens:
            board = chess.Board(fen)
            mirror = board.mirror()
            eng.position(fen)
            a = eng.eval()
            eng.position(mirror.fen())
            b = eng.eval()
            checked += 1
            if a != b:
                mism += 1
                if mism <= 10:
                    print(f"MISMATCH {a} vs {b}\n  profile {json.dumps(prof)}\n  fen {fen}\n"
                          f"  mirror {mirror.fen()}")
    eng.close()
    print(f"symmetry: {checked} position/profile pairs ({len(fens)} positions x "
          f"{args.profiles} profiles), {mism} mismatches")


def run_mirror(args):
    """Shallow searches of a position and of its colour-flipped mirror.

    At depth 1 and 2 the normal search has no reductions and no null move, so
    with a noise-free profile without a vision limit both scores must be equal.
    Pack levels prune by move order, so small differences are expected there;
    large ones show a pruning rule that the evaluation does not support."""
    rng = random.Random(args.seed)
    fens = random_positions(rng, args.positions, 8, 150)
    fens += endgame_positions(rng, args.positions)
    for prof_text in args.profiles:
        eng = Engine(args.engine, parse_profile(prof_text), {})
        for depth in (1, 2):
            mism = 0
            big = 0
            for fen in fens:
                board = chess.Board(fen)
                eng.newgame()
                eng.position(fen)
                a = eng.go(f"go depth {depth}")
                eng.newgame()
                eng.position(board.mirror().fen())
                b = eng.go(f"go depth {depth}")
                if a["score"] != b["score"]:
                    mism += 1
                    if abs(cp_of(a["score"]) - cp_of(b["score"])) >= args.big:
                        big += 1
                        if big <= args.show:
                            print(f"  [{prof_text}] depth {depth}: {fen} -> {a['score']} "
                                  f"{a['bestmove']} | mirror {b['score']} {b['bestmove']}")
            print(f"[{prof_text}] depth {depth}: {len(fens)} positions, {mism} score mismatches, "
                  f"{big} of at least {args.big} cp")
            sys.stdout.flush()
        eng.close()


# ----- endings ------------------------------------------------------------------

def random_ending(rng, kind):
    """A random legal position of the given kind with White as the strong side."""
    table = {"KQK": [chess.QUEEN], "KRK": [chess.ROOK], "KBNK": [chess.BISHOP, chess.KNIGHT],
             "KPK": [chess.PAWN], "KBBK": [chess.BISHOP, chess.BISHOP]}
    while True:
        board = chess.Board(None)
        squares = rng.sample(range(64), 2 + len(table[kind]))
        board.set_piece_at(squares[0], chess.Piece(chess.KING, chess.WHITE))
        board.set_piece_at(squares[1], chess.Piece(chess.KING, chess.BLACK))
        bad = False
        for sq, pt in zip(squares[2:], table[kind]):
            if pt == chess.PAWN and chess.square_rank(sq) in (0, 7):
                bad = True
            board.set_piece_at(sq, chess.Piece(pt, chess.WHITE))
        if bad:
            continue
        if kind == "KBBK":
            bs = list(board.pieces(chess.BISHOP, chess.WHITE))
            if (chess.square_file(bs[0]) + chess.square_rank(bs[0])) % 2 == \
               (chess.square_file(bs[1]) + chess.square_rank(bs[1])) % 2:
                continue
        board.turn = rng.choice([chess.WHITE, chess.BLACK])
        if not board.is_valid() or board.is_game_over():
            continue
        # The lone piece must not simply hang with the defender to move.
        if kind != "KPK" and board.turn == chess.BLACK:
            if any(board.is_capture(m) for m in board.legal_moves):
                continue
        return board


def run_endings(args):
    rng = random.Random(args.seed)
    sf = chess.engine.SimpleEngine.popen_uci(STOCKFISH)
    sf.configure({"Threads": 1, "Hash": 64})
    attacker_prof = parse_profile(args.attacker)
    defender_prof = parse_profile(args.defender)
    opts = {"BaseBudget": args.base_budget}
    att = Engine(args.engine, attacker_prof, opts)
    dfd = Engine(args.engine, defender_prof, opts)
    for kind in args.kinds:
        stats = {"won": 0, "drawn": 0, "lost": 0, "expected_win": 0, "expected_draw": 0,
                 "held": 0, "plies_won": []}
        fails = []
        for i in range(args.count):
            board = random_ending(rng, kind)
            if rng.random() < 0.5:
                board = board.mirror()      # Black is the strong side
            strong = chess.WHITE if board.king(chess.WHITE) is not None and \
                len(board.pieces(chess.PAWN, chess.WHITE) | board.pieces(chess.QUEEN, chess.WHITE)
                    | board.pieces(chess.ROOK, chess.WHITE) | board.pieces(chess.BISHOP, chess.WHITE)
                    | board.pieces(chess.KNIGHT, chess.WHITE)) > 0 else chess.BLACK
            fen = board.fen()
            if kind == "KPK":
                info = sf.analyse(board, chess.engine.Limit(depth=30))
                sc = info["score"].pov(strong)
                win = sc.is_mate() and sc.mate() > 0 or (sc.score() is not None and sc.score() > 300)
            else:
                win = True
            stats["expected_win" if win else "expected_draw"] += 1
            white, black = (att, dfd) if strong == chess.WHITE else (dfd, att)
            if kind == "KPK" and not win and args.kpk_defend:
                # The profile under test defends the drawn positions.
                white, black = black, white
            res, why, plies, extra = play_game(
                white, black, fen, args.seed + i, lambda side: f"go nodes {args.nodes}",
                max_plies=args.max_plies)
            strong_score = {"1-0": 1, "0-1": 0, "1/2-1/2": 0.5}[res]
            if strong == chess.BLACK:
                strong_score = 1 - strong_score
            if win:
                if strong_score == 1:
                    stats["won"] += 1
                    stats["plies_won"].append(plies)
                elif strong_score == 0.5:
                    stats["drawn"] += 1
                    fails.append((fen, res, why, plies))
                else:
                    stats["lost"] += 1
                    fails.append((fen, res, why, plies))
            else:
                if strong_score == 0.5:
                    stats["held"] += 1
                else:
                    fails.append((fen, res, why, plies))
        pw = stats.pop("plies_won")
        avg = sum(pw) / len(pw) if pw else 0
        print(f"[{kind}] attacker {args.attacker} defender {args.defender} nodes {args.nodes}: "
              f"{stats} avg plies to mate {avg:.0f} max {max(pw) if pw else 0}")
        for f in fails[:args.show]:
            print(f"   FAIL {f}")
        sys.stdout.flush()
    att.close()
    dfd.close()
    sf.quit()


# ----- style --------------------------------------------------------------------

PIECE_VAL = {chess.PAWN: 100, chess.KNIGHT: 320, chess.BISHOP: 330, chess.ROOK: 500,
             chess.QUEEN: 900, chess.KING: 0}


def move_features(board, move):
    cap = board.is_capture(move)
    mover = board.piece_type_at(move.from_square)
    victim = None
    if cap:
        victim = chess.PAWN if board.is_en_passant(move) else board.piece_type_at(move.to_square)
    gives_check = board.gives_check(move)
    b2 = board.copy()
    b2.push(move)
    recapturable = cap and b2.is_attacked_by(b2.turn, move.to_square)
    return {
        "check": gives_check,
        "capture": cap,
        "pawn_x_pawn": cap and mover == chess.PAWN and victim == chess.PAWN,
        "equal_trade": bool(cap and mover != chess.PAWN and victim is not None
                            and abs(PIECE_VAL[mover] - PIECE_VAL[victim]) <= 30 and recapturable),
        "wins_material": bool(cap and victim is not None
                              and (PIECE_VAL[victim] > PIECE_VAL[mover] or not recapturable)),
        "hangs": bool(not cap and b2.is_attacked_by(b2.turn, move.to_square)
                      and not b2.is_attacked_by(not b2.turn, move.to_square)),
    }


def run_style(args):
    rng = random.Random(args.seed)
    # Middlegame positions: openings continued by a short all-10 self-play.
    openings = load_openings(args.openings)
    gen = Engine(args.engine, ab_profile(all_abilities(10, opening=1)), {})
    fens = []
    oi = 0
    while len(fens) < args.positions:
        fen = openings[oi % len(openings)]
        oi += 1
        board = chess.Board(fen)
        moves = []
        gen.option("Seed", args.seed + oi)
        gen.newgame()
        for ply in range(rng.randint(6, 40)):
            if board.is_game_over(claim_draw=True):
                break
            gen.position(fen, moves)
            r = gen.go("go nodes 3000")
            board.push_uci(r["bestmove"])
            moves.append(r["bestmove"])
        if board.is_game_over(claim_draw=True) or len(list(board.legal_moves)) < 5:
            continue
        fens.append(board.fen())
    gen.close()
    base_abilities = all_abilities(args.level, opening=1)
    neutral = Engine(args.engine, ab_profile(base_abilities), {})
    print(f"style: {len(fens)} positions, nodes {args.nodes}, abilities all {args.level}")
    neutral_moves = []
    nfeats = {}
    for i, fen in enumerate(fens):
        neutral.option("Seed", args.seed + i)
        neutral.newgame()
        neutral.position(fen)
        rn = neutral.go(f"go nodes {args.nodes}")
        neutral_moves.append(rn["bestmove"])
        for k, v in move_features(chess.Board(fen), chess.Move.from_uci(rn["bestmove"])).items():
            nfeats[k] = nfeats.get(k, 0) + (1 if v else 0)
    neutral.close()
    print(f"   neutral: {nfeats}")
    for axis in args.axes:
        row = {}
        for sign in (200, -200):
            eng = Engine(args.engine, ab_profile(base_abilities, {axis: sign}), {})
            feats = {}
            pick_feats = {}
            differ = 0
            picks = 0
            style_on = 0
            score_gap = []
            for i, fen in enumerate(fens):
                board = chess.Board(fen)
                eng.option("Seed", args.seed + i)
                eng.newgame()
                eng.position(fen)
                rp = eng.go(f"go nodes {args.nodes}")
                if neutral_moves[i] != rp["bestmove"]:
                    differ += 1
                st = rp["strings"].get("style")
                if st in ("pick", "best"):
                    style_on += 1
                if st == "pick":
                    picks += 1
                    score_gap.append(int(rp["strings"].get("bestcp", "0")) - cp_of(rp["score"]))
                    # What the personality preferred to what it gave up.
                    replaced = rp["strings"].get("best")
                    if replaced:
                        for tag, uci in (("picked", rp["bestmove"]), ("replaced", replaced)):
                            for k, v in move_features(board, chess.Move.from_uci(uci)).items():
                                key = f"{tag}.{k}"
                                pick_feats[key] = pick_feats.get(key, 0) + (1 if v else 0)
                f = move_features(board, chess.Move.from_uci(rp["bestmove"]))
                for k, v in f.items():
                    feats[k] = feats.get(k, 0) + (1 if v else 0)
            row[sign] = (feats, differ, picks, style_on, score_gap, pick_feats)
            eng.close()
        print(f"-- {axis}")
        for sign in (200, -200):
            feats, differ, picks, style_on, gap, pick_feats = row[sign]
            mg = max(gap) if gap else 0
            print(f"   {sign:+5d}: differs from neutral {differ}/{len(fens)}  style on {style_on}  "
                  f"picks {picks} (max gap {mg} cp)  {feats}")
            names = ["check", "capture", "pawn_x_pawn", "equal_trade", "wins_material", "hangs"]
            print("          picked   " + "  ".join(f"{n} {pick_feats.get('picked.' + n, 0)}"
                                                    for n in names))
            print("          replaced " + "  ".join(f"{n} {pick_feats.get('replaced.' + n, 0)}"
                                                    for n in names))
        sys.stdout.flush()


# ----- node caps ----------------------------------------------------------------

def run_caps(args):
    rng = random.Random(args.seed)
    fens = random_positions(rng, args.positions, 10, 120)
    fens += endgame_positions(rng, args.positions // 3)
    bad = 0
    checked = 0
    for pi in range(args.profiles):
        prof = random_profile(rng)
        prof["abilities"]["opening"] = 1 if rng.random() < 0.7 else prof["abilities"]["opening"]
        base = rng.choice([100, 500, 2000, 20000])
        e1 = Engine(args.engine, prof, {"BaseBudget": base})
        e2 = Engine(args.engine, prof, {"BaseBudget": base})
        for fen in rng.sample(fens, min(len(fens), args.per_profile)):
            nodes = rng.choice([0, 1, 2, 7, 50, 333, 1000, 4096, 9999])
            seed = rng.randint(0, 2 ** 63 - 1)
            outs = []
            for e in (e1, e2):
                e.option("Seed", seed)
                e.newgame()
                e.position(fen)
                outs.append(e.go(f"go nodes {nodes}"))
            a, b = outs
            checked += 1
            board = chess.Board(fen)
            problems = []
            if a["nodes"] is None or a["nodes"] > nodes:
                problems.append(f"nodes {a['nodes']} > cap {nodes}")
            if (a["bestmove"], a["score"], a["nodes"], a["pv"]) != \
               (b["bestmove"], b["score"], b["nodes"], b["pv"]):
                problems.append("not repeatable")
            try:
                if chess.Move.from_uci(a["bestmove"]) not in board.legal_moves:
                    problems.append(f"illegal move {a['bestmove']}")
                if a["pv"] and a["pv"][0] != a["bestmove"]:
                    problems.append("pv[0] != bestmove")
                b2 = board.copy()
                for u in a["pv"]:
                    m = chess.Move.from_uci(u)
                    if m not in b2.legal_moves:
                        problems.append(f"illegal pv move {u}")
                        break
                    b2.push(m)
            except ValueError:
                problems.append(f"unparsable move {a['bestmove']}")
            if problems:
                bad += 1
                if bad <= 10:
                    print(f"PROBLEM {problems}\n  profile {json.dumps(prof)} base {base}\n"
                          f"  fen {fen} nodes {nodes} seed {seed}")
        e1.close()
        e2.close()
    print(f"caps: {checked} searches, {bad} with problems")


# ----- main ---------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default=DEFAULT_ENGINE)
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("match")
    m.add_argument("--a", required=True)
    m.add_argument("--b", required=True)
    m.add_argument("--label", default="")
    m.add_argument("--games", type=int, default=100)
    m.add_argument("--nodes-a", type=int, default=20000)
    m.add_argument("--nodes-b", type=int, default=20000)
    m.add_argument("--clock", type=int, default=0, help="node clock with this B (0 = go nodes)")
    m.add_argument("--mult-a", type=int, default=1000)
    m.add_argument("--mult-b", type=int, default=1000)
    m.add_argument("--base-budget", type=int, default=20000)
    m.add_argument("--hash", type=int, default=16)
    m.add_argument("--openings", default=DEFAULT_OPENINGS)
    m.add_argument("--skip", type=int, default=0)
    m.add_argument("--seed", type=int, default=1)
    m.add_argument("--jobs", type=int, default=2)
    m.add_argument("--max-plies", type=int, default=400)
    m.add_argument("--resign", type=int, default=900,
                   help="adjudicate when both players see this many cp for one side on 10 plies "
                        "in a row (0 = play to the end)")
    m.add_argument("--log", default="")
    m.set_defaults(func=run_match)

    t = sub.add_parser("mates")
    t.add_argument("--profiles", nargs="+", default=["referee=1"])
    t.add_argument("--per-n", type=int, default=6)
    t.add_argument("--max-n", type=int, default=5)
    t.add_argument("--nodes", type=int, default=200000)
    t.add_argument("--base-budget", type=int, default=20000)
    t.add_argument("--seed", type=int, default=1)
    t.add_argument("--playout", action="store_true")
    t.add_argument("--verbose", action="store_true")
    t.set_defaults(func=run_mates)

    s = sub.add_parser("symmetry")
    s.add_argument("--positions", type=int, default=400)
    s.add_argument("--profiles", type=int, default=40)
    s.add_argument("--seed", type=int, default=1)
    s.set_defaults(func=run_symmetry)

    r = sub.add_parser("mirror")
    r.add_argument("--profiles", nargs="+",
                   default=["referee=1", "referee=1,pack=1", "referee=1,pack=3"])
    r.add_argument("--positions", type=int, default=400)
    r.add_argument("--big", type=int, default=100)
    r.add_argument("--show", type=int, default=4)
    r.add_argument("--seed", type=int, default=1)
    r.set_defaults(func=run_mirror)

    e = sub.add_parser("endings")
    e.add_argument("--kinds", nargs="+", default=["KQK", "KRK", "KBNK", "KPK"])
    e.add_argument("--attacker", default="all=20,opening=1")
    e.add_argument("--defender", default="all=20,opening=1")
    e.add_argument("--count", type=int, default=20)
    e.add_argument("--nodes", type=int, default=20000)
    e.add_argument("--base-budget", type=int, default=20000)
    e.add_argument("--max-plies", type=int, default=400)
    e.add_argument("--kpk-defend", action="store_true",
                   help="in drawn K+P v K positions the --attacker profile defends")
    e.add_argument("--seed", type=int, default=1)
    e.add_argument("--show", type=int, default=5)
    e.set_defaults(func=run_endings)

    y = sub.add_parser("style")
    y.add_argument("--axes", nargs="+", default=["aggression", "materialism", "structure", "trade"])
    y.add_argument("--positions", type=int, default=150)
    y.add_argument("--nodes", type=int, default=20000)
    y.add_argument("--level", type=int, default=10)
    y.add_argument("--openings", default=DEFAULT_OPENINGS)
    y.add_argument("--seed", type=int, default=1)
    y.set_defaults(func=run_style)

    c = sub.add_parser("caps")
    c.add_argument("--positions", type=int, default=120)
    c.add_argument("--profiles", type=int, default=30)
    c.add_argument("--per-profile", type=int, default=25)
    c.add_argument("--seed", type=int, default=1)
    c.set_defaults(func=run_caps)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
